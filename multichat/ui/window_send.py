# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: the send line – where a message can go, the emotes offered while
typing, and sending. Mixed into MainWindow."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..accounts import ApiError
from ..chat import ChatMessage
from ..chat.models import mention_name, user_key
from ..core.i18n import _
from ..platforms import KEYS, display_name, get_platform
from .widgets import plain_text

MAX_MENTION_NAMES = 500  # chatters offered after "@"
MENTION_WORD = re.compile(r"@(\w(?:[\w.\-]*\w)?)")
MENTION = re.compile(r"(?<![\w@])" + MENTION_WORD.pattern)  # an "@name" as typed (names with spaces: see route_mentions)


def route_mentions(text: str, seen: dict[str, set[str]]) -> tuple[set[str], set[str]]:
    """Where the "@" mentions in text should go: (send targets of the names found in seen,
    lower-case mentions found nowhere). seen maps a lower-case name to the targets (source keys)
    that person wrote in. Known names are matched as a whole, so "@Shown Name" (YouTube) works."""
    low = text.lower()
    targets: set[str] = set()
    covered: list[tuple[int, int]] = []
    for name in sorted((n for n in seen if f"@{n}" in low), key=len, reverse=True):  # "@anna lena" before "@anna"
        for m in re.finditer(rf"(?<!\w)@{re.escape(name)}(?!\w)", low):
            word = MENTION_WORD.match(low, m.start())
            if word and word.end() > m.end():
                continue  # "@anna-lena" or "@anna.muster" is someone else than "@anna"
            if not any(a <= m.start() < b for a, b in covered):
                covered.append((m.start(), m.end()))
                targets |= seen[name]
    unknown = {m.group(1) for m in MENTION.finditer(low) if not any(a <= m.start() < b for a, b in covered)}
    return targets, unknown


@dataclass
class Unsent:
    """A typed text that platforms refused – sent again it only goes to those."""

    gid: str  # the group it was typed in
    text: str
    keys: set[str]  # send targets that didn't get it


class SendMixin:
    """Sending part of MainWindow (expects target, input, send_btn, unsent_btn, accounts, emotes,
    _send_choice, _unsent, _retry and the _native_* emote state from it)."""

    def mention(self, msg: ChatMessage) -> None:
        if self.target.isEnabled():
            idx = self.target.findData(msg.source)
            if idx >= 0:
                self.target.setCurrentIndex(idx)
        self.input.setText(f"@{mention_name(msg).lstrip('@')} {self.input.text()}")  # YouTube names start with "@"
        self.input.setFocus()

    def _send_options(self) -> list[tuple[str, str, str, str]]:
        """(key, platform, channel, label) of the active group's channels you are logged in for."""
        return [(r.key(), r.platform, r.value(), display_name(r.platform)) for r in self.active_panel().all_rows()
                if r.key() and self.accounts[r.platform].logged_in]

    def _target_options(self) -> list[tuple[str, str, str, str]]:
        """The send options the chosen target stands for: one channel, all of them ("All in this
        group", data None), those a text still has to go to (a list) – or none while no target is
        chosen (its data is None as well)."""
        if self.target.currentIndex() < 0:
            return []
        target = self.target.currentData()
        return [o for o in self._send_options()
                if target is None or o[0] in (target if isinstance(target, list) else [target])]

    def _target_chosen(self, _index: int) -> None:
        """Chosen in the list or with "Mention" (_refresh_targets blocks the signals): stays this
        group's target for the session."""
        target, gid = self.target.currentData(), self.active_panel().gid
        if self.target.currentIndex() < 0 or isinstance(target, list):
            return
        self._send_choice[gid] = target
        if self._active_retry():
            self._retry = None  # the text goes where the user wants it now
            self._refresh_targets()

    def _active_retry(self) -> Unsent | None:
        """The refused text in the input line, while its group is the active one."""
        return self._retry if self._retry and self._retry.gid == self.active_panel().gid else None

    def _refresh_targets(self) -> None:
        """The active group's send targets with its own choice, at first all channels. A chosen
        channel that is gone (logged out, renamed) leaves no target until it is back or another
        one is chosen – the next message must not go to chats it wasn't meant for. While a refused
        text is back in the input line, the target is where it is still missing."""
        if not hasattr(self, "target"):
            return
        choice = self._send_choice.get(self.active_panel().gid)
        self.target.blockSignals(True)
        self.target.clear()
        options = self._send_options()
        if len(options) > 1:
            self.target.addItem(_("All in this group"), None)
        for key, _p, _c, label in options:
            self.target.addItem(label, key)
        self.target.setPlaceholderText(_("No target chosen") if options else "")  # shown at index -1
        retry = self._active_retry()
        if retry:
            left = [o for o in options if o[0] in retry.keys]
            if 1 < len(left) < len(options):
                self.target.addItem(" + ".join(o[3] for o in left), [o[0] for o in left])
                index = self.target.count() - 1
            else:
                index = 0 if len(left) > 1 else self.target.findData(left[0][0]) if left else -1
        else:
            index = 0 if choice is None else self.target.findData(choice)
        self.target.setCurrentIndex(index)
        self.target.blockSignals(False)
        waiting = self._next_unsent()
        self.unsent_btn.setVisible(waiting is not None)
        if waiting:
            self.unsent_btn.setToolTip(plain_text(
                _("Puts the text back once the input line is empty: {text}").format(text=waiting.text)))
        logged = any(self.accounts[p].logged_in for p in KEYS)
        enabled = bool(options)
        for w in (self.target, self.input, self.send_btn):
            w.setEnabled(enabled)
        if enabled:
            self.input.setPlaceholderText(_("Send a message … (: for emotes, @ for names)"))
            self._load_send_emotes()
        elif logged:
            self.input.setPlaceholderText(_("Enter a channel of a platform you are logged in to"))
        else:
            self.input.setPlaceholderText(_("Log in under “Accounts” to send and moderate"))

    def _send_emotes(self) -> dict[str, str]:
        """Emotes for the suggestions: the ones usable in the chosen send target(s) – your
        Twitch emotes there, plus 7TV/BTTV/FFZ of the channel and global ones."""
        out: dict[str, str] = {}
        for key, platform, channel, _label in self._target_options():
            out.update(self.emotes.available(platform, channel))
            out.update(self._native_emotes.get(key, {}))
        return out

    def _send_mentions(self) -> list[tuple[str, str]]:
        """(shown, name to mention) of the people who wrote in the chosen send target(s),
        whoever wrote last first – for the "@" suggestions. Without yourself."""
        keys = {key for key, _p, _c, _label in self._target_options()}
        seen, names, out = set(), set(), []
        for m in reversed(self.messages.values()):
            if m.source not in keys or m.user == "?" or (m.event == "notice" and not m.parts and not m.user_id):
                continue
            who = (m.platform, user_key(m))
            if who in seen:
                continue
            seen.add(who)
            if self.mod._is_own(self.accounts[m.platform], m):
                continue
            mention = mention_name(m)
            if mention.lower() in names:  # the same name on two platforms: one entry
                continue
            names.add(mention.lower())
            out.append((m.user if mention == m.user else f"{m.user} ({mention})", mention))
            if len(out) >= MAX_MENTION_NAMES:
                break
        return out

    def _load_send_emotes(self) -> None:
        """Fetches the Twitch emotes you can use in the active group's Twitch channel (once).
        Only for a connected channel: the send options follow the channel field while it
        is typed, and every prefix ("e", "ex", "exa" …) would be looked up otherwise –
        a dozen requests each and a warning for names that don't exist."""
        for key, platform, channel, _label in self._send_options():
            if (platform != "twitch" or key not in self.readers
                    or key in self._native_emotes or key in self._native_loading):
                continue
            self._native_loading.add(key)
            generation = self.accounts["twitch"].session_gen

            def current(generation=generation) -> bool:
                return generation == self._native_session == self.accounts["twitch"].session_gen

            def done(result, key=key, current=current) -> None:
                if not current():
                    return
                self._native_loading.discard(key)
                emotes, complete = result
                self._native_emotes[key] = dict(emotes)
                if not complete and not self._native_hint:
                    self._native_hint = True
                    self.statusBar().showMessage(
                        _("Log in to Twitch again to get suggestions for all your emotes (subscriptions included)"), 10000)

            def failed(key=key, current=current) -> None:
                if not current():
                    return
                self._native_loading.discard(key)
                self._native_emotes[key] = {}  # not again until the next login

            self.run(self.accounts["twitch"].usable_emotes(channel), then=done, on_error=failed, quiet=True)

    def _mention_seen(self, keys: set[str]) -> dict[str, set[str]]:
        """Lower-case names (shown and account name) → the send targets among keys where that
        person wrote – from the chat history, like the "@" suggestions."""
        seen: dict[str, set[str]] = {}
        for m in self.messages.values():
            if m.source not in keys or m.user == "?" or (m.event == "notice" and not m.parts and not m.user_id):
                continue
            for name in {m.user.lower(), mention_name(m).lower()}:
                seen.setdefault(name.lstrip("@"), set()).add(m.source)  # YouTube: "@handle"
        return seen

    def send(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        options = self._target_options()
        if not options:
            self._refresh_targets()  # logged out in the background meanwhile
            self.statusBar().showMessage(_("Choose where to send the message first") if self.target.count()
                                         else self.input.placeholderText(), 8000)
            return
        gid, to_all, retry = self.active_panel().gid, self.target.currentData() is None, self._active_retry()
        missing = retry.keys - {o[0] for o in options} if retry else None
        if missing:  # e.g. logged out there: keeps waiting
            self._unsent.append(Unsent(gid, text, missing))
        self.input.clear()  # at once – if a platform refuses the text, it comes back (_send_failed)
        if to_all and len(options) > 1 and "@" in text:
            # "All in this group" with "@name": only where the mentioned people are
            targets, unknown = route_mentions(text, self._mention_seen({o[0] for o in options}))
            listed = [o for o in options if get_platform(o[1]).lists_chatters]
            if unknown and listed:
                self.run(self._mention_targets(unknown, listed),
                         then=lambda found: self._send_routed(text, options, targets | found[0], found[1], gid),
                         on_error=lambda: self._send_routed(text, options, targets, unknown, gid), quiet=True)
                return
            self._send_routed(text, options, targets, unknown, gid)
            return
        self._send_all(text, options, gid)

    async def _mention_targets(self, unknown: set[str], listed: list) -> tuple[set[str], set[str]]:
        """Looks the mentions not in the history up in the chatter lists of the channels whose
        platform has them (Twitch) → (targets where they are, mentions still unknown)."""
        found: set[str] = set()
        left = set(unknown)
        for key, platform, channel, _label in listed:
            chatters = await self.accounts[platform].chatters(channel)
            if chatters:
                hits = left & chatters
                if hits:
                    found.add(key)
                left -= hits
        return found, left

    def _send_routed(self, text: str, options: list, targets: set[str], unknown: set[str], gid: str) -> None:
        """Sends to the targets of the mentions – to all options if a mention is unknown
        (better everywhere than nowhere) or no mention matched."""
        routed = [o for o in options if o[0] in targets]
        self._send_all(text, options if unknown or not routed else routed, gid)

    def _send_all(self, text: str, options: list, gid: str | None = None) -> None:
        """gid: the group the text was typed in – there it comes back if a platform refuses it."""
        failed: list[str] = []

        def sent(name: str) -> None:
            if not failed:  # else the error stays readable
                self.statusBar().showMessage(_("Sent to {platform}").format(platform=name) + " ✓", 6000)

        def refused(key: str) -> None:
            failed.append(key)
            if gid is not None:
                self._send_failed(gid, text, key)

        for key, platform, channel, label in options:
            self.run(self.send_to(platform, channel, text),
                     then=lambda _result, name=f"{label} · {channel}": sent(name),
                     on_error=lambda key=key: refused(key))

    def _send_failed(self, gid: str, text: str, key: str) -> None:
        """A platform refused a typed text: back into the input line if that is empty and the
        group still active – else it waits behind the "Not sent" button of its group."""
        known = next((u for u in (self._retry, *self._unsent) if u and (u.gid, u.text) == (gid, text)), None)
        if known:
            known.keys.add(key)  # another platform refused it, too
        else:
            self._unsent.append(Unsent(gid, text, {key}))
            if not self.input.text() and gid == self.active_panel().gid:
                self._take_unsent()
        self._refresh_targets()

    def _next_unsent(self) -> Unsent | None:
        gid = self.active_panel().gid
        return next((u for u in self._unsent if u.gid == gid), None)

    def _take_unsent(self) -> None:
        """Puts the group's oldest refused text into the (empty) input line."""
        unsent = self._next_unsent()
        if unsent is None or self.input.text():
            return
        self._unsent.remove(unsent)
        self._retry = unsent
        self.input.setText(unsent.text)
        self._refresh_targets()

    def _input_changed(self, text: str) -> None:
        self.unsent_btn.setEnabled(not text)
        if not text and self._retry:  # sent or deleted: the group's own target counts again
            self._retry = None
            self._refresh_targets()

    async def send_to(self, platform: str, channel: str, text: str) -> None:
        try:
            await self.accounts[platform].send(channel, text)
        except ApiError as e:
            if e.status != 403:
                raise
            # the platforms only say "Forbidden" – explain the usual causes
            raise ApiError(
                _(
                    "{platform} rejected the message ({error}). The chat may be restricted (followers or "
                    "subscribers only, slow mode, verified accounts only) or the developer app lacks the "
                    "permission to send."
                ).format(platform=display_name(platform), error=e),
                status=403,
            ) from e

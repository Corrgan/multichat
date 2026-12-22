# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Moderation controller: selection, moderator check, the actions themselves and the
name menu. Shared by the action bar, the user card and the chat's context menu."""
from __future__ import annotations

import logging
import time

from PyQt6.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QCursor, QDesktopServices
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox

from ...chat.models import ChatMessage, Deletion
from ...core.i18n import _
from ...platforms import display_name
from ..widgets import plain_text
from .store import ModNotes, ModState, UserHistory
from .util import profile_url

log = logging.getLogger("multichat.moderation")

TIMEOUTS = [(60, "Timeout 1 min"), (600, "Timeout 10 min"), (3600, "Timeout 1 h")]
MOD_ROLES = {"moderator", "broadcaster"}
INFO_TTL = 300  # seconds a user's account info is reused before asking the platform again


class ModActions(QObject):
    selection_changed = pyqtSignal()
    history_changed = pyqtSignal()

    def __init__(self, win, notes: ModNotes) -> None:
        super().__init__()
        self.win = win  # main window: accounts, run(), apply_deletion(), mention(), login(), view
        self.notes = notes
        self.state = ModState()
        self.history = UserHistory()
        self.selected: ChatMessage | None = None  # latest message in the selected user's channel
        self.card = None  # UserCard, created on first use
        self._info: dict[tuple, tuple[float, dict]] = {}
        self._info_changes: dict[tuple, int] = {}  # user in a channel → moderation actions since the start
        self._account_gen: dict[str, int] = {}

    # ---- incoming messages ---------------------------------------------- #
    def observe(self, m: ChatMessage) -> None:
        self.history.add(m)
        acc = self.win.accounts[m.platform]
        if acc.logged_in:
            if self._is_own(acc, m) and MOD_ROLES & set(m.badges):
                self.state.set(m.platform, m.channel, True)
            self._ask(m.platform, m.channel)
        selected = self.selected
        if selected and self.history.context_key(selected) == self.history.context_key(m):
            self.selected = m  # new messages in other channels never move the action target
        card_msg = self.card.msg if self.card else None
        if any(context and self.history.key(context) == self.history.key(m) for context in (selected, card_msg)):
            self.history_changed.emit()

    def _generation(self, platform: str) -> tuple[int, int]:
        return self._account_gen.get(platform, 0), self.win.accounts[platform].session_gen

    @staticmethod
    def _is_own(acc, m: ChatMessage) -> bool:
        # IDs where both are known – display names aren't unique (e.g. YouTube channel titles)
        if m.user_id and acc.user_id:
            return m.user_id == acc.user_id
        return bool(acc.user_name) and m.user.lower() == acc.user_name.lower()

    def _ask(self, platform: str, channel: str) -> None:
        key = (platform, channel.lower())
        if key in self.state.asked:
            return
        self.state.asked.add(key)
        acc = self.win.accounts[platform]
        generation = self._generation(platform)

        async def ask():
            try:
                return await acc.is_moderator(channel)
            except Exception as e:  # noqa: BLE001 – unknown is fine, actions stay visible
                log.info("%s: moderator check failed: %s", display_name(platform), e)
                return None

        def done(value) -> None:
            if self._generation(platform) == generation:
                self.state.set(platform, channel, value)

        self.win.run(ask(), then=done)

    def account_changed(self, platform: str) -> None:
        """Login or logout: the answers so far belong to the other account."""
        self._account_gen[platform] = self._account_gen.get(platform, 0) + 1
        self.state.reset(platform)
        self._info = {k: v for k, v in self._info.items() if k[0] != platform}
        self.selection_changed.emit()
        if self.card:
            self.card.account_changed(platform)

    def apply_deletion(self, ev: Deletion) -> None:
        if self.history.apply_deletion(ev):
            self.history_changed.emit()

    # ---- selection -------------------------------------------------------- #
    def select(self, m: ChatMessage | None) -> None:
        m = self.history.latest(m) if m is not None else None  # newest message in the chosen channel
        old = self.win.view.selected
        self.selected = m
        new = self.history.key(m) if m else None
        self.win.set_selected_user(new)  # highlighted in every group
        if new != old:  # move the highlight: only the lines of the old and the new user change
            self.win.update_lines([x for k in (old, new) if k for x in self._known_of(k)])
        self.selection_changed.emit()
        if m and self.card and self.card.isVisible():
            self.card.show_user(m)

    def _known_of(self, key: tuple[str, str]) -> list[ChatMessage]:
        """The user's messages in the live history (by its index – a click must not walk all
        groups' lines) and those only a paused group still shows."""
        return [*self.win.message_log.of_user(*key), *(m for m in self.win._retained_only() if self.history.key(m) == key)]

    def messages_of(self, m: ChatMessage) -> list[ChatMessage]:
        return self.history.of(m)

    def last_deletable(self, m: ChatMessage) -> ChatMessage | None:
        context = self.history.context_key(m)
        candidates = {msg.uid: msg for msg in self.history.in_context(m)}
        candidates.update((msg.uid, msg) for msg in self._known_of(self.history.key(m))
                          if self.history.context_key(msg) == context)
        return max((msg for msg in candidates.values() if msg.msg_id and not msg.deleted),
                   key=lambda msg: (msg.timestamp, msg.uid), default=None)

    # ---- permissions ------------------------------------------------------ #
    def logged_in(self, m: ChatMessage) -> bool:
        return self.win.accounts[m.platform].logged_in

    def is_mod(self, m: ChatMessage) -> bool | None:
        return self.state.get(m.platform, m.channel)

    def can_moderate(self, m: ChatMessage) -> bool:
        """Logged in and not known to lack moderator rights there."""
        return self.logged_in(m) and self.is_mod(m) is not False

    def known_not_mod(self, m: ChatMessage) -> bool:
        return self.logged_in(m) and self.is_mod(m) is False

    def mod_hint(self, m: ChatMessage) -> str:
        if not self.logged_in(m):
            return _("Log in to {platform} to moderate").format(platform=display_name(m.platform))
        if self.is_mod(m) is False:
            return _("You are not a moderator in this channel")
        return ""

    # ---- account info (user card) ------------------------------------------ #
    def user_info(self, m: ChatMessage, then) -> None:
        """Calls then(info) with the platform's facts about the user (cached a few minutes)."""
        generation = self._generation(m.platform)
        # Follow/subscription/ban facts depend on the channel as well as the viewer account.
        context = self.history.context_key(m)
        key = (*context, generation, self._info_changes.get(context, 0))  # answers from before an action don't count
        hit = self._info.get(key)
        if hit and hit[0] > time.monotonic():
            then(hit[1])
            return
        acc = self.win.accounts[m.platform]
        if acc.user_info_needs_login and not acc.logged_in:
            then({"_hint": _("log in for more")})
            return

        async def fetch():
            try:
                info = await acc.user_info(m)
                return info if isinstance(info, dict) else {}
            except Exception as e:  # noqa: BLE001 – the card stays usable without it
                log.info("%s user info failed: %s", display_name(m.platform), e)
                return {"_hint": _("not available"), "_failed": True}

        def done(info: dict) -> None:
            if self._generation(m.platform) != generation:
                return
            if not info.get("_failed"):
                self._info[key] = (time.monotonic() + INFO_TTL, info)
                while len(self._info) > 500:
                    self._info.pop(next(iter(self._info)))
            then(info)

        self.win.run(fetch(), then=done)

    def forget_info(self, m: ChatMessage) -> None:
        """What the platform said about this user is out of date (ban, unban …): the open card asks again."""
        context = self.history.context_key(m)
        self._info_changes[context] = self._info_changes.get(context, 0) + 1
        self._info = {k: v for k, v in self._info.items() if k[:len(context)] != context}
        card = self.card
        if card and card.msg and card.isVisible() and self.history.context_key(card.msg) == context:
            card.reload_info()

    # ---- actions ---------------------------------------------------------- #
    def moderate(self, msg: ChatMessage, action: str, seconds: int = 0) -> None:
        acc = self.win.accounts[msg.platform]
        ev = None
        if action == "delete":
            coro = acc.delete(msg)
            ev = Deletion(msg.platform, msg_id=msg.msg_id, source=msg.source)
            label = _("Message deleted")
            entry = f"delete: {msg.text[:80]}"
        elif action == "timeout":
            coro = acc.timeout(msg, seconds)
            ev = Deletion(msg.platform, user_id=msg.user_id, source=msg.source)  # only this channel
            label = _("Timeout for {user} ({minutes} min)").format(user=msg.user, minutes=seconds // 60)
            entry = f"timeout {seconds // 60} min"
        elif action == "unban":
            coro = acc.unban(msg)
            label = _("{user} unbanned").format(user=msg.user)
            entry = "unban"
        elif action == "ban":
            answer = QMessageBox.question(
                self.win,
                _("Ban"),
                plain_text(_("Permanently ban {user} on {platform}?").format(
                    user=msg.user, platform=f"{display_name(msg.platform)} · {msg.channel}"
                )),
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            coro = acc.ban(msg)
            ev = Deletion(msg.platform, user_id=msg.user_id, source=msg.source)  # only this channel
            label = _("{user} banned").format(user=msg.user)
            entry = "ban"
        else:
            raise ValueError(f"unknown moderation action {action!r}")

        def done(_result) -> None:
            self.notes.add_action(msg, entry)
            if ev:
                self.win.apply_deletion(ev)
            if action != "delete":
                self.forget_info(msg)
            self.history_changed.emit()

        self.win.run(coro, then=done, label=label)

    def delete_last(self, m: ChatMessage | None) -> None:
        last = m and self.last_deletable(m)
        if last:
            self.moderate(last, "delete")

    # ---- keyboard shortcuts (act on the selected user) --------------------- #
    def _shortcut_target(self) -> ChatMessage | None:
        m = self.selected
        status = self.win.statusBar()
        # only somebody whose group is on screen: its action bar shows who is selected
        if m is None or not any(pn in self.win._visible_panels() for pn in self.win.panels_for(m)):
            status.showMessage(_("Select a user first (click the name)"), 5000)
            return None
        if not self.can_moderate(m):
            status.showMessage(self.mod_hint(m) or _("You are not a moderator in this channel"), 5000)
            return None
        return m

    def shortcut_delete(self) -> None:
        """Deletes the selected user's last message (keyboard shortcut)."""
        m = self._shortcut_target()
        if m is None:
            return
        last = self.last_deletable(m)
        if last is None:
            self.win.statusBar().showMessage(_("No message of {user} to delete").format(user=m.user), 5000)
            return
        self.moderate(last, "delete")

    def shortcut_timeout(self, seconds: int = 600) -> None:
        """Times out the selected user (keyboard shortcut, 10 minutes by default)."""
        m = self._shortcut_target()
        if m is None:
            return
        if not m.user_id:
            self.win.statusBar().showMessage(_("Timeout is not possible for {user}").format(user=m.user), 5000)
            return
        self.moderate(m, "timeout", seconds)

    def timeout_menu(self, parent, msg_getter) -> QMenu:
        menu = QMenu(parent)
        for secs, label in TIMEOUTS:
            menu.addAction(_(label)).triggered.connect(
                lambda _checked=False, s=secs: (m := msg_getter()) and self.moderate(m, "timeout", s)
            )
        return menu

    def open_profile(self, m: ChatMessage) -> None:
        url = profile_url(m)
        if url:
            QDesktopServices.openUrl(url)

    def open_card(self, m: ChatMessage) -> None:
        from .widgets import UserCard  # widgets import this module

        win = self.win
        if self.card is None:
            self.card = UserCard(self, win)
            docked = bool(win.config.get("usercard_docked"))
            win.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.card)
            self.card.setFloating(not docked)
            self.card.pin.setChecked(docked)
            self.card.docked_changed.connect(lambda d: win.config.__setitem__("usercard_docked", d))
            if not docked:
                self.card.move(win.geometry().center() - self.card.rect().center())
        self.card.show_user(self.history.latest(m))

    def menu(self, msg: ChatMessage) -> None:
        """Right-click menu on a name."""
        menu = QMenu(self.win)
        menu.addSection(f"{msg.user} · {display_name(msg.platform)} · {msg.channel}")
        menu.addAction(_("Open user card")).triggered.connect(lambda: self.open_card(msg))
        menu.addAction(_("Mention (@)")).triggered.connect(lambda: self.win.mention(msg))
        menu.addAction(_("Copy text")).triggered.connect(lambda: QApplication.clipboard().setText(msg.text))
        tr = menu.addAction(_("Translate"))
        tr.setEnabled(bool(msg.text) and not msg.translation)
        tr.triggered.connect(lambda: self.win.translations.translate_now(msg))
        menu.addSeparator()
        if not self.logged_in(msg):
            menu.addAction(_("Log in to {platform} to moderate …").format(platform=display_name(msg.platform))).triggered.connect(
                lambda: self.win.login(msg.platform)
            )
        elif not self.can_moderate(msg):
            menu.addAction(_("You are not a moderator in this channel")).setEnabled(False)
        else:
            a = menu.addAction(_("Delete message"))
            a.setEnabled(bool(msg.msg_id) and not msg.deleted)
            a.triggered.connect(lambda: self.moderate(msg, "delete"))
            for secs, label in TIMEOUTS:
                a = menu.addAction(_(label))
                a.setEnabled(bool(msg.user_id))
                a.triggered.connect(lambda _checked=False, s=secs: self.moderate(msg, "timeout", s))
            for action, text in (("ban", _("Ban …")), ("unban", _("Unban"))):
                a = menu.addAction(text)
                a.setEnabled(bool(msg.user_id))
                a.triggered.connect(lambda _checked=False, act=action: self.moderate(msg, act))
        menu.exec(QCursor.pos())

    def anchor_url(self, url: QUrl) -> ChatMessage | None:
        if url.scheme() != "msg":
            return None
        try:
            return self.win.message_by_uid(int(url.path()))
        except ValueError:
            return None

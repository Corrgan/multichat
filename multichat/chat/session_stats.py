# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Stream summary of a group: what happened between the first message and the disconnect
(messages, chatters, subs, bits, raids, Super Chats, most viewers) as copyable text."""
from __future__ import annotations

import time

from ..core.i18n import _
from ..platforms import display_name
from .models import ChatMessage, user_key

MAX_CHATTERS = 200_000  # keys kept to count different chatters – a huge stream stops counting new ones


class SessionStats:
    def __init__(self, start: float | None = None) -> None:
        self.start = start or time.time()
        self.messages = 0
        self.by_platform: dict[str, int] = {}
        self._chatters: set[tuple[str, str]] = set()
        self.subs = 0  # new subs and resubs (Twitch, Kick) plus new YouTube members
        self.gifted = 0
        self.bits = 0
        self.kicks = 0
        self.raids = 0
        self.raiders = 0
        self.superchats = 0
        self.peak_viewers = 0

    @property
    def chatters(self) -> int:
        return len(self._chatters)

    def add(self, m: ChatMessage) -> None:
        if m.event == "notice" and not m.parts:  # a platform notice (slow mode …), not a chat line;
            return                               # first messages, replies etc. are notices with text
        if m.parts or m.text:
            self.messages += 1
            self.by_platform[m.platform] = self.by_platform.get(m.platform, 0) + 1
            if len(self._chatters) < MAX_CHATTERS:
                self._chatters.add((m.platform, user_key(m)))
        v = int(m.event_value or 0)
        if m.event in ("sub", "member"):
            self.subs += 1
        elif m.event == "gift":
            self.gifted += v  # 0: a recipient of a Twitch community gift, already in its total
        elif m.event == "bits":
            if m.event_text:  # Kick: "Kicks"
                self.kicks += v
            else:
                self.bits += v
        elif m.event == "raid":
            self.raids += 1
            self.raiders += v
        elif m.event == "superchat":
            self.superchats += 1

    def see_viewers(self, n: int) -> None:
        self.peak_viewers = max(self.peak_viewers, n)

    def empty(self) -> bool:
        return not (self.messages or self.subs or self.gifted or self.bits or self.kicks or self.raids
                    or self.superchats)

    def text(self, title: str, end: float | None = None) -> str:
        end = end or time.time()
        minutes = max(0, int(end - self.start) // 60)
        lines = [
            _("Stream summary: {group}").format(group=title),
            _("{start} – {end} ({h} h {m:02d} min)").format(
                start=time.strftime("%d.%m. %H:%M", time.localtime(self.start)),
                end=time.strftime("%H:%M", time.localtime(end)), h=minutes // 60, m=minutes % 60),
            _("Messages: {n}").format(n=self.messages)
            + ("" if len(self.by_platform) < 2 else " (" + ", ".join(
                f"{display_name(p)} {n}" for p, n in sorted(self.by_platform.items())) + ")"),
            _("Different chatters: {n}").format(n=self.chatters),
        ]
        if self.peak_viewers:
            lines.append(_("Most viewers at once: {n}").format(n=self.peak_viewers))
        if self.subs:
            lines.append(_("New subs / members: {n}").format(n=self.subs))
        if self.gifted:
            lines.append(_("Gifted subs: {n}").format(n=self.gifted))
        if self.bits:
            lines.append(_("Bits: {n}").format(n=self.bits))
        if self.kicks:
            lines.append(_("Kicks: {n}").format(n=self.kicks))
        if self.raids:
            lines.append(_("Raids: {n} ({viewers} viewers)").format(n=self.raids, viewers=self.raiders))
        if self.superchats:
            lines.append(_("Super Chats: {n}").format(n=self.superchats))
        return "\n".join(lines)

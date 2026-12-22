# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Quiet mode during raids and spam waves: while the chat runs faster than one can read,
only lines from the channel's team and supporters (broadcaster, mods, VIPs, subs/members),
alerts and lines that name you are shown. Switches itself off when it calms down."""
from __future__ import annotations

from collections import OrderedDict, deque

from .models import ChatMessage

ON_RATE = 15.0  # messages per second over ON_WINDOW that switch it on
ON_WINDOW = 5.0
OFF_RATE = 5.0  # it ends when the last OFF_WINDOW seconds stayed below this …
OFF_WINDOW = 30.0
MAX_HIDDEN = 10_000  # hidden lines remembered – far more than a group's history holds
KEEP_ROLES = {"broadcaster", "moderator", "vip", "subscriber"}


class QuietMode:
    """One per channel group (the rate of a big channel says nothing about your own)."""

    def __init__(self, on_rate: float = ON_RATE) -> None:
        self.enabled = False  # View → Quiet mode …: switched on for this group
        self.on_rate = on_rate
        self.active = False
        self.hidden = 0  # lines not shown since it switched on
        self._hidden_uids: OrderedDict[int, None] = OrderedDict()  # … and which, for re-renders
        self._arrivals: deque[tuple[float, int]] = deque()
        self._since = 0.0

    def _rate(self, now: float, window: float) -> float:
        return sum(n for t, n in self._arrivals if t > now - window) / window

    def feed(self, now: float, n: int) -> bool | None:
        """Counts n arriving messages; returns True/False when the mode switched on/off, else None."""
        self._arrivals.append((now, n))
        while self._arrivals and self._arrivals[0][0] < now - OFF_WINDOW:
            self._arrivals.popleft()
        if not self.enabled:
            if self.active:
                self.active = False
                return False
            return None
        if not self.active and self._rate(now, ON_WINDOW) >= self.on_rate:
            self.active, self._since, self.hidden = True, now, 0
            self._hidden_uids.clear()
            return True
        if self.active and now - self._since >= OFF_WINDOW and self._rate(now, OFF_WINDOW) < min(OFF_RATE, self.on_rate / 3):
            self.active = False
            return False
        return None

    def hide(self, messages) -> None:
        for m in messages:
            self.hidden += 1
            self._hidden_uids[m.uid] = None
        while len(self._hidden_uids) > MAX_HIDDEN:
            self._hidden_uids.popitem(last=False)

    def hides(self, m: ChatMessage) -> bool:
        """Left out while the mode is on – a re-render must not bring it back."""
        return self.enabled and self.active and m.uid in self._hidden_uids

    @staticmethod
    def keeps(m: ChatMessage) -> bool:
        """Shown even in quiet mode: alerts/notices and the team's and supporters' lines."""
        return bool(m.event and (not m.reply_to or m.first_chat)) or bool(KEEP_ROLES & set(m.badges))

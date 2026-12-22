# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""First message of a chatter in this session – for Kick and YouTube, which (unlike Twitch's
"first-msg" tag) don't say whether someone writes for the first time. A channel needs a
warm-up first: right after connecting every chatter would be "new"."""
from __future__ import annotations

import time

from .models import ChatMessage, user_key

WARM_UP = 15 * 60  # seconds after a channel's first message before anyone is marked
MAX_SEEN = 200_000


class FirstChatters:
    def __init__(self, warm_up: float = WARM_UP) -> None:
        self.warm_up = warm_up
        self._since: dict[tuple[str, str], float] = {}  # (platform, channel) → first message seen
        self._seen: set[tuple[str, str, str]] = set()

    def restart(self, source: str) -> None:
        """A new connection of this channel ("platform:channel"): its warm-up begins again."""
        self._since.pop((source.partition(":")[0], source.lower()), None)

    def is_first(self, m: ChatMessage, now: float | None = None) -> bool:
        """True once per chatter and channel, after the channel's warm-up."""
        now = time.time() if now is None else now
        channel = (m.platform, (m.source or m.channel).lower())
        start = self._since.setdefault(channel, now)
        key = (*channel, user_key(m))
        if key in self._seen:
            return False
        if len(self._seen) < MAX_SEEN:
            self._seen.add(key)
        return now - start >= self.warm_up

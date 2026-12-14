# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""YouTube new-subscriber alerts. YouTube has no push event for them, so this asks the Data API
(subscriptions.list, myRecentSubscribers) once a minute while a YouTube chat is connected.
Off by default: every request uses the daily quota all users of the app's Google project share
(1 unit each, 10,000 a day). The first answer only marks the existing subscribers as seen."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from ..accounts.oauth import ApiError
from .models import ChatMessage

log = logging.getLogger("multichat.chat")

EVERY = 60  # seconds between two requests
RECENT = 10  # newest subscribers per request – more than can arrive in a minute


class SubscriberWatch:
    def __init__(self, account, channels: Callable[[], dict[str, str]], emit: Callable,
                 enabled: Callable[[], bool]) -> None:
        self.account, self.channels, self.emit, self.enabled = account, channels, emit, enabled
        self.seen: set[str] | None = None  # None: not asked yet in this session
        self.stopped = False  # quota/permission error: no more requests until restart

    async def poll(self) -> None:
        """One round: asks only when enabled, logged in and a YouTube chat is connected."""
        keys = sorted(self.channels())
        if self.stopped or not keys or not self.enabled() or not getattr(self.account, "logged_in", False):
            return
        try:
            found = await self.account.recent_subscribers(RECENT)
        except ApiError as e:
            if e.status in (403, 429):  # quota used up, or the login lacks the permission
                self.stopped = True
                log.warning("YouTube subscribers: stopped for this session (%s)", e)
            else:
                log.debug("YouTube subscribers: %s", e)
            return
        except Exception as e:  # noqa: BLE001 – network trouble: try again next round
            log.debug("YouTube subscribers: %s", e)
            return
        if self.seen is None:  # first answer: remember, no alert flood
            self.seen = {cid for cid, _name in found}
            return
        for cid, name in reversed(found):  # oldest first
            if cid in self.seen:
                continue
            self.seen.add(cid)
            self.emit(ChatMessage(platform="youtube", channel=self.channels()[keys[0]], user=name, text="",
                                  user_id=cid, event="follow", event_text=f"{name} subscribed"), keys[0])

    async def run(self) -> None:
        while True:
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – never takes the app down
                log.exception("YouTube subscribers")
            await asyncio.sleep(EVERY)


async def run_youtube_subscribers(account, channels, emit, enabled) -> None:
    await SubscriberWatch(account, channels, emit, enabled).run()

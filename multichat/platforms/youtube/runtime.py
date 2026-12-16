# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""YouTube behaviour: chat reader, account, live check (loaded on first use, see base.py)."""
from __future__ import annotations

import asyncio

from ...accounts.youtube import YouTubeAccount as Account
from ...chat import live as _live
from ...chat import youtube as _chat
from ...chat import youtube_subscribers as _subs
from ...video import streams as _streams

__all__ = ["Account", "live", "run_account_events", "run_chat", "stream", "web_vote"]  # see base.Runtime


def run_chat(value: str, emit, status, emotes):
    return _chat.run_youtube(value, emit, status, emotes)


def run_account_events(account, channels, emit, session, settings):
    """New subscribers as follow alerts (only if the user switched "Ask YouTube for new subscribers" on)."""
    return _subs.run_youtube_subscribers(account, channels, emit, lambda: bool(settings().get("yt_subs")))


async def _one(value: str) -> tuple[bool | None, float | None, int | None]:
    # the channel's /live page, shared with chat and video tile; a single video (URL or ID)
    # has no "channel is live" state and stays unknown
    kind, target = _chat.youtube_target(value)
    if kind != "channel":
        return None, None, None
    if not await asyncio.wait_for(asyncio.to_thread(_chat.live_now, target), _live.TIMEOUT):
        return False, None, None
    return True, _live.started(_chat.LIVE_STARTED.get(target)), _chat.LIVE_VIEWERS.get(target)


async def live(targets: list[tuple[str, str]], _account) -> list[tuple[str, bool | None, float | None, int | None]]:
    return await _live.each(targets, _one)


def stream(value: str, max_h: int, low_latency: bool = False):
    """The live video (or Offline / RuntimeError), see video/streams.resolve."""
    return _streams._youtube(value, max_h)


def web_vote(web, state, _option_id: str, index: int, _amount: int):
    """The vote request for a click in a poll card (None: not possible here – no predictions)."""
    if state.kind == "poll":
        return web.youtube_poll(state.channel, state.id, index)
    return None

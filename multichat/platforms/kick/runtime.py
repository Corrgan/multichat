# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Kick behaviour: chat reader, account, live check (loaded on first use, see base.py)."""
from __future__ import annotations

import asyncio

from ...accounts.kick import KickAccount as Account
from ...chat import kick as _chat
from ...chat import live as _live
from ...chat.models import viewer_count

__all__ = ["Account", "live", "run_chat"]  # see base.Runtime


def run_chat(value: str, emit, status, emotes):
    return _chat.run_kick(value, emit, status, emotes)


async def _one(value: str) -> tuple[bool | None, float | None, int | None]:
    # the channel info the chat and the video tile use as well (shared for a few seconds)
    data = await asyncio.wait_for(asyncio.to_thread(_chat.fetch_kick_json, value), _live.TIMEOUT)
    stream = data.get("livestream")
    info = stream if isinstance(stream, dict) else {}
    return (bool(stream), _live.started(info.get("start_time") or info.get("created_at")),
            viewer_count(info.get("viewer_count")))


async def live(targets: list[tuple[str, str]], _account) -> list[tuple[str, bool | None, float | None, int | None]]:
    return await _live.each(targets, _one)

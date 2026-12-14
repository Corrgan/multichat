# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Kick behaviour: chat reader, account, live check (loaded on first use, see base.py)."""
from __future__ import annotations

import asyncio
import logging

from ...chat import live as _live
from ...chat.models import viewer_count
from ...video import streams as _s
from . import chat as _chat
from . import vote as _vote
from .account import KickAccount as Account

__all__ = ["Account", "live", "run_chat", "stream", "web_vote"]  # see base.Runtime

log = logging.getLogger("multichat.streams")  # as before the move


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


def stream(slug: str, max_h: int, _low_latency: bool = False) -> _s.Stream:
    """The HLS variant up to max_h from the channel info's playback URL (mpv handles low latency)."""
    data = _chat.fetch_kick_json(slug.lower().strip())
    livestream = data.get("livestream")
    url = data.get("playback_url")
    if not livestream or not url:
        log.debug("Kick %s: offline (livestream=%s, playback_url=%s)", slug, bool(livestream), bool(url))
        raise _s.Offline("offline")
    _s._https_only(str(url), "Kick playlist")  # fetched below
    from curl_cffi import requests as cf  # type: ignore

    r = cf.get(url, impersonate="chrome", timeout=15)
    if r.status_code != 200:
        log.warning("Kick playlist HTTP %s: %s", r.status_code, r.text[:200])
        raise RuntimeError(f"Kick playlist HTTP {r.status_code}")
    chosen = _s.pick_hls_variant(r.text, url, max_h)
    log.info("Kick %s: variant %s", slug, chosen.split("?")[0][-60:])
    variants = _s.hls_variants(r.text, url)
    return _s.Stream(chosen, livestream.get("session_title") or "",
                     heights=tuple(sorted({v[0] for v in variants if v[0]})),
                     height=next((v[0] for v in variants if v[2] == chosen), 0))


def web_vote(web, state, option_id: str, _index: int, amount: int):
    """The vote request for a click in a poll/prediction card (None: not possible here)."""
    if state.kind == "poll":
        return _vote.poll(web, state.channel, int(option_id))
    return _vote.prediction(web, state.channel, option_id, amount)

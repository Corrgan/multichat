# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Is a channel live right now? – for the indicators next to the channel fields and on the
group tabs. Works without connecting the chat. How each platform answers is in its
platforms/<key>/runtime.py (`live`); this module combines the answers.
"""
from __future__ import annotations

import asyncio
import logging

from datetime import datetime, timezone

from ..platforms import get_platform

log = logging.getLogger("multichat.chat")

PARALLEL = 3  # lookups of one platform at the same time (where it has no batch lookup)
TIMEOUT = 25  # seconds for one lookup – none may hold up the next round


class Result(dict):
    """{source key: True live / False not live / None unknown (no login, lookup failed)};
    .since: {key: start of the stream, seconds since the epoch} for the live ones whose
    platform says when; .viewers: {key: people watching} where the platform says."""

    def __init__(self) -> None:
        super().__init__()
        self.since: dict[str, float] = {}
        self.viewers: dict[str, int] = {}



def started(text) -> float | None:
    """"2026-11-10T21:04:11Z" or "2026-11-10 21:04:11" (UTC unless it says otherwise) →
    seconds since the epoch; None if it is no plausible start of a running stream."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        when = datetime.fromisoformat(text.strip().replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    at = when.timestamp()
    now = datetime.now(timezone.utc).timestamp()
    return at if now - 7 * 86400 <= at <= now + 300 else None  # a stream runs hours, not weeks


async def each(targets: list[tuple[str, str]], one) -> list[tuple[str, bool | None, float | None, int | None]]:
    """For platforms without a batch lookup: `one(channel)` per channel, PARALLEL at a time.
    A missing channel (ValueError) is "not live", any other failure "unknown"."""
    gate = asyncio.Semaphore(PARALLEL)

    async def guarded(key: str, value: str):
        async with gate:
            try:
                return (key, *await one(value))
            except ValueError:
                return key, False, None, None  # no such channel
            except Exception as e:  # noqa: BLE001
                log.debug("Live check %s failed: %s", key, e)
                return key, None, None, None

    return list(await asyncio.gather(*(guarded(key, value) for key, value in targets)))


async def check(targets: list[tuple[str, str, str]], accounts) -> Result:
    """targets: (source key, platform, channel as entered) → Result; accounts: platform →
    its account (the lookup decides whether it needs one). Never raises for a single
    channel: a failed lookup is "unknown"."""
    out = Result()
    by_platform: dict[str, list[tuple[str, str]]] = {}
    for key, platform, value in targets:
        by_platform.setdefault(platform, []).append((key, value))
    for platform, group in by_platform.items():
        found = await get_platform(platform).runtime().live(group, accounts.get(platform))
        for key, state, at, viewers in found:
            out[key] = state
            if state and at is not None:
                out.since[key] = at
            if state and viewers is not None:
                out.viewers[key] = viewers
    return out

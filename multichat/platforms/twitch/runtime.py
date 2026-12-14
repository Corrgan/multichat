# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Twitch behaviour: chat reader, account, live check (loaded on first use, see base.py)."""
from __future__ import annotations

import asyncio
import logging

from ...accounts.twitch import TwitchAccount as Account
from ...chat import live as _live
from ...chat import twitch as _chat
from ...chat import twitch_eventsub as _eventsub
from . import twitch_channel

__all__ = ["Account", "live", "run_chat", "run_account_events"]  # see base.Runtime

log = logging.getLogger("multichat.chat")


def run_chat(value: str, emit, status, emotes):
    return _chat.run_twitch(value, emit, status, emotes)


def run_account_events(account, channels, emit, session, settings=None):
    """EventSub: events of your own channels (polls, predictions, raids …) with the login."""
    return _eventsub.run_twitch_eventsub(account, channels, emit, session)


async def live(targets: list[tuple[str, str]], account) -> list[tuple[str, bool | None, float | None, int | None]]:
    """One request for all channels (Helix "streams"); needs the Twitch login."""
    found: dict[str, tuple[str, int | None]] | None = None
    if account is not None and account.logged_in:
        logins = [twitch_channel(value) for _key, value in targets]
        try:
            found = dict(await asyncio.wait_for(account.live_info(logins), _live.TIMEOUT))
        except Exception as e:  # noqa: BLE001
            log.debug("Live check Twitch failed: %s", e)
    out = []
    for key, value in targets:
        at, viewers = found.get(twitch_channel(value), ("", None)) if found else ("", None)
        out.append((key, None if found is None else twitch_channel(value) in found, _live.started(at), viewers))
    return out

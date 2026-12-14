# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""What a platform package provides. Kept apart from the registry so the packages can
import it without loading the registry (no half-initialised parent package).

Two halves: `Platform` is plain data the whole app may read at import time. The
behaviour (chat reader, account, live check) sits in platforms/<key>/runtime.py, loaded
on first use through `Platform.runtime()` – it may pull in network modules, never Qt.
The import inside the package's loader function is a plain one, so PyInstaller finds it."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

LiveState = tuple[str, bool | None, float | None, int | None]  # source key, live?, since, viewers


class Runtime(Protocol):
    """What platforms/<key>/runtime.py provides."""

    Account: type  # login, sending, moderation: Account(token_store, app_creds, session)

    def run_chat(self, value: str, emit: Callable, status: Callable, emotes: Any) -> Awaitable[None]:
        """Reads one channel's chat until cancelled (reconnects by itself)."""

    async def live(self, targets: list[tuple[str, str]], account: Any) -> list[LiveState]:
        """(source key, channel as entered) → live state each; never raises for one channel."""


@dataclass(frozen=True)
class Platform:
    key: str  # config/message key, e.g. "twitch"
    name: str  # shown to the user
    color: str  # brand colour: channel label, poll bar, badge fallback
    tag: str  # two-letter badge text if no favicon loads
    favicons: tuple[str, ...]  # tried in order, like a browser tab
    dev_console: str  # where users register their own app
    channel: Callable[[str], str]  # canonical channel from user input; ValueError if invalid
    profile: Callable[[str, str], str | None]  # (user name, user id) → profile page, None if unknown
    placeholder: Callable[[], str]  # hint in the empty channel field (translated at call time)
    runtime: Callable[[], Runtime]  # the behaviour, imported on first use
    live_every: int  # seconds between two live checks of a channel
    # browser cookies a web vote needs: domain suffix, names (None = all of that domain)
    web_cookies: tuple[str, frozenset[str] | None]
    web_login_cookie: str  # the cookie that shows the browser is logged in
    web_name_cookie: str | None  # the cookie with the user name, if the site keeps one
    marks_first_chat: bool  # the platform flags a chatter's first message itself
    ffz_bttv: bool  # FrankerFaceZ and BetterTTV have this platform's channel emotes (7TV has all)
    lists_chatters: bool  # the account can list who is in a chat (to route "@name" messages)
    video_ytdl: bool  # mpv plays this platform's video through yt-dlp itself
    emote_hosts: tuple[tuple[str, str], ...]  # image address part → source label (emote tooltip), first match wins

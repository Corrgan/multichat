# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Platform registry: every supported platform describes itself in its own package
(platforms/<key>/) and the rest of the app asks the registry instead of checking
`platform == "..."`. Adding a platform = a new package + one line in _ALL; removing one
= the reverse. Keys are stored in the config, so they never change."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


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


from . import kick, twitch, youtube  # after Platform: the packages build their entry with it

_ALL = (twitch.PLATFORM, kick.PLATFORM, youtube.PLATFORM)  # order = order in the UI
REGISTRY: dict[str, Platform] = {p.key: p for p in _ALL}
KEYS: tuple[str, ...] = tuple(REGISTRY)


def get_platform(key: str) -> Platform:
    return REGISTRY[key]


def display_name(key: str) -> str:
    """Display name; the key itself for anything unknown (old logs, foreign data)."""
    p = REGISTRY.get(key)
    return p.name if p else key


def favicons() -> dict[str, list[str]]:
    return {p.key: list(p.favicons) for p in _ALL}

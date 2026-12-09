# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Platform registry: every supported platform describes itself in its own package
(platforms/<key>/) and the rest of the app asks the registry instead of checking
`platform == "..."`. Adding a platform = a new package + one line in _ALL; removing one
= the reverse. Keys are stored in the config, so they never change.

Import rule: platforms/<key>/__init__.py imports only .base and core.i18n, so the
registry loads without Qt or network modules (core.config and chat.models use it)."""
from __future__ import annotations

from . import kick, twitch, youtube
from .base import Platform

_ALL = (twitch.PLATFORM, kick.PLATFORM, youtube.PLATFORM)  # order = order in the UI
_REGISTRY: dict[str, Platform] = {p.key: p for p in _ALL}
KEYS: tuple[str, ...] = tuple(_REGISTRY)


def all_platforms() -> tuple[Platform, ...]:
    return _ALL


def get_platform(key: str) -> Platform:
    """For keys that come from KEYS or the validated config; KeyError otherwise."""
    return _REGISTRY[key]


def find_platform(key: str) -> Platform | None:
    """For keys from outside (old logs, foreign data, messages): None if unknown."""
    return _REGISTRY.get(key)


def display_name(key: str) -> str:
    """Display name; the key itself for anything unknown."""
    p = _REGISTRY.get(key)
    return p.name if p else key


def favicons() -> dict[str, list[str]]:
    return {p.key: list(p.favicons) for p in _ALL}

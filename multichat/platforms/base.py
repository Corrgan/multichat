# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""What a platform package provides. Kept apart from the registry so the packages can
import it without loading the registry (no half-initialised parent package)."""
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

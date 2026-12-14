# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Kick: what the rest of the app needs to know about it (frozen since 2026-12-09:
no new features; removing Kick = this package + its line in platforms/__init__.py)."""
from __future__ import annotations

import re
from urllib.parse import quote

from ...core.i18n import _
from ..base import Platform

_KICK_RE = re.compile(r"^(?:(?:https?://)?(?:www\.)?kick\.com/)?@?([a-z0-9_-]{1,64})/?$")


def kick_channel(value: str) -> str:
    """Kick slug from a name or kick.com URL; ValueError if invalid."""
    m = _KICK_RE.match(value.strip().lower())
    if not m:
        raise ValueError(f"invalid Kick channel name: {value!r}")
    return m.group(1)


def _profile(user: str, _user_id: str) -> str | None:
    return "https://kick.com/" + quote(user.lower(), safe="")


def _runtime():
    from . import runtime
    return runtime


PLATFORM = Platform(
    key="kick", name="Kick", color="#53FC18", tag="KI",
    favicons=("https://kick.com/favicon.ico", "https://www.google.com/s2/favicons?domain=kick.com&sz=32"),
    dev_console="https://kick.com/settings/developer",
    channel=kick_channel, profile=_profile, placeholder=lambda: _("Channel name"),
    runtime=_runtime, live_every=120, marks_first_chat=False,
    ffz_bttv=False, lists_chatters=False, video_ytdl=False,
    emote_hosts=(("files.kick.com", "Kick"),),
    web_cookies=("kick.com", None),
    web_login_cookie="session_token", web_name_cookie=None,
)

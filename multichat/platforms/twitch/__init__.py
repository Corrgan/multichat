# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Twitch: what the rest of the app needs to know about it."""
from __future__ import annotations

import re
from urllib.parse import quote

from ...core.i18n import _
from ..base import Platform

_NAME_RE = re.compile(r"[#@]?([a-z0-9_]{1,25})/?")
# as copied from the browser: a channel's page or one of its tabs, the chat in a window of its own, the moderator view
_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?twitch\.tv/"
    r"(?:(?:popout/moderator|popout|embed|moderator)/(?=[a-z0-9_]))?[#@]?([a-z0-9_]{1,25})"
    r"(?:/(?:chat|home|about|schedule|videos|clips))?/?(?:[?#].*)?")


def twitch_channel(value: str) -> str:
    """Twitch login from a name, #name or twitch.tv URL; ValueError if invalid."""
    text = value.strip().lower()
    m = _NAME_RE.fullmatch(text) or _URL_RE.fullmatch(text)
    if not m:
        raise ValueError(f"invalid Twitch channel name: {value!r}")
    return m.group(1)


def _profile(user: str, _user_id: str) -> str | None:
    return "https://www.twitch.tv/" + quote(user.lower(), safe="")


def _runtime():
    from . import runtime
    return runtime


PLATFORM = Platform(
    key="twitch", name="Twitch", color="#9146FF", tag="TW",
    favicons=("https://www.twitch.tv/favicon.ico", "https://www.google.com/s2/favicons?domain=twitch.tv&sz=32"),
    dev_console="https://dev.twitch.tv/console/apps",
    channel=twitch_channel, profile=_profile, placeholder=lambda: _("Channel name"),
    runtime=_runtime, live_every=30, marks_first_chat=True,
    ffz_bttv=True, lists_chatters=True, video_ytdl=False,
    emote_hosts=(("static-cdn.jtvnw.net/bits", "Twitch Cheer"), ("static-cdn.jtvnw.net", "Twitch")),
    web_cookies=(".twitch.tv", frozenset({"auth-token", "unique_id", "login", "persistent"})),
    web_login_cookie="auth-token", web_name_cookie="login",
)

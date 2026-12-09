# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""YouTube: what the rest of the app needs to know about it."""
from __future__ import annotations

from urllib.parse import quote

from ...core.i18n import _
from ..base import Platform


def youtube_channel(value: str) -> str:
    """@handle, channel/video URL or video ID – kept as entered (resolved when connecting)."""
    return value.strip()


def _profile(_user: str, user_id: str) -> str | None:
    return "https://www.youtube.com/channel/" + quote(user_id, safe="") if user_id else None


def _runtime():
    from . import runtime
    return runtime


PLATFORM = Platform(
    key="youtube", name="YouTube", color="#FF0000", tag="YT",
    favicons=("https://www.youtube.com/favicon.ico", "https://www.google.com/s2/favicons?domain=youtube.com&sz=32"),
    dev_console="https://console.cloud.google.com/apis/credentials",
    channel=youtube_channel, profile=_profile, placeholder=lambda: _("@channel – or video URL"),
    runtime=_runtime, live_every=120, marks_first_chat=False,
    ffz_bttv=False, lists_chatters=False, video_ytdl=True,
    emote_hosts=(("yt3.ggpht.com", "YouTube"), ("googleusercontent.com", "YouTube")),
    web_cookies=(".youtube.com", None),
    web_login_cookie="SAPISID", web_name_cookie=None,
)

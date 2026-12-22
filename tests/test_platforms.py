# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""The platform registry: complete entries, stable keys, same links and channel rules as before."""
import re

import pytest

from multichat import platforms
from multichat.chat.models import ChatMessage
from multichat.ui.groups import normalize_channel
from multichat.ui.moderation.util import profile_url


def test_keys_and_order_are_stable():
    # keys are stored in the config and in logs, the order is the order in the UI
    assert platforms.KEYS == ("twitch", "kick", "youtube")
    assert [p.key for p in platforms.all_platforms()] == list(platforms.KEYS)


@pytest.mark.parametrize("key", platforms.KEYS)
def test_every_platform_is_complete(key):
    p = platforms.get_platform(key)
    assert p.name and re.fullmatch(r"#[0-9A-Fa-f]{6}", p.color) and len(p.tag) == 2
    assert p.favicons and all(u.startswith("https://") for u in p.favicons)
    assert p.dev_console.startswith("https://")
    assert p.placeholder()


def test_display_name_falls_back_to_the_key():
    assert platforms.display_name("youtube") == "YouTube"
    assert platforms.display_name("unknown") == "unknown"


def test_profile_links():
    def url(platform, user="Some_User", user_id="UC123"):
        u = profile_url(ChatMessage(platform, "chan", user, "hi", user_id=user_id))
        return u.toString() if u else None
    assert url("twitch") == "https://www.twitch.tv/some_user"
    assert url("kick") == "https://kick.com/some_user"
    assert url("youtube") == "https://www.youtube.com/channel/UC123"
    assert url("youtube", user_id="") is None
    assert url("unknown") is None
    assert url("twitch", user="a/b?c") == "https://www.twitch.tv/a%2Fb%3Fc"  # never a path or query


def test_channel_rules():
    ch = {k: platforms.get_platform(k).channel for k in platforms.KEYS}
    assert ch["twitch"]("https://m.twitch.tv/Chan_1/") == "chan_1"
    assert ch["kick"]("https://kick.com/@Some-Chan") == "some-chan"
    assert ch["youtube"]("  https://youtu.be/abc  ") == "https://youtu.be/abc"
    for bad in ("bad name", "../x", "a" * 26):
        with pytest.raises(ValueError):
            ch["twitch"](bad)
    for bad in ("bad name", "../../api", "a" * 65, "kick.com/a/b"):
        with pytest.raises(ValueError):
            ch["kick"](bad)


@pytest.mark.parametrize("address", [
    "chan_1", "#Chan_1", "@chan_1", "twitch.tv/chan_1", "twitch.tv/@chan_1", "https://www.twitch.tv/Chan_1/",
    "https://www.twitch.tv/chan_1?referrer=raid&x=1", "https://www.twitch.tv/chan_1/?sr=a#top",
    "https://www.twitch.tv/chan_1/videos?filter=archives&sort=time", "twitch.tv/chan_1/about", "twitch.tv/chan_1/schedule",
    "https://www.twitch.tv/popout/chan_1/chat?popout=", "https://www.twitch.tv/popout/moderator/chan_1/chat",
    "https://www.twitch.tv/moderator/chan_1", "https://www.twitch.tv/embed/chan_1/chat?parent=example.org"])
def test_twitch_addresses(address):
    assert platforms.get_platform("twitch").channel(address) == "chan_1"


@pytest.mark.parametrize("address", [
    "https://www.twitch.tv/videos/2345678901", "https://www.twitch.tv/directory/category/just-chatting",
    "https://www.twitch.tv/", "https://www.twitch.tv/?no=1", "chan_1?x=1", "chan_1/videos", "https://evil.example/chan_1",
    "https://twitch.tv.example/chan_1", "https://www.twitch.tv/chan_1/unknown/page", "popout/chan_1/chat"])
def test_no_twitch_channel(address):
    with pytest.raises(ValueError):
        platforms.get_platform("twitch").channel(address)


def test_unknown_platform():
    assert platforms.find_platform("tiktok") is None
    with pytest.raises(KeyError):  # channel rows only exist for KEYS – an unknown key is a bug, not input
        normalize_channel("tiktok", "chan")


@pytest.mark.parametrize("key", platforms.KEYS)
def test_every_platform_has_its_behaviour(key):
    p = platforms.get_platform(key)
    rt = p.runtime()
    assert callable(rt.run_chat) and callable(rt.live) and isinstance(rt.Account, type)
    assert p.live_every > 0 and p.web_cookies[0] and p.web_login_cookie


def test_registry_loads_without_qt_or_network_modules():
    import subprocess
    import sys
    code = ("import sys, multichat.platforms, multichat.core.config; "
            "bad = [m for m in ('PyQt6', 'aiohttp', 'websockets', 'yt_dlp') if m in sys.modules]; "
            "print(','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == ""


def test_capabilities_match_the_old_special_cases():
    # what used to be `platform == "..."` in the app – the registry must say the same
    caps = {k: (p.marks_first_chat, p.ffz_bttv, p.lists_chatters, p.video_ytdl, p.live_every)
            for k in platforms.KEYS for p in [platforms.get_platform(k)]}
    assert caps == {
        "twitch": (True, True, True, False, 30),
        "kick": (False, False, False, False, 120),
        "youtube": (False, False, False, True, 120),
    }


def test_user_card_login_rule_per_account():
    # Kick's user info is public; Twitch and YouTube need the login (old `platform != "kick"`)
    needs = {k: platforms.get_platform(k).runtime().Account.user_info_needs_login for k in platforms.KEYS}
    assert needs == {"twitch": True, "kick": False, "youtube": True}


def test_native_polls_match_the_old_special_cases():
    # Twitch: up to 5 options, read every 5 s; YouTube: up to 4, every 20 s; Kick: no own polls
    acc = {k: platforms.get_platform(k).runtime().Account for k in platforms.KEYS}
    assert {k: (a.native_poll_max, a.native_poll_every) for k, a in acc.items()} == {
        "twitch": (5, 5), "kick": (0, 0), "youtube": (4, 20)}
    assert acc["twitch"].native_poll_texts()["too_many"] == "Twitch polls have at most 5 options"
    assert acc["kick"].native_poll_texts() == {}


def test_twitch_refuses_bets_in_your_own_channel():
    from types import SimpleNamespace as NS

    refusal = platforms.get_platform("twitch").runtime().vote_refusal
    web, account = NS(name=lambda _p: "Corrgan"), NS(owns=lambda channel: channel == "mine")
    assert refusal(NS(kind="prediction", channel="corrgan"), web, account)
    assert refusal(NS(kind="prediction", channel="mine"), web, account)  # the app login's channel
    assert refusal(NS(kind="prediction", channel="other"), web, account) == ""
    assert refusal(NS(kind="poll", channel="corrgan"), web, account) == ""
    assert not hasattr(platforms.get_platform("kick").runtime(), "vote_refusal")


def test_web_vote_requests_per_platform():
    from types import SimpleNamespace as NS

    calls = []
    web = NS(twitch_poll=lambda *a: calls.append(("tp", *a)), twitch_prediction=lambda *a: calls.append(("tb", *a)),
             youtube_poll=lambda *a: calls.append(("yp", *a)))
    rt = {k: platforms.get_platform(k).runtime() for k in platforms.KEYS}
    rt["twitch"].web_vote(web, NS(kind="poll", id="p1", channel="c"), "o1", 0, 0)
    rt["twitch"].web_vote(web, NS(kind="prediction", id="e1", channel="c"), "o2", 1, 50)
    rt["youtube"].web_vote(web, NS(kind="poll", id="y1", channel="v"), "x", 2, 0)
    assert rt["youtube"].web_vote(web, NS(kind="prediction", id="y2", channel="v"), "x", 0, 9) is None
    assert calls == [("tp", "p1", "o1"), ("tb", "e1", "o2", 50), ("yp", "v", "y1", 2)]


def test_the_docs_name_all_scopes_and_cookies():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    guide = (root / "docs" / "LOGIN.md").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    for key in platforms.KEYS:
        platform = platforms.get_platform(key)
        for scope in platform.runtime().Account.scopes.split():
            assert f"`{scope}`" in guide, scope
        domain, names = platform.web_cookies
        for name in names or ():
            assert f"`{name}`" in readme, name
        if names is None:  # all of the site's cookies are kept – the README must say so
            assert domain.lstrip(".") in readme.split("**all** cookies of", 1)[1].splitlines()[0]

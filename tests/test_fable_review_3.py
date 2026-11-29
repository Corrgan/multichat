# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Third Fable review (29.11.2026): one regression test per fixed finding."""


def test_f2_bare_lowercase_11_char_name_is_a_channel():
    from multichat.chat.youtube import youtube_target
    # 11 lowercase letters looked like a video ID before
    assert youtube_target("handofblood") == ("channel", "https://www.youtube.com/@handofblood")
    # real video IDs (digit, capital, "-" or "_") stay videos
    assert youtube_target("dQw4w9WgXcQ") == ("video", "dQw4w9WgXcQ")
    assert youtube_target("abcdefghij-") == ("video", "abcdefghij-")
    assert youtube_target("gronkh") == ("channel", "https://www.youtube.com/@gronkh")


def test_f3_tag_unescape_is_one_pass():
    from multichat.chat.twitch import _parse_tags
    # escaped backslash followed by "s" must stay a backslash + "s", not become a space
    assert _parse_tags(r"reply-parent-msg-body=C:\\system32\sdir")["reply-parent-msg-body"] == "C:\\system32 dir"
    assert _parse_tags(r"a=x\:y\sz")["a"] == "x;y z"
    assert _parse_tags("a=line\\nbreak\\r")["a"] == "line\nbreak\r"
    assert _parse_tags("a=unknown\\qescape")["a"] == "unknownqescape"
    assert _parse_tags("a=trailing\\")["a"] == "trailing"


def test_f1_kick_key_rejections_back_off_after_a_full_round():
    from multichat.chat import kick
    from multichat.chat.models import Backoff
    backoff = Backoff(first=10)
    rounds = len(kick.KICK_PUSHER_FALLBACKS) + 1
    # while there are untried keys: quick 1 s retries
    assert [kick._rejected_delay(n, backoff) for n in range(1, rounds + 1)] == [1] * rounds
    # after every key failed once: the normal backoff (≥ ~10 s, growing) instead of hammering every second
    first = kick._rejected_delay(rounds + 1, backoff)
    second = kick._rejected_delay(rounds + 2, backoff)
    assert first >= 8 and second > first

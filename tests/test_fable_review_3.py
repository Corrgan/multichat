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
    from multichat.chat.models import Backoff
    from multichat.platforms.kick import chat as kick
    backoff = Backoff(first=10)
    rounds = len(kick.KICK_PUSHER_FALLBACKS) + 1
    # while there are untried keys: quick 1 s retries
    assert [kick._rejected_delay(n, backoff) for n in range(1, rounds + 1)] == [1] * rounds
    # after every key failed once: the normal backoff (≥ ~10 s, growing) instead of hammering every second
    first = kick._rejected_delay(rounds + 1, backoff)
    second = kick._rejected_delay(rounds + 2, backoff)
    assert first >= 8 and second > first


def test_f4_cancelled_oauth_login_shows_a_failure_page(tmp_path, monkeypatch):
    import asyncio
    import time
    import urllib.error
    import urllib.request
    from urllib.parse import parse_qs, urlparse

    import aiohttp
    import pytest

    from multichat.accounts import FileBackend, SecretStore, TwitchAccount, oauth

    seen = {}

    def fake_open(url):
        q = parse_qs(urlparse(url).query)
        time.sleep(0.2)
        try:
            urllib.request.urlopen(f"{oauth.REDIRECT_URI}?error=access_denied&error_description=%3Cb%3Enope%3C%2Fb%3E"
                                   f"&state={q['state'][0]}")
        except urllib.error.HTTPError as e:
            seen["status"], seen["body"] = e.code, e.read().decode()
        return True

    monkeypatch.setattr(oauth.webbrowser, "open", fake_open)

    async def main():
        async with aiohttp.ClientSession() as session:
            tw = TwitchAccount(SecretStore("tokens", FileBackend(tmp_path)), lambda p: ("CID", "SECRET"), lambda: session)
            with pytest.raises(oauth.ApiError):
                await tw.login()

    asyncio.run(main())
    assert seen["status"] == 400
    assert "Login failed" in seen["body"] and "Logged in" not in seen["body"]
    assert "&lt;b&gt;nope&lt;/b&gt;" in seen["body"] and "<b>nope</b>" not in seen["body"]  # provider text is escaped


def test_f5_failed_eventsub_subscription_is_retried(monkeypatch):
    import asyncio

    from test_twitch_eventsub import SUBSCRIPTIONS, FakeAccount, es, run

    from multichat.accounts.oauth import ApiError

    class Flaky(FakeAccount):
        failed = 0

        async def request(self, method, url, **kw):
            body = kw["json"]
            if body["type"] == "channel.follow" and body["condition"]["broadcaster_user_id"] == "20" and not self.failed:
                self.failed += 1
                self.posts.append(body)
                raise ApiError("Twitch (503): unavailable", status=503)
            return await super().request(method, url, **kw)

    async def scenario(h):
        h.prepare(es.EVENTSUB_URL).welcome("S1")
        # every type once + one retry of the failed follow subscription on the next round
        await h.until(lambda: len(h.account.posts) == len(SUBSCRIPTIONS) + 2, "retry of the failed subscription")
        await asyncio.sleep(0.1)
        assert len(h.account.posts) == len(SUBSCRIPTIONS) + 2  # successful ones are not repeated
        assert h.client.covers("modchan", "channel.follow")

    run(scenario, monkeypatch, account=Flaky())


def test_f6_ended_youtube_video_backs_off():
    from multichat.chat.youtube import _ended_delay
    assert [_ended_delay(n) for n in range(6)] == [15, 30, 60, 120, 120, 120]

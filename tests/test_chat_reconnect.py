# SPDX-License-Identifier: GPL-3.0-or-later
"""Twitch and Kick chat get back after the server asks for it, the network fails or Kick's Pusher key is
refused. Fake sockets; waits are recorded, not slept."""
import asyncio
import json

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from multichat.chat import models, twitch
from multichat.platforms.kick import chat as kick


class Socket:
    """Sends these frames, then raises `end` (default: the app is closed)."""

    def __init__(self, frames=(), end=asyncio.CancelledError):
        self.frames, self.end, self.sent = frames, end, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def send(self, data):
        self.sent.append(data)

    async def __aiter__(self):
        for frame in self.frames:
            yield frame
        raise self.end


def drive(monkeypatch, module, run, *connections):
    """Runs the chat over these connections (a Socket, or an error from connect). → (URLs, waits, statuses,
    messages)"""
    pending, urls, waits, statuses, got = list(connections), [], [], [], []

    def connect(url, **_kw):
        urls.append(url)
        item = pending.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    real = asyncio.sleep

    async def sleep(seconds):
        waits.append(seconds)
        await real(0)

    monkeypatch.setattr(module.websockets, "connect", connect)
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    monkeypatch.setattr(models.random, "uniform", lambda a, b: 1.0)  # no scatter

    async def main():
        await asyncio.wait_for(run("somechannel", got.append, lambda _p, text, **kw: statuses.append(text.format(**kw))), 5)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main())
    assert not pending
    return urls, waits, statuses, got


def line(text):
    return f":troll!troll@troll.tmi.twitch.tv PRIVMSG #somechannel :{text}\r\n"


def test_twitch_reconnects_when_asked_to(monkeypatch):
    first = Socket([line("before"), ":tmi.twitch.tv RECONNECT\r\n" + line("not read any more")])
    second = Socket([line("after")])
    urls, waits, statuses, got = drive(monkeypatch, twitch, twitch.run_twitch, first, second)
    assert len(urls) == 2 and waits == [5] and [m.text for m in got] == ["before", "after"]
    assert "JOIN #somechannel" in second.sent  # joined again, not just connected
    assert "error: Twitch requested a reconnect – retrying in 5 s" in statuses
    assert statuses[-1] == "connected (#somechannel)"


def test_twitch_keeps_trying_without_a_network(monkeypatch):
    urls, waits, statuses, got = drive(monkeypatch, twitch, twitch.run_twitch,
                                       OSError("Network is unreachable"), OSError("Network is unreachable"),
                                       Socket([line("back")]))
    assert len(urls) == 3 and waits == [5, 10] and [m.text for m in got] == ["back"]
    assert "error: Network is unreachable – retrying in 10 s" in statuses and statuses[-1].startswith("connected")


CONFIRMED = json.dumps({"event": "pusher_internal:subscription_succeeded", "channel": "chatrooms.1.v2"})
REFUSED_KEY = json.dumps({"event": "pusher:error", "data": {"code": 4001, "message": "App key not in this cluster"}})
NEW_KEY, OLD_KEY = ("a" * 20, "eu"), ("b" * 20, "us2")


def chat_event(text):
    return json.dumps({"event": "App\\Events\\ChatMessageEvent", "channel": "chatrooms.1.v2",
                       "data": json.dumps({"id": "m1", "content": text, "sender": {"id": 2, "username": "viewer"}})})


@pytest.fixture
def kick_site(monkeypatch):
    """The real choice of the Pusher key; Kick itself no longer tells one (only the built-in fallbacks)."""
    from curl_cffi import requests as cf

    monkeypatch.setattr(kick, "_fetch_kick_channel", lambda slug: (1, "2", None))
    monkeypatch.setattr(kick, "_kick_pusher_bad", set())
    monkeypatch.setattr(kick, "KICK_PUSHER_FALLBACKS", [NEW_KEY, OLD_KEY])

    def down(*_a, **_kw):
        raise cf.exceptions.ConnectionError("down")

    monkeypatch.setattr(cf, "post", down)


def keys(urls):
    return [url.split("/app/")[1].split("?")[0] for url in urls]


@pytest.mark.parametrize("refused", [
    Socket([REFUSED_KEY]),  # said in a message …
    Socket(end=ConnectionClosedError(Close(4001, "refused"), None)),  # … or by closing at once
], ids=["message", "close code"])
def test_kick_tries_the_next_key_when_one_is_refused(monkeypatch, kick_site, refused):
    urls, waits, statuses, got = drive(monkeypatch, kick, kick.run_kick, refused,
                                       Socket([CONFIRMED, chat_event("hello")]))
    assert keys(urls) == [NEW_KEY[0], OLD_KEY[0]]
    assert waits == [1]  # not the usual 10 s: there is another key to try
    assert "key rejected – trying the next one …" in statuses and statuses[-1] == "connected (somechannel)"
    assert [m.text for m in got if hasattr(m, "msg_id")] == ["hello"]


def test_kick_backs_off_once_every_key_was_refused(monkeypatch, kick_site):
    urls, waits, _statuses, _got = drive(monkeypatch, kick, kick.run_kick,
                                         *(Socket([REFUSED_KEY]) for _ in range(5)), Socket([CONFIRMED]))
    assert keys(urls)[:4] == [NEW_KEY[0], OLD_KEY[0], NEW_KEY[0], OLD_KEY[0]]  # starts over, never gives up
    assert waits == [1, 1, 1, 10, 20]  # not once a second for ever


def test_kick_keeps_the_key_after_a_lost_connection(monkeypatch, kick_site):
    """An ordinary break (network, server restart) says nothing about the key."""
    urls, waits, statuses, _got = drive(monkeypatch, kick, kick.run_kick,
                                        Socket([CONFIRMED], end=ConnectionClosedError(Close(1011, "restart"), None)),
                                        OSError("Network is unreachable"), Socket([CONFIRMED]))
    assert keys(urls) == [NEW_KEY[0]] * 3 and waits == [10, 20] and statuses[-1] == "connected (somechannel)"


def test_kick_answers_pings_and_survives_garbage(monkeypatch, kick_site):
    socket = Socket(["not json", "[1]", json.dumps({"event": "pusher:ping"}), CONFIRMED, chat_event("still here")])
    urls, waits, _statuses, got = drive(monkeypatch, kick, kick.run_kick, socket)
    assert len(urls) == 1 and waits == [] and [m.text for m in got if hasattr(m, "msg_id")] == ["still here"]
    assert json.loads(socket.sent[-1]) == {"event": "pusher:pong", "data": {}}


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, {"data": {"connection": {"app_key": "c" * 20, "cluster": "mt1"}}}, ("c" * 20, "mt1")),
    (200, {"data": [{"app_key": "c" * 20, "cluster": "evil.example/x"}]}, NEW_KEY),  # would go into the host name
    (200, {"app_key": "c" * 20 + "@evil.example", "cluster": "us2"}, NEW_KEY),
    (403, {"app_key": "c" * 20}, NEW_KEY),
], ids=["new key", "bad cluster", "bad key", "refused"])
def test_the_pusher_key_kick_names(monkeypatch, kick_site, status, body, expected):
    from types import SimpleNamespace

    from curl_cffi import requests as cf

    monkeypatch.setattr(cf, "post", lambda *_a, **_kw: SimpleNamespace(status_code=status, text=json.dumps(body),
                                                                       json=lambda: body))
    assert kick._fetch_kick_pusher_creds() == expected

# SPDX-License-Identifier: GPL-3.0-or-later
"""A server that closes the connection in good order gets the same growing, scattered delay as an error."""
import asyncio
import json
import types

import pytest

from multichat.chat import models, twitch, twitch_hermes
from multichat.platforms.kick import chat as kick


class Socket:
    """Accepts everything and is closed by the server (code 1000) after `held` seconds of the fake clock."""

    def __init__(self, clock, held, frames=()):
        self.clock, self.held, self.frames = clock, held, frames

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def send(self, _data):
        pass

    async def __aiter__(self):
        for frame in self.frames:
            yield frame
        self.clock[0] += self.held


CONFIRMED = json.dumps({"event": "pusher_internal:subscription_succeeded", "channel": "chatrooms.1.v2"})


def delays_of(monkeypatch, module, run, held, frames=()):
    """The waits between len(held) connections that lasted held[i] seconds each."""
    clock, waits, held = [1000.0], [], list(held)
    monkeypatch.setattr(models, "time", types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    monkeypatch.setattr(models.random, "uniform", lambda a, b: b)  # the scatter: always its upper end
    monkeypatch.setattr(module.websockets, "connect", lambda *_a, **_k: Socket(clock, held.pop(0), frames))
    monkeypatch.setattr(kick, "_fetch_kick_channel", lambda slug: (1, "2", None))
    monkeypatch.setattr(kick, "_fetch_kick_pusher_creds", lambda: ("key", "us2"))
    real = asyncio.sleep

    async def sleep(seconds):
        waits.append(seconds)
        await real(0)
        if not held:
            raise asyncio.CancelledError

    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    statuses = []
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run("somechannel", lambda ev: None, lambda p, t, **kw: statuses.append(t.format(**kw))))
    return waits, statuses


@pytest.mark.parametrize(("module", "run", "frames", "expected"), [
    (twitch, twitch.run_twitch, (), [6, 12, 23, 6]),
    (kick, kick.run_kick, (CONFIRMED,), [12, 23, 46, 12]),
], ids=["twitch", "kick"])
def test_clean_close_waits_and_a_stable_connection_starts_small(monkeypatch, module, run, frames, expected):
    waits, statuses = delays_of(monkeypatch, module, run, [1, 1, 1, 3600], frames)
    assert waits == expected  # 5/10/20 s and 10/20/40 s, scattered; small again after the hour
    assert "closed the connection – retrying in" in statuses[-1]


def test_hermes_asking_to_reconnect_at_once_gets_a_delay(monkeypatch):
    clock, waits, connects = [1000.0], [], []
    monkeypatch.setattr(models.random, "uniform", lambda a, b: 1.0)

    class HermesSocket:
        def __init__(self):
            self.frames = [{"type": "welcome", "welcome": {"keepaliveSec": 10}}, {"type": "reconnect"}]

        async def send(self, _data):
            pass

        async def recv(self):
            frame = self.frames.pop(0)
            if frame["type"] == "reconnect" and len(connects) == 3:
                clock[0] += 3600  # this one held
            return json.dumps(frame)

        async def close(self):
            pass

    async def connect(_url):
        connects.append(len(waits))
        if len(connects) == 5:
            raise asyncio.CancelledError
        return HermesSocket()

    async def sleep(seconds, real=asyncio.sleep):
        waits.append(seconds)
        await real(0)

    async def lookup(_login):
        return "1"

    for module in (models, twitch_hermes):
        monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    monkeypatch.setattr(twitch_hermes.asyncio, "sleep", sleep)
    client = twitch_hermes.HermesClient(lambda: {"twitch:a": "a"}, lambda ev, key: None, lambda *_: False, lambda: None,
                                        connect, lookup)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(client.run())
    # waits before each connection: none, one, two – and none after the one that held, as before
    assert connects == [0, 1, 2, 2, 3] and waits == [5, 10, 5]

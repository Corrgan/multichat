# SPDX-License-Identifier: GPL-3.0-or-later
"""Kick: a second poll with the same title is shown, and a refused chat subscription doesn't stay unnoticed."""
import asyncio
import json
import types

import pytest

from multichat.platforms.kick import chat as kick
from multichat.platforms.kick import events


@pytest.fixture
def poll(monkeypatch):
    """poll(remaining, at) → whether this update shows a line; `at`: seconds on the clock."""
    clock = [0.0]
    monkeypatch.setattr(events, "time", types.SimpleNamespace(time=lambda: 1000 + clock[0]))
    events._polls_shown.clear()

    def update(remaining=None, at=0.0, title="Next game?"):
        clock[0] = at
        data = {"title": title, "options": [{"label": "A"}, {"label": "B"}]}
        if remaining is not None:
            data["remaining"] = remaining
        return events.kick_notice("App\\Events\\PollUpdateEvent", {"poll": data}, "slug") is not None

    yield update
    events._polls_shown.clear()


def test_same_title_after_the_end_is_a_new_poll(poll):
    assert poll(30) and not poll(29, 1) and not poll(0, 30)  # one line, however many votes
    assert poll(60, 31) and not poll(59, 32)


def test_same_title_when_the_end_never_came(poll):
    assert poll(30) and not poll(1, 30)  # updates may come late
    assert poll(30, 600)


def test_poll_seen_first_when_it_was_over(poll):
    assert poll(0) and not poll(0, 1)
    assert poll(30, 60)


def test_poll_without_a_time_is_shown_once(poll):
    assert poll() and not poll(at=5000)
    assert poll(title="Another?")


def run(monkeypatch, frames):
    """run_kick on a connection that sends these frames and then stays silent, until it waits to reconnect."""
    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def send(self, _data):
            pass

        async def __aiter__(self):
            for f in frames:
                yield json.dumps(f)
            await asyncio.Event().wait()

    statuses = []

    async def sleep(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(kick, "_fetch_kick_channel", lambda slug: (1, "2", 3))
    monkeypatch.setattr(kick, "_fetch_kick_pusher_creds", lambda: ("key", "us2"))
    monkeypatch.setattr(kick.websockets, "connect", lambda url: Socket())
    monkeypatch.setattr(kick.asyncio, "sleep", sleep)
    monkeypatch.setattr(kick, "SUBSCRIBE_TIMEOUT", 0.2, raising=False)

    async def main():
        await asyncio.wait_for(kick.run_kick("somechannel", lambda ev: None,
                                             lambda p, t, **kw: statuses.append(t.format(**kw))), 1)

    with pytest.raises((asyncio.CancelledError, asyncio.TimeoutError)) as end:
        asyncio.run(main())
    return statuses, end.type is asyncio.CancelledError


def refused(channel):
    return {"event": "pusher:subscription_error", "channel": channel, "data": {"type": "AuthError", "status": 403}}


CONFIRMED = {"event": "pusher_internal:subscription_succeeded", "channel": "chatrooms.1.v2"}


def test_refused_chat_subscription_is_an_error_and_tried_again(monkeypatch):
    statuses, reconnects = run(monkeypatch, [refused("chatrooms.1.v2")])
    assert reconnects and statuses[-1].startswith("error: Kick refused the chat subscription – retrying in")


def test_unconfirmed_chat_subscription_is_an_error(monkeypatch):
    statuses, reconnects = run(monkeypatch, [{"event": "pusher_internal:subscription_succeeded", "channel": "channel_3"}])
    assert reconnects and statuses[-1].startswith("error: Kick did not confirm the chat subscription – retrying in")


def test_refused_extra_topic_and_silence_after_the_confirmation_are_fine(monkeypatch):
    statuses, reconnects = run(monkeypatch, [CONFIRMED, refused("predictions-channel-3")])
    assert not reconnects and statuses[-1] == "connected (somechannel)"

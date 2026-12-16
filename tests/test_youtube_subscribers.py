# SPDX-License-Identifier: GPL-3.0-or-later
"""YouTube new-subscriber alerts: first answer only marks, new ones alert, quota errors stop it."""
import asyncio

from multichat.accounts.oauth import ApiError
from multichat.chat.youtube_subscribers import SubscriberWatch


class FakeAccount:
    logged_in = True

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    async def recent_subscribers(self, limit=10):
        self.calls += 1
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def watch(acc, enabled=True, connected=True):
    out = []
    w = SubscriberWatch(acc, lambda: {"youtube:abc": "abc"} if connected else {},
                        lambda ev, key: out.append((key, ev)), lambda: enabled)
    return w, out


def test_first_start_no_alerts_then_new_subscriber():
    acc = FakeAccount([("U2", "Bob"), ("U1", "Alice")], [("U2", "Bob"), ("U1", "Alice")],
                      [("U3", "Carol"), ("U2", "Bob"), ("U1", "Alice")])
    w, out = watch(acc)
    for _ in range(3):
        asyncio.run(w.poll())
    assert len(out) == 1
    key, ev = out[0]
    assert key == "youtube:abc" and (ev.event, ev.user, ev.user_id, ev.platform) == ("follow", "Carol", "U3", "youtube")


def test_quota_error_stops_for_the_session():
    acc = FakeAccount(ApiError("quota", status=403), [])
    w, out = watch(acc)
    asyncio.run(w.poll())
    asyncio.run(w.poll())
    assert acc.calls == 1 and w.stopped and not out


def test_other_errors_retry():
    acc = FakeAccount(ApiError("boom", status=500), [("U1", "Alice")])
    w, _out = watch(acc)
    asyncio.run(w.poll())
    asyncio.run(w.poll())
    assert acc.calls == 2 and not w.stopped


def test_setting_off_or_not_connected_asks_nothing():
    for kw in ({"enabled": False}, {"connected": False}):
        acc = FakeAccount([("U1", "Alice")])
        w, out = watch(acc, **kw)
        asyncio.run(w.poll())
        assert acc.calls == 0 and not out

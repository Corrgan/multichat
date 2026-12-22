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


class ListAccount:
    """Answers with the newest `limit` of the subscribers it has, like the API."""
    logged_in = True

    def __init__(self, user_id, *names):
        self.user_id, self.names, self.limits = user_id, list(names), []

    async def recent_subscribers(self, limit=10):
        self.limits.append(limit)
        return [(f"UC-{n}", n) for n in self.names[:limit]]


def test_an_older_subscriber_moving_up_is_not_new():
    acc = ListAccount("me", *(f"old{i}" for i in range(20)))  # newest first
    w, out = watch(acc)
    asyncio.run(w.poll())
    del acc.names[:3]  # three of the newest unsubscribe (or hide their subscriptions)
    asyncio.run(w.poll())
    acc.names.insert(0, "Carol")
    asyncio.run(w.poll())
    assert [ev.user for _key, ev in out] == ["Carol"]
    assert acc.limits == [50, 10, 10]


def test_another_account_starts_over_without_alerts():
    acc = ListAccount("me", "Alice")
    w, out = watch(acc)
    asyncio.run(w.poll())
    acc.user_id, acc.names = "other", ["Bob", "Carol"]  # logged in with another account
    asyncio.run(w.poll())
    assert not out and acc.limits == [50, 50]
    acc.names.insert(0, "Dave")
    asyncio.run(w.poll())
    assert [ev.user for _key, ev in out] == ["Dave"]


def test_answer_of_the_old_account_after_a_switch_is_dropped():
    acc = ListAccount("me", "Alice")
    w, out = watch(acc)
    asyncio.run(w.poll())
    answer = acc.recent_subscribers

    async def slow(limit=10):
        acc.names = ["Late"]
        found = await answer(limit)
        acc.user_id, acc.names, acc.recent_subscribers = "other", ["Bob"], answer
        return found

    acc.recent_subscribers = slow
    for _ in range(2):
        asyncio.run(w.poll())
    assert not out and w.seen == {"UC-Bob"}

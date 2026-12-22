# SPDX-License-Identifier: GPL-3.0-or-later
"""Your own polls and predictions: what the chats are told, the platforms' polls alongside, the bar
above the input, the overlay's group and the box above the chat. No platform is ever asked."""
import asyncio

import pytest
from test_gui import _wait_for, app, window  # noqa: F401 – offline fixtures

from multichat.accounts import ApiError
from multichat.chat.models import ChatMessage

CHANNELS = {"twitch": "corrgan", "kick": "corrgan", "youtube": "@corrgan"}
QUESTION, OPTIONS = "Pizza?", ["yes", "no"]
WITH_NUMBERS, WITHOUT = "Poll: Pizza? – !1 yes / !2 no", "Poll: Pizza? – yes / no"


@pytest.fixture
def own(window, monkeypatch):
    """The window with your channels of all platforms in the first group, logged in; w.sent gets what
    would be sent to the chats, w.chat(platform, user, text) is a chat message."""
    w = window
    w.sent = []
    for platform, channel in CHANNELS.items():
        w.panels[0].rows[platform].edit.setText(channel)
        account = w.accounts[platform]
        monkeypatch.setattr(type(account), "logged_in", property(lambda self: True))
        monkeypatch.setattr(type(account), "user_name", property(lambda self: "Corrgan"))

    async def send_to(platform, channel, text):
        w.sent.append((platform, text))

    monkeypatch.setattr(w, "send_to", send_to)

    def chat(platform, user, text):
        m = ChatMessage(platform, CHANNELS[platform], user, text, user_id=user)
        m.source = next(r.key() for r in w.panels[0].all_rows() if r.platform == platform)
        w.add_message(m)
        w._flush_messages()

    w.chat = chat
    return w


class Answer:
    """What a platform call answers, once the test gives it: a value or an exception."""

    def __init__(self, given=None):
        self.given, self.calls = given, []

    async def __call__(self, *args):
        self.calls.append(args)
        while self.given is None:
            await asyncio.sleep(0.002)
        if isinstance(self.given, Exception):
            raise self.given
        return self.given


@pytest.fixture
def at_once(own, monkeypatch):
    """Every platform answers before run() returns (it then calls back at once, not from the event loop)."""
    def run(coro, then=None, label=None, on_error=None, quiet=False):
        fut = asyncio.run_coroutine_threadsafe(coro, own.loop)
        fut.exception(3)
        own._on_result((then, label, on_error, "test", quiet), fut)

    monkeypatch.setattr(own, "run", run)


REFUSED = ApiError("Twitch (403): The broadcaster is not a partner or affiliate.", status=403)


def _announced(w, platform):
    return [text for p, text in w.sent if p == platform]


def test_refused_platform_poll_is_announced_with_numbers(own, app, monkeypatch):
    """The chat was told "yes / no" without !1, !2 before Twitch had refused the poll, and "Sent to
    Twitch" covered the error."""
    w, create = own, Answer()
    monkeypatch.setattr(w.accounts["twitch"], "create_poll", create)
    w.start_poll(QUESTION, OPTIONS, 0, announce=True, natives={"twitch"})
    assert w.poll_bar.isVisibleTo(w)  # the click shows at once
    _wait_for(app, lambda: create.calls and _announced(w, "kick") and _announced(w, "youtube"))
    assert _announced(w, "kick") == _announced(w, "youtube") == [WITH_NUMBERS]
    assert _announced(w, "twitch") == []  # not known yet how people vote there
    w.chat("twitch", "Early", "!2")
    w.chat("twitch", "Early", "!1")  # changed: still one vote
    assert w.poll.total == 0
    create.given = REFUSED
    _wait_for(app, lambda: _announced(w, "twitch") and "Sent to" in w.statusBar().currentMessage())
    assert _announced(w, "twitch") == [WITH_NUMBERS]
    assert w.poll.counts == [1, 0]  # the vote from before the answer isn't lost
    w.chat("twitch", "Late", "!2")
    w.chat("twitch", "Early", "!2")
    assert w.poll.counts == [0, 2]
    note = w.poll_bar.note
    assert note.isVisibleTo(w) and "not a partner or affiliate" in note.text() and "!1, !2" in note.text()
    w.end_poll()
    _wait_for(app, lambda: len(w.sent) == 6)
    assert len(_announced(w, "twitch")) == 2  # start and result
    w.start_poll(QUESTION, OPTIONS, 0, announce=False)
    assert not w.poll_bar.note.isVisibleTo(w)
    w.end_poll()


def test_accepted_platform_poll_is_announced_without_numbers(own, app, monkeypatch):
    w, create = own, Answer()
    monkeypatch.setattr(w.accounts["twitch"], "create_poll", create)
    monkeypatch.setattr(w.accounts["twitch"], "end_poll", Answer(("TERMINATED", [4, 0])))
    w.start_poll(QUESTION, OPTIONS, 0, announce=True, natives={"twitch"})
    w.chat("twitch", "Early", "!2")
    _wait_for(app, lambda: create.calls and _announced(w, "kick"))
    assert _announced(w, "twitch") == []
    create.given = "tp1"
    _wait_for(app, lambda: _announced(w, "twitch"))
    assert _announced(w, "twitch") == [WITHOUT] and not w.poll_bar.note.isVisibleTo(w)
    w.chat("twitch", "Late", "!2")
    assert w.poll.counts == [0, 0]  # people vote in the Twitch poll there
    w.end_poll()
    _wait_for(app, lambda: len(_announced(w, "twitch")) == 2)
    assert w.poll.counts == [4, 0]


def test_no_answer_for_long_lets_the_chat_vote_and_a_late_poll_ends(own, app, monkeypatch):
    from multichat.ui import poll as poll_ui

    w, create, end = own, Answer(), Answer(("TERMINATED", [0, 0]))
    monkeypatch.setattr(poll_ui, "NATIVE_WAIT_S", 0, raising=False)
    monkeypatch.setattr(w.accounts["twitch"], "create_poll", create)
    monkeypatch.setattr(w.accounts["twitch"], "end_poll", end)
    w.start_poll(QUESTION, OPTIONS, 0, announce=True, natives={"twitch"})
    w._poll_second()
    _wait_for(app, lambda: _announced(w, "twitch"))
    assert w.poll_bar.note.isVisibleTo(w) and "Twitch" in w.poll_bar.note.text()
    w.chat("twitch", "Viewer", "!2")
    create.given = "tp1"  # started after all: two ways to vote would count people twice
    _wait_for(app, lambda: end.calls)
    w._poll_second()
    assert end.calls == [("tp1",)] and _announced(w, "twitch") == [WITH_NUMBERS]
    assert w.poll.counts == [0, 1] and not w._native
    w.end_poll()


def test_poll_ended_before_the_platform_answered(own, app, monkeypatch):
    w, create, end = own, Answer(), Answer(("TERMINATED", [0, 0]))
    monkeypatch.setattr(w.accounts["twitch"], "create_poll", create)
    monkeypatch.setattr(w.accounts["twitch"], "end_poll", end)
    w.start_poll(QUESTION, OPTIONS, 0, announce=True, natives={"twitch"})
    w.chat("twitch", "Viewer", "!2")
    w.end_poll()
    assert w.poll.counts == [0, 1]
    create.given = "tp1"
    _wait_for(app, lambda: end.calls and len(w.sent) == 5)
    assert _announced(w, "twitch") == ["Poll ended: Pizza? – winner: no (1 votes) – yes 0% · no 100%"]


def test_answer_that_comes_at_once_is_announced_once(own, at_once, monkeypatch):
    w = own
    monkeypatch.setattr(w.accounts["twitch"], "create_poll", Answer(REFUSED))
    monkeypatch.setattr(w.accounts["youtube"], "create_poll", Answer(("chat1", "ym1")))
    monkeypatch.setattr(w.accounts["youtube"], "end_poll", Answer(("closed", [0, 0])))
    w.start_poll(QUESTION, OPTIONS, 0, announce=True, natives={"twitch", "youtube"})
    assert sorted(w.sent) == [("kick", WITH_NUMBERS), ("twitch", WITH_NUMBERS), ("youtube", WITHOUT)]
    assert w.poll_bar.note.isVisibleTo(w) and "affiliate" in w.poll_bar.note.text()
    w.end_poll()


class Helix:
    """Twitch's API for one prediction: status is where it stands at Twitch, None = unknown there."""

    def __init__(self, status):
        self.status, self.patches, self.down = status, [], False

    async def __call__(self, method, url, **kw):
        if self.down:
            raise OSError("no network")
        if method == "POST":
            return {"data": [{"id": "pr1", "outcomes": [{"id": "o1"}, {"id": "o2"}]}]}
        if method == "PATCH":
            self.patches.append(kw["json"]["status"])
            if self.status != "ACTIVE" and (self.status != "LOCKED" or self.patches[-1] == "LOCKED"):
                raise ApiError("Twitch (400): the prediction has already ended", status=400)
            self.status = self.patches[-1]
            return None
        assert (method, kw["params"]["id"]) == ("GET", "pr1")
        return {"data": [{"id": "pr1", "status": self.status}] if self.status else []}


@pytest.fixture
def bet(own, app, monkeypatch):
    helix = own.helix = Helix("ACTIVE")
    monkeypatch.setattr(own.accounts["twitch"], "request", helix)
    own.start_prediction("Boss?", ["Ja", "Nein"], 120)
    _wait_for(app, lambda: own.prediction is not None)
    return own


def _buttons(w):
    return [b.text() for b in w.prediction_bar.buttons]


@pytest.mark.parametrize("status", ["RESOLVED", "CANCELED", None])
@pytest.mark.parametrize("button", [0, 1, 3])  # lock, winner, cancel
def test_prediction_that_ended_unnoticed_goes_with_the_next_click(bet, app, status, button):
    """Ended on the website while the own channel wasn't connected: the bar stayed until the restart
    and no new prediction could be started."""
    w = bet
    w.helix.status = status
    w.prediction_bar.buttons[button].click()
    _wait_for(app, lambda: w.prediction is None)
    assert not w.prediction_bar.isVisibleTo(w)
    assert ("canceled" if status == "CANCELED" else "ended") in w.statusBar().currentMessage()
    w.helix.status = "ACTIVE"
    w.start_prediction("Next?", ["Ja", "Nein"], 120)
    _wait_for(app, lambda: w.prediction is not None)
    assert w.prediction_bar.isVisibleTo(w)


def test_prediction_locked_unnoticed_can_still_be_resolved(bet, app):
    w = bet
    w.helix.status = "LOCKED"
    w.prediction_bar.buttons[0].click()
    _wait_for(app, lambda: w.prediction["locked"])
    assert _buttons(w) == ["Winner: Ja", "Winner: Nein", "Cancel (points back)"] and w.prediction_bar.isVisibleTo(w)
    w.prediction_bar.buttons[0].click()
    _wait_for(app, lambda: w.prediction is None)
    assert w.helix.status == "RESOLVED"


def test_prediction_still_open_keeps_its_bar_after_an_error(bet, app):
    w = bet
    w.helix.down = True
    w.prediction_bar.buttons[1].click()
    _wait_for(app, lambda: "no network" in w.statusBar().currentMessage())
    for _ in range(20):
        app.processEvents()
    assert w.prediction_bar.isVisibleTo(w) and len(_buttons(w)) == 4
    assert "no network" in w.statusBar().currentMessage()
    w.helix.down = False
    w.prediction_bar.buttons[1].click()  # again
    _wait_for(app, lambda: w.prediction is None)
    assert w.helix.patches == ["RESOLVED"]


def _boxes(published):
    """The overlays (group=N) that show a poll box after these messages – like overlay.html does."""
    shown = set()
    for e in published:
        for n in e["groups"]:
            (shown.discard if e["state"] == "closed" else shown.add)(n)
    return shown


def test_overlay_poll_follows_its_group(own, monkeypatch):
    """The poll appeared in the browser source of another group once the tabs changed."""
    w, published = own, []
    monkeypatch.setattr(type(w.overlay), "running", property(lambda self: True))
    monkeypatch.setattr(w.overlay, "publish", published.append)
    first, asked, third = w.panels[0], w.add_group(), w.add_group()
    for name, panel in (("a", first), ("b", asked), ("c", third)):
        panel.name.setText(name)
    w.tabs.setCurrentIndex(1)
    w.start_poll(QUESTION, OPTIONS, 0, announce=False)
    assert _boxes(published) == {2}
    w.tabs.moveTab(1, 2)
    assert [pn.title() for pn in w.panels] == ["a", "c", "b"] and _boxes(published) == {3}
    gid = first.gid
    w.close_group(first)  # a tab in front of it closed
    assert _boxes(published) == {2}
    w.open_group(gid)  # and opened again from the sidebar
    assert w.panels.index(asked) == 2 and _boxes(published) == {3}
    n = len(published)
    third.name.setText("renamed")
    w._rows_changed()
    assert len(published) == n  # nothing moved, nothing sent
    gid = asked.gid
    w.close_group(asked)
    other = w.add_group()
    assert other is asked  # its panel is reused for another group
    assert _boxes(published) == set()
    w.open_group(gid)
    assert _boxes(published) == {[pn.title() for pn in w.panels].index("b") + 1}
    w.end_poll()
    assert published[-1]["state"] == "ended"
    n, number = len(published), _boxes(published)
    w.tabs.moveTab(0, 3)
    assert len(published) == n  # the result has its own time on screen: not shown a second time
    w.close_poll()
    assert number and _boxes(published) == set()


HOUR = 3600


@pytest.fixture
def box(app, monkeypatch):
    """A PollBox with a clock of its own: box.later(seconds, updates every second or not)."""
    from multichat.ui import poll_box

    class Clock:
        now = 1_800_000_000.0

        def time(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(poll_box, "time", clock)
    b = poll_box.PollBox(lambda card, i: None)

    def later(seconds):
        clock.now += seconds
        b.tick()

    b.clock, b.later = clock, later
    return b


def _bet(status, ends_at=0.0, platform="twitch"):
    from multichat.chat.models import PollState

    s = PollState(platform, "c", "prediction", "pr1", "Boss?", [["o1", "Ja", 5], ["o2", "Nein", 7]], status,
                  ends_at=ends_at, winner="o2" if status == "ended" else "")
    s.source = f"{platform}:c"
    return s


def _winner(b):
    return [x.text() for card in b.cards.values() for x in card.buttons if "🏆" in x.text()]


@pytest.mark.parametrize("told", [True, False])  # Kick may never say that the bets are closed
def test_locked_prediction_waits_for_its_result(box, told):
    """A match longer than 30 min: the card was gone and its result never shown there."""
    end = box.clock.now + 120
    box.update_state(_bet("active", end), True, "")
    box.later(119)
    if told:
        box.update_state(_bet("locked", end), True, "")
    box.later(70)
    card = next(iter(box.cards.values()))
    assert card.info.text() == "bets locked" and not any(b.isEnabled() for b in card.buttons)
    for _ in range(23):
        box.later(HOUR)
    assert box.cards
    box.update_state(_bet("ended", end), True, "")
    assert _winner(box) == ["🏆 Nein   58 % · 7 points"]
    box.later(21)
    assert not box.cards


def test_prediction_whose_end_was_missed_goes_after_a_day(box):
    """Twitch gives the points back after 24 hours without a result."""
    box.update_state(_bet("locked"), False, "")
    box.later(24 * HOUR)
    assert box.cards
    box.later(2 * HOUR)
    assert not box.cards


def test_next_twitch_prediction_replaces_one_whose_end_was_missed(box):
    from dataclasses import replace

    def cards():
        return [card.state.id for card in box.cards.values()]

    box.update_state(_bet("locked"), False, "")
    box.update_state(replace(_bet("active"), id="pr2"), False, "")
    assert cards() == ["pr2"]
    box.update_state(replace(_bet("ended"), id="pr2"), False, "")
    box.update_state(replace(_bet("active"), id="pr3"), False, "")
    assert cards() == ["pr2", "pr3"]  # a result keeps its 20 seconds


def _poll_event(status, pid="p1"):
    return {"id": pid, "title": "Q", "status": status, "broadcaster_user_login": "corrgan",
            "choices": [{"id": "a", "title": "A", "votes": 2}, {"id": "b", "title": "B", "votes": 1}]}


def _hermes_poll(kind, status, pid="p1"):
    return {"type": kind, "data": {"poll": {"poll_id": pid, "title": "Q", "status": status, "choices": [
        {"choice_id": "a", "title": "A", "votes": {"total": 2}}, {"choice_id": "b", "title": "B", "votes": {"total": 1}}]}}}


def test_poll_result_is_one_line():
    """Twitch reports the end twice over EventSub: completed, a little later archived."""
    from multichat.chat.twitch_eventsub import EventSubClient

    got = []
    client = EventSubClient(None, lambda: {"twitch:corrgan": "corrgan"}, lambda e, key: got.append(e))

    def lines():
        out = [e.event_text for e in got if isinstance(e, ChatMessage)]
        got.clear()
        return out

    client._notify("channel.poll.end", _poll_event("completed"))
    client._notify("channel.poll.end", _poll_event("archived"))
    assert lines() == ["Poll ended: Q – winner: A (2 votes)"]
    client._notify("channel.poll.end", _poll_event("terminated", "p2"))
    client._notify("channel.poll.end", _poll_event("archived", "p2"))
    client._notify("channel.poll.end", _poll_event("archived", "p3"))  # taken off the chat at once
    assert lines() == ["Poll ended: Q", "Poll ended: Q"]
    # the website's feed took over in between (one memory for both)
    assert client.events.text("poll", _hermes_poll("POLL_COMPLETE", "COMPLETED")) == ""
    assert client.events.text("poll", _hermes_poll("POLL_COMPLETE", "COMPLETED", "p4")).endswith("winner: A (2 votes)")
    client._notify("channel.poll.end", _poll_event("archived", "p4"))
    assert lines() == []


def test_prediction_result_is_one_line():
    from multichat.chat.twitch_hermes_events import HermesEvents

    e = HermesEvents()
    bet = {"id": "pr1", "title": "Boss?", "outcomes": [{"id": "o1", "title": "Ja"}], "winning_outcome_id": "o1"}

    def hermes(status):
        return e.text("prediction", {"data": {"event": {**bet, "status": status}}})

    assert e.eventsub_line("channel.prediction.lock", bet) == "Prediction locked: Boss?"
    assert [hermes(s) for s in ("LOCKED", "RESOLVE_PENDING", "RESOLVED", "RESOLVED")] == [
        "", "", "Prediction ended: Boss? – winner: Ja", ""]
    assert e.eventsub_line("channel.prediction.end", {**bet, "status": "resolved"}) == ""


def test_card_gone_while_its_vote_is_on_the_way(own, app, monkeypatch):
    import sys

    from PyQt6.QtCore import QCoreApplication, QEvent
    from test_wrong_target import _poll, _shown_polls

    from multichat.platforms import get_platform

    w, answer, errors = own, Answer(), []
    monkeypatch.setattr(sys, "excepthook", lambda _type, value, _tb: errors.append(value))
    monkeypatch.setattr(w, "vote_block", lambda state: "")
    monkeypatch.setattr(get_platform("twitch").runtime(), "web_vote", lambda *args: answer(*args))
    w.add_message(_poll("twitch:corrgan"))
    w._flush_messages()
    box = w.panels[0].poll_box
    next(iter(box.cards.values())).buttons[1].click()
    _wait_for(app, lambda: answer.calls)
    box.close_card(("twitch:corrgan", "poll", "p1"))
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    answer.given = True
    _wait_for(app, lambda: "Voted for" in w.statusBar().currentMessage())
    app.processEvents()
    assert errors == [] and _shown_polls(w.panels[0]) == []


@pytest.mark.parametrize(("platform", "name", "ids", "status"), [
    ("twitch", "Twitch", "tp1", "COMPLETED"), ("twitch", "Twitch", "tp1", "TERMINATED"),
    ("twitch", "Twitch", "tp1", "ARCHIVED"), ("youtube", "YouTube", ("chat1", "ym1"), "closed")])
def test_platform_poll_that_ends_first_hands_over_to_the_chat(own, app, monkeypatch, platform, name, ids, status):
    """Twitch polls end after 30 min at the latest: from then on nobody on Twitch could vote."""
    w, account = own, own.accounts[platform]
    votes, end = Answer(("ACTIVE" if platform == "twitch" else "active", [3, 1])), Answer((status, [9, 9]))
    monkeypatch.setattr(account, "create_poll", Answer(ids))
    monkeypatch.setattr(account, "poll_votes", votes)
    monkeypatch.setattr(account, "end_poll", end)
    w.start_poll(QUESTION, OPTIONS, 0, announce=True, natives={platform})
    _wait_for(app, lambda: platform in w._native)

    def read():
        n = len(votes.calls)
        w._native_wait[platform] = 1
        w._poll_second()
        _wait_for(app, lambda: len(votes.calls) > n)
        for _ in range(10):
            app.processEvents()

    read()
    w.chat(platform, "Viewer", "!2")
    assert w.poll.counts == [3, 1] and not w.poll_bar.note.isVisibleTo(w)
    votes.given = (status, [4, 1] if platform == "twitch" else [])  # YouTube: only that it is over
    read()
    _wait_for(app, lambda: w.poll_bar.note.isVisibleTo(w))
    assert name in w.poll_bar.note.text() and "!1, !2" in w.poll_bar.note.text()
    final = [4, 1] if platform == "twitch" else [3, 1]
    assert w.poll.counts == final
    w.chat(platform, "Viewer", "!2")
    w.chat(platform, "Viewer", "!1")
    w.chat("kick", "Viewer", "!2")
    assert w.poll.counts == [final[0] + 1, final[1] + 1] and w.poll.total == sum(final) + 2
    n = len(votes.calls)
    for _ in range(30):
        w._poll_second()
    assert len(votes.calls) == n and not w.poll.ended
    w.end_poll()
    _wait_for(app, lambda: any("Poll ended" in text for _p, text in w.sent))
    assert not end.calls and w.poll.counts == [final[0] + 1, final[1] + 1]  # it is over there already


@pytest.mark.parametrize("status", ["", "INVALID", "ACTIVE"])
def test_platform_poll_with_an_unclear_status_goes_on(own, app, monkeypatch, status):
    w, account, votes = own, own.accounts["twitch"], Answer((status, []))
    monkeypatch.setattr(account, "create_poll", Answer("tp1"))
    monkeypatch.setattr(account, "poll_votes", votes)
    monkeypatch.setattr(account, "end_poll", Answer(("TERMINATED", [2, 0])))
    w.start_poll(QUESTION, OPTIONS, 0, announce=False, natives={"twitch"})
    _wait_for(app, lambda: "twitch" in w._native)
    w._native_wait["twitch"] = 1
    w._poll_second()
    _wait_for(app, lambda: votes.calls)
    for _ in range(20):
        app.processEvents()
    w.chat("twitch", "Viewer", "!2")
    assert "twitch" in w._native and w.poll.total == 0
    w.end_poll()
    _wait_for(app, lambda: w.poll.counts == [2, 0])


def test_platform_poll_over_while_all_are_read(own, at_once, monkeypatch):
    """The answer may be there before the loop over the platforms goes on."""
    w = own
    for platform, ids, status in (("twitch", "tp1", "COMPLETED"), ("youtube", ("chat1", "ym1"), "closed")):
        monkeypatch.setattr(w.accounts[platform], "create_poll", Answer(ids))
        monkeypatch.setattr(w.accounts[platform], "poll_votes", Answer((status, [2, 1])))
    w.start_poll(QUESTION, OPTIONS, 0, announce=False, natives={"twitch", "youtube"})
    w._native_wait = dict.fromkeys(w._native, 1)
    w._poll_second()
    assert not w._native and w.poll.counts == [4, 2] and w.poll.over == {"twitch", "youtube"}
    w.end_poll()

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

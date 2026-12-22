# SPDX-License-Identifier: GPL-3.0-or-later
"""Nothing goes to the wrong place unnoticed: polls of another channel, moderation shortcuts,
clicks on names while the chat moves, the send target and texts that could not be sent."""
import asyncio

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent, QTextCursor
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from test_gui import _wait_for, app, window  # noqa: F401 – offline fixtures

from multichat.accounts import ApiError
from multichat.chat.models import ChatMessage, PollState
from multichat.ui.chat_view import ChatView


def _poll(source, pid="p1"):
    platform, channel = source.split(":", 1)
    state = PollState(platform, channel, "poll", pid, "Pizza?", [["0", "yes", 1], ["1", "no", 3]])
    state.source = source
    return state


def _shown_polls(panel):
    assert panel.poll_box.isHidden() == (not panel.poll_box.cards)
    return [key[0] for key in panel.poll_box.cards]


def test_reused_group_shows_no_poll_of_the_old_channel(window):
    w = window
    w.panels[0].rows["twitch"].edit.setText("first")
    old = w.add_group()
    old.rows["twitch"].edit.setText("streamer_a")
    w.add_message(_poll("twitch:streamer_a"))
    w._flush_messages()
    assert _shown_polls(old) == ["twitch:streamer_a"]
    old.poll_box.close_card(("twitch:streamer_a", "poll", "p1"))  # hidden by hand: only in that group
    w.add_message(_poll("twitch:streamer_a", "p2"))
    w._flush_messages()
    w.close_group(old)
    new = w.add_group()
    assert new is old  # the closed group's panel is reused
    assert _shown_polls(new) == []
    new.rows["twitch"].edit.setText("streamer_a")
    w.add_message(_poll("twitch:streamer_a"))
    w._flush_messages()
    assert _shown_polls(new) == ["twitch:streamer_a"]


def test_changed_channel_takes_only_its_own_poll_away(window):
    w = window
    panel = w.panels[0]
    panel.rows["twitch"].edit.setText("streamer_a")
    panel.rows["kick"].edit.setText("streamer_a")
    w.add_message(_poll("twitch:streamer_a"))
    w.add_message(_poll("kick:streamer_a"))
    w._flush_messages()
    assert sorted(_shown_polls(panel)) == ["kick:streamer_a", "twitch:streamer_a"]
    panel.name.setText("renamed")
    panel.rows["twitch"].edit.setText("streamer_b")
    assert _shown_polls(panel) == ["kick:streamer_a"]


def test_shortcuts_only_reach_a_user_of_a_visible_group(window, monkeypatch):
    """Ctrl+Shift+T/D timed out the user selected in another tab, without asking."""
    w = window
    w.accounts["twitch"].store.update("twitch", access_token="x", expires_at=9e12, user_name="Me", user_id="42")
    w.refresh_accounts()
    w.panels[0].rows["twitch"].edit.setText("one")
    second, third = w.add_group(), w.add_group()
    second.rows["twitch"].edit.setText("two")
    third.rows["twitch"].edit.setText("three")
    for channel in ("one", "two", "three"):
        w.mod.state.set("twitch", channel, True)
    victim = ChatMessage("twitch", "one", "Victim", "hi", user_id="7", msg_id="m1", source="twitch:one")
    w.add_message(victim)
    w._flush_messages()
    done = []
    monkeypatch.setattr(w.mod, "moderate", lambda m, action, seconds=0: done.append((m.user, action)))

    def press():
        done.clear()
        w.statusBar().clearMessage()
        w.mod.shortcut_timeout()
        w.mod.shortcut_delete()
        return list(done)

    both = [("Victim", "timeout"), ("Victim", "delete")]
    w.tabs.setCurrentIndex(0)
    w.mod.select(victim)
    assert press() == both
    w.tabs.setCurrentIndex(1)
    assert press() == [] and "Select a user first" in w.statusBar().currentMessage()
    w.tabs.setCurrentIndex(0)
    assert press() == both  # the selection itself stays
    # side by side: every group on screen counts, not only the active one
    third.side = False
    w.side_action.setChecked(True)
    w._side_active = second
    w._active_changed()
    assert w.active_panel() is second and press() == both
    w.panels[0].tick.setChecked(False)
    assert press() == []
    w.side_action.setChecked(False)
    w.tabs.setCurrentIndex(0)
    assert press() == both
    w.close_group(w.panels[0])
    assert press() == []  # the group is gone


@pytest.fixture
def chat(app):
    """A full chat view (its lines and the clicks on names it reported)."""
    v = ChatView()
    v.document().setMaximumBlockCount(60)
    v.resize(600, 400)
    v.show()
    v.msgs = [ChatMessage("twitch", "c", f"user{i:03d}", f"text number {i}") for i in range(60)]
    v.append_many(v.items(v.msgs))
    app.processEvents()
    v.hits = []
    v.name_clicked.connect(lambda url: v.hits.append(int(url.path())))
    yield v
    v.close()


def _name_pos(v, msg, offset=3):
    block = v.document().firstBlock()
    while block.userState() != msg.uid:
        block = block.next()
    cur = QTextCursor(block)
    cur.setPosition(block.position() + block.text().index(msg.user) + offset)
    return v.cursorRect(cur).center()


def _press(v, pos):
    cur = v.textCursor()  # a press on marked text would start Qt's own drag and drop, which waits for a real mouse
    cur.clearSelection()
    v.setTextCursor(cur)
    QTest.mousePress(v.viewport(), Qt.MouseButton.LeftButton, pos=pos)


def _release(v, pos):
    QTest.mouseRelease(v.viewport(), Qt.MouseButton.LeftButton, pos=pos)


def _drag(v, pos):
    QApplication.sendEvent(v.viewport(), QMouseEvent(
        QEvent.Type.MouseMove, QPointF(pos), QPointF(v.viewport().mapToGlobal(pos)), Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))


@pytest.mark.parametrize("lines,jitter", [(1, 0), (2, 1), (30, 2), (60, 0)])
def test_click_counts_for_the_name_that_was_pressed(chat, app, lines, jitter):
    """New lines between press and release move another name (or, with 60, all other lines) under the mouse."""
    v = chat
    pressed = v.msgs[-4]
    pos = _name_pos(v, pressed)
    _press(v, pos)
    v.append_many(v.items([ChatMessage("twitch", "c", f"later{i}", "text") for i in range(lines)]))
    app.processEvents()
    assert v.message_at(pos).path() != str(pressed.uid)
    pos += QPoint(jitter, 0)
    if jitter:
        _drag(v, pos)
    _release(v, pos)
    assert v.hits == [pressed.uid]


def test_no_click_when_the_mouse_moved_or_marked_text(chat):
    v = chat
    a, b = v.msgs[-6], v.msgs[-4]
    _press(v, _name_pos(v, a))
    _drag(v, _name_pos(v, b))
    _release(v, _name_pos(v, b))  # dragged to another name
    assert v.textCursor().hasSelection() and v.hits == []
    text = _name_pos(v, a) + QPoint(150, 0)
    _press(v, text)
    _drag(v, _name_pos(v, a))
    _release(v, _name_pos(v, a))  # marked from the text back to the name
    assert v.textCursor().hasSelection() and v.hits == []
    left, right = _name_pos(v, a, 0), _name_pos(v, a, 6)
    assert (right - left).manhattanLength() >= QApplication.startDragDistance()
    _press(v, left + QPoint(1, 0))
    _drag(v, right)
    _release(v, right)  # marked the name itself, e.g. to copy it
    assert v.textCursor().selectedText() and v.hits == []


def test_double_click_counts_for_the_name_under_each_press(chat, app):
    """The second press of a double click arrives as another event; the chat may move before and during it."""
    v = chat

    def more():
        v.append_many(v.items([ChatMessage("twitch", "c", "later", "text")]))
        app.processEvents()

    pos = _name_pos(v, v.msgs[-4])
    QTest.mouseClick(v.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    more()
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    for kind, buttons in ((QEvent.Type.MouseButtonDblClick, left), (QEvent.Type.MouseButtonRelease, none)):
        QApplication.sendEvent(v.viewport(), QMouseEvent(kind, QPointF(pos), QPointF(v.viewport().mapToGlobal(pos)),
                                                         left, buttons, Qt.KeyboardModifier.NoModifier))
        more()
    assert v.hits == [v.msgs[-4].uid, v.msgs[-3].uid]


def test_click_on_a_line_that_is_gone_selects_nobody(window, app):
    w = window
    w.panels[0].rows["twitch"].edit.setText("chan")
    w.show()
    for i in range(3):
        w.add_message(ChatMessage("twitch", "chan", f"user{i}", "hi", user_id=str(i), source="twitch:chan"))
    w._flush_messages()
    app.processEvents()
    pos = _name_pos(w.view, list(w.messages.values())[1])
    _press(w.view, pos)
    w.clear_chat()
    w.add_message(ChatMessage("twitch", "chan", "other", "hi", user_id="9", source="twitch:chan"))
    w._flush_messages()
    app.processEvents()
    _release(w.view, pos)
    assert w.mod.selected is None


def _log_in(w, *platforms):
    for p in platforms:
        w.accounts[p].store.update(p, access_token="x", expires_at=9e12, user_name="Me", user_id="42")
    w.refresh_accounts()


def _choose(w, key):
    w.target.setCurrentIndex(w.target.findData(key))
    assert w.target.currentData() == key


@pytest.fixture
def sender(window, monkeypatch):
    """Two groups with a Twitch and a Kick channel each, logged in to both; w.sent: what went where."""
    w = window
    _log_in(w, "twitch", "kick")
    second = w.add_group()
    for panel, channel in ((w.panels[0], "one"), (second, "two")):
        for p in ("twitch", "kick"):
            panel.rows[p].edit.setText(channel)
    w.tabs.setCurrentIndex(0)
    w.sent = []

    async def send_to(platform, channel, text):
        w.sent.append((platform, channel, text))

    monkeypatch.setattr(w, "send_to", send_to)
    return w


def _send(w, text, places=1):
    """What sending this text puts where; places: how many are waited for (they answer one after the other)."""
    w.sent.clear()
    w.input.setText(text)
    w.send()
    _wait_for(QApplication.instance(), lambda: len(w.sent) >= places or w.input.text())
    return sorted(p for p, _c, _t in w.sent)


def test_each_group_keeps_its_send_target(sender):
    w = sender
    first, second = w.panels
    assert w.target.currentText() == "All in this group"
    _choose(w, "kick:one")
    w.tabs.setCurrentIndex(1)
    assert w.target.currentText() == "All in this group"  # nothing chosen here yet
    _choose(w, "twitch:two")
    w.tabs.setCurrentIndex(0)
    assert w.target.currentText() == "Kick" and _send(w, "only kick") == ["kick"]
    w.tabs.moveTab(0, 1)  # dragged to another place
    assert w.panels == [second, first]
    for panel, key in ((first, "kick:one"), (second, "twitch:two")):
        w.tabs.setCurrentIndex(w.panels.index(panel))
        assert w.target.currentData() == key
    w.side_action.setChecked(True)
    for panel, key in ((first, "kick:one"), (second, "twitch:two")):
        w._side_active = panel
        w._active_changed()
        assert w.target.currentData() == key
    w.side_action.setChecked(False)
    # closing the tab: its panel is reused for a new group, which has no choice; the old group keeps its own
    gid = first.gid
    w.close_group(first)
    new = w.add_group()
    assert new is first and new.gid != gid
    for p in ("twitch", "kick"):
        new.rows[p].edit.setText("three")
    assert w.target.currentText() == "All in this group"
    w.open_group(gid)
    assert w.target.currentData() == "kick:one"
    _choose(w, None)  # back to all: also a choice
    w.tabs.setCurrentIndex(0)
    w.open_group(gid)
    assert w.target.currentText() == "All in this group" and _send(w, "all", 2) == ["kick", "twitch"]


@pytest.mark.parametrize("way", ["logout", "background logout", "channel changed"])
def test_a_chosen_target_that_is_gone_sends_nothing(sender, way):
    w = sender
    seen = ChatMessage("twitch", "one", "Alice", "hi", user_id="1", source="twitch:one")
    w.add_message(seen)
    w._flush_messages()
    w._native_emotes["twitch:one"] = {"Kappa": "https://e.invalid/kappa"}
    _choose(w, "kick:one")
    if way == "logout":
        w.logout("kick")
    elif way == "background logout":
        w.accounts["kick"].logout()  # a refused token refresh: nobody tells the window
    else:
        w.panels[0].rows["kick"].edit.setText("another")
    assert _send(w, "for kick only") == [] and w.input.text() == "for kick only"
    assert "Choose where to send" in w.statusBar().currentMessage()
    assert w.target.currentIndex() == -1 and w.target.placeholderText() == "No target chosen"
    assert w._send_emotes() == {} and w._send_mentions() == []  # not those of all channels
    w.tabs.setCurrentIndex(1)
    w.tabs.setCurrentIndex(0)
    assert w.target.currentIndex() == -1
    if way == "channel changed":
        w.panels[0].rows["kick"].edit.setText("one")
    else:
        _log_in(w, "kick")
    assert w.target.currentText() == "Kick" and _send(w, "again") == ["kick"]  # it is back
    w.logout("kick")
    assert w.target.count() == 1 and w.target.currentIndex() == -1
    _choose(w, "twitch:one")  # or another choice
    assert _send(w, "twitch then") == ["twitch"]
    assert "Kappa" in w._send_emotes() and w._send_mentions() == [("Alice", "Alice")]


def test_without_a_choice_the_only_channel_is_the_target(sender):
    w = sender
    w.logout("kick")
    assert w.target.currentText() == "Twitch" and _send(w, "hi") == ["twitch"]
    _log_in(w, "kick")
    assert w.target.currentText() == "All in this group"
    w.accounts["twitch"].logout()
    w.accounts["kick"].logout()
    assert _send(w, "nobody logged in") == [] and w.input.text() == "nobody logged in"
    assert "Log in under" in w.statusBar().currentMessage()


@pytest.fixture
def flaky(sender, monkeypatch):
    """The sender window with platforms that answer when the test says so: w.answer(platform, ok)."""
    w = sender
    w.waiting = []

    async def send_to(platform, channel, text):
        w.sent.append((platform, channel, text))
        answer = asyncio.get_running_loop().create_future()
        w.waiting.append((platform, answer))
        if not await answer:
            raise ApiError(f"{platform} said no", status=400)

    def answer(platform, ok):
        _wait_for(QApplication.instance(), lambda: any(p == platform for p, _a in w.waiting))
        i = next(i for i, (p, _a) in enumerate(w.waiting) if p == platform)
        results = []
        w.bridge.result.connect(lambda *_a: results.append(1))
        w.loop.call_soon_threadsafe(w.waiting.pop(i)[1].set_result, ok)
        _wait_for(QApplication.instance(), lambda: results)

    def enter(text=None):
        """Types the text (None: what is there already), presses Enter → where it went."""
        w.sent.clear()
        if text is not None:
            w.input.setText(text)
        QTest.keyClick(w.input, Qt.Key.Key_Return)
        expected = len(w.sent) if w.input.text() else 1
        _wait_for(QApplication.instance(), lambda: len(w.sent) >= expected)
        QTest.qWait(30)
        return sorted(p for p, _c, _t in w.sent)

    monkeypatch.setattr(w, "send_to", send_to)
    w.answer, w.enter = answer, enter
    w.show()
    return w


def test_a_refused_text_comes_back_for_the_platform_that_refused_it(flaky):
    w = flaky
    assert w.enter("hello") == ["kick", "twitch"]
    assert w.input.text() == "" and w.input.isEnabled()  # free at once, before any answer
    w.answer("kick", False)
    assert w.input.text() == "hello" and w.target.currentText() == "Kick"
    w.answer("twitch", True)
    assert "kick said no" in w.statusBar().currentMessage()  # not covered by "Sent to Twitch"
    w.tabs.setCurrentIndex(1)
    assert w.target.currentText() == "All in this group"
    w.tabs.setCurrentIndex(0)
    assert w.target.currentText() == "Kick"
    assert w.enter() == ["kick"]  # Twitch has it already
    assert w.input.text() == "" and w.target.currentText() == "All in this group"  # as chosen before
    w.answer("kick", True)
    assert w.input.text() == "" and w.unsent_btn.isHidden()
    assert w.enter("next") == ["kick", "twitch"]
    # both refuse: again for all; deleting the text ends it
    w.answer("twitch", False)
    assert w.target.currentText() == "Twitch"
    w.answer("kick", False)
    assert w.input.text() == "next" and w.target.currentText() == "All in this group"
    w.input.clear()
    assert w.unsent_btn.isHidden() and w._retry is None
    # another target picked for the text: that one counts
    w.enter("third")
    w.answer("kick", False)
    w.answer("twitch", True)
    _choose(w, "twitch:one")
    assert w.enter() == ["twitch"]
    w.answer("twitch", True)
    assert w.target.currentText() == "Twitch"


def test_a_refused_text_never_overwrites_the_next_one(flaky):
    w = flaky
    w.enter("first")
    w.input.setText("second, half ty")
    w.answer("twitch", True)
    w.answer("kick", False)
    assert w.input.text() == "second, half ty" and w.target.currentText() == "All in this group"
    assert not w.unsent_btn.isHidden() and not w.unsent_btn.isEnabled() and "first" in w.unsent_btn.toolTip()
    assert w.enter() == ["kick", "twitch"]
    w.answer("twitch", True)
    w.answer("kick", True)
    assert w.input.text() == "" and w.unsent_btn.isEnabled()
    w.tabs.setCurrentIndex(1)
    assert w.unsent_btn.isHidden()  # it belongs to the other group
    w.tabs.setCurrentIndex(0)
    QTest.mouseClick(w.unsent_btn, Qt.MouseButton.LeftButton)
    assert w.input.text() == "first" and w.unsent_btn.isHidden()
    assert w.enter() == ["kick"]
    w.answer("kick", True)


def test_a_refused_text_does_not_move_to_another_group(flaky):
    w = flaky
    w.enter("for group one")
    w.tabs.setCurrentIndex(1)
    w.answer("kick", False)
    w.answer("twitch", False)
    assert w.input.text() == "" and w.unsent_btn.isHidden() and w.target.currentText() == "All in this group"
    w.tabs.setCurrentIndex(0)
    w.unsent_btn.click()
    assert w.input.text() == "for group one" and w.enter() == ["kick", "twitch"]
    assert {c for _p, c, _t in w.sent} == {"one"}


def test_two_of_three_refuse(flaky):
    w = flaky
    w.panels[0].rows["youtube"].edit.setText("@one")
    _log_in(w, "youtube")
    assert w.enter("hello") == ["kick", "twitch", "youtube"]
    w.answer("kick", False)
    w.answer("youtube", False)
    w.answer("twitch", True)
    assert w.target.currentText() == "Kick + YouTube"
    w.logout("kick")
    assert w.target.currentText() == "YouTube" and w.enter() == ["youtube"]
    w.answer("youtube", True)
    w.unsent_btn.click()  # Kick's part still waits
    assert w.input.text() == "hello" and w.target.currentIndex() == -1 and w.enter() == []
    assert w.input.text() == "hello"
    _log_in(w, "kick")
    assert w.enter() == ["kick"]
    w.answer("kick", True)
    assert w.unsent_btn.isHidden() and w.target.currentText() == "All in this group"


def test_logout_while_sending_keeps_the_text(flaky):
    w = flaky
    w.enter("hello")
    w.logout("kick")
    w.answer("twitch", True)
    w.answer("kick", False)
    assert w.input.text() == "hello" and w.target.currentIndex() == -1
    assert w.enter() == [] and w.input.text() == "hello"
    w.logout("twitch")  # nobody logged in: the text stays there as well
    assert w.input.text() == "hello" and not w.input.isEnabled()


@pytest.mark.parametrize("lookup_fails", [False, True])
def test_a_refused_text_with_a_looked_up_mention_comes_back(flaky, monkeypatch, lookup_fails):
    w = flaky

    async def chatters(_channel):
        if lookup_fails:
            raise ApiError("no list", status=500)
        return {"lurker"}

    monkeypatch.setattr(w.accounts["twitch"], "chatters", chatters)
    went = w.enter("@lurker hi")
    assert went == (["kick", "twitch"] if lookup_fails else ["twitch"])
    if lookup_fails:
        w.answer("kick", True)
    w.answer("twitch", False)
    assert w.input.text() == "@lurker hi" and w.target.currentText() == "Twitch" and w.enter() == ["twitch"]


def test_a_poll_announcement_never_lands_in_the_input_line(flaky):
    w = flaky
    w._send_all("Poll: Pizza?", w._send_options()[:1])
    w.answer("twitch", False)
    assert w.input.text() == "" and w.unsent_btn.isHidden()

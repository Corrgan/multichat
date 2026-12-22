# SPDX-License-Identifier: GPL-3.0-or-later
"""A paused reading passage is a bounded message model, not just old HTML/pixels."""
import time

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QContextMenuEvent, QTextCursor
from PyQt6.QtNetwork import QNetworkAccessManager
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QMenu, QMessageBox
from test_gui import app  # noqa: F401 – shared fixtures
from test_gui import window as base_window  # noqa: F401 – shared fixtures
from test_image_limits import ControlledReply

from multichat.chat.models import ChatMessage, Deletion
from multichat.ui import main_window
from multichat.ui.main_window import MAX_MESSAGES


@pytest.fixture
def window(base_window):
    store = base_window.accounts["twitch"].store
    original = store.all()
    yield base_window
    store.replace_all(original)


@pytest.fixture(autouse=True)
def no_remote_images(monkeypatch):
    monkeypatch.setattr(QNetworkAccessManager, "get", lambda self, request: ControlledReply(self, request))
    monkeypatch.setattr(main_window, "save_config", lambda *_: None)  # this module must not leak font/filter changes


def settle(app, w):
    QTest.qWait(200)  # exercise the real coalesced render timer and Qt delivery
    assert not w._render_timer.isActive()


def burst(w, user, prefix, channel="chan", platform="twitch", count=MAX_MESSAGES):
    messages = [ChatMessage(platform, channel, user, f"{prefix} {i}", user_id=user.lower(),
                            msg_id=f"{prefix}-{i}", source=f"{platform}:{channel}") for i in range(count)]
    for message in messages:
        w.add_message(message)
    w._flush_messages()
    return messages


def paused_passage(w, app):
    w.accounts["twitch"].store.replace_all({})
    w.refresh_accounts()
    w.panels[0].rows["twitch"].edit.setText("chan")
    old = burst(w, "Alice", "OLD")
    w.show()
    settle(app, w)
    w.view.verticalScrollBar().setValue(0)
    assert not w.view.follow
    new = burst(w, "Bob", "NEW")
    assert w.view.held and all(m.user == "Bob" for m in w.messages.values())
    assert old[0].uid not in w.messages
    return old, new


def test_bulk_moderation_and_full_rebuild_preserve_paused_passage_then_catch_up(window, app):
    w = window
    old, new = paused_passage(w, app)
    anchor = w.view._read_anchor()
    # Exact HTML N03 trigger: all new (not currently displayed) Bob lines are deleted.
    w.bridge.deletion.emit(Deletion("twitch", user_id="bob", source="twitch:chan"))
    settle(app, w)
    assert all(m.deleted for m in new) and all(not m.deleted for m in old)
    assert "Alice: OLD 0" in w.view.document().firstBlock().text()
    assert w.view._read_anchor()[:3] == anchor[:3] and not w.view.follow and w.view.held
    # Other automatic reasons for a full rebuild must use the same pinned model.
    w.render_all()
    settle(app, w)
    assert "Alice: OLD 0" in w.view.document().firstBlock().text()
    # Deletion also reaches old lines no longer in live history or per-user history.
    assert old[0] not in w.mod.history.of(old[0])
    w.bridge.deletion.emit(Deletion("twitch", user_id="alice", source="twitch:chan"))
    settle(app, w)
    assert all(m.deleted for m in old)
    assert "Alice: OLD 0 (deleted)" in w.view.document().firstBlock().text()
    assert w.view._read_anchor()[:3] == anchor[:3]
    assert len(w.view.retained_messages) == MAX_MESSAGES
    assert len(list(w.known_messages())) == MAX_MESSAGES * 2
    w.view.jump.click()
    settle(app, w)
    assert w.view.follow and not w.view.held and w.view.unseen == 0
    assert "Bob: NEW 0 (deleted)" in w.view.document().firstBlock().text()
    assert set(w.view.retained_messages) == {m.uid for m in new}
    assert w.message_by_uid(old[0].uid) is None


def test_old_visible_name_and_delete_menu_work_after_both_histories_trim_it(window, app, monkeypatch):
    from multichat.ui.moderation import store
    monkeypatch.setattr(store, "HISTORY_USERS", 1)  # same production eviction policy, reached sooner
    w = window
    old, _new = paused_passage(w, app)
    acc = w.accounts["twitch"]
    acc.store.update("twitch", access_token="TEST", expires_at=9e12, user_id="me", user_name="Me")
    w._native_emotes["twitch:chan"] = {}
    w.mod.state.set("twitch", "chan", True)
    w.refresh_accounts()
    settle(app, w)
    original = old[0]
    assert not w.mod.history.of(original)
    assert w.message_by_uid(original.uid) is original
    # Real name hit testing emits the original block UID through MainWindow's handler.
    view = w.view
    block = view.document().firstBlock()
    cursor = QTextCursor(block)
    cursor.setPosition(block.position() + block.text().index("Alice") + 1)
    position = view.cursorRect(cursor).center()
    assert view.message_at(position).path() == str(original.uid)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert w.mod.selected.user_id == "alice" and w.mod.selected.source == "twitch:chan"
    assert view.selected == ("twitch", "alice")
    # Both histories evicted Alice; the action bar still finds the newest pinned message.
    assert w.mod.last_deletable(original) is old[-1]
    calls = []

    async def delete(message):
        calls.append((message.uid, message.msg_id, message.source))

    monkeypatch.setattr(acc, "delete", delete)
    monkeypatch.setattr(QMenu, "exec", lambda menu, *_: next(a for a in menu.actions()
                                                           if a.text() == "Delete message").trigger())
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, position, view.viewport().mapToGlobal(position))
    app.sendEvent(view.viewport(), event)
    end = time.monotonic() + 3
    while not original.deleted and time.monotonic() < end:
        app.processEvents()
        QTest.qWait(5)
    settle(app, w)
    assert calls == [(original.uid, "OLD-0", "twitch:chan")]
    assert original.deleted and "OLD 0 (deleted)" in view.document().firstBlock().text()
    bar = w.panels[0].action_bar
    assert bar.delete.isEnabled()
    bar.delete.click()
    end = time.monotonic() + 3
    while not old[-1].deleted and time.monotonic() < end:
        app.processEvents()
        QTest.qWait(5)
    settle(app, w)
    assert old[-1].deleted and calls[-1] == (old[-1].uid, "OLD-999", "twitch:chan")


def test_paused_model_survives_filters_and_font_but_is_removed_on_source_change(window, app):
    w = window
    old, _new = paused_passage(w, app)
    v = w.view
    w.filters["twitch"].setChecked(False)
    settle(app, w)
    assert v.toPlainText() == "" and len(v.retained_messages) == MAX_MESSAGES and not v.follow
    w.filters["twitch"].setChecked(True)
    settle(app, w)
    assert "Alice: OLD 0" in v.document().firstBlock().text()
    v.verticalScrollBar().setValue(v.verticalScrollBar().maximum() // 2 + 7)
    anchor = v._read_anchor()
    w.change_font(3)
    settle(app, w)
    assert not v.follow and v._read_anchor()[0] == anchor[0]
    block = v.document().firstBlock()
    while block.isValid() and block.userState() != anchor[0]:
        block = block.next()
    cursor = QTextCursor(block)
    cursor.setPosition(block.position() + min(anchor[1], block.length() - 1))
    assert v.cursorRect(cursor).top() == anchor[2]
    # A changed channel removes its model immediately, with a fresh follow state.
    w.panels[0].rows["twitch"].edit.setText("replacement")
    settle(app, w)
    assert not v.retained_messages and v.toPlainText() == "" and v.follow and not v.held
    assert w.message_by_uid(old[0].uid) is None
    burst(w, "Carol", "REPLACEMENT", channel="replacement", count=5)
    settle(app, w)
    assert "Carol: REPLACEMENT 0" in v.toPlainText() and "OLD" not in v.toPlainText()
    w.clear_chat()
    assert not v.retained_messages and not list(w.known_messages()) and v.follow


def test_overlapping_groups_keep_independent_paused_models_and_reuse_drops_references(window, app, monkeypatch):
    w = window
    w.accounts["twitch"].store.replace_all({})
    first = w.panels[0]
    first.rows["twitch"].edit.setText("chan")
    second = w.add_group()
    second.rows["twitch"].edit.setText("chan")
    old = burst(w, "Alice", "OLD")
    w.tabs.setCurrentIndex(0)
    w.show()
    settle(app, w)
    first.view.verticalScrollBar().setValue(0)
    assert not first.view.follow and second.view.follow
    new = burst(w, "Bob", "NEW")
    w.render_all()
    settle(app, w)
    assert set(first.view.retained_messages) == {m.uid for m in old}
    assert set(second.view.retained_messages) == {m.uid for m in new}
    w.apply_deletion(Deletion("twitch", user_id="alice", source="twitch:chan"))
    settle(app, w)
    assert "OLD 0 (deleted)" in first.view.toPlainText()
    assert "NEW 0 (deleted)" not in second.view.toPlainText()
    assert len(list(w.known_messages())) == MAX_MESSAGES * 2
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    w.remove_group(first)
    assert not first.view.retained_messages
    reused = w.add_group()
    assert reused is first and reused.view.follow and not reused.view.retained_messages
    assert reused.view.toPlainText() == "" and w.message_by_uid(old[0].uid) is None


def test_resuming_also_catches_up_messages_hidden_by_a_filter(window, app):
    w = window
    w.accounts["twitch"].store.replace_all({})
    w.refresh_accounts()
    w.panels[0].rows["twitch"].edit.setText("chan")
    old = burst(w, "Alice", "OLD", count=100)
    w.show()
    settle(app, w)
    w.view.verticalScrollBar().setValue(0)
    assert not w.view.follow
    w.filters["twitch"].setChecked(False)
    settle(app, w)
    new = burst(w, "Bob", "NEW", count=100)
    assert not w.view.held  # no matching lines arrived while this platform was hidden
    w.filters["twitch"].setChecked(True)
    settle(app, w)
    assert set(w.view.retained_messages) == {m.uid for m in old}
    w.view.jump.click()
    settle(app, w)
    assert w.view.follow
    assert set(w.view.retained_messages) == {m.uid for m in old + new}
    assert "Bob: NEW 99" in w.view.toPlainText()


def test_long_pause_does_not_accumulate_additional_message_models(window, app):
    w = window
    old, _new = paused_passage(w, app)
    latest = []
    for i in range(4):
        latest = burst(w, "Bob", f"LATER-{i}")
    assert len(w.messages) == MAX_MESSAGES
    assert len(w.view.retained_messages) == MAX_MESSAGES
    assert set(w.view.retained_messages) == {m.uid for m in old}
    assert {m.uid for m in w.known_messages()} == {m.uid for m in old + latest}
    assert w.view.document().blockCount() == MAX_MESSAGES
    w.render_all()
    settle(app, w)
    assert "Alice: OLD 0" in w.view.document().firstBlock().text()


# ---- back at the newest message: only what was missed is added ---------------- #
def lines(view):
    return view.document().toPlainText().split("\n")


def scrolled_up(w, app, count=100):
    """A chat of `count` lines that is followed, then scrolled up. Counts full rebuilds from here on."""
    w.accounts["twitch"].store.replace_all({})
    w.refresh_accounts()
    w.panels[0].rows["twitch"].edit.setText("chan")
    old = burst(w, "Alice", "OLD", count=count)
    w.show()
    settle(app, w)
    rebuilt = []
    rebuild = w.view.rebuild
    w.view.rebuild = lambda htmls: (rebuilt.append(len(htmls)), rebuild(htmls))
    w.view.verticalScrollBar().setValue(0)
    assert not w.view.follow
    return old, rebuilt


def in_step(w):
    """The view shows and keeps exactly what a full rebuild from the live history would."""
    expected = [m.uid for m in w._group_messages(w.panels[0])]
    return w.view.shown_uids() == expected == list(w.view.retained_messages)


def test_returning_without_missed_lines_leaves_the_document_alone(window, app):
    w = window
    scrolled_up(w, app)
    revision = w.view.document().revision()
    for back in (w.view.jump.click, lambda: w.view.verticalScrollBar().setValue(w.view.verticalScrollBar().maximum())):
        w.view.verticalScrollBar().setValue(0)
        assert not w.view.follow
        back()
        settle(app, w)
        assert w.view.follow and w.view._at_bottom() and in_step(w)
    w.pause_chat(True)
    w.pause_chat(False)
    settle(app, w)
    assert w.view.follow and in_step(w) and w.view.document().revision() == revision


def test_returning_adds_only_the_missed_lines_in_order(window, app):
    w = window
    old, rebuilt = scrolled_up(w, app)
    new = burst(w, "Bob", "NEW", count=20)
    assert w.view.held and w.view.unseen == 20
    w.view.jump.click()
    # arrives before the missed lines are drawn: must not get in front of them
    last = burst(w, "Carol", "LAST", count=2)
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in old + new + last] and in_step(w)
    assert not rebuilt and not w.view.held and w.view.unseen == 0 and w.view._at_bottom()


def test_resuming_the_pause_adds_only_the_missed_lines_in_every_group(window, app):
    w = window
    second = w.add_group()
    second.rows["twitch"].edit.setText("chan")
    w.tabs.setCurrentIndex(0)
    old, rebuilt = scrolled_up(w, app)
    second.view.rebuild = lambda _h: rebuilt.append("second")
    w.view.jump.click()
    settle(app, w)
    w.pause_chat(True)
    new = burst(w, "Bob", "NEW", count=20)
    w.pause_chat(False)
    settle(app, w)
    assert not rebuilt
    for panel in (w.panels[0], second):  # also the hidden one, so showing it has nothing left to do
        assert panel.view.shown_uids() == [m.uid for m in old + new] and panel.view.follow


def test_returning_adds_lines_a_filter_hid_when_they_arrived(window, app):
    w = window
    old, rebuilt = scrolled_up(w, app)
    w.filters["twitch"].setChecked(False)
    settle(app, w)
    new = burst(w, "Bob", "NEW", count=20)
    w.filters["twitch"].setChecked(True)
    settle(app, w)
    rebuilt.clear()
    assert not w.view.held and w.view.unseen == 0  # nothing says that something is missing
    w.view.jump.click()
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in old + new] and in_step(w) and not rebuilt


def test_filter_changed_while_scrolled_up_and_after_the_return(window, app):
    w = window
    w.panels[0].rows["kick"].edit.setText("chan")
    old, _rebuilt = scrolled_up(w, app)
    kick = burst(w, "Kim", "KICK", platform="kick", count=10)
    new = burst(w, "Bob", "NEW", count=10)
    w.filters["kick"].setChecked(False)
    settle(app, w)
    w.view.jump.click()
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in old + new] and in_step(w)
    w.filters["kick"].setChecked(True)
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in old + kick + new] and in_step(w)
    # switched off while scrolled up, back before the coalesced re-render
    w.view.verticalScrollBar().setValue(0)
    w.filters["twitch"].setChecked(False)
    w.view.jump.click()
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in kick] and in_step(w)


def test_deletion_while_scrolled_up_and_during_the_return(window, app):
    w = window
    old, rebuilt = scrolled_up(w, app, count=30)
    new = burst(w, "Bob", "NEW", count=20)
    w.apply_deletion(Deletion("twitch", msg_id="OLD-3", source="twitch:chan"))
    w.apply_deletion(Deletion("twitch", msg_id="NEW-3", source="twitch:chan"))
    assert "OLD 3 (deleted)" in lines(w.view)[3]
    w.view.jump.click()
    # a ban between the click and the drawn lines reaches old and missed lines
    w.apply_deletion(Deletion("twitch", msg_id="OLD-5", source="twitch:chan"))
    w.apply_deletion(Deletion("twitch", msg_id="NEW-5", source="twitch:chan"))
    assert "OLD 5 (deleted)" in lines(w.view)[5]  # at once
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in old + new] and not rebuilt
    struck = [i for i, text in enumerate(lines(w.view)) if text.endswith("(deleted)")]
    assert struck == [3, 5, 33, 35]


def test_ban_reaches_a_hidden_group_that_is_still_catching_up(window, app):
    w = window
    second = w.add_group()
    second.rows["twitch"].edit.setText("chan")
    w.tabs.setCurrentIndex(0)
    scrolled_up(w, app)
    w.pause_chat(True)
    w.pause_chat(False)
    assert second in w._catch_up
    w.apply_deletion(Deletion("twitch", user_id="alice", source="twitch:chan"))
    assert all(text.endswith("(deleted)") for text in lines(second.view))


def test_lines_pushed_out_while_scrolled_up_leave_no_gap(window, app):
    w = window
    old, rebuilt = scrolled_up(w, app, count=MAX_MESSAGES)
    new = burst(w, "Bob", "NEW", count=30)  # the history lost the 30 oldest, the view still shows them
    assert old[0].uid not in w.messages and w.view.shown_uids()[0] == old[0].uid
    w.view.jump.click()
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in old[30:] + new] and in_step(w) and not rebuilt
    # everything shown was pushed out: nothing to add to
    w.view.verticalScrollBar().setValue(0)
    burst(w, "Carol", "MORE", count=30)
    latest = burst(w, "Dave", "LATEST")
    w.view.jump.click()
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in latest] and in_step(w) and rebuilt == [MAX_MESSAGES]


def test_scrolling_up_again_before_the_missed_lines_are_drawn(window, app):
    w = window
    old, rebuilt = scrolled_up(w, app)
    new = burst(w, "Bob", "NEW", count=20)
    w.view.jump.click()
    w.view.verticalScrollBar().setValue(0)
    settle(app, w)
    assert not w.view.follow and w.view.shown_uids() == [m.uid for m in old] and w.view.held
    w.view.jump.click()
    settle(app, w)
    assert w.view.shown_uids() == [m.uid for m in old + new] and in_step(w) and not rebuilt


def test_many_missed_lines_come_in_portions_without_a_gap(window, app):
    w = window
    old, rebuilt = scrolled_up(w, app)
    new = burst(w, "Bob", "NEW", count=300)
    w.view.jump.click()
    w._render_step()
    assert w.view.shown_uids() == [m.uid for m in old + new[:30]] and w.view.held
    assert w.view.shown_uids() == list(w.view.retained_messages)
    new += burst(w, "Carol", "MEANWHILE", count=5)  # behind the lines still missing
    w.apply_deletion(Deletion("twitch", msg_id="NEW-10", source="twitch:chan"))
    w.apply_deletion(Deletion("twitch", msg_id="NEW-200", source="twitch:chan"))
    w._render_step()
    w.view.verticalScrollBar().setValue(0)  # up again with lines still missing
    settle(app, w)
    count = len(w.view.shown_uids())
    assert 130 < count < 300 and w.view.held and not w.view.follow and not w._catch_up
    w.view.jump.click()
    while w._catch_up:
        QTest.qWait(5)
    assert w.view.shown_uids() == [m.uid for m in old + new] and in_step(w) and not rebuilt
    assert not w.view.held and w.view._at_bottom()
    assert [i for i, text in enumerate(lines(w.view)) if text.endswith("(deleted)")] == [110, 300]


def test_returning_does_not_bring_back_what_quiet_mode_left_out(window, app):
    w = window
    old, rebuilt = scrolled_up(w, app)
    quiet = w.panels[0].quiet
    quiet.enabled, quiet.on_rate = True, 1
    burst(w, "Bob", "SPAM", count=30)
    w.add_message(ChatMessage("twitch", "chan", "Mod", "KEEP", user_id="mod", msg_id="keep",
                              source="twitch:chan", badges=("moderator",)))
    w._flush_messages()
    assert quiet.active and quiet.hidden == 30
    w.view.jump.click()
    settle(app, w)
    assert not rebuilt and in_step(w) and len(lines(w.view)) == len(old) + 1 and "KEEP" in lines(w.view)[-1]
    w.apply_deletion(Deletion("twitch", user_id="bob", source="twitch:chan"))
    quiet.enabled = False  # everything is shown again: with the ban that came meanwhile
    w.view.verticalScrollBar().setValue(0)
    w.view.jump.click()
    settle(app, w)
    assert rebuilt == [len(old) + 31] and in_step(w)
    spam = [text for text in lines(w.view) if "Bob" in text]
    assert len(spam) == 30 and all(text.endswith("(deleted)") for text in spam)


def test_source_removed_before_the_missed_lines_are_drawn(window, app):
    w = window
    scrolled_up(w, app)
    burst(w, "Bob", "NEW", count=20)
    w.view.jump.click()
    w.panels[0].rows["twitch"].edit.setText("replacement")
    settle(app, w)
    assert w.view.toPlainText() == "" and w.view.follow and not w._catch_up


def test_closing_before_the_missed_lines_are_drawn(window, app):
    w = window
    old, _rebuilt = scrolled_up(w, app)
    burst(w, "Bob", "NEW", count=20)
    w.view.jump.click()
    w.close()
    QTest.qWait(50)
    assert not w._catch_up and not w._render_step_timer.isActive()
    assert w.view.shown_uids() == [m.uid for m in old]

# SPDX-License-Identifier: GPL-3.0-or-later
"""Bans, images and translations of one batch change their lines together, and lose nothing by it."""
import pytest
from chat_lines import lay_out, reading
from chat_lines import lines as lines_of
from PyQt6.QtNetwork import QNetworkAccessManager
from PyQt6.QtTest import QTest
from test_chat_view import png
from test_gui import app  # noqa: F401 – shared fixtures
from test_gui import window as base_window  # noqa: F401 – shared fixtures
from test_image_limits import ControlledReply

from multichat.chat.models import ChatMessage, Deletion
from multichat.platforms import favicons
from multichat.ui import chat_view, main_window
from multichat.ui.chat_view import ChatView
from multichat.ui.main_window import MAX_MESSAGES

SOURCE = "twitch:chan"


@pytest.fixture
def window(base_window, monkeypatch):
    monkeypatch.setattr(QNetworkAccessManager, "get", lambda self, request: ControlledReply(self, request))
    monkeypatch.setattr(main_window, "save_config", lambda *_: None)
    w = base_window
    w.panels[0].rows["twitch"].edit.setText("chan")
    w.show()
    w.updates = []
    for v in w.views():
        update = v.update_messages
        monkeypatch.setattr(v, "update_messages",
                            lambda items, u=update: (w.updates.append(len(items)), u(items))[1])
    return w


def message(user, text, **kw):
    return ChatMessage("twitch", "chan", user, text, user_id=user.lower(), msg_id=text, source=SOURCE, **kw)


def ban(user):
    return Deletion("twitch", user_id=user.lower(), source=SOURCE)


def deliver(w, *events):
    """One batch, as the readers' mailbox hands it over."""
    for event in events:
        w._incoming.put(event)
    w._flush_messages()


def lines(w):
    return lines_of(w.view)


def struck(w):
    return [i for i, text in enumerate(lines(w)) if text.endswith("(deleted)")]


def settle(w):
    QTest.qWait(200)
    assert not w._render_timer.isActive() and not w._image_timer.isActive()


# ---- deletions ----------------------------------------------------------------- #
def test_a_wave_of_bans_is_struck_in_one_go_and_at_once(window):
    w = window
    deliver(w, *(message(f"U{i % 50}", f"line {i}") for i in range(100)))
    deliver(w, *(ban(f"U{i}") for i in range(0, 50, 2)))
    assert w.updates == [50]
    assert struck(w) == [i for i in range(100) if i % 2 == 0] and not w._render_timer.isActive()


def test_more_than_200_deleted_lines_do_not_wait_for_a_rebuild(window):
    w = window
    deliver(w, *(message(f"U{i % 5}", f"line {i}") for i in range(250)), message("Good", "stays"))
    deliver(w, *(ban(f"U{i}") for i in range(5)))
    assert struck(w) == list(range(250)) and not w._render_timer.isActive()
    deliver(w, *(message("Good", f"more {i}") for i in range(250)))
    deliver(w, Deletion("twitch", clear_all=True, source=SOURCE))
    assert struck(w) == list(range(501)) and not w._render_timer.isActive()


def test_order_of_messages_and_deletions_within_a_batch(window):
    w = window
    deliver(w, message("Eve", "old"))
    deliver(w, message("Eve", "before"), ban("Eve"), message("Eve", "after"), message("Bob", "hi"),
            Deletion("twitch", msg_id="hi", source=SOURCE), Deletion("twitch", user_id="eve", source="twitch:other"))
    assert [text.split(": ", 1)[1] for text in lines(w)] == ["old (deleted)", "before (deleted)", "after", "hi (deleted)"]


def test_bans_reach_lines_only_a_scrolled_up_view_still_shows(window):
    w = window
    old = [message(f"U{i % 10}", f"OLD {i}") for i in range(MAX_MESSAGES)]
    deliver(w, *old)
    settle(w)
    w.view.verticalScrollBar().setValue(0)
    # OLD 0 leaves the history in the same batch, just before its deletion
    deliver(w, message("New", "new 0"), Deletion("twitch", msg_id="OLD 0", source=SOURCE),
            message("New", "new 1"), Deletion("twitch", msg_id="OLD 1", source=SOURCE), ban("U7"))
    assert old[0].uid not in w.messages and old[1].uid not in w.messages
    assert struck(w) == [0, 1, *range(7, MAX_MESSAGES, 10)]


def test_a_ban_is_shown_even_if_another_line_of_the_batch_fails(window, monkeypatch):
    w = window
    deliver(w, message("Eve", "bad"))

    def broken(_m):
        raise RuntimeError("broken line")

    monkeypatch.setattr(w.translations, "prepare", broken)
    with pytest.raises(RuntimeError):
        deliver(w, ban("Eve"), message("Bob", "x"))
    assert struck(w) == [0]


def test_reading_position_stays_when_lines_above_change_height(window):
    w = window
    deliver(w, *(message(f"U{i}", "x" * (i % 100) + f" {i}") for i in range(300)))
    settle(w)
    bar = w.view.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    assert not w.view.follow
    lay_out(w.view)
    anchor, height = reading(w.view), bar.maximum()
    deliver(w, *(ban(f"U{i}") for i in range(100)))
    lay_out(w.view)
    assert bar.maximum() > height  # " (deleted)" took another row in some of them
    assert reading(w.view) == anchor and not w.view.follow


# ---- update_messages --------------------------------------------------------------- #
@pytest.mark.parametrize("changed", [[0], [0, 199], [3, 4, 5, 90, 91, 170], list(range(0, 200, 61)), list(range(200))])
def test_update_gives_the_same_chat_as_drawing_it_anew(app, changed):
    items = [(i + 1, f"line {i}", None) for i in range(200)]
    new = {i + 1: (i + 1, f"<b>changed {i}</b>", chat_view.MENTION_BG if i % 2 else None) for i in changed}
    pictures = []
    for updated in (True, False):
        v = ChatView()
        v.resize(400, 300)
        v.show()
        v.append_many(items if updated else [new.get(item[0], item) for item in items])
        lay_out(v)
        if updated:
            assert v.update_messages(list(new.values())) == len(changed)
            lay_out(v)
        assert v.shown_uids() == list(range(1, 201))
        shown = [v.viewport().grab().toImage()]
        v.verticalScrollBar().setValue(0)
        shown.append(v.viewport().grab().toImage() if v.place() is None else None)
        pictures.append((v.toPlainText(), v.verticalScrollBar().maximum(), shown))
        v.close()
    assert pictures[0] == pictures[1]


# ---- images ---------------------------------------------------------------------- #
def emote_message(i, key):
    return message(f"U{i}", f"E{i}", parts=[("text", "look ", ""), ("emote", key, f"Name{i}")])


def test_failed_and_returned_images_change_their_lines_once(window):
    w, v = window, window.view
    keys = [f"https://cdn.invalid/{i}.png" for i in range(20)]
    deliver(w, *(emote_message(i, keys[i % 20]) for i in range(60)))
    settle(w)
    for key in keys:
        v._failed_image(key)
    settle(w)
    assert w.updates == [60]
    assert [text.split("look ")[1] for text in lines(w)] == [f"Name{i}" for i in range(60)]
    w.updates.clear()
    for key in keys:
        v.failed.pop(key)
        v.image_restored.emit(key)
    settle(w)
    assert w.updates == [60] and "Name" not in v.toPlainText()


def test_a_returned_image_is_laid_out_once_at_its_real_size(window):
    w, v = window, window.view
    key = "https://cdn.invalid/wide.png"
    deliver(w, emote_message(0, key))
    v._failed_image(key)
    settle(w)
    v._image_data(key, png(60, 20))
    assert not v._relayout.isActive()  # its line is rendered again anyway
    settle(w)

    row = v.rows[0]
    shown = row.doc.firstBlock().layout().lineAt(0).naturalTextWidth()
    row.doc = None  # laid out anew: no other width comes out
    lay_out(v)
    assert "Name0" not in v.toPlainText() and w.updates == [1, 1]
    assert shown == row.doc.firstBlock().layout().lineAt(0).naturalTextWidth()


def test_image_lines_of_a_scrolled_up_view_and_platform_icons(window):
    w, v = window, window.view
    key = "https://cdn.invalid/old.png"
    deliver(w, emote_message(0, key), *(message("A", f"a {i}") for i in range(MAX_MESSAGES - 1)))
    settle(w)
    v.verticalScrollBar().setValue(0)
    deliver(w, message("B", "pushes the first line out of the history"))
    v._failed_image(key)
    settle(w)
    assert lines(w)[0].endswith("look Name0") and w.updates == [1]
    w._image_changed(favicons()["twitch"][0])  # on every line: a full re-render, as before
    assert w._render_timer.isActive() and not w._changed_images


def test_nothing_is_drawn_for_images_after_closing(window):
    w = window
    deliver(w, emote_message(0, "https://cdn.invalid/0.png"))
    w._image_changed("https://cdn.invalid/0.png")
    w.close()
    assert not w._image_timer.isActive()
    w._image_changed("https://cdn.invalid/0.png")
    assert not w._image_timer.isActive() and not w.updates


# ---- translations ------------------------------------------------------------------ #
def test_translations_of_one_answer_change_their_lines_once(window):
    w, t = window, window.translations
    msgs = [message(f"U{i}", f"text {i % 30}") for i in range(40)]
    deliver(w, *msgs)
    keys = [(f"text {i}", "en") for i in range(30)]
    t.waiting = {k: [(m, False) for m in msgs if m.text == k[0]] for k in keys}
    answer = [(f"translated {i}", "es") for i in range(28)] + [("", "es"), ("text 29", "es")]
    t._done(keys, ("ok", answer))
    assert w.updates == [38] and not t.waiting  # two texts had nothing to show
    shown = lines(w)
    for i, m in enumerate(msgs):
        n = i % 30
        assert m.translation == (f"translated {n}" if n < 28 else "")
        assert shown[i].split(": ", 1)[1] == (f"translated {n}\ntext {n}" if n < 28 else f"text {n}")
    assert t.cache[keys[29]] == ""


def test_a_deletion_before_the_translation_arrives_stays_struck(window):
    w, t = window, window.translations
    m = message("Eve", "malo")
    deliver(w, m)
    deliver(w, ban("Eve"))
    t.waiting = {("malo", "en"): [(m, False)]}
    t._done([("malo", "en")], ("ok", [("bad", "es")]))
    assert struck(w) == [0] and "bad" not in w.view.toPlainText()

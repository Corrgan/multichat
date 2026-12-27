# SPDX-License-Identifier: GPL-3.0-or-later
"""Switching, editing and closing groups does only the work that is needed – with the same result."""
import pytest
from PyQt6.QtCore import QByteArray
from PyQt6.QtTest import QTest
from test_gui import app  # noqa: F401 – shared fixtures
from test_gui import window as base_window  # noqa: F401 – shared fixtures
from test_image_limits import GIF2

from multichat.chat.message_log import MessageLog
from multichat.chat.models import ChatMessage
from multichat.ui import main_window
from multichat.ui.chat_view import ChatView


@pytest.fixture
def window(base_window, monkeypatch):
    monkeypatch.setattr(main_window, "save_config", lambda *_: None)
    w = base_window
    w.panels[0].rows["twitch"].edit.setText("one")
    for name in ("two", "three"):
        w.add_group().rows["twitch"].edit.setText(name)
    w.tabs.setCurrentIndex(0)
    w.resize(1100, 700)
    w.show()
    QTest.qWaitForWindowExposed(w)
    return w


def say(w, source, *names, **kw):
    platform, _sep, channel = source.partition(":")
    out = [ChatMessage(platform or "twitch", channel or "x", n, f"{n} {i}", source=source, msg_id=f"{source}{n}{i}{id(w)}",
                       **{"user_id": n.lower(), **kw}) for i, n in enumerate(names)]
    for m in out:
        w.add_message(m)
    w._flush_messages()
    return out


# ---- showing a group ------------------------------------------------------- #
@pytest.fixture
def widths(monkeypatch):
    """(view, width) of every layout of a chat view."""
    seen, original = [], ChatView.resizeEvent

    def resized(self, event):
        seen.append((self, event.size().width()))
        original(self, event)

    monkeypatch.setattr(ChatView, "resizeEvent", resized)
    return seen


def test_switching_tabs_lays_the_chat_out_once_at_its_final_width(window, app, widths):
    w = window
    QTest.qWait(50)
    for i in (1, 2, 0, 1):
        widths.clear()
        w.tabs.setCurrentIndex(i)
        QTest.qWait(30)
        view = w.panels[i].view
        assert [p.isVisible() for p in w.panels] == [j == i for j in range(3)]
        assert w.panels[i].geometry() == w.side.contentsRect()
        assert [x for v, x in widths if v is view] in ([], [view.viewport().width()])
    widths.clear()
    w.tabs.setCurrentIndex(0)  # shown before, the window has kept its size: nothing to lay out
    QTest.qWait(30)
    assert widths == []
    w.resize(1000, 700)
    QTest.qWait(30)
    widths.clear()
    w.tabs.setCurrentIndex(1)  # the window was resized meanwhile
    QTest.qWait(30)
    assert widths == [(w.panels[1].view, w.panels[0].view.viewport().width())]


def test_a_new_or_closed_group_does_not_squeeze_the_one_on_screen(window, app, widths):
    w = window
    QTest.qWait(50)
    views = {p.view: p for p in w.panels}
    full = w.view.viewport().width()
    widths.clear()
    new = w.add_group()  # no closed group to reuse: a new panel goes into the splitter
    QTest.qWait(50)
    assert new.isVisible() and [x for v, x in widths if v in views] == []
    w.tabs.setCurrentIndex(2)
    QTest.qWait(50)
    widths.clear()
    w.close_group(new)
    w.open_group(w.catalog[-1]["id"])
    QTest.qWait(50)
    assert {x for v, x in widths if v in views} <= {full}


def test_side_by_side_lays_out_once_and_keeps_dragged_widths(window, app, widths):
    w = window
    w.side_action.trigger()
    QTest.qWait(50)
    widths.clear()
    w.panels[1].tick.click()
    QTest.qWait(50)
    assert w.panels[0].isVisible() and w.panels[1].isVisible() and not w.panels[2].isVisible()
    assert len([x for v, x in widths if v is w.panels[1].view]) == 1
    w.side.moveSplitter(w.side.sizes()[0] + 90, 1)
    QTest.qWait(50)
    dragged = w.side.sizes()
    w.tabs.setCurrentIndex(0)
    w._show_panels()
    QTest.qWait(50)
    assert w.side.sizes() == dragged
    w.panels[1].view.setFocus()
    widths.clear()
    w.side_action.trigger()  # off: one layout for the group that stays
    QTest.qWait(50)
    active = w.active_panel()
    assert [p for p in w.panels if p.isVisible()] == [active] and active.geometry() == w.side.contentsRect()
    assert widths == [(active.view, active.view.viewport().width())]


def test_being_shown_as_a_tab_does_not_make_a_group_wider_side_by_side(window, app):
    w = window
    fourth = w.add_group()
    for i in (1, 3, 0):  # one that was there from the start, a new one; the third is never shown
        w.tabs.setCurrentIndex(i)
        QTest.qWait(30)
    w.resize(1900, 700)
    w.side_action.trigger()
    for panel in (w.panels[1], w.panels[2], fourth):
        panel.tick.click()
        QTest.qWait(30)
    sizes = w.side.sizes()[1:]
    assert max(sizes) - min(sizes) <= 1, sizes


# ---- the history follows the channels --------------------------------------- #
def full_recount(w):
    log = MessageLog(w.message_log.per_group)
    for m in w.messages.values():
        log.add(m, w.panels_for(m))
    return log


def test_history_after_every_edit_equals_a_full_recount(window, app, monkeypatch):
    w = window
    monkeypatch.setattr(w.message_log, "per_group", 6)
    _first, second, third = w.panels
    third.rows["kick"].edit.setText("one")
    second.rows["youtube"].edit.setText("@shared")
    third.rows["youtube"].edit.setText("@shared")

    def check():
        full, log = full_recount(w), w.message_log
        assert list(log.messages) == list(full.messages) and log._count == full._count
        assert {g: list(q) for g, q in log._groups.items()} == {g: list(q) for g, q in full._groups.items()}

    def talk():
        for source in ("twitch:one", "twitch:two", "youtube:@shared", "kick:one", ""):
            say(w, source, *"ABCD")
        check()

    talk()
    kept = {g: q for g, q in w.message_log._groups.items()}
    fourth = w.add_group()
    for c in "new":
        QTest.keyClicks(fourth.rows["twitch"].edit, c)
        check()
    fourth.name.setText("Named")
    assert all(w.message_log._groups[g] is q for g, q in kept.items())  # nobody talks there: nothing was counted again
    fourth.rows["youtube"].edit.setText("@shared")  # a channel with history gets one more group
    check()
    assert len(w.message_log._groups[fourth]) == 4
    talk()
    second.rows["youtube"].edit.setText("")  # leaves one of its groups: the others keep its lines
    check()
    assert w.panels_for(say(w, "youtube:@shared", "E")[0]) == [third, fourth]
    w.tabs.moveTab(0, 2)  # another first group: it takes over the messages without a source
    check()
    talk()
    w.close_group(third)
    check()
    assert third not in w.message_log._groups
    w.close_group(w.panels[0])
    check()
    talk()


def test_a_closed_group_frees_its_images_a_cleared_chat_keeps_them(window, app):
    w = window
    panel = w.panels[1]
    for pn in w.panels[:2]:
        for name in "ab":
            url = f"https://cdn.invalid/{name}.gif"
            pn.view._store(url, pn.view._decode(url, QByteArray(GIF2)))
        pn.view._stopped.add("https://cdn.invalid/c.gif")
    w.clear_chat()  # goes on with the same emotes: loading them all again would show
    assert all(len(pn.view.cache) == len(pn.view.movies) == 2 for pn in w.panels[:2])
    w.close_group(panel)
    v = panel.view
    assert not v.cache and not v.movies and not v._stopped
    assert v.cache.byte_size == v._movie_bytes == v._movie_working_bytes == v._frame_cache_bytes == 0
    assert len(w.panels[0].view.cache) == 2  # the other group's stay
    assert w.add_group() is panel
    v._store(url, v._decode(url, QByteArray(GIF2)))
    assert url in v.cache and url in v.movies


def test_closing_a_group_updates_the_window_once(window, app, monkeypatch):
    w = window
    panel = w.panels[1]
    panel.name.setText("Two")
    panel.rows["kick"].edit.setText("two")
    panel.rows["kick"].video.setChecked(False)
    calls = []
    original = type(w)._rows_changed
    monkeypatch.setattr(type(w), "_rows_changed", lambda self: (calls.append(1), original(self))[1])
    w.close_group(panel)
    assert calls == [1]
    assert panel.name.text() == "" and not panel.keys() and panel.rows["kick"].video.isChecked()
    assert "twitch:two" not in w._route and [w.tabs.tabText(i) for i in range(2)] == ["one", "three"]
    cfg = next(g for g in w.catalog if g["name"] == "Two")  # what was entered stays in the sidebar
    assert [(c["platform"], c["channel"], c["video"]) for c in cfg["channels"]] == [("twitch", "two", True), ("kick", "two", False)]
    assert w.add_group() is panel
    panel.rows["twitch"].edit.setText("again")  # the reused fields report edits again
    assert w._route["twitch:again"] == [panel] and calls[1:]


# ---- selecting a user -------------------------------------------------------- #
def test_selection_and_last_message_are_the_same_as_from_the_whole_history(window, app, monkeypatch):
    """Same name on another platform or channel, users without an ID, an ID that reads like a name,
    a paused group with lines the history has already dropped."""
    from multichat.ui.moderation import store

    w = window
    monkeypatch.setattr(w.message_log, "per_group", 12)
    monkeypatch.setattr(store, "HISTORY_USERS", 2)  # the user card's history alone does not know most of them
    w.panels[0].rows["kick"].edit.setText("one")
    w.view._set_follow(False)
    for _ in range(2):
        for source in ("twitch:one", "kick:one", "twitch:two"):
            say(w, source, "Ann", "Bob", "Ann", "Cid")
            say(w, source, "Ann", "Bob", user_id=None)
            say(w, source, "Dora", user_id="ann")
    if not w._retained_only():
        pytest.fail("no paused lines")
    everything = list(w.known_messages())
    assert len(everything) > len(w.messages)
    everything[-3].deleted = everything[5].deleted = True
    key, context = w.mod.history.key, w.mod.history.context_key
    updated = []
    monkeypatch.setattr(w, "update_lines", lambda msgs: updated.append({m.uid for m in msgs}))
    before = None
    for m in [*everything, None]:
        updated.clear()
        w.mod.select(m)
        now = key(m) if m else None
        assert w.view.selected == now
        changed = {x.uid for x in everything if key(x) in (before, now)}
        assert updated == ([] if now == before else [changed])
        before = now
        if m:
            same = [x for x in everything if context(x) == context(m) and x.msg_id and not x.deleted]
            assert w.mod.last_deletable(m) is max(same, key=lambda x: (x.timestamp, x.uid), default=None)


# ---- titles ------------------------------------------------------------------ #
def test_titles_only_touch_the_tab_bar_and_the_sidebar_when_something_changed(window, app, monkeypatch):
    w = window
    w._update_titles()
    calls = []
    for name in ("setTabText", "setTabTextColor", "setTabIcon"):
        original = getattr(w.tabs, name)
        monkeypatch.setattr(w.tabs, name, lambda *a, n=name, f=original: (calls.append((n, a[0])), f(*a))[1])
    monkeypatch.setattr(w.sidebar, "update_groups", lambda *a, f=w.sidebar.update_groups: (calls.append("sidebar"), f(*a))[1])
    w._update_titles()
    assert calls == []
    say(w, "twitch:two", "Ann", "Bob")
    assert calls == [("setTabText", 1)] and w.tabs.tabText(1) == "two (2)"  # the sidebar shows no counters
    calls.clear()
    w.panels[1].mentions = 1
    w._update_titles()
    assert calls == [("setTabText", 1), ("setTabTextColor", 1)] and w.tabs.tabText(1) == "two (@2)"
    calls.clear()
    w.tabs.setCurrentIndex(1)
    assert w.tabs.tabText(1) == "two" and not w.tabs.tabTextColor(1).isValid() and "sidebar" not in calls
    calls.clear()
    w.panels[2].name.setText("Third")
    assert calls == [("setTabText", 2), "sidebar"]
    calls.clear()
    w.live_watch.live["twitch:one"] = True
    w._live_changed()
    assert calls == [("setTabIcon", 0), "sidebar"] and "one" in w.tabs.tabToolTip(0)
    w.live_watch.live.clear()
    w._live_changed()
    assert w.tabs.tabIcon(0).isNull() and w.tabs.tabToolTip(0) == ""


def test_the_dot_of_a_group_that_is_not_open_still_reaches_the_sidebar(window, app):
    w = window
    gid = w.panels[2].gid
    w.close_group(w.panels[2])
    row = lambda: w._row(w.group_cfg(gid))
    item = w.sidebar._folder_child(gid)
    assert item.icon(0).isNull() and not row().live
    w.live_watch.live["twitch:three"] = True
    w._live_changed()
    assert not w.sidebar._folder_child(gid).icon(0).isNull()
    w.live_watch.live["twitch:three"] = False
    w._live_changed()
    assert w.sidebar._folder_child(gid).icon(0).isNull()

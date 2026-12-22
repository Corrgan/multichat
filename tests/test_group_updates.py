# SPDX-License-Identifier: GPL-3.0-or-later
"""Switching, editing and closing groups does only the work that is needed – with the same result."""
import pytest
from PyQt6.QtTest import QTest
from test_gui import app  # noqa: F401 – shared fixtures
from test_gui import window as base_window  # noqa: F401 – shared fixtures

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

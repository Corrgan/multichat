# SPDX-License-Identifier: GPL-3.0-or-later
"""Keyboard: Ctrl+Tab / Ctrl+Shift+Tab and Ctrl+1…9 switch the group."""
from collections import Counter

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from test_gui import app, window  # noqa: F401 – fixtures

CTRL, SHIFT = Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier


def _three_groups(w):
    w.add_group()
    w.add_group()
    w.show()
    w.activateWindow()
    w.tabs.setCurrentIndex(0)
    w.input.setFocus()
    QApplication.processEvents()


def _press(w, key, mods=CTRL):
    QTest.keyClick(QApplication.focusWidget() or w, key, mods)
    QApplication.processEvents()
    return w.panels.index(w.active_panel())


def test_switching_groups(window):
    w = window
    _three_groups(w)
    assert [_press(w, Qt.Key.Key_Tab) for _ in range(3)] == [1, 2, 0]
    assert _press(w, Qt.Key.Key_Backtab, CTRL | SHIFT) == 2
    assert _press(w, Qt.Key.Key_2) == 1
    assert _press(w, Qt.Key.Key_9) == 1  # there is no ninth group
    assert _press(w, Qt.Key.Key_1) == 0
    w.view.setFocus()  # also with the chat focused
    assert _press(w, Qt.Key.Key_Tab) == 1


def test_switching_side_by_side(window):
    w = window
    _three_groups(w)
    w.side_action.setChecked(True)
    for panel in w.panels:
        panel.tick.setChecked(True)
    w.panels[1].tick.setChecked(False)  # not on screen: stepping leaves it out
    w._side_active = w.panels[2]  # as after a click into that group
    assert _press(w, Qt.Key.Key_1) == 0  # tab 1 was selected all along
    assert _press(w, Qt.Key.Key_Tab) == 2
    assert _press(w, Qt.Key.Key_Tab) == 0
    w.side_action.setChecked(False)


def test_no_key_is_used_twice(window):
    keys = Counter(k.toString() for a in window.findChildren(QAction) for k in a.shortcuts())
    assert {"Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+1", "Ctrl+9"} <= set(keys)
    assert not {k: n for k, n in keys.items() if n > 1}
    standard = {QKeySequence(s).toString() for s in (QKeySequence.StandardKey.Copy, QKeySequence.StandardKey.Paste,
                                                     QKeySequence.StandardKey.SelectAll, QKeySequence.StandardKey.Undo)}
    assert not standard & set(keys)

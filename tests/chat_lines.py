# SPDX-License-Identifier: GPL-3.0-or-later
"""What tests see of a chat view: its lines, where they are on screen and which one is being read."""
from math import inf

from PyQt6.QtCore import QPoint
from PyQt6.QtTest import QTest


def lay_out(view) -> None:
    """Everything the view does step by step, at once: the screen, then the height of every line."""
    view.place()
    while view.work_some(inf):
        view._lines.told = 0.0


def drawn(view) -> None:
    """Waits until the view itself has drawn what changed, through the real event loop."""
    assert view.isVisible()
    for _ in range(400):
        QTest.qWait(5)
        if view not in view._turns._due and not view._place_before_paint and not view._repaint_pending:
            return
    raise AssertionError("the view is never done")


def lines(view) -> list[str]:
    """The text of each message (a translation and its original are one)."""
    return [view._text(row) for row in view.rows]


def row_of(view, uid):
    return next(row for row in view.rows if row.uid == uid)


def place_of(view, uid, text, offset=1) -> QPoint:
    """The middle of a character of this message on screen: `offset` characters into `text`."""
    row, y = next((row, y) for row, y in view._shown if row.uid == uid)
    at = row.text.index(text) + offset
    line = row.doc.firstBlock().layout().lineForTextPosition(at)
    return QPoint(round(line.cursorToX(at)[0]) + view._left(row), round(y + line.y() + line.height() / 2))


def reading(view) -> tuple[int, int, int]:
    """(message, character, pixels above the edge) of the text line at the top of the screen."""
    view.place()
    row, y = next((row, y) for row, y in view._shown if y + row.height > 0)
    return row.uid, *view._char_at(row, -y)


def background(view, uid) -> str | None:
    """The colour painted behind a line, as the screen shows it (None: only the chat's own)."""
    y = next(y for row, y in view._shown if row.uid == uid)
    colour = view.viewport().grab().toImage().pixelColor(view.viewport().width() - 8, y + 1).name()
    return None if colour == view._background.name() else colour

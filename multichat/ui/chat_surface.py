# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""The drawing surface of the chat: many small text documents, one per line, instead of a big one.

One QTextDocument for the whole chat lays out everything between the first and the last line changed,
and all of it when the width changes (~80 ms for 1000 lines). Here a line is laid out when it is needed:
the lines on screen first, a few milliseconds per turn of the event loop, the others while nothing else
is to be done – until then only the length of the scroll bar is an estimate. What the surface shows and
where an image comes from is decided by its subclass (chat_view.ChatView).

It is a QListView because PyQt offers no accessibility interface to implement: screen readers get the
list of lines from it. Layout, painting, scrolling, mouse and keys are done here."""
from __future__ import annotations

import html
import logging
import time
from bisect import bisect_right
from math import ceil, inf

from PyQt6 import sip
from PyQt6.QtCore import (
    QAbstractListModel,
    QCoreApplication,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QRect,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAbstractTextDocumentLayout,
    QClipboard,
    QColor,
    QDrag,
    QFontMetricsF,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QRegion,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextLayout,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QAbstractSlider,
    QApplication,
    QListView,
    QMenu,
    QStyle,
    QStyleHintReturnVariant,
    QStyleOption,
)

from .copytext import PICTURES, ChatMime, line_text

log = logging.getLogger("multichat")

MARGIN = 4  # around the chat
HIGHLIGHT_INDENT = 4  # highlighted lines start further right …
HIGHLIGHT_GAP = 3  # … and keep a distance to their neighbours
KEEP_DOCUMENTS = 120  # laid out lines kept in memory; all others only keep their height
SLICE = 0.004  # seconds of layout per turn of the event loop
WORK_EVERY_MS = 6  # pause between two turns of background work …
HURRY_AGAIN = 0.025  # seconds
REST = 0.004  # … which never follows directly on a repaint: both together would be felt
TELL_EVERY = 0.2  # seconds between two reports to screen readers (each makes Qt repaint everything)
ZOOM_MS = 60  # Ctrl+wheel: the steps of one turn of the wheel are one change


class Row:
    """A line of the chat. message is None for lines given as HTML."""

    __slots__ = ("bg", "broken", "doc", "height", "html", "message", "no", "pictures", "text", "uid", "version", "width")

    def __init__(self, uid: int, message=None, markup: str | None = None, bg: str | None = None) -> None:
        self.uid, self.message, self.html, self.bg = uid, message, markup, bg
        self.no = 0  # consecutive: a row's place is no − the first row's no
        self.doc: LineDocument | None = None
        self.text: str | None = None  # as the document has it, pictures are U+FFFC
        self.pictures: frozenset[str] = frozenset()  # addresses of those whose size decides the layout
        self.width = self.height = 0  # laid out for this width (0: not at all), height is an estimate until then
        self.version = 0  # changes with everything that makes the line look different
        self.broken = False  # rendering or painting it failed once


class LineDocument(QTextDocument):
    """Asks only the view for images. QTextDocument's own loadResource() must never be reached: it reads
    local files. For the same reason the answer is always an image – without one Qt opens the address itself."""

    def __init__(self, view: ChatSurface) -> None:
        super().__init__()
        self._view = view

    def loadResource(self, kind, url):
        # never kept with addResource(): the view's image limits would no longer hold
        try:
            return self._view.loadResource(kind, url)
        except Exception:
            log.exception("Chat image could not be looked up")
            return self._view.placeholder


class OutOfTime(Exception):
    """The slice is used up, the rest follows in the next turn of the event loop."""


class Turns(QObject):
    """One piece of work per turn of the event loop, for all chat views together: with five groups side by
    side each would keep to its few milliseconds, but the window stood still for the sum of them."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._due: dict[ChatSurface, None] = {}  # the lines on screen changed
        self._work: dict[ChatSurface, None] = {}  # something is left to do in the background
        self._painted = self._hurried = 0.0
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._turn)

    def due(self, view: ChatSurface) -> None:
        self._due[view] = None
        self._wake(0)

    def work(self, view: ChatSurface) -> None:
        self._work[view] = None
        self._wake(WORK_EVERY_MS)

    def drop(self, view: ChatSurface) -> None:
        self._due.pop(view, None)
        self._work.pop(view, None)

    def placed(self, view: ChatSurface) -> None:
        self._due.pop(view, None)

    def hurry(self) -> bool:
        """A resized view would be placed before it is painted. Only the first of several does that at once
        (the window was resized), the others show their old lines a few milliseconds longer."""
        now = time.perf_counter()
        if now - self._hurried < HURRY_AGAIN:
            return False
        self._hurried = now
        return True

    def painted(self) -> None:
        self._painted = time.perf_counter()

    def _wake(self, ms: int) -> None:
        if not self._timer.isActive() or self._timer.remainingTime() > ms:
            self._timer.start(ms)

    def _turn(self) -> None:
        todo = self._due or self._work
        if not todo or (not self._due and time.perf_counter() - self._painted < REST):
            if todo:
                self._timer.start(WORK_EVERY_MS)
            return
        view = next(iter(todo))
        del todo[view]
        try:
            if not sip.isdeleted(view) and (view.place_some() if todo is self._due else view.work_some()):
                todo[view] = None  # behind the others
        except Exception:  # one view must not stop the others
            log.exception("Chat layout failed")
        if self._due:
            self._timer.start(1)  # the repaint of this one comes first
        elif self._work:
            self._timer.start(WORK_EVERY_MS)


_turns: Turns | None = None


def turns() -> Turns:
    global _turns
    if _turns is None or sip.isdeleted(_turns):
        _turns = Turns(QApplication.instance())
    return _turns


class Lines(QAbstractListModel):
    """What screen readers see. Follows the chat with a delay, see TELL_EVERY."""

    def __init__(self, view: ChatSurface) -> None:
        super().__init__(view)
        self._view = view
        self.rows: list[Row] = []
        self.stale = False
        self.told = 0.0

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008 – Qt's signature
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole) and 0 <= index.row() < len(self.rows):
            return self._view.spoken(self.rows[index.row()])
        return None

    def follow(self) -> None:
        self.stale, self.told = False, time.perf_counter()
        new, old = list(self._view.rows), self.rows
        gone = next((i for i, row in enumerate(old) if new and row is new[0]), None)
        if gone is None or old[gone:] != new[: len(old) - gone]:
            self.beginResetModel()
            self.rows = new
            self.endResetModel()
            return
        if gone:
            self.beginRemoveRows(QModelIndex(), 0, gone - 1)
            self.rows = old[gone:]
            self.endRemoveRows()
        count = len(self.rows)
        if len(new) > count:
            self.beginInsertRows(QModelIndex(), count, len(new) - 1)
            self.rows = new
            self.endInsertRows()


def _order(spot) -> tuple[int, int]:
    return spot[0].no, spot[1]


class ChatSurface(QListView):
    """Shows rows from top to bottom. A "spot" is a place in the text: (row, position in its document)."""

    follow_changed = pyqtSignal(bool)  # True: sticks to the newest message
    zoom_requested = pyqtSignal(int)  # Ctrl+wheel: steps of the font size

    def __init__(self, background: str, text: str) -> None:
        super().__init__()
        self._background, self._text_color = QColor(background), QColor(text)
        self.max_lines = 0  # 0: no limit
        self.rows: list[Row] = []
        self._by_uid: dict[int, Row] = {}
        self._next_no = 0
        self._documents: dict[Row, None] = {}  # the rows that have one, least recently used first
        self._tops_known: list[int] | None = None
        self._total = 0
        # Follow the newest message until the user scrolls up; back at the bottom (or with the jump
        # button) follow again. A state, not a look at the position: images make lines taller later.
        self.follow = True
        self.paused = False
        # Scrolled up: the line at the top of the screen. (row, pixels of it above the edge, the character
        # there or None: not known yet, pixels of that character's text line above the edge)
        self._reading: tuple[Row, int, int | None, int] | None = None
        self._lost: tuple[list[int], tuple] | None = None  # the same while a filter hides all lines around it
        self._shown: list[tuple[Row, int]] = []  # the rows on screen and their y, as they are painted
        self._picture: list[tuple[Row, int, LineDocument, int, str | None]] = []  # … with all that takes
        self._on_screen: dict[Row, tuple[int, int]] | None = None  # row → (y, version) at the last repaint
        self._repaint_pending = True
        self._place_before_paint = False  # the old picture would be wrong (another size)
        self._keep_pixels = False  # until the lines are placed: the old picture cannot be painted any more
        self._deadline = inf
        self._unmeasured = 0  # rows from the end known to be laid out for the present width
        self._internal = 0  # the scroll bar is moved by the view, not by the user
        self._bar_value = 0
        # selection: where it started, where it ends
        self._selection: tuple[tuple[Row, int], tuple[Row, int]] | None = None
        self._unit: tuple[str, tuple[Row, int], tuple[Row, int]] | None = None  # "word"/"line" a drag extends by
        self._focused_link = False  # the selection is the link the Tab key went to
        self._selecting = self._may_drag = False
        self._pressed_at = QPoint()
        self._mouse = QPoint()
        self._double_click: tuple[float, QPoint] = (-inf, QPoint())
        self._wheel = 0

        self._lines = Lines(self)
        self.setModel(self._lines)
        self.setUniformItemSizes(True)  # or Qt measures every line of its own list after each change (~60 ms)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setAutoScroll(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        viewport = self.viewport()
        viewport.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        viewport.setMouseTracking(True)
        viewport.setCursor(Qt.CursorShape.IBeamCursor)
        self._turns = turns()
        self._scroll_drag = QTimer(self, singleShot=True)
        self._scroll_drag.timeout.connect(self._drag_beyond_edge)
        self._zoom = QTimer(self, singleShot=True, interval=ZOOM_MS)
        self._zoom.timeout.connect(self._zoom_now)
        bar = self.verticalScrollBar()
        bar.setSingleStep(20)
        bar.valueChanged.connect(self._on_scroll)
        bar.actionTriggered.connect(self._on_scroll_action)

    # ---- for the subclass -------------------------------------------------- #
    placeholder = None  # image shown while there is no other

    def loadResource(self, kind, url):
        raise NotImplementedError

    def render_row(self, row: Row) -> tuple[str, str | None]:
        """(HTML, background or None) of a row's message."""
        raise NotImplementedError

    def picture_name(self, address: str) -> str:
        """What a picture is in copied text."""
        return ""

    def stop(self) -> None:
        """No more layout; what is shown stays."""
        self._turns.drop(self)
        self._scroll_drag.stop()
        self._zoom.stop()

    def restyle(self) -> None:
        """Another font: every line is rendered again."""
        self.ensurePolished()
        self._font = self.font()
        metrics = QFontMetricsF(self._font)
        self._line_height, self._char_width = ceil(metrics.height() + 3), metrics.averageCharWidth() * 1.05
        palette = QPalette(self.palette())
        palette.setColor(QPalette.ColorRole.Text, self._text_color)
        self._context = QAbstractTextDocumentLayout.PaintContext()
        self._context.palette = palette
        for row in self.rows:
            self._outdate(row)
        self._tops_known = None
        self._keep_pixels = True
        self._changed()

    # ---- content ------------------------------------------------------------ #
    def _row(self, item) -> Row:
        if isinstance(item, tuple):
            uid, markup, bg = item
            return Row(uid, None, markup, bg)
        return Row(-1, None, item) if isinstance(item, str) else Row(item.uid, item)

    def append_many(self, items) -> None:
        """Adds lines at the end: messages, or (uid, HTML, background or None), or just HTML."""
        for item in items:
            row = self._row(item)
            row.no, self._next_no = self._next_no, self._next_no + 1
            row.height = self._estimate(row)
            self.rows.append(row)
            self._by_uid[row.uid] = row
        gone = len(self.rows) - self.max_lines if self.max_lines else 0
        if gone > 0:
            for row in self.rows[:gone]:
                self._documents.pop(row, None)
                if self._by_uid.get(row.uid) is row:
                    del self._by_uid[row.uid]
            del self.rows[:gone]
        self._lines.stale = True
        self._tops_known = None
        self._changed()

    def rebuild(self, items) -> None:
        """Replaces all lines; keeps following, or while scrolled up the line at the top of the screen
        (if it is gone, the next one that is still there)."""
        after, reading = self._lost or ([], self._reading)
        if self._reading is not None and self.rows:
            after, reading = [row.uid for row in self.rows[self._place_of(self._reading[0]):]], self._reading
        self.rows, self._by_uid, self._documents = [], {}, {}
        self._selection = self._unit = None
        self._reading, self._lost = None, None if self.follow or not after else (after, reading)
        self.append_many(items)
        for uid in after:
            row = self._by_uid.get(uid)
            if row is not None and uid >= 0:
                self._reading = (row, *reading[1:]) if uid == reading[0].uid else (row, 0, 0, 0)
                self._lost = None
                break
        self._changed()

    def update_messages(self, items) -> int:
        """Renders just these lines again (deleted, translated, selected …). Returns how many are shown."""
        done = 0
        for item in items:
            new = self._row(item)
            row = self._by_uid.get(new.uid)
            if row is not None:
                row.message, row.html, row.bg = new.message, new.html, new.bg
                row.broken = False
                self._outdate(row)
                done += 1
        if done:
            self._tops_known = None  # highlighted lines take more room
            self._changed()
        return done

    def _outdate(self, row: Row) -> None:
        """Has to be rendered again; its height stays as an estimate."""
        if row.message is not None:
            row.html = None
        row.doc = row.text = None
        row.width = 0
        row.version += 1
        self._documents.pop(row, None)
        self._unmeasured = 0

    def shown_uids(self) -> list[int]:
        """The messages the view shows, from top to bottom."""
        return [row.uid for row in self.rows]

    def toPlainText(self) -> str:
        """The whole chat; pictures are U+FFFC, as in a text document."""
        return "\n".join(self._text(row) for row in self.rows)

    def _text(self, row: Row) -> str:
        if row.text is None:
            self._read(row, self._markup(row))  # not laid out for it, that takes as long again
            row.doc = None
        return row.text or ""

    def spoken(self, row: Row) -> str:
        """A line for screen readers. One not laid out yet is not laid out for them: they may ask for all."""
        if row.text is not None:
            return line_text(row, 0, None, self.picture_name)
        return f"{row.message.user}: {row.message.text}" if row.message is not None else ""

    # ---- layout --------------------------------------------------------------- #
    def _estimate(self, row: Row) -> int:
        chars = len(row.message.user) + len(row.message.text) + 12 if row.message is not None else len(row.html) // 4
        return max(1, ceil(chars * self._char_width / max(50, self.viewport().width() - 2 * MARGIN))) * self._line_height

    def _markup(self, row: Row) -> str:
        before = row.bg
        if row.html is None and not row.broken:
            try:
                row.html, row.bg = self.render_row(row)
            except Exception:
                log.exception("A chat line could not be rendered")
                row.broken = True
        if row.html is None:  # without any extras
            row.html, row.bg = html.escape(f"{row.message.user}: {row.message.text}"), None
        if row.bg != before:
            self._tops_known = None
        return row.html

    def _build(self, row: Row) -> None:
        """Document and height of a row for the present width; does nothing if it has both."""
        width = self.viewport().width()
        if row.doc is None or row.width != width:
            if time.perf_counter() > self._deadline:
                raise OutOfTime
            if row.doc is None:
                self._read(row, self._markup(row))
            row.doc.setTextWidth(max(1, width - 2 * MARGIN - (HIGHLIGHT_INDENT if row.bg else 0)))
            height = ceil(row.doc.size().height())
            if height != row.height:
                row.height = height
                self._tops_known = None
            row.width = width
            row.version += 1
        self._documents.pop(row, None)
        self._documents[row] = None

    def _read(self, row: Row, markup: str) -> None:
        doc = LineDocument(self)
        doc.setUndoRedoEnabled(False)
        doc.setDocumentMargin(0)
        doc.setDefaultFont(self._font)
        doc.setHtml(markup)
        row.doc, row.text, row.width = doc, doc.toPlainText(), 0
        row.pictures = frozenset(html.unescape(m[1]) for m in PICTURES.finditer(markup) if m[1] and "width=" not in m[2])

    def _place_of(self, row: Row) -> int:
        return max(0, min(len(self.rows) - 1, row.no - self.rows[0].no))

    @staticmethod
    def _gap(above: Row, below: Row) -> int:
        return HIGHLIGHT_GAP if above.bg or below.bg else 0

    def _tops(self) -> list[int]:
        """Every row's distance from the top of the chat, estimated where a row was not laid out yet."""
        if self._tops_known is None:
            tops, y, highlighted = [], MARGIN, None
            for row in self.rows:
                if tops and (row.bg or highlighted):
                    y += HIGHLIGHT_GAP
                tops.append(y)
                y += row.height
                highlighted = row.bg
            self._tops_known, self._total = tops, y + MARGIN
        return self._tops_known

    def _changed(self, *, before_paint: bool = False) -> None:
        """The lines on screen have to be placed again: soon, or before anything is painted at all."""
        self._unmeasured = 0
        if before_paint:
            self._place_before_paint = True
        if self.isVisible():
            self._turns.due(self)

    def place_some(self) -> bool:
        """A slice of the layout of what is on screen; True: not ready yet, the old picture stays."""
        if not self.isVisible():
            return False
        self._deadline = time.perf_counter() + SLICE
        try:
            self.place()
        except OutOfTime:
            return True
        finally:
            self._deadline = inf
        return False

    def place(self) -> None:
        """Lays out what is on screen – counted from the end, or while scrolled up from the line being
        read – and repaints as little as possible."""
        shown: list[tuple[Row, int]] = []
        if self.rows:
            shown = self._from_end() if self.follow or self._reading is None else self._from_reading()
        self._shown = shown
        self._picture = [(row, y, row.doc, row.height, row.bg) for row, y in shown]
        self._place_before_paint = self._keep_pixels = False
        self._turns.placed(self)
        if self.follow:
            self._reading = None
        elif not shown:
            pass
        elif self._reading is None or self._reading[2] is None:
            row, y = next(((r, y) for r, y in shown if y + r.height > 0), shown[0])
            char, above = self._char_at(row, -y)
            self._reading = (row, -y, char, above)
        self._move_bar()
        self._refresh()
        self._turns.work(self)

    def _from_end(self) -> list[tuple[Row, int]]:
        rows, shown = self.rows, []
        i = len(rows) - 1
        y = self.viewport().height() - MARGIN
        while True:
            row = rows[i]
            self._build(row)
            y -= row.height
            shown.append((row, y))
            if i == 0 or y <= 0:
                break
            self._build(rows[i - 1])
            y -= self._gap(rows[i - 1], row)
            i -= 1
        shown.reverse()
        if i == 0 and y > MARGIN:  # less than a screen
            shown = [(row, top - y + MARGIN) for row, top in shown]
        return shown

    def _from_reading(self) -> list[tuple[Row, int]]:
        rows, height = self.rows, self.viewport().height()
        row, above, char, char_above = self._reading
        i = self._place_of(row)
        if rows[i] is not row:  # it fell out of the chat
            above, char = 0, None
        self._build(rows[i])
        if char is not None:
            above = self._char_top(rows[i], char) + char_above
        y = -above
        while y > 0 and i > 0:
            i -= 1
            self._build(rows[i])
            y -= rows[i].height + self._gap(rows[i], rows[i + 1])
        if i == 0:
            y = min(y, MARGIN)
        while y + rows[i].height <= 0 and i < len(rows) - 1:
            self._build(rows[i + 1])
            y += rows[i].height + self._gap(rows[i], rows[i + 1])
            i += 1
        shown = []
        while True:
            shown.append((rows[i], y))
            y += rows[i].height
            if y >= height or i == len(rows) - 1:
                break
            self._build(rows[i + 1])
            y += self._gap(rows[i], rows[i + 1])
            i += 1
        return self._from_end() if i == len(rows) - 1 and y + MARGIN < height else shown

    @staticmethod
    def _char_at(row: Row, y: int) -> tuple[int, int]:
        """The first character of the text line at this height of a row, and how far above y that line starts."""
        doc = row.doc
        at = doc.documentLayout().hitTest(QPointF(0, max(0, y)), Qt.HitTestAccuracy.FuzzyHit)
        block = doc.findBlock(max(0, at))
        line = block.layout().lineForTextPosition(max(0, at) - block.position())
        if not line.isValid():
            return 0, y
        top = doc.documentLayout().blockBoundingRect(block).y() + line.y()
        return block.position() + line.textStart(), round(y - top)

    @staticmethod
    def _char_top(row: Row, char: int) -> int:
        doc = row.doc
        block = doc.findBlock(min(char, doc.characterCount() - 1))
        line = block.layout().lineForTextPosition(min(char - block.position(), block.length() - 1))
        return round(doc.documentLayout().blockBoundingRect(block).y() + (line.y() if line.isValid() else 0))

    def _move_bar(self) -> None:
        tops, height, bar = self._tops(), self.viewport().height(), self.verticalScrollBar()
        end = max(0, self._total - height) if self.rows else 0
        self._internal += 1
        try:
            bar.setRange(0, end)
            bar.setPageStep(height)
            if self.follow or not self._shown:
                bar.setValue(end if self.follow else 0)
            else:
                row, y = self._shown[0]
                bar.setValue(tops[self._place_of(row)] - y)
        finally:
            self._internal -= 1
        self._bar_value = bar.value()

    def _refresh(self) -> None:
        """Repaints what looks different. If the lines only moved, what is on screen is moved along."""
        viewport = self.viewport()
        new = {row: (y, row.version) for row, y in self._shown}
        old, self._on_screen = self._on_screen, new
        same = [row for row in new if old and row in old and old[row][1] == new[row][1]]
        moved = {new[row][0] - old[row][0] for row in same}
        if len(moved) != 1 or self._repaint_pending:
            self._repaint_pending = True
            viewport.update()
            return
        dy = moved.pop()
        rect = viewport.rect()
        if dy:
            viewport.scroll(0, dy, rect)
        whole = QRect(0, max(0, dy), rect.width(), rect.height() - abs(dy))  # cut lines are painted anew entirely
        dirty = QRegion(rect)
        for row in same:
            box = QRect(0, new[row][0], rect.width(), row.height)
            if whole.contains(box):
                dirty -= QRegion(box)
        for child in viewport.findChildren(QObject, options=Qt.FindChildOption.FindDirectChildrenOnly) if dy else ():
            if child.isWidgetType() and child.isVisible():  # the button above the chat was moved along with it
                dirty += QRegion(child.geometry()) + QRegion(child.geometry().translated(0, dy))
        if not dirty.isEmpty():
            self._repaint_pending = True
            viewport.update(dirty)

    def work_some(self, budget: float = SLICE) -> bool:
        """Background work: the lines next to the screen, then the heights of all others, then what screen
        readers get. True: there is more to do."""
        if not self.isVisible() and budget != inf:
            return False
        self._deadline = time.perf_counter() + budget
        try:
            count = len(self.rows)
            for row in reversed(self._near()):  # images are asked for in this order, too
                if row.doc is None or row.width != self.viewport().width():
                    self._build(row)
            while self._unmeasured < count:
                row = self.rows[count - 1 - self._unmeasured]
                if row.width != self.viewport().width():
                    self._build(row)
                    self._forget_documents()
                self._unmeasured += 1
        except OutOfTime:
            return True
        finally:
            self._deadline = inf
            self._forget_documents()
            if self._tops_known is None:
                self._move_bar()
        if self._lines.stale:
            if time.perf_counter() - self._lines.told < TELL_EVERY:
                return True
            self._lines.follow()
        return False

    def _near(self) -> list[Row]:
        """The rows on screen and those the next turn of the wheel or page up/down shows."""
        if not self._shown or not self.rows:
            return []
        first, last = self._place_of(self._shown[0][0]), self._place_of(self._shown[-1][0])
        more = min(len(self._shown) + 5, KEEP_DOCUMENTS // 3)
        return self.rows[max(0, first - more):last + 1 + more]

    def _forget_documents(self) -> None:
        if len(self._documents) > KEEP_DOCUMENTS + 20:  # some at a time: finding them costs more than dropping them
            near = set(self._near())
            for row in [r for r in self._documents if r not in near][: len(self._documents) - KEEP_DOCUMENTS]:
                row.doc = None  # its height stays valid
                del self._documents[row]

    # ---- images -------------------------------------------------------------- #
    def images_arrived(self, addresses: set[str]) -> None:
        """Lines with these images may be wider now."""
        shown = {row for row, _y in self._shown}
        for row in self.rows:
            if row.text is not None and not row.pictures.isdisjoint(addresses):
                row.doc = None
                row.width = 0
                self._documents.pop(row, None)
                if row in shown:
                    row.version += 1
        self._changed()
        self.viewport().update()  # platform icons have a fixed size

    def frames_changed(self, addresses: set[str]) -> None:
        """Another picture of the same size: only the lines with it are repainted."""
        for row, y in self._shown:
            if not row.pictures.isdisjoint(addresses):
                self.viewport().update(0, y, self.viewport().width(), row.height)

    def visible_pictures(self) -> set[str]:
        return set().union(*(row.pictures for row, _y in self._shown))

    # ---- painting --------------------------------------------------------------- #
    def paintEvent(self, event) -> None:
        if self._keep_pixels and not self._place_before_paint:
            return
        # An exception that leaves this method ends the program, and none may take the other lines with it.
        painter = QPainter(self.viewport())
        try:
            region = event.region()
            if self._place_before_paint and (not self._picture or self._turns.hurry()):
                self.place()
                region = QRegion(self.viewport().rect())
            self._repaint_pending = False
            painter.setClipRegion(region)
            painter.fillRect(region.boundingRect(), self._background)
            selection = self._selected()
            for picture in self._picture:
                row, y, _doc, height, _bg = picture
                if not region.intersects(QRect(0, y, self.viewport().width(), height)):
                    continue
                painter.save()
                try:
                    self._paint_row(painter, picture, selection)
                except Exception:
                    if not row.broken:  # otherwise not even its bare text can be: it stays empty
                        log.exception("A chat line could not be painted")
                        row.broken = True
                        self._outdate(row)
                        self._changed()
                finally:
                    painter.restore()
        except Exception:
            log.exception("The chat could not be painted")
        finally:
            painter.end()
            self._turns.painted()

    def _paint_row(self, painter: QPainter, picture, selection) -> None:
        row, y, doc, height, bg = picture
        x = MARGIN
        if bg:
            x += HIGHLIGHT_INDENT
            painter.fillRect(QRect(x, y, self.viewport().width() - x - MARGIN, height), QColor(bg))
        painter.translate(x, y)
        layout = doc.documentLayout()
        if selection is None or not selection[0][0].no <= row.no <= selection[1][0].no:
            layout.draw(painter, self._context)
            return
        (first, start), (last, end) = selection
        start = start if row is first else -1
        end = end if row is last else doc.characterCount() + 1  # beyond it: the line's end is marked as well
        painter.setPen(self._context.palette.color(QPalette.ColorRole.Text))
        block = doc.firstBlock()
        while block.isValid():
            part = QTextLayout.FormatRange()
            part.start = start - block.position()
            part.length = end - start
            part.format = self._selection_format()
            marked = part.length > 0 and part.start < block.length() and part.start + part.length > 0
            block.layout().draw(painter, layout.blockBoundingRect(block).topLeft(), [part] if marked else [])
            block = block.next()

    def _selection_format(self) -> QTextCharFormat:
        """As Qt marks text in its own text widgets."""
        palette, fmt, option = self._context.palette, QTextCharFormat(), QStyleOption()
        option.initFrom(self)
        if self._focused_link:
            found = QStyleHintReturnVariant()
            option.palette = palette
            self.style().styleHint(QStyle.StyleHint.SH_TextControl_FocusIndicatorTextCharFormat, option, self, found)
            return found.variant.toCharFormat() if isinstance(found.variant, QTextFormat) else fmt
        group = QPalette.ColorGroup.Active if self.hasFocus() else QPalette.ColorGroup.Inactive
        fmt.setBackground(palette.brush(group, QPalette.ColorRole.Highlight))
        fmt.setForeground(palette.brush(group, QPalette.ColorRole.HighlightedText))
        if self.style().styleHint(QStyle.StyleHint.SH_RichText_FullWidthSelection, option, self):
            fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)
        return fmt

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._on_screen = None
        self._repaint_pending = True
        self._changed(before_paint=True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # nothing outdated in the first moment: a line may have been deleted while the chat was hidden
        self._shown, self._picture, self._on_screen = [], [], None
        self._repaint_pending = True
        self._place_before_paint = False
        self._changed()

    # ---- scrolling ------------------------------------------------------------------ #
    def _at_bottom(self) -> bool:
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum() - 4

    def _set_follow(self, on: bool) -> None:
        if self.paused:
            on = False
        if on != self.follow:
            self.follow = on
            self._lost = None
            if not on and self._shown:
                self._reading = (self._shown[0][0], -self._shown[0][1], None, 0)
            self.follow_changed.emit(on)

    def scroll_to_bottom(self) -> None:
        self._set_follow(True)
        if not self.follow:  # paused: to the end, but it does not move on
            self._reading = None
        self._internal += 1
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())
        self._internal -= 1
        self._bar_value = self.verticalScrollBar().value()
        self._changed()

    def _on_scroll(self, value: int) -> None:
        """Moved by the user (wheel, scroll bar, keys)."""
        if self._internal:
            return
        moved, self._bar_value = value - self._bar_value, value
        if self._at_bottom() and not self.paused:
            self._set_follow(True)
        elif self.rows:
            self._set_follow(False)
            self._lost = None
            if self._reading is not None and self._reading[2] is None and self._shown:
                self._reading = (self._reading[0], self._reading[1] + moved, None, 0)  # again before it was placed
            elif self._shown:
                self._reading = (self._shown[0][0], moved - self._shown[0][1], None, 0)
            if not self._shown or abs(moved) > 3 * self.viewport().height():  # not through everything in between
                tops = self._tops()
                i = max(0, bisect_right(tops, value) - 1)
                self._reading = (self.rows[i], value - tops[i], None, 0)
        self._changed()

    def _on_scroll_action(self, _action: int) -> None:
        """Further down although the end is reached: follows again (e.g. the chat became shorter meanwhile)."""
        bar = self.verticalScrollBar()
        if not self.follow and not self.paused and bar.value() == bar.maximum() == bar.sliderPosition() > 0:
            self.scroll_to_bottom()

    def scrollContentsBy(self, _dx: int, _dy: int) -> None:
        pass  # see _on_scroll

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._wheel += event.angleDelta().y()
            if not self._zoom.isActive():
                self._zoom.start()
            event.accept()
            return
        super().wheelEvent(event)

    def _zoom_now(self) -> None:
        steps = int(self._wheel / 120)
        self._wheel -= steps * 120  # touchpads send parts of a step
        if steps:
            self.zoom_requested.emit(steps)

    # QListView's own layout is not used
    def updateGeometries(self) -> None:
        pass

    def visualRect(self, index) -> QRect:
        rows = self._lines.rows
        row = rows[index.row()] if 0 <= index.row() < len(rows) else None
        return next((QRect(0, y, self.viewport().width(), r.height) for r, y in self._shown if r is row), QRect())

    def indexAt(self, pos) -> QModelIndex:
        hit = self._row_at(pos)
        rows = self._lines.rows
        i = hit[0].no - rows[0].no if hit and rows else -1
        return self._lines.index(i, 0) if 0 <= i < len(rows) and rows[i] is hit[0] else QModelIndex()

    def scrollTo(self, index, _hint=None) -> None:
        """A screen reader goes to a line."""
        rows = self._lines.rows
        if 0 <= index.row() < len(rows) and self._by_uid.get(rows[index.row()].uid) is rows[index.row()]:
            self._scroll_to(rows[index.row()])

    def _scroll_to(self, row: Row) -> None:
        height = self.viewport().height()
        if any(r is row and y >= 0 and y + r.height <= height for r, y in self._shown):
            return
        self._set_follow(False)
        self._reading = (row, 0, None, 0)
        self._changed()

    # ---- what is where -------------------------------------------------------------- #
    def _row_at(self, pos) -> tuple[Row, QTextDocument, QPointF] | None:
        """The row painted at this place of the viewport, its document and the place in it."""
        for row, y, doc, height, bg in self._picture:
            if y <= pos.y() < y + height:
                return row, doc, QPointF(pos.x() - MARGIN - (HIGHLIGHT_INDENT if bg else 0), pos.y() - y)
        return None

    @staticmethod
    def _left(row: Row) -> int:
        return MARGIN + (HIGHLIGHT_INDENT if row.bg else 0)

    def _spot_at(self, pos) -> tuple[Row, int] | None:
        """The nearest place in the text."""
        if not self._shown:
            return None
        for row, y in self._shown:
            if pos.y() < y + row.height:
                break
        if pos.y() < y:
            return row, 0  # between two lines or above the first
        if pos.y() >= y + row.height:
            return row, self._length(row)
        inside = QPointF(pos.x() - self._left(row), pos.y() - y)
        self._build(row)
        return row, max(0, row.doc.documentLayout().hitTest(inside, Qt.HitTestAccuracy.FuzzyHit))

    def link_at(self, pos) -> tuple[Row, str] | None:
        hit = self._row_at(pos)
        if hit is None:
            return None
        link = hit[1].documentLayout().anchorAt(hit[2])
        return (hit[0], link) if link else None

    def picture_at(self, pos) -> str | None:
        """The address of the image at this place."""
        hit = self._row_at(pos)
        if hit is None:
            return None
        doc = hit[1]
        at = doc.documentLayout().hitTest(hit[2], Qt.HitTestAccuracy.ExactHit)
        cursor = QTextCursor(doc)
        for p in (at + 1, at) if at >= 0 else ():  # the character right of the hit, then left of it
            if 0 < p < doc.characterCount():
                cursor.setPosition(p)
                fmt = cursor.charFormat()
                if fmt.isImageFormat():
                    return fmt.toImageFormat().name()
        return None

    # ---- selecting and copying --------------------------------------------------------- #
    def _selected(self):
        """The selection as (first spot, last spot), without what has left the chat; None: nothing."""
        if self._selection is None or not self.rows:
            return None
        first, last = sorted(self._selection, key=_order)
        if last[0].no < self.rows[0].no:
            return None
        if first[0].no < self.rows[0].no:
            first = (self.rows[0], 0)
        return (first, last) if _order(first) < _order(last) else None

    def has_selection(self) -> bool:
        return self._selected() is not None

    def selected_text(self) -> str:
        data = self.createMimeDataFromSelection()
        return data.text() if data is not None else ""

    def clear_selection(self) -> None:
        self._select(None)

    def _select(self, selection, *, link: bool = False) -> None:
        if selection != self._selection or link != self._focused_link:
            self._selection, self._focused_link = selection, link
            self.viewport().update()

    def createMimeDataFromSelection(self) -> ChatMime | None:
        selection = self._selected()
        if selection is None:
            return None
        (first, start), (last, end) = selection
        parts = []
        for row in self.rows[self._place_of(first):self._place_of(last) + 1]:
            whole = (row is not first or start == 0) and row is not last
            self._text(row)
            if not whole and row.doc is None:
                self._build(row)  # a part of a line is cut out of its document
            parts.append((row, start if row is first else 0, end if row is last else None))
        return ChatMime(parts, self.picture_name)

    def copy(self) -> None:
        data = self.createMimeDataFromSelection()
        if data is not None:
            QApplication.clipboard().setMimeData(data)
            # soon, but not in the same moment: the names of emotes may be forgotten later
            QTimer.singleShot(50, lambda: None if sip.isdeleted(data) else data.text())

    def _offer_selection(self) -> None:
        """Marked text can be pasted with the middle mouse button (Linux)."""
        clipboard = QApplication.clipboard()
        if clipboard.supportsSelection() and (data := self.createMimeDataFromSelection()) is not None:
            clipboard.setMimeData(data, QClipboard.Mode.Selection)

    def selectAll(self) -> None:
        if self.rows:
            last = self.rows[-1]
            self._select(((self.rows[0], 0), (last, self._length(last))))
            self._offer_selection()

    def _length(self, row: Row) -> int:
        return len(self._text(row).encode("utf-16-le", "surrogatepass")) // 2  # Qt counts UTF-16 units

    def _word_at(self, spot):
        row, at = spot
        self._build(row)  # QTextCursor(None) ends the program
        cursor = QTextCursor(row.doc)
        cursor.setPosition(min(at, row.doc.characterCount() - 1))
        cursor.select(QTextCursor.SelectionType.WordUnderCursor)
        return (row, cursor.selectionStart()), (row, cursor.selectionEnd())

    def _line_of(self, row: Row):
        """A whole message with its line end."""
        i = self._place_of(row) + 1
        return (row, 0), ((self.rows[i], 0) if i < len(self.rows) else (row, self._length(row)))

    def _extend_to(self, pos) -> None:
        """The selection reaches to the mouse: by characters, or by words/lines after a double/triple click."""
        spot = self._spot_at(pos)
        if spot is None:
            return
        if self._unit is None:
            self._select((self._selection[0] if self._selection else spot, spot))
            return
        kind, first, last = self._unit
        if _order(first) <= _order(spot) <= _order(last):
            self._select((first, last))
            return
        start, end = self._line_of(spot[0]) if kind == "line" else self._word_at(spot)
        if kind == "word":
            left, right = self._x_of(start), self._x_of(end)
            if start == end or left is None or right is None or left[1] != right[1] or not left[0] <= pos.x() <= right[0]:
                return  # beside the text, or a word across two lines: as Qt does it
            start = end = start if pos.x() - left[0] < right[0] - pos.x() else end
        self._select((last, start) if _order(spot) < _order(first) else (first, end))

    def _x_of(self, spot) -> tuple[float, int] | None:
        """Where a spot is horizontally, and in which text line of its row."""
        row, at = spot
        block = row.doc.findBlock(at)
        line = block.layout().lineForTextPosition(at - block.position())
        return (line.cursorToX(at - block.position())[0] + self._left(row), line.textStart()) if line.isValid() else None

    # ---- mouse and keys -------------------------------------------------------------------- #
    def mousePressEvent(self, event) -> None:
        if self._focused_link:
            self.clear_selection()
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        pos = event.position().toPoint()
        self._pressed_at = self._mouse = pos
        self._may_drag = False
        clicked, where = self._double_click
        self._double_click = (-inf, pos)
        near = (pos - where).manhattanLength() < QApplication.startDragDistance()
        spot = self._spot_at(pos)
        if spot is None:
            return
        self._selecting = True
        if near and time.monotonic() - clicked < QApplication.doubleClickInterval() / 1000:  # third click
            row = self._unit[1][0] if self._unit else spot[0]
            self._unit = ("line", *self._line_of(row))
            self._select(self._unit[1:])
        elif event.modifiers() == Qt.KeyboardModifier.ShiftModifier:
            self._extend_to(pos)
        elif self._inside_selection(pos, spot):
            self._may_drag, self._selecting = True, False
        else:
            self._unit = None
            self._select((spot, spot))

    def _inside_selection(self, pos, spot) -> bool:
        selection, hit = self._selected(), self._row_at(pos)
        return (selection is not None and hit is not None and _order(selection[0]) <= _order(spot) <= _order(selection[1])
                and hit[1].documentLayout().hitTest(hit[2], Qt.HitTestAccuracy.ExactHit) >= 0)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        pos = event.position().toPoint()
        spot = self._spot_at(pos)
        self._may_drag = False
        if spot is not None:
            self._unit = ("word", *self._word_at(spot))
            self._select(self._unit[1:])
            self._double_click = (time.monotonic(), pos)
            self._offer_selection()

    def mouseMoveEvent(self, event) -> None:
        if not event.buttons() & Qt.MouseButton.LeftButton:
            return
        pos = self._mouse = event.position().toPoint()
        if self._may_drag:
            if (pos - self._pressed_at).manhattanLength() > QApplication.startDragDistance():
                self._drag_selection()
            return
        if not self._selecting and self._unit is None:
            return
        self._extend_to(pos)
        if self.viewport().rect().contains(pos):
            self._scroll_drag.stop()
        elif not self._scroll_drag.isActive():
            self._scroll_drag.start(100)

    def _drag_selection(self) -> None:
        self._may_drag = False
        data = self.createMimeDataFromSelection()
        if data is not None:
            drag = QDrag(self)
            drag.setMimeData(data)
            drag.exec(Qt.DropAction.CopyAction)

    def _drag_beyond_edge(self) -> None:
        """The mouse is held above or below the chat while selecting: it scrolls, faster further away."""
        beyond = max(-self._mouse.y(), self._mouse.y() - self.viewport().height() + 1)
        if beyond >= 0 and self._selecting:
            action = QAbstractSlider.SliderAction
            self.verticalScrollBar().triggerAction(action.SliderSingleStepSub if self._mouse.y() < 0 else action.SliderSingleStepAdd)
            self._extend_to(self._mouse)
            self._scroll_drag.start(4900 // max(7, beyond) ** 2)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        self._scroll_drag.stop()
        if self._may_drag:  # a click on marked text
            self._may_drag = False
            self._unit = None
            self.clear_selection()
        elif self._selecting:
            self._offer_selection()
        self._selecting = False

    def viewportEvent(self, event) -> bool:
        if event.type() in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove, QEvent.Type.HoverLeave):
            return True  # QListView would repaint the line under the mouse
        return super().viewportEvent(event)

    def keyPressEvent(self, event) -> None:
        action = QAbstractSlider.SliderAction
        plain = event.modifiers() == Qt.KeyboardModifier.NoModifier
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy()
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.selectAll()
        elif event.key() == Qt.Key.Key_Space:
            back = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            self.verticalScrollBar().triggerAction(action.SliderPageStepSub if back else action.SliderPageStepAdd)
        elif event.key() in (Qt.Key.Key_Home, Qt.Key.Key_End) and plain:
            home = event.key() == Qt.Key.Key_Home
            self.verticalScrollBar().triggerAction(action.SliderToMinimum if home else action.SliderToMaximum)
        else:
            QAbstractScrollArea.keyPressEvent(self, event)  # not QListView's: typing would search in the list
            return
        event.accept()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.viewport().update()  # the selection has another colour

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.viewport().update()

    def _link_in(self, row: Row):
        """The first link of a row: every line has at most one, its name or headline."""
        if row.doc is None:
            self._build(row)
        start = end = None
        block = row.doc.firstBlock()
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            if fragment.charFormat().isAnchor():
                start = fragment.position() if start is None else start
                end = fragment.position() + fragment.length()
            elif start is not None:
                break
            it += 1
        return ((row, start), (row, end)) if start is not None else None

    def focusNextPrevChild(self, forward: bool) -> bool:
        """Tab goes from name to name, from the beginning (Shift+Tab: from the end) or the selection."""
        selection = self._selected()
        if selection is None:
            rows = self.rows if forward else self.rows[::-1]
        else:
            at = selection[1] if forward else selection[0]
            i = self._place_of(at[0])
            rows = self.rows[i:] if forward else self.rows[i::-1]
        for row in rows:
            link = self._link_in(row)
            if link and (selection is None or (_order(link[0]) >= _order(selection[1]) if forward
                                               else _order(link[1]) <= _order(selection[0]))):
                self._unit = None
                self._select(link, link=True)
                self._scroll_to(row)
                return True
        self.clear_selection()
        return super().focusNextPrevChild(forward)

    def contextMenuEvent(self, event) -> None:
        menu = self.createStandardContextMenu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(event.globalPos())

    def createStandardContextMenu(self) -> QMenu:
        """The menu of Qt's text widgets, in Qt's own translation."""
        menu = QMenu(self)
        for text, icon, key, slot, enabled in (
                ("&Copy", "edit-copy", QKeySequence.StandardKey.Copy, self.copy, self.has_selection()),
                ("Select All", "edit-select-all", QKeySequence.StandardKey.SelectAll, self.selectAll, bool(self.rows))):
            shortcut = QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText)
            action = menu.addAction(QCoreApplication.translate("QWidgetTextControl", text) + "\t" + shortcut)
            action.setIcon(QIcon.fromTheme(icon))
            action.setObjectName(icon)
            action.setEnabled(enabled)
            action.triggered.connect(slot)
            if text == "&Copy":
                menu.addSeparator()
        return menu


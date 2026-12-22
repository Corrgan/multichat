# SPDX-License-Identifier: GPL-3.0-or-later
"""The chat's own drawing surface: security, faults, selecting and copying, keys, scrolling."""
import base64
import itertools
import random
import time

import pytest
from chat_lines import drawn, lay_out, lines, place_of, reading
from PyQt6.QtCore import QByteArray, QEvent, QMimeData, QPoint, QPointF, QSize, Qt, QUrl
from PyQt6.QtGui import QClipboard, QColor, QImage, QMouseEvent, QTextDocument, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget
from test_gui import app, window  # noqa: F401
from test_image_limits import GIF2

from multichat.chat.models import ChatMessage
from multichat.ui import chat_surface, chat_view
from multichat.ui.chat_view import IMAGE_RES, ChatView

LEFT, NO = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
KEKW, LUL = "https://cdn.example/kekw.png", "https://cdn.example/lul.png"


def message(i, text=None, **more):
    return ChatMessage("twitch", "chan", f"user{i:03d}", f"text number {i}" if text is None else text, **more)


@pytest.fixture
def make(app, monkeypatch):
    views = []

    def view(messages=(), width=500, height=300, show=True):
        v = ChatView()
        v.asked = []
        monkeypatch.setattr(v._images, "request", lambda key: v.asked.append(key) or True)
        v.resize(width, height)
        v.append_many(list(messages))
        v.msgs = list(messages)
        if show:
            v.show()
            drawn(v)
        views.append(v)
        return v

    yield view
    for v in views:
        v.close()
    QApplication.clipboard().clear()


def shot(view):
    return view.viewport().grab().toImage()


def on_screen(view):
    """What the window really shows: grab() of the viewport alone would paint it all again."""
    window = view.window()
    corner = view.viewport().mapTo(window, QPoint(0, 0))
    return window.screen().grabWindow(window.winId(), corner.x(), corner.y(), view.viewport().width(),
                                      view.viewport().height()).toImage()


def move(view, pos):
    QApplication.sendEvent(view.viewport(), QMouseEvent(
        QEvent.Type.MouseMove, QPointF(pos), QPointF(view.viewport().mapToGlobal(pos)), Qt.MouseButton.NoButton, LEFT, NO))


def drag(view, a, b):
    view.clear_selection()  # a press on marked text would drag it, which waits for a real mouse
    QTest.mousePress(view.viewport(), LEFT, pos=a)
    move(view, b)
    QTest.mouseRelease(view.viewport(), LEFT, pos=b)


def double_click(view, pos):
    QTest.mouseDClick(view.viewport(), LEFT, pos=pos)


# ---- security ------------------------------------------------------------------------ #
def red_picture(tmp_path):
    path = tmp_path / "secret.png"
    red = QImage(40, 40, QImage.Format.Format_RGB32)
    red.fill(QColor("#ff0000"))
    assert red.save(str(path))
    return path


def test_local_files_and_foreign_schemes_are_never_read(make, tmp_path):
    path = red_picture(tmp_path)
    data = "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
    addresses = [path.as_uri(), str(path), f"file:{path}", f"qrc:{path}", data, f"ftp://x.invalid{path}",
                 "javascript:alert(1)", "//" + str(path), "mcicon:../../" + str(path)]
    v = make()
    v.append_many([(1000 + i, f"<img src='{a}' width='40' height='40'>", None) for i, a in enumerate(addresses)])
    drawn(v)
    lay_out(v)
    for row in v.rows:
        for name in row.pictures | {addresses[row.uid - 1000]}:
            image = row.doc.resource(IMAGE_RES, QUrl(name))
            assert isinstance(image, QImage) and image.size() == v.placeholder.size(), name
    picture = shot(v)
    seen = {picture.pixelColor(x, y).name() for x in range(4, 60, 3) for y in range(0, picture.height(), 3)}
    assert "#ff0000" not in seen and v.asked == []
    # Qt would load it: the same line in a plain document
    plain = QTextDocument()
    plain.setHtml(f"<img src='{path}'>")
    assert plain.size().width() >= 40


def test_style_sheets_and_documents_are_not_loaded(make, tmp_path):
    sheet = tmp_path / "x.css"
    sheet.write_text("body { color: #ff0000 }")
    v = make([message(0)])
    v.append_many([(5, f"<html><head><link rel='stylesheet' type='text/css' href='{sheet}'></head><body>text</body></html>",
                    None)])
    drawn(v)
    for kind in QTextDocument.ResourceType:
        if kind is not QTextDocument.ResourceType.ImageResource:
            assert v.rows[1].doc.loadResource(kind.value, QUrl.fromLocalFile(str(sheet))) is None
    block = v.rows[1].doc.firstBlock()
    assert block.text() == "text" and block.begin().fragment().charFormat().foreground().color() != QColor("#ff0000")


def test_an_exception_while_looking_for_an_image_opens_no_file_either(make, tmp_path, monkeypatch):
    path = red_picture(tmp_path)
    v = make([message(0)])

    def broken(*_args):
        raise RuntimeError("no image today")

    monkeypatch.setattr(v, "loadResource", broken)
    v.append_many([(5, f"<img src='{path}'>", None), message(1)])
    drawn(v)
    image = v.rows[1].doc.resource(IMAGE_RES, QUrl(str(path)))
    assert image.size() == v.placeholder.size() and "text number 1" in v.toPlainText()


def test_message_text_is_never_markup(make):
    evil = "<img src='file:///etc/hostname'><b>bold</b> <a href='https://x.invalid'>link</a> &amp; <script>x</script>"
    v = make([ChatMessage("twitch", "chan", "<i>Eve</i>", evil, color="'><img src='x'>"),
              ChatMessage("twitch", "chan", "Eve", evil, parts=[("emote", "https://x.invalid/'><b>a</b>.png", "<u>Kappa</u>")])])
    first, second = lines(v)
    assert first.endswith(f"<i>Eve</i>: {evil}")
    assert "<b>" not in second and v.link_at(place_of(v, v.msgs[0].uid, "link")) is None
    v._failed_image("https://x.invalid/'><b>a</b>.png")
    v.update_messages(v.msgs)
    assert lines(v)[1].endswith("Eve: <u>Kappa</u>")
    # the line that could not be rendered shows its bare text, escaped as well
    v.render_row = lambda row: 1 / 0
    v.update_messages(v.msgs)
    assert lines(v)[0] == f"<i>Eve</i>: {evil}"
    assert all(row.pictures == frozenset() for row in v.rows[:1])


def test_the_image_limit_holds_for_the_documents_of_the_lines(make, monkeypatch):
    """No document keeps an image of its own: what the cache has dropped is gone."""
    monkeypatch.setattr(chat_view, "MAX_CACHE_BYTES", 50 * 1024)
    urls = [f"https://cdn.example/{i}.png" for i in range(40)]
    v = make([message(i, parts=[("emote", url, "X")]) for i, url in enumerate(urls)], height=900)
    for url in urls:
        image = QImage(40, 40, QImage.Format.Format_ARGB32)  # 6400 bytes each
        image.fill(QColor("#00ff00"))
        v._store(url, image)
        v.images_arrived({url})
        lay_out(v)  # its line has shown it
    assert v.cache.byte_size <= 50 * 1024 and len(v.cache) == 8
    held = [url for row, url in zip(v.rows, urls, strict=True)
            if row.doc is not None and row.doc.resource(IMAGE_RES, QUrl(url)).size() == QSize(40, 40)]
    assert len(held) <= 8


# ---- faults --------------------------------------------------------------------------- #
def test_a_line_that_cannot_be_rendered_does_not_take_the_others_along(make, monkeypatch):
    v = make([message(i) for i in range(6)])
    render = v.render_row
    monkeypatch.setattr(v, "render_row", lambda row: 1 / 0 if row.message is v.msgs[2] else render(row))
    v.rebuild(v.msgs)
    drawn(v)
    assert lines(v)[2] == "user002: text number 2" and "text number 3" in lines(v)[3] and len(v._shown) == 6
    monkeypatch.setattr(v, "render_row", render)
    v.update_messages([v.msgs[2]])
    drawn(v)
    assert lines(v)[2].endswith(" user002: text number 2") and "\ufffc" in lines(v)[2]


def test_a_line_that_cannot_be_painted_does_not_take_the_others_along(make, monkeypatch, caplog):
    v = make([message(i) for i in range(6)])
    before, shown = shot(v), list(v._shown)
    paint = v._paint_row

    def broken(painter, picture, selection):
        painter.setOpacity(0.1)  # must not stay either
        if picture[0].message is v.msgs[2]:
            raise RuntimeError("cannot be painted")
        painter.setOpacity(1)
        paint(painter, picture, selection)

    monkeypatch.setattr(v, "_paint_row", broken)
    v.viewport().repaint()
    drawn(v)
    after = shot(v)
    for (row, y), (_row, now) in zip(shown, v._shown, strict=True):
        height = 14  # its own icon is missing, that line may be a little lower
        same = before.copy(0, y, 480, height) == after.copy(0, now, 480, height)
        assert same is (row.message is not v.msgs[2]), row.message.user
    assert caplog.text.count("could not be painted") == 1  # not with every repaint
    v.append_many([message(9)])
    drawn(v)
    assert "text number 9" in lines(v)[-1] and v._shown[-1][0] is v.rows[-1]


def test_a_view_that_fails_does_not_stop_the_layout_of_the_others(make, monkeypatch):
    a, b = make([message(0)]), make([message(1)])
    monkeypatch.setattr(a, "place", lambda: 1 / 0)
    a.append_many([message(2)])
    b.append_many([message(3)])
    drawn(b)
    assert len(b._shown) == 2


# ---- layout and painting ----------------------------------------------------------------- #
@pytest.mark.parametrize("seed", range(4))
def test_the_screen_is_what_a_complete_repaint_shows(make, seed):
    """Only what changed is repainted and lines that moved are copied: nothing may be left over."""
    rnd = random.Random(seed)
    v = make([message(i, "word " * rnd.randint(1, 30), first_chat=i % 9 == 0) for i in range(60)], width=420)
    v.max_lines = 80
    bar, count = v.verticalScrollBar(), itertools.count(100)

    def step():
        kind = rnd.choice(("add", "add", "scroll", "scroll", "delete", "select", "end", "width", "clear", "wheel"))
        if kind == "add":
            new = [message(next(count), "word " * rnd.randint(1, 20)) for _ in range(rnd.randint(1, 5))]
            v.msgs += new
            v.append_many(new)
        elif kind == "scroll":
            bar.setValue(rnd.randint(0, bar.maximum()))
        elif kind == "wheel":
            bar.setValue(bar.value() + rnd.choice((-60, -20, 20, 60)))
        elif kind == "delete":
            m = rnd.choice(v.msgs[-20:])
            m.deleted = True
            v.update_messages([m])
        elif kind == "select":
            drag(v, QPoint(rnd.randint(5, 380), rnd.randint(5, 280)), QPoint(rnd.randint(5, 380), rnd.randint(5, 280)))
        elif kind == "end":
            v.scroll_to_bottom()
        elif kind == "width":
            v.resize(rnd.randint(380, 480), 300)
        else:
            v.clear_selection()
        return kind

    done = []
    for _ in range(25):
        done.append(step())
        if rnd.random() < 0.5:
            QApplication.processEvents()
            continue
        drawn(v)
        QTest.qWait(30)
        seen = on_screen(v).convertToFormat(QImage.Format.Format_RGB32)
        v.viewport().repaint()
        QTest.qWait(30)
        assert seen == on_screen(v).convertToFormat(QImage.Format.Format_RGB32), done
        assert not v.follow or bar.value() == bar.maximum()


def test_only_one_view_works_per_turn_of_the_event_loop(make, monkeypatch):
    views = [make([message(i) for i in range(30)]) for _ in range(5)]
    turns, current = [], []
    turn = chat_surface.Turns._turn

    def noted(self):
        current.clear()
        turn(self)
        turns.append(list(current))

    timer = views[0]._turns._timer
    timer.timeout.disconnect()
    timer.timeout.connect(lambda: noted(views[0]._turns))
    try:
        for v in views:
            for name in ("place_some", "work_some"):
                original = getattr(v, name)
                monkeypatch.setattr(v, name, lambda o=original, v=v: (current.append(v), o())[1])
            v.append_many([message(i) for i in range(20)])
        for v in views:
            drawn(v)
    finally:
        timer.timeout.disconnect()
        timer.timeout.connect(views[0]._turns._turn)
    assert max(map(len, turns)) == 1 and {v for turn in turns for v in turn} == set(views)


def test_the_layout_of_the_screen_is_spread_over_several_turns(make, monkeypatch):
    v = make([message(i) for i in range(30)], height=600)
    monkeypatch.setattr(chat_surface, "SLICE", 0.0)
    before, version = shot(v), v.rows[-1].version
    for m in v.msgs:
        m.deleted = True
    v.update_messages(v.msgs)
    assert v.place_some() and shot(v) == before  # not ready: the picture from before, nothing half done
    monkeypatch.setattr(chat_surface, "SLICE", 0.004)
    drawn(v)
    assert shot(v) != before and v.rows[-1].version > version


def test_a_hidden_chat_does_no_work_and_is_right_when_shown(make):
    v = make([message(i) for i in range(5)])
    v.hide()
    v.append_many(more := [message(i) for i in range(5, 40)])
    more[-1].deleted = True
    v.update_messages(more[-1:])
    QTest.qWait(50)
    assert v.rows[-1].doc is None and v not in v._turns._due
    v.show()
    drawn(v)
    assert v._shown[-1][0] is v.rows[-1] and "(deleted)" in lines(v)[-1]
    assert v.verticalScrollBar().value() == v.verticalScrollBar().maximum() > 0


def test_font_size_lays_out_every_line_again(make):
    v = make([message(i, "word " * 30) for i in range(40)])
    maximum = v.verticalScrollBar().maximum()
    v.set_font_px(20)
    drawn(v)
    lay_out(v)
    assert v.verticalScrollBar().maximum() > maximum * 1.3
    assert v.rows[-1].doc.defaultFont().pixelSize() == 20


# ---- reading position (review 50) ---------------------------------------------------------- #
@pytest.mark.parametrize("change", ["narrower", "wider", "font", "above", "images", "filter"])
def test_the_line_being_read_stays(make, change):
    v = make([message(i, "word " * (5 + i * 7 % 60), parts=[("text", "word " * (5 + i * 7 % 60), ""), ("emote", KEKW, "KEKW")])
              for i in range(80)])
    lay_out(v)
    # the third text line of a long message is at the top, cut
    i = next(i for i in range(30, 60) if v.rows[i].height > 5 * 18)
    v.verticalScrollBar().setValue(v._tops()[i] + 2 * 18 + 5)
    drawn(v)
    uid, char, above = reading(v)
    assert uid == v.rows[i].uid and char > 20 and above > 0
    if change in ("narrower", "wider"):
        v.resize(380 if change == "narrower" else 700, 300)
    elif change == "font":
        v.set_font_px(19)
    elif change == "above":
        for m in v.msgs[:30]:
            m.deleted = True
        v.update_messages(v.msgs[:30])
    elif change == "images":
        v._image_data(KEKW, png(200, 40))
        QTest.qWait(200)
    else:
        v.rebuild([m for i, m in enumerate(v.msgs) if i % 2 or m.uid == uid])
    drawn(v)
    lay_out(v)
    row, y = v._shown[0]
    assert row.uid == uid and not v.follow
    line = row.doc.firstBlock().layout().lineForTextPosition(char)
    assert line.textStart() <= char < line.textStart() + line.textLength()
    assert round(line.y()) + y == -above


def test_narrow_and_wide_again_comes_back_to_the_same_place(make):
    v = make([message(i, "word " * (5 + i * 7 % 60)) for i in range(80)])
    bar = v.verticalScrollBar()
    lay_out(v)
    bar.setValue(bar.maximum() // 2)
    drawn(v)
    before = reading(v)
    for width in (450, 390, 340, 420, 500):
        v.resize(width, 300)
        drawn(v)
    assert reading(v)[0] == before[0]


def test_a_filter_that_hides_everything_keeps_the_place(make):
    v = make([message(i) for i in range(80)])
    lay_out(v)
    v.verticalScrollBar().setValue(v.verticalScrollBar().maximum() // 2)
    drawn(v)
    before = reading(v)
    v.rebuild([])
    drawn(v)
    v.rebuild(v.msgs)
    drawn(v)
    assert reading(v)[0] == before[0] and not v.follow


def test_paused_to_the_end_does_not_move_on(make):
    v = make([message(i) for i in range(60)])
    v.paused = True
    v.verticalScrollBar().setValue(0)
    v.scroll_to_bottom()
    drawn(v)
    assert v.verticalScrollBar().value() == v.verticalScrollBar().maximum() and not v.follow
    top = reading(v)[0]
    v.append_many([message(i) for i in range(60, 70)])
    drawn(v)
    assert reading(v)[0] == top


# ---- images (review 52) -------------------------------------------------------------------- #
def png(width, height, colour="#00ff00"):
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(colour))
    image.save(buffer, "PNG")
    buffer.close()
    return data


def test_an_image_that_left_the_cache_is_fetched_again_when_it_is_shown(make, monkeypatch):
    monkeypatch.setattr(chat_view, "MAX_CACHED", 2)
    v = make([message(i, parts=[("emote", KEKW, "KEKW")]) for i in range(3)])
    v._image_data(KEKW, png(40, 40))
    QTest.qWait(200)
    v.asked.clear()
    for i in range(2):
        v._store(f"https://cdn.example/other{i}.png", QImage(8, 8, QImage.Format.Format_ARGB32))
    assert KEKW not in v.cache
    v.viewport().repaint()
    assert v.asked == [KEKW]
    v._image_data(KEKW, png(40, 40))
    QTest.qWait(200)
    drawn(v)
    assert KEKW in v.cache
    assert shot(v).pixelColor(place_of(v, v.msgs[0].uid, "user000: ", 9) + QPoint(6, 0)).name() == "#00ff00"


def test_images_on_screen_leave_the_cache_last(make, monkeypatch):
    monkeypatch.setattr(chat_view, "MAX_CACHED", 5)
    v = make([message(0, parts=[("emote", KEKW, "KEKW")])])
    v._image_data(KEKW, png(40, 40))
    QTest.qWait(200)
    for i in range(12):
        v._store(f"https://cdn.example/other{i}.png", QImage(8, 8, QImage.Format.Format_ARGB32))
        v.viewport().repaint()
    assert KEKW in v.cache


# ---- selecting ----------------------------------------------------------------------------- #
def clip(mode=QClipboard.Mode.Clipboard):
    return QApplication.clipboard().text(mode)


def test_marking_with_the_mouse_goes_across_lines(make):
    v = make([message(i) for i in range(6)])
    a, b = place_of(v, v.msgs[1].uid, "number", 0), place_of(v, v.msgs[3].uid, "number", 0)
    drag(v, a, b)
    first, *middle, last = v.selected_text().split("\n")
    assert first == "number 1" and middle == [lines_named(v)[2]] and last.endswith("user003: text ")
    assert shot(v) != (v.clear_selection() or shot(v))


def lines_named(v):
    return [v.spoken(row) for row in v.rows]


def test_marking_backwards_gives_the_same(make):
    v = make([message(i) for i in range(6)])
    a, b = place_of(v, v.msgs[1].uid, "number", 0), place_of(v, v.msgs[3].uid, "number", 0)
    drag(v, a, b)
    forward = v.selected_text()
    v.clear_selection()
    drag(v, b, a)
    assert v.selected_text() == forward


def test_marked_text_can_be_pasted_with_the_middle_button(make):
    if not QApplication.clipboard().supportsSelection():
        pytest.skip("this platform has no selection clipboard")
    v = make([message(i) for i in range(6)])
    QApplication.clipboard().setText("before", QClipboard.Mode.Clipboard)
    drag(v, place_of(v, v.msgs[2].uid, "number", 0), place_of(v, v.msgs[2].uid, "number", 6))
    assert clip(QClipboard.Mode.Selection) == "number" and clip() == "before"


def test_double_and_triple_click(make):
    v = make([message(i) for i in range(6)])
    pos = place_of(v, v.msgs[2].uid, "number", 2)
    double_click(v, pos)
    assert v.selected_text() == "number"
    QTest.mouseClick(v.viewport(), LEFT, pos=pos)
    assert v.selected_text().rstrip("\n") == lines_named(v)[2]


def test_a_double_click_on_a_line_that_is_being_laid_out_again(make):
    """Below the last line and between two of them nothing else has built the document yet."""
    v = make([message(i) for i in range(6)])
    row, y = v._shown[-1]
    for pos in (QPoint(200, y + row.height + 5), QPoint(60, y - 1), QPoint(60, 1)):
        v.update_messages(v.msgs)  # e.g. deleted: rendered again in the next turn of the event loop
        assert all(r.doc is None for r in v.rows)
        QApplication.sendEvent(v.viewport(), QMouseEvent(QEvent.Type.MouseButtonDblClick, QPointF(pos), LEFT, LEFT, NO))
        drawn(v)


def test_dragging_after_a_double_click_extends_by_words(make):
    v = make([message(i, "alpha beta gamma delta") for i in range(6)])
    uid = v.msgs[2].uid
    beta, delta, alpha = (place_of(v, uid, word, 3) for word in ("beta", "delta", "alpha"))
    QTest.mousePress(v.viewport(), LEFT, pos=beta)
    QTest.mouseRelease(v.viewport(), LEFT, pos=beta)
    QApplication.sendEvent(v.viewport(), QMouseEvent(QEvent.Type.MouseButtonDblClick, QPointF(beta), LEFT, LEFT, NO))
    move(v, delta)
    assert v.selected_text() in ("beta gamma delta", "beta gamma ")
    move(v, alpha)
    assert v.selected_text().endswith("beta") and "gamma" not in v.selected_text()
    QTest.mouseRelease(v.viewport(), LEFT, pos=alpha)


def test_dragging_after_a_triple_click_extends_by_lines(make):
    v = make([message(i) for i in range(6)])
    pos = place_of(v, v.msgs[2].uid, "number", 2)
    double_click(v, pos)
    QTest.mousePress(v.viewport(), LEFT, pos=pos)
    move(v, place_of(v, v.msgs[4].uid, "number", 2))
    assert v.selected_text().rstrip("\n").split("\n") == lines_named(v)[2:5]
    QTest.mouseRelease(v.viewport(), LEFT, pos=pos)


def test_shift_click_extends_the_selection(make):
    v = make([message(i) for i in range(6)])
    QTest.mouseClick(v.viewport(), LEFT, pos=place_of(v, v.msgs[1].uid, "number", 0))
    QTest.mouseClick(v.viewport(), LEFT, Qt.KeyboardModifier.ShiftModifier, place_of(v, v.msgs[2].uid, "number", 6))
    assert v.selected_text().startswith("number 1\n") and v.selected_text().endswith("text number")


def test_a_click_removes_the_selection(make):
    v = make([message(i) for i in range(6)])
    v.selectAll()
    QTest.mouseClick(v.viewport(), LEFT, pos=place_of(v, v.msgs[1].uid, "number", 1))
    assert not v.has_selection()


def test_marked_text_can_be_dragged(make, monkeypatch):
    dragged = []

    class Drag:
        def __init__(self, source):
            assert source is v

        def setMimeData(self, data):
            dragged.append(data)

        def exec(self, action):
            assert action == Qt.DropAction.CopyAction

    monkeypatch.setattr(chat_surface, "QDrag", Drag)
    v = make([message(i) for i in range(6)])
    uid = v.msgs[2].uid
    drag(v, place_of(v, uid, "number", 0), place_of(v, uid, "number", 6))
    inside = place_of(v, uid, "number", 3)
    QTest.mousePress(v.viewport(), LEFT, pos=inside)
    move(v, inside + QPoint(QApplication.startDragDistance() + 5, 0))
    assert [d.text() for d in dragged] == ["number"] and v.selected_text() == "number"


def test_holding_the_mouse_beyond_the_edge_scrolls(make):
    v = make([message(i) for i in range(80)])
    lay_out(v)
    start = place_of(v, v._shown[-3][0].uid, "text", 2)
    bar, at = v.verticalScrollBar(), v.verticalScrollBar().value()
    QTest.mousePress(v.viewport(), LEFT, pos=start)
    move(v, QPoint(start.x(), -25))
    QTest.qWait(600)
    assert bar.value() < at - 60
    count = v.selected_text().count("\n")
    assert count > 10
    QTest.mouseRelease(v.viewport(), LEFT, pos=QPoint(start.x(), -25))
    now = bar.value()
    QTest.qWait(200)
    assert bar.value() == now


def test_the_selection_belongs_to_the_messages_not_to_the_place(make):
    v = make([message(i) for i in range(20)])
    v.max_lines = 20
    uid = v.msgs[12].uid
    drag(v, place_of(v, uid, "number", 0), place_of(v, uid, "number 12", 9))
    v.append_many([message(i) for i in range(20, 25)])
    drawn(v)
    assert v.selected_text() == "number 12"
    v.append_many([message(i) for i in range(25, 50)])  # now it has left the chat
    drawn(v)
    assert not v.has_selection() and v.selected_text() == ""
    v.selectAll()
    v.append_many([message(50)])
    assert v.selected_text().count("\n") == 18  # what was marked and is still there
    v.rebuild(v.msgs)
    assert not v.has_selection()


# ---- copying ----------------------------------------------------------------------------------- #
def special():
    return [ChatMessage("twitch", "chan", "Anna", "x", badges=("moderator",),
                        parts=[("text", "😀  hi ", ""), ("emote", KEKW, "KEKW"), ("text", " <b> & bye", "")]),
            message(1, "plain", first_chat=True),
            ChatMessage("kick", "chan", "Bob", "two", translation="zwei", parts=[("emote", LUL, "LUL")]),
            message(3, "gone", deleted=True), message(4, "a \ufffc b"), message(5, "שלום עולם"),
            ChatMessage("twitch", "chan", "Cara", "", event="raid", event_value=9),
            message(6, "back", deleted=True, parts=[("text", "line\u2028two ", ""), ("emote", KEKW, "KEKW")])]


def test_copying_everything_gives_the_text_of_the_documents(make):
    """The fast way (rendered HTML plus names) against each document read character by character."""
    v = make(special(), show=False)
    v.selectAll()
    v.copy()
    copied = clip().split("\n")
    expected = []
    for row in v.rows:
        v._build(row)
        out, block = "", row.doc.firstBlock()
        assert block.isValid() and not block.next().isValid()
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            fmt = fragment.charFormat()
            text = fragment.text()
            if fmt.isImageFormat():
                text = v.picture_name(fmt.toImageFormat().name()) * len(text)
            out += text
            it += 1
        expected += out.replace("\u2028", "\n").replace("\u2029", "\n").replace("\xa0", " ").split("\n")
    assert [line.replace("\xa0", " ") for line in copied] == expected
    assert any("KEKW" in line for line in copied) and any("LUL" in line for line in copied)


def test_the_clipboard_gets_html_as_well(make):
    v = make(special())
    v.selectAll()
    v.copy()
    data = QApplication.clipboard().mimeData()
    assert set(data.formats()) >= {"text/plain", "text/html"}
    document = QTextDocument()
    document.setHtml(data.html())
    text = document.toPlainText()
    assert "Anna" in text and "zwei" in text and document.blockCount() == len(v.rows)
    assert "font-weight:bold" in data.html() and f"background-color:{chat_view.FIRST_BG}" in data.html()
    assert "<b> & bye" in text  # still escaped


def test_part_of_a_line_as_html(make):
    v = make([message(i) for i in range(6)])
    uid = v.msgs[2].uid
    drag(v, place_of(v, uid, "user002", 0), place_of(v, uid, "number", 0))
    v.copy()
    html = QApplication.clipboard().mimeData().html()
    assert "user002" in html and "font-weight" in html and "number" not in html


def test_copied_is_what_was_shown_when_it_was_copied(make):
    v = make([message(0, "first words"), message(1)])
    data = (v.selectAll(), v.createMimeDataFromSelection())[1]
    v.msgs[0].deleted = True
    v.update_messages(v.msgs)
    v.rebuild([])
    assert "first words" in data.text() and "deleted" not in data.text() + data.html()


def test_a_fault_while_pasting_does_not_end_the_app(make, monkeypatch):
    v = make([message(0)])
    v.selectAll()
    v.copy()
    data = QApplication.clipboard().mimeData()
    data._made = None
    assert QMimeData.data(data, "text/plain").isEmpty()


# ---- keys and menu ------------------------------------------------------------------------------- #
def test_keys_for_copying_and_scrolling(make):
    v = make([message(i) for i in range(80)])
    lay_out(v)
    v.setFocus()
    bar = v.verticalScrollBar()
    QTest.keyClick(v, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(v, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert clip().count("\n") == 79
    QTest.keyClick(v, Qt.Key.Key_Home)
    drawn(v)
    assert bar.value() == 0 and v._shown[0][0] is v.rows[0] and not v.follow
    for key, change in ((Qt.Key.Key_Down, 20), (Qt.Key.Key_Up, -20), (Qt.Key.Key_PageDown, bar.pageStep()),
                        (Qt.Key.Key_PageUp, -bar.pageStep()), (Qt.Key.Key_Space, bar.pageStep())):
        before = bar.value()
        QTest.keyClick(v, key)
        drawn(v)
        assert bar.value() == before + change, key
    QTest.keyClick(v, Qt.Key.Key_Space, Qt.KeyboardModifier.ShiftModifier)
    assert bar.value() == 0
    QTest.keyClick(v, Qt.Key.Key_End)
    drawn(v)
    assert bar.value() == bar.maximum() and v.follow
    QTest.keyClick(v, Qt.Key.Key_U)  # no search in the list
    assert v.follow


def test_tab_goes_from_name_to_name_and_then_leaves(make):
    v = make([message(i) for i in range(4)])
    v.setFocus()
    seen = []
    for _ in range(4):
        QTest.keyClick(v, Qt.Key.Key_Tab)
        seen.append(v.selected_text())
    assert seen == [m.user for m in v.msgs]
    QTest.keyClick(v, Qt.Key.Key_Backtab)
    assert v.selected_text() == "user002"
    assert v.focusNextPrevChild(True) and v.selected_text() == "user003"
    v.focusNextPrevChild(True)
    assert not v.has_selection()


def test_tab_scrolls_to_a_name_that_is_not_on_screen(make):
    v = make([message(i) for i in range(80)])
    v.setFocus()
    QTest.keyClick(v, Qt.Key.Key_Tab)
    drawn(v)
    assert v.selected_text() == "user000" and any(row is v.rows[0] for row, _y in v._shown)


def test_the_context_menu_copies_and_marks_all(make):
    v = make([message(i) for i in range(3)])
    menu = v.createStandardContextMenu()
    copy, mark = (next(a for a in menu.actions() if a.objectName() == name) for name in ("edit-copy", "edit-select-all"))
    assert not copy.isEnabled() and mark.isEnabled()
    mark.trigger()
    menu = v.createStandardContextMenu()
    copy = next(a for a in menu.actions() if a.objectName() == "edit-copy")
    assert copy.isEnabled()
    copy.trigger()
    assert clip().count("\n") == 2
    v.rebuild([])
    assert not any(a.isEnabled() for a in v.createStandardContextMenu().actions() if a.objectName())


def test_a_right_click_beside_a_name_opens_the_menu(make):
    from PyQt6.QtGui import QContextMenuEvent
    from PyQt6.QtWidgets import QMenu
    v = make([message(i) for i in range(3)])
    pos = place_of(v, v.msgs[1].uid, "number", 2)
    v.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, v.viewport().mapToGlobal(pos)))
    menus = [m for m in v.findChildren(QMenu) if m.isVisible()]
    assert len(menus) == 1
    menus[0].close()


def zoomed(view):
    for _ in range(300):
        QTest.qWait(10)
        if not view._zoom.isActive():
            return
    raise AssertionError("no reaction")


def test_ctrl_and_wheel_change_the_font_size(window):
    w = window
    w.show()
    w.add_message(message(0))
    w._flush_messages()
    drawn(w.view)
    before = w.view.font_px

    def wheel(delta):
        w.view.wheelEvent(QWheelEvent(QPointF(20, 20), QPointF(w.view.mapToGlobal(QPoint(20, 20))), QPoint(), QPoint(0, delta),
                                      Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                                      Qt.ScrollPhase.NoScrollPhase, False))

    wheel(120)
    wheel(120)
    zoomed(w.view)
    assert w.view.font_px == before + 2 and w.view.font().pixelSize() == before + 2
    wheel(-120)
    zoomed(w.view)
    assert w.view.font_px == before + 1
    w.change_font(0)  # it is kept in the settings


def test_the_wheel_scrolls(make):
    v = make([message(i) for i in range(80)])
    lay_out(v)
    bar = v.verticalScrollBar()
    before = bar.value()
    QApplication.sendEvent(v.viewport(), QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, 120),
                                                     Qt.MouseButton.NoButton, NO, Qt.ScrollPhase.NoScrollPhase, False))
    drawn(v)
    assert before - bar.value() == 20 * QApplication.wheelScrollLines() and not v.follow


# ---- screen readers --------------------------------------------------------------------------------- #
def test_the_list_for_screen_readers_follows_the_chat(make):
    v = make([message(i, parts=[("text", f"text {i} ", ""), ("emote", KEKW, "KEKW")]) for i in range(30)])
    v.max_lines = 30
    told = []
    model = v.model()
    model.rowsInserted.connect(lambda _p, a, b: told.append(("in", a, b)))
    model.rowsRemoved.connect(lambda _p, a, b: told.append(("out", a, b)))
    model.modelReset.connect(lambda: told.append("reset"))

    def spoken():
        end = time.monotonic() + 5
        while (v._lines.stale or v in v._turns._work) and time.monotonic() < end:
            QTest.qWait(20)
        return [model.data(model.index(i, 0)) for i in range(model.rowCount())]

    assert len(spoken()) == 30
    told.clear()
    v.append_many([message(i) for i in range(30, 33)])
    texts = spoken()
    assert told == [("out", 0, 2), ("in", 27, 29)] and texts[-1].endswith("user032: text number 32")
    assert texts[0].endswith("text 3 KEKW")
    v.msgs[5].deleted = True
    v.update_messages([v.msgs[5]])
    lay_out(v)
    assert spoken()[2].endswith("(deleted)")
    model_index = model.index(0, 0)
    v.scrollTo(model_index)
    drawn(v)
    assert v.visualRect(model_index).top() >= 0 and v.indexAt(v.visualRect(model_index).center()) == model_index


def test_the_font_size_reaches_every_group(window):
    w = window
    while len(w.panels) < 3:
        w.add_group()
    w.show()
    w.change_font(2)
    assert w.view.font_px == w.config["chat_font"] == 16
    for _ in range(200):
        QTest.qWait(5)
        if {v.font_px for v in w.views()} == {16}:
            break
    assert [v.font_px for v in w.views()] == [16] * len(w.panels)
    w.change_font(0)


def test_until_a_new_font_size_is_laid_out_the_old_picture_stays(make, monkeypatch):
    v = make([message(i, "word " * 12) for i in range(30)])
    QTest.qWait(50)
    before = on_screen(v)
    monkeypatch.setattr(chat_surface, "SLICE", -1.0)
    v.set_font_px(22)
    QTest.qWait(60)
    assert on_screen(v) == before
    monkeypatch.setattr(chat_surface, "SLICE", 0.004)
    drawn(v)
    QTest.qWait(50)
    assert on_screen(v) != before


def test_of_several_resized_views_only_the_first_is_placed_before_it_is_painted(make):
    host = QWidget()
    views = [make([message(i, "word " * 12) for i in range(30)], show=False) for _ in range(4)]
    for i, v in enumerate(views):
        v.setParent(host)
        v.setGeometry(i * 250, 0, 250, 300)
    host.resize(1000, 300)
    host.show()
    for v in views:
        drawn(v)
        lay_out(v)
    QTest.qWait(50)
    for i, v in enumerate(views):
        v.setGeometry(i * 220, 0, 220, 300)
        v.viewport().repaint()
    placed = [v.rows[-1].width == v.viewport().width() for v in views]
    assert placed == [True, False, False, False]
    for v in views:
        drawn(v)
        assert v.rows[-1].width == v.viewport().width()
    for v in views:
        v.setParent(None)
    host.close()


def test_animations_no_longer_on_screen_make_room_for_new_ones(make, monkeypatch):
    """With all places taken by emotes that had scrolled away, every new emote stood still for good."""
    monkeypatch.setattr(chat_view, "MAX_MOVIES", 2)
    urls = [f"https://cdn.example/{i}.gif" for i in range(4)]
    v = make([message(i, parts=[("emote", url, "X")]) for i, url in enumerate(urls[:2])])
    v.max_lines = 2

    def arrive(url):
        v._image_data(url, QByteArray(GIF2))
        QTest.qWait(200)
        drawn(v)

    for url in urls[:2]:
        arrive(url)
    assert set(v.movies) == set(urls[:2])
    v.append_many([message(2, parts=[("emote", urls[2], "X")])])  # the first line leaves the chat
    drawn(v)
    arrive(urls[2])
    assert set(v.movies) == set(urls[1:3]) and urls[0] in v.cache
    # both on screen: none of them gives way, the new one stands still
    v._image_data(urls[3], QByteArray(GIF2))
    assert set(v.movies) == set(urls[1:3]) and urls[3] in v.cache
    # shown again, the first one wants its animation back
    v.asked.clear()
    v.append_many([message(4, parts=[("emote", urls[0], "X")])])
    drawn(v)
    assert urls[0] in v.asked
    arrive(urls[0])
    assert urls[0] in v.movies and len(v.movies) == 2

# SPDX-License-Identifier: GPL-3.0-or-later
"""Emote images: scaled once, animated GIFs play, bounded cache, size limit."""
import pytest
from chat_lines import drawn, lay_out, place_of, reading
from PyQt6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtNetwork import QNetworkReply
from PyQt6.QtWidgets import QApplication
from test_image_limits import ControlledReply

from multichat.ui import chat_view
from multichat.ui.chat_view import EMOTE_H, ChatView


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def png(w=112, h=112) -> QByteArray:
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor("#f5c542"))
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return data


def test_static_images_are_scaled_once(app):
    v = ChatView()
    img = v._decode("https://x.invalid/a.png", png(224, 112))
    assert img is not None and img.height() == round(EMOTE_H * v.devicePixelRatioF())
    assert img.width() == 2 * img.height()  # aspect ratio kept


# 8×8 GIF with two frames (red, blue)
GIF2 = bytes.fromhex(
    "47494638396108000800810000ff000000000000000000000021ff0b4e45545343415045322e30030100000021f904000a0000002c000000000800080000080f0001081c48b0a0c18308132a4c18100021f904010a0001002c0000000008000800810000ff000000000000000000080f0001081c48b0a0c18308132a4c1810003b"
)


def test_animated_gif_plays(app):
    v = ChatView()
    img = v._decode("https://x.invalid/a.gif", QByteArray(GIF2))
    assert img is not None and img.height() == round(EMOTE_H * v.devicePixelRatioF())
    movie, _buf = v.movies["https://x.invalid/a.gif"]  # plays via QMovie
    assert movie.frameCount() == 2


def test_cache_is_bounded(app, monkeypatch):
    monkeypatch.setattr(chat_view, "MAX_CACHED", 3)
    v = ChatView()
    for i in range(5):
        v._store(f"https://x.invalid/{i}.png", QImage(4, 4, QImage.Format.Format_ARGB32))
    assert list(v.cache) == [f"https://x.invalid/{i}.png" for i in (2, 3, 4)]


def test_only_https_is_loaded(app, monkeypatch):
    assert chat_view._allowed_url(QUrl("https://cdn.example/a.png"))
    assert not chat_view._allowed_url(QUrl("http://192.168.1.1/a.png"))
    assert chat_view._allowed_url(QUrl("http://127.0.0.1:8000/a.png"))  # the tests' own servers …
    monkeypatch.setattr(chat_view.image_io, "LOOPBACK_HTTP", False)  # … but not in the app itself:
    assert chat_view._allowed_url(QUrl("https://cdn.example/a.png"))
    for local in ("http://127.0.0.1:8000/a.png", "http://localhost:631/admin", "http://[::1]/a.png"):
        assert not chat_view._allowed_url(QUrl(local))  # no requests to services on this machine


def test_drawn_icons_are_not_empty():
    from PyQt6.QtWidgets import QApplication

    from multichat.ui import icons

    QApplication.instance() or QApplication([])
    for name in icons.NAMES:
        img = icons.image(name, 24)
        assert any(img.pixelColor(x, y).alpha() for x in range(24) for y in range(24)), name
    assert not icons.icon("user").isNull()


def test_evicted_images_leave_the_documents(app, monkeypatch):
    """The image limit covers the documents of the lines too, not only the dict."""
    monkeypatch.setattr(chat_view, "MAX_CACHED", 3)
    v = ChatView()
    monkeypatch.setattr(v._images, "request", lambda key: True)
    big = QImage(400, 400, QImage.Format.Format_ARGB32)
    urls = [f"https://example.invalid/{i}.png" for i in range(5)]
    for i, url in enumerate(urls):
        v._store(url, big)
        v.append_many([(i + 1, f"<img src='{url}' height='22'>", None)])
        lay_out(v)  # the line has shown its image
    assert len(v.cache) == 3
    first, last = (v.rows[i].doc.resource(chat_view.IMAGE_RES, QUrl(urls[i])) for i in (0, 4))
    assert first.size() == v.placeholder.size() and last.size() == big.size()
    v.close()


def test_name_links_find_their_message_without_unique_urls(app):
    """The links are all "msg:", the clicked line tells the message."""
    from multichat.chat.models import ChatMessage

    v = ChatView()
    v.resize(600, 400)
    v.max_lines = 50
    msgs = [ChatMessage("twitch", "c", f"user{i}", f"text {i}") for i in range(500)]
    for k in range(0, 500, 25):
        v.append_many(v.items(msgs[k:k + 25]))
    v.show()
    drawn(v)
    pos = place_of(v, msgs[-1].uid, "user499", 2)
    assert v.message_at(pos).toString() == f"msg:{msgs[-1].uid}"
    hits = []
    v.name_clicked.connect(lambda url: hits.append(url.toString()))
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent

    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        ev = QMouseEvent(kind, QPointF(pos), QPointF(v.viewport().mapToGlobal(pos)), Qt.MouseButton.LeftButton,
                         Qt.MouseButton.LeftButton if kind == QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton,
                         Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(v.viewport(), ev)
    assert hits == [f"msg:{msgs[-1].uid}"]


def test_nothing_is_left_of_lines_that_are_gone(app, monkeypatch):
    """Qt keeps the formats of everything a document ever contained: here they go with the line."""
    import gc

    from multichat.chat.models import ChatMessage
    from multichat.ui import chat_surface

    monkeypatch.setattr(chat_surface, "KEEP_DOCUMENTS", 30)
    v = ChatView()
    v.resize(400, 200)
    v.max_lines = 80
    msgs = [ChatMessage("twitch", "c", f"user{i}", f"text {i}", badges=("vip",)) for i in range(600)]
    v.show()
    for k in range(0, 600, 20):
        v.append_many(msgs[k:k + 20])
        lay_out(v)
        for m in msgs[k:k + 5]:
            v.update_messages([m])
        lay_out(v)
    assert len(v.rows) == len(v._by_uid) == 80 and len(v._documents) <= 50
    assert all((row.doc is not None) == (row in v._documents) for row in v.rows)
    assert max(len(row.doc.allFormats()) for row in v._documents) < 15
    gc.collect()
    documents = [o for o in gc.get_objects() if isinstance(o, chat_surface.LineDocument) and o._view is v]
    assert len(documents) <= 50
    v.close()


def test_updates_preserve_paused_wrapped_line_and_message_ids(app):
    v = ChatView()
    v.resize(380, 250)
    items = [(i, f"<img src='mcicon:user'> user{i}: " + "wrapped text " * 12, None) for i in range(80)]
    v.append_many(items)
    v.show()
    drawn(v)
    bar = v.verticalScrollBar()
    bar.setValue(bar.maximum() // 2 + 11)
    assert not v.follow
    anchor = reading(v)
    text = v.toPlainText()
    for _ in range(140):
        v.update_messages([items[3]])
    drawn(v)
    assert v.toPlainText() == text and reading(v) == anchor
    assert not v.follow and v.shown_uids() == list(range(80))
    v.close()


def test_rebuild_anchors_to_message_after_earlier_lines_are_trimmed(app):
    v = ChatView()
    v.resize(380, 250)
    items = [(i, f"user{i}: " + "wrapped text " * 8, None) for i in range(100)]
    v.append_many(items)
    v.show()
    drawn(v)
    bar = v.verticalScrollBar()
    bar.setValue(bar.maximum() // 2 + 7)
    anchor = reading(v)
    assert not v.follow and anchor[0] > 20
    v.rebuild(items[20:])
    assert reading(v) == anchor
    v.close()


class ImageReply(ControlledReply):
    def __init__(self, data=None, parent=None):
        super().__init__(parent)
        if data is None:
            self.setError(QNetworkReply.NetworkError.ConnectionRefusedError, "controlled error")
        else:
            self.buffer.extend(bytes(data))


def test_transient_image_failure_expires_and_refreshes_existing_line(app, monkeypatch):
    import time
    from types import SimpleNamespace

    now = [time.monotonic()]
    monkeypatch.setattr(chat_view, "time", SimpleNamespace(monotonic=lambda: now[0]))
    v = ChatView()
    key = "https://cdn.invalid/emote.png"
    part = ("emote", key, "Kappa")
    requests = []

    def get(request):
        reply = ImageReply(png() if requests else None, v)
        requests.append(reply)
        return reply

    monkeypatch.setattr(v.nam, "get", get)
    rendered = []
    for signal in (v.image_failed, v.image_restored):  # what the main window does for both
        signal.connect(lambda _key: (rendered.append(1), v.update_messages([(7, v._part_html(part), None)])))
    v.append_many([(7, v._part_html(part), None)])
    v.show()
    app.processEvents()
    assert len(requests) == 1
    requests[0].finished.emit()
    app.processEvents()
    assert key in v.failed and v.toPlainText() == "Kappa"
    v.loadResource(chat_view.IMAGE_RES, QUrl(key))
    assert len(requests) == 1  # backoff prevents repeated immediate attempts
    now[0] += chat_view.IMAGE_RETRY_SECONDS + 1
    v._image_retry.stop()
    v._retry_images()
    app.processEvents()
    # tried again in the background: the line keeps showing the name and is not touched
    assert len(requests) == 2 and key in v.failed and len(rendered) == 1
    assert v.toPlainText() == "Kappa"
    requests[-1].finished.emit()
    assert key in v.cache and key not in v.failed and len(rendered) == 2
    lay_out(v)
    assert v.rows[0].pictures == {key} and v.toPlainText() == "\ufffc"
    v.close()


def test_image_that_never_loads_leaves_an_idle_chat_alone(app, monkeypatch):
    """Each retry used to re-render the image's lines twice (empty image, then the name
    again) – every 30 seconds, for a platform icon on every line of every group."""
    import time
    from types import SimpleNamespace

    now = [time.monotonic()]
    monkeypatch.setattr(chat_view, "time", SimpleNamespace(monotonic=lambda: now[0]))
    v = ChatView()
    key = "https://cdn.invalid/gone.png"
    part = ("emote", key, "Kappa")
    requests = []

    def get(request):
        requests.append(ImageReply(None, v))
        return requests[-1]

    monkeypatch.setattr(v.nam, "get", get)
    signals = []
    v.image_failed.connect(lambda k: (signals.append("failed"), v.update_messages([(7, v._part_html(part), None)])))
    v.image_restored.connect(lambda k: signals.append("restored"))
    v.append_many([(7, v._part_html(part), None)])
    v.show()
    app.processEvents()
    requests[0].finished.emit()
    app.processEvents()
    assert signals == ["failed"] and v.toPlainText() == "Kappa"
    drawn(v)
    shown = v.rows[0].version
    waits = []
    for _attempt in range(8):
        waits.append(v.failed[key] - now[0])
        now[0] = v.failed[key] + 1
        v._image_retry.stop()
        v._retry_images()
        assert v.failed[key] == chat_view.RETRYING and not v._image_retry.isActive()
        requests[-1].finished.emit()
        app.processEvents()
    assert len(requests) == 9  # it is still tried …
    assert signals == ["failed"] and v.rows[0].version == shown  # … but the chat stays as it is
    # less and less often
    assert waits[:3] == pytest.approx([30, 60, 120]) and waits[-1] == pytest.approx(chat_view.IMAGE_RETRY_MAX_SECONDS)
    v.close()


def test_negative_image_cache_and_each_retry_batch_are_bounded(app, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(chat_view, "MAX_FAILED", 5)
    monkeypatch.setattr(chat_view, "RETRY_BATCH", 2)
    now = [100.0]
    monkeypatch.setattr(chat_view, "time", SimpleNamespace(monotonic=lambda: now[0]))
    v = ChatView()
    for i in range(9):
        v._failed_image(f"https://cdn.invalid/{i}")
    assert list(v.failed) == [f"https://cdn.invalid/{i}" for i in range(4, 9)]
    changed, requested = [], []
    v.image_failed.connect(changed.append)
    monkeypatch.setattr(v._images, "request", lambda key: requested.append(key) or True)
    now[0] += chat_view.IMAGE_RETRY_SECONDS + 1
    v.pending.update({"https://slow.invalid/1", "https://slow.invalid/2"})
    v._image_retry.stop()
    v._retry_images()
    assert not requested and not changed and v._image_retry.interval() >= 100
    v.pending.clear()
    v._image_retry.stop()
    v._retry_images()
    # two are tried again; all five still count as failed and no line is touched
    assert requested == ["https://cdn.invalid/4", "https://cdn.invalid/5"]
    assert len(v.failed) == 5 and not changed
    assert [k for k, d in v.failed.items() if d == chat_view.RETRYING] == requested
    v.close()


def test_pause_keeps_the_view_until_resumed(app):
    v = ChatView()
    v.set_paused(True)
    v._set_follow(True)  # scrolling to the bottom while paused does not follow again
    assert v.follow is False
    v.set_paused(False)
    assert v.follow is True
    v.close()
def test_emote_tooltip_shows_what_you_type(app):
    from multichat.chat.models import ChatMessage

    v = ChatView()
    v.resize(600, 300)
    v.show()  # the layout (and with it the emote's place) exists only for a shown view
    url = "https://cdn.7tv.app/emote/abc/2x.webp"
    m = ChatMessage("twitch", "examplechan", "Viewer", "hi KEKW", parts=[("text", "hi ", ""), ("emote", url, "KEKW")])
    v.append_many(v.items([m]))
    drawn(v)
    # point the mouse at the middle of the emote
    pos = place_of(v, m.uid, "hi ", 3) + QPoint(v.emote_h // 2, 0)
    assert v.emote_tip_at(pos) == "KEKW\n7TV"
    assert v.emote_tip_at(QPoint(590, 290)) is None  # empty space: no tooltip
    # the tooltip comes on the mouse move itself (no Qt wake-up delay) and goes as soon as the mouse leaves the emote
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QToolTip

    def move(p):
        g = v.viewport().mapToGlobal(p)
        app.sendEvent(v.viewport(), QMouseEvent(QEvent.Type.MouseMove, QPointF(p), QPointF(g), Qt.MouseButton.NoButton,
                                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))

    move(pos)
    assert QToolTip.isVisible() and QToolTip.text() == "KEKW\n7TV"
    move(QPoint(590, 290))
    assert not QToolTip.isVisible()
    v.close()


def test_emote_source_labels():
    assert chat_view.emote_source("https://cdn.betterttv.net/emote/1/2x") == "BTTV"
    assert chat_view.emote_source("https://static-cdn.jtvnw.net/emoticons/v2/1/default/dark/2.0") == "Twitch"
    assert chat_view.emote_source("https://files.kick.com/emotes/1/fullsize") == "Kick"
    assert chat_view.emote_source("https://example.invalid/x.png") == ""


def test_highlight_words_match_whole_words_not_own_lines(app):
    import re as _re

    from multichat.chat.models import ChatMessage

    v = ChatView()
    v.set_keywords(["clip", "Elden Ring"])
    hit = ChatMessage("twitch", "c", "Viewer", "CLIP that!")
    part = ChatMessage("twitch", "c", "Viewer", "copy to clipboard")
    game = ChatMessage("twitch", "c", "Viewer", "is this elden ring?")
    assert v.keyword_hit(hit) and v.keyword_hit(game) and not v.keyword_hit(part)
    v.own["twitch"] = (_re.compile("nobody"), "1", "me")
    mine = ChatMessage("twitch", "c", "Me", "clip it", user_id="1")
    assert not v.keyword_hit(mine)
    assert v.wants_attention(hit) and not v.wants_attention(part)
    assert v.items([hit])[0][2] == chat_view.KEYWORD_BG
    v.set_keywords([])
    assert not v.keyword_hit(hit)
    v.close()

# SPDX-License-Identifier: GPL-3.0-or-later
"""More images than the download queue takes: noted until there is room, not failed."""
import pytest
from chat_lines import lay_out
from PyQt6.QtCore import QUrl
from PyQt6.QtNetwork import QHostAddress, QHostInfo, QNetworkReply
from test_image_limits import ReplyFactory, png

from multichat.ui import chat_view, image_io
from multichat.ui.image_io import QUEUE_FULL

LIMIT = chat_view.MAX_IMAGE_ACTIVE + chat_view.MAX_IMAGE_WAITING


def url(i):
    return f"https://cdn.invalid/{i}.png"


@pytest.fixture
def view(_session_qapplication, monkeypatch):
    v = chat_view.ChatView()
    v.resize(400, 300)
    v.factory = ReplyFactory(v.nam)
    monkeypatch.setattr(v.nam, "get", v.factory.get)
    v.signals = []
    v.image_failed.connect(lambda key: v.signals.append(("failed", key)))
    v.image_restored.connect(lambda key: v.signals.append(("restored", key)))
    v.show()
    yield v
    v.close()


def show_images(view, numbers):
    view.append_many([(i + 1, view._part_html(("emote", url(i), f"Emote{i}")), None) for i in numbers])
    lay_out(view)  # Qt asks for every image


def finish_one(view, ok=True):
    state = next(iter(view._images.active.values()))
    if ok:
        state.reply.feed(png())
    else:
        state.reply.setError(QNetworkReply.NetworkError.ConnectionRefusedError, "controlled")
    state.reply.complete()
    assert len(view._images.active) <= chat_view.MAX_IMAGE_ACTIVE
    assert len(view._images._queued) <= chat_view.MAX_IMAGE_WAITING


def requested(view):
    return [r.url().toString() for r in view.factory.requests]


def test_images_beyond_the_queue_load_when_there_is_room(view, _session_qapplication):
    show_images(view, range(300))
    assert len(view._images.active) + len(view._images._queued) == len(view.pending) == LIMIT
    assert not view.failed and len(view._deferred) == 300 - LIMIT
    while view._images.active:
        finish_one(view)
        _session_qapplication.processEvents()
    assert not view.failed and not view._deferred and not view.pending and not view.signals
    assert not view._image_retry.isActive()
    assert view.factory.peak == chat_view.MAX_IMAGE_ACTIVE
    assert requested(view) == [url(i) for i in reversed(range(300))]  # each once, from the newest line to the oldest
    assert set(view.cache) == {url(i) for i in range(300)} and "Emote" not in view.toPlainText()


def test_noted_images_are_bounded_the_oldest_gives_way(view, monkeypatch):
    monkeypatch.setattr(chat_view, "MAX_IMAGE_DEFERRED", 10)
    show_images(view, range(LIMIT + 13))
    assert list(view._deferred) == [url(i) for i in reversed(range(10))]
    assert list(view.failed) == [url(i) for i in reversed(range(10, 13))]  # tried again later, as before


def test_only_a_full_queue_is_noted_a_refusal_stays_a_failure(view, monkeypatch):
    show_images(view, range(LIMIT))
    assert view._images.request(url("x")) is QUEUE_FULL
    assert view._images.request("http://cdn.invalid/plain.png") is False  # refused, however full the queue is
    request = view._images.request
    monkeypatch.setattr(view._images, "request", lambda key: False if "refused" in key else request(key))
    view.loadResource(chat_view.IMAGE_RES, QUrl(url("refused")))
    view.loadResource(chat_view.IMAGE_RES, QUrl(url("noted")))
    assert list(view.failed) == [url("refused")] and list(view._deferred) == [url("noted")]
    # refused only when its turn comes: a failure then, and the next one gets the place
    view._deferred.clear()
    view._deferred.update({url("refused-later"): None, url("next"): None})
    finish_one(view)
    assert url("refused-later") in view.failed and url("next") in view.pending and not view._deferred


def test_a_closed_view_notes_and_requests_nothing(view):
    show_images(view, range(LIMIT + 20))
    count = len(view.factory.requests)
    view.shutdown()
    assert view._images.request(url("late")) is False
    view.loadResource(chat_view.IMAGE_RES, QUrl(url("late")))
    view._request_deferred()
    assert not view._deferred and not view.pending and len(view.factory.requests) == count


def test_failed_downloads_make_room_too(view):
    show_images(view, range(LIMIT + 5))
    for _ in range(5):
        finish_one(view, ok=False)
    assert not view._deferred and list(view.failed) == [url(i) for i in reversed(range(LIMIT, LIMIT + 5))]


def test_clearing_and_rebuilding_forget_noted_images(view, _session_qapplication):
    show_images(view, range(LIMIT + 50))
    view.reset_history()
    assert not view._deferred
    # the same images wanted again by a rebuilt chat: only those of its lines, and all of them arrive
    show_images(view, range(LIMIT + 50))
    keep = range(40, 50)  # noted: there was no room for the 50 oldest
    view.rebuild([(i + 1, view._part_html(("emote", url(i), f"Emote{i}")), None) for i in keep])
    lay_out(view)
    assert list(view._deferred) == [url(i) for i in reversed(keep)]
    while view._images.active:
        finish_one(view)
        _session_qapplication.processEvents()
    assert set(view.cache) == {url(i) for i in (*range(50, LIMIT + 50), *keep)} and not view.failed
    for i, row in zip(keep, view.rows, strict=True):
        assert row.doc.resource(chat_view.IMAGE_RES, QUrl(url(i))).height() == view.cache[url(i)].height()


def test_noted_images_pass_the_address_check_too(view, _session_qapplication, monkeypatch):
    """Direct connection, every other image from a name that leads into the local network."""
    lookups = []
    monkeypatch.setattr(image_io, "uses_proxy", lambda _url: False)
    monkeypatch.setattr(image_io, "lookup_host", lambda host, slot: lookups.append((host, slot)))
    count = LIMIT + 20
    urls = [f"https://{'home' if i % 2 else 'cdn'}{i}.invalid/x.png" for i in range(count)]
    view.append_many([(i + 1, view._part_html(("emote", u, f"Emote{i}")), None) for i, u in enumerate(urls)])
    lay_out(view)
    assert list(view._deferred) == urls[19::-1] and not view.failed
    while lookups:
        host, slot = lookups.pop(0)
        info = QHostInfo()
        info.setHostName(host)
        info.setAddresses([QHostAddress("192.168.1.1" if host.startswith("home") else "1.2.3.4")])
        slot(info)
        for state in list(view._images.active.values()):
            if state.reply is not None:
                state.reply.feed(png())
                state.reply.complete()
        _session_qapplication.processEvents()
    assert sorted(view.failed) == sorted(urls[1::2]) and not view._deferred and not view.pending
    assert len(requested(view)) == count // 2 and all("//1.2.3.4/" in address for address in requested(view))

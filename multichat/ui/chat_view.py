# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Chat view: renders messages as HTML and loads emote images asynchronously.

Images are scaled to the line height once when they arrive (instead of on every paint),
kept in a bounded cache, and animated GIF/WebP emotes play via QMovie. Layout, painting,
scrolling and selecting are in chat_surface.py.
"""
from __future__ import annotations

import html
import re
import time
from collections import OrderedDict

from PyQt6.QtCore import (
    QBuffer,
    QByteArray,
    QEvent,
    QObject,
    QPoint,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QImage, QMovie, QTextDocument
from PyQt6.QtWidgets import QApplication, QToolButton, QToolTip

from ..chat import alerts
from ..chat.models import ChatMessage, user_key
from ..core.constants import BROWSER_UA
from ..core.i18n import _
from ..platforms import all_platforms, get_platform
from . import icons, image_io
from .chat_surface import ChatSurface, Row
from .colors import readable
from .image_io import QUEUE_FULL, ImageCache, ImageTransfers, raster_reader, read_scaled
from .widgets import plain_text

EMOTE_H = 22  # emote height at the default font size
DEFAULT_FONT = 14
FONT_RANGE = (9, 40)
ROLE_ORDER = ("broadcaster", "moderator", "vip", "subscriber", "verified")
IMAGE_RES = QTextDocument.ResourceType.ImageResource.value
MAX_IMAGE_BYTES = 4 * 1024 * 1024  # emotes are a few KB – anything bigger is not an emote
MAX_CACHED = 1500  # distinct images kept in memory
MAX_CACHE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_ACTIVE = 8
MAX_IMAGE_WAITING = 96
MAX_IMAGE_DEFERRED = 1500  # further image addresses noted until the queue has room (as many as are cached)
MAX_EMOTE_CODES = 4000  # remembered emote names for tooltips (a few hundred bytes each)
MAX_MOVIES = 128
MAX_MOVIE_BYTES = 16 * 1024 * 1024  # encoded animation buffers across the view
MAX_MOVIE_WORKING_BYTES = 32 * 1024 * 1024  # charge source/scratch/scaled surfaces before creating QMovie
MAX_ANIMATION_FRAMES = 120
MAX_ANIMATION_PIXELS = 4 * 1024 * 1024  # source pixels across all declared frames
MAX_ANIMATION_FRAME_BYTES = 16 * 1024 * 1024
# Decoded frames are kept (QMovie.CacheAll) for ordinary emotes: decoding every frame again
# costs about three times the CPU of showing a cached one (measured with 12 emotes playing:
# 4-8 % of a core instead of 1.5-2.5 %). The cache has its own budget; animations that don't
# fit – long or large ones – are decoded frame by frame instead.
MAX_FRAME_CACHE_PER_MOVIE = 2 * 1024 * 1024  # an emote of 60 frames at 56 px height needs ~0.75 MiB
MAX_FRAME_CACHE_BYTES = 64 * 1024 * 1024  # across all animations of one view
MAX_FAILED = 1500  # negative cache holds URLs/deadlines, never decoded images
# An image that couldn't be loaded is tried again in the background: after 30 s, then at
# doubling intervals up to 10 minutes. Its lines keep showing the name meanwhile and are
# only touched again when the image has arrived (see _retry_images).
IMAGE_RETRY_SECONDS = 30
IMAGE_RETRY_MAX_SECONDS = 600
RETRYING = float("inf")  # "deadline" of a failed image whose next attempt is under way
RETRY_BATCH = 32  # spread recovery after a network outage over multiple GUI turns
FAILURE_NOTIFY_BATCH = 8
CHAT_BG = "#18181b"
TEXT_COLOR = "#efeff1"
SELECTED_BG = "#3a3a55"  # behind the selected user's name
MENTION_BG = "#4d1b26"  # lines that name you (the account you are logged in with)
KEYWORD_BG = "#173a47"  # lines with one of your highlight words (View → Highlight words)
FIRST_BG = "#1d3a24"  # a chatter's first message (greenish), see ChatMessage.first_chat
FIRST_LABEL_BG = "#2e8b57"


def own_pattern(name: str):
    """Your name as a whole word, with or without @ ("@Me", "me" – not "meow", not "some")."""
    name = re.escape(name)  # behind "@" the whole account name: "@me-too" is someone else
    return re.compile(rf"(?<!\w)@{name}(?!\w|[.\-]\w)|(?<![\w@]){name}(?!\w)", re.IGNORECASE)


MAX_ANIMATED = 64  # animations that play at the same time (the most recently shown ones)
FRAME_MS = 50  # repaint rate for animations (20 fps)


def _allowed_url(url: QUrl) -> bool:
    """https only (see image_io.allowed_image_url)."""
    return image_io.allowed_image_url(url)


# Where an emote comes from, by its image address – shown in the tooltip next to what you type
EMOTE_SOURCES = (
    ("cdn.7tv.app", "7TV"),
    ("cdn.betterttv.net", "BTTV"),
    ("cdn.frankerfacez.com", "FFZ"),
    *(host for p in all_platforms() for host in p.emote_hosts),
)


def emote_source(url: str) -> str:
    for part, label in EMOTE_SOURCES:
        if part in url:
            return label
    return ""


def hide_tooltip_now() -> None:
    """Hide the tooltip at once: QToolTip.hideText() only starts Qt's 300 ms hide timer."""
    for w in QApplication.topLevelWidgets():
        if w.objectName() == "qtooltip_label" and w.isVisible():
            w.hide()


BADGES = {url: p.tag for p in all_platforms() for url in p.favicons}  # platform icon → its tag in copied text


class ChatView(ChatSurface):
    """Chat view that loads emote images asynchronously."""

    image_failed = pyqtSignal(str)  # an emote that couldn't be loaded – its lines show the name instead
    image_restored = pyqtSignal(str)  # a later attempt got it – its lines can show the image again
    name_context = pyqtSignal(QUrl)  # right-click on a user name ("msg:<uid>")
    name_clicked = pyqtSignal(QUrl)  # left click on a user name ("msg:<uid>")

    def __init__(self) -> None:
        super().__init__(CHAT_BG, TEXT_COLOR)
        self._closed = False
        self.font_px = DEFAULT_FONT
        self.emote_h = EMOTE_H
        self.selected: tuple[str, str] | None = None  # (platform, user key) of the selected user
        self.alerts_cfg: dict = dict(alerts.DEFAULT_ALERTS)  # which events are highlighted
        # platform → (pattern, user ID, lower-case name) of the account you are logged in with
        self.own: dict[str, tuple] = {}
        self.keywords: re.Pattern | None = None  # highlight words, see set_keywords()
        self.max_animated = MAX_ANIMATED  # 0 with View → Low resources (emotes stay on their first frame)
        self._icons: dict = {}
        self.setStyleSheet(f"QListView {{ background:{CHAT_BG}; color:{TEXT_COLOR}; border:none; }}")
        self._apply_font()
        self._images = ImageTransfers(self, max_active=MAX_IMAGE_ACTIVE, max_waiting=MAX_IMAGE_WAITING,
                                      max_bytes=MAX_IMAGE_BYTES, user_agent=BROWSER_UA)
        self.nam = self._images.nam
        self._image_connections = [self._images.loaded.connect(self._image_data),
                                   self._images.failed.connect(self._failed_image),
                                   self._images.loaded.connect(self._request_deferred),
                                   self._images.failed.connect(self._request_deferred)]
        self.cache = ImageCache()  # LRU with both a count and a byte ceiling
        self.movies: dict[str, tuple[QMovie, QBuffer]] = {}
        self._movie_bytes = 0
        self._movie_working_bytes = 0
        self._movie_costs: dict[str, int] = {}
        self._frame_cache: dict[str, int] = {}  # key → bytes of cached frames (CacheAll movies)
        self._frame_cache_bytes = 0
        self._movie_resume: dict[str, QTimer] = {}
        self._movie_connections: dict[str, list] = {}
        self._playing: set[str] = set()
        self._stopped: set[str] = set()  # animations that gave way to others: loaded again when shown again
        self.pending: set[str] = set()
        self._deferred: OrderedDict[str, None] = OrderedDict()  # wanted while the queue was full
        self.failed: OrderedDict[str, float] = OrderedDict()  # URL → time of the next attempt
        # image URL → what you type for this emote (tooltip); bounded like the image cache
        self.emote_codes: OrderedDict[str, str] = OrderedDict()
        self._pressed: tuple[QUrl | None, QPoint] = (None, QPoint())  # name under the last left press, where
        self._shown_tip: str | None = None  # emote tooltip on screen now (shown on mouse move, without Qt's delay)
        self._attempts: dict[str, int] = {}  # failed attempts in a row, for the URLs in `failed`
        self._failure_notifications: OrderedDict[str, None] = OrderedDict()
        self._failure_timer = QTimer(self, singleShot=True, interval=0)
        self._timer_connections = [self._failure_timer.timeout.connect(self._emit_image_failures)]
        self._image_retry = QTimer(self, singleShot=True)
        self._timer_connections.append(self._image_retry.timeout.connect(self._retry_images))
        self.placeholder = QImage(EMOTE_H, EMOTE_H, QImage.Format.Format_ARGB32)  # resized in set_font_px
        self.placeholder.fill(Qt.GlobalColor.transparent)
        self._relayout = QTimer(self, singleShot=True, interval=120)  # new images change line widths
        self._timer_connections.append(self._relayout.timeout.connect(self._do_relayout))
        self._repaint = QTimer(self, singleShot=True, interval=FRAME_MS)
        self._timer_connections.append(self._repaint.timeout.connect(self._show_frames))
        self._new_frames: set[str] = set()  # animations that went on since the last repaint
        self._loaded_keys: set[str] = set()  # images loaded since the last relayout
        self._anim = QTimer(self, singleShot=True, interval=200)  # which animations are on screen
        self._timer_connections.append(self._anim.timeout.connect(self.update_animations))

        self.held = False
        self.unseen = 0
        # References to the actual displayed messages, bounded by the owning group's
        # line limit. While paused they survive trimming of the shared live history.
        self.retained_messages: OrderedDict[int, ChatMessage] = OrderedDict()
        self.jump = QToolButton(self.viewport())
        self.jump.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump.setStyleSheet(
            "QToolButton { background:#9147ff; color:white; border:none; border-radius:12px;"
            " padding:4px 14px; font-weight:bold; }"
            "QToolButton:hover { background:#a970ff; }"
        )
        self.jump.clicked.connect(self.scroll_to_bottom)
        self.jump.hide()
        self._update_jump()

    def shutdown(self) -> None:
        """Stop terminal image work before this widget or its window is destroyed."""
        if self._closed:
            return
        self._closed = True
        for connection in self._image_connections + self._timer_connections:
            QObject.disconnect(connection)
        self._image_connections.clear()
        self._timer_connections.clear()
        for timer in (self._failure_timer, self._image_retry, self._relayout, self._repaint, self._anim):
            timer.stop()
        self.stop()
        self._images.shutdown()
        for key in list(self.movies):
            self._drop_movie(key)
        self.pending.clear()
        self._deferred.clear()
        self.failed.clear()
        self._attempts.clear()
        self._failure_notifications.clear()
        self._loaded_keys.clear()
        self._new_frames.clear()

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)

    # ---- Auto-scroll ------------------------------------------------------ #
    def _set_follow(self, on: bool) -> None:
        if on and not self.paused:
            self.unseen = 0
        super()._set_follow(on)
        self._update_jump()

    def place(self) -> None:
        super().place()
        if self.movies and not self._closed and not self._anim.isActive():
            self._anim.start()  # other lines may be on screen now

    def set_paused(self, on: bool) -> None:
        """Pause: keep the view where it is while new lines arrive; resume jumps to the newest."""
        self.paused = on
        if on:
            self._set_follow(False)
        else:
            self.scroll_to_bottom()

    def rebuild(self, items) -> None:
        self._deferred.clear()  # only the new lines' images are still wanted; they ask again
        super().rebuild(items)

    def retain_messages(self, messages, limit: int, *, replace: bool = False) -> None:
        if replace:
            self.retained_messages.clear()
        for message in messages:
            self.retained_messages[message.uid] = message
        while len(self.retained_messages) > limit:
            self.retained_messages.popitem(last=False)

    def reset_history(self) -> None:
        """Drop the paused model as well as the lines when a group is cleared/reused."""
        self.retained_messages.clear()
        self.held = False
        self._reading = self._lost = None
        self.rebuild([])
        self.scroll_to_bottom()
        self.unseen = 0
        self._update_jump()

    def note_unseen(self, n: int) -> None:
        """Messages that arrived while scrolled up (shown once you return to the bottom)."""
        self.unseen += n
        self._update_jump()

    def _update_jump(self) -> None:
        if self.follow:
            self.jump.hide()
            return
        text = _("New messages") if self.unseen else _("Jump to newest")
        self.jump.setText(f"↓ {text}" + (f" ({self.unseen})" if self.unseen else ""))
        self.jump.adjustSize()
        vp = self.viewport()
        self.jump.move((vp.width() - self.jump.width()) // 2, vp.height() - self.jump.height() - 10)
        self.jump.show()
        self.jump.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_jump()

    def loadResource(self, rtype, url: QUrl):
        """The images of the lines, asked for with every layout and repaint: drawn icons and checked web
        addresses, for everything else (local files …) the empty image."""
        if int(getattr(rtype, "value", rtype)) != IMAGE_RES:
            return None  # style sheets and other documents
        if self._closed:
            return self.placeholder
        if url.scheme() == "mcicon":
            # drawn role/alert icons (emoji fonts can't be relied on)
            name = url.path()
            px = max(1, round(self.font_px * 1.1 * self.devicePixelRatioF()))
            key = ("mcicon", name, px)
            if key not in self._icons:
                img = icons.image(name, px) if name in icons.NAMES else self.placeholder
                img.setDevicePixelRatio(self.devicePixelRatioF())
                self._icons[key] = img
            return self._icons[key]
        if url.scheme() in ("http", "https"):
            key = url.toString()
            img = self.cache.get(key)
            if img is not None:
                self.cache.move_to_end(key)  # what is on screen leaves the cache last
                if key in self._stopped:
                    self._stopped.discard(key)
                    self._want_image(key)
                return img
            if _allowed_url(url) and not (key in self.pending or key in self.failed or key in self._deferred):
                self._want_image(key)
        return self.placeholder

    # ---- Images ---------------------------------------------------------- #
    def _request_image(self, key: str) -> bool | None:
        self.pending.add(key)
        accepted = self._images.request(key)
        if not accepted:
            self.pending.discard(key)
        return accepted

    def _want_image(self, key: str) -> None:
        """A full queue is no failure: the image is noted until there is room, its lines keep the
        empty image meanwhile. (Counted as failed, all of its lines were rendered with the name
        and, 30 s later, again with the image.) Any other refusal is one."""
        accepted = self._request_image(key)
        if accepted is QUEUE_FULL:
            self._deferred[key] = None
            if len(self._deferred) > MAX_IMAGE_DEFERRED:
                self._failed_image(self._deferred.popitem(last=False)[0])
        elif not accepted:
            self._failed_image(key)

    def _request_deferred(self, *_signal) -> None:
        """A download has ended: the images noted first take the free places."""
        while self._deferred and not self._closed:
            key = next(iter(self._deferred))
            accepted = self._request_image(key)
            if accepted is QUEUE_FULL:
                return
            del self._deferred[key]
            if not accepted:
                self._failed_image(key)

    def _target_size(self, size: QSize) -> QSize:
        """Size in device pixels for the line height (keeps the aspect ratio)."""
        h = min(256, max(1, round(self.emote_h * self.devicePixelRatioF())))
        w = max(1, round(size.width() * h / max(1, size.height())))
        return QSize(min(w, h * 6), h)

    def _scaled(self, img: QImage) -> QImage:
        out = img.scaled(self._target_size(img.size()), Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
        out.setDevicePixelRatio(self.devicePixelRatioF())
        return out

    def _failed_image(self, key: str) -> None:
        if self._closed:
            return
        self.pending.discard(key)
        if key in self.cache:
            return  # only its animation was wanted again (see _stopped), the lines have a picture
        known = self.failed.pop(key, None) is not None
        attempts = self._attempts[key] = self._attempts.get(key, 0) + 1
        self.failed[key] = time.monotonic() + min(IMAGE_RETRY_MAX_SECONDS, IMAGE_RETRY_SECONDS * 2 ** (attempts - 1))
        while len(self.failed) > MAX_FAILED:
            old, _deadline = self.failed.popitem(last=False)
            self._attempts.pop(old, None)
        self._schedule_image_retry()
        if known:
            return  # a background retry failed again: the lines already show the name
        # loadResource runs inside Qt's HTML importer: don't reenter that importer
        # or enqueue a separate Qt event for every URL rejected under a burst.
        self._failure_notifications[key] = None
        while len(self._failure_notifications) > MAX_FAILED:
            self._failure_notifications.popitem(last=False)
        if not self._failure_timer.isActive():
            self._failure_timer.start()

    def _emit_image_failures(self) -> None:
        if self._closed:
            return
        for _n in range(min(FAILURE_NOTIFY_BATCH, len(self._failure_notifications))):
            key, _value = self._failure_notifications.popitem(last=False)
            self.image_failed.emit(key)
        if self._failure_notifications:
            self._failure_timer.start()

    def _image_data(self, key: str, data: QByteArray) -> None:
        if self._closed:
            return
        self.pending.discard(key)
        img = self._decode(key, data) if 0 < data.size() <= MAX_IMAGE_BYTES else None
        if img is None:
            self._failed_image(key)
            return
        restored = self.failed.pop(key, None) is not None
        self._attempts.pop(key, None)
        self._store(key, img)
        if not self._anim.isActive():
            self._anim.start()
        if restored:
            self.image_restored.emit(key)  # its lines show the name so far: they are rendered again
        else:
            self._loaded_keys.add(key)
            self._relayout.start()

    def _schedule_image_retry(self) -> None:
        if self._closed:
            return
        due = min(self.failed.values(), default=RETRYING)
        if due == RETRYING:
            self._image_retry.stop()  # no failed image is waiting for another attempt
            return
        delay = due - time.monotonic()
        # Recovery must not add a new request queue while earlier downloads are slow.
        minimum = 100 if len(self.pending) >= RETRY_BATCH else 1
        delay_ms = max(minimum, round(delay * 1000))
        remaining = self._image_retry.remainingTime()
        if remaining < 0 or delay_ms < remaining:
            # A newly failed image may be due before an older image's long backoff.
            # Later deadlines must not keep postponing an already scheduled retry.
            self._image_retry.start(delay_ms)

    def _retry_images(self) -> None:
        """Tries a bounded batch of failed images again – in the background. The chat is
        not touched: an image stays "failed" (its lines show the name) until an attempt
        succeeds, and only then are its lines rendered again (image_restored).

        Re-rendering the lines for every attempt instead made an idle chat flicker: an
        image that can't be loaded at all (blocked, gone) switched its lines to the empty
        image and back to the name every 30 seconds – a platform icon did that to every
        line of the chat."""
        if self._closed:
            return
        now = time.monotonic()
        capacity = max(0, RETRY_BATCH - len(self.pending))
        expired = [key for key, deadline in self.failed.items() if deadline <= now][:capacity]
        for key in expired:
            self.failed[key] = RETRYING
            self.pending.add(key)
            if not self._images.request(key):
                self._failed_image(key)
        self._schedule_image_retry()

    def _decode(self, key: str, data: QByteArray) -> QImage | None:
        if self._closed:
            return None
        checked = raster_reader(data)
        if checked is None:
            return None
        reader, buf = checked
        first_size = reader.size()
        count = reader.imageCount() if reader.supportsAnimation() else 1
        target = self._target_size(first_size)
        working = (first_size.width() * first_size.height() * 3 + target.width() * target.height() * 2) * 4
        animated = (1 < count <= MAX_ANIMATION_FRAMES
                    and first_size.width() * first_size.height() * count <= MAX_ANIMATION_PIXELS
                    and target.width() * target.height() * count * 4 <= MAX_ANIMATION_FRAME_BYTES
                    and self._movie_fits(data.size(), working))
        if animated:
            buf.seek(0)
            movie = QMovie(buf, QByteArray(), self)
            buf.setParent(movie)
            movie.setScaledSize(target)
            frames_bytes = target.width() * target.height() * count * 4
            cached = (frames_bytes <= MAX_FRAME_CACHE_PER_MOVIE
                      and self._frame_cache_bytes - self._frame_cache.get(key, 0) + frames_bytes <= MAX_FRAME_CACHE_BYTES)
            movie.setCacheMode(QMovie.CacheMode.CacheAll if cached else QMovie.CacheMode.CacheNone)
            if movie.isValid() and movie.jumpToFrame(0):
                self._drop_movie(key)
                movie.setProperty("multichat_movie_key", key)
                frame_connection = movie.frameChanged.connect(self._movie_frame_changed)
                self.movies[key] = (movie, buf)
                self._movie_bytes += buf.size()
                self._movie_costs[key] = working
                self._movie_working_bytes += working
                if cached:
                    self._frame_cache[key] = frames_bytes
                    self._frame_cache_bytes += frames_bytes
                resume = self._movie_resume[key] = QTimer(movie, singleShot=True)
                resume.setProperty("multichat_movie_key", key)
                self._movie_connections[key] = [frame_connection, resume.timeout.connect(self._movie_timeout)]
                # Frame zero is enough until visibility selection starts at most MAX_ANIMATED.
                frame = movie.currentImage()
                frame.setDevicePixelRatio(self.devicePixelRatioF())
                return frame
            movie.deleteLater()
            return None
        image = read_scaled(reader, target)
        return self._scaled(image) if image is not None else None

    def _movie_fits(self, encoded: int, working: int) -> bool:
        """Is there room for another animation? Those not on screen give way, the one shown longest ago first."""
        if encoded > MAX_MOVIE_BYTES or working > MAX_MOVIE_WORKING_BYTES:
            return False
        visible = self.visible_pictures()
        while not (len(self.movies) < MAX_MOVIES and self._movie_bytes + encoded <= MAX_MOVIE_BYTES
                   and self._movie_working_bytes + working <= MAX_MOVIE_WORKING_BYTES):
            old = next((k for k in self.cache if k in self.movies and k not in visible), None)
            if old is None:
                return False
            self._drop_movie(old)
            self._stopped.add(old)
        return True

    def _drop_movie(self, key: str) -> None:
        entry = self.movies.pop(key, None)
        if entry:
            movie, buffer = entry
            self._movie_bytes -= buffer.size()
            self._movie_working_bytes -= self._movie_costs.pop(key)
            self._frame_cache_bytes -= self._frame_cache.pop(key, 0)
            self._playing.discard(key)
            for connection in self._movie_connections.pop(key):
                QObject.disconnect(connection)
            self._movie_resume.pop(key).stop()
            movie.stop()
            movie.deleteLater()

    @pyqtSlot(int)
    def _movie_frame_changed(self, _number: int) -> None:
        if not self._closed and (sender := self.sender()) is not None:
            self._next_frame(sender.property("multichat_movie_key"))

    @pyqtSlot()
    def _movie_timeout(self) -> None:
        if not self._closed and (sender := self.sender()) is not None:
            self._resume_movie(sender.property("multichat_movie_key"))

    def _next_frame(self, key: str) -> None:
        if self._closed:
            return
        entry = self.movies.get(key)
        if not entry:
            return
        frame = entry[0].currentImage()
        frame.setDevicePixelRatio(self.devicePixelRatioF())
        self._store(key, frame)
        if key in self.movies:
            movie = entry[0]
            delay = movie.nextFrameDelay()
            if movie.state() == QMovie.MovieState.Running and delay < FRAME_MS:
                movie.setPaused(True)
                self._movie_resume[key].start(max(1, FRAME_MS - max(0, delay)))
        self._new_frames.add(key)
        if not self._repaint.isActive():
            self._repaint.start()  # same size → a repaint is enough, no re-layout

    def _show_frames(self) -> None:
        frames, self._new_frames = self._new_frames, set()
        self.frames_changed(frames)

    def _resume_movie(self, key: str) -> None:
        if self._closed:
            return
        if key in self._playing and key in self.movies:
            self.movies[key][0].setPaused(False)

    def _store(self, key: str, img: QImage) -> None:
        if self._closed:
            return
        self.cache[key] = img
        while len(self.cache) > MAX_CACHED or self.cache.byte_size > MAX_CACHE_BYTES:
            old, _img = self.cache.popitem(last=False)
            self._drop_movie(old)
            self._stopped.discard(old)

    def touch(self, key: str) -> None:
        """Marks an image as just shown (least recently shown ones leave the cache first)."""
        if not self._closed and key in self.cache:
            self.cache.move_to_end(key)
            if key in self.movies and not self._anim.isActive():
                self._anim.start()

    def forget_images(self) -> None:
        """Frees the images and animations; whatever is still wanted is asked for again."""
        for key in list(self.movies):
            self._drop_movie(key)
        self.cache.clear()
        self._stopped.clear()
        self._deferred.clear()

    # ---- What is on screen ------------------------------------------------ #
    def update_animations(self) -> None:
        """Only emotes on screen are animated – off-screen ones, or all of them while the window
        is minimised or hidden, are paused (each running animation repaints the chat)."""
        if self._closed or not self.movies:
            return
        win = self.window()
        active = self.isVisible() and not win.isMinimized()
        visible = self.visible_pictures() if active else set()
        self._playing = set([key for key in reversed(self.cache) if key in visible and key in self.movies][:self.max_animated])
        # Release old slots before starting newly visible movies, even within this GUI turn.
        for key, (movie, _buf) in self.movies.items():
            if key not in self._playing:
                self._movie_resume[key].stop()
                if movie.state() == QMovie.MovieState.Running:
                    movie.setPaused(True)
        for key in self._playing:
            movie = self.movies[key][0]
            state = movie.state()
            if state != QMovie.MovieState.Running:
                if state == QMovie.MovieState.NotRunning:
                    movie.start()
                elif not self._movie_resume[key].isActive():
                    movie.setPaused(False)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._closed:
            self._anim.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.update_animations()

    def _do_relayout(self) -> None:
        """Newly loaded images change line widths and heights."""
        if self._closed:
            return
        keys, self._loaded_keys = self._loaded_keys, set()
        self.images_arrived(keys)

    def _written_by_me(self, m: ChatMessage) -> bool:
        own = self.own.get(m.platform)
        if not own:
            return False
        _pattern, user_id, name = own
        return bool(user_id and m.user_id == user_id) or m.user.lower() == name

    def mentions_me(self, m: ChatMessage) -> bool:
        """The message names the account you are logged in with on its platform (your own
        messages don't count)."""
        own = self.own.get(m.platform)
        if not own or not m.text or self._written_by_me(m):
            return False
        return bool(own[0].search(m.text))

    def set_keywords(self, words: list[str]) -> None:
        """Highlight words: whole words, any case (\"clip\" matches \"Clip!\" but not \"clipboard\")."""
        words = [w for w in words if w]
        self.keywords = (re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, words)) + r")(?!\w)", re.IGNORECASE)
                         if words else None)

    def keyword_hit(self, m: ChatMessage) -> bool:
        """The message contains one of your highlight words (your own messages don't count)."""
        return bool(self.keywords and m.text and not self._written_by_me(m) and self.keywords.search(m.text))

    def wants_attention(self, m: ChatMessage) -> bool:
        """Counted on a hidden group's tab: mentions, answers to you and highlight words."""
        return self.mentions_me(m) or self.keyword_hit(m) or self._answers_me(m)

    def _answers_me(self, m: ChatMessage) -> bool:
        """The answered message was yours – the text itself needn't name you."""
        own = self.own.get(m.platform)
        return bool(own and m.reply_to and m.reply_to.lower() == own[2] and not self._written_by_me(m))

    def items(self, msgs) -> list:
        """Messages → (uid, html, background). append_many/rebuild/update_messages take the messages
        themselves and have each rendered when it is needed."""
        out = []
        for m in msgs:
            bg = alerts.COLORS[m.event][0] if m.event and alerts.is_alert(m, self.alerts_cfg) else None
            if bg is None and self.mentions_me(m):
                bg = MENTION_BG
            elif bg is None and m.first_chat:
                bg = FIRST_BG
            elif bg is None and self.keyword_hit(m):
                bg = KEYWORD_BG
            out.append((m.uid, self.message_html(m, bg), bg))
        return out

    def render_row(self, row: Row) -> tuple[str, str | None]:
        return self.items([row.message])[0][1:]

    def picture_name(self, address: str) -> str:
        return self.emote_codes.get(address) or BADGES.get(address, "")

    # ---- Font size and selection ----------------------------------------- #
    def _apply_font(self) -> None:
        font = self.font()  # not with the style sheet: Qt takes 3 ms to apply one
        font.setPixelSize(self.font_px)
        self.setFont(font)
        self.restyle()

    def set_font_px(self, px: int) -> None:
        """Chat text size; emotes scale with it. Cached images are rescaled by loading them again."""
        px = max(FONT_RANGE[0], min(FONT_RANGE[1], int(px)))
        if px == self.font_px:
            return
        self.font_px = px
        self.emote_h = round(EMOTE_H * px / DEFAULT_FONT)
        self.placeholder = QImage(self.emote_h, self.emote_h, QImage.Format.Format_ARGB32)
        self.placeholder.fill(Qt.GlobalColor.transparent)
        self.forget_images()
        self._apply_font()

    # The name links are all just "msg:" – the line itself knows its message.
    def message_at(self, pos) -> QUrl | None:
        """"msg:<uid>" of the name/headline link at this viewport position, else None."""
        row, link = self.link_at(pos) or (None, None)
        return QUrl(f"msg:{row.uid}") if link == "msg:" and row.uid > 0 else None

    def _note_press(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            self._pressed = (self.message_at(pos), pos)

    def mousePressEvent(self, event) -> None:
        self._note_press(event)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self._note_press(event)  # Qt's name for a second press soon after the first: maybe on another name by now
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        """A click on a name counts for the message it was pressed on: the chat may have moved on
        since, and the name now under the mouse may be somebody else's (→ timeout, ban)."""
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        pos = event.position().toPoint()
        (target, start), self._pressed = self._pressed, (None, pos)
        released, moved_on = self.message_at(pos), self.message_at(start) != target
        super().mouseReleaseEvent(event)  # ends a selection drag; its anchorClicked isn't used
        if target is None:
            return
        still = (pos - start).manhattanLength() < QApplication.startDragDistance()
        # the chat moving under a mouse held still also selects text – only a drag is a selection
        if (still and (moved_on or released == target)) or (released == target and not self.has_selection()):
            self.name_clicked.emit(target)

    def emote_tip_at(self, pos) -> str | None:
        """Tooltip for the emote at this viewport position: what you type (and where it comes from)."""
        url = self.picture_at(pos)
        code = self.emote_codes.get(url) if url else None
        if not code:
            return None
        src = emote_source(url)
        return f"{code}\n{src}" if src else code

    def _show_emote_tip(self, pos, global_pos) -> None:
        """Show the emote tooltip right away when the mouse is over an emote, hide it as soon as it leaves."""
        tip = self.emote_tip_at(pos)
        if tip == self._shown_tip:
            return
        self._shown_tip = tip
        if tip:
            QToolTip.showText(global_pos, plain_text(tip), self.viewport())
        else:
            hide_tooltip_now()

    def viewportEvent(self, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseMove:
            self._show_emote_tip(event.position().toPoint(), event.globalPosition().toPoint())
        elif kind == QEvent.Type.Leave and self._shown_tip:
            self._shown_tip = None
            hide_tooltip_now()
        elif kind == QEvent.Type.ToolTip:
            return True  # Qt's delayed tooltip: the emote tip is already shown on mouse move
        return super().viewportEvent(event)

    def contextMenuEvent(self, event) -> None:
        target = self.message_at(event.pos())
        if target is not None:
            self.name_context.emit(target)
            return
        super().contextMenuEvent(event)

    # ---- Rendering ------------------------------------------------------- #
    def _part_html(self, part) -> str:
        kind, value, alt = part
        if kind == "emote" and value not in self.failed:
            self.touch(value)
            if alt:
                self.emote_codes[value] = alt
                self.emote_codes.move_to_end(value)
                if len(self.emote_codes) > MAX_EMOTE_CODES:
                    self.emote_codes.popitem(last=False)
            return f"<img src='{html.escape(value, quote=True)}' height='{self.emote_h}' align='middle'>"
        return html.escape(alt if kind == "emote" else value)

    def icon_html(self, name: str) -> str:
        h = round(self.font_px * 1.1)
        return f"<img src='mcicon:{name}' width='{h}' height='{h}' align='middle'>"

    def message_html(self, m: ChatMessage, line_bg: str | None = None) -> str:
        platform = get_platform(m.platform)
        color, tag = platform.color, platform.tag
        ts = time.strftime("%H:%M", time.localtime(m.timestamp))
        body = "".join(self._part_html(p) for p in m.parts)
        if m.translation and not m.deleted:
            # translation in the normal size, the original small and grey below it
            body = f"{html.escape(m.translation)}<br><span style='color:#999;font-size:small'>{body}</span>"
        if m.deleted:
            body = f"<s style='color:#666'>{body}</s> <i style='color:#666'>({html.escape(_('deleted'))})</i>"
        icon = next((u for u in platform.favicons if u not in self.failed), None)
        badge = (
            f"<img src='{html.escape(icon, quote=True)}' width='16' height='16' align='middle'>"
            if icon
            else f"<span style='background:{color};color:#000;font-size:11px'>&nbsp;{tag}&nbsp;</span>"
        )
        roles = "".join(self.icon_html(r) for r in ROLE_ORDER if r in m.badges)
        roles = f"{roles}&nbsp;" if roles else ""
        selected = self.selected == (m.platform, user_key(m))
        behind = SELECTED_BG if selected else line_bg or CHAT_BG
        name_style = f"color:{readable(m.color or '#b9a3e3', behind)};font-weight:bold;text-decoration:none"
        if selected:
            name_style += f";background:{SELECTED_BG}"
        name = f"<a href='msg:' style='{name_style}'>{html.escape(m.user)}</a>"  # see message_at()
        if m.first_chat:
            label = html.escape(_("NEW"))
            name = (f"<span style='background:{FIRST_LABEL_BG};color:#fff;font-weight:bold;font-size:small'>"
                    f"&nbsp;👋 {label}&nbsp;</span> {name}")
        head = f"<span style='color:#888'>{ts}</span> {badge} "
        if m.event:
            title = html.escape(alerts.headline(m))
            if alerts.is_alert(m, self.alerts_cfg):
                title = (f"<span style='color:{alerts.COLORS[m.event][1]};font-weight:bold'>"
                         f"{self.icon_html(m.event)} {title}</span>")
            else:
                title = f"<span style='color:#aaa'>{title}</span>"
            # the name stays clickable (user card, moderation) through the link below or the headline
            if not m.parts:
                return f"{head}<a href='msg:' style='text-decoration:none'>{title}</a>"
            return f"{head}{title}<br>{roles}{name}: {body}"
        return f"{head}{roles}{name}: {body}"

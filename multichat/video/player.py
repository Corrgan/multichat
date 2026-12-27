# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Video player: libmpv via the OpenGL render API in Qt (works on X11 and Wayland).

libmpv is a system library (Ubuntu/Debian: libmpv2, Fedora: mpv-libs, Arch: mpv).
It is only bundled in the AppImage when built with MPV_BUNDLE=1.
"""
from __future__ import annotations

import ctypes.util
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path

from PyQt6.QtCore import QByteArray, Qt, pyqtSignal
from PyQt6.QtGui import QOpenGLContext
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import (
    QSizePolicy,
    QWidget,
)

from ..core.constants import BROWSER_UA

log = logging.getLogger("multichat.video")

# mpv/ffmpeg messages that look like errors but are expected: probing hardware decoders the
# machine doesn't have (mpv falls back automatically), joining a live stream mid-GOP, and
# live streams having no duration
_HARMLESS = (
    "libcuda", "Could not dynamically load CUDA",
    "Device does not support decoding", "hwaccel initialisation returned error",
    "no frame!", "Missing reference picture", "has unknown duration",
)

DEFAULT_UA = BROWSER_UA

mpv = None





_WRAPPER: str | None = None


def ytdl_wrapper() -> str:
    """Small script mpv runs as "yt-dlp" – it starts this app with --yt-dlp,
    so mpv uses the bundled yt-dlp (in the AppImage as well)."""
    global _WRAPPER
    if _WRAPPER:
        return _WRAPPER
    import os
    import shlex
    import tempfile

    base = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache") / "multichat"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    base.chmod(0o700)
    path = base / "yt-dlp"
    if getattr(sys, "frozen", False):
        cmd = f"exec {shlex.quote(sys.executable)} --yt-dlp \"$@\""
    else:
        src = Path(__file__).resolve().parents[2]  # directory that contains the package
        cmd = (
            f"PYTHONPATH={shlex.quote(str(src))}${{PYTHONPATH:+:$PYTHONPATH}} "
            f"exec {shlex.quote(sys.executable)} -m multichat --yt-dlp \"$@\""
        )
    # written to a private temporary file and moved into place atomically
    fd, tmp = tempfile.mkstemp(dir=base, prefix=".yt-dlp-")
    with os.fdopen(fd, "w") as f:
        f.write(f"#!/bin/sh\n{cmd}\n")
    os.chmod(tmp, 0o700)
    os.replace(tmp, path)
    _WRAPPER = str(path)
    log.debug("yt-dlp wrapper for mpv: %s → %s", path, cmd)
    return _WRAPPER
MPV_ERROR = ""

FAST_SCALING = {
    "scale": "bilinear", "dscale": "bilinear", "cscale": "bilinear",
    "dither": "no", "correct_downscaling": False, "linear_downscaling": False,
    "sigmoid_upscaling": False, "deband": False, "hdr_compute_peak": False,
}


def load_mpv():
    """Loads python-mpv; in the AppImage the bundled libmpv if present."""
    global mpv, MPV_ERROR
    if mpv or MPV_ERROR:
        return mpv
    if getattr(sys, "frozen", False):
        here = Path(sys.executable).resolve().parent
        for cand in (here.parent / "lib" / "libmpv.so.2", here / "_internal" / "libmpv.so.2"):
            if cand.exists():
                orig = ctypes.util.find_library
                ctypes.util.find_library = lambda n, _o=orig, _c=str(cand): _c if n == "mpv" else _o(n)
                break
    try:
        import mpv as _mpv  # type: ignore

        mpv = _mpv
    except (ImportError, OSError) as e:
        MPV_ERROR = str(e)
        log.warning("libmpv could not be loaded: %s", e)
        name = ctypes.util.find_library("mpv")
        if name:  # PyInstaller hides the reason – ask the dynamic linker directly
            try:
                ctypes.CDLL(name)
            except OSError as why:
                why = why.__cause__ or why  # PyInstaller wraps the linker's message
                MPV_ERROR = str(why)
                log.warning("libmpv: %s", why)
    return mpv


class MpvWidget(QOpenGLWidget):
    clicked = pyqtSignal()
    _frame = pyqtSignal()
    _over = pyqtSignal()

    def __init__(self, name: str = "video", ytdl: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(160, 90)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name = name
        mlog = logging.getLogger(f"multichat.mpv.{name}")
        # ffmpeg has one process-wide log callback, so mpv hands its messages to an
        # arbitrary player – log them under their own name instead of a platform's
        flog = logging.getLogger("multichat.mpv.ffmpeg")
        levels = {"fatal": logging.CRITICAL, "error": logging.ERROR, "warn": logging.WARNING, "info": logging.INFO}

        self.last_error = ""

        def mpv_log(level, component, message):
            if "duplicated MOOV" in message:  # harmless with Twitch segments
                return
            msg = message.rstrip()
            if component == "ytdl_hook" and level in ("error", "fatal") and msg:
                if msg.startswith("ERROR:"):  # the actual yt-dlp message
                    short = re.sub(r"^ERROR:\s*(\[[\w:]+\]\s*[\w-]+:\s*)?", "", msg)
                    self.last_error = re.sub(r"\s*\(caused by .*$", "", short)[:160]
                elif not self.last_error:  # only the generic "youtube-dl failed"
                    self.last_error = msg
            lvl = levels.get(level, logging.DEBUG)
            if component == "libmpv_render" and "OpenGL error INVALID_ENUM" in msg:
                lvl = logging.DEBUG  # common with Mesa when creating textures, harmless
            elif any(s in msg for s in _HARMLESS):
                lvl = logging.DEBUG
            (flog if component.startswith("ffmpeg") else mlog).log(lvl, "[%s] %s", component, msg)

        extra = {}
        if ytdl:
            extra = {
                "ytdl": True,
                "script_opts": f"ytdl_hook-ytdl_path={ytdl_wrapper()},ytdl_hook-try_ytdl_first=yes",
            }

        self.player = mpv.MPV(
            log_handler=mpv_log,
            vo="libmpv",
            hwdec=os.environ.get("MULTICHAT_HWDEC", "auto-safe"),
            idle=True,
            keep_open=False,
            osc=False,
            input_default_bindings=False,
            input_vo_keyboard=False,
            terminal=False,
            cache=True,
            demuxer_max_bytes="32MiB",
            demuxer_max_back_bytes="4MiB",  # no seeking back in live streams – default is 50 MiB per tile
            mute=True,
            user_agent=DEFAULT_UA,
            loglevel="warn",
            # Cheap scaling (like mpv's "fast" profile, set one by one so older mpv versions
            # work too). mpv's default high-quality scalers cost ~17 ms per frame here even for
            # small tiles; with three tiles on the UI thread the window stuttered. For video
            # tiles the difference in picture is negligible. MULTICHAT_MPV_HQ=1 keeps mpv's defaults.
            **({} if os.environ.get("MULTICHAT_MPV_HQ") else FAST_SCALING),
            **({"ytdl": False} | extra),
        )
        mlog.debug("libmpv %s", getattr(self.player, "mpv_version", "?"))
        # What quality "Automatic" goes by (see auto_quality.py). mpv reports from its own
        # thread: only append/assign here, the tile reads it on the UI thread.
        self.stalls: deque[tuple[float, bool]] = deque(maxlen=64)  # (time, waiting for data?)
        self.video_height = 0  # height of the picture being decoded
        self.video_aspect = 0.0  # its width / height as shown, 0 = not known (yet)
        self.buffered: deque[tuple[float, float]] = deque(maxlen=256)  # (time, seconds buffered ahead)
        # Whether mpv has nothing loaded (stream ended or failed). Reported by mpv instead of asked:
        # reading the property directly (player.idle_active) waits for mpv's core, and while mpv hangs
        # on a torn stream (e.g. Streamlink restarting for another quality) the whole window froze
        # with it – once until libmpv aborted the app (25 Nov 2026, Twitch 720p → 480p).
        self.idle = True
        self.output = False  # mpv has a video output: freeing the render context would wait for its end
        self._alive = True
        try:
            self.player.observe_property("idle-active", self._on_idle)
            self.player.event_callback("start-file", "end-file")(self._on_file_event)
            self.player.observe_property("paused-for-cache", self._on_stall)
            self.player.observe_property("height", self._on_height)
            self.player.observe_property("video-params/aspect", self._on_aspect)
            self.player.observe_property("demuxer-cache-duration", self._on_buffered)  # see catch_up.py
            self.player.observe_property("vo-configured", self._on_output)
        except Exception as e:  # noqa: BLE001 – without it "Automatic" just stays at its level
            mlog.debug("mpv property observers not available: %s", e)
        self.ctx = None
        self._pending: tuple[str, dict] | None = None
        self._proc = mpv.MpvGlGetProcAddressFn(self._get_proc)
        self._frame.connect(self._on_frame, Qt.ConnectionType.QueuedConnection)
        self._over.connect(self._let_go, Qt.ConnectionType.QueuedConnection)
        self.frameSwapped.connect(self._swapped)
        self.frames = 0  # drawn frames and time spent drawing them (performance log)
        self.paint_ms = 0.0

    def _on_idle(self, _name, value) -> None:
        self.idle = bool(value)

    def _on_file_event(self, event) -> None:
        """A stream that fails at once can be over before mpv reports "idle-active" as no longer
        true – then nothing changed for mpv and no report comes. Its end is always an event of
        its own (reasons: stopped or replaced by us, redirected to another address – not idle)."""
        if event.event_id.value == mpv.MpvEventID.START_FILE:
            self.idle = False  # an end reported just now was the previous stream's
        elif event.data.reason in (mpv.MpvEventEndFile.EOF, mpv.MpvEventEndFile.ERROR):
            self.idle = True

    def _on_stall(self, _name, value) -> None:
        self.stalls.append((time.monotonic(), bool(value)))

    def _on_buffered(self, _name, value) -> None:
        if isinstance(value, (int, float)):
            self.buffered.append((time.monotonic(), float(value)))

    def set_speed(self, speed: float) -> None:
        try:  # async like every call into the player: it may be busy stopping
            self.player.command_async("set", "speed", f"{speed:.2f}")
        except Exception:  # noqa: BLE001, S110 – best-effort cleanup, a failure changes nothing
            pass

    def _on_height(self, _name, value) -> None:
        self.video_height = int(value) if isinstance(value, (int, float)) and value > 0 else 0

    def _on_aspect(self, _name, value) -> None:
        self.video_aspect = float(value) if isinstance(value, (int, float)) and value > 0 else 0.0

    def play(self, url: str, **opts) -> None:
        """Load only once the render context exists – otherwise mpv plays audio only.
        opts: mpv options for this stream only, e.g. {"user-agent": …, "audio-file": …}."""
        self.last_error = ""
        self.stalls.clear()
        self.buffered.clear()
        self.video_height = 0
        self.idle = False  # loading; mpv reports idle again if the stream ends or fails to open
        self.set_speed(1.0)  # a speed set while catching up stays with the player otherwise
        if self.ctx is None:
            self._pending = (url, opts)
        else:
            self._load(url, opts)

    def _load(self, url: str, opts: dict) -> None:
        """loadfile without waiting: a synchronous call waits until mpv has torn down the
        previous stream (~0.2-0.4 s on the UI thread). The options travel with the command
        (per-file options), so there is nothing to set beforehand that could wait as well."""
        parts = []
        for key, value in opts.items():
            value = ",".join(value) if isinstance(value, (list, tuple)) else str(value)
            parts.append(f"{key}=%{len(value.encode())}%{value}")  # %n% quoting: commas etc. stay literal
        args = ["loadfile", url, "replace"]
        if getattr(self.player, "mpv_version_tuple", (0, 0, 0)) >= (0, 38, 0):
            args.append("-1")  # since mpv 0.38 an index comes before the options
        if parts:
            args.append(",".join(parts))
        self.player.command_async(*args)

    @staticmethod
    def _get_proc(_ctx, name):
        glctx = QOpenGLContext.currentContext()
        if glctx is None:
            return 0
        try:
            return int(glctx.getProcAddress(QByteArray(name)))
        except Exception:  # noqa: BLE001
            return 0

    def initializeGL(self) -> None:
        t0 = time.perf_counter()
        self._free_ctx()
        self.ctx = mpv.MpvRenderContext(self.player, "opengl", opengl_init_params={"get_proc_address": self._proc})
        self.ctx.update_cb = self._frame_ready  # called from the mpv thread → queued
        self.context().aboutToBeDestroyed.connect(self._free_ctx)
        log.debug("Video %s: render context created in %.0f ms", self.name, (time.perf_counter() - t0) * 1000)
        if self._pending:
            url, opts = self._pending
            self._pending = None
            self._load(url, opts)

    def _frame_ready(self) -> None:
        """mpv thread: a new frame. Ignored once the widget is being shut down (mpv may still
        call back while the Qt object is already gone – that crashed the app)."""
        if self._alive:
            try:
                self._frame.emit()
            except RuntimeError:  # wrapped C++ object deleted
                self._alive = False

    def _on_output(self, _name, value) -> None:
        """mpv thread: False once mpv has taken down its video output – stopped, ended or failed, but
        not when a stream is replaced. ("idle-active" can be reported just before that: too early.)"""
        self.output = bool(value)
        if not value and self._alive:
            try:
                self._over.emit()
            except RuntimeError:  # wrapped C++ object deleted
                self._alive = False

    def _let_go(self) -> None:
        """mpv's renderer keeps the last picture and its textures until it draws again, and with NVDEC
        that picture keeps the whole decoder. A stopped tile shows its message instead of the video and
        is never drawn: once by hand, so that it doesn't hold graphics memory until the app ends."""
        if self.ctx:
            self.makeCurrent()
            self._render()  # black; not paintGL(), which counts the frames of the video
            self.doneCurrent()

    def _free_ctx(self) -> None:
        if self.ctx:
            # The frame callback stays set until free() returns (mpv has ended its video output by then,
            # nobody calls it any more). Setting update_cb to None first crashed the app now and then:
            # python-mpv frees the old callback before it tells mpv, whose thread may just be calling it.
            self.makeCurrent()
            self.ctx.free()
            self.ctx = None
            self.doneCurrent()

    def _on_frame(self) -> None:
        """mpv has a new frame. Not drawn while the window is minimised – mpv then simply drops
        frames, and the next one is drawn when the window is back."""
        if self.isVisible() and not self.window().isMinimized():
            self.update()

    def _swapped(self) -> None:
        """Tells mpv when a frame actually reached the screen (for its frame timing)."""
        if self.ctx:
            try:
                self.ctx.report_swap()
            except Exception:  # noqa: BLE001, S110 – timing info only
                pass

    def paintGL(self) -> None:
        self.frames += 1
        t0 = time.perf_counter()
        try:
            self._render()
        finally:
            self.paint_ms += (time.perf_counter() - t0) * 1000

    def _render(self) -> None:
        if self.ctx:
            r = self.devicePixelRatioF()
            self.ctx.render(
                flip_y=True,
                opengl_fbo={"w": int(self.width() * r), "h": int(self.height() * r), "fbo": self.defaultFramebufferObject()},
                # By default libmpv waits inside render() until the frame's display time. All tiles
                # are drawn on the UI thread, so with three videos the window spent most of its
                # time waiting there (25-33 ms per frame: stuttering mouse, ~15 fps). Qt's
                # compositor already paces the frames.
                block_for_target_time=False,
            )

    def mousePressEvent(self, event) -> None:
        self.clicked.emit()

    def shutdown(self) -> None:
        """Frees the render context (needs this thread's GL context), then lets mpv shut down in
        the background – terminate() waits for mpv and blocked the window for ~0.5 s per tile."""
        self._alive = False
        self._pending = None
        self._free_ctx()
        player = self.player
        threading.Thread(target=player.terminate, name="mpv-terminate", daemon=True).start()

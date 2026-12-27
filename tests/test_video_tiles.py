# SPDX-License-Identifier: GPL-3.0-or-later
"""Video tiles: starting, stopping and reloading. The player is a stand-in that notes what it
is told (test_mpv_* at the end use the real libmpv); no stream lookup, no network."""
import asyncio
import os
import time
from collections import deque

import pytest
from PyQt6 import sip
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget

from multichat.video import player, streams, tiles


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakePlayer:
    def __init__(self):
        self.commands = []

    def command_async(self, *args):
        self.commands.append(args)


class FakeVideo(QWidget):
    clicked = pyqtSignal()

    def __init__(self, name="video", ytdl=False):
        super().__init__()
        self.setMinimumSize(160, 90)  # like MpvWidget
        self.player = FakePlayer()
        self.idle, self.last_error, self._pending = True, "", None
        self.video_height, self.video_aspect = 0, 0.0
        self.stalls, self.buffered = deque(), deque()

    def play(self, url, **opts):
        self.idle = False
        self.player.commands.append(("loadfile", url))

    def set_speed(self, speed):
        pass

    def shutdown(self):
        pass


@pytest.fixture
def make_panel(app, monkeypatch):
    """make_panel(config, size) → a shown panel; panel.lookups: (channel, quality) of each stream
    lookup, panel.answer: what the lookup finds (a Stream or an exception)."""
    monkeypatch.setattr(tiles, "MpvWidget", FakeVideo)
    monkeypatch.setattr(tiles, "load_mpv", lambda: True)
    made = []

    def make(config=None, size=(700, 700)):
        lookups = []

        def resolve(_platform, value, quality, _low_latency=False):
            lookups.append((value, quality))
            if isinstance(panel.answer, Exception):
                raise panel.answer
            return panel.answer

        monkeypatch.setattr(tiles, "resolve", resolve)
        panel = tiles.VideoPanel(lambda coro, then: then(asyncio.run(coro)), config or {}, tiles.AudioHub())
        panel.answer, panel.lookups = streams.Stream("https://example.invalid/v", "title"), lookups
        panel.resize(*size)
        panel.show()
        made.append(panel)
        return panel

    yield make
    for panel in made:
        panel.shutdown()
        panel.close()


KICK = ("kick:a", "kick", "a")


@pytest.mark.parametrize("failure", [RuntimeError("Kick playlist HTTP 403"), streams.Offline("offline")])
def test_failed_reload_silences_the_old_stream(make_panel, failure):
    """The message page covers the picture – the stream behind it must not be heard any more."""
    panel = make_panel()
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    assert tile.state == "playing" and ("stop",) not in tile.video.player.commands
    panel.answer = failure
    tile.start()
    assert tile.state == "offline" and tile.stack.currentWidget() is tile.message
    assert tile.video.player.commands[-1] == ("stop",)
    assert tile.retry.isActive()
    panel.answer = streams.Stream("https://example.invalid/again")
    tile.start()
    assert tile.state == "playing" and tile.video.player.commands[-1] == ("loadfile", "https://example.invalid/again")




def test_automatic_goes_by_the_picture_not_the_tile(make_panel):
    """Narrow, high tile: the picture is limited by the width – no climbing to "Source" for it."""
    panel = make_panel({"quality": {"kick:a": "auto"}}, (440, 860))
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    area = tile.stack.contentsRect()
    assert area.height() > 700 and 400 < area.width() <= 440
    ratio = tile.devicePixelRatioF()
    assert tile._tile_pixels() == round(area.width() * 9 / 16 * ratio)  # not reported yet: 16:9
    tile.video.video_aspect = 4 / 3
    assert tile._tile_pixels() == round(area.width() * 3 / 4 * ratio)
    tile.video.video_aspect = 9 / 16  # upright picture: here the height is the limit
    assert tile._tile_pixels() == round(min(area.height(), area.width() * 16 / 9) * ratio)
    tile.hide()
    assert tile._tile_pixels() == 0


@pytest.mark.parametrize("size, entries, level", [
    ((330, 260), [KICK], "360p"),
    ((440, 860), [KICK], "360p"),  # high, but the picture in it is 247 pixels high
    ((760, 500), [KICK], "480p"),
    ((1400, 900), [KICK], "720p"),
    ((760, 800), [KICK, ("twitch:t", "twitch", "t"), ("youtube:y", "youtube", "y")], "360p"),  # three share the column
])
def test_first_start_level_fits_the_tile(make_panel, size, entries, level):
    panel = make_panel({"quality": {key: "auto" for key, _p, _c in entries}}, size)
    if panel.devicePixelRatioF() != 1:
        pytest.skip("sizes are for a scale of 100 %")
    panel.set_entries(entries)
    assert panel.lookups == [(channel, level) for _key, _platform, channel in entries]
    assert {t.auto.level for t in panel.tiles.values()} == {level}


def test_next_channel_does_not_start_with_the_last_ones_aspect(make_panel):
    panel = make_panel({"quality": {"kick:a": "auto", "kick:b": "auto"}}, (440, 860))
    panel.set_entries([KICK])
    panel.tiles["kick:a"].video.video_aspect = 9 / 16  # an upright stream
    panel.forget({"kick:b"})
    panel.set_entries([("kick:b", "kick", "b")])
    assert panel.lookups[-1] == ("b", "360p")


def test_video_stopped_by_the_user_stays_stopped(make_panel):
    """Every tab switch, connect or disconnect passes through set_entries."""
    panel = make_panel()
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    tile.stop_btn.click()
    assert tile.state == "idle" and len(panel.lookups) == 1
    panel.set_entries([KICK])  # another channel connected
    panel.set_entries([KICK], shown=False)  # other tab …
    panel.set_entries([KICK])  # … and back
    panel.set_entries([])  # disconnected …
    panel.stop_hidden(set())
    panel.set_entries([KICK])  # … and connected again
    tile.qbox.setCurrentIndex(tile.qbox.findData("720p"))
    assert tile.state == "idle" and len(panel.lookups) == 1
    tile.stop_btn.click()  # ▶
    assert tile.state == "playing" and panel.lookups[1:] == [("a", "720p")]


def test_video_stopped_by_the_app_starts_again(make_panel):
    panel = make_panel()
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    tile.stop_btn.click()
    tile.stop_btn.click()  # started again: the user's stop is over
    panel.set_entries([], shown=False)
    tile.idle_stop.timeout.emit()  # hidden for HIDDEN_STOP seconds
    assert tile.state == "idle"
    panel.set_entries([KICK])
    assert tile.state == "playing" and len(panel.lookups) == 3


def test_another_channel_starts_after_the_user_stopped_the_last_one(make_panel):
    panel = make_panel()
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    tile.stop_btn.click()
    panel.forget({"kick:b"})  # the channel row was edited; the tile is reused
    panel.set_entries([("kick:b", "kick", "b")])
    assert panel.tiles["kick:b"] is tile and tile.state == "playing" and panel.lookups[-1][0] == "b"


def test_low_resources_switches_automatic_off(make_panel):
    """Another level would fetch the same 360p again – a reload for nothing on a weak line."""
    panel = make_panel({"quality": {"kick:a": "auto"}, "low_resources": True}, (1400, 900))
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]

    def stall_twice():
        now = time.monotonic()
        tile.auto._since = now - 60
        tile.video.stalls.extend([(now - 10, True), (now - 9, False), (now - 5, True), (now - 4, False)])
        tile._auto_check()

    stall_twice()
    assert panel.lookups == [("a", "360p")] and tile.auto.level == "720p"
    tile.set_low_resources(False)  # opened again at the level it had, and "Automatic" works on
    stall_twice()
    assert panel.lookups == [("a", "360p"), ("a", "720p"), ("a", "480p")]


def waits_for(tile, seconds):
    """mpv has been waiting for data for that long; both timers of the tile have looked at it."""
    tile._stall_from = None
    tile.video.stalls.append((time.monotonic() - seconds, True))
    tile._auto_check()
    tile._check()


def test_a_live_video_without_new_data_is_loaded_again(make_panel):
    panel = make_panel()  # fixed quality: "Automatic" would step down after a few seconds
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    waits_for(tile, 40)
    assert len(panel.lookups) == 1  # may still recover
    waits_for(tile, 46)
    assert len(panel.lookups) == 2 and tile.state == "playing"
    waits_for(tile, 80)  # didn't help: longer from now on
    assert len(panel.lookups) == 2
    waits_for(tile, 91)
    assert len(panel.lookups) == 3
    for _ in range(9):
        waits_for(tile, 10_000)
    assert tile._stuck_after == tiles.STUCK_AFTER_MAX  # no longer than this
    count = len(panel.lookups)
    again = time.monotonic() - tiles.STUCK_OVER - 1
    tile.video.video_height = 480
    tile.video.stalls.extend([(again - 1, True), (again, False)])  # it plays again, for two minutes now
    tile._auto_check()
    tile._check()
    waits_for(tile, 46)
    assert len(panel.lookups) == count + 1


def test_a_live_video_that_never_gets_data_is_loaded_again(make_panel):
    """The segments don't come from the start on: mpv reports no waiting then, only silence."""
    panel = make_panel()
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    tile._smooth_from -= 46  # loaded 46 seconds ago
    tile.video._pending = ("https://example.invalid/v", {})  # not even loaded: the tile isn't on screen
    tile._auto_check()
    tile._check()
    assert len(panel.lookups) == 1
    tile.video._pending = None
    tile._smooth_from -= 46
    tile.video.buffered.append((time.monotonic(), 3.0))  # data is there
    tile._auto_check()
    tile._check()
    assert len(panel.lookups) == 1
    tile._got_data = False
    tile._auto_check()
    tile._check()
    assert len(panel.lookups) == 2


def test_an_ad_break_is_not_missing_data(make_panel):
    panel = make_panel()
    panel.answer.ads = streams.AdWatch(None)
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    tile._ads.until = time.time() + 60
    waits_for(tile, 100)
    assert len(panel.lookups) == 1
    tile._ads.until = 0  # just over: the gap it left still has to be filled
    tile._check()
    assert len(panel.lookups) == 1
    tile._ad_seen -= 46
    tile._check()
    assert len(panel.lookups) == 2


@pytest.fixture
def mpv_widget(app):
    if not player.load_mpv():
        if os.environ.get("MULTICHAT_REQUIRE_MPV") == "1":
            pytest.fail("libmpv is required in this test environment")
        pytest.skip("libmpv unavailable")
    widget = player.MpvWidget()
    yield widget
    widget.shutdown()
    sip.delete(widget)  # left to the garbage collector it took the OpenGL context from a widget just drawing


def wait_until(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.01)
    return condition()


def test_mpv_reports_a_stream_that_failed_at_once(mpv_widget):
    """mpv sometimes never reports "idle-active" when a stream is over at once (about 3 of 100
    tries) – the tile then stayed "live" without a picture. Here that report never comes."""
    widget = mpv_widget
    widget.player.unobserve_property("idle-active", widget._on_idle)
    widget.play("/does/not/exist.mp4")
    assert not widget.idle
    widget._load("/does/not/exist.mp4", {})  # play() itself waits for the window's OpenGL context
    assert wait_until(lambda: widget.idle)

    read, write = os.pipe()  # a pipe without data, still open: loading
    widget._load(f"fdclose://{read}", {})
    assert wait_until(lambda: not widget.idle)
    widget._load("/does/not/exist.mp4", {})  # replaced: only the end of the new one counts
    os.close(write)
    assert wait_until(lambda: widget.idle)


@pytest.fixture
def playing(mpv_widget, app, monkeypatch):
    """playing(seconds) → the real player with a picture on screen, and a list that notes for each
    drawing whether mpv still had a video output."""
    drawn, render = [], player.MpvWidget._render

    def noted(self):
        if self is mpv_widget and self.ctx:
            drawn.append(bool(self.player.vo_configured))
        render(self)

    monkeypatch.setattr(player.MpvWidget, "_render", noted)

    def play(seconds):
        mpv_widget.resize(320, 180)
        mpv_widget.show()
        mpv_widget.play(f"av://lavfi:testsrc=s=64x36:r=25:d={seconds}")
        if not wait_until(lambda: app.processEvents() or mpv_widget.ctx):
            if app.platformName() == "offscreen":
                pytest.skip("no OpenGL on this platform")
            pytest.fail("no OpenGL context")
        assert wait_until(lambda: app.processEvents() or any(drawn))
        return mpv_widget, drawn

    return play


@pytest.mark.parametrize("ends", ["stopped", "by itself"])
def test_mpv_lets_go_of_the_last_picture_of_a_hidden_video(playing, app, ends):
    """mpv frees the picture, its textures and the decoder behind it only when it draws again –
    a stopped tile isn't drawn: it kept its graphics memory until the app was closed."""
    widget, drawn = playing(60 if ends == "stopped" else 1)
    widget.hide()  # the tile shows its message instead
    app.processEvents()
    drawn.clear()
    frames = widget.frames
    if ends == "stopped":
        widget.player.command_async("stop")
    assert wait_until(lambda: app.processEvents() or drawn)
    assert drawn == [False]  # once, and not before mpv's output is gone: that would free nothing
    assert widget.frames == frames  # not a frame of the video
    widget.play("av://lavfi:testsrc=s=64x36:r=25:d=60")
    widget.show()
    assert wait_until(lambda: app.processEvents() or drawn[-1])


def test_mpv_is_not_drawn_without_a_picture_or_after_its_end(playing, app):
    widget = player.MpvWidget()  # never shown: no OpenGL context
    widget._let_go()
    widget.shutdown()
    sip.delete(widget)
    widget, drawn = playing(60)
    widget.player.command_async("stop")
    widget.shutdown()
    drawn.clear()
    end = time.monotonic() + 0.5
    wait_until(lambda: app.processEvents() or time.monotonic() > end)
    assert not drawn


def test_mpv_may_report_a_frame_while_the_player_is_shut_down(playing, monkeypatch):
    """The callback mpv's thread calls must exist until the render context is gone (the app crashed)."""
    widget, _drawn = playing(60)
    ctx, callback, kept = widget.ctx, widget.ctx._update_fn_wrapper, []
    free = ctx.free
    monkeypatch.setattr(type(ctx), "free", lambda self: (kept.append(self._update_fn_wrapper is callback), free()))
    widget._free_ctx()
    assert kept == [True] and widget.ctx is None


@pytest.mark.parametrize(("failure", "seconds", "text"), [
    (streams.Offline("offline"), tiles.OFFLINE_RETRY, "offline"),
    (RuntimeError("Kick playlist HTTP 403"), tiles.ERROR_RETRY, "Kick playlist HTTP 403"),
])
def test_a_failed_lookup_is_tried_again(make_panel, failure, seconds, text):
    panel = make_panel()
    panel.answer = failure
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    assert tile.retry.isActive() and tile.retry.interval() == seconds * 1000
    assert text in tile.message.text() and "next attempt at" in tile.message.text()
    panel.set_entries([KICK])  # a tab switch right after: the timer does it
    assert len(panel.lookups) == 1
    tile.retry.timeout.emit()
    assert len(panel.lookups) == 2 and tile.state == "offline"
    panel.answer = streams.Stream("https://example.invalid/back")
    tile.retry.timeout.emit()
    assert tile.state == "playing" and tile.stack.currentWidget() is tile.video and not tile.retry.isActive()


def test_an_offline_tile_shown_again_later_looks_at_once(make_panel):
    panel = make_panel()
    panel.answer = streams.Offline("offline")
    panel.set_entries([KICK])
    panel.tiles["kick:a"]._started -= tiles.RECHECK_AFTER + 1
    panel.set_entries([KICK])
    assert len(panel.lookups) == 2


@pytest.mark.parametrize(("error", "seconds", "state", "text"), [
    ("", tiles.ENDED_RETRY, "ended", "Stream ended"),
    ("Sign in to confirm you're not a bot", tiles.ERROR_RETRY, "offline", "Sign in to confirm"),
])
def test_a_video_that_stops_playing_is_looked_up_again(make_panel, error, seconds, state, text):
    """mpv has nothing loaded any more: the stream is over, or yt-dlp (inside mpv) failed."""
    panel = make_panel()
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    tile.video.idle, tile.video.last_error = True, error
    tile._check()
    assert tile.state == state and text in tile.message.text() and tile.stack.currentWidget() is tile.message
    assert tile.retry.isActive() and tile.retry.interval() == seconds * 1000 and not tile.watch.isActive()
    tile.retry.timeout.emit()
    assert tile.state == "playing" and len(panel.lookups) == 2


def test_a_video_not_loaded_yet_has_not_ended(make_panel):
    panel = make_panel()
    panel.set_entries([KICK])
    tile = panel.tiles["kick:a"]
    tile.video.idle, tile.video._pending = True, ("https://example.invalid/v", {})  # waits for its OpenGL context
    tile._check()
    assert tile.state == "playing" and not tile.retry.isActive()


def test_without_libmpv_the_panel_says_what_to_install(app, monkeypatch):
    from PyQt6.QtWidgets import QLabel

    monkeypatch.setattr(tiles, "load_mpv", lambda: None)
    panel = tiles.VideoPanel(lambda *_a, **_k: pytest.fail("no lookup without a player"), {}, tiles.AudioHub())
    panel.set_entries([KICK])
    assert not panel.tiles
    assert "Videos need libmpv" in panel.findChild(QLabel).text()

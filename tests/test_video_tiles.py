# SPDX-License-Identifier: GPL-3.0-or-later
"""Video tiles: starting, stopping and reloading. The player is a stand-in that notes what it
is told (test_mpv_* at the end use the real libmpv); no stream lookup, no network."""
import asyncio
from collections import deque

import pytest
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget

from multichat.video import streams, tiles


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

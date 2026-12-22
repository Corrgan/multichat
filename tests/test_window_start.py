# SPDX-License-Identifier: GPL-3.0-or-later
"""Starting the main window with saved settings, and saving them when that fails."""
import asyncio
import functools
import json
import sys

import pytest
from test_gui import app  # reusable offline application fixture  # noqa: F401

from multichat.chat.chat_log import ChatLog
from multichat.chat.models import ChatMessage
from multichat.core import config
from multichat.platforms import all_platforms
from multichat.ui import main_window


@pytest.fixture
def slot_errors(monkeypatch):
    """Exceptions in Qt slots: collected, so the test fails instead of PyQt aborting the process."""
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda _type, value, _tb: errors.append(value))
    yield errors
    assert errors == []


@pytest.fixture
def start(app, monkeypatch, slot_errors):
    """start() opens a MainWindow from the settings file, as a program start does."""
    async def idle(value, emit, status, emotes=None):
        await asyncio.sleep(3600)

    for platform in all_platforms():
        monkeypatch.setattr(platform.runtime(), "run_chat", idle)
    monkeypatch.setattr(all_platforms()[0].runtime(), "run_account_events", lambda *_a: asyncio.sleep(3600))
    windows = []

    def _start():
        windows.append(main_window.MainWindow(config.load_config()))
        return windows[-1]

    config.CONFIG.unlink(missing_ok=True)
    yield _start
    for w in windows:
        w.close()
    config.CONFIG.unlink(missing_ok=True)


def _saved_settings(**changes) -> str:
    """Writes a settings file that differs from the defaults in what a start has to restore."""
    cfg = config.load_config()
    cfg["groups"] = [{"id": i, "name": i, "channels": [], "side": True, "quiet": False} for i in ("one", "two")]
    config.organize(cfg)
    cfg["extra_emotes"] = False
    cfg["active_group"], cfg["side_by_side"], cfg["sidebar"] = 1, True, False
    cfg["show"]["kick"] = False
    cfg["video"]["low_latency"] = False
    cfg["video"].update(changes.pop("video", {}))
    cfg.update(changes)
    config.save_config(cfg)
    return config.CONFIG.read_text(encoding="utf-8")


@pytest.mark.parametrize(("low", "chat_log"), [(False, False), (True, False), (False, True), (True, True)])
def test_start_restores_the_saved_settings_without_rewriting_them(start, low, chat_log):
    before = _saved_settings(chat_log=chat_log, video={"low_resources": low})
    w = start()
    assert config.CONFIG.read_text(encoding="utf-8") == before  # nothing is saved while starting
    assert w.video_action.isChecked() and w.side_action.isChecked() and w.side_by_side
    assert w.tabs.currentIndex() == 1
    assert not w.sidebar_action.isChecked() and not w.filters["kick"].isChecked()
    assert w.low_action.isChecked() == low and w.chatlog_action.isChecked() == chat_log
    assert not w.latency_action.isChecked()
    w.close()
    assert json.loads(config.CONFIG.read_text(encoding="utf-8")) == json.loads(before)


def test_saved_chat_log_writes_after_a_start(start, tmp_path, monkeypatch):
    monkeypatch.setattr(main_window, "ChatLog", functools.partial(ChatLog, tmp_path))
    _saved_settings(chat_log=True)
    w = start()
    w.add_message(ChatMessage("twitch", "chan", "Alice", "after the restart"))
    w._flush_messages()
    assert "after the restart" in "".join(f.read_text(encoding="utf-8") for f in tmp_path.glob("*.jsonl"))

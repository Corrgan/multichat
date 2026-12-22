# SPDX-License-Identifier: GPL-3.0-or-later
"""Closing: the window goes at once, the process soon after, and nothing is lost."""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from test_gui import app, window  # reusable offline application fixtures  # noqa: F401

from multichat.core import config

ROOT = Path(__file__).resolve().parents[1]


def test_window_is_gone_before_the_slow_part_of_closing(window, app, monkeypatch):
    w = window
    w.show()
    app.processEvents()
    seen, shutdown = [], w.view.shutdown

    def recorded():  # like the video tiles' shutdown right after it
        seen.append((w.isVisible(), json.loads(config.CONFIG.read_text(encoding="utf-8"))["quiet_rate"]))
        shutdown()

    monkeypatch.setattr(w.view, "shutdown", recorded)
    w.config["quiet_rate"] = 77
    assert w.isVisible()
    w.close()
    assert seen == [(False, 77)]  # hidden, and the settings are on the disk already


def _run_app(tmp_path, when_open: str) -> subprocess.CompletedProcess:
    """A whole program run (app.main) in a process of its own; when_open runs in the open window."""
    script = tmp_path / "run.py"
    script.write_text(textwrap.dedent("""
        import asyncio, sys, threading
        sys.path.insert(0, {root!r})
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication
        from multichat import app
        from multichat.chat.models import ChatMessage
        from multichat.ui import main_window

        async def idle(*_a, **_k):
            await asyncio.sleep(3600)

        for platform in main_window.all_platforms():
            platform.runtime().run_chat = platform.runtime().run_account_events = idle
        app.FirstFrame = lambda *_a: None  # nothing but what the test starts is running

        class Window(main_window.MainWindow):
            def show(self):
                super().show()
                QApplication.instance().destroyed.connect(lambda: print("QApplication destroyed", flush=True))
                QTimer.singleShot(0, lambda: when_open(self))

        def when_open(win):
        {when_open}

        main_window.MainWindow = Window
        sys.argv = ["multichat"]
        app.main()
    """).format(root=str(ROOT), when_open=textwrap.indent(textwrap.dedent(when_open), " " * 12)), encoding="utf-8")
    env = {**os.environ, "MULTICHAT_ALLOW_MULTIPLE": "1",
           **{f"XDG_{n}_HOME": str(tmp_path / n.lower()) for n in ("CONFIG", "STATE", "CACHE", "DATA")}}
    return subprocess.run([sys.executable, str(script)], env=env, capture_output=True, text=True, timeout=60, check=False)


def test_process_ends_while_a_lookup_and_a_translation_hang(tmp_path):
    """Both threads never finish: waiting for them would run into the timeout."""
    res = _run_app(tmp_path, """
        never, running = threading.Event(), [threading.Event(), threading.Event()]
        def hang(started, *_a):
            started.set()
            never.wait()
        win.run(asyncio.to_thread(hang, running[0]))
        win.translations.offline.translate = lambda *_a: hang(running[1])
        win.run(win.translations._fetch_offline(["hallo"], "en", "de"))
        for started in running:
            started.wait(20)
        win.config["quiet_rate"] = 77
        win.mod.notes.set_note(ChatMessage("kick", "c", "Bob", "hi", user_id="7"), "watch")
        win.accounts["twitch"].store.update("twitch", access_token="new", refresh_token="new")
        win.close()
    """)
    assert res.returncode == 0, res.stderr[-3000:]
    assert "Ending without waiting for" in res.stderr
    assert "QApplication destroyed" in res.stdout  # hands the clipboard over, as at a normal end
    folder = tmp_path / "config" / "multichat"
    assert json.loads((folder / "config.json").read_text())["quiet_rate"] == 77
    assert json.loads((folder / "modnotes.json").read_text())["kick:7"]["note"] == "watch"
    assert json.loads((folder / "tokens.json").read_text())["twitch"]["refresh_token"] == "new"


def test_process_waits_for_a_thread_that_must_finish(tmp_path):
    """Reading a browser's login leaves a copy of its cookies behind when it is cut off."""
    res = _run_app(tmp_path, """
        import time
        closed, started = threading.Event(), threading.Event()
        def take_over(platform, browser):
            started.set()
            closed.wait(20)
            time.sleep(1)  # longer than leave() waits for a lookup
            print("copy removed", flush=True)
            return "me"
        win.web.take_over = take_over
        from multichat.ui.vote import WebVoteDialog
        win._dialog = WebVoteDialog(win, win.web, True)
        win._dialog.take_over("twitch")
        started.wait(20)
        win.close()
        closed.set()
    """)
    assert res.returncode == 0, res.stderr[-3000:]
    assert "copy removed" in res.stdout


def test_an_ordinary_end_is_an_ordinary_end(tmp_path):
    res = _run_app(tmp_path, "win.close()")
    assert res.returncode == 0, res.stderr[-3000:]
    assert "Ending without waiting" not in res.stderr and "QApplication destroyed" in res.stdout

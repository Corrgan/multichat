# SPDX-License-Identifier: GPL-3.0-or-later
"""Ctrl+C and SIGTERM close the window properly: the settings are saved and the process ends by itself.
The real main() runs in its own process with its own directories; it has no network (see GUARD)."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

GUARD = """
import socket, sys
def refuse(*a, **k): raise OSError("no network in tests")
socket.getaddrinfo = refuse
connect = socket.socket.connect
socket.socket.connect = lambda s, a: connect(s, a) if s.family == getattr(socket, "AF_UNIX", None) or a[0] == "127.0.0.1" else refuse()
from PyQt6.QtCore import QTimer
from PyQt6.QtNetwork import QNetworkProxy
from multichat import app
from multichat.ui import main_window
QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.ProxyType.HttpProxy, "127.0.0.1", 9))
def ready(win):
    win.config["highlight_words"] = ["saved-by-signal"]  # only in memory so far
    if "dialog" in sys.argv:
        from PyQt6.QtWidgets import QDialog
        QTimer.singleShot(0, lambda: QDialog(win).exec())
    QTimer.singleShot(200, lambda: print("ready", flush=True))
start = app.close_on_signals if hasattr(app, "close_on_signals") else None
def hooked(win):
    start(win)
    ready(win)
if start:
    app.close_on_signals = hooked
else:  # without the feature: still get to the point where the signal arrives
    show = main_window.MainWindow.show
    main_window.MainWindow.show = lambda win: (show(win), ready(win))
sys.argv = ["multichat", *sys.argv[1:]]
app.main()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("number, mode", [(signal.SIGINT, ""), (signal.SIGTERM, ""), (signal.SIGTERM, "dialog"),
                                          (signal.SIGTERM, "twice")])
def test_signal_saves_and_ends(tmp_path, number, mode):
    config = tmp_path / "config" / "multichat" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"extra_emotes": False, "video": {"enabled": False}, "check_updates": False}))
    env = {**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config"), "XDG_STATE_HOME": str(tmp_path / "state"),
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "MULTICHAT_ALLOW_MULTIPLE": "1", "MULTICHAT_SECRETS": "file",
           "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    child = subprocess.Popen([sys.executable, "-c", GUARD, mode], env=env, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert child.stdout.readline() == "ready\n", child.communicate(timeout=10)[1][-2000:]
        time.sleep(0.3)  # Qt is waiting for events now
        child.send_signal(number)
        if mode == "twice":  # like timeout(1), which signals the process and its group
            child.send_signal(number)
        _out, err = child.communicate(timeout=20)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert child.returncode == 0, err[-2000:]
    assert json.loads(config.read_text())["highlight_words"] == ["saved-by-signal"]

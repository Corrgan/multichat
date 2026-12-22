# SPDX-License-Identifier: GPL-3.0-or-later
"""No two folders with the same name."""
from PyQt6.QtWidgets import QDialog, QInputDialog
from test_gui import app, window  # noqa: F401 – fixtures

from multichat.ui import window_follows


def _names(w):
    return [w.folder_title(f) for f in w.folders]


def _answer(monkeypatch, text):
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (text, True))


def _own_folders(w):
    w.folders[:] = [{"id": "default", "name": ""}]
    for g in w.catalog:
        g["folder"] = "default"
    w.folders.append({"id": "games", "name": "Games"})
    w.sidebar_changed()


def test_new_and_renamed_folders(window, monkeypatch):
    w = window
    _own_folders(w)
    for taken in ("Games", " games ", "Groups"):  # "Groups": what the unnamed folder is shown as
        _answer(monkeypatch, taken)
        w.new_folder()
        assert _names(w) == ["Groups", "Games"]
        assert "already exists" in w.statusBar().currentMessage()
    _answer(monkeypatch, "Music")
    w.new_folder()
    _answer(monkeypatch, "GAMES")
    w.rename_folder(w.folders[-1]["id"])
    assert _names(w) == ["Groups", "Games", "Music"]
    _answer(monkeypatch, "GAMES")
    w.rename_folder("games")  # its own name, other case
    assert _names(w) == ["Groups", "GAMES", "Music"]


def test_import_into_a_new_folder_that_exists(window, monkeypatch):
    w = window
    _own_folders(w)
    group = {"id": "new1", "name": "x", "channels": [], "side": True, "quiet": False, "open": False, "watch": False}

    class Dialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, *_a):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def target(self):
            return "default", "games"

        def groups(self, folder_id):
            return [{**group, "folder": folder_id}]

    monkeypatch.setattr(window_follows, "FollowsDialog", Dialog)
    w._follows_ready(object())
    assert _names(w) == ["Groups", "Games"]
    assert next(g for g in w.catalog if g["id"] == "new1")["folder"] == "games"

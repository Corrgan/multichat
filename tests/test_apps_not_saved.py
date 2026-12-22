# SPDX-License-Identifier: GPL-3.0-or-later
"""Developer apps that could not be saved are reported, not lost without a word."""
import pytest
from PyQt6.QtWidgets import QDialog
from test_gui import app, window  # noqa: F401 – fixtures

from multichat.ui import main_window

ENTERED = {"twitch": {"client_id": "id", "client_secret": "secret"}}


@pytest.mark.parametrize("strict", [False, True], ids=["file refused", "keyring refused"])
def test_failed_save_is_shown(window, monkeypatch, strict):
    class Dialog:
        def __init__(self, *_a):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def values(self):
            return ENTERED

    class Refusing:
        name = "test store"

        def save(self, *_a):
            raise OSError("disk full")

    backend = Refusing()
    backend.strict = strict
    monkeypatch.setattr(main_window, "AppsDialog", Dialog)
    apps = window.apps
    monkeypatch.setattr(apps, "backend", backend)
    monkeypatch.setattr(apps, "thread", None)
    monkeypatch.setattr(apps, "files", backend if not strict else None)
    window.edit_apps()
    assert window.statusBar().currentMessage() == "Could not save the developer apps"


def test_saved_apps_say_nothing(window, monkeypatch):
    class Dialog:
        def __init__(self, *_a):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def values(self):
            return ENTERED

    monkeypatch.setattr(main_window, "AppsDialog", Dialog)
    window.statusBar().clearMessage()
    window.edit_apps()
    window.apps.saved().result(5)
    assert window.statusBar().currentMessage() == ""
    window.apps.replace_all({})

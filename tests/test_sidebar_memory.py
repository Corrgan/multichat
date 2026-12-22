# SPDX-License-Identifier: GPL-3.0-or-later
"""Closed folders and the sidebar's width are remembered across starts."""
import json

import pytest
from PyQt6.QtWidgets import QApplication
from test_gui import app, window  # noqa: F401 – fixtures

from multichat.core import config
from multichat.ui import main_window
from multichat.ui.sidebar import FAVORITES_ID, ITEM_ID


def _start(**changes):
    cfg = config.load_config()
    cfg.update(changes)
    w = main_window.MainWindow(cfg)
    w.show()
    QApplication.processEvents()
    return w


def _folder(w, fid):
    return next(it for it in w.sidebar.tree.folder_items() if it.data(0, ITEM_ID) == fid)


def _drag(w, width):
    w.main_split.moveSplitter(width, 1)
    QApplication.processEvents()


@pytest.fixture
def two_folders(window):
    window.config.update(sidebar=True, sidebar_width=230, collapsed_folders=[])
    window.folders.append({"id": "games", "name": "Games"})
    window.sidebar_changed()
    window.save_config()
    window.close()
    yield
    cfg = config.load_config()
    cfg.update(sidebar=True, sidebar_width=230, collapsed_folders=[], folders=[])
    config.save_config(cfg)


def test_closed_folder_and_width_survive_a_restart(two_folders):
    w = _start()
    _folder(w, "games").setExpanded(False)
    w.sidebar.tree.favorites_item().setExpanded(False)
    _drag(w, 340)
    assert w.sidebar.width() == 340
    w.close()

    w = _start()
    assert not _folder(w, "games").isExpanded()
    assert not w.sidebar.tree.favorites_item().isExpanded()
    assert _folder(w, "default").isExpanded()
    assert w.sidebar.width() == 340
    w.close()


def test_width_of_a_sidebar_hidden_at_start(two_folders):
    w = _start(sidebar=False, sidebar_width=300)
    w.save_config()
    assert w.config["sidebar_width"] == 300
    w.sidebar_action.setChecked(True)
    QApplication.processEvents()
    assert w.sidebar.width() == 300
    w.close()


def test_searching_does_not_open_a_closed_folder_for_good(two_folders):
    w = _start()
    w.move_group(w.catalog[0]["id"], "games")
    _folder(w, "games").setExpanded(False)
    w.sidebar.filter.setText(w.group_title(w.catalog[0]))
    assert _folder(w, "games").isExpanded()
    w.sidebar.filter.clear()
    assert not _folder(w, "games").isExpanded()
    w.save_config()
    assert w.config["collapsed_folders"] == ["games"]
    w.close()


def test_hand_edited_values_are_ignored(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"sidebar_width": "wide", "collapsed_folders": [1, "games", "a b", FAVORITES_ID]}))
    monkeypatch.setattr(config, "CONFIG", path)
    cfg = config.load_config()
    assert cfg["sidebar_width"] == 230 and cfg["collapsed_folders"] == ["games", FAVORITES_ID]

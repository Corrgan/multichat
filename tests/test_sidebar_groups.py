# SPDX-License-Identifier: GPL-3.0-or-later
"""Groups in folders: the sidebar model (all groups, open ones are tabs), its migration from older
settings, unlimited groups, and the live status looking at all groups (Twitch) or ⭐ groups only."""
import pytest
from PyQt6.QtWidgets import QMessageBox

from multichat.core import config as cfgmod
from multichat.core.config import clean_folders, clean_groups, organize
from multichat.ui import live_watch
from multichat.ui.groups import config_sources
from multichat.ui.sidebar import ABOVE, BELOW, ON_ITEM, ON_VIEWPORT, drop_allowed
from test_gui import app, window  # noqa: F401 – shared fixtures


def group(name, **channels):
    return {"name": name, "channels": [{"platform": p, "channel": c, "video": True} for p, c in channels.items()],
            "side": True, "quiet": False}


# ---- config: migration, unlimited ------------------------------------------------- #
def test_older_settings_migrate_into_a_default_folder_and_stay_open():
    cfg = {"groups": clean_groups([group("A", twitch="a"), group("B", twitch="b")], {}), "folders": []}
    assert "id" not in cfg["groups"][0]  # as the old file had them
    organize(cfg)
    assert [f["id"] for f in cfg["folders"]] == [cfgmod.DEFAULT_FOLDER]
    assert [g["open"] for g in cfg["groups"]] == [True, True]
    assert all(g["folder"] == cfgmod.DEFAULT_FOLDER and g["watch"] is False for g in cfg["groups"])
    assert len({g["id"] for g in cfg["groups"]}) == 2
    ids = [g["id"] for g in cfg["groups"]]
    organize(cfg)  # idempotent
    assert [g["id"] for g in cfg["groups"]] == ids


def test_groups_are_unlimited_and_nothing_is_dropped():
    raw = [group(f"G{i}", twitch=f"chan{i}") for i in range(250)]
    groups = clean_groups(raw, {})
    assert len(groups) == 250 and [g["name"] for g in groups] == [f"G{i}" for i in range(250)]


def test_organize_repairs_ids_folders_and_keeps_one_open():
    raw = clean_groups([{**group("A"), "id": "x", "folder": "gone", "open": False},
                        {**group("B"), "id": "x", "folder": "f1", "open": False}], {})
    cfg = {"groups": raw, "folders": clean_folders([{"id": "f1", "name": "Mine"}, {"id": "f1"}, {"id": "bad id!"}, 5])}
    organize(cfg)
    a, b = cfg["groups"]
    assert a["id"] == "x" and b["id"] != "x"  # duplicate ID replaced
    assert [f["id"] for f in cfg["folders"]] == ["f1"] and a["folder"] == "f1" and b["folder"] == "f1"
    assert [g["open"] for g in cfg["groups"]] == [True, False]  # one group is always open


def test_config_file_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(cfgmod, "CONFIG", tmp_path / "config.json")
    cfg = cfgmod.load_config()
    cfg["groups"] = clean_groups([{**group("A", twitch="a"), "id": "ga", "folder": "f1", "open": True, "watch": True},
                                  {**group("B", twitch="b"), "id": "gb", "folder": "f2", "open": False}], {})
    cfg["folders"] = [{"id": "f1", "name": "One"}, {"id": "f2", "name": "Two"}]
    cfgmod.save_config(cfg)
    again = cfgmod.load_config()
    assert [(g["id"], g["folder"], g["open"], g["watch"]) for g in again["groups"]] == [
        ("ga", "f1", True, True), ("gb", "f2", False, False)]
    assert [f["name"] for f in again["folders"]] == ["One", "Two"]


# ---- the window: open/close, folders, sorting ---------------------------------------- #
def make_groups(w, names):
    """The window's first group plus more, all open; returns their IDs."""
    w.folders[:] = w.folders[:1]  # settings of earlier tests are shared: start with one folder
    w.catalog[:] = [g for g in w.catalog if w.panel_of(g["id"]) is not None]
    for g in w.catalog:
        g["folder"] = w.folders[0]["id"]
    w.panels[0].name.setText(names[0])
    for name in names[1:]:
        w.add_group().name.setText(name)
    return [p.gid for p in w.panels]


def test_closing_a_tab_keeps_the_group_and_opening_puts_it_back_in_place(window):
    w = window
    a, b, c = make_groups(w, ["A", "B", "C"])
    w.panels[1].rows["twitch"].edit.setText("chanb")
    assert w.close_group(w.panels[1]) and [p.gid for p in w.panels] == [a, c] and w.tabs.count() == 2
    cfg = w.group_cfg(b)
    assert cfg["open"] is False and cfg["name"] == "B" and cfg["channels"][0]["channel"] == "chanb"
    assert [g["id"] for g in w.catalog] == [a, b, c]
    w.save_config()
    assert [(g["id"], g["open"]) for g in w.config["groups"]] == [(a, True), (b, False), (c, True)]
    w.open_group(b)  # opened again: between A and C, as in the sidebar
    assert [p.gid for p in w.panels] == [a, b, c] and w.panels[1].name.text() == "B"
    assert w.panels[1].rows["twitch"].edit.text() == "chanb" and w.tabs.tabText(1).startswith("B")
    w.disconnect_all()


def test_the_last_open_group_cannot_be_closed_and_closing_does_not_delete(window):
    w = window
    a, b = make_groups(w, ["A", "B"])
    assert w.close_group(w.panels[0])
    assert not w.close_group(w.panels[0]) and len(w.panels) == 1
    assert len(w.catalog) == 2


def test_delete_asks_and_removes_only_that_group(window, monkeypatch):
    w = window
    a, b, c = make_groups(w, ["A", "B", "C"])
    w.panels[2].rows["twitch"].edit.setText("chanc")
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: (asked.append(a[2]), QMessageBox.StandardButton.No)[1]))
    w.delete_group(c)
    assert asked and len(w.catalog) == 3
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    w.close_group(w.panels[1])  # B closed: delete from the sidebar without a panel
    w.delete_group(b)
    w.delete_group(c)
    assert [g["id"] for g in w.catalog] == [a] and [p.gid for p in w.panels] == [a]
    w.delete_group(a)  # the last group stays
    assert [g["id"] for g in w.catalog] == [a]


def test_many_groups_only_open_ones_are_panels(window):
    w = window
    first = w.panels[0].gid
    for i in range(60):
        w.catalog.append({"id": f"g{i}", "name": f"G{i}", "channels": [{"platform": "twitch", "channel": f"c{i}", "video": True}],
                          "side": True, "quiet": False, "folder": w.folders[0]["id"], "open": False, "watch": False})
    w.sidebar_changed()
    assert len(w.catalog) == 61 and len(w.panels) == 1 and w.tabs.count() == 1
    assert sum(len(gids) for _f, gids in w.sidebar.structure()) == 61
    w.open_group("g30")
    assert [p.gid for p in w.panels] == [first, "g30"]
    w.save_config()
    assert len(w.config["groups"]) == 61 and w.config["groups"][31]["open"] is True


def test_folders_move_rename_delete_and_sort(window, monkeypatch):
    w = window
    a, b, c = make_groups(w, ["A", "B", "C"])
    f1 = w.folders[0]["id"]
    w.folders.append({"id": "f2", "name": "Two"})
    w.sidebar_changed()
    w.move_group(b, "f2")
    assert w.group_cfg(b)["folder"] == "f2" and w.panel_of(b).folder == "f2"
    assert [(fid, gids) for fid, gids in w.sidebar.structure()] == [(f1, [a, c]), ("f2", [b])]
    # what dragging does in the tree: C moves into folder two, before B; then folder two goes first
    tree = w.sidebar.tree
    one, two = tree.topLevelItem(0), tree.topLevelItem(1)
    item = one.takeChild(1)
    two.insertChild(0, item)
    tree.insertTopLevelItem(0, tree.takeTopLevelItem(1))
    w.sidebar_sorted()
    assert [f["id"] for f in w.folders] == ["f2", f1]
    assert [g["id"] for g in w.catalog] == [c, b, a]
    assert [g["folder"] for g in w.catalog] == ["f2", "f2", f1]
    assert [p.gid for p in w.panels] == [c, b, a] and [w.tabs.tabText(i) for i in range(3)] == ["C", "B", "A"]
    # deleting a folder moves its groups to another one: nothing is lost
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    w.delete_folder("f2")
    assert [f["id"] for f in w.folders] == [f1] and {g["folder"] for g in w.catalog} == {f1} and len(w.catalog) == 3
    w.delete_folder(f1)  # the last folder stays
    assert len(w.folders) == 1


def test_tab_drag_and_sidebar_order_stay_one_order(window):
    w = window
    a, b, c = make_groups(w, ["A", "B", "C"])
    w.tabs.moveTab(0, 2)
    assert [g["id"] for g in w.catalog] == [b, c, a]


def test_drop_rules():
    assert drop_allowed("group", "folder", ON_ITEM) and drop_allowed("group", "group", ABOVE)
    assert not drop_allowed("group", "folder", ABOVE) and not drop_allowed("group", None, ON_VIEWPORT)
    assert drop_allowed("folder", "folder", BELOW) and drop_allowed("folder", None, ON_VIEWPORT)
    assert not drop_allowed("folder", "folder", ON_ITEM) and not drop_allowed("folder", "group", BELOW)


def test_watch_flag_and_old_flag_survive_save(window):
    w = window
    a, b = make_groups(w, ["A", "B"])
    w.set_watch(b, True)
    assert w.panel_of(b).watch and w.group_cfg(b)["watch"]
    w.close_group(w.panel_of(b))
    w.save_config()
    assert [(g["id"], g["watch"]) for g in w.config["groups"]] == [(a, False), (b, True)]


# ---- live status: Twitch of all groups, the others only of ⭐ or open groups ------------- #
def test_live_targets(window):
    w = window
    a, b, c = make_groups(w, ["A", "B", "C"])
    w.panel_of(a).rows["youtube"].edit.setText("@open_yt")
    for gid, tw, yt in ((b, "tw_b", "@yt_b"), (c, "tw_c", "@yt_c")):
        cfg = w.group_cfg(gid)
        w.panel_of(gid).rows["twitch"].edit.setText(tw)
        w.panel_of(gid).rows["youtube"].edit.setText(yt)
    w.close_group(w.panel_of(b))
    w.close_group(w.panel_of(c))
    watch = w.live_watch
    assert set(watch.targets()) == {"youtube:@open_yt", "twitch:tw_b", "twitch:tw_c"}  # YouTube of closed groups: not asked
    w.set_watch(c, True)
    assert set(watch.targets()) == {"youtube:@open_yt", "twitch:tw_b", "twitch:tw_c", "youtube:@yt_c"}


def test_live_check_bundles_twitch_in_limited_runs(window, monkeypatch):
    w = window
    for i in range(1000):
        w.catalog.append({"id": f"g{i}", "name": "", "channels": [{"platform": "twitch", "channel": f"chan{i}", "video": True},
                                                                   {"platform": "kick", "channel": f"kick{i}", "video": True}],
                          "side": True, "quiet": False, "folder": w.folders[0]["id"], "open": False, "watch": False})
    asked = []
    monkeypatch.setattr(live_watch.live, "check", lambda due, accounts: asked.append(list(due)))
    monkeypatch.setattr(w, "run", lambda coro, **kw: None)
    watch = w.live_watch
    watch._busy.clear()
    watch.check()
    assert [len(batch) for batch in asked] == [live_watch.MAX_PER_RUN]  # only Twitch (no ⭐ group), one run's share
    assert {p for _k, p, _v in asked[0]} == {"twitch"}
    watch._busy.clear()
    watch.check()
    watch._busy.clear()
    watch.check()
    watch._busy.clear()
    watch.check()
    seen = {k for batch in asked for k, _p, _v in batch}
    assert len(seen) == 1000 and len(asked) == 4  # everything is covered after four runs, none twice


def test_config_sources_skips_invalid_channels():
    g = group("X", twitch="Some_Channel", kick="")
    g["channels"].append({"platform": "twitch", "channel": "not a valid name!!", "video": True})
    assert [key for _p, _v, key in config_sources(g)] == ["twitch:some_channel"]

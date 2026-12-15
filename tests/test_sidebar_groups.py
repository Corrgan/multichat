# SPDX-License-Identifier: GPL-3.0-or-later
"""Groups in folders: the sidebar model (all groups, open ones are tabs), its migration from older
settings, unlimited groups, and the live status looking at all groups (Twitch) or ⭐ groups only."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMenu, QMessageBox
from test_gui import app, window  # noqa: F401 – shared fixtures

from multichat.core import config as cfgmod
from multichat.core.config import clean_folders, clean_groups, organize
from multichat.ui import live_watch
from multichat.ui.groups import config_sources
from multichat.ui.sidebar import ABOVE, BELOW, FAVORITES_ID, ITEM_ID, KIND, ON_ITEM, ON_VIEWPORT, drop_allowed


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
    make_groups(w, ["A", "B"])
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
    one, two = tree.folder_items()  # (the fixed Favorites entry sits at index 0)
    item = one.takeChild(1)
    two.insertChild(0, item)
    tree.insertTopLevelItem(1, tree.takeTopLevelItem(2))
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


# ---- Favorites: a fixed top entry, a pure view of the ⭐ groups ------------------------------ #
def fav_ids(w):
    fav = w.sidebar.tree.favorites_item()
    return [fav.child(j).data(0, ITEM_ID) for j in range(fav.childCount()) if fav.child(j).data(0, KIND) == "favorite"]


def test_favorites_entry_is_first_fixed_and_shows_a_hint_when_empty(window):
    w = window
    make_groups(w, ["A", "B"])
    for g in w.catalog:
        w.set_watch(g["id"], False)
    w.sidebar_changed()
    tree = w.sidebar.tree
    fav = tree.topLevelItem(0)
    assert fav is tree.favorites_item() and fav.data(0, ITEM_ID) == FAVORITES_ID and fav.text(0) == "Favorites"
    assert fav.childCount() == 1 and fav.child(0).data(0, KIND) == "hint"  # empty: a short hint
    assert not fav.flags() & Qt.ItemFlag.ItemIsDragEnabled and not fav.flags() & Qt.ItemFlag.ItemIsDropEnabled
    # not a folder: nowhere in the model, not in the structure
    assert all(f["id"] != FAVORITES_ID for f in w.folders)
    assert [fid for fid, _g in w.sidebar.structure()] == [f["id"] for f in w.folders]


def test_star_on_and_off_updates_favorites_and_the_group_stays_in_its_folder(window):
    w = window
    a, b, c = make_groups(w, ["A", "B", "C"])
    folder = w.folders[0]["id"]
    for gid in (a, b, c):
        w.set_watch(gid, False)
    assert fav_ids(w) == []
    w.set_watch(c, True)
    w.set_watch(a, True)
    assert fav_ids(w) == [a, c]  # in the order of the folders, not of clicking
    assert w.sidebar.tree.favorites_item().child(0).text(0) == "⭐ A"
    assert [(fid, gids) for fid, gids in w.sidebar.structure()] == [(folder, [a, b, c])]  # still in its folder
    assert [g["folder"] for g in w.catalog] == [folder] * 3 and sum(g["watch"] for g in w.catalog) == 2
    w.set_watch(a, False)
    assert fav_ids(w) == [c] and w.sidebar.structure() == [(folder, [a, b, c])]
    w.set_watch(c, False)
    assert fav_ids(w) == [] and w.sidebar.tree.favorites_item().child(0).data(0, KIND) == "hint"
    # a full rebuild (e.g. after a drag or a new folder) gives the same picture
    w.set_watch(b, True)
    w.sidebar_changed()
    assert fav_ids(w) == [b]
    # renaming shows in both places
    w.panel_of(b).name.setText("Bee")
    w.refresh_sidebar_marks()
    assert w.sidebar.tree.favorites_item().child(0).text(0) == "⭐ Bee"


def test_favorites_cannot_be_dragged_dropped_on_or_given_a_menu(window, monkeypatch):
    w = window
    a, _b = make_groups(w, ["A", "B"])[:2]
    w.set_watch(a, True)
    w.folders.append({"id": "f2", "name": "Two"})
    w.sidebar_changed()
    tree = w.sidebar.tree
    fav = tree.favorites_item()
    assert not fav.flags() & Qt.ItemFlag.ItemIsDragEnabled and not fav.flags() & Qt.ItemFlag.ItemIsDropEnabled
    assert not fav.child(0).flags() & Qt.ItemFlag.ItemIsDragEnabled  # a favorite cannot be moved out of its folder
    # drop rules: nothing lands on or beside the favorites entries (their kinds are not "folder"/"group")
    assert not drop_allowed("group", "favorites", ON_ITEM) and not drop_allowed("group", "favorite", ABOVE)
    assert not drop_allowed("folder", "favorites", ABOVE) and not drop_allowed("folder", "favorite", BELOW)
    # no folder menu for it (so no rename/delete), a group menu for the starred group
    monkeypatch.setattr(QMenu, "exec", lambda self, *a: None)  # the real menu would block
    seen = []
    w.sidebar.menu_requested.connect(lambda k, i, p: seen.append((k, i)))
    w.sidebar._context(tree.visualItemRect(fav).center())
    assert seen == []
    w.sidebar._context(tree.visualItemRect(fav.child(0)).center())
    assert seen == [("group", a)]
    # the folder operations never see it
    assert [f["id"] for f in w.folders] == [w.folders[0]["id"], "f2"]
    w.delete_folder(FAVORITES_ID)
    w.rename_folder(FAVORITES_ID)
    assert [f["id"] for f in w.folders] == [w.folders[0]["id"], "f2"]


def test_click_on_a_favorite_opens_the_same_tab_as_in_the_folder(window):
    w = window
    a, b = make_groups(w, ["A", "B"])[:2]
    w.set_watch(b, True)
    w.close_group(w.panels[1])  # B is only in the sidebar now
    assert w.panel_of(b) is None
    fav_item = w.sidebar.tree.favorites_item().child(0)
    assert fav_item.data(0, ITEM_ID) == b
    w.sidebar._double_clicked(fav_item)  # what a double-click or Enter does
    assert w.panel_of(b) is not None and w.active_panel() is w.panel_of(b) and [p.gid for p in w.panels] == [a, b]
    # the folder entry leads to the very same tab
    w.tabs.setCurrentIndex(0)
    folder_item = w.sidebar.tree.folder_items()[0].child(1)
    assert folder_item.data(0, ITEM_ID) == b
    w.sidebar._double_clicked(folder_item)
    assert w.active_panel() is w.panel_of(b) and len(w.panels) == 2
    # selecting the favorite counts as selecting the group (⭐ button, menus)
    w.sidebar.tree.setCurrentItem(fav_item)
    assert w.sidebar.selected() == ("group", b) and w.sidebar.watch_btn.isChecked()
    w.sidebar.watch_btn.click()  # un-star it with the button while the favorite is selected
    assert fav_ids(w) == [] and w.sidebar.selected() == ("group", b) and not w.sidebar.watch_btn.isChecked()


def test_search_hides_favorites_without_a_match(window):
    w = window
    a, _b = make_groups(w, ["Alpha", "Beta"])[:2]
    w.set_watch(a, True)
    w.sidebar.filter.setText("beta")
    fav = w.sidebar.tree.favorites_item()
    assert fav.isHidden() and fav.child(0).isHidden()
    w.sidebar.filter.setText("alp")
    assert not fav.isHidden() and not fav.child(0).isHidden()
    w.sidebar.filter.setText("")
    assert not fav.isHidden()

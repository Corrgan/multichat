# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: the sidebar with all groups in folders (self.catalog, self.folders) –
opening groups as tabs, folders, sorting, the ⭐ "watch" flag. Mixed into MainWindow."""
from __future__ import annotations

from PyQt6.QtWidgets import QInputDialog, QMenu, QMessageBox

from ..core.config import SIDEBAR_WIDTH, new_id
from ..core.i18n import _
from .groups import config_sources
from .sidebar import GroupRow, GroupSidebar, merge_saved_order
from .widgets import plain_text
from .window_groups import live_icon


class SidebarMixin:
    """Sidebar part of MainWindow (expects catalog, folders, panels, live_watch … from it)."""

    def _build_sidebar(self) -> GroupSidebar:
        bar = GroupSidebar()
        bar.live_icon = live_icon()
        bar.open_group.connect(self.open_group)
        bar.new_group.connect(lambda: self.add_group())
        bar.new_folder.connect(self.new_folder)
        bar.restructured.connect(self.sidebar_sorted)
        bar.menu_requested.connect(self._sidebar_menu)
        bar.watch_toggled.connect(self.set_watch)
        bar.import_follows.connect(self.import_follows)
        bar.set_collapsed(self.config.get("collapsed_folders", []))
        bar.folding_changed.connect(self._schedule_save)
        return bar

    def apply_sidebar_width(self) -> None:
        """The width it was last dragged to (the rest of the window belongs to the chat)."""
        width = self.config.get("sidebar_width", SIDEBAR_WIDTH)
        self.main_split.setSizes([width, max(1, self.width() - width)])

    def _sidebar_dragged(self, *_position) -> None:
        width = self.main_split.sizes()[0]
        if width:  # 0: hidden
            self.config["sidebar_width"] = width
            self._schedule_save()

    def toggle_sidebar(self, on: bool) -> None:
        self.sidebar.setVisible(on)
        if on:
            self.apply_sidebar_width()  # one hidden since the start has had none yet
        self._schedule_save()

    # ---- what the sidebar shows --------------------------------------------- #
    def folder_title(self, folder: dict) -> str:
        return folder["name"] or _("Groups")

    def group_title(self, cfg: dict) -> str:
        panel = self.panel_of(cfg["id"])
        if panel is not None:
            return panel.title()
        if cfg.get("name"):
            return cfg["name"]
        sources = config_sources(cfg)
        if sources:
            name = sources[0][1]
            return name if len(name) <= 28 else name[:27] + "…"
        return _("(empty group)")

    def group_keys(self, cfg: dict) -> list[str]:
        panel = self.panel_of(cfg["id"])
        return sorted(panel.keys()) if panel is not None else [key for _p, _v, key in config_sources(cfg)]

    def _row(self, cfg: dict) -> GroupRow:
        panel = self.panel_of(cfg["id"])
        return GroupRow(cfg["id"], self.group_title(cfg), panel.watch if panel else bool(cfg.get("watch")),
                        any(self._is_live(k) for k in self.group_keys(cfg)), panel is not None)

    def _folder_rows(self) -> list[tuple[str, str, list[GroupRow]]]:
        return [(f["id"], self.folder_title(f), [self._row(g) for g in self.catalog if g["folder"] == f["id"]])
                for f in self.folders]

    def sidebar_changed(self, rebuild: bool = True) -> None:
        """The catalog or the folders changed (rebuild) or only names, dots, bold (no rebuild)."""
        if getattr(self, "sidebar", None) is None:
            return
        if rebuild:
            self.sidebar.rebuild(self._folder_rows())
        else:
            self.refresh_sidebar_marks()

    def refresh_sidebar_marks(self) -> None:
        """Names, live dots, ⭐ and bold of all items – counts per folder as "(n live)"."""
        if getattr(self, "sidebar", None) is None:
            return
        rows = [self._row(g) for g in self.catalog]
        live = {}
        for g, row in zip(self.catalog, rows):
            live[g["folder"]] = live.get(g["folder"], 0) + row.live
        titles = {f["id"]: self.folder_title(f) + (" · " + _("{n} live").format(n=live[f["id"]]) if live.get(f["id"]) else "")
                  for f in self.folders}
        self.sidebar.update_groups(rows, titles)

    def current_folder(self) -> str:
        """Folder of the selected sidebar item, else of the active group, else the first."""
        kind, ident = self.sidebar.selected() if getattr(self, "sidebar", None) is not None else ("", "")
        if kind == "folder":
            return ident
        cfg = self.group_cfg(ident) if kind == "group" else None
        if cfg is None and self.panels:
            cfg = self.group_cfg(self.active_panel().gid)
        return cfg["folder"] if cfg else self.folders[0]["id"]

    def _all_catalog_changed(self) -> None:
        """Groups were added, removed or got another ⭐: live checks look at the new set."""
        if getattr(self, "live_watch", None) is not None:
            self.live_watch.rows_changed()

    # ---- sorting ------------------------------------------------------------- #
    def sidebar_sorted(self) -> None:
        """Items were dragged: folders take the order of the tree, the tabs follow. The tree shows live groups first,
        so the groups' saved order is not the tree order: see merge_saved_order (only the dragged group moves)."""
        self.sync_catalog()
        by_id = {g["id"]: g for g in self.catalog}
        folders = {f["id"]: f for f in self.folders}
        kind, dragged = self.sidebar.tree.dragged
        dragged = dragged if kind == "group" else None
        self.sidebar.tree.dragged = ("", "")
        live = {g["id"] for g in self.catalog if self._row(g).live}
        saved = {fid: [g["id"] for g in self.catalog if g["folder"] == fid] for fid in folders}
        new_folders, new_catalog = [], []
        for fid, shown in self.sidebar.structure():
            if fid not in folders:
                continue
            new_folders.append(folders[fid])
            for gid in merge_saved_order(saved[fid], shown, dragged, live):
                cfg = by_id.pop(gid, None)
                if cfg is not None:
                    cfg["folder"] = fid
                    new_catalog.append(cfg)
                    panel = self.panel_of(gid)
                    if panel is not None:
                        panel.folder = fid
        new_catalog += by_id.values()  # nothing is lost, whatever the tree says
        self.folders[:] = new_folders + [f for f in self.folders if f not in new_folders]
        self.catalog[:] = new_catalog
        self.resort_panels()
        self.refresh_sidebar_marks()
        self._schedule_save()

    # ---- folders and groups: menu and actions ---------------------------------- #
    def _sidebar_menu(self, kind: str, ident: str, pos) -> None:
        menu = QMenu(self)
        if kind == "group":
            cfg = self.group_cfg(ident)
            if cfg is None:
                return
            menu.addAction(_("Open")).triggered.connect(lambda: self.open_group(ident))
            menu.addAction(_("Rename…")).triggered.connect(lambda: self.rename_group(ident))
            watch = menu.addAction(_("Watch (⭐)"))
            watch.setCheckable(True)
            watch.setChecked(self._row(cfg).watch)
            watch.toggled.connect(lambda on: self.set_watch(ident, on))
            move = menu.addMenu(_("Move to folder"))
            for f in self.folders:
                act = move.addAction(self.folder_title(f))
                act.setEnabled(f["id"] != cfg["folder"])
                act.triggered.connect(lambda _c=False, fid=f["id"]: self.move_group(ident, fid))
            menu.addSeparator()
            menu.addAction(_("Delete…")).triggered.connect(lambda: self.delete_group(ident))
        else:
            menu.addAction(_("New group here")).triggered.connect(lambda: self.add_group(ident))
            menu.addAction(_("Rename…")).triggered.connect(lambda: self.rename_folder(ident))
            menu.addAction(_("Delete folder…")).triggered.connect(lambda: self.delete_folder(ident))
        menu.exec(pos)

    def folder_named(self, name: str, besides: dict | None = None) -> dict | None:
        """The folder that is shown under this name (any case) – two of them couldn't be told apart."""
        wanted = name.strip()[:40].casefold()
        return next((f for f in self.folders if f is not besides and self.folder_title(f).casefold() == wanted), None)

    def _name_taken(self, name: str, besides: dict | None = None) -> bool:
        other = self.folder_named(name, besides)
        if other is not None:
            self.statusBar().showMessage(
                _("A folder called “{name}” already exists").format(name=self.folder_title(other)), 8000)
        return other is not None

    def new_folder(self) -> None:
        name, ok = QInputDialog.getText(self, _("New folder"), _("Name of the folder:"))
        if ok and name.strip() and not self._name_taken(name):
            self.folders.append({"id": new_id(), "name": name.strip()[:40]})
            self.sidebar_changed()
            self._schedule_save()

    def rename_folder(self, fid: str) -> None:
        folder = next((f for f in self.folders if f["id"] == fid), None)
        if folder is None:
            return
        name, ok = QInputDialog.getText(self, _("Rename folder"), _("Name of the folder:"), text=folder["name"])
        if ok and name.strip() and not self._name_taken(name, folder):
            folder["name"] = name.strip()[:40]
            self.sidebar_changed()
            self._schedule_save()

    def delete_folder(self, fid: str) -> None:
        """The folder goes, its groups move to the first other folder – no group is lost."""
        if len(self.folders) <= 1:
            self.statusBar().showMessage(_("The last folder stays"), 5000)
            return
        folder = next((f for f in self.folders if f["id"] == fid), None)
        if folder is None:
            return
        target = next(f for f in self.folders if f["id"] != fid)
        inside = [g for g in self.catalog if g["folder"] == fid]
        if inside and QMessageBox.question(
            self, _("Delete folder"),
            plain_text(_("Delete the folder “{name}”? Its {n} groups move to “{target}”.").format(
                name=self.folder_title(folder), n=len(inside), target=self.folder_title(target))),
        ) != QMessageBox.StandardButton.Yes:
            return
        for g in inside:
            self.move_group(g["id"], target["id"], rebuild=False)
        self.folders.remove(folder)
        self.sidebar_changed()
        self._schedule_save()

    def move_group(self, gid: str, fid: str, rebuild: bool = True) -> None:
        cfg = self.group_cfg(gid)
        if cfg is None or all(f["id"] != fid for f in self.folders):
            return
        cfg["folder"] = fid
        panel = self.panel_of(gid)
        if panel is not None:
            panel.folder = fid
        if rebuild:
            self.sidebar_changed()
            self._schedule_save()

    def rename_group(self, gid: str) -> None:
        cfg = self.group_cfg(gid)
        if cfg is None:
            return
        panel = self.panel_of(gid)
        name, ok = QInputDialog.getText(self, _("Rename group"), _("Name of the group:"),
                                        text=(panel.name.text() if panel else cfg.get("name", "")))
        if not ok:
            return
        if panel is not None:
            panel.name.setText(name.strip()[:40])  # saves and updates titles itself
        else:
            cfg["name"] = name.strip()[:40]
        self.sidebar_changed(rebuild=False)
        self._schedule_save()

    def set_watch(self, gid: str, on: bool) -> None:
        """⭐: this group's YouTube and Kick channels are checked for live status although it is not open."""
        cfg = self.group_cfg(gid)
        if cfg is None:
            return
        cfg["watch"] = bool(on)
        panel = self.panel_of(gid)
        if panel is not None:
            panel.watch = bool(on)
        self._all_catalog_changed()
        self.refresh_sidebar_marks()
        self._schedule_save()

    def delete_group(self, gid: str) -> None:
        cfg = self.group_cfg(gid)
        if cfg is None:
            return
        panel = self.panel_of(gid)
        if panel is not None:
            self.remove_group(panel)  # asks itself; the last open group stays
            return
        title = self.group_title(cfg)
        if QMessageBox.question(self, _("Remove group"), plain_text(
                _("Remove the group “{name}” and its channel list?").format(name=title))) != QMessageBox.StandardButton.Yes:
            return
        self.catalog.remove(cfg)
        self.sidebar_changed()
        self._all_catalog_changed()
        self.save_config()

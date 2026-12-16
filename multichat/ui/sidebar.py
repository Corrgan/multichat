# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Sidebar with all channel groups: a tree folder → groups. Double-click opens a group as a tab;
folders and groups are sorted by dragging. On top sits the fixed entry "Favorites": a pure view that lists
every ⭐ group a second time (the group stays in its own folder; nothing about it is stored). Pure view:
the main window (window_sidebar.py) keeps the data and reacts to the signals."""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLineEdit,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.i18n import _

KIND, ITEM_ID, STATE = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1, Qt.ItemDataRole.UserRole + 2
FAVORITES_ID = "__favorites__"  # the fixed top entry; never a real folder ID (those match _ID_RE)
ABOVE, BELOW = QAbstractItemView.DropIndicatorPosition.AboveItem, QAbstractItemView.DropIndicatorPosition.BelowItem
ON_ITEM, ON_VIEWPORT = QAbstractItemView.DropIndicatorPosition.OnItem, QAbstractItemView.DropIndicatorPosition.OnViewport


@dataclass
class GroupRow:
    gid: str
    text: str
    watch: bool = False
    live: bool = False
    open: bool = False


def drop_allowed(dragged: str, target: str | None, position) -> bool:
    """Where a drop may land: folders only between folders (or at the end), groups only
    into a folder or between the groups of a folder. dragged/target: "folder" | "group"."""
    if dragged == "folder":
        return (target == "folder" and position in (ABOVE, BELOW)) or position == ON_VIEWPORT
    return (target == "folder" and position == ON_ITEM) or (target == "group" and position in (ABOVE, BELOW))


class GroupTree(QTreeWidget):
    restructured = pyqtSignal()  # an item was moved by dragging

    def __init__(self) -> None:
        super().__init__()
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

    def dropEvent(self, event) -> None:
        item = self.currentItem()
        target = self.itemAt(event.position().toPoint())
        if item is None or not drop_allowed(item.data(0, KIND), target.data(0, KIND) if target else None,
                                            self.dropIndicatorPosition()):
            event.ignore()
            return
        super().dropEvent(event)
        self.restructured.emit()

    def structure(self) -> list[tuple[str, list[str]]]:
        """[(folder id, [group ids])] as the tree shows it now."""
        out = []
        for folder in self.folder_items():
            out.append((folder.data(0, ITEM_ID), [folder.child(j).data(0, ITEM_ID) for j in range(folder.childCount())]))
        return out

    def folder_items(self) -> list[QTreeWidgetItem]:
        """The real folders (not the fixed Favorites entry), in tree order."""
        items = (self.topLevelItem(i) for i in range(self.topLevelItemCount()))
        return [it for it in items if it.data(0, KIND) == "folder"]

    def favorites_item(self) -> QTreeWidgetItem | None:
        for i in range(self.topLevelItemCount()):
            if self.topLevelItem(i).data(0, KIND) == "favorites":
                return self.topLevelItem(i)
        return None


class GroupSidebar(QWidget):
    open_group = pyqtSignal(str)  # group ID (double-click, Enter)
    menu_requested = pyqtSignal(str, str, object)  # "folder" | "group", ID, global position
    restructured = pyqtSignal()
    new_group = pyqtSignal()
    new_folder = pyqtSignal()
    import_follows = pyqtSignal()
    watch_toggled = pyqtSignal(str, bool)  # group ID, on

    def __init__(self) -> None:
        super().__init__()
        self.live_icon = QIcon()
        self._expanded: dict[str, bool] = {}
        self.tree = GroupTree()
        self.tree.restructured.connect(self.restructured)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        self.tree.itemActivated.connect(self._double_clicked)
        self.tree.customContextMenuRequested.connect(self._context)
        self.tree.currentItemChanged.connect(lambda *_a: self._sync_watch_button())
        self.tree.itemExpanded.connect(lambda it: self._expanded.__setitem__(it.data(0, ITEM_ID), True))
        self.tree.itemCollapsed.connect(lambda it: self._expanded.__setitem__(it.data(0, ITEM_ID), False))
        self.filter = QLineEdit(placeholderText=_("Search groups"))
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)
        add = QToolButton(text="+")
        add.setToolTip(_("New channel group"))
        add.clicked.connect(self.new_group)
        folder = QToolButton(text="📁")
        folder.setToolTip(_("New folder"))
        folder.clicked.connect(self.new_folder)
        self.watch_btn = QToolButton(text="⭐")
        self.watch_btn.setCheckable(True)
        self.watch_btn.setEnabled(False)
        self.watch_btn.setToolTip(_("Watch the selected group: its YouTube and Kick channels are checked for live "
                                    "status even when it is not open (Twitch is always checked)"))
        self.watch_btn.clicked.connect(self._watch_clicked)
        self.import_btn = QToolButton(text=_("From follows…"))
        self.import_btn.setToolTip(_("Create groups from the channels you follow"))
        self.import_btn.clicked.connect(self.import_follows)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        for w in (add, folder, self.watch_btn):
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(self.import_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.filter)
        lay.addWidget(self.tree, 1)
        self.setMinimumWidth(160)

    # ---- content ------------------------------------------------------------ #
    def rebuild(self, folders: list[tuple[str, str, list[GroupRow]]], selected: str = "") -> None:
        """folders: [(folder ID, title, its groups)]. Keeps what was expanded and selected."""
        selected = selected or self.selected_id()
        current = self.tree.currentItem()
        in_favorites = current is not None and current.data(0, KIND) == "favorite"
        self.tree.blockSignals(True)
        self.tree.clear()
        pick = None
        fav = QTreeWidgetItem([_("Favorites")])
        fav.setData(0, KIND, "favorites")
        fav.setData(0, ITEM_ID, FAVORITES_ID)
        fav.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)  # no drag, no drop
        self.tree.addTopLevelItem(fav)
        self._fill_favorites(fav, [r for _f, _t, rows in folders for r in rows if r.watch])
        fav.setExpanded(self._expanded.get(FAVORITES_ID, True))
        if in_favorites:
            pick = self._favorite_child(fav, selected)
        for fid, title, rows in folders:
            folder = QTreeWidgetItem([title])
            folder.setData(0, KIND, "folder")
            folder.setData(0, ITEM_ID, fid)
            folder.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled
                            | Qt.ItemFlag.ItemIsDropEnabled)
            self.tree.addTopLevelItem(folder)
            for row in rows:
                item = self._group_item(row)
                folder.addChild(item)
                if row.gid == selected and pick is None:
                    pick = item
            folder.setExpanded(self._expanded.get(fid, True))
            if fid == selected:
                pick = folder
        if pick is None and selected == FAVORITES_ID:
            pick = fav
        if pick is not None:
            self.tree.setCurrentItem(pick)
        self.tree.blockSignals(False)
        self._apply_filter()
        self._sync_watch_button()

    def _group_item(self, row: GroupRow) -> QTreeWidgetItem:
        item = QTreeWidgetItem()
        item.setData(0, KIND, "group")
        item.setData(0, ITEM_ID, row.gid)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled)
        self._style(item, row)
        return item

    def _favorite_child(self, fav: QTreeWidgetItem, gid: str) -> QTreeWidgetItem | None:
        return next((fav.child(j) for j in range(fav.childCount()) if fav.child(j).data(0, ITEM_ID) == gid), None)

    def _fill_favorites(self, fav: QTreeWidgetItem, rows: list[GroupRow]) -> None:
        """The children of the Favorites entry: the ⭐ groups (a second view of them, not draggable), or a hint."""
        fav.takeChildren()
        for row in rows:
            item = self._group_item(row)
            item.setData(0, KIND, "favorite")
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            fav.addChild(item)
        if not rows:
            hint = QTreeWidgetItem([_("Star a group (⭐) to list it here")])
            hint.setData(0, KIND, "hint")
            font = QFont(hint.font(0))
            font.setItalic(True)
            hint.setFont(0, font)
            hint.setFlags(Qt.ItemFlag.NoItemFlags)
            fav.addChild(hint)

    def _style(self, item: QTreeWidgetItem, row: GroupRow) -> None:
        text = ("⭐ " if row.watch else "") + row.text
        state = (text, row.live, row.open)
        if item.data(0, STATE) == state:
            return  # unchanged: no repaint (this runs for all groups on every live update)
        item.setData(0, STATE, state)
        item.setText(0, text)
        item.setIcon(0, self.live_icon if row.live else QIcon())
        font = QFont(item.font(0))
        font.setBold(row.open)  # bold: open as a tab
        item.setFont(0, font)
        item.setToolTip(0, _("Live now") if row.live else "")

    def update_groups(self, rows: list[GroupRow], folder_titles: dict[str, str]) -> None:
        """Texts, live dots and bold of the existing items (no rebuild: keeps drags and scroll position)."""
        by_id = {r.gid: r for r in rows}
        for folder in self.tree.folder_items():
            fid = folder.data(0, ITEM_ID)
            if fid in folder_titles:
                folder.setText(0, folder_titles[fid])
            for j in range(folder.childCount()):
                item = folder.child(j)
                row = by_id.get(item.data(0, ITEM_ID))
                if row is not None:
                    self._style(item, row)
        self._update_favorites(by_id)
        self._sync_watch_button()

    def _update_favorites(self, by_id: dict[str, GroupRow]) -> None:
        """Favorites = the ⭐ groups in the order of the tree. Only when that set changed are its children
        replaced (⭐ set or removed); otherwise just restyled."""
        fav = self.tree.favorites_item()
        if fav is None:
            return
        wanted = [by_id[f.child(j).data(0, ITEM_ID)] for f in self.tree.folder_items() for j in range(f.childCount())
                  if f.child(j).data(0, ITEM_ID) in by_id and by_id[f.child(j).data(0, ITEM_ID)].watch]
        have = [fav.child(j).data(0, ITEM_ID) for j in range(fav.childCount()) if fav.child(j).data(0, KIND) == "favorite"]
        if have != [r.gid for r in wanted]:
            current = self.tree.currentItem()
            was_fav = current is not None and current.data(0, KIND) == "favorite"
            gid = current.data(0, ITEM_ID) if current is not None else ""
            self.tree.blockSignals(True)
            self._fill_favorites(fav, wanted)
            if was_fav:  # the starred item may be gone: fall back to the same group in its folder
                self.tree.setCurrentItem(self._favorite_child(fav, gid) or self._folder_child(gid))
            self.tree.blockSignals(False)
            return
        for j, row in enumerate(wanted):
            self._style(fav.child(j), row)

    def _folder_child(self, gid: str) -> QTreeWidgetItem | None:
        for folder in self.tree.folder_items():
            for j in range(folder.childCount()):
                if folder.child(j).data(0, ITEM_ID) == gid:
                    return folder.child(j)
        return None

    def selected(self) -> tuple[str, str]:
        """("folder" | "group", ID) of the selected item, ("", "") if none."""
        item = self.tree.currentItem()
        if item is None:
            return ("", "")
        kind = item.data(0, KIND)
        return ("group" if kind == "favorite" else kind, item.data(0, ITEM_ID))

    def selected_id(self) -> str:
        return self.selected()[1]

    def structure(self) -> list[tuple[str, list[str]]]:
        return self.tree.structure()

    def _apply_filter(self) -> None:
        text = self.filter.text().strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            folder = self.tree.topLevelItem(i)  # also Favorites: its hint hides while searching
            shown = 0
            for j in range(folder.childCount()):
                item = folder.child(j)
                hide = bool(text) and text not in item.text(0).lower()
                item.setHidden(hide)
                shown += not hide
            folder.setHidden(bool(text) and not shown)
            if text and shown:
                folder.setExpanded(True)

    # ---- events -------------------------------------------------------------- #
    def _double_clicked(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        if item.data(0, KIND) in ("group", "favorite"):  # a favorite does exactly what its folder entry does
            self.open_group.emit(item.data(0, ITEM_ID))

    def _context(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is not None and item.data(0, KIND) in ("folder", "group", "favorite"):  # Favorites itself has no menu
            self.tree.setCurrentItem(item)
            kind = "group" if item.data(0, KIND) == "favorite" else item.data(0, KIND)
            self.menu_requested.emit(kind, item.data(0, ITEM_ID), self.tree.viewport().mapToGlobal(pos))

    def _sync_watch_button(self) -> None:
        kind, _gid = self.selected()
        item = self.tree.currentItem()
        self.watch_btn.setEnabled(kind == "group")
        self.watch_btn.setChecked(bool(item is not None and kind == "group" and item.text(0).startswith("⭐")))

    def _watch_clicked(self, on: bool) -> None:
        kind, gid = self.selected()
        if kind == "group":
            self.watch_toggled.emit(gid, on)

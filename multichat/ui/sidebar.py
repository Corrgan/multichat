# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Sidebar with all channel groups: a tree folder → groups. Double-click opens a group as a tab;
folders and groups are sorted by dragging. Pure view: the main window (window_sidebar.py)
keeps the data and reacts to the signals."""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLineEdit, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.i18n import _

KIND, ITEM_ID, STATE = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1, Qt.ItemDataRole.UserRole + 2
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

    def dropEvent(self, event) -> None:  # noqa: N802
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
        for i in range(self.topLevelItemCount()):
            folder = self.topLevelItem(i)
            out.append((folder.data(0, ITEM_ID), [folder.child(j).data(0, ITEM_ID) for j in range(folder.childCount())]))
        return out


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
        self.import_btn.setVisible(False)  # shown once the main window can import (window_follows)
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
        self.tree.blockSignals(True)
        self.tree.clear()
        pick = None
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
                if row.gid == selected:
                    pick = item
            folder.setExpanded(self._expanded.get(fid, True))
            if fid == selected:
                pick = folder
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
        for i in range(self.tree.topLevelItemCount()):
            folder = self.tree.topLevelItem(i)
            fid = folder.data(0, ITEM_ID)
            if fid in folder_titles:
                folder.setText(0, folder_titles[fid])
            for j in range(folder.childCount()):
                item = folder.child(j)
                row = by_id.get(item.data(0, ITEM_ID))
                if row is not None:
                    self._style(item, row)
        self._sync_watch_button()

    def selected(self) -> tuple[str, str]:
        """("folder" | "group", ID) of the selected item, ("", "") if none."""
        item = self.tree.currentItem()
        return (item.data(0, KIND), item.data(0, ITEM_ID)) if item is not None else ("", "")

    def selected_id(self) -> str:
        return self.selected()[1]

    def structure(self) -> list[tuple[str, list[str]]]:
        return self.tree.structure()

    def _apply_filter(self) -> None:
        text = self.filter.text().strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            folder = self.tree.topLevelItem(i)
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
        if item.data(0, KIND) == "group":
            self.open_group.emit(item.data(0, ITEM_ID))

    def _context(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is not None:
            self.tree.setCurrentItem(item)
            self.menu_requested.emit(item.data(0, KIND), item.data(0, ITEM_ID), self.tree.viewport().mapToGlobal(pos))

    def _sync_watch_button(self) -> None:
        kind, _gid = self.selected()
        item = self.tree.currentItem()
        self.watch_btn.setEnabled(kind == "group")
        self.watch_btn.setChecked(bool(item is not None and kind == "group" and item.text(0).startswith("⭐")))

    def _watch_clicked(self, on: bool) -> None:
        kind, gid = self.selected()
        if kind == "group":
            self.watch_toggled.emit(gid, on)

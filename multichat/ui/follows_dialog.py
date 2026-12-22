# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Dialog "From follows…": pick channels you follow, they become groups in a folder."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.i18n import _
from .follows import Follows, Row, build_groups, suggest

NEEDS_PLATFORM = {"twitch": "Twitch", "youtube": "YouTube"}


def state_text(follows: Follows, platform: str) -> str:
    """One line for a platform that gave no list ("" if it did)."""
    name = NEEDS_PLATFORM[platform]
    state = follows.state.get(platform, "login")
    if state == "ok":
        return ""
    if state == "login":
        return _("{platform}: not logged in – log in to list your follows.").format(platform=name)
    if state == "relogin":
        return _("{platform}: please log in again – the permission to read your follows is missing.").format(platform=name)
    return _("{platform}: could not read your follows ({error}).").format(platform=name, error=follows.error.get(platform, ""))


class FollowsDialog(QDialog):
    """Rows: take (tick), Twitch, YouTube, same person (only where the names suggest it – ticked by you, not by us)."""

    def __init__(self, parent: QWidget, follows: Follows, folders: list[tuple[str, str]], existing: set[str]) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Create groups from your follows"))
        self.resize(760, 560)
        self.rows = suggest([e for e in follows.twitch if e.key not in existing],
                            [e for e in follows.youtube if e.key not in existing])
        skipped = follows.already + len(follows.twitch) + len(follows.youtube) - sum(bool(r.twitch) + bool(r.youtube) for r in self.rows)
        lay = QVBoxLayout(self)
        notes = [t for p in NEEDS_PLATFORM if (t := state_text(follows, p))]
        notes.append(_("Kick has no list of followed channels – add Kick channels by hand in the group."))
        if skipped:
            notes.append(_("{n} channels are already in a group and not listed.").format(n=skipped))
        note = QLabel("\n".join(notes))
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        lay.addWidget(note)
        hint = QLabel(_("Each ticked line becomes one group. Where a Twitch and a YouTube channel have the same name, "
                        "“Same person” is offered: tick it to put both in one group, otherwise they become two groups."))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        top = QHBoxLayout()
        self.filter = QLineEdit(placeholderText=_("Search"))
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)
        all_btn, none_btn = QPushButton(_("Tick all shown")), QPushButton(_("Untick all"))
        all_btn.clicked.connect(lambda: self._tick_all(True))
        none_btn.clicked.connect(lambda: self._tick_all(False))
        top.addWidget(self.filter, 1)
        top.addWidget(all_btn)
        top.addWidget(none_btn)
        lay.addLayout(top)

        self.table = QTableWidget(len(self.rows), 4)
        self.table.setHorizontalHeaderLabels(["", "Twitch", "YouTube", _("Same person")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for i, row in enumerate(self.rows):
            self.table.setItem(i, 0, self._check_item(False))
            live = "● " if row.live else ""
            self.table.setItem(i, 1, self._plain(live + row.twitch.name if row.twitch else ""))
            self.table.setItem(i, 2, self._plain(row.youtube.name if row.youtube else ""))
            same = self._check_item(False) if row.suggested else self._plain("")
            self.table.setItem(i, 3, same)
            if row.live:
                self.table.item(i, 1).setToolTip(_("Live now"))
        lay.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        bottom.addWidget(QLabel(_("Folder:")))
        self.folder = QComboBox()
        for fid, title in folders:
            self.folder.addItem(title, fid)
        bottom.addWidget(self.folder, 1)
        self.new_folder = QLineEdit(placeholderText=_("or a new folder"))
        self.new_folder.setMaxLength(40)
        bottom.addWidget(self.new_folder, 1)
        lay.addLayout(bottom)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    @staticmethod
    def _plain(text: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        return item

    @staticmethod
    def _check_item(on: bool) -> QTableWidgetItem:
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        return item

    def _apply_filter(self) -> None:
        text = self.filter.text().strip().casefold()
        for i, row in enumerate(self.rows):
            names = " ".join(e.name + " " + e.channel for e in (row.twitch, row.youtube) if e).casefold()
            self.table.setRowHidden(i, bool(text) and text not in names)

    def _tick_all(self, on: bool) -> None:
        for i in range(len(self.rows)):
            if not self.table.isRowHidden(i):
                self.table.item(i, 0).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def chosen(self) -> list[tuple[Row, bool]]:
        """(row, same person confirmed) of the ticked lines."""
        return [(row, row.suggested and self.table.item(i, 3).checkState() == Qt.CheckState.Checked)
                for i, row in enumerate(self.rows) if self.table.item(i, 0).checkState() == Qt.CheckState.Checked]

    def target(self) -> tuple[str, str]:
        """(ID of the chosen folder, name of a new folder or "")."""
        return self.folder.currentData() or "", self.new_folder.text().strip()

    def groups(self, folder_id: str) -> list[dict]:
        return build_groups(self.chosen(), folder_id)

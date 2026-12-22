# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: "From follows…" – reads the follows of the logged-in accounts, lets the user pick,
and adds the picks as new groups in a folder. Mixed into MainWindow."""
from __future__ import annotations

from PyQt6.QtWidgets import QDialog

from ..core.config import new_id
from ..core.i18n import _
from . import follows
from .follows_dialog import FollowsDialog
from .groups import config_sources


class FollowsMixin:
    """Follows part of MainWindow (expects accounts, catalog, folders, panels, sidebar … from it)."""

    _follows_busy = False

    def import_follows(self) -> None:
        if self._follows_busy:
            return
        self._follows_busy = True
        self.statusBar().showMessage(_("Reading your follows…"), 15000)
        entered = [c["channel"] for g in self.catalog for c in g["channels"] if c["platform"] == "youtube"]
        entered += [panel.rows["youtube"].edit.text() for panel in self.panels]
        self.run(follows.fetch(self.accounts, entered), then=self._follows_ready, on_error=self._follows_failed)

    def _follows_failed(self) -> None:
        self._follows_busy = False

    def _follows_ready(self, result: follows.Follows) -> None:
        self._follows_busy = False
        self.statusBar().clearMessage()
        existing = {key for g in self.catalog for _p, _v, key in config_sources(g)}
        for panel in self.panels:
            existing |= panel.keys()
        dialog = FollowsDialog(self, result, [(f["id"], self.folder_title(f)) for f in self.folders], existing)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        folder_id, new_name = dialog.target()
        same = self.folder_named(new_name) if new_name else None
        if same is not None:  # "a new folder" that exists: the groups go into that one
            folder_id, new_name = same["id"], ""
        if new_name:
            folder_id = new_id()
            self.folders.append({"id": folder_id, "name": new_name[:40]})
        groups = dialog.groups(folder_id or self.folders[0]["id"])
        if not groups:
            if new_name:  # an empty new folder is not left behind
                self.folders.pop()
            self.statusBar().showMessage(_("No channel was ticked"), 5000)
            return
        self.catalog.extend(groups)
        self.sidebar_changed()
        self._all_catalog_changed()
        self.save_config()
        self.statusBar().showMessage(_("{n} groups added").format(n=len(groups)), 8000)

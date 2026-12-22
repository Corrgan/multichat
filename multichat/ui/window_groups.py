# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: the channel groups – tabs or side by side, routing of messages to
groups, titles and each group's video tiles. Mixed into MainWindow."""
from __future__ import annotations

import logging

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QCheckBox, QMessageBox, QTabBar

from ..core.config import new_id
from ..core.i18n import _
from ..platforms import display_name
from ..video.tiles import VideoPanel
from .chat_view import MAX_ANIMATED, ChatView
from .groups import GroupPanel, normalize_channel, uptime_text, viewers_text
from .moderation import ActionBar
from .poll_box import PollBox
from .widgets import plain_text

log = logging.getLogger("multichat")

MAX_MESSAGES = 1000  # chat lines per group
MAX_SHARED_SEEN = 5000  # shared chat message IDs remembered per group (more than it shows)
_live_icon: QIcon | None = None


def live_icon() -> QIcon:
    """Red dot for the tab of a group with a live channel."""
    global _live_icon
    if _live_icon is None:
        pix = QPixmap(20, 20)
        pix.fill(QColor(0, 0, 0, 0))
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(0, 0, 0, 0))
        painter.setBrush(QColor("#eb0400"))
        painter.drawEllipse(4, 4, 12, 12)
        painter.end()
        _live_icon = QIcon(pix)
    return _live_icon


class GroupsMixin:
    """Groups part of MainWindow (expects panels, tabs, side, readers, config … from it)."""

    _counted: dict[str, list[GroupPanel]] | None = None  # source key → its groups when the history was last counted
    _sidebar_marks: list[tuple[str, str, bool]] | None = None  # the open groups' (ID, name, live) the sidebar was last told

    def views(self) -> list[ChatView]:
        return [panel.view for panel in self.panels]

    @property
    def view(self) -> ChatView:
        """The chat view of the active group."""
        return self.active_panel().view

    def active_panel(self) -> GroupPanel:
        if self.side_by_side:
            shown = self._side_panels()
            return self._side_active if self._side_active in shown else shown[0]
        i = self.tabs.currentIndex()
        return self.panels[i] if 0 <= i < len(self.panels) else self.panels[0]

    def _visible_panels(self) -> list[GroupPanel]:
        return self._side_panels() if self.side_by_side else [self.active_panel()]

    def _side_panels(self) -> list[GroupPanel]:
        """The groups ticked on their tab – those are shown side by side (all, if none is)."""
        return [pn for pn in self.panels if pn.side] or list(self.panels)

    def _add_tab(self, panel: GroupPanel, index: int | None = None) -> None:
        """A tab for the group (at index, default last), with a tick box: show it side by side or not."""
        index = self.tabs.count() if index is None else index
        self.tabs.insertTab(index, panel.title())  # may switch the tab → _tab_changed shows the right panel
        tick = QCheckBox()
        tick.setChecked(panel.side)
        tick.setToolTip(_("Show this group side by side"))
        tick.toggled.connect(lambda on, pn=panel, t=tick: self._side_ticked(pn, t, on))
        panel.tick = tick
        if self.side_by_side:
            self.tabs.setTabButton(index, QTabBar.ButtonPosition.LeftSide, tick)

    def _set_ticks(self) -> None:
        """Tick boxes on the tabs only side by side. A hidden tab button still takes its
        room in the tab, so it is taken off the tab instead (empty gap before the name)."""
        for i, panel in enumerate(self.panels):
            tick = panel.tick if self.side_by_side else None
            if self.tabs.tabButton(i, QTabBar.ButtonPosition.LeftSide) is not tick:
                self.tabs.setTabButton(i, QTabBar.ButtonPosition.LeftSide, tick)
            if tick is not None:
                tick.show()

    def _side_ticked(self, panel: GroupPanel, tick: QCheckBox, on: bool) -> None:
        if not on and panel.side and sum(pn.side for pn in self.panels) <= 1:
            tick.setChecked(True)  # at least one group stays on screen
            self.statusBar().showMessage(_("At least one group is shown side by side"), 5000)
            return
        panel.side = on
        if self.side_by_side:
            if on:
                self._side_active = panel
            self._show_panels()  # the window keeps its size: the shown groups share it
        self._schedule_save()

    def side_by_side_chosen(self, on: bool) -> None:
        """Side by side switched on in the menu: it starts with the active group only, more
        are added with the tick boxes on the tabs. (Not on start: the saved choice stays.)"""
        if not on or not self.side_by_side:
            return
        i = self.tabs.currentIndex()  # the tab that was selected
        active = self.panels[i] if 0 <= i < len(self.panels) else self.panels[0]
        for i, panel in enumerate(self.panels):
            panel.side = panel is active
            panel.tick.blockSignals(True)
            panel.tick.setChecked(panel.side)
            panel.tick.blockSignals(False)
        self._side_active = active
        self._show_panels()
        self._schedule_save()

    def _add_panel(self, cfg: dict, index: int | None = None) -> GroupPanel:
        video = None
        if self.video_ok:
            video = VideoPanel(self.run, self.config["video"], self.audio)
            video.changed.connect(self._schedule_save)
        panel = GroupPanel(cfg, len(self.panels), video)
        panel.quiet.on_rate = self.config["quiet_rate"]
        panel.set_action_bar(ActionBar(self.mod, lambda m, pn=panel: pn in self.panels_for(m)))
        sizes = self.config["video"].get("sizes") or [440, 860]
        panel.split.setSizes([int(x) for x in sizes[:2]])
        panel.split.splitterMoved.connect(lambda _pos, _i, pn=panel: self._split_moved(pn))
        v = panel.view
        v.document().setMaximumBlockCount(MAX_MESSAGES)
        v.name_clicked.connect(self.on_anchor)
        v.rerender_needed.connect(lambda pn=panel: self.render_all(pn))  # e.g. its font size changed
        v.image_failed.connect(self._image_changed)
        v.image_restored.connect(self._image_changed)
        v.name_context.connect(self.on_name_context)
        panel.poll_box = PollBox(self.poll_box_vote)  # running polls/predictions, above the chat
        panel.chat_lay.insertWidget(panel.chat_lay.indexOf(panel.action_bar), panel.poll_box)
        v.follow_changed.connect(lambda following, pn=panel: self._follow_changed(pn, following))
        v.held = False  # messages arrived while scrolled up
        if self.panels:  # same look as the others
            v.set_font_px(self.panels[0].view.font_px)
            v.alerts_cfg = self.panels[0].view.alerts_cfg
            v.selected = self.panels[0].view.selected
            v.own = self.panels[0].view.own
            v.keywords = self.panels[0].view.keywords
            v.max_animated = self.panels[0].view.max_animated
        panel.toggle_row.connect(self.toggle_row)
        panel.connect_group.connect(self.connect_group)
        panel.disconnect_group.connect(self.disconnect_group)
        panel.remove_group.connect(self.remove_group)
        panel.renamed.connect(lambda _p: self._update_titles())
        panel.changed.connect(self._schedule_save)
        panel.rows_changed.connect(lambda _p: self._rows_changed())
        if video is not None and hasattr(self, "video_action"):
            video.setVisible(self.video_action.isChecked())
        return self._append_panel(panel, index)

    def _append_panel(self, panel: GroupPanel, index: int | None = None) -> GroupPanel:
        """The group at index (default: last): in the splitter (re-adding only moves it), as a tab, titles updated."""
        index = len(self.panels) if index is None else index
        self.panels.insert(index, panel)
        if not self.side_by_side:
            panel.hide()  # otherwise the splitter shows it at once and squeezes the group on screen for a moment
        self.side.insertWidget(index, panel)
        panel.setVisible(self.side_by_side)
        self._add_tab(panel, index)
        if hasattr(self, "pause_action"):  # "Pause chat" holds for new and reused groups too
            panel.view.set_paused(self.pause_action.isChecked())
        for j, pn in enumerate(self.panels):
            pn.set_index(j)
        self._rows_changed()
        self._update_titles()
        return panel

    def _reuse_panel(self, cfg: dict, index: int | None = None) -> GroupPanel | None:
        """A closed group, emptied, taking over cfg (see _detach)."""
        if not self._spare:
            return None
        panel = self._spare.pop()
        panel.load(cfg)
        panel.set_index(len(self.panels))
        panel.quiet.on_rate = self.config["quiet_rate"]  # may have changed while it was closed
        first = self.panels[0].view
        panel.view.set_font_px(first.font_px)  # may have changed meanwhile
        panel.view.alerts_cfg = first.alerts_cfg
        panel.view.selected = first.selected
        panel.view.own = first.own
        panel.view.keywords = first.keywords
        panel.view.max_animated = first.max_animated
        if panel.video is not None:
            panel.video.setVisible(self.video_action.isChecked())
        return self._append_panel(panel, index)  # already in the splitter: only moves (same parent)

    def _split_moved(self, panel: GroupPanel) -> None:
        """Chat/video width: the same for all groups (side by side each keeps its own until
        it is changed)."""
        sizes = panel.split.sizes()
        if len(sizes) == 2 and min(sizes) > 0:
            self.config["video"]["sizes"] = sizes
            self._schedule_save()

    # ---- the catalog: all groups; the panels are the open ones ------------------- #
    def group_cfg(self, gid: str) -> dict | None:
        return next((g for g in self.catalog if g["id"] == gid), None)

    def panel_of(self, gid: str) -> GroupPanel | None:
        return next((pn for pn in self.panels if pn.gid == gid), None)

    def sync_catalog(self) -> None:
        """The open groups' entries take over their panels' settings. The panels are in the
        order of the catalog (see open_group), a dragged tab swaps the open entries' places."""
        slots = [i for i, g in enumerate(self.catalog) if self.panel_of(g["id"]) is not None]
        for i, panel in zip(slots, self.panels):
            self.catalog[i] = panel.to_config()

    def open_group(self, gid: str) -> GroupPanel | None:
        """The group as a tab (placed as in the catalog) and selected."""
        panel = self.panel_of(gid)
        cfg = self.group_cfg(gid)
        if panel is None:
            if cfg is None:
                return None
            index = sum(1 for g in self.catalog[:self.catalog.index(cfg)] if self.panel_of(g["id"]) is not None)
            cfg["open"] = True
            panel = self._reuse_panel(cfg, index) or self._add_panel(cfg, index)
            self.sidebar_changed(rebuild=False)
        self._side_active = panel
        self.tabs.setCurrentIndex(self.panels.index(panel))
        self.side_action.setEnabled(len(self.panels) > 1)
        if self.side_by_side:
            self._fit_width()
        self.save_config()
        return panel

    def add_group(self, folder: str | None = None) -> GroupPanel | None:
        """A new, empty group (in the selected folder), open as the last tab."""
        folder = folder or self.current_folder()
        cfg = {"id": new_id(), "name": "", "channels": [], "side": True, "quiet": False,
               "folder": folder, "open": False, "watch": False}
        self.catalog.append(cfg)
        panel = self.open_group(cfg["id"])
        self.sidebar_changed()
        if panel is not None:
            panel.rows["twitch"].edit.setFocus()
        return panel

    def _detach(self, panel: GroupPanel) -> dict | None:
        """The group leaves the tabs: its settings go back to the catalog, the panel is kept
        hidden and reused for the next group that is opened."""
        self.disconnect_group(panel)
        cfg = self.group_cfg(panel.gid)
        if cfg is not None:
            cfg.update(panel.to_config())
            cfg["open"] = False
        i = self.panels.index(panel)
        self.panels.remove(panel)
        self.tabs.blockSignals(True)
        self.tabs.removeTab(i)
        self.tabs.blockSignals(False)
        # Kept hidden and reused for the next group: destroying its video players
        # blocked the window for ~0.3 s (GPU decoder teardown on the UI thread).
        panel.hide()
        panel.reset(len(self.panels))
        panel.poll_box.keep_only(set())
        if panel.video is not None:
            panel.video.set_entries([], shown=False)
            panel.video.forget(set())  # stopped, kept for reuse
        self._spare.append(panel)
        for j, pn in enumerate(self.panels):
            pn.set_index(j)
        if len(self.panels) < 2 and self.side_action.isChecked():
            self.side_action.setChecked(False)
        self.side_action.setEnabled(len(self.panels) > 1)
        self._rows_changed()
        self._show_panels()
        return cfg

    def close_group(self, panel: GroupPanel) -> bool:
        """Tab closed: the group stays in the sidebar (its chat history of this session is gone).
        One group always stays open."""
        if len(self.panels) <= 1:
            self.statusBar().showMessage(_("At least one group stays open"), 5000)
            return False
        self._detach(panel)
        self.sidebar_changed()
        self.save_config()
        return True

    def remove_group(self, panel: GroupPanel) -> None:
        """Deletes the group and its channel list for good."""
        if len(self.panels) <= 1:
            return
        if panel.keys() and QMessageBox.question(
            self, _("Remove group"), plain_text(
                _("Remove the group “{name}” and its channel list?").format(name=panel.title()))
        ) != QMessageBox.StandardButton.Yes:
            return
        gid = panel.gid
        self._detach(panel)
        self.catalog[:] = [g for g in self.catalog if g["id"] != gid]
        self._all_catalog_changed()
        self.sidebar_changed()
        self.save_config()

    def toggle_side_by_side(self, on: bool) -> None:
        """Groups next to each other (chat 1 | videos 1 | chat 2 | videos 2 …), or as tabs."""
        active = self.active_panel() if self.panels else None
        self.side_by_side = bool(on and len(self.panels) > 1)
        self._side_active = active if active is not None and active.side else None
        if not self.side_by_side and active in self.panels:
            self.tabs.setCurrentIndex(self.panels.index(active))
        self._show_panels()
        if self.side_by_side:
            QTimer.singleShot(0, self._fit_width)  # after side_by_side_chosen has picked the groups

    def _fit_width(self) -> None:
        """Side by side switched on: a small window grows a little for the shown groups.
        A maximized or full-screen window is left alone (resizing it made it jump)."""
        if not self.side_by_side or self.isMaximized() or self.isFullScreen():
            return
        per = 900 if self.video_ok and self.video_action.isChecked() else 420
        screen = self.screen().availableGeometry().width() if self.screen() else 1920
        want = min(screen, per * len(self._side_panels()))
        if self.width() < want:
            self.resize(want, self.height())

    def switch_group(self, index: int) -> None:
        """To the group of this tab (keyboard)."""
        if not 0 <= index < len(self.panels):
            return
        if index != self.tabs.currentIndex():
            self.tabs.setCurrentIndex(index)
        elif self.side_by_side:  # side by side the active group can be another than the selected tab
            self._tab_changed()

    def step_group(self, step: int) -> None:
        """To the next or previous group on screen (side by side) or tab, round the end."""
        panels = self._side_panels() if self.side_by_side else self.panels
        i = panels.index(self.active_panel())
        self.switch_group(self.panels.index(panels[(i + step) % len(panels)]))

    def _tab_changed(self) -> None:
        if not self.side_by_side:
            self._show_panels()
            return
        i = self.tabs.currentIndex()  # side by side: a click on a shown group's tab makes it the active one
        if 0 <= i < len(self.panels) and self.panels[i].side and self.panels[i] is not self._side_active:
            self._side_active = self.panels[i]
            self._active_changed()

    def _show_panels(self) -> None:
        """Tabs: only the active group. Side by side: the groups ticked on their tab."""
        if not self.panels:
            return
        self._set_ticks()
        active = self.active_panel()
        shown = self._side_panels()
        for panel in self.panels:
            sized = panel is active and panel.isHidden() and not self.side_by_side
            if sized:
                # the splitter keeps hidden groups at their minimum width and corrects that only after they are
                # shown: a full chat would be laid out twice (~40 + 55 ms)
                panel.setGeometry(self.side.contentsRect())
                panel.split.refresh()  # shown for the first time: without the handle of a hidden video area
            panel.setVisible(panel in shown if self.side_by_side else panel is active)
            if sized:  # else the splitter takes it for the group's own wish: a larger share side by side
                panel.setAttribute(Qt.WidgetAttribute.WA_Resized, False)
        self._active_changed()

    def _focus_changed(self, _old, new) -> None:
        if not self.side_by_side or new is None:
            return
        for panel in self.panels:
            if panel.isAncestorOf(new) and panel is not self._side_active:
                self._side_active = panel
                self._active_changed()
                break

    def _active_changed(self) -> None:
        """Another group is active: its videos are shown, the send line targets it."""
        if not self.panels:
            return
        for panel in self._visible_panels():
            panel.unread = panel.mentions = 0
        self._update_titles()
        self._refresh_targets()
        self._update_video()
        for v in self.views():
            v.update_animations()  # hidden tabs pause their animations
        self._resume_renders()

    def _update_titles(self) -> None:
        """The tabs' texts, dots and tooltips. This runs with every batch of messages while a group is
        hidden: only what changed is set (each setter lays out the tab bar again), and the sidebar, which
        shows no unread counters, is only told about other names or dots."""
        tabs, marks = self.tabs, []
        for i, panel in enumerate(self.panels):
            text = name = panel.title()
            live = [(r, self._uptime(r.key())) for r in panel.all_rows() if self._is_live(r.key())]
            # how long the streamer has been live: one channel's answer is enough (the rows
            # are in the order Twitch, Kick, YouTube)
            running = next((up for _r, up in live if up is not None), None)
            if running is not None:
                text += f" · {uptime_text(running)}"
            counts = [n for r, _up in live if (n := self._viewers(r.key())) is not None]
            if counts:  # the streamer's audience over all platforms that say
                text += f" · 👥 {viewers_text(sum(counts))}"
                if panel.stats is not None:
                    panel.stats.see_viewers(sum(counts))
            if panel.unread:
                text += f" ({'@' if panel.mentions else ''}{min(panel.unread, 999)})"
            marks.append((panel.gid, name, bool(live)))
            if i < tabs.count():
                color = QColor("#ff9a3c") if panel.mentions else QColor()
                if tabs.tabText(i) != text:
                    tabs.setTabText(i, text)
                if tabs.tabTextColor(i) != color:
                    tabs.setTabTextColor(i, color)
                names = [f"{display_name(r.platform)} · {r.value()}"
                         + (" (" + _("{duration} h").format(duration=uptime_text(up)) + ")" if up is not None else "")
                         + (" · " + _("{n} watching").format(n=f"{n:,}".replace(",", "\u202f"))
                            if (n := self._viewers(r.key())) is not None else "")
                         for r, up in live]
                if tabs.tabIcon(i).isNull() == bool(live):
                    tabs.setTabIcon(i, live_icon() if live else QIcon())
                tabs.setTabToolTip(i, _("Live: {channels}").format(channels=", ".join(names)) if live else "")
            panel.remove_btn.setVisible(len(self.panels) > 1)
        if marks != self._sidebar_marks:
            self._sidebar_marks = marks
            self.sidebar_changed(rebuild=False)

    def _is_live(self, key: str) -> bool:
        watch = getattr(self, "live_watch", None)
        return bool(key) and watch is not None and bool(watch.live.get(key))

    def _uptime(self, key: str) -> float | None:
        watch = getattr(self, "live_watch", None)
        return watch.uptime(key) if watch is not None and key else None

    def _viewers(self, key: str) -> int | None:
        watch = getattr(self, "live_watch", None)
        return watch.viewer_count(key) if watch is not None and key else None

    def _live_changed(self) -> None:
        """A channel went live or offline, or a minute has passed: the dots next to the
        channels, and the dots and running times on the tabs."""
        for panel in self.panels:
            for row in panel.all_rows():
                row.set_live(self._is_live(row.key()), self._uptime(row.key()))
        self._sidebar_marks = None  # the sidebar is told in any case: also the dots of groups that are not open
        self._update_titles()

    def _tab_moved(self, source: int, target: int) -> None:
        """A tab was dragged to another place: the groups follow – in the list (what is
        saved, the order side by side and the overlay's group numbers go by it)."""
        if not (0 <= source < len(self.panels) and 0 <= target < len(self.panels)):
            return
        self.panels.insert(target, self.panels.pop(source))
        for j, panel in enumerate(self.panels):
            panel.set_index(j)
            self.side.insertWidget(j, panel)  # same parent: only its place changes
        self.sync_catalog()
        self.sidebar_changed()
        self._rows_changed()
        self._show_panels()
        self._schedule_save()

    def resort_panels(self) -> None:
        """The catalog was sorted in the sidebar: the tabs follow (their order is the catalog's)."""
        order = {g["id"]: i for i, g in enumerate(self.catalog)}
        want = sorted(self.panels, key=lambda pn: order.get(pn.gid, len(order)))
        if want == self.panels:
            return
        active = self.active_panel()
        self.tabs.blockSignals(True)
        for i, panel in enumerate(want):
            j = self.panels.index(panel)
            if j != i:
                self.panels.insert(i, self.panels.pop(j))
                self.tabs.moveTab(j, i)
        self.tabs.blockSignals(False)
        for j, panel in enumerate(self.panels):
            panel.set_index(j)
            self.side.insertWidget(j, panel)
        self.tabs.setCurrentIndex(self.panels.index(active))
        self._rows_changed()
        self._show_panels()

    def _rows_changed(self) -> None:
        """A channel was edited: routing, titles, buttons and send targets follow."""
        if getattr(self, "live_watch", None) is not None:
            self.live_watch.rows_changed()
            for panel in self.panels:
                for row in panel.all_rows():
                    row.set_live(self._is_live(row.key()), self._uptime(row.key()))
        self._route = {}
        for panel in self.panels:
            for key in panel.keys():  # noqa: SIM118 – GroupPanel.keys() is a method, not a dict
                self._route.setdefault(key, []).append(panel)
            panel.poll_box.keep_only(panel.keys())  # a click there would vote in a channel the group doesn't have
            if panel.video is not None:
                panel.video.forget(panel.keys())  # tiles of channels the group doesn't have any more
        old, new = self._counted or {}, {**self._route, "": self.panels[:1]}  # "": messages without a source (see panels_for)
        moved = {key for key in {*old, *new} if set(old.get(key, ())) != set(new.get(key, ()))}
        self._counted = new
        self.message_log.regroup(self.panels_for, moved)  # history counted under the new routing
        for key in [k for k in self.readers if k not in self._route]:
            # the channel was changed or its group removed: its chat would run on unseen
            self._stop_reader(key)
            log.info("%s: connection closed (no group shows it any more)", key)
        if any(m.source in moved for v in self.views() for m in v.retained_messages.values()):
            self._sync_retained_routes()
        self._update_titles()  # an unnamed group is named after its first channel
        for panel in self.panels:
            if panel.action_bar is not None:
                panel.action_bar.refresh()  # the selected user may belong to another group now
        self._restore_statuses()
        self._update_conn_buttons()
        self._refresh_targets()
        self._update_video()  # e.g. a video box was ticked
        self.poll_group_moved()

    def _schedule_save(self) -> None:
        if not hasattr(self, "_save_timer"):
            self._save_timer = QTimer(self, singleShot=True, interval=800)
            self._save_timer.timeout.connect(self.save_config)
        self._save_timer.start()

    def panels_for(self, msg) -> list[GroupPanel]:
        """Groups that show this message. Every reader sets the source; a message without one
        (only possible from code that adds messages directly) goes to the first group."""
        if msg.source:
            panels = self._route.get(msg.source, [])
            if getattr(msg, "shared_id", ""):  # Twitch shared chat: one copy per group, not one per channel
                panels = [pn for pn in panels if pn.shared_seen.get(msg.shared_id, msg.uid) == msg.uid]
            return panels
        return [self.panels[0]]

    def note_shared(self, msg) -> None:
        """Remembers the first copy of a shared chat message in each of its groups (before panels_for)."""
        if not msg.shared_id or not msg.source:
            return
        for panel in self._route.get(msg.source, []):
            seen = panel.shared_seen
            if msg.shared_id not in seen:
                seen[msg.shared_id] = msg.uid
                while len(seen) > MAX_SHARED_SEEN:
                    seen.popitem(last=False)

    def toggle_low_resources(self, on: bool) -> None:
        """View → Low resources: emotes not animated, videos in 360p – for streaming and chatting on one PC."""
        self.config["video"]["low_resources"] = on
        for v in self.views():
            v.max_animated = 0 if on else MAX_ANIMATED
            v.update_animations()
        for panel in self.panels:
            if panel.video is not None:
                panel.video.set_low_resources(on)
        self.save_config()

    def toggle_low_latency(self, on: bool) -> None:
        """View → Low video delay: running streams are opened again with the new setting."""
        self.config["video"]["low_latency"] = on
        for panel in self.panels:
            if panel.video is not None:
                panel.video.set_low_latency(on)

    def toggle_video(self, on: bool, resize: bool = True) -> None:
        for panel in self.panels:
            if panel.video is None:
                continue
            if not on:
                panel.video.set_entries([], shown=False)
                panel.video.stop_all()  # saves bandwidth
            panel.video.setVisible(on)
        if on:
            if resize and self.width() < 900:
                self.resize(1300, max(self.height(), 820))
            self._update_video()  # already connected → start the streams right away

    def _video_entries(self, panel: GroupPanel) -> list[tuple[str, str, str]]:
        """The group's connected channels with the video box ticked."""
        entries, seen = [], set()
        for row in panel.all_rows():
            key = row.key()
            if key and key in self.readers and row.video.isChecked() and key not in seen:
                seen.add(key)
                entries.append((key, row.platform, row.value()))
        return entries

    def _update_video(self) -> None:
        """Each group shows its own videos while it is on screen; hidden groups' tiles keep
        running muted for a while (see VideoPanel.set_entries)."""
        if not hasattr(self, "video_action") or not self.video_action.isChecked():
            return
        visible = self._visible_panels()
        for panel in self.panels:
            if panel.video is not None:
                panel.video.set_entries(self._video_entries(panel), shown=panel in visible)
                panel.video.stop_hidden(set(self.readers))  # disconnected channels: stop right away

    normalize_channel = staticmethod(normalize_channel)

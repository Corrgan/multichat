# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: the way of a chat message from the readers' mailbox into the groups'
chat views – batching, the bounded history, full and partial re-renders, deletions.
Mixed into MainWindow."""
from __future__ import annotations

import logging
import sys
import time

from ..chat import ChatMessage, Deletion
from ..chat.message_log import MessageLog
from ..chat.models import PollState
from ..chat.session_stats import SessionStats
from ..core.i18n import _
from ..overlay.server import deletion_payload, message_payload
from ..platforms import favicons, get_platform
from .groups import GroupPanel
from .window_groups import MAX_MESSAGES

log = logging.getLogger("multichat")

FLUSH_MS = 100  # incoming messages are shown in batches – busy chats send hundreds per second
CATCH_UP_LINES = 10  # missed lines added per event-loop turn (a tenth of them if they are many)


class MessagesMixin:
    """Message part of MainWindow (expects messages, panels, filters, overlay, mod, _incoming
    and the flush/render timers from it)."""

    def known_messages(self):
        """Bounded union of live history and passages still displayed in paused groups."""
        seen = set()
        for messages in (self.messages, *(v.retained_messages for v in self.views())):
            for uid, message in messages.items():
                if uid not in seen:
                    seen.add(uid)
                    yield message

    def message_by_uid(self, uid: int) -> ChatMessage | None:
        message = self.messages.get(uid)
        if message is not None:
            return message
        return next((v.retained_messages[uid] for v in self.views() if uid in v.retained_messages), None)

    def _sync_retained_routes(self) -> None:
        """Remove a departed source from the paused model before it can be rebuilt."""
        for panel in self.panels:
            view = panel.view
            removed = [uid for uid, message in view.retained_messages.items() if panel not in self.panels_for(message)]
            if not removed:
                continue
            for uid in removed:
                del view.retained_messages[uid]
            if not view.retained_messages:
                view.reset_history()  # a replacement source starts following immediately
            self.render_all(panel)

    def add_message(self, msg: ChatMessage) -> None:
        """Queues a message; _flush_messages shows the batch (one layout pass instead of one per message)."""
        if self._closing:
            return
        self._incoming.put(msg)
        self._schedule_flush()

    def _schedule_flush(self, urgent: bool = False) -> None:
        if self._closing:
            return
        if urgent:
            self._flush_timer.stop()
            self._flush_messages()
            return
        if not self._flush_timer.isActive():
            self._flush_timer.start(FLUSH_MS)

    def _flush_messages(self) -> None:
        try:
            self._flush_batch()
        finally:  # also if a line of the batch raised: what was deleted must not stay readable
            self._show_deletions()

    def _flush_batch(self) -> None:
        if self._closing:
            return
        events = self._incoming.take(MAX_MESSAGES)
        if not events:
            return
        if len(self._incoming):
            self._flush_timer.start(0)  # yield to Qt between bounded batches
        if self._incoming.dropped > self._reported_drops and time.monotonic() >= self._loss_report_at:
            dropped = self._incoming.dropped - self._reported_drops
            self._reported_drops = self._incoming.dropped
            self._loss_report_at = time.monotonic() + 5
            log.warning("Chat overloaded: dropped %d events (%d total)", dropped, self._incoming.dropped)
            self.statusBar().showMessage(_("Chat overloaded: {n} events dropped").format(n=dropped), 5000)
        batch = []
        record = []  # what the chat log gets, in the order it happened
        retained = None  # what only paused views still show, looked up once for a wave of bans
        for msg in events:
            if isinstance(msg, Deletion):
                if retained is None:
                    retained = MessageLog(sys.maxsize)
                    for m in self._retained_only():
                        retained.add(m, (None,))
                self._apply_deletion(msg, retained)
                record.append(msg)
                continue
            if isinstance(msg, PollState):
                self.poll_box_state(msg)
                self.prediction_state(msg)
                continue
            self.note_shared(msg)
            if msg.shared_id and not self.panels_for(msg):
                continue  # a copy of a shared chat message every group of it shows already
            batch.append(msg)
            record.append(msg)
            self.translations.prepare(msg)  # a cached translation is shown at once, also in the overlay
            # where the platform doesn't flag a chatter's first message itself: derive it from this session
            if (not get_platform(msg.platform).marks_first_chat and (not msg.event or msg.reply_to) and msg.parts
                    and self.first_chatters.is_first(msg)):
                note = f" · {msg.event_text}" if msg.reply_to else ""  # "… · Replying to …"
                msg.event, msg.event_text = "notice", _("First message in this session") + note
                msg.first_chat = True
            panels = self.panels_for(msg)
            for pn in panels:  # stream summary when the group is disconnected
                if pn.stats is None:
                    pn.stats = SessionStats(msg.timestamp)
                pn.stats.add(msg)
            self.message_log.add(msg, panels)  # also drops what no group counts among its newest
            retained = None  # … which a paused view may still show
            if self.overlay.running:
                groups = [i + 1 for i, pn in enumerate(self.panels) if pn in panels]
                self.overlay.publish(message_payload(msg, self.view.alerts_cfg, groups))
            self.mod.observe(msg)
        self._show_deletions()  # before anything below can ask for a (later) full re-render
        self._msg_count += len(batch)
        if self.chat_log.enabled:  # View → Save chat log (local, opt-in)
            for msg in record:
                if isinstance(msg, Deletion):
                    self.chat_log.write_deletion(msg)
                else:
                    self.chat_log.write(msg)
            self.chat_log.flush()
        self.count_votes(batch)
        visible = self._visible_panels()
        for panel in self.panels:
            shown = [m for m in batch if self.filters[m.platform].isChecked() and panel in self.panels_for(m)]
            q = panel.quiet  # per group: a big channel's pace says nothing about your own
            switched = q.feed(time.monotonic(), len(shown))
            if switched is True:
                self.statusBar().showMessage(_("Quiet mode in {group}: the chat is very fast – only mods, VIPs, subs, "
                                               "alerts and mentions are shown").format(group=panel.title()), 10000)
            elif switched is False:
                self.statusBar().showMessage(_("Quiet mode in {group} ended ({n} lines were not shown)").format(
                    group=panel.title(), n=q.hidden), 10000)
            if q.active:
                keep = [m for m in shown if q.keeps(m) or panel.view.wants_attention(m)]
                kept = {m.uid for m in keep}
                q.hide(m for m in shown if m.uid not in kept)
                shown = keep
            if not shown:
                continue
            if panel not in visible:  # counter on the tab
                panel.unread += len(shown)
                panel.mentions += sum(panel.view.wants_attention(m) for m in shown)
            v = panel.view
            if not v.follow:
                # scrolled up: the view stays as it is (appending would also drop lines at the top and
                # move the text you are reading); everything is shown when you return to the bottom
                v.note_unseen(len(shown))
                v.held = True
                continue
            if self._rerender_due(panel) or panel in self._catch_up:
                continue  # a full re-render is due anyway, or the lines missed before these come first
            v.retain_messages(shown, MAX_MESSAGES)
            v.append_many(v.items(shown))  # scrolls along
            if v.needs_compaction:
                self.render_all(panel)  # empties Qt's per-image format list (see COMPACT_AFTER)
        if any(p not in visible for p in self.panels):
            self._update_titles()

    def render_all(self, panel: GroupPanel | None = None) -> None:
        """Requests a full re-render (filters, deletions, failed images) of all groups or of
        one; coalesced. Hidden tabs wait until shown; visible groups yield between rebuilds."""
        if self._closing:
            return
        if panel is None:
            self._rerender = None
        elif self._rerender is not None:
            self._rerender.add(panel)
        self._render_timer.start()

    def _rerender_due(self, panel: GroupPanel) -> bool:
        return panel in self._render_pending or (
            self._render_timer.isActive() and (self._rerender is None or panel in self._rerender))

    def _follow_changed(self, panel: GroupPanel, following: bool) -> None:
        """Back at the newest message: only what the view missed is added (_catch_up_now)."""
        if following and not self._closing and not self._rerender_due(panel):
            self._catch_up.add(panel)
            self._render_step_timer.start()

    def _group_messages(self, panel: GroupPanel) -> list[ChatMessage]:
        """What a following group shows: its newest messages, without the platforms switched off
        and what quiet mode leaves out."""
        on = {platform for platform, box in self.filters.items() if box.isChecked()}
        sources = {source for source, panels in self._route.items() if panel in panels}
        # panels_for() only where the source does not decide: 1 instead of 7 ms for 5000 messages
        return [m for m in self.messages.values() if m.platform in on and
                (m.source in sources if m.source and not m.shared_id else panel in self.panels_for(m))
                and not panel.quiet.hides(m)][-MAX_MESSAGES:]

    def _catch_up_now(self, panel: GroupPanel) -> None:
        """Adds the lines that are missing at the end, nothing if none is. Compared with the lines
        really shown – no flag knows all reasons for a gap (a filter hid every arriving line, lines
        fell out of the history …). Anything but lines missing at the end needs a full re-render.
        Many are added over several turns; until all are there, new messages wait as missed ones."""
        v = panel.view
        if not v.follow or self._rerender_due(panel):
            return  # scrolled up again meanwhile, or everything is drawn anew anyway
        shown = v.shown_uids()
        messages = self._group_messages(panel)
        missing = messages
        if shown and messages:
            # older lines than the history still has may stay: following keeps them as well
            start = shown.index(messages[0].uid) if messages[0].uid in shown else len(shown)
            known = len(shown) - start
            if not known or shown[start:] != [m.uid for m in messages[:known]]:
                self.render_all(panel)
                return
            missing = messages[known:]
        portion = max(CATCH_UP_LINES, len(missing) // 10)
        v.held = len(missing) > portion
        if v.held:
            self._catch_up.add(panel)
            missing = missing[:portion]
        kept = [v.retained_messages[uid] for uid in shown if uid in v.retained_messages]
        v.retain_messages([*kept, *missing], MAX_MESSAGES, replace=True)
        if missing:
            v.append_many(v.items(missing))
            if v.needs_compaction:
                self.render_all(panel)

    def _render_now(self) -> None:
        due, self._rerender = self._rerender, set()
        self._render_pending.update(self.panels if due is None else due)
        self._catch_up -= self._render_pending
        self._flush_messages()
        self._render_step()

    def _resume_renders(self) -> None:
        if self._catch_up or self._render_pending.intersection(self._visible_panels()):
            self._render_step_timer.start()

    def _render_step(self) -> None:
        """At most one bounded document rebuild (or catching up) per Qt event-loop turn."""
        self._render_pending.intersection_update(self.panels)
        self._catch_up.intersection_update(self.panels)
        visible = self._visible_panels()
        panel = next((p for p in (*visible, *self.panels) if p in self._catch_up), None)
        if panel is not None:
            self._catch_up.discard(panel)
            self._catch_up_now(panel)
            self._resume_renders()
            return
        panel = next((p for p in visible if p in self._render_pending), None)
        if panel is None:
            return
        self._render_pending.discard(panel)
        v = panel.view
        if v.follow:
            v.held = False
            messages = self._group_messages(panel)
            v.retain_messages(messages, MAX_MESSAGES, replace=True)
        else:
            messages = [m for m in v.retained_messages.values()
                        if self.filters[m.platform].isChecked() and panel in self.panels_for(m)]
        v.rebuild(v.items(messages))
        self._resume_renders()

    def apply_deletion(self, ev: Deletion) -> None:
        if self._closing:
            return
        self._incoming.put(ev)
        self._flush_messages()  # queued messages/deletions retain per-source order

    def _retained_only(self):
        """Messages only a paused group still shows (no longer in the live history)."""
        seen = set(self.messages)
        for v in self.views():
            for uid, m in v.retained_messages.items():
                if uid not in seen:
                    seen.add(uid)
                    yield m

    def _apply_deletion(self, ev: Deletion, retained: MessageLog) -> None:
        for m in (*self.message_log.for_deletion(ev), *retained.for_deletion(ev)):
            if m.platform != ev.platform or m.deleted:
                continue
            if ev.source and m.source and m.source != ev.source:
                continue  # a ban in one channel doesn't touch another channel of the platform
            if ev.clear_all or (ev.msg_id and m.msg_id == ev.msg_id) or (ev.user_id and m.user_id == ev.user_id):
                m.deleted = True
                self._deleted.append(m)
        self.overlay.publish(deletion_payload(ev))
        self.mod.apply_deletion(ev)

    def _show_deletions(self) -> None:
        """Strikes the lines of all deletions of a batch at once, in the same turn of the event loop."""
        if self._deleted:
            deleted, self._deleted = self._deleted, []
            self.update_lines(deleted, gathered=True)
            self.mod.history_changed.emit()

    def _image_changed(self, key: str) -> None:
        """An image failed (its lines show the name instead) or arrived after all."""
        if any(key in urls for urls in favicons().values()):  # platform icon: every line shows it
            self.render_all()
        elif not self._closing:
            self._changed_images.add(key)
            if not self._image_timer.isActive():
                self._image_timer.start()

    def _show_changed_images(self) -> None:
        """The lines of all images that failed or came back within a moment, each line once."""
        keys, self._changed_images = self._changed_images, set()
        lines = {m.uid: m for key in keys for m in self.message_log.with_image(key)}
        lines.update((m.uid, m) for m in self._retained_only() if any(p[1] in keys for p in m.parts))
        self.update_lines(lines.values(), gathered=True)

    def update_lines(self, msgs, *, gathered: bool = False) -> None:
        """Re-renders just these messages' lines (busy chats delete and time out all the time –
        rebuilding the whole view each time made the window stutter). gathered: the changes of a
        whole batch, shown right now however many lines they are."""
        if self._closing:
            return
        msgs = list(msgs)
        for panel in self.panels:
            if self._rerender_due(panel):
                continue  # a full re-render of this group is due anyway
            shown = [m for m in msgs if self.filters[m.platform].isChecked() and panel in self.panels_for(m)
                     and (panel.view.follow or m.uid in panel.view.retained_messages)]
            if len(shown) > 200 and not gathered:  # e.g. selecting a very active user
                self.render_all(panel)
                continue
            if shown:
                panel.view.update_messages(panel.view.items(shown), gathered=gathered)
                if panel.view.needs_compaction:
                    panel.view.compact()

    def set_selected_user(self, key) -> None:
        """Highlight of the selected user's name in every group."""
        for v in self.views():
            v.selected = key

    def clear_chat(self) -> None:
        self._incoming.clear()
        self.message_log.clear()
        for v in self.views():
            v.reset_history()

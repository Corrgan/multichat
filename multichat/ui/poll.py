# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: a poll in the chat of all platforms (chat/poll.py counts) – the dialog
that starts it, the bar above the input that shows it, the overlay box. Mixed into MainWindow."""
from __future__ import annotations

import logging
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..chat.poll import MAX_OPTIONS, MIN_OPTIONS, ChatPoll
from ..core.i18n import _
from ..platforms import KEYS, display_name, get_platform

log = logging.getLogger("multichat")

MAX_QUESTION, MAX_OPTION = 120, 40
NATIVE_WAIT_S = 8  # a platform that hasn't answered by then gets no poll of its own (usually it takes a second or two)
NATIVE_OVER = {"COMPLETED", "TERMINATED", "ARCHIVED", "CLOSED"}  # what Twitch and YouTube call an ended poll
OVERLAY_EVERY_MS = 500  # the overlay box follows the votes at most twice a second


def _account(platform: str) -> type:
    return get_platform(platform).runtime().Account


def native_poll_platforms() -> list[str]:
    """The platforms with polls of their own (run alongside the chat poll), in UI order."""
    return [p for p in KEYS if _account(p).native_poll_max]


class PollDialog(QDialog):
    """Question, options, time limit and whether to announce it in the chats."""

    def __init__(self, parent: QWidget, can_send: bool, reasons: dict[str, str] | None = None) -> None:
        """reasons: platform → why its own poll can't run alongside ("" or missing = it can)."""
        super().__init__(parent)
        self.setWindowTitle(_("Chat poll"))
        lay = QVBoxLayout(self)
        intro = QLabel(_("Viewers answer with !1, !2 … in the chat – on Twitch, Kick and YouTube at once. "
                         "One vote per person, a later one replaces it. Counted in the channels of the "
                         "active group."))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.question = QLineEdit()
        self.question.setMaxLength(MAX_QUESTION)
        form.addRow(_("Question:"), self.question)
        self.options: list[QLineEdit] = []
        for i in range(MAX_OPTIONS):
            e = QLineEdit()
            e.setMaxLength(MAX_OPTION)
            if i >= MIN_OPTIONS:
                e.setPlaceholderText(_("(optional)"))
            e.textChanged.connect(self._check)
            self.options.append(e)
            form.addRow(f"!{i + 1}", e)
        self.minutes = QSpinBox()
        self.minutes.setRange(0, 60)
        self.minutes.setValue(2)
        self.minutes.setSpecialValueText(_("until I end it"))
        before, _sep, after = _("{n} min").partition("{n}")
        self.minutes.setPrefix(before)
        self.minutes.setSuffix(after)
        form.addRow(_("Duration:"), self.minutes)
        lay.addLayout(form)
        self.announce = QCheckBox(_("Announce the poll and its result in the chats"))
        self.announce.setChecked(can_send)
        self.announce.setEnabled(can_send)
        if not can_send:
            self.announce.setToolTip(_("Log in under “Accounts” to send"))
        lay.addWidget(self.announce)
        # the platforms' own polls alongside: viewers click there, MultiChat adds their votes
        self.native: dict[str, QCheckBox] = {}
        self._native_why = {p: (reasons or {}).get(p, "") for p in native_poll_platforms()}
        for platform in self._native_why:
            cb = QCheckBox(_account(platform).native_poll_texts()["label"])
            cb.setChecked(not self._native_why[platform])
            self.native[platform] = cb
            lay.addWidget(cb)
        self.question.textChanged.connect(self._check)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setText(_("Start poll"))
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self._check()

    def choices(self) -> list[str]:
        return [e.text().strip() for e in self.options if e.text().strip()]

    def natives(self) -> set[str]:
        return {p for p, cb in self.native.items() if cb.isEnabled() and cb.isChecked()}

    def _check(self) -> None:
        n = len(self.choices())
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            bool(self.question.text().strip()) and n >= MIN_OPTIONS)
        for platform, cb in self.native.items():
            account = _account(platform)
            why = self._native_why[platform] or (
                account.native_poll_texts()["too_many"] if n > account.native_poll_max else "")
            cb.setEnabled(not why)
            cb.setToolTip(why)


class PollBar(QFrame):
    """The running poll above the input: a bar per option, votes, time left, end/close."""

    def __init__(self, end, close) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        top = QHBoxLayout()
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.info = QLabel()
        self.end_btn = QPushButton(_("End poll"))
        self.end_btn.clicked.connect(end)
        self.close_btn = QPushButton(_("Close"))
        self.close_btn.clicked.connect(close)
        top.addWidget(self.title, 1)
        top.addWidget(self.info)
        top.addWidget(self.end_btn)
        top.addWidget(self.close_btn)
        lay.addLayout(top)
        self.grid = QGridLayout()
        lay.addLayout(self.grid)
        self.note = QLabel()  # what happened to the platforms' own polls
        self.note.setTextFormat(Qt.TextFormat.PlainText)  # has the platform's own words
        self.note.setWordWrap(True)
        self.note.hide()
        lay.addWidget(self.note)
        self.bars: list[QProgressBar] = []

    def show_notes(self, notes: dict[str, str]) -> None:
        self.note.setText("\n".join(notes.values()))
        self.note.setVisible(bool(notes))

    def show_poll(self, poll: ChatPoll) -> None:
        if len(self.bars) != len(poll.options):
            for b in self.bars:
                b.deleteLater()
            self.bars = []
            for i in range(len(poll.options)):
                b = QProgressBar()
                b.setRange(0, 100)
                self.grid.addWidget(b, i, 0)
                self.bars.append(b)
        self.title.setText(f"<b>{_('Poll ended') if poll.ended else _('Poll')}:</b> {_escape(poll.question)}")
        winners = set(poll.winners()) if poll.ended else set()
        for i, (b, option) in enumerate(zip(self.bars, poll.options)):
            b.setValue(poll.percent(i))
            mark = "✔ " if i in winners else ""
            # QProgressBar replaces %p, %v and %m in the format – an option text must not contain them
            b.setFormat(f"{mark}!{i + 1} {option.replace('%', '％')} – {poll.counts[i]} ({poll.percent(i)} %)")
        left = poll.remaining()
        votes = _("{n} votes").format(n=poll.total)
        self.info.setText(votes if poll.ended or left is None else f"{votes} · {left // 60}:{left % 60:02d}")
        self.end_btn.setVisible(not poll.ended)
        self.close_btn.setVisible(poll.ended)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


MAX_OUTCOMES = 6


class PredictionDialog(QDialog):
    """A Twitch prediction in your channel: title, outcomes, how long people can bet."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Twitch prediction"))
        lay = QVBoxLayout(self)
        intro = QLabel(_("Viewers bet channel points on Twitch. You lock the bets and pick the winner here."))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.title = QLineEdit()
        self.title.setMaxLength(45)
        form.addRow(_("Question:"), self.title)
        self.outcomes: list[QLineEdit] = []
        for i in range(MAX_OUTCOMES):
            e = QLineEdit()
            e.setMaxLength(25)
            if i >= 2:
                e.setPlaceholderText(_("(optional)"))
            e.textChanged.connect(self._check)
            self.outcomes.append(e)
            form.addRow(f"{i + 1}.", e)
        self.seconds = QSpinBox()
        self.seconds.setRange(30, 1800)
        self.seconds.setSingleStep(30)
        self.seconds.setValue(120)
        before, _sep, after = _("{n} s").partition("{n}")
        self.seconds.setPrefix(before)
        self.seconds.setSuffix(after)
        form.addRow(_("Bets open for:"), self.seconds)
        lay.addLayout(form)
        self.title.textChanged.connect(self._check)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setText(_("Start prediction"))
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self._check()

    def choices(self) -> list[str]:
        return [e.text().strip() for e in self.outcomes if e.text().strip()]

    def _check(self) -> None:
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            bool(self.title.text().strip()) and len(self.choices()) >= 2)


class PredictionBar(QFrame):
    """The running prediction: lock the bets, pick the winner, or cancel (points back)."""

    def __init__(self, act) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._act = act
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(6, 4, 6, 4)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.lay.addWidget(self.title, 1)
        self.buttons: list[QPushButton] = []

    def show_prediction(self, title: str, outcomes: list[str], locked: bool) -> None:
        for b in self.buttons:
            b.deleteLater()
        self.buttons = []
        state = _("bets locked") if locked else _("bets open")
        self.title.setText(f"<b>{_('Prediction')}:</b> {_escape(title)} ({state})")

        def button(text: str, *args) -> None:
            b = QPushButton(text)
            b.clicked.connect(lambda _checked=False: self._act(*args))
            self.lay.addWidget(b)
            self.buttons.append(b)

        if not locked:
            button(_("Lock bets"), "LOCKED")
        for i, o in enumerate(outcomes):
            button(_("Winner: {outcome}").format(outcome=o), "RESOLVED", i)
        button(_("Cancel (points back)"), "CANCELED")


class PollMixin:
    """Poll part of MainWindow (expects accounts, active_panel, panels, overlay, _send_options,
    _send_all and run from it)."""

    poll: ChatPoll | None = None

    def _build_poll(self) -> QWidget:
        self.poll_bar = PollBar(self.end_poll, self.close_poll)
        self.poll_bar.hide()
        self.prediction_bar = PredictionBar(self.prediction_action)
        self.prediction_bar.hide()
        self.prediction: dict | None = None
        self._poll_targets: list = []
        self._poll_gid = ""  # the group it runs in
        self._poll_shown: list[int] = []  # the group number the overlay got it under
        self._native: dict[str, tuple] = {}  # platform → IDs of its own poll alongside the chat poll
        self._native_wait: dict[str, int] = {}  # platform → seconds until its votes are read again
        self._native_until: dict[str, float] = {}  # platform asked for its own poll → how long its answer is waited for
        self._poll_notes: dict[str, str] = {}  # platform → what the bar says about its own poll
        self._poll_tick = QTimer(self, interval=1000)  # countdown, platform polls, end at the time limit
        self._poll_tick.timeout.connect(self._poll_second)
        self._poll_overlay = QTimer(self, singleShot=True, interval=OVERLAY_EVERY_MS)
        self._poll_overlay.timeout.connect(self._publish_poll)
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.poll_bar)
        lay.addWidget(self.prediction_bar)
        return box

    def _own_channels(self) -> dict[str, str]:
        """platform → the active group's channel its own poll would run in ("" = none), for the
        platforms that have own polls (Twitch: your channel; YouTube: a channel/video)."""
        rows = [r for r in self.active_panel().all_rows() if r.key()]
        return {p: self.accounts[p].poll_target([r.value() for r in rows if r.platform == p])
                for p in native_poll_platforms()}

    def _native_reasons(self) -> dict[str, str]:
        out = {}
        for p, target in self._own_channels().items():
            texts = self.accounts[p].native_poll_texts()
            out[p] = "" if target else texts["no_channel"] if self.accounts[p].logged_in else texts["no_login"]
        return out

    def start_poll_dialog(self) -> None:
        if self.poll and not self.poll.ended:
            self.statusBar().showMessage(_("A poll is running – end it first."), 5000)
            return
        dlg = PollDialog(self, bool(self._send_options()), self._native_reasons())
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.start_poll(dlg.question.text(), dlg.choices(), dlg.minutes.value() * 60, dlg.announce.isChecked(),
                            dlg.natives())

    def start_poll(self, question: str, options: list[str], seconds: int, announce: bool,
                   natives: set[str] = frozenset()) -> None:
        panel = self.active_panel()
        sources = {r.key() for r in panel.all_rows() if r.key()}
        poll = self.poll = ChatPoll(question, options, sources, seconds)
        self._poll_gid = panel.gid
        # announced where it started – the active group may change meanwhile
        self._poll_targets = self._send_options() if announce else []
        self._native, self._native_until, self._poll_notes = {}, {}, {}
        asked = {p: target for p, target in self._own_channels().items() if p in natives and target}
        for platform in asked:
            poll.add_native(platform)
            self._native_until[platform] = time.monotonic() + NATIVE_WAIT_S
        log.info("Poll started: %r, %d options, %d channels, platform polls %s",
                 poll.question, len(options), len(sources), sorted(poll.native) or "-")
        for platform in dict.fromkeys(t[1] for t in self._poll_targets):
            if platform not in poll.pending:  # those when it is clear how people vote there
                self._announce_poll(poll, platform)
        self.poll_bar.show_poll(poll)
        self.poll_bar.show_notes({})
        self.poll_bar.show()
        self._poll_tick.start()
        self._publish_poll()
        for platform, target in asked.items():  # last: run() hands over an answer that is there already at once
            self._start_native(poll, platform, target, seconds)

    def _announce_poll(self, poll: ChatPoll, platform: str) -> None:
        for target in self._poll_targets:
            if target[1] == platform:
                self._send_all(poll.announcement(platform), [target])

    def _start_native(self, poll: ChatPoll, platform: str, target: str, seconds: int) -> None:
        error = ""

        async def start() -> tuple:
            nonlocal error
            try:
                return await self.accounts[platform].start_native_poll(target, poll.question, poll.options, seconds)
            except Exception as e:
                error = str(e) or type(e).__name__  # a timeout has no text
                raise

        self.run(start(), then=lambda ids: self._native_started(poll, platform, ids),
                 on_error=lambda: self._native_failed(poll, platform, error))

    def _native_started(self, poll: ChatPoll, platform: str, ids: tuple) -> None:
        if poll.ended or poll is not self.poll or platform not in poll.pending:
            # ended before the platform answered, or the chat votes there by now: end it there too
            self.run(self.accounts[platform].end_poll(ids[-1]), quiet=True)
            return
        poll.native_started(platform)
        self._announce_poll(poll, platform)
        self._native[platform] = ids
        self._native_wait[platform] = self.accounts[platform].native_poll_every

    def _native_failed(self, poll: ChatPoll, platform: str, error: str) -> None:
        """The platform refused (not affiliate, no live stream …) or doesn't answer: the chat's !1 …
        count there, and its announcement says so."""
        if poll.ended or poll is not self.poll:
            return
        self._poll_notes[platform] = _("No {platform} poll, !1, !2 … count in its chat: {error}").format(
            platform=display_name(platform), error=error)
        self.poll_bar.show_notes(self._poll_notes)
        if platform in poll.pending:  # else its time was up before
            poll.native_refused(platform)
            self._announce_poll(poll, platform)
            self.poll_bar.show_poll(poll)
            self._publish_poll()

    def _read_native(self, poll: ChatPoll, platform: str, coro) -> None:
        def got(state) -> None:
            status, votes = state
            if platform in poll.over:  # an earlier read that took longer
                return
            if votes and poll.set_native(platform, votes) and poll is self.poll:
                self.poll_bar.show_poll(poll)
                self._publish_poll()
            if status.upper() in NATIVE_OVER and poll is self.poll and not poll.ended:
                self._native_over(poll, platform)
        self.run(coro, then=got, quiet=True)

    def _native_over(self, poll: ChatPoll, platform: str) -> None:
        """The platform's own poll ended before this one (Twitch: after 30 minutes at the latest, or by
        hand): nobody could vote there any more, so its chat's !1 … count from now on."""
        poll.over.add(platform)
        self._native.pop(platform, None)
        self._poll_notes[platform] = _("The {platform} poll has ended, from now on !1, !2 … count in its chat").format(
            platform=display_name(platform))
        self.poll_bar.show_notes(self._poll_notes)
        log.info("The %s poll ended before the chat poll", platform)

    def count_votes(self, batch) -> None:
        """Called with each batch of new messages."""
        if not self.poll or self.poll.ended:
            return
        changed = False
        for m in batch:
            changed |= self.poll.vote(m)
        if changed:
            self.poll_bar.show_poll(self.poll)
            if not self._poll_overlay.isActive():
                self._poll_overlay.start()

    def _poll_second(self) -> None:
        poll = self.poll
        if not poll:
            return
        if poll.due():
            self.end_poll()
            return
        for platform in [p for p in poll.pending if time.monotonic() >= self._native_until[p]]:
            self._native_failed(poll, platform, _("no answer yet"))
        for platform, ids in list(self._native.items()):  # an answer that says it is over takes it out
            self._native_wait[platform] -= 1
            if self._native_wait[platform] <= 0:
                self._native_wait[platform] = self.accounts[platform].native_poll_every
                self._read_native(poll, platform, self.accounts[platform].poll_votes(*ids))
        self.poll_bar.show_poll(poll)

    def end_poll(self) -> None:
        poll = self.poll
        if not poll or poll.ended:
            return
        for platform in list(poll.pending):  # no votes will come from there
            poll.native_refused(platform)
        poll.end()
        self._poll_tick.stop()
        if self._native:
            self._end_natives(poll)  # announces when the platforms sent their final votes
        else:
            self._poll_finished(poll)
        self.poll_bar.show_poll(poll)
        self._publish_poll()

    def _end_natives(self, poll: ChatPoll) -> None:
        natives, self._native = dict(self._native), {}

        async def end_all() -> dict:
            final = {}
            for platform, ids in natives.items():
                try:
                    final[platform] = (await self.accounts[platform].end_poll(ids[-1]))[1]
                except Exception as e:  # noqa: BLE001 – the rest still ends; the last votes read count
                    log.warning("Ending the %s poll failed: %s", platform, e)
            return final

        def done(final: dict) -> None:
            for platform, votes in final.items():
                if votes:
                    poll.set_native(platform, votes)
            self._poll_finished(poll)

        self.run(end_all(), then=done, on_error=lambda: self._poll_finished(poll))

    def _poll_finished(self, poll: ChatPoll) -> None:
        log.info("Poll ended: %s", poll.result())
        for target in self._poll_targets:
            self._send_all(poll.result(), [target])
        self.statusBar().showMessage(poll.result(), 15000)
        if poll is self.poll:
            self.poll_bar.show_poll(poll)
            self._publish_poll()

    def close_poll(self) -> None:
        self.poll_bar.hide()
        if self.poll and self.overlay.running:
            self._unpublish_poll()
        self.poll = None

    def _poll_groups(self) -> list[int]:
        """The current number of the poll's group (its place in the tabs), none while it is closed."""
        return [i + 1 for i, pn in enumerate(self.panels) if pn.gid == self._poll_gid]

    def _unpublish_poll(self) -> None:
        self.overlay.publish({"type": "poll", "state": "closed", "groups": self._poll_shown})

    def _publish_poll(self) -> None:
        if self.poll and self.overlay.running:
            groups = self._poll_groups()
            if self._poll_shown not in ([], groups):
                self._unpublish_poll()  # that number is another group's by now
            self._poll_shown = groups
            self.overlay.publish(self.poll.payload(groups))

    def poll_group_moved(self) -> None:
        """The groups changed: the overlay box of a running poll goes along with its group. A result
        stays where it is, it goes by itself soon (and would be shown for its whole time again)."""
        if self.poll and not self.poll.ended and self._poll_groups() != self._poll_shown:
            self._publish_poll()

    # ---- Twitch predictions ------------------------------------------------ #
    def start_prediction_dialog(self) -> None:
        twitch = self._own_channels()["twitch"]  # predictions: only Twitch has them
        if not twitch:
            self.statusBar().showMessage(self._native_reasons()["twitch"], 6000)
            return
        if self.prediction:
            self.statusBar().showMessage(_("A prediction is running – end it first."), 5000)
            return
        dlg = PredictionDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.start_prediction(dlg.title.text().strip(), dlg.choices(), dlg.seconds.value())

    def start_prediction(self, title: str, outcomes: list[str], seconds: int) -> None:
        def started(ids) -> None:
            pid, outcome_ids = ids
            self.prediction = {"id": pid, "title": title, "outcomes": outcomes, "outcome_ids": outcome_ids,
                               "locked": False}
            self.prediction_bar.show_prediction(title, outcomes, False)
            self.prediction_bar.show()
        self.run(self.accounts["twitch"].create_prediction(title, outcomes, seconds), then=started,
                 label=_("Prediction started"))

    def prediction_state(self, state) -> None:
        """The platform reports a poll/prediction: ours may have ended elsewhere (website, a
        moderator, Twitch itself) – then the bar above the input goes."""
        p = self.prediction
        if (p and state.platform == "twitch" and state.kind == "prediction" and state.id == p["id"]
                and state.status == "ended"):
            self._prediction_over(p)

    def prediction_action(self, status: str, winner: int | None = None) -> None:
        p = self.prediction
        if not p:
            return
        win = p["outcome_ids"][winner] if winner is not None and winner < len(p["outcome_ids"]) else None
        if status == "RESOLVED" and not win:
            return

        def done(_result) -> None:
            if status == "LOCKED":
                self._prediction_locked(p)
            else:
                self._prediction_over(p)

        def failed() -> None:
            # it may have ended there unnoticed (website, 24 hours without a result, answer lost)
            self.run(self.accounts["twitch"].prediction_status(p["id"]), then=checked, quiet=True)

        def checked(there: str) -> None:
            if p is not self.prediction:
                return
            if there == "LOCKED":
                self._prediction_locked(p)
            elif there in ("RESOLVED", "CANCELED", ""):
                self._prediction_over(p)
                text = _("Prediction canceled: {title}") if there == "CANCELED" else _("Prediction ended: {title}")
                self.statusBar().showMessage(text.format(title=p["title"]), 8000)
        self.run(self.accounts["twitch"].end_prediction(p["id"], status, win), then=done, on_error=failed)

    def _prediction_locked(self, p: dict) -> None:
        p["locked"] = True
        if p is self.prediction:
            self.prediction_bar.show_prediction(p["title"], p["outcomes"], True)

    def _prediction_over(self, p: dict) -> None:
        if p is self.prediction:
            self.prediction = None
            self.prediction_bar.hide()

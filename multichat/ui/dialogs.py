# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Dialogs: alerts, developer apps, translation and About."""
from __future__ import annotations

import platform as py_platform
import threading

from PyQt6.QtCore import QT_VERSION_STR, Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __version__ as APP_VERSION
from ..accounts.oauth import REDIRECT_URI
from ..chat import offline, translate
from ..core import i18n
from ..core.constants import AUTHOR_URL, LOGIN_DOCS, REPO_URL
from ..core.i18n import _
from ..core.paths import app_icon_path
from ..platforms import KEYS, display_name, get_platform

DEEPL_SIGNUP = "https://www.deepl.com/pro-api"


def overlay_link(port: int, *, fade: int = 0, max_lines: int = 40, size: int = 20, platforms=KEYS,
                 badges: bool = True, alerts: bool = True, group: int = 0) -> str:
    """OBS overlay address with the options of overlay.html; defaults are left out."""
    q = [f"fade={fade}", f"size={size}"]
    if max_lines != 40:
        q.append(f"max={max_lines}")
    chosen = [p for p in KEYS if p in platforms]
    if chosen != list(KEYS):
        q.append("platforms=" + ",".join(chosen))
    if not badges:
        q.append("badges=0")
    if not alerts:
        q.append("alerts=0")
    if group:
        q.append(f"group={group}")
    return f"http://127.0.0.1:{port}/?" + "&".join(q)


class OverlayLinkDialog(QDialog):
    """Puts the overlay's options together (fade, size, platforms …) and copies the address for OBS."""

    def __init__(self, parent: QWidget, port: int, groups: list[str]) -> None:
        super().__init__(parent)
        self.port = port
        self.setWindowTitle(_("Overlay link"))
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.fade = QSpinBox()
        self.fade.setRange(0, 600)
        self.fade.setSpecialValueText(_("never"))
        self.fade.setSuffix(" s")
        form.addRow(_("Hide messages after"), self.fade)
        self.max = QSpinBox()
        self.max.setRange(1, 200)
        self.max.setValue(40)
        form.addRow(_("Messages at most"), self.max)
        self.size = QSpinBox()
        self.size.setRange(10, 60)
        self.size.setValue(20)
        self.size.setSuffix(" px")
        form.addRow(_("Text size"), self.size)
        row = QHBoxLayout()
        self.platforms: dict[str, QCheckBox] = {}
        for p in KEYS:
            cb = QCheckBox(display_name(p))
            cb.setChecked(True)
            self.platforms[p] = cb
            row.addWidget(cb)
        form.addRow(_("Platforms"), row)
        self.group = QComboBox()
        self.group.addItem(_("All groups"), 0)
        for i, name in enumerate(groups, 1):
            self.group.addItem(name, i)
        form.addRow(_("Group"), self.group)
        self.badges = QCheckBox(_("Platform icons"))
        self.badges.setChecked(True)
        self.alerts = QCheckBox(_("Highlight alerts (subs, raids …)"))
        self.alerts.setChecked(True)
        form.addRow("", self.badges)
        form.addRow("", self.alerts)
        lay.addLayout(form)
        self.url = QLineEdit()
        self.url.setReadOnly(True)
        lay.addWidget(self.url)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy = bb.addButton(_("Copy"), QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(self.copy)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        for w in (self.fade, self.max, self.size):
            w.valueChanged.connect(self.update_url)
        for cb in (*self.platforms.values(), self.badges, self.alerts):
            cb.toggled.connect(self.update_url)
        self.group.currentIndexChanged.connect(self.update_url)
        self.update_url()

    def link(self) -> str:
        return overlay_link(self.port, fade=self.fade.value(), max_lines=self.max.value(), size=self.size.value(),
                            platforms=[p for p, cb in self.platforms.items() if cb.isChecked()],
                            badges=self.badges.isChecked(), alerts=self.alerts.isChecked(),
                            group=self.group.currentData() or 0)

    def update_url(self) -> None:
        self.url.setText(self.link())

    def copy(self) -> None:
        QApplication.clipboard().setText(self.link())
        self.accept()


class QuietDialog(QDialog):
    """Quiet mode during raids/spam: for which groups, and from how many lines per second."""

    def __init__(self, parent: QWidget, rate: int, groups: list[tuple[str, bool]]) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Quiet mode during raids/spam"))
        lay = QVBoxLayout(self)
        intro = QLabel(_("When a group's chat runs faster than this, it only shows mods, VIPs, subs, alerts and "
                         "mentions until it has calmed down for 30 seconds. Leave groups with big channels you "
                         "only watch unticked – their normal pace would switch it on all the time."))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.rate = QSpinBox()
        self.rate.setRange(3, 500)
        self.rate.setValue(rate)
        self.rate.setSuffix(" " + _("lines/s"))
        form.addRow(_("Switch on from"), self.rate)
        lay.addLayout(form)
        self.groups: list[QCheckBox] = []
        for name, on in groups:
            cb = QCheckBox(name)
            cb.setChecked(on)
            self.groups.append(cb)
            lay.addWidget(cb)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> tuple[int, list[bool]]:
        return self.rate.value(), [cb.isChecked() for cb in self.groups]


class SummaryDialog(QDialog):
    """Stream summary after disconnecting: read-only text with a copy button."""

    def __init__(self, parent: QWidget, text: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Stream summary"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        lay = QVBoxLayout(self)
        self.text = QPlainTextEdit(text)
        self.text.setReadOnly(True)
        self.text.setMinimumSize(420, 220)
        lay.addWidget(self.text)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.addButton(_("Copy"), QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(
            lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        bb.rejected.connect(self.close)
        lay.addWidget(bb)


class AlertsDialog(QDialog):
    """Which events (subs, bits, raids …) are highlighted, with minimum values."""

    def __init__(self, parent: QWidget, cfg: dict) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Alerts"))
        lay = QVBoxLayout(self)
        intro = QLabel(_(
            "Highlight these events in the chat and in the OBS overlay. The alert settings of the "
            "streamer (StreamElements, Streamlabs …) can't be read by other apps – set minimum "
            "values here to match them. Events below the minimum are still shown, without highlight."
        ))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        grid = QGridLayout()
        rows = [
            ("sub", _("Subscriptions and resubs (Twitch, Kick)"), None, ""),
            ("gift", _("Gifted subs / memberships"), "min_gift", _("from {n} gifts")),
            ("raid", _("Raids / hosts"), "min_raid", _("from {n} viewers")),
            ("bits", _("Bits (Twitch) / Kicks (Kick)"), "min_bits", _("from {n}")),
            ("superchat", _("Super Chats and Super Stickers (YouTube)"), "min_superchat", _("from {n} (any currency)")),
            ("member", _("New members and milestones (YouTube)"), None, ""),
            ("follow", _("Follows (Twitch, YouTube)"), None, ""),
            ("yt_subs", _("Ask YouTube for new subscribers"), None, ""),
        ]
        self.checks: dict[str, QCheckBox] = {}
        self.mins: dict[str, QSpinBox] = {}
        for row, (key, label, min_key, min_label) in enumerate(rows):
            cb = QCheckBox(label)
            cb.setChecked(bool(cfg.get(key, key != "yt_subs")))
            self.checks[key] = cb
            grid.addWidget(cb, row, 0)
            if min_key:
                spin = QSpinBox()
                spin.setRange(0, 1_000_000)
                spin.setValue(int(cfg.get(min_key) or 0))
                before, _sep, after = min_label.partition("{n}")
                spin.setPrefix(before)
                spin.setSuffix(after)
                spin.setEnabled(cb.isChecked())
                cb.toggled.connect(spin.setEnabled)
                self.mins[min_key] = spin
                grid.addWidget(spin, row, 1)
        lay.addLayout(grid)
        hint = QLabel(_(
            "YouTube has no live follow event: the app asks once a minute while a YouTube chat is connected. "
            "Every request uses the daily API quota that all users of this app's Google project share, and only "
            "subscribers with a public subscription list are reported."
        ))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> dict:
        return {**{k: cb.isChecked() for k, cb in self.checks.items()},
                **{k: spin.value() for k, spin in self.mins.items()}}


class AppsDialog(QDialog):
    """Enter client ID and secret of the user's own developer apps."""

    def __init__(self, parent: QWidget, apps: dict) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Developer apps"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        intro = QLabel(
            _(
                "To log in you need your own free developer app per platform. Enter exactly "
                "<b>{redirect}</b> as its redirect URL and copy the client ID and secret here."
            ).format(redirect=REDIRECT_URI)
            + f" <a href='{LOGIN_DOCS}'>{_('Step-by-step guide with all options')}</a>"
        )
        intro.setWordWrap(True)
        intro.setOpenExternalLinks(True)
        lay.addWidget(intro)
        self.fields: dict[str, tuple[QLineEdit, QLineEdit]] = {}
        for p in KEYS:
            box = QGroupBox(display_name(p))
            form = QFormLayout(box)
            console = get_platform(p).dev_console
            link = QLabel(f"<a href='{console}'>{console}</a>")
            link.setOpenExternalLinks(True)
            cid = QLineEdit(apps.get(p, {}).get("client_id", ""))
            sec = QLineEdit(apps.get(p, {}).get("client_secret", ""))
            sec.setEchoMode(QLineEdit.EchoMode.Password)
            form.addRow(_("Console:"), link)
            form.addRow(_("Client ID:"), cid)
            form.addRow(_("Client secret:"), sec)
            self.fields[p] = (cid, sec)
            lay.addWidget(box)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> dict:
        return {p: {"client_id": c.text().strip(), "client_secret": s.text().strip()} for p, (c, s) in self.fields.items()}


class TranslateDialog(QDialog):
    """Which languages are translated into the app language automatically, and the DeepL key."""

    def __init__(self, parent: QWidget, languages: list[str], key: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Translation"))
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        intro = QLabel(_(
            "Chat messages in these languages are translated into the app language ({language}) "
            "automatically – in the chat and in the OBS overlay, with the original in small print "
            "below. Any other message can be translated with a right-click on the name."
        ).format(language=dict(i18n.LANGUAGES).get(i18n.current(), i18n.current())))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        box = QGroupBox(_("Translate into the app language"))
        box_lay = QVBoxLayout(box)
        inner = QWidget()
        grid = QGridLayout(inner)
        self.checks: dict[str, QCheckBox] = {}
        own = translate.base(i18n.current())
        names = [(code, name) for code, name in translate.language_names().items() if code != own]
        rows = (len(names) + 2) // 3  # three columns, filled top to bottom (alphabetical per column)
        for i, (code, name) in enumerate(names):
            c = QCheckBox(name)
            c.setChecked(code in languages)
            self.checks[code] = c
            grid.addWidget(c, i % rows, i // rows)
        scroll = QScrollArea()
        scroll.setWidget(inner)
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(260)
        box_lay.addWidget(scroll)
        lay.addWidget(box)
        form = QFormLayout()
        self.key = QLineEdit(key)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText(_("e.g. 0123abcd-…:fx"))
        form.addRow(_("DeepL API key:"), self.key)
        lay.addLayout(form)
        hint = QLabel(_(
            "The free DeepL API plan translates 500,000 characters a month. Create a key at "
            "<a href='{url}'>{url}</a>. Translated messages are sent to DeepL; the key is kept "
            "with your logins."
        ).format(url=DEEPL_SIGNUP))
        hint.setWordWrap(True)
        hint.setOpenExternalLinks(True)
        lay.addWidget(hint)
        lay.addWidget(self._offline_box())
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        self.ok_button = bb.button(QDialogButtonBox.StandardButton.Ok)
        lay.addWidget(bb)
        for c in self.checks.values():
            c.toggled.connect(self._offline_status)
        self._offline_status()

    # ---- Offline models (chat/offline.py) -------------------------------- #
    def _offline_box(self) -> QGroupBox:
        box = QGroupBox(_("Offline translation (without a DeepL key)"))
        v = QVBoxLayout(box)
        self.offline_label = QLabel()
        self.offline_label.setWordWrap(True)
        v.addWidget(self.offline_label)
        row = QHBoxLayout()
        self.offline_button = QPushButton(_("Download models"))
        self.offline_button.clicked.connect(self._offline_download)
        self.offline_bar = QProgressBar()
        self.offline_bar.setVisible(False)
        row.addWidget(self.offline_button)
        row.addWidget(self.offline_bar, 1)
        v.addLayout(row)
        credit = QLabel(_("Offline translation uses OPUS-MT models (CC BY 4.0) from Argos Translate. "
                          "It runs on this computer and is less accurate than DeepL."))
        credit.setWordWrap(True)
        v.addWidget(credit)
        self._cancel = threading.Event()
        self._job: dict = {}
        self.download_cancelled = False  # closed during a download (it stops with the dialog)
        self._poll = QTimer(self)
        self._poll.setInterval(200)
        self._poll.timeout.connect(self._offline_progress)
        return box

    def _offline_missing(self) -> list:
        chosen = [c for c, box in self.checks.items() if box.isChecked()]
        return offline.missing(chosen, i18n.current())

    def _offline_status(self) -> None:
        if self._job:
            return
        if not offline.engine_available():
            self.offline_label.setText(_("Offline translation is not available in this build."))
            self.offline_button.setEnabled(False)
            return
        missing = self._offline_missing()
        if missing:
            self.offline_label.setText(_("Models for the ticked languages: {count} not downloaded yet ({size} MB).").format(
                count=len(missing), size=round(offline.download_size(missing) / 1e6)))
        else:
            self.offline_label.setText(_("Offline models for the ticked languages are ready."))
        self.offline_button.setEnabled(bool(missing))

    def _offline_download(self) -> None:
        pairs = self._offline_missing()
        if not pairs or self._job:
            return
        total = offline.download_size(pairs)
        self._job = {"done": 0, "total": total, "error": "", "finished": False}
        self._cancel.clear()

        def work() -> None:
            base = 0
            try:
                for pair in pairs:
                    offline.download(pair, cancel=self._cancel,
                                     progress=lambda d, _s, base=base: self._job.update(done=base + d))
                    base += offline.CATALOG[pair][1]
            except Exception as e:  # noqa: BLE001 – shown in the dialog
                self._job["error"] = str(e)
            self._job["finished"] = True

        self.offline_button.setEnabled(False)
        self.ok_button.setEnabled(False)  # OK would close the dialog and with it stop the download
        self.offline_bar.setVisible(True)
        self.offline_bar.setRange(0, 1000)
        threading.Thread(target=work, name="model-download", daemon=True).start()
        self._poll.start()

    def _offline_progress(self) -> None:
        job = self._job
        self.offline_bar.setValue(int(1000 * job["done"] / max(1, job["total"])))
        self.offline_label.setText(_("Downloading … {done} of {total} MB").format(
            done=round(job["done"] / 1e6), total=round(job["total"] / 1e6)))
        if not job["finished"]:
            return
        self._poll.stop()
        self._job = {}
        self.ok_button.setEnabled(True)
        self.offline_bar.setVisible(False)
        self._offline_status()
        if job["error"] and not self._cancel.is_set():
            self.offline_label.setText(_("Download failed: {error}").format(error=job["error"]))

    def done(self, result: int) -> None:
        if self._job and not self._job["finished"]:
            self.download_cancelled = True  # the window says so in its status bar
        self._cancel.set()  # closing the dialog stops a running download
        self._poll.stop()
        super().done(result)

    def values(self) -> tuple[list[str], str]:
        return [c for c, box in self.checks.items() if box.isChecked()], self.key.text().strip()


class AboutDialog(QDialog):
    """Help → About MultiChat."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("About MultiChat"))
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        # The dialog takes exactly the size its text needs at this width – word-wrapped labels
        # otherwise got cut off at the bottom (large fonts, display scaling).
        lay.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        head = QHBoxLayout()
        icon = QLabel()
        pix = QPixmap(str(app_icon_path()))
        if not pix.isNull():
            icon.setPixmap(pix.scaled(72, 72, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        head.addWidget(icon)
        title = QLabel(
            f"<h2 style='margin:0'>MultiChat</h2>"
            f"<div>{_('Version {version}').format(version=APP_VERSION)}</div>"
            f"<div style='color:#888'>{_('Twitch, Kick and YouTube chat in one window')}</div>"
        )
        head.addWidget(title, 1)
        lay.addLayout(head)
        license_link = f"<a href='{REPO_URL}/blob/main/LICENSE'>GNU GPL v3.0 or later</a>"
        notices_link = f"<a href='{REPO_URL}/blob/main/THIRD_PARTY_NOTICES.md'>THIRD_PARTY_NOTICES</a>"
        repo_text = REPO_URL.removeprefix("https://")
        paragraphs = [
            f"<a href='{REPO_URL}'>{repo_text}</a>",
            _("Made by {author} – written together with Claude by Anthropic.").format(
                author=f"<a href='{AUTHOR_URL}'>Corrgan</a>"),
            _("Free software under the {license}.").format(license=license_link) + "<br>"
            + _("Uses third-party libraries under their own licenses – see {notices}.").format(notices=notices_link),
            _("Not affiliated with Twitch, Kick, YouTube/Google, 7TV, BetterTTV or FrankerFaceZ."),
            (f"<span style='color:#888'>Qt {QT_VERSION_STR} · Python {py_platform.python_version()} · "
             f"{QApplication.platformName()}</span>"),
        ]
        for text in paragraphs:
            label = QLabel(text)
            label.setWordWrap(True)
            label.setMinimumWidth(420)
            label.setOpenExternalLinks(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            lay.addWidget(label)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)

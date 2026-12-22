# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window: channel groups (chat + videos each), menus, send line."""
from __future__ import annotations

import asyncio
import copy
import errno
import functools
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import aiohttp
from PyQt6.QtCore import QEvent, QEventLoop, QObject, QProcess, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QDesktopServices, QImageReader, QKeySequence
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__ as APP_VERSION
from ..accounts import SecretStore
from ..accounts.store import KeyringThread, choose_backend
from ..accounts.web import WebLogins
from ..chat import EmoteStore
from ..chat.chat_log import CHATLOG_DIR, KEEP_DAYS, ChatLog
from ..chat.first_chatters import FirstChatters
from ..chat.message_log import MessageLog
from ..core import i18n
from ..core.config import (
    CONF_DIR,
    OVERLAY_PORT,
    SaveThread,
    clean_groups,
    clean_words,
    load_config,
    load_config_apps,
    organize,
    save_config,
)
from ..core.constants import LOGIN_DOCS, REPO_SLUG, REPO_URL, version_tuple
from ..core.i18n import _
from ..core.logsetup import LOG_DIR, LOG_FILE, asyncio_exception_handler, set_debug, tail
from ..core.single_instance import release_active
from ..overlay.server import OverlayServer
from ..platforms import KEYS, all_platforms, display_name
from ..video.player import load_mpv
from ..video.tiles import AudioHub
from .chat_view import DEFAULT_FONT, own_pattern
from .dialogs import AboutDialog, AlertsDialog, AppsDialog, OverlayLinkDialog, QuietDialog, TranslateDialog
from .emote_complete import EmoteCompleter
from .groups import GroupPanel
from .incoming import IncomingEvents
from .live_watch import LiveWatch
from .moderation import ModActions, ModNotes
from .poll import PollMixin
from .sidebar import FAVORITES_ID, GroupSidebar  # noqa: F401  (type of self.sidebar)
from .translation import Translations
from .vote import VoteMixin
from .watchdog import Watchdog
from .window_connections import ConnectionsMixin
from .window_follows import FollowsMixin
from .window_groups import MAX_MESSAGES, GroupsMixin
from .window_messages import FLUSH_MS, MessagesMixin
from .window_send import SendMixin, Unsent
from .window_sidebar import SidebarMixin

log = logging.getLogger("multichat")


CLOSE_WAIT = 5  # s the closing window waits for token renewals and then for the keyring
OVERLAY_RETRY_S = 10  # the overlay's port was taken: seconds until the next attempt
MAX_INPUT = 500  # longest message the platforms accept
MAX_OPEN_GROUPS = 30  # open groups the incoming mailbox is sized for (more groups can exist, only these are tabs)


class Bridge(QObject):
    """Safely moves events from the asyncio thread into the Qt thread."""

    message = pyqtSignal(object)
    deletion = pyqtSignal(object)
    incoming = pyqtSignal(bool)  # coalesced mailbox wakeup; True makes moderation urgent
    status = pyqtSignal(str, str, int)  # source key ("twitch:channel"), text, connection generation
    result = pyqtSignal(object, object)
    account_lost = pyqtSignal(str)  # the platform (key) ended a login: its refresh token was rejected
    account_trouble = pyqtSignal(str)  # a login could not be renewed (it stays): what to show
    settings_saved = pyqtSignal(object)  # None or the error
    login_url = pyqtSignal(str)  # login link to show when no browser could be opened
    update = pyqtSignal(str, str)  # newer version, release page


class MainWindow(GroupsMixin, SidebarMixin, FollowsMixin, ConnectionsMixin, MessagesMixin, SendMixin, PollMixin, VoteMixin, QMainWindow):
    """The window itself: construction, menus, settings, accounts, overlay, shutdown. The
    rest lives in the mixins: groups (window_groups), chat connections (window_connections),
    the message pipeline (window_messages) and the send line (window_send)."""

    _applying_config = False  # apply_config() is running: the controls don't show the settings yet
    _save_error_shown: float | None = None  # monotonic time of the last "could not save the settings"

    def __init__(self, config: dict | None = None) -> None:
        super().__init__()
        self.setWindowTitle("MultiChat")
        self.resize(520, 780)
        self.config = config or load_config()
        if not self.config.get("groups"):
            self.config["groups"] = clean_groups(None, self.config.get("channels") or {})
        organize(self.config)  # sidebar model: IDs, folders, open flags (also for settings of older versions)
        self.catalog: list[dict] = [dict(g) for g in self.config["groups"]]  # ALL groups; the panels are the open ones
        self.folders: list[dict] = self.config["folders"]

        self.bridge = Bridge()
        self.bridge.message.connect(self.add_message)
        self.bridge.deletion.connect(self.apply_deletion)
        self.bridge.incoming.connect(self._schedule_flush)
        self.bridge.status.connect(self._reader_status)
        self.bridge.result.connect(self._on_result)
        self.bridge.settings_saved.connect(self._settings_saved)
        self.saver = SaveThread()  # settings and moderation notes

        self.loop = asyncio.new_event_loop()
        self.loop.set_exception_handler(asyncio_exception_handler)
        # Streamlink/yt-dlp resolves take seconds each: with 10 groups × 3 tiles plus live checks the
        # default pool (cpu + 4 threads) filled up and timeouts cascaded
        self.loop.set_default_executor(ThreadPoolExecutor(max_workers=32, thread_name_prefix="multichat-io"))
        self._loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._loop_thread.start()
        self._closing = False
        self.session = asyncio.run_coroutine_threadsafe(self._make_session(), self.loop).result()

        # Only this thread uses the keyring. The start has to wait for what is in it (as long as it asks
        # to be unlocked), the running window never does.
        self.keyring = KeyringThread()

        def open_stores() -> list[SecretStore]:
            backend, files = choose_backend(CONF_DIR)
            return [SecretStore(key, backend, files, self.keyring) for key in ("tokens", "apps", "web", "translate")]

        self.stores = self.keyring.submit(open_stores).result()
        store, self.apps, web, translate = self.stores  # apps: client IDs and secrets of the developer apps
        if self.config.pop("apps", None):  # older versions kept them in config.json
            legacy = load_config_apps()
            if legacy and not self.apps.all():
                self.apps.replace_all(legacy)
                self.apps.saved().result()  # before they leave the settings
            save_config(self.config)
        log.info("Secrets: stored in %s", store.backend_name)
        args = (store, self.app_creds, lambda: self.session)
        self.accounts = {p.key: p.runtime().Account(*args) for p in all_platforms()}
        # website logins taken over from a browser, to vote in other channels (off by default, ui/vote.py)
        self.web = WebLogins(web, lambda: self.session)
        self.translations = Translations(self, translate)  # DeepL key
        self.overlay = OverlayServer(self.loop)
        self._overlay_retry = QTimer(self, singleShot=True, interval=OVERLAY_RETRY_S * 1000)
        self._overlay_retry.timeout.connect(self._start_overlay)
        self._overlay_trouble = False  # it could not start, and the user has been told
        qt_formats = {bytes(f).decode().lower() for f in QImageReader.supportedImageFormats()}
        # gif before png: 7TV only offers GIF (not PNG) for animated emotes when WebP is unavailable
        self.emotes = EmoteStore(lambda: self.session, [f for f in ("webp", "gif", "png") if f in qt_formats])
        self.readers: dict = {}  # source key ("twitch:channel") → running chat reader (concurrent future)
        self.conn_gen: dict[str, int] = {}  # increases with every (dis)connect of a channel
        self.statuses: dict[str, str] = {}  # source key → what its rows show
        self.panels: list[GroupPanel] = []
        self._spare: list[GroupPanel] = []  # removed groups, hidden – reused by add_group()
        self._route: dict[str, list[GroupPanel]] = {}  # source key → groups that show it
        self.message_log = MessageLog(MAX_MESSAGES)  # each group's newest messages, indexed
        self.messages = self.message_log.messages  # the same OrderedDict (uid → message, oldest first)
        self._incoming = IncomingEvents(MAX_MESSAGES, MAX_MESSAGES * MAX_OPEN_GROUPS, MAX_OPEN_GROUPS * len(KEYS))
        self._reported_drops = 0
        self._loss_report_at = 0.0
        self._flush_timer = QTimer(self, singleShot=True, interval=FLUSH_MS)
        self._flush_timer.timeout.connect(self._flush_messages)
        self._render_timer = QTimer(self, singleShot=True, interval=150)  # coalesces full re-renders
        self._render_timer.timeout.connect(self._render_now)
        self._rerender: set | None = set()  # groups waiting for a full re-render; None = all of them
        self._render_pending: set = set()
        self._catch_up: set = set()  # groups back at the newest message that may have missed lines
        self._render_step_timer = QTimer(self, singleShot=True, interval=1)
        self._render_step_timer.timeout.connect(self._render_step)
        self._deleted: list = []  # messages the current batch deleted, not struck yet
        self._changed_images: set[str] = set()  # images that failed or came back, not shown yet
        self._image_timer = QTimer(self, singleShot=True, interval=FLUSH_MS)
        self._image_timer.timeout.connect(self._show_changed_images)

        self.mod = ModActions(self, ModNotes(CONF_DIR / "modnotes.json", self.saver))
        self.chat_log = ChatLog()  # View → Save chat log (off unless switched on); before apply_config()
        self.chat_log.on_error = lambda e: self.statusBar().showMessage(
            _("Chat log could not be written: {error}").format(error=e), 15000)
        self._build_ui()
        self._build_menus()
        self.apply_config()
        self.refresh_accounts()
        self._update_conn_buttons()
        self.start_eventsub()
        self.bridge.login_url.connect(self._show_login_url)
        self.bridge.update.connect(self._show_update)
        self.bridge.account_lost.connect(self._login_lost)
        self.bridge.account_trouble.connect(lambda text: self.statusBar().showMessage(text, 30000))
        for p, acc in self.accounts.items():
            acc.revoke_later = lambda tokens, acc=acc: self.run(acc.revoke(tokens), quiet=True)
            acc.on_lost = lambda p=p: self.bridge.account_lost.emit(p)
            acc.on_trouble = self.bridge.account_trouble.emit
            acc.show_url = self.bridge.login_url.emit
        if self.config.get("_warnings"):
            self.statusBar().showMessage(
                _("The settings file was damaged – started with defaults (the old file was kept as a backup)"), 15000
            )
        self._msg_count = 0
        self.first_chatters = FirstChatters()  # first message of Kick/YouTube chatters this session
        self.watchdog = Watchdog(self, self._perf_stats)
        self.live_watch = LiveWatch(self)  # which entered channels are live – dots on rows and tabs
        self.live_watch.changed.connect(self._live_changed)
        self.live_watch.start()
        if self.config.get("check_updates", True) and not os.environ.get("MULTICHAT_NO_UPDATE_CHECK"):
            self.run(self._check_update())

    # ---- Configuration --------------------------------------------------- #
    def load_config(self) -> dict:
        return load_config()

    def save_config(self) -> None:
        if self._applying_config:  # controls not set yet would overwrite their saved values
            return
        self.sync_catalog()
        self.config["groups"] = [dict(g) for g in self.catalog]
        self.config["folders"] = self.folders
        self.config["sidebar"] = self.sidebar_action.isChecked()
        folders = {FAVORITES_ID, *(f["id"] for f in self.folders)}  # deleted folders are forgotten
        self.config["collapsed_folders"] = [i for i in self.sidebar.collapsed() if i in folders]
        self.config["active_group"] = self.panels.index(self.active_panel())
        self.config["side_by_side"] = self.side_action.isChecked()
        first = self.panels[0]  # older versions read this – keeps a downgrade working
        self.config["channels"] = {p: first.rows[p].edit.text().strip() for p in KEYS}
        self.config["show"] = {p: c.isChecked() for p, c in self.filters.items()}
        self.config["on_top"] = self.top_action.isChecked()
        self.config["extra_emotes"] = self.emote_action.isChecked()
        self.config["debug_log"] = self.debug_action.isChecked()
        if self.video_ok:
            for panel in self.panels:
                self.config["video"].update(panel.video.state())
            self.config["video"]["audio"] = self.audio.audio
        self.config["video"]["enabled"] = self.video_action.isChecked()
        # a copy: the settings can change while it is written
        self.saver.save("config", functools.partial(self._write_config, save_config, copy.deepcopy(self.config)))

    def _write_config(self, write, config: dict) -> None:
        """In the saver's thread."""
        error = None
        try:
            write(config)
        except (OSError, ValueError) as e:  # full or read-only disk …: the old file stays, the app goes on
            log.error("Could not save the settings: %s", e)
            error = e
        try:
            self.bridge.settings_saved.emit(error)
        except RuntimeError:  # window already closed
            pass

    def _settings_saved(self, error: Exception | None) -> None:
        if self._closing:
            return
        if error is not None:
            now = time.monotonic()
            if self._save_error_shown is None or now - self._save_error_shown >= 60:  # saves are frequent
                self._save_error_shown = now
                self.statusBar().showMessage(_("Could not save the settings: {error}").format(error=error), 12000)
            return
        self._save_error_shown = None

    def apply_config(self) -> None:
        self._applying_config = True
        for p in KEYS:
            self.filters[p].setChecked(self.config["show"].get(p, True))
        self.top_action.setChecked(self.config["on_top"])
        self.emote_action.setChecked(self.config["extra_emotes"])  # "on" loads the global sets
        self.emotes.enabled = self.config["extra_emotes"]
        self.debug_action.setChecked(self.config["debug_log"])
        for v in self.views():
            v.set_font_px(self.config["chat_font"])
            v.alerts_cfg = self.config["alerts"]
            v.set_keywords(self.config["highlight_words"])
        self.chatlog_action.setChecked(bool(self.config.get("chat_log")))
        if self.config["video"].get("low_resources"):
            self.low_action.setChecked(True)  # applies it to the views (the video panels read the setting)
        self.latency_action.blockSignals(True)  # the panels read the setting themselves
        self.latency_action.setChecked(bool(self.config["video"].get("low_latency", True)))
        self.latency_action.blockSignals(False)
        video_on = bool(self.config["video"].get("enabled", True))
        self.video_action.setChecked(video_on)
        self.toggle_video(video_on, resize=False)
        self.resize((1300 if video_on else 520) + (230 if self.config.get("sidebar", True) else 0), 820 if video_on else 780)
        self.apply_sidebar_width()  # again: the window has its size now
        self.tabs.setCurrentIndex(min(self.config.get("active_group", 0), len(self.panels) - 1))
        self.side_action.setChecked(bool(self.config.get("side_by_side")) and len(self.panels) > 1)
        self._show_panels()
        if self.config["overlay"].get("enabled"):
            self.overlay_action.setChecked(True)
        self._applying_config = False

    def app_creds(self, platform: str) -> tuple[str, str]:
        app = self.apps.get(platform)
        return app.get("client_id", ""), app.get("client_secret", "")

    async def _make_session(self) -> aiohttp.ClientSession:
        # No cookie jar: the web votes send the browser login's cookies themselves – a shared jar
        # would keep the cookies their answers set and attach them to every later (anonymous)
        # request to the same sites.
        return aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=20),
                                     cookie_jar=aiohttp.DummyCookieJar())

    # ---- Layout ---------------------------------------------------------- #
    def _build_ui(self) -> None:
        self.icon_play = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay)
        self.icon_stop = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop)

        filters = QHBoxLayout()
        filters.addWidget(QLabel(_("Show:")))
        self.filters = {}
        for p in KEYS:
            cb = QCheckBox(display_name(p))
            cb.setChecked(True)
            cb.toggled.connect(lambda _on: self.render_all())
            self.filters[p] = cb
            filters.addWidget(cb)
        filters.addStretch(1)

        # groups: all panels sit in one splitter for good – as tabs only the active one is
        # shown, side by side all of them (moving them between widgets would move their
        # OpenGL video tiles to another parent, which makes Qt recreate the GL contexts)
        self.video_ok = bool(load_mpv())
        self.audio = AudioHub(self.config["video"].get("audio"))
        self.audio.changed.connect(self._schedule_save)
        self.side_by_side = False
        self.tabs = QTabBar()
        self.tabs.setMovable(True)  # drag a tab to sort the groups
        self.tabs.tabMoved.connect(self._tab_moved)
        self.tabs.setDocumentMode(True)
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.currentChanged.connect(lambda _i: self._tab_changed())
        self.tabs.setTabsClosable(True)  # closes the tab only: the group stays in the sidebar
        self.tabs.tabCloseRequested.connect(lambda i: self.close_group(self.panels[i]) if 0 <= i < len(self.panels) else None)
        add = QToolButton()
        add.setText("+")
        add.setAutoRaise(True)
        add.setToolTip(_("New channel group"))
        add.clicked.connect(lambda: self.add_group())
        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.addWidget(add)  # left of the tabs – new groups appear on the right
        tab_row.addWidget(self.tabs)
        tab_row.addStretch(1)
        self.side = QSplitter(Qt.Orientation.Horizontal)
        self.side.setChildrenCollapsible(False)
        self._side_active: GroupPanel | None = None  # side by side: the group clicked last
        QApplication.instance().focusChanged.connect(self._focus_changed)
        for g in self.catalog:
            if g["open"]:
                self._add_panel(g)

        send = QHBoxLayout()
        self.target = QComboBox()
        self.target.setMinimumContentsLength(10)
        self._send_choice: dict[str, str | None] = {}  # group ID → send target chosen there (see _refresh_targets)
        self.target.currentIndexChanged.connect(self._target_chosen)
        self.target.activated.connect(self._target_chosen)  # picked again: now a choice, no longer the default
        self.input = QLineEdit()
        self.input.setMaxLength(MAX_INPUT)
        self.input.returnPressed.connect(self.send)
        # ":kap" → Kappa, "@na" → @name
        self.emote_complete = EmoteCompleter(self.input, self._send_emotes, self._send_mentions)
        self._native_emotes: dict[str, dict[str, str]] = {}  # source key → Twitch emotes you can use there
        self._native_loading: set[str] = set()
        self._native_session = self.accounts["twitch"].session_gen
        self._native_hint = False
        self.send_btn = QPushButton(_("Send"))
        self.send_btn.clicked.connect(self.send)
        # texts a platform refused (see _send_failed): waiting behind the button / back in the input line
        self._unsent: list[Unsent] = []
        self._retry: Unsent | None = None
        self.input.textChanged.connect(self._input_changed)
        self.unsent_btn = QPushButton("↩ " + _("Not sent"))
        self.unsent_btn.clicked.connect(lambda: (self._take_unsent(), self.input.setFocus()))
        self.unsent_btn.hide()
        send.addWidget(self.target)
        send.addWidget(self.input, 1)
        send.addWidget(self.unsent_btn)
        send.addWidget(self.send_btn)

        if self.video_ok:
            # An OpenGL widget present from the start: adding the first one to a window that
            # is already shown makes Qt rebuild the window's rendering – with mpv contexts
            # around, that crashed (seen with the AppImage when a second group was added).
            self._keeper = QOpenGLWidget()
            self._keeper.setFixedSize(1, 1)
            filters.addWidget(self._keeper)

        root = QVBoxLayout()
        root.setContentsMargins(9, 9, 9, 0)
        root.addLayout(filters)
        root.addLayout(tab_row)
        root.addWidget(self.side, 1)
        root.addWidget(self._build_poll())
        root.addLayout(send)
        content = QWidget()
        content.setLayout(root)
        self.sidebar = self._build_sidebar()
        self.sidebar.setVisible(bool(self.config.get("sidebar", True)))
        self.sidebar.rebuild(self._folder_rows())
        self.main_split = QSplitter(Qt.Orientation.Horizontal)
        self.main_split.setChildrenCollapsible(False)
        self.main_split.addWidget(self.sidebar)
        self.main_split.addWidget(content)
        self.main_split.setStretchFactor(1, 1)
        self.main_split.splitterMoved.connect(self._sidebar_dragged)
        self.apply_sidebar_width()
        self.setCentralWidget(self.main_split)
        self.statusBar().showMessage(_("Tip: click a name to select the user, right-click it for the menu."), 8000)

    # ---- Groups ------------------------------------------------------------ #
    def _build_menus(self) -> None:
        mb = self.menuBar()
        view = mb.addMenu(_("View"))
        view.addAction(_("Clear chat")).triggered.connect(self.clear_chat)
        view.addAction(_("New channel group")).triggered.connect(lambda: self.add_group())
        self.side_action = view.addAction(_("Groups side by side"))
        self.side_action.setCheckable(True)
        self.side_action.setEnabled(len(self.panels) > 1)
        self.side_action.toggled.connect(self.toggle_side_by_side)
        self.side_action.triggered.connect(self.side_by_side_chosen)  # only from the menu, not on start
        self.sidebar_action = view.addAction(_("Group sidebar"))
        self.sidebar_action.setCheckable(True)
        self.sidebar_action.setChecked(bool(self.config.get("sidebar", True)))
        self.sidebar_action.toggled.connect(self.toggle_sidebar)
        switch = view.addMenu(_("Switch group"))
        for label, keys, step in ((_("Next group"), ("Ctrl+Tab",), 1),
                                  (_("Previous group"), ("Ctrl+Shift+Tab", "Ctrl+Shift+Backtab"), -1)):
            a = switch.addAction(label)
            a.setShortcuts([QKeySequence(k) for k in keys])
            a.triggered.connect(lambda _checked=False, s=step: self.step_group(s))
        switch.addSeparator()
        for n in range(1, 10):
            a = switch.addAction(_("Group {n}").format(n=n))  # the n-th tab
            a.setShortcut(QKeySequence(f"Ctrl+{n}"))
            a.triggered.connect(lambda _checked=False, i=n - 1: self.switch_group(i))
        view.addAction(_("Connect all groups")).triggered.connect(self.connect_all)
        view.addAction(_("Disconnect everything")).triggered.connect(self.disconnect_all)
        view.addSeparator()
        self.top_action = view.addAction(_("Always on top"))
        self.top_action.setCheckable(True)
        self.top_action.toggled.connect(self.toggle_on_top)
        self.emote_action = view.addAction(_("7TV / BTTV / FFZ emotes"))
        self.emote_action.setCheckable(True)
        self.emote_action.toggled.connect(self.toggle_emotes)
        self.video_action = view.addAction(_("Video tiles"))
        self.video_action.setCheckable(True)
        self.video_action.toggled.connect(self.toggle_video)
        self.latency_action = view.addAction(_("Low video delay"))
        self.latency_action.setCheckable(True)
        self.latency_action.setToolTip(_("Keeps the videos close to the chat: starts nearer to the live moment "
                                         "and catches up after waits. Turn it off if the videos stall often."))
        view.setToolTipsVisible(True)
        self.latency_action.toggled.connect(self.toggle_low_latency)
        view.addAction(_("Quiet mode during raids/spam …")).triggered.connect(self.edit_quiet)
        self.chatlog_action = view.addAction(_("Save chat log on this computer"))
        self.chatlog_action.setCheckable(True)
        self.chatlog_action.setToolTip(_("Writes every chat line to a file per channel and day, readable only by "
                                         "you, deleted after {days} days. Nothing is uploaded.").format(days=KEEP_DAYS))
        self.chatlog_action.toggled.connect(self.toggle_chat_log)
        view.addAction(_("Open chat log folder")).triggered.connect(
            lambda: (CHATLOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700),
                     QDesktopServices.openUrl(QUrl.fromLocalFile(str(CHATLOG_DIR)))))
        self.low_action = view.addAction(_("Low resources"))
        self.low_action.setCheckable(True)
        self.low_action.setToolTip(_("For streaming and chatting on one PC: emotes are not animated and "
                                     "videos play in 360p."))
        self.low_action.toggled.connect(self.toggle_low_resources)
        view.addAction(_("Alerts …")).triggered.connect(self.edit_alerts)
        view.addAction(_("Highlight words …")).triggered.connect(self.edit_keywords)
        view.addAction(_("Translation …")).triggered.connect(self.edit_translation)
        poll = view.addAction(_("Chat poll …"))
        poll.setShortcut(QKeySequence("Ctrl+P"))
        poll.triggered.connect(self.start_poll_dialog)
        view.addAction(_("Twitch prediction …")).triggered.connect(self.start_prediction_dialog)
        font = view.addMenu(_("Chat font size"))
        for label, keys, step in ((_("Larger"), ("Ctrl++", "Ctrl+="), 2), (_("Smaller"), ("Ctrl+-",), -2),
                                  (_("Default size"), ("Ctrl+0",), 0)):
            a = font.addAction(label)
            a.setShortcuts([QKeySequence(k) for k in keys])
            a.triggered.connect(lambda _checked=False, s=step: self.change_font(s))

        view.addSeparator()
        lang_menu = view.addMenu(_("Language"))
        group = QActionGroup(self)
        group.setExclusive(True)
        chosen = self.config.get("language", "auto")
        for code, label in [("auto", _("Automatic (system)")), *i18n.LANGUAGES]:
            a = lang_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(code == chosen)
            a.triggered.connect(lambda _checked=False, c=code: self.change_language(c))
            group.addAction(a)
            if code == "auto":
                lang_menu.addSeparator()

        self.accounts_menu = mb.addMenu(_("Accounts"))
        self.accounts_menu.aboutToShow.connect(self._fill_accounts_menu)
        self._fill_accounts_menu()

        mod = mb.addMenu(_("Moderation"))
        for label, key, slot in (
            (_("Delete last message of the selected user"), "Ctrl+Shift+D", self.mod.shortcut_delete),
            (_("Timeout selected user (10 min)"), "Ctrl+Shift+T", self.mod.shortcut_timeout),
        ):
            a = mod.addAction(label)
            a.setShortcut(QKeySequence(key))
            a.triggered.connect(lambda _checked=False, f=slot: f())
        self.pause_action = mod.addAction(_("Pause chat (stop scrolling)"))
        self.pause_action.setCheckable(True)
        self.pause_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self.pause_action.toggled.connect(self.pause_chat)

        ov = mb.addMenu(_("Overlay"))
        self.overlay_action = ov.addAction(_("OBS overlay active"))
        self.overlay_action.setCheckable(True)
        self.overlay_action.toggled.connect(self.toggle_overlay)
        ov.addAction(_("Copy overlay URL")).triggered.connect(self.copy_overlay_url)
        ov.addAction(_("Overlay link with options …")).triggered.connect(self.overlay_link_dialog)
        ov.addAction(_("Copy overlay URL for the active group")).triggered.connect(
            lambda: self.copy_overlay_url(self.panels.index(self.active_panel()) + 1))

        hlp = mb.addMenu(_("Help"))
        hlp.addAction(_("Copy log (last 300 lines)")).triggered.connect(self.copy_log)
        hlp.addAction(_("Open log file")).triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(LOG_FILE))))
        hlp.addAction(_("Open log folder")).triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(LOG_DIR))))
        self.debug_action = hlp.addAction(_("Verbose log (debug)"))
        self.debug_action.setCheckable(True)
        self.debug_action.toggled.connect(self.toggle_debug)
        self.update_action = hlp.addAction(_("Check for new versions at start"))
        self.update_action.setCheckable(True)
        self.update_action.setChecked(bool(self.config.get("check_updates", True)))
        self.update_action.toggled.connect(self._toggle_update_check)
        hlp.addSeparator()
        hlp.addAction(_("Login setup guide")).triggered.connect(lambda: QDesktopServices.openUrl(QUrl(LOGIN_DOCS)))
        hlp.addAction(_("About MultiChat")).triggered.connect(lambda: AboutDialog(self).exec())

    def _fill_accounts_menu(self) -> None:
        m = self.accounts_menu
        m.clear()
        for p in KEYS:
            acc = self.accounts[p]
            if acc.logged_in:
                a = m.addAction(_("{platform}: {user} – log out").format(platform=display_name(p), user=acc.user_name))
                a.triggered.connect(lambda _checked=False, p=p: self.logout(p))
            else:
                a = m.addAction(_("Log in to {platform} …").format(platform=display_name(p)))
                a.triggered.connect(lambda _checked=False, p=p: self.login(p))
        m.addSeparator()
        m.addAction(_("Vote in other channels (unofficial) …")).triggered.connect(self.edit_web_vote)
        m.addAction(_("Set up developer apps …")).triggered.connect(self.edit_apps)

    # ---- Helpers --------------------------------------------------------- #
    def run(self, coro, then=None, label: str | None = None, on_error=None, quiet: bool = False):
        """Run a coroutine in the asyncio thread; the result arrives in the Qt thread.
        quiet: a failure is only logged (background work the user didn't start)."""
        if self._closing:
            coro.close()
            future = Future()
            future.cancel()
            return future
        name = getattr(coro, "__qualname__", "action")  # English name for the log (the label is translated)
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        fut.add_done_callback(lambda f: self._deliver(then, label, on_error, name, f, quiet))
        return fut

    def _deliver(self, then, label, on_error, name, fut, quiet=False) -> None:
        try:
            self.bridge.result.emit((then, label, on_error, name, quiet), fut)
        except RuntimeError:  # window already closed – nobody left to tell
            pass

    def _when_saved(self, store: SecretStore, then) -> None:
        """then(whether the store's last change was saved) – at once, or when the keyring has answered."""
        saved = store.saved()
        if saved.done():
            then(saved.result())
        else:
            saved.add_done_callback(lambda f: self._deliver(then, None, None, "saving", f, True))

    def _on_result(self, meta, fut) -> None:
        if self._closing:
            return
        then, label, on_error, name, quiet = meta
        if fut.cancelled():
            return
        exc = fut.exception()
        if exc and quiet:
            log.warning("%s failed: %s", name, exc)
            if on_error:
                on_error()
            return
        if exc:
            log.error("%s failed: %s", name, exc, exc_info=exc)
            self.statusBar().showMessage(_("Error: {error}").format(error=exc), 12000)
            if on_error:
                on_error()
            self.refresh_accounts()  # e.g. logged out after a rejected refresh token
            return
        if label:
            self.statusBar().showMessage(f"{label} ✓", 6000)
        if then:
            then(fut.result())

    def copy_log(self) -> None:
        QApplication.clipboard().setText(tail(300))
        self.statusBar().showMessage(
            _("Log copied (tokens/secrets redacted) – file: {path}").format(path=LOG_FILE), 10000
        )

    def pause_chat(self, on: bool) -> None:
        for v in self.views():
            v.set_paused(on)
        self.statusBar().showMessage(_("Chat paused – Ctrl+Shift+P resumes") if on else _("Chat resumed"), 5000)

    def change_font(self, step: int) -> None:
        px = self.view.font_px + step if step else DEFAULT_FONT
        self.view.set_font_px(px)
        self.config["chat_font"] = self.view.font_px
        QTimer.singleShot(1, self._change_next_font)
        self.statusBar().showMessage(_("Chat font size: {px} px").format(px=self.view.font_px), 3000)

    def _change_next_font(self) -> None:
        """The other groups follow one after the other, each takes some milliseconds."""
        px = self.config["chat_font"]
        view = next((v for v in self.views() if v.font_px != px), None)
        if view is not None and not self._closing:
            view.set_font_px(px)
            QTimer.singleShot(1, self._change_next_font)

    def toggle_debug(self, on: bool) -> None:
        set_debug(on)
        self.config["debug_log"] = on
        log.info("Verbose log %s", "on" if on else "off")

    def change_language(self, code: str) -> None:
        if code == self.config.get("language", "auto"):
            return
        self.config["language"] = code
        self.save_config()
        log.info("Language changed to %s", code)
        answer = QMessageBox.question(
            self,
            _("Language"),
            _("The new language takes effect after a restart. Restart MultiChat now?"),
        )
        if answer == QMessageBox.StandardButton.Yes:
            restart_app(self)

    def toggle_emotes(self, on: bool) -> None:
        self.emotes.enabled = on
        if on and not self.emotes.global_loaded:
            def loaded(counts: dict) -> None:
                info = ", ".join(f"{k.upper()} {v}" for k, v in counts.items()) or _("none reachable")
                self.statusBar().showMessage(_("Global emotes loaded: {info}").format(info=info), 6000)

            self.run(self.emotes.load_global(), then=loaded)

    def toggle_on_top(self, on: bool) -> None:
        visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
        if visible:
            self.show()

    # ---- Statistics, window state ---------------------------------------- #
    def _perf_stats(self) -> dict:
        """For the verbose log's minute summary (see watchdog.py)."""
        n, self._msg_count = self._msg_count, 0
        movies = [m for v in self.views() for m, _b in v.movies.values()]
        stats = {
            "messages/s": round(n / 60, 1),
            "queued events": len(self._incoming),
            "dropped events": self._incoming.dropped,
            "dropped moderation events": self._incoming.dropped_deletions,
            "chat lines": sum(len(v.rows) for v in self.views()),
            "images not loaded": sum(len(v.failed) for v in self.views()),
            "animations playing": sum(m.state() == m.MovieState.Running for m in movies),
            "of": len(movies),
        }
        for i, panel in enumerate(self.panels):
            for key, (frames, ms) in (panel.video.frame_counts() if panel.video is not None else {}).items():
                name = key if i == 0 else f"{key} (group {i + 1})"
                stats[f"{name} fps"] = round(frames / 60, 1)
                stats[f"{name} ms/frame"] = round(ms / frames, 1)
                tile = panel.video.tiles.get(key)
                behind = tile.buffer_seconds() if tile is not None else None
                if behind is not None:  # see video/catch_up.py
                    stats[f"{name} buffered s"] = round(behind, 1)
                    if tile.catch_up.speed != 1.0:
                        stats[f"{name} speed"] = tile.catch_up.speed
        return stats

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            for v in self.views():
                v.update_animations()  # minimised: animations pause

    # ---- Moderation (logic in moderation/actions.py) ---------------------- #
    def on_anchor(self, url: QUrl) -> None:
        """Left click on a name: select the user (the action bar and user card follow)."""
        msg = self.mod.anchor_url(url)
        if msg:
            self.mod.select(msg)

    def on_name_context(self, url: QUrl) -> None:
        """Right click on a name: select the user and open the menu."""
        msg = self.mod.anchor_url(url)
        if msg:
            self.mod.select(msg)
            self.mod.menu(msg)

    # ---- Accounts -------------------------------------------------------- #
    def refresh_accounts(self) -> None:
        generation = self.accounts["twitch"].session_gen
        if self._native_session != generation or not self.accounts["twitch"].logged_in:
            self._native_session = generation
            self._native_emotes.clear()
            self._native_loading.clear()
        self._native_hint = False
        self._refresh_targets()
        if getattr(self, "live_watch", None) is not None:
            self.live_watch.recheck("twitch")  # the Twitch check needs the login
        own = {p: (own_pattern(a.user_name), a.user_id, a.user_name.lower())
               for p, a in self.accounts.items() if a.logged_in and a.user_name}
        if any(v.own.keys() != own.keys() or any(v.own[p][2] != own[p][2] for p in own) for v in self.views()):
            for v in self.views():
                v.own = own
            if self.messages:
                self.render_all()  # lines naming you are highlighted (or no longer after a logout)

    def login(self, platform: str) -> None:
        cid, secret = self.app_creds(platform)
        if not cid or not secret:
            QMessageBox.information(
                self,
                _("Developer app missing"),
                _("To log in to {platform} you first need the client ID and secret of your own developer app.").format(
                    platform=display_name(platform)
                ),
            )
            self.edit_apps()
            if not all(self.app_creds(platform)):
                return
        self.statusBar().showMessage(
            _("Browser opened – please log in to {platform} …").format(platform=display_name(platform)), 30000
        )
        self.run(
            self.accounts[platform].login(),
            then=lambda who: (self.refresh_accounts(), self.mod.account_changed(platform)),
            label=_("Logged in to {platform}").format(platform=display_name(platform)),
        )

    def _show_login_url(self, url: str) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(_("Log in"))
        box.setText(_("No browser could be opened. Open this link in your browser to log in:"))
        box.setInformativeText(url)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy = box.addButton(_("Copy link"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(url))
        box.open()

    # ---- Updates --------------------------------------------------------- #
    async def _check_update(self) -> None:
        """Asks GitHub once for the latest release (no data about you is sent besides the request)."""
        url = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": f"MultiChat/{APP_VERSION}"}
        try:
            async with self.session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status != 200:
                    log.info("Update check: HTTP %s", r.status)
                    return
                data = await r.json()
        except Exception as e:  # noqa: BLE001 – offline etc.: not worth bothering anyone
            log.info("Update check failed: %s", e)
            return
        latest = str(data.get("tag_name") or "").removeprefix("v")
        if not re.fullmatch(r"[0-9]{1,4}(\.[0-9]{1,4}){1,3}", latest):
            log.info("Update check: ignoring unexpected tag %r", latest[:40])
            return
        if version_tuple(latest) > version_tuple(APP_VERSION):
            log.info("Update check: %s available (running %s)", latest, APP_VERSION)
            # the link is built here – a response can never lead to another site
            self.bridge.update.emit(latest, f"{REPO_URL}/releases/tag/v{latest}")
        else:
            log.info("Update check: %s is current", APP_VERSION)

    def _show_update(self, version: str, url: str) -> None:
        text = _("New version {version} available – open download page").format(version=version)
        self.statusBar().showMessage(text, 30000)
        act = QAction(text, self)
        act.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        self.menuBar().addAction(act)  # visible right in the menu bar

    def _toggle_update_check(self, on: bool) -> None:
        self.config["check_updates"] = on
        self.save_config()

    def logout(self, platform: str) -> None:
        try:
            saved = self.accounts[platform].logout()
        except Exception:
            saved = False
            log.exception("%s: could not persist logout", platform)
        self.refresh_accounts()
        self.mod.account_changed(platform)
        if saved:  # or on its way to the keyring
            self._when_saved(self.accounts[platform].store, lambda ok: self._logged_out(platform, ok))
        else:
            self._logged_out(platform, False)

    def _logged_out(self, platform: str, saved: bool) -> None:
        if saved:
            self.statusBar().showMessage(_("Logged out of {platform}").format(platform=display_name(platform)), 5000)
        else:
            self.statusBar().showMessage(_("Logged out of {platform}, but could not save the logout. "
                                          "The account may return after restarting.").format(platform=display_name(platform)), 15000)

    def _login_lost(self, platform: str) -> None:
        """Logged out by the platform, often during background work nobody waits for: say so, and
        no longer offer it for sending and moderating."""
        if self._closing or self.accounts[platform].logged_in:  # logged in again meanwhile
            return
        self.refresh_accounts()
        self.mod.account_changed(platform)
        self._fill_accounts_menu()  # in case it is open
        self.statusBar().showMessage(
            _("{platform} session expired – please log in again").format(platform=display_name(platform)), 30000)

    def edit_alerts(self) -> None:
        dlg = AlertsDialog(self, self.config["alerts"])
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.config["alerts"] = dlg.values()
            for v in self.views():
                v.alerts_cfg = self.config["alerts"]
            self.save_config()
            self.render_all()

    def toggle_chat_log(self, on: bool) -> None:
        self.chat_log.set_enabled(on)
        self.config["chat_log"] = on
        self.save_config()
        if on:
            self.statusBar().showMessage(_("Chat log on: {folder}").format(folder=CHATLOG_DIR), 8000)

    def edit_quiet(self) -> None:
        dlg = QuietDialog(self, self.config["quiet_rate"], [(p.title(), p.quiet.enabled) for p in self.panels])
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        rate, chosen = dlg.values()
        self.config["quiet_rate"] = rate
        for panel, on in zip(self.panels, chosen):
            panel.quiet.on_rate = rate
            panel.quiet.enabled = on
        self.save_config()  # the group flags are saved with the groups (GroupPanel.to_config)

    def edit_keywords(self) -> None:
        text, ok = QInputDialog.getText(
            self, _("Highlight words"),
            _("Words to highlight, separated by commas (e.g. the game, clip, bug).\n"
              "Lines with one of them get a colour and count on the group's tab."),
            text=", ".join(self.config["highlight_words"]))
        if not ok:
            return
        self.config["highlight_words"] = clean_words(text.split(","))
        for v in self.views():
            v.set_keywords(self.config["highlight_words"])
        self.save_config()
        self.render_all()

    def edit_translation(self) -> None:
        t = self.translations
        dlg = TranslateDialog(self, t.languages(), t.key)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        t.hinted = False  # models or key may still be missing: say so again at the next message
        if dlg.download_cancelled:
            self.statusBar().showMessage(_("Model download cancelled"), 10000)
        if accepted:
            languages, key = dlg.values()
            self.config["translate_languages"] = languages
            self.save_config()
            if key != t.key:
                t.set_key(key)
                self._when_saved(t.store, lambda ok: ok or self.statusBar().showMessage(
                    _("Could not save the DeepL key"), 10000))

    def edit_apps(self) -> None:
        dlg = AppsDialog(self, self.apps.all())
        if dlg.exec() == QDialog.DialogCode.Accepted:
            failed = _("Could not save the developer apps")
            try:
                self.apps.replace_all(dlg.values())
            except OSError as e:  # the file itself couldn't be written
                log.error("Secrets: saving the developer apps failed: %s", e)
                self.statusBar().showMessage(failed, 10000)
                return
            self._when_saved(self.apps, lambda ok: ok or self.statusBar().showMessage(failed, 10000))

    # ---- Overlay --------------------------------------------------------- #
    def overlay_url(self, group: int = 0) -> str:
        """group: only that channel group (1 = first tab), 0 = all."""
        url = f"http://127.0.0.1:{self.config['overlay'].get('port', OVERLAY_PORT)}/?fade=0&size=20"
        return url + (f"&group={group}" if group else "")

    def toggle_overlay(self, on: bool) -> None:
        self.config["overlay"]["enabled"] = on
        self._overlay_retry.stop()
        self._overlay_trouble = False
        if on:
            self._start_overlay()
        else:
            self.run(self.overlay.stop())

    def _start_overlay(self) -> None:
        port = int(self.config["overlay"].get("port", OVERLAY_PORT))

        async def start() -> OSError | None:
            try:
                await self.overlay.start(port)
            except OSError as e:
                return e
            return None

        self.run(start(), then=lambda error: self._overlay_started(port, error))

    def _overlay_started(self, port: int, error: OSError | None) -> None:
        """A port that is taken (often only for a moment) doesn't switch the overlay off for good:
        the setting stays, and it starts as soon as the port is free."""
        if not self.config["overlay"]["enabled"]:  # switched off meanwhile
            return
        if error is None:
            self._overlay_trouble = False
            self.statusBar().showMessage(
                _("Overlay running: {url} – add it in OBS as a browser source").format(url=self.overlay_url()), 15000)
            return
        self._overlay_retry.start()
        if self._overlay_trouble:
            return
        self._overlay_trouble = True
        log.warning("Overlay: cannot use port %d (%s) – trying again every %d s", port, error, OVERLAY_RETRY_S)
        if error.errno == errno.EADDRINUSE:
            text = _("Overlay: port {port} is in use by another program – trying again every {seconds} s").format(
                port=port, seconds=OVERLAY_RETRY_S)
        else:
            text = _("Error: {error}").format(error=error)
        self.statusBar().showMessage(text, 15000)

    def overlay_link_dialog(self) -> None:
        dlg = OverlayLinkDialog(self, int(self.config["overlay"].get("port", OVERLAY_PORT)),
                                [p.title() for p in self.panels])
        if dlg.exec() == QDialog.DialogCode.Accepted:
            hint = "" if self.overlay.running else " " + _("(overlay is still off – enable it under “Overlay”)")
            self.statusBar().showMessage(_("Copied: {url}").format(url=dlg.link()) + hint, 8000)

    def copy_overlay_url(self, group: int = 0) -> None:
        url = self.overlay_url(group)
        QApplication.clipboard().setText(url)
        hint = "" if self.overlay.running else " " + _("(overlay is still off – enable it under “Overlay”)")
        self.statusBar().showMessage(_("Copied: {url}").format(url=url) + hint, 8000)

    # ---- Shutdown -------------------------------------------------------- #
    def closeEvent(self, event) -> None:
        if self._closing:
            super().closeEvent(event)
            return
        self._closing = True
        release_active()  # a start from now on opens a new window (also restart_app)
        self.live_watch.stop()
        self.chat_log.close()
        self._flush_timer.stop()
        self._render_timer.stop()
        self._render_step_timer.stop()
        self._image_timer.stop()
        self._overlay_retry.stop()
        self._render_pending.clear()
        self._catch_up.clear()
        if hasattr(self, "_save_timer"):
            self._save_timer.stop()
        self.emote_complete.shutdown()
        self.translations.shutdown()
        self.save_config()
        self.mod.notes.save()
        self._vanish()
        self.saver.wait()
        self.mod.notes.save()  # only if that failed: once more
        self.saver.close()
        for t in self.readers.values():
            t.cancel()
        for panel in [*self.panels, *self._spare]:
            panel.view.shutdown()
            if panel.video is not None:
                panel.video.shutdown()

        async def shutdown() -> None:
            # This event loop belongs exclusively to this window. Finish cancellation
            # before closing its HTTP session/loop, including pending account queries.
            # A token renewal is finished first: the platform may have swapped the refresh token.
            busy = {task for acc in self.accounts.values() for task in acc.busy}
            tasks = asyncio.all_tasks() - {asyncio.current_task()} - busy
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if busy:
                _done, late = await asyncio.wait(busy, timeout=CLOSE_WAIT)
                for task in late:
                    task.cancel()
                await asyncio.gather(*late, return_exceptions=True)
            await self.overlay.stop()
            await self.session.close()
            await self.loop.shutdown_asyncgens()

        try:
            wait = CLOSE_WAIT if any(acc.busy for acc in self.accounts.values()) else 0
            asyncio.run_coroutine_threadsafe(shutdown(), self.loop).result(3 + wait)
        except Exception:  # noqa: BLE001, S110 – best-effort cleanup, a failure changes nothing
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._loop_thread.join(timeout=1)
        if not self._loop_thread.is_alive():
            self.loop.close()
        end = time.monotonic() + CLOSE_WAIT
        for store in self.stores:
            store.close(max(0.0, end - time.monotonic()))
        self.keyring.stop()
        super().closeEvent(event)

    def _vanish(self) -> None:
        """Takes the closing window off the screen: what follows can take seconds (video tiles, a token
        renewal, the keyring)."""
        self.hide()
        # Wayland: Qt only sends that to the compositor when it handles events the next time
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
                                   | QEventLoop.ProcessEventsFlag.ExcludeSocketNotifiers)


def restart_app(win: QMainWindow) -> None:
    """Start a new instance (AppImage, frozen binary or source) and close this one."""
    if os.environ.get("APPIMAGE"):
        prog, args = os.environ["APPIMAGE"], []
    elif getattr(sys, "frozen", False):
        prog, args = sys.executable, []
    else:
        prog, args = sys.executable, ["-m", "multichat"]
    log.info("Restarting: %s %s", prog, " ".join(args))
    win.close()
    # from the directory that contains the package, so `-m multichat` also works from a source checkout
    QProcess.startDetached(prog, args, str(Path(__file__).resolve().parents[2]))
    QApplication.quit()

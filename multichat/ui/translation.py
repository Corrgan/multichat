# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: translating chat messages into the app language (chat/translate.py).

Messages in a configured language are translated automatically, any message on request
(right-click "Translate"). Equal texts share one translation (cache and one request), so a
spam wave of the same line costs the DeepL quota once."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict

import aiohttp
from PyQt6.QtCore import QTimer

from ..chat import ChatMessage
from ..chat import translate as tr
from ..core import i18n
from ..core.i18n import _
from ..overlay.server import translation_payload

log = logging.getLogger("multichat")

BATCH_MS = 300  # collect messages this long, then send them in one request
MAX_BATCH = 50  # texts per DeepL request
MAX_CACHE = 2000
MAX_WAITING = 300  # distinct texts waiting for a translation; more are not translated
ERROR_PAUSE = 60  # seconds without automatic requests after a failure (wrong key, quota, offline)
TIMEOUT = 15


def message_text(m: ChatMessage) -> str:
    """The text a translation is made of: text parts only (emote names would confuse it)."""
    return "".join(v for k, v, _a in m.parts if k == "text").strip()


class Translations:
    """Owned by MainWindow; all methods run in the Qt thread."""

    def __init__(self, win, store) -> None:
        self.win = win
        self.store = store  # SecretStore "translate": {"deepl": {"key": …}}
        self.cache: OrderedDict = OrderedDict()  # (text, app language) -> translation ("" = nothing to show)
        self.waiting: dict = {}  # (text, app language) -> [message, asked by the user]
        self.queue: list = []  # (key, source language or None) not sent yet
        self.paused_until = 0.0
        self.hinted = False
        self.timer = QTimer(win)
        self.timer.setSingleShot(True)
        self.timer.setInterval(BATCH_MS)
        self.timer.timeout.connect(self._send)

    # ---- Settings -------------------------------------------------------- #
    @property
    def key(self) -> str:
        return str(self.store.get("deepl").get("key") or "").strip()

    def set_key(self, key: str) -> bool:
        key = key.strip()
        self.paused_until = 0.0
        if not key:
            return self.store.delete("deepl")
        return self.store.replace("deepl", {"key": key})

    def languages(self) -> list[str]:
        chosen = tr.clean_languages(self.win.config.get("translate_languages"))
        return tr.default_languages(i18n.current()) if chosen is None else chosen

    def _no_key(self) -> None:
        self.win.statusBar().showMessage(_("Translation needs a DeepL key: View → Translation …"), 10000)

    # ---- Requests -------------------------------------------------------- #
    def prepare(self, m: ChatMessage) -> None:
        """For each new message before it is shown: a known translation is attached right away,
        a needed one is requested (the lines are updated when it arrives)."""
        if m.translation or m.deleted:
            return
        text = message_text(m)
        source = tr.wanted(text, self.languages(), i18n.current()) if text else None
        if source is None:
            return
        if not self.key:
            if not self.hinted:
                self.hinted = True
                self._no_key()
            return
        k = (text, i18n.current())
        if k in self.cache:
            m.translation = self.cache[k]
        elif time.monotonic() >= self.paused_until:
            self._request(m, k, source, asked=False)

    def translate_now(self, m: ChatMessage) -> None:
        """Right-click "Translate": any message; the language is left to DeepL unless detected."""
        text = message_text(m)
        if not text:
            return
        if not self.key:
            self._no_key()
            return
        k = (text, i18n.current())
        if k in self.cache:
            self._apply([m], self.cache[k], asked=True)
            return
        self.paused_until = 0.0  # asked for by the user: try again even after a failure
        self._request(m, k, tr.detect(text, i18n.current()), asked=True)

    def _request(self, m: ChatMessage, k: tuple, source: str | None, asked: bool) -> None:
        if k in self.waiting:
            self.waiting[k].append((m, asked))
            return
        if len(self.waiting) >= MAX_WAITING:
            return
        self.waiting[k] = [(m, asked)]
        self.queue.append((k, source))
        if not self.timer.isActive():
            self.timer.start()

    def _send(self) -> None:
        queue, self.queue = self.queue, []
        groups: dict = {}
        for k, source in queue:
            groups.setdefault(source, []).append(k)
        key, lang = self.key, i18n.current()
        for source, keys in groups.items():
            for i in range(0, len(keys), MAX_BATCH):
                chunk = keys[i:i + MAX_BATCH]
                self.win.run(self._fetch(key, [t for t, _lang in chunk], lang, source),
                             then=lambda result, chunk=chunk: self._done(chunk, result), quiet=True)

    async def _fetch(self, key: str, texts: list[str], lang: str, source: str | None):
        """("ok", [(translation, detected)]) or ("error", message) – never raises."""
        try:
            return "ok", await asyncio.wait_for(tr.deepl(self.win.session, key, texts, lang, source), TIMEOUT)
        except tr.TranslateError as e:
            return "error", str(e)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            log.warning("Translation request failed: %s", e)
            return "error", _("DeepL not reachable")

    def _done(self, keys: list, result) -> None:
        status, value = result
        if status != "ok":
            self.paused_until = time.monotonic() + ERROR_PAUSE
            for k in keys:
                self.waiting.pop(k, None)
            log.warning("Translation failed: %s", value)
            self.win.statusBar().showMessage(_("Translation failed: {error}").format(error=value), 10000)
            return
        for k, (text, detected) in zip(keys, value):
            original, lang = k
            if not text or detected == tr.base(lang) or text == original:
                text = ""  # already in the app language
            self.cache[k] = text
            while len(self.cache) > MAX_CACHE:
                self.cache.popitem(last=False)
            entries = self.waiting.pop(k, [])
            self._apply([m for m, _asked in entries], text, asked=any(a for _m, a in entries))

    def _apply(self, msgs: list, text: str, asked: bool = False) -> None:
        if not text:
            if asked:
                self.win.statusBar().showMessage(_("The message is already in the app language"), 5000)
            return
        changed = [m for m in msgs if m.translation != text]
        for m in changed:
            m.translation = text
            if self.win.overlay.running:
                self.win.overlay.publish(translation_payload(m))
        if changed:
            self.win.update_lines(changed)

# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Main window part: translating chat messages into the app language (chat/translate.py).

Messages in a configured language are translated automatically, any message on request
(right-click "Translate"). Equal texts share one translation (cache and one request), so a
spam wave of the same line costs the DeepL quota once. With a DeepL key DeepL translates;
without one the offline models do (chat/offline.py), once downloaded: one batch at a time in a
worker thread of their own, so a busy chat cannot tie up the threads the network work needs."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor

import aiohttp
from PyQt6.QtCore import QTimer

from ..chat import ChatMessage, insults, offline
from ..chat import translate as tr
from ..core import i18n
from ..core.i18n import _
from ..overlay.server import translation_payload

log = logging.getLogger("multichat")

BATCH_MS = 300  # collect messages this long, then send them in one request
MAX_BATCH = 50  # texts per DeepL request
MAX_CACHE = 2000
MAX_WAITING = 300  # distinct texts waiting for a translation; then the oldest goes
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
        self.offline = offline.Translator()
        self.offline_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="translate")
        self.offline_busy = False  # a batch is being translated offline; the queue waits for it
        # insult glossary in the DeepL account (asyncio thread only): key it was made for, its id or ""
        # after a failure (then translations go on without it until the key changes), lock for the setup
        self.glossary: tuple[str, str] | None = None
        self.glossary_lock: asyncio.Lock | None = None
        # messages from before the language identifier or the offline engine was loaded: (message, asked
        # by the user)
        self.held: deque = deque(maxlen=MAX_WAITING)
        self.loading: set[str] = set()  # "identifier", "engine": loaded or on the way
        # one after the other: several threads at once keep Python's lock from the window for longer
        self._loader = ThreadPoolExecutor(1, thread_name_prefix="multichat-io-load")
        self.engine_loaded = False  # imported – or known to be missing in this build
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
        if offline.engine_available():
            msg = _("Offline translation models are missing: View → Translation …")
        else:
            msg = _("Translation needs a DeepL key: View → Translation …")
        self.win.statusBar().showMessage(msg, 10000)

    def _can_translate(self, source: str | None) -> bool:
        """DeepL with a key; otherwise offline, if the models for this source are installed."""
        if self.key:
            return True
        if source is None or not offline.engine_available():
            return False
        sources = ("uk", "ru") if source == "uk" else (source,)
        return all(offline.installed(p) for s in sources for p in offline.route(s, i18n.current()))

    # ---- Loading --------------------------------------------------------- #
    def preload(self, then=None) -> None:
        """Once the window is drawn: what the first messages will need, then then() in the same thread."""
        self._load("identifier")
        if not self.key and any(offline.installed(p) for p in offline.needed_pairs(self.languages(), i18n.current())):
            self._load("engine")
        if then:
            self._loader.submit(then)

    def _load(self, what: str) -> None:
        """In the background: each takes a few tenths of a second."""
        if what in self.loading or self.win._closing:
            return
        self.loading.add(what)

        def loaded(_ok: bool = False) -> None:
            self.engine_loaded = self.engine_loaded or what == "engine"
            self._retry_held()

        future = self._loader.submit(tr.load_identifier if what == "identifier" else offline.engine_available)
        future.add_done_callback(lambda f: self.win._deliver(loaded, None, loaded, f"loading the {what}", f, True))

    def _wait(self, m: ChatMessage, source: str | None, asked: bool) -> bool:
        """Whether this message has to wait for something that isn't loaded yet; it is kept then."""
        if tr.undecided(source) and not (asked and self.key):  # DeepL recognises the language itself
            what = "identifier"
        elif (asked or source) and not self.engine_loaded and not self.key:
            what = "engine"
        else:
            return False
        self.held.append((m, asked))
        self._load(what)
        return True

    def _retry_held(self) -> None:
        held, self.held = self.held, deque(maxlen=MAX_WAITING)
        changed = []
        for m, asked in held:
            if asked:
                self.translate_now(m)
                continue
            self.prepare(m)
            if m.translation:  # known by now – but the message is on screen without it
                changed.append(m)
                if self.win.overlay.running:
                    self.win.overlay.publish(translation_payload(m))
        if changed:
            self.win.update_lines(changed, gathered=True)

    # ---- Requests -------------------------------------------------------- #
    def prepare(self, m: ChatMessage) -> None:
        """For each new message before it is shown: a known translation is attached right away,
        a needed one is requested (the lines are updated when it arrives)."""
        if m.translation or m.deleted:
            return
        text = message_text(m)
        if not text:
            return
        source = tr.wanted(text, self.languages(), i18n.current())
        if self._wait(m, source, asked=False) or source is None:
            return
        if not self._can_translate(source):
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
        """Right-click "Translate": any message; the language is left to DeepL unless detected
        (offline the language must be detected)."""
        text = message_text(m)
        if not text:
            return
        source = tr.detect(text, i18n.current())
        if self._wait(m, source, asked=True):
            return
        if not self._can_translate(source):
            if not self.key and offline.engine_available() and source is None:
                self.win.statusBar().showMessage(_("Language not recognised – offline translation needs it"), 8000)
            else:
                self._no_key()
            return
        k = (text, i18n.current())
        if k in self.cache:
            changed = self._attach([m], self.cache[k], asked=True)
            if changed:
                self.win.update_lines(changed)
            return
        self.paused_until = 0.0  # asked for by the user: try again even after a failure
        self._request(m, k, source, asked=True)

    def _request(self, m: ChatMessage, k: tuple, source: str | None, asked: bool) -> None:
        if k in self.waiting:
            self.waiting[k].append((m, asked))
            return
        if len(self.waiting) >= MAX_WAITING and not self._drop_oldest():
            return
        self.waiting[k] = [(m, asked)]
        self.queue.append((k, source))
        if not self.timer.isActive():
            self.timer.start()

    def _drop_oldest(self) -> bool:
        """Room for a newer line: the oldest one still queued goes untranslated (not one the
        user asked for). False if there is none – all are being translated."""
        for i, (k, _source) in enumerate(self.queue):
            if not any(asked for _m, asked in self.waiting.get(k, ())):
                del self.queue[i]
                self.waiting.pop(k, None)
                return True
        return False

    def _send(self) -> None:
        key, lang = self.key, i18n.current()
        if not key:
            self._send_offline(lang)
            return
        queue, self.queue = self.queue, []
        groups: dict = {}
        for k, source in queue:
            groups.setdefault(source, []).append(k)
        for source, keys in groups.items():
            for i in range(0, len(keys), MAX_BATCH):
                chunk = keys[i:i + MAX_BATCH]
                texts = [t for t, _lang in chunk]
                self.win.run(self._fetch(key, texts, lang, source),
                             then=lambda result, chunk=chunk: self._done(chunk, result), quiet=True)

    def _send_offline(self, lang: str) -> None:
        """One batch of one source language at a time; the rest waits in the queue (bounded by
        MAX_WAITING) and goes out when the batch is done."""
        if self.offline_busy or not self.queue:
            return
        # Cyrillic needs the model of the actual language, chosen per message
        resolved = [(k, offline.cyrillic_source(k[0]) if source == "uk" else source) for k, source in self.queue]
        source = resolved[0][1]
        chunk = [k for k, s in resolved if s == source][:MAX_BATCH]
        taken = set(chunk)
        self.queue = [(k, s) for k, s in self.queue if k not in taken]
        self.offline_busy = True

        def finished(result=None) -> None:
            self.offline_busy = False
            if result is not None:
                self._done(chunk, result)
            else:  # the job itself failed (not the translation): forget these texts
                for k in chunk:
                    self.waiting.pop(k, None)
            if self.queue and not self.timer.isActive():
                self.timer.start()

        self.win.run(self._fetch_offline([t for t, _lang in chunk], lang, source),
                     then=finished, on_error=finished, quiet=True)

    def shutdown(self) -> None:
        """Window closing: drop queued offline work (a running batch finishes in its thread)."""
        self.queue.clear()
        self.offline_pool.shutdown(wait=False, cancel_futures=True)
        self._loader.shutdown(wait=False, cancel_futures=True)

    async def _fetch_offline(self, texts: list[str], lang: str, source: str):
        """Like _fetch, with the offline models in their worker thread (CPU work, seconds per batch)."""
        try:
            out = await asyncio.get_running_loop().run_in_executor(
                self.offline_pool, self.offline.translate, texts, source, lang)
        except Exception as e:  # noqa: BLE001 – a broken model must not take the chat down
            log.warning("Offline translation failed: %s", e)
            return "error", _("offline translation failed")
        # a model can repeat itself up to its length limit: same cleaning and limit as DeepL's text
        return "ok", [(tr.clean_translation(t), source) for t in out]

    async def _glossary_id(self, key: str) -> str:
        """The insult glossary for this key ("" if it cannot be had) – looked up or created once per key."""
        if self.glossary_lock is None:
            self.glossary_lock = asyncio.Lock()
        async with self.glossary_lock:
            if self.glossary is None or self.glossary[0] != key:
                try:
                    gid = await asyncio.wait_for(tr.deepl_glossary(self.win.session, key), TIMEOUT)
                except (tr.TranslateError, aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                    log.warning("DeepL insult glossary unavailable, translating without it: %s", e)
                    gid = ""
                self.glossary = (key, gid)
            return self.glossary[1]

    async def _fetch(self, key: str, texts: list[str], lang: str, source: str | None):
        """("ok", [(translation, detected)]) or ("error", message) – never raises."""
        try:
            glossary = await self._glossary_id(key) if insults.has_glossary(source, lang) else ""
            extra = {"glossary": glossary} if glossary else {}
            return "ok", await asyncio.wait_for(tr.deepl(self.win.session, key, texts, lang, source, **extra), TIMEOUT)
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
        changed = []
        for k, (text, detected) in zip(keys, value):
            original, lang = k
            if not text or detected == tr.base(lang) or text == original:
                text = ""  # already in the app language
            self.cache[k] = text
            while len(self.cache) > MAX_CACHE:
                self.cache.popitem(last=False)
            entries = self.waiting.pop(k, [])
            changed += self._attach([m for m, _asked in entries], text, asked=any(a for _m, a in entries))
        if changed:
            self.win.update_lines(changed, gathered=True)

    def _attach(self, msgs: list, text: str, asked: bool = False) -> list:
        """Gives the messages this translation; returns those whose lines have to be drawn again."""
        if not text:
            if asked:
                self.win.statusBar().showMessage(_("The message is already in the app language"), 5000)
            return []
        changed = [m for m in msgs if m.translation != text]
        for m in changed:
            m.translation = text
            if self.win.overlay.running:
                self.win.overlay.publish(translation_payload(m))
        return changed

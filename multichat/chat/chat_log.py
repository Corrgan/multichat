# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Local chat log (off unless switched on): one JSON-lines file per channel and day under
~/.local/state/multichat/chatlog/, readable only by you (0600), deleted after KEEP_DAYS.
For finding clip moments and as a moderator's record. Nothing leaves the computer."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..core.logsetup import LOG_DIR
from .models import ChatMessage, Deletion

log = logging.getLogger("multichat.chatlog")

CHATLOG_DIR = LOG_DIR / "chatlog"
KEEP_DAYS = 30
MAX_OPEN = 16  # file handles kept open (one per channel and day)
QUIET_ERRORS = 600  # s without a failed write before a new failure is reported again
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _name(platform: str, channel: str, day: str) -> str:
    channel = _SAFE.sub("_", channel.lower()).strip("._")[:80] or "channel"
    return f"{day}_{platform}_{channel}.jsonl"


class ChatLog:
    def __init__(self, folder: Path = CHATLOG_DIR, keep_days: int = KEEP_DAYS) -> None:
        self.folder = folder
        self.keep_days = keep_days
        self.enabled = False
        self._files: dict[str, object] = {}
        self._failing: dict[str, float] = {}  # "platform_channel.jsonl" → its last failed write
        self._channels: dict[str, str] = {}  # source key → channel name of its messages
        self.on_error: Callable[[OSError], None] | None = None  # called once per failure

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        self._failing.clear()
        if on:
            # in a thread: hundreds of files on a busy disk would stop the window
            threading.Thread(target=self.prune, name="chatlog-prune", daemon=True).start()
        else:
            self.close()

    def prune(self, now: float | None = None) -> int:
        """Deletes log files older than keep_days (by the date in the name). Returns how many."""
        if not self.folder.is_dir():
            return 0
        cutoff = time.strftime("%Y-%m-%d", time.localtime((now or time.time()) - self.keep_days * 86400))
        n = 0
        for p in self.folder.glob("*.jsonl"):
            if p.name[:10] < cutoff and not p.is_symlink():
                try:
                    p.unlink(missing_ok=True)  # switched on twice: another thread may be at it
                    n += 1
                except OSError as e:
                    log.info("Could not delete old chat log %s: %s", p.name, e)
        return n

    def _open(self, name: str):
        f = self._files.get(name)
        if f is None:
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            path = self.folder / name
            # O_NOFOLLOW: never append through a planted symlink; 0600 for a new file
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            f = os.fdopen(fd, "a", encoding="utf-8")
            with open(path, "rb") as r:  # a write that failed midway left half a line: don't glue onto it
                if r.seek(0, os.SEEK_END):
                    r.seek(-1, os.SEEK_END)
                    if r.read(1) != b"\n":
                        f.write("\n")
            if len(self._files) >= MAX_OPEN:
                self._close(next(iter(self._files)))
            self._files[name] = f
        return f

    def write(self, m: ChatMessage) -> None:
        if not self.enabled:
            return
        if m.source:
            self._channels[m.source] = m.channel
        entry = {"ts": round(m.timestamp, 3), "platform": m.platform, "channel": m.channel, "user": m.user,
                 "user_id": m.user_id, "msg_id": m.msg_id, "text": m.text}
        if m.event:
            entry.update(event=m.event, event_value=m.event_value, event_text=m.event_text)
        if m.badges:
            entry["roles"] = list(m.badges)
        self._write(entry, m.timestamp)

    def write_deletion(self, ev: Deletion) -> None:
        """A deleted message, a timed out or banned user, a cleared chat: the same keys as a
        message line (user and text empty), holding only what the platform said about the act."""
        if not self.enabled:
            return
        now = time.time()
        channel = self._channels.get(ev.source) or ev.source.partition(":")[2]
        entry = {"ts": round(now, 3), "platform": ev.platform, "channel": channel, "user": "",
                 "user_id": ev.user_id or "", "msg_id": ev.msg_id or "", "text": "", "event": "deletion"}
        if ev.clear_all:
            entry["clear_all"] = True
        self._write(entry, now)

    def _write(self, entry: dict, timestamp: float) -> None:
        day = time.strftime("%Y-%m-%d", time.localtime(timestamp))
        name = _name(entry["platform"], entry["channel"], day)
        try:
            self._open(name).write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as e:
            self._error(name, e)

    def _error(self, name: str, e: OSError) -> None:
        """Lines written while it fails are lost; the next one tries again with a fresh handle."""
        self._close(name)
        now = time.monotonic()
        report = not any(now - t < QUIET_ERRORS for t in self._failing.values())
        self._failing[name[11:]] = now  # without the date
        if report:
            log.warning("Chat log could not be written: %s", e)
            if self.on_error:
                self.on_error(e)

    def _close(self, name: str) -> None:
        f = self._files.pop(name, None)
        if f is not None:
            try:
                f.close()
            except OSError:
                pass

    def flush(self) -> None:
        for name, f in list(self._files.items()):
            try:
                f.flush()
            except OSError as e:
                self._error(name, e)
            else:
                self._failing.pop(name[11:], None)

    def close(self) -> None:
        for name in list(self._files):
            self._close(name)

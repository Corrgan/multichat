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
from pathlib import Path

from ..core.logsetup import LOG_DIR
from .models import ChatMessage

log = logging.getLogger("multichat.chatlog")

CHATLOG_DIR = LOG_DIR / "chatlog"
KEEP_DAYS = 30
MAX_OPEN = 16  # file handles kept open (one per channel and day)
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
        self._failed = False

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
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
            if len(self._files) >= MAX_OPEN:
                self._files.pop(next(iter(self._files))).close()
            self._files[name] = f
        return f

    def write(self, m: ChatMessage) -> None:
        if not self.enabled or self._failed:
            return
        entry = {"ts": round(m.timestamp, 3), "platform": m.platform, "channel": m.channel, "user": m.user,
                 "user_id": m.user_id, "msg_id": m.msg_id, "text": m.text}
        if m.event:
            entry.update(event=m.event, event_value=m.event_value, event_text=m.event_text)
        if m.badges:
            entry["roles"] = list(m.badges)
        day = time.strftime("%Y-%m-%d", time.localtime(m.timestamp))
        try:
            self._open(_name(m.platform, m.channel, day)).write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as e:
            self._failed = True  # say it once, don't retry every message
            log.warning("Chat log could not be written (%s) – off until restart", e)

    def flush(self) -> None:
        for f in self._files.values():
            try:
                f.flush()
            except OSError:
                pass

    def close(self) -> None:
        for f in self._files.values():
            try:
                f.close()
            except OSError:
                pass
        self._files.clear()

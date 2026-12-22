# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Storage for login tokens and the client secrets of the developer apps.

By default the data goes into the system keyring via the Secret Service API
(KWallet, GNOME Keyring, KeePassXC …). If none is available, it falls back to JSON
files in ~/.config/multichat/ that only the user can read (0600).
MULTICHAT_SECRETS=file forces the files, MULTICHAT_SECRETS=keyring the keyring: then
nothing is ever written to a file – without a working keyring, logins only last until
the app is closed.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
from concurrent.futures import Future, TimeoutError
from pathlib import Path

from ..core.config import write_private

log = logging.getLogger("multichat.secrets")

SERVICE = "multichat"


class FileBackend:
    """One JSON file per item, readable only by the user."""

    name = "file"

    def __init__(self, directory: Path) -> None:
        self.dir = directory

    def path(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    def load(self, key: str) -> dict | None:
        try:
            return json.loads(self.path(key).read_text())
        except FileNotFoundError:
            return None
        except Exception as e:  # noqa: BLE001
            log.warning("%s unreadable: %s", self.path(key), e)
            return None

    def save(self, key: str, data: dict) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(self.path(key), data)  # O_NOFOLLOW, fchmod, fsync – like the settings

    def delete(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)


class MemoryBackend:
    """MULTICHAT_SECRETS=keyring without a usable keyring: kept in memory only."""

    name = "memory (not saved – no keyring)"
    strict = True

    def __init__(self) -> None:
        self.items: dict = {}

    def load(self, key: str) -> dict | None:
        return self.items.get(key)

    def save(self, key: str, data: dict) -> None:
        self.items[key] = json.loads(json.dumps(data))

    def delete(self, key: str) -> None:
        self.items.pop(key, None)


class KeyringBackend:
    """One keyring entry per item (service "multichat"), the value is JSON."""

    strict = False  # True: never fall back to a file (MULTICHAT_SECRETS=keyring)

    def __init__(self, keyring) -> None:
        self.kr = keyring
        self.name = f"keyring ({type(keyring).__module__.rsplit('.', 1)[-1]})"

    def load(self, key: str) -> dict | None:
        raw = self.kr.get_password(SERVICE, key)
        return json.loads(raw) if raw else None

    def save(self, key: str, data: dict) -> None:
        self.kr.set_password(SERVICE, key, json.dumps(data))

    def delete(self, key: str) -> None:
        try:
            self.kr.delete_password(SERVICE, key)
        except Exception:  # noqa: BLE001, S110 – not present
            pass


def system_keyring():
    """The usable system keyring or None (also when it is locked and stays locked)."""
    try:
        import keyring  # type: ignore
        from keyring.backends import fail  # type: ignore

        kr = keyring.get_keyring()
        backends = getattr(kr, "backends", [kr])  # ChainerBackend wraps several
        if isinstance(kr, fail.Keyring) or not backends or getattr(kr, "priority", 0) <= 0:
            log.info("Secrets: no system keyring available")
            return None
        kr.get_password(SERVICE, "probe")  # fails if the keyring cannot be opened
        return kr
    except Exception as e:  # noqa: BLE001
        log.warning("Secrets: system keyring not usable: %s", e)
        return None


def choose_backend(directory: Path):
    """→ (backend, file backend for fallback/migration)"""
    files = FileBackend(directory)
    mode = os.environ.get("MULTICHAT_SECRETS", "auto").lower()
    if mode == "file":
        return files, files
    kr = system_keyring()
    if kr is None:
        if mode == "keyring":
            log.error("Secrets: MULTICHAT_SECRETS=keyring, but no keyring is available – logins are kept "
                      "in memory only (nothing is written to a file)")
            return MemoryBackend(), None
        return files, files
    backend = KeyringBackend(kr)
    backend.strict = mode == "keyring"
    return backend, files


def _older(entry: dict, than) -> bool:
    """Whether a login is certainly older than another one of the platform: access tokens last some
    hours, so their ends lie days apart only if one was renewed long after the other."""
    try:
        return float(than["expires_at"]) - float(entry["expires_at"]) > 2 * 86400
    except (KeyError, TypeError, ValueError):  # no login, or nothing to compare
        return False


def _merge(keyring: dict, file: dict) -> dict:
    """The keyring's entries with the changes a file holds that was written while the keyring was away.
    None in the file: deleted there. What the file doesn't name was out of its sight – it stays."""
    out = dict(keyring)
    for platform, entry in file.items():
        if entry is None:
            out[platform] = None
        elif isinstance(entry, dict) and any(entry.values()) and not _older(entry, out.get(platform)):
            out[platform] = entry
    return out


class KeyringThread:
    """The one thread that talks to the keyring while the app runs. A locked keyring answers only
    when its unlock dialog is closed – neither the window nor the chats may wait for that."""

    def __init__(self) -> None:
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        threading.Thread(target=self._work, name="keyring", daemon=True).start()

    def submit(self, job) -> Future:
        future: Future = Future()
        self._jobs.put((job, future))
        return future

    def stop(self) -> None:
        """After the jobs so far."""
        self._jobs.put(None)

    def _work(self) -> None:
        while (item := self._jobs.get()) is not None:
            job, future = item
            try:
                future.set_result(job())
            except Exception as e:  # noqa: BLE001 – belongs to whoever waits for the result
                future.set_exception(e)


class SecretStore:
    """A dict of per-platform dicts, stored as one item (e.g. "tokens" or "apps"). In memory and in a
    file a deleted entry is None: the keyring may still have it and must not bring it back.

    With a KeyringThread, changes return at once and it writes them to the keyring in their order,
    always the newest state (saved() tells how it went). Files are written directly."""

    def __init__(self, key: str, backend, files: FileBackend | None = None, thread: KeyringThread | None = None) -> None:
        self.key = key
        self.backend = backend
        self.files = files if files is not None else (backend if isinstance(backend, FileBackend) else None)
        self.lock = threading.Lock()  # never held while the KeyringThread talks to the keyring
        self.thread = thread
        self._version = 0  # counts the changes
        self._saving: Future | None = None  # changes the KeyringThread hasn't written yet
        self._saved = True  # whether the last change was saved
        self.unread = False  # the backend couldn't be read: it may hold entries that self.data doesn't show
        self.file_left = False  # a file whose entries are in self.data, but not in the keyring yet
        try:
            data = backend.load(key)
            self.data = data if isinstance(data, dict) else {}  # damaged store: valid JSON, but no dict
        except Exception as e:  # noqa: BLE001
            log.warning("Secrets: reading %s from %s failed: %s", key, backend.name, e)
            self.data = {}
            self.unread = True
        self._migrate_files()

    def _migrate_files(self) -> None:
        """A JSON file next to a keyring: from an older version, or written while the keyring was
        away – at the start or because it failed while the app ran (_save). Its changes go into
        the keyring (_merge) and the file is deleted. While the keyring can't be used, the file
        takes the changes and the keyring stays as it is."""
        if not self.files or self.files is self.backend:
            return
        old = self.files.load(self.key)
        if old is not None:
            self.data = _merge(self.data, old if isinstance(old, dict) else {})
            self.file_left = True
        if self.file_left and not self.unread:
            try:
                self._save_backend(self.data)
                if self.backend.load(self.key) != self._entries(self.data):
                    raise RuntimeError("read-back mismatch")
            except Exception as e:  # noqa: BLE001
                log.warning("Secrets: moving %s into the keyring failed, keeping the file: %s", self.key, e)
            else:
                self._delete_file()
                log.info("Secrets: %s moved from %s into the %s", self.key, self.files.path(self.key).name, self.backend.name)
                return
        if (self.file_left or self.unread) and not getattr(self.backend, "strict", False):
            self.backend = self.files  # keep using the file – it stays the newest state

    def _delete_file(self) -> None:
        """Its entries are in the keyring now."""
        try:
            self.files.delete(self.key)
            self.file_left = False
        except OSError as e:
            log.warning("Secrets: %s could not be deleted: %s", self.files.path(self.key), e)

    @staticmethod
    def _entries(data: dict) -> dict:
        return {k: v for k, v in data.items() if v is not None}

    def _save_backend(self, data: dict) -> None:
        if self.backend is self.files:
            self.backend.save(self.key, data)  # with the deletions, for _merge
            return
        if self.unread:  # keyring-only mode: never overwrite entries that were not seen
            hidden = self.backend.load(self.key)
            data = _merge(hidden if isinstance(hidden, dict) else {}, data)
        self.backend.save(self.key, self._entries(data))

    @property
    def backend_name(self) -> str:
        return self.backend.name

    def all(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self._entries(self.data)))

    def get(self, platform: str) -> dict:
        with self.lock:
            return dict(self.data.get(platform) or {})

    def update(self, platform: str, **values) -> bool:
        with self.lock:
            self.data[platform] = {**(self.data.get(platform) or {}), **values}
            return self._save()

    def replace(self, platform: str, values: dict) -> bool:
        with self.lock:
            self.data[platform] = dict(values)
            return self._save()

    def replace_all(self, data: dict) -> bool:
        with self.lock:
            # empty entries (a form left empty) are none – and a deletion only where there was something
            new = {k: v for k, v in json.loads(json.dumps(data)).items() if v and any(v.values())}
            self.data = {**dict.fromkeys(self.data), **new}
            return self._save()

    def delete(self, platform: str) -> bool:
        with self.lock:
            self.data[platform] = None
            return self._save()

    def saved(self) -> Future:
        """Done when the changes so far are written: whether they were saved."""
        with self.lock:
            if self._saving is not None:
                return self._saving
            future: Future = Future()
            future.set_result(self._saved)
            return future

    def close(self, timeout: float) -> None:
        """App closing: waits for the keyring, but not for ever – what it hasn't taken by then goes
        into the file, which the next start merges (_migrate_files)."""
        try:
            self.saved().result(timeout)
            return
        except TimeoutError:
            pass
        with self.lock:
            if self._saving is None:  # just in time
                return
            if getattr(self.backend, "strict", False) or not self.files:
                log.error("Secrets: the %s didn't answer – the last change of %s is not saved", self.backend.name, self.key)
                return
            log.error("Secrets: the %s didn't answer – keeping %s in the file", self.backend.name, self.key)
            try:
                self.files.save(self.key, self.data)
                self.file_left = True  # deleted again if the keyring does answer
            except OSError as e:
                log.error("Secrets: saving %s in the file failed: %s", self.key, e)

    def _save(self) -> bool:
        """Whether the new state was saved (with a KeyringThread: is on its way, see saved()); memory
        changes survive a failed save. Called with the lock."""
        self._version += 1
        if self.thread is not None and self.backend is not self.files:
            if self._saving is None:
                self._saving = Future()
                self.thread.submit(self._write)
            return True
        keyring = self.backend
        try:
            self._save_backend(self.data)
            self._saved = True
            if self.file_left and self.backend is not self.files:
                self._delete_file()
        except Exception as e:  # noqa: BLE001
            self._saved = False
            self._saved = self._save_failed(e)
            if self.backend is not keyring:
                self._drop(keyring)
        return self._saved

    def _write(self) -> None:
        """In the KeyringThread: writes until no change is left."""
        keyring, saved, finished = self.backend, False, False
        while not finished:
            with self.lock:
                data, version = dict(self.data), self._version
            error = None
            try:
                self._save_backend(data)
            except Exception as e:  # noqa: BLE001
                error = e
            with self.lock:
                if error is None:
                    saved = True
                elif version == self._version or not getattr(keyring, "strict", False):
                    try:
                        saved = self._save_failed(error)  # the file gets the newest state
                    except Exception as e:  # noqa: BLE001 – full disk …
                        log.error("Secrets: saving %s in the file failed, too: %s", self.key, e)
                        saved = False
                finished = version == self._version or self.backend is not keyring
                if finished:
                    if error is None and self.file_left:
                        self._delete_file()
                    self._saved = saved
                    done, self._saving = self._saving, None
        if self.backend is not keyring and saved:
            self._drop(keyring)
        done.set_result(saved)

    def _save_failed(self, e: Exception) -> bool:
        """The backend refused: from now on the file is used, if there is one (called with the lock)."""
        if getattr(self.backend, "strict", False):
            # MULTICHAT_SECRETS=keyring: never a file – the change lives in memory until the app closes
            log.error("Secrets: saving %s in the %s failed (%s) – not saved (keyring-only mode)",
                      self.key, self.backend.name, e)
            return False
        if not self.files or self.files is self.backend:
            raise e
        # e.g. the wallet was closed: keep the data instead of losing the login
        log.error("Secrets: saving %s in the %s failed (%s) – using the file", self.key, self.backend.name, e)
        self.backend = self.files
        self.files.save(self.key, self.data)
        return True

    def _drop(self, keyring) -> None:
        """The file has everything and wins at the next start (_migrate_files) – old tokens needn't stay."""
        try:
            keyring.delete(self.key)
        except Exception:  # noqa: BLE001, S110
            pass


TokenStore = SecretStore  # name used by the accounts

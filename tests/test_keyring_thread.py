# SPDX-License-Identifier: GPL-3.0-or-later
"""A keyring that is locked while the app runs: nothing waits for it, nothing gets lost. Only fake keyrings."""
import asyncio
import itertools
import json
import threading
import time

import pytest
from test_moderation_context import app, wait_for  # noqa: F401 – shared fixture

from multichat.accounts import SecretStore, store
from multichat.accounts.store import FileBackend, KeyringBackend
from multichat.core.config import clean_groups, load_config
from multichat.ui import main_window


class Wallet:
    """lock(): every access waits for unlock(), like Secret Service while its unlock dialog is open."""

    priority = 5

    def __init__(self):
        self.items, self.threads, self.saves = {}, set(), []
        self.open, self.waiting, self.refuses = threading.Event(), threading.Event(), False
        self.open.set()

    def lock(self):
        self.waiting.clear()
        self.open.clear()

    def _access(self):
        self.threads.add(threading.current_thread().name)
        self.waiting.set()
        assert self.open.wait(30)
        if self.refuses:
            raise RuntimeError("dismissed")

    def get_password(self, _service, key):
        self._access()
        return self.items.get(key)

    def set_password(self, _service, key, value):
        self._access()
        self.items[key] = value
        self.saves.append((key, json.loads(value)))

    def delete_password(self, _service, key):
        self._access()
        del self.items[key]


@pytest.fixture
def wallet():
    w = Wallet()
    yield w
    w.open.set()


@pytest.fixture
def start(app, monkeypatch, tmp_path, wallet):
    """start(mode) opens a window that keeps its logins in the fake keyring."""
    monkeypatch.setattr(main_window, "CONF_DIR", tmp_path)
    monkeypatch.setattr(main_window, "load_mpv", lambda: None)
    monkeypatch.setattr(main_window, "CLOSE_WAIT", 0.5, raising=False)
    monkeypatch.setattr(store, "system_keyring", lambda: wallet)
    windows = []

    def _start(mode="auto"):
        monkeypatch.setenv("MULTICHAT_SECRETS", mode)
        config = load_config()
        config.update(groups=clean_groups(None, {}), active_group=0, side_by_side=False, extra_emotes=False, check_updates=False)
        config["video"]["enabled"] = config["overlay"]["enabled"] = False
        w = main_window.MainWindow(config)
        w._eventsub.cancel()
        windows.append(w)
        return w

    yield _start
    wallet.open.set()
    for w in windows:
        w.close()


def _wait(predicate):
    end = time.monotonic() + 5
    while not predicate() and time.monotonic() < end:
        time.sleep(0.01)
    assert predicate()


def _in_keyring(wallet, platform, token):
    entry = json.loads(wallet.items.get("tokens", "{}")).get(platform) or {}
    return entry.get("refresh_token") == token


def _log_in(w, wallet, platform="kick", expires_at=9e12):
    acc = w.accounts[platform]
    acc.store.replace(platform, {"access_token": "OLD", "refresh_token": "RT", "expires_at": expires_at,
                                 "user_id": "1", "user_name": "Me"})
    _wait(lambda: _in_keyring(wallet, platform, "RT"))
    w.refresh_accounts()
    return acc


def _new_tokens(n=2):
    return {"access_token": f"AT{n}", "refresh_token": f"RT{n}", "expires_at": 9e12}


def test_changes_do_not_wait_and_arrive_in_order(tmp_path, wallet):
    s = SecretStore("tokens", KeyringBackend(wallet), FileBackend(tmp_path), store.KeyringThread())
    wallet.threads.clear()
    wallet.lock()
    begin = time.monotonic()
    s.replace("kick", _new_tokens(0))
    assert wallet.waiting.wait(5)
    for n in range(1, 50):
        s.update("kick", **_new_tokens(n))
        assert s.get("kick")["refresh_token"] == f"RT{n}"
    s.replace("twitch", {"access_token": "T"})
    s.delete("twitch")
    assert time.monotonic() - begin < 2 and not s.saved().done()
    wallet.open.set()
    assert s.saved().result(5) is True
    numbers = [int(data["kick"]["refresh_token"][2:]) for _key, data in wallet.saves]
    assert numbers == sorted(numbers) and numbers[-1] == 49
    assert wallet.saves[-1][1] == {"kick": _new_tokens(49)}
    assert wallet.threads == {"keyring"} and not list(tmp_path.iterdir())


def test_a_refused_change_goes_into_the_file_with_all_later_ones(tmp_path, wallet):
    s = SecretStore("tokens", KeyringBackend(wallet), FileBackend(tmp_path), store.KeyringThread())
    s.replace("kick", _new_tokens(1))
    s.saved().result(5)
    wallet.lock()
    wallet.refuses = True
    s.update("kick", **_new_tokens(2))
    assert wallet.waiting.wait(5)
    s.update("kick", **_new_tokens(3))
    wallet.open.set()
    assert s.saved().result(5) is True and s.backend_name == "file"
    s.update("youtube", access_token="Y")  # written directly from now on
    assert json.loads((tmp_path / "tokens.json").read_text()) == {"kick": _new_tokens(3), "youtube": {"access_token": "Y"}}
    wallet.refuses = False
    again = SecretStore("tokens", KeyringBackend(wallet), FileBackend(tmp_path))
    assert again.get("kick") == _new_tokens(3) and not list(tmp_path.iterdir())


def test_a_locked_keyring_stops_neither_window_nor_chats(start, wallet, app, monkeypatch):
    w = start()
    acc = _log_in(w, wallet)

    async def answer(_data):
        return _new_tokens()

    monkeypatch.setattr(acc, "_token_request", answer)
    beats, gaps = [], []

    async def heart():
        while True:
            beats.append(time.monotonic())
            await asyncio.sleep(0.02)

    w.run(heart(), quiet=True)
    wallet.lock()
    renewal = w.run(acc._refresh("OLD"), quiet=True)
    renewal.result(5)
    assert wallet.waiting.wait(5)
    begin = time.monotonic()
    while time.monotonic() - begin < 0.6:
        asked = time.monotonic()
        assert acc.logged_in and acc.tokens["refresh_token"] == "RT2"
        app.processEvents()
        gaps.append(time.monotonic() - asked)
        time.sleep(0.01)
    assert max(gaps) < 0.4 and max(b - a for a, b in itertools.pairwise(beats)) < 0.4
    w.logout("kick")
    assert not acc.logged_in and "Logged out" not in w.statusBar().currentMessage()  # not saved yet
    wallet.open.set()
    wait_for(app, lambda: "Logged out of Kick" in w.statusBar().currentMessage())
    assert json.loads(wallet.items["tokens"]) == {}
    assert wallet.threads == {"keyring"}  # from the start on


def test_a_logout_the_keyring_refuses_is_told(start, wallet, app):
    w = start("keyring")
    _log_in(w, wallet)
    wallet.refuses = True
    w.logout("kick")
    wait_for(app, lambda: "could not save the logout" in w.statusBar().currentMessage())


def test_closing_with_a_locked_keyring_keeps_the_swapped_refresh_token(start, wallet, tmp_path):
    w = start()
    acc = _log_in(w, wallet)
    _log_in(w, wallet, "twitch")
    wallet.lock()
    begin = time.monotonic()
    acc.store.update("kick", **_new_tokens())
    assert wallet.waiting.wait(5)
    acc.store.delete("twitch")
    w.close()
    assert time.monotonic() - begin < 5
    assert json.loads((tmp_path / "tokens.json").read_text())["kick"]["refresh_token"] == "RT2"
    # the process ends here; the keyring still has the old state at the next start
    wallet.items["tokens"] = json.dumps({"kick": {"refresh_token": "RT", "access_token": "OLD"}, "twitch": {"access_token": "T"}})
    fresh = Wallet()
    fresh.items = dict(wallet.items)
    s = SecretStore("tokens", KeyringBackend(fresh), FileBackend(tmp_path))
    assert s.get("kick")["refresh_token"] == "RT2" and s.get("twitch") == {}


def test_a_keyring_that_answers_after_all_leaves_no_file(tmp_path, wallet):
    s = SecretStore("tokens", KeyringBackend(wallet), FileBackend(tmp_path), store.KeyringThread())
    wallet.lock()
    s.replace("kick", _new_tokens())
    s.close(0.1)
    assert (tmp_path / "tokens.json").exists()
    wallet.open.set()
    assert s.saved().result(5) and not list(tmp_path.iterdir())
    assert json.loads(wallet.items["tokens"]) == {"kick": _new_tokens()}


@pytest.mark.parametrize("ended_by", ["cancelled request", "closing window"])
def test_a_renewal_under_way_is_finished_and_stored(start, wallet, monkeypatch, ended_by):
    """The platform has swapped the refresh token when its answer is still on the way."""
    monkeypatch.setattr(main_window, "CLOSE_WAIT", 5, raising=False)
    w = start()
    acc = _log_in(w, wallet, expires_at=0)
    entered = threading.Event()

    async def answer(_data):
        entered.set()
        await asyncio.sleep(0.4)
        return _new_tokens()

    monkeypatch.setattr(acc, "_token_request", answer)
    request = w.run(acc.request("GET", "http://127.0.0.1:9"), quiet=True)
    assert entered.wait(5)
    if ended_by == "closing window":
        w.close()
    else:
        request.cancel()  # e.g. the live check's time limit
    _wait(lambda: _in_keyring(wallet, "kick", "RT2"))

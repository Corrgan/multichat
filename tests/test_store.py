# SPDX-License-Identifier: GPL-3.0-or-later
"""Secret storage: keyring, migration from the old files, fallback."""
import json
import os

import pytest

from multichat.accounts.store import FileBackend, KeyringBackend, SecretStore, choose_backend


class FakeKeyring:
    def __init__(self, fail_writes=False):
        self.items, self.fail_writes = {}, fail_writes

    def get_password(self, service, key):
        return self.items.get((service, key))

    def set_password(self, service, key, value):
        if self.fail_writes:
            raise RuntimeError("wallet closed")
        self.items[(service, key)] = value

    def delete_password(self, service, key):
        self.items.pop((service, key))


def test_file_backend_roundtrip(tmp_path):
    s = SecretStore("tokens", FileBackend(tmp_path))
    s.update("twitch", access_token="x")
    path = tmp_path / "tokens.json"
    assert json.loads(path.read_text()) == {"twitch": {"access_token": "x"}}
    assert SecretStore("tokens", FileBackend(tmp_path)).get("twitch") == {"access_token": "x"}


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits require a POSIX filesystem")
def test_file_backend_is_private(tmp_path):
    s = SecretStore("tokens", FileBackend(tmp_path))
    s.update("twitch", access_token="x")
    assert (tmp_path / "tokens.json").stat().st_mode & 0o777 == 0o600


def test_migrates_file_into_keyring(tmp_path):
    files = FileBackend(tmp_path)
    files.save("apps", {"kick": {"client_id": "cid", "client_secret": "sec"}})
    kr = FakeKeyring()
    s = SecretStore("apps", KeyringBackend(kr), files)
    assert s.get("kick")["client_secret"] == "sec"
    assert not (tmp_path / "apps.json").exists()
    assert json.loads(kr.items[("multichat", "apps")])["kick"]["client_id"] == "cid"
    s.delete("kick")
    assert json.loads(kr.items[("multichat", "apps")]) == {}


def test_falls_back_to_file_when_keyring_fails(tmp_path):
    files = FileBackend(tmp_path)
    s = SecretStore("tokens", KeyringBackend(FakeKeyring(fail_writes=True)), files)
    s.update("youtube", access_token="y")  # must not lose the login
    assert json.loads((tmp_path / "tokens.json").read_text())["youtube"]["access_token"] == "y"
    assert s.backend_name == "file"


def test_private_file_replaces_stale_temporary_file_and_complete_json(tmp_path):
    from multichat.core.config import write_private

    target = tmp_path / "tokens.json"
    stale = tmp_path / ".tokens.json.tmp"
    stale.write_text("interrupted earlier write")
    write_private(target, {"token": "first"})
    assert json.loads(target.read_text()) == {"token": "first"}
    assert not stale.exists()
    write_private(target, {"token": "second", "user": "chatter"})
    assert json.loads(target.read_text()) == {"token": "second", "user": "chatter"}
    assert not stale.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions and O_NOFOLLOW require a POSIX filesystem")
def test_private_file_stays_private_and_never_follows_a_symlink(tmp_path):
    """A left-over temp file with wide permissions, or a symlink at its name, must not end
    up as (or redirect) the settings/token file."""
    from multichat.core.config import write_private

    target = tmp_path / "tokens.json"
    stale = tmp_path / ".tokens.json.tmp"
    stale.write_text("old")
    stale.chmod(0o644)
    write_private(target, {"a": 1})
    assert target.stat().st_mode & 0o777 == 0o600 and json.loads(target.read_text()) == {"a": 1}

    victim = tmp_path / "victim.txt"
    victim.write_text("untouched")
    os.symlink(victim, stale)
    with pytest.raises(OSError):
        write_private(target, {"a": 2})
    assert victim.read_text() == "untouched" and json.loads(target.read_text()) == {"a": 1}


@pytest.mark.parametrize("stored", ["[1, 2]", '"text"', "42"])
def test_valid_json_that_is_no_dict_starts_empty(tmp_path, stored):
    # A damaged store can still hold valid JSON – the app must start logged out, not crash on .get()
    (tmp_path / "tokens.json").write_text(stored)
    s = SecretStore("tokens", FileBackend(tmp_path))
    assert s.get("twitch") == {}
    assert s.update("twitch", access_token="x")
    assert s.get("twitch") == {"access_token": "x"}


def _login(token, expires_at=1000):
    return {"access_token": token, "refresh_token": "R" + token, "expires_at": expires_at}


class AwayKeyring(FakeKeyring):
    """A keyring that is locked for a while: neither readable nor writable."""

    away = False

    def _check(self):
        if self.away:
            raise RuntimeError("wallet locked")

    def get_password(self, service, key):
        self._check()
        return super().get_password(service, key)

    def set_password(self, service, key, value):
        self._check()
        super().set_password(service, key, value)

    def delete_password(self, service, key):
        self._check()
        super().delete_password(service, key)

    def tokens(self):
        return json.loads(self.items[("multichat", "tokens")])


@pytest.mark.parametrize("found_out", ["at the start", "when reading"])
def test_logins_in_the_keyring_survive_a_start_without_it(tmp_path, found_out):
    files, kr = FileBackend(tmp_path), AwayKeyring()
    s = SecretStore("tokens", KeyringBackend(kr), files)
    for p in ("twitch", "kick"):
        s.replace(p, _login(p))
    kr.away = True
    # choose_backend() takes the file at once, or the keyring locks right after its check
    s = SecretStore("tokens", files if found_out == "at the start" else KeyringBackend(kr), files)
    assert s.all() == {} and s.replace("youtube", _login("youtube")) and s.replace("kick", _login("kick2"))
    assert s.backend_name == "file"
    kr.away = False
    s = SecretStore("tokens", KeyringBackend(kr), files)
    assert s.all() == {"twitch": _login("twitch"), "kick": _login("kick2"), "youtube": _login("youtube")}
    assert kr.tokens() == s.all() and not files.path("tokens").exists()


def test_a_logout_without_the_keyring_stays_a_logout(tmp_path):
    files, kr = FileBackend(tmp_path), AwayKeyring()
    s = SecretStore("tokens", KeyringBackend(kr), files)
    for p in ("twitch", "kick"):
        s.replace(p, _login(p))
    kr.away = True
    s.delete("twitch")
    s.delete("kick")
    s.replace("kick", _login("kick2"))
    assert s.all() == {"kick": _login("kick2")}
    assert SecretStore("tokens", files, files).all() == s.all()  # another start without the keyring
    kr.away = False
    s = SecretStore("tokens", KeyringBackend(kr), files)
    assert s.all() == kr.tokens() == {"kick": _login("kick2")}


def test_an_old_file_does_not_replace_a_newer_login(tmp_path):
    """E.g. from a backup of the settings folder, or a file that could not be deleted."""
    files, kr = FileBackend(tmp_path), FakeKeyring()
    day = 86400
    SecretStore("tokens", KeyringBackend(kr), files).replace("twitch", _login("new", 100 * day))
    files.save("tokens", {"twitch": _login("old", 90 * day), "kick": _login("kick", 90 * day)})
    s = SecretStore("tokens", KeyringBackend(kr), files)
    assert s.get("twitch")["access_token"] == "new" and s.get("kick")["access_token"] == "kick"


def test_app_data_not_shown_without_the_keyring_is_not_emptied(tmp_path):
    """The dialog for the developer apps returns empty fields for apps it could not show."""
    files, kr = FileBackend(tmp_path), FakeKeyring()
    twitch, empty = {"client_id": "T", "client_secret": "S"}, {"client_id": "", "client_secret": ""}
    SecretStore("apps", KeyringBackend(kr), files).replace("twitch", twitch)
    s = SecretStore("apps", files, files)  # started without the keyring
    s.replace_all({"twitch": empty, "kick": {"client_id": "K", "client_secret": "S"}, "youtube": empty})
    s = SecretStore("apps", KeyringBackend(kr), files)
    assert s.get("twitch") == twitch and s.get("kick")["client_id"] == "K"
    s.replace_all({"twitch": empty})  # shown and emptied: deleted
    assert SecretStore("apps", KeyringBackend(kr), files).all() == {}


def test_keyring_only_mode_never_overwrites_what_it_could_not_read(tmp_path):
    files, kr = FileBackend(tmp_path), AwayKeyring()

    def start():
        backend = KeyringBackend(kr)
        backend.strict = True
        return SecretStore("tokens", backend, files)

    start().replace("twitch", _login("twitch"))
    kr.away = True
    s = start()
    assert not s.replace("youtube", _login("youtube"))  # not saved, and said so
    kr.away = False
    assert s.replace("kick", _login("kick"))
    assert set(start().all()) == {"twitch", "youtube", "kick"} and not list(tmp_path.iterdir())


def _installed(monkeypatch, kr, mode="auto"):
    """What the keyring library would pick on this system – never the real one."""
    import keyring

    monkeypatch.setenv("MULTICHAT_SECRETS", mode)
    monkeypatch.setattr(keyring, "get_keyring", lambda: kr)


class Installed(FakeKeyring):
    priority = 5


class LockedShut(Installed):
    def get_password(self, service, key):
        raise RuntimeError("the unlock dialog was dismissed")


def _unusable(kind):
    from keyring.backends import fail

    if kind == "none installed":
        return fail.Keyring()
    if kind == "locked":
        return LockedShut()
    kr = Installed()
    if kind == "no priority":
        kr.priority = 0
    else:
        kr.backends = []  # a chain without a member
    return kr


@pytest.mark.parametrize("mode", ["auto", "keyring"])
def test_a_working_keyring_is_chosen(tmp_path, monkeypatch, mode):
    kr = Installed()
    _installed(monkeypatch, kr, mode)
    backend, files = choose_backend(tmp_path)
    s = SecretStore("tokens", backend, files)
    s.replace("twitch", _login("secret"))
    assert json.loads(kr.items[("multichat", "tokens")]) == {"twitch": _login("secret")}
    assert not list(tmp_path.iterdir()) and backend.strict is (mode == "keyring")


@pytest.mark.parametrize("kind", ["none installed", "locked", "no priority", "empty chain"])
def test_without_a_usable_keyring_the_file_is_chosen(tmp_path, monkeypatch, kind):
    FileBackend(tmp_path).save("tokens", {"twitch": _login("kept")})
    kr = _unusable(kind)
    _installed(monkeypatch, kr)
    backend, files = choose_backend(tmp_path)
    s = SecretStore("tokens", backend, files)
    assert s.backend_name == "file" and s.get("twitch") == _login("kept")  # still logged in
    s.replace("kick", _login("kick"))
    assert set(json.loads(files.path("tokens").read_text())) == {"twitch", "kick"}
    assert not getattr(kr, "items", None)  # nothing went into the unusable keyring


def test_the_file_setting_never_asks_the_keyring(tmp_path, monkeypatch):
    import keyring

    monkeypatch.setenv("MULTICHAT_SECRETS", "file")
    monkeypatch.setattr(keyring, "get_keyring", lambda: pytest.fail("the keyring was asked"))
    backend, files = choose_backend(tmp_path)
    assert backend is files


class Forgetful(FakeKeyring):
    """Takes entries without an error and keeps nothing."""

    def set_password(self, service, key, value):
        pass


@pytest.mark.parametrize("kr", [FakeKeyring(fail_writes=True), Forgetful()], ids=["refuses", "keeps nothing"])
def test_a_move_into_the_keyring_that_fails_keeps_the_file(tmp_path, kr):
    files = FileBackend(tmp_path)
    files.save("tokens", {"twitch": _login("only copy")})
    s = SecretStore("tokens", KeyringBackend(kr), files)
    assert s.get("twitch") == _login("only copy") and s.backend_name == "file"
    assert json.loads(files.path("tokens").read_text()) == {"twitch": _login("only copy")}

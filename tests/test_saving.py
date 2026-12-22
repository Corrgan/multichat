# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings and moderation notes are written in a thread: nothing waits for the disk, nothing is lost."""
import errno
import json
import os
import threading

import pytest
from test_gui import app, window  # reusable offline application fixtures  # noqa: F401

from multichat.chat.models import ChatMessage
from multichat.core import config
from multichat.ui.moderation import ModNotes, store

BOB = ChatMessage("kick", "c", "Bob", "hi", user_id="7")


@pytest.fixture
def slow_disk(monkeypatch):
    """Writing hangs at the end until the returned event is set; .reached: it got there."""
    go, fsync = threading.Event(), os.fsync
    go.reached, in_window = threading.Event(), []

    def wait(fd):
        go.reached.set()
        if threading.current_thread() is threading.main_thread():
            in_window.append(fd)
        else:
            go.wait(20)
        fsync(fd)

    monkeypatch.setattr(config.os, "fsync", wait)
    yield go
    go.set()
    assert not in_window, "the window waited for the disk"


def _read(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_newest_state_wins_and_the_order_stays():
    saver, go, done = config.SaveThread(), threading.Event(), []
    saver.save("first", lambda: (go.wait(20), done.append("first")))
    for name in ("a1", "b1", "a2", "b2", "c1"):
        saver.save(name[0], lambda name=name: done.append(name))
    go.set()
    saver.wait()
    assert done == ["first", "a2", "b2", "c1"]
    saver.save("a", lambda: done.append("a3"))
    saver.close()
    assert done[-1] == "a3"
    saver.save("a", lambda: done.append(threading.current_thread() is threading.main_thread()))
    assert done[-1] is True  # after closing: written directly, not dropped


def test_file_is_the_same_as_before(tmp_path):
    """Written in pieces with pauses – but the same text, private, and never half of it."""
    data = {f"twitch:{i}": {"name": f"Nutzer{i} ü", "note": "", "actions": [{"t": i, "a": "x"}] * 3} for i in range(400)}
    path = tmp_path / "n.json"
    old = os.umask(0)
    try:
        saver = config.SaveThread()
        saver.save("n", lambda: config.write_private(path, data))
        saver.close()
    finally:
        os.umask(old)
    assert path.read_text(encoding="utf-8") == json.dumps(data, indent=2, ensure_ascii=False)
    assert [p.name for p in tmp_path.iterdir()] == ["n.json"]
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_window_goes_on_while_notes_and_settings_are_written(window, slow_disk):
    w, notes = window, window.mod.notes
    notes.data.clear()
    notes.set_note(BOB, "one")
    notes.save()  # returns although the disk hangs
    assert slow_disk.reached.wait(20)
    notes.set_note(BOB, "two")  # changed while the first state is being written
    notes.add_action(BOB, "timeout")
    notes.save()
    w.config["quiet_rate"] = 50
    w.save_config()
    w.config["quiet_rate"] = 60
    w.save_config()
    w.config["quiet_rate"] = 70  # not saved yet
    slow_disk.set()
    w.saver.wait()
    entry = _read(notes.path)["kick:7"]
    assert entry["note"] == "two" and [a["a"] for a in entry["actions"]] == ["timeout"]
    assert _read(config.CONFIG)["quiet_rate"] == 60


def test_a_state_being_written_doesnt_change_any_more(tmp_path, monkeypatch):
    written = []
    saver, go = config.SaveThread(), threading.Event()
    monkeypatch.setattr(store, "write_private", lambda _path, data: (go.wait(20), written.append(json.dumps(data))))
    notes = ModNotes(tmp_path / "n.json", saver)
    notes.set_note(BOB, "one")
    notes.save()
    notes.set_note(BOB, "two")
    notes.add_action(BOB, "ban")
    go.set()
    saver.close()
    assert len(written) == 1 and json.loads(written[0])["kick:7"] == {"note": "one", "actions": [], "name": "Bob"}


def test_closing_waits_until_everything_is_written(window, slow_disk):
    window.mod.notes.set_note(BOB, "last words")
    window.config["quiet_rate"] = 88
    threading.Thread(target=lambda: (slow_disk.reached.wait(20), slow_disk.set()), daemon=True).start()
    window.close()
    assert _read(window.mod.notes.path)["kick:7"]["note"] == "last words"
    assert _read(config.CONFIG)["quiet_rate"] == 88
    assert not any(t.name.startswith("save") for t in threading.enumerate())


def test_notes_that_could_not_be_written_are_written_when_closing(window, monkeypatch, caplog):
    notes, full, write = window.mod.notes, [True], store.write_private

    def disk(path, data):
        if full:
            full.pop()
            raise OSError(errno.ENOSPC, "No space left on device")
        write(path, data)

    monkeypatch.setattr(store, "write_private", disk)
    notes.set_note(BOB, "kept")
    notes.save()
    window.saver.wait()
    assert "No space left on device" in caplog.text  # said, not swallowed
    window.close()
    assert _read(notes.path)["kick:7"]["note"] == "kept"

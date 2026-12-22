# SPDX-License-Identifier: GPL-3.0-or-later
"""Local chat log: off by default, one private file per channel and day, old files deleted."""
import json
import os
import stat
import threading
import time

from multichat.chat.chat_log import ChatLog
from multichat.chat.models import ChatMessage


def test_writes_private_jsonl_per_channel_and_day(tmp_path):
    log = ChatLog(tmp_path / "chatlog", keep_days=30)
    m = ChatMessage("twitch", "Some/Chan", "Viewer", "hello", user_id="7", msg_id="a", badges=("vip",))
    log.write(m)  # off: nothing
    assert not (tmp_path / "chatlog").exists()
    log.set_enabled(True)
    log.write(m)
    log.write(ChatMessage("twitch", "Some/Chan", "Raider", "", event="raid", event_value=12))
    log.flush()
    files = list((tmp_path / "chatlog").iterdir())
    assert len(files) == 1 and files[0].name.endswith("_twitch_some_chan.jsonl")  # no path from the channel name
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    lines = [json.loads(x) for x in files[0].read_text().splitlines()]
    assert lines[0]["text"] == "hello" and lines[0]["roles"] == ["vip"]
    assert lines[1]["event"] == "raid" and lines[1]["event_value"] == 12
    log.close()


def test_old_days_are_deleted(tmp_path):
    folder = tmp_path / "chatlog"
    folder.mkdir()
    (folder / "2020-01-01_twitch_x.jsonl").write_text("{}\n")
    today = time.strftime("%Y-%m-%d")
    (folder / f"{today}_kick_y.jsonl").write_text("{}\n")
    log = ChatLog(folder, keep_days=30)
    assert log.prune() == 1
    assert [p.name for p in folder.iterdir()] == [f"{today}_kick_y.jsonl"]


def test_never_writes_through_a_symlink(tmp_path):
    folder = tmp_path / "chatlog"
    folder.mkdir()
    target = tmp_path / "elsewhere"
    target.write_text("")
    m = ChatMessage("kick", "chan", "U", "x")
    day = time.strftime("%Y-%m-%d", time.localtime(m.timestamp))
    os.symlink(target, folder / f"{day}_kick_chan.jsonl")
    log = ChatLog(folder)
    log.set_enabled(True)
    log.write(m)
    log.flush()
    assert target.read_text() == ""  # refused (O_NOFOLLOW), logging switched off
    log.close()


def test_switching_on_deletes_old_days_beside_the_window(tmp_path, monkeypatch):
    folder, threads = tmp_path / "chatlog", []
    folder.mkdir()
    (folder / "2020-01-01_twitch_x.jsonl").write_text("{}\n")
    prune = ChatLog.prune
    monkeypatch.setattr(ChatLog, "prune", lambda self: (threads.append(threading.current_thread()), prune(self)))
    log = ChatLog(folder)
    log.set_enabled(True)
    log.write(ChatMessage("kick", "chan", "U", "written meanwhile"))
    log.flush()
    for t in threading.enumerate():
        if t.name == "chatlog-prune":
            t.join(20)
    assert threads and threads[0] is not threading.main_thread()
    assert [p.name.endswith("_kick_chan.jsonl") for p in folder.iterdir()] == [True]
    log.close()

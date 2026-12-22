# SPDX-License-Identifier: GPL-3.0-or-later
"""What the window shows is what is really going on: pause, quiet mode, channel status,
emote service outages, the chat log, mentions/translation details, first chatters."""
import asyncio
import json

from test_gui import app, window  # noqa: F401 – offline fixtures

from multichat.chat.models import ChatMessage, Deletion


def _msg(channel, user, text="hi", **kw):
    return ChatMessage("twitch", channel, user, text, source=f"twitch:{channel}", **kw)


def test_pause_applies_to_new_and_reused_groups(window):
    w = window
    w.pause_action.setChecked(True)
    new = w.add_group()
    assert new.view.paused and not new.view.follow  # a new group during the pause stands still too
    w.close_group(new)
    w.pause_action.setChecked(False)  # the closed group is not among the open ones
    reused = w.add_group()
    assert reused is new and not reused.view.paused and reused.view.follow
    reused.rows["twitch"].edit.setText("chan")
    w.add_message(_msg("chan", "Alice", "after the pause"))
    w._flush_messages()
    assert "after the pause" in reused.view.toPlainText()


def test_quiet_mode_lines_stay_hidden_in_a_rebuild(window):
    w = window
    panel = w.panels[0]
    panel.rows["twitch"].edit.setText("chan")
    panel.quiet.enabled, panel.quiet.on_rate = True, 3
    for i in range(30):
        w.add_message(_msg("chan", f"user{i}", f"spam{i}"))
    w.add_message(_msg("chan", "Mod", "keep me", badges=("moderator",)))
    w._flush_messages()
    assert panel.quiet.active
    assert "spam" not in panel.view.toPlainText() and "keep me" in panel.view.toPlainText()
    w.filters["kick"].setChecked(False)  # any full re-render
    w._render_now()
    assert "spam" not in panel.view.toPlainText() and "keep me" in panel.view.toPlainText()
    panel.quiet.enabled = False  # switched off: everything is shown again, as before
    w.render_all()
    w._render_now()
    assert "spam7" in panel.view.toPlainText()
    w.filters["kick"].setChecked(True)  # saved settings are shared between tests


def test_reused_group_takes_the_current_quiet_rate(window):
    w = window
    closed = w.add_group()
    w.close_group(closed)
    w.config["quiet_rate"] = 40
    reused = w.add_group()
    assert reused is closed and reused.quiet.on_rate == 40
    w.config["quiet_rate"] = 15


def test_channel_status_follows_the_real_connection(window):
    w = window
    row = w.panels[0].rows["twitch"]
    row.edit.setText("somechan")
    w.toggle_row(row)
    w.set_status("twitch:somechan", "connected (somechan)")
    second = w.add_group()
    second.rows["twitch"].edit.setText("somechan")
    other = second.rows["twitch"]
    assert other.status.full == "connected (somechan)"  # same connection, same status
    assert "connected (somechan)" in other.status.toolTip()
    row.edit.setText("somechanx")
    assert row.status.full == "–"  # nothing is connected under this name
    second.rows["twitch"].edit.setText("")
    row.edit.setText("somechan")  # the change stopped the chat: still not connected
    assert "twitch:somechan" not in w.readers and row.status.full == "–"


def test_invalid_channel_note_survives_edits_elsewhere(window):
    w = window
    row = w.panels[0].rows["twitch"]
    row.edit.setText("not valid!")
    w.toggle_row(row)
    note = row.status.full
    assert note != "–"
    w.panels[0].rows["kick"].edit.setText("abc")
    assert row.status.full == note

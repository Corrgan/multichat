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

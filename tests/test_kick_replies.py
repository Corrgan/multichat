# SPDX-License-Identifier: GPL-3.0-or-later
"""A Kick reply is a normal chat message with a label, not one of the platform's notices."""
import re
import time

from test_gui import app, window  # noqa: F401 – fixtures

from multichat.chat.first_chatters import FirstChatters
from multichat.platforms.kick import chat as kick


def say(w, user, text, to=None, badges=()):
    data = {"id": f"{user}-{text}", "content": text, "type": "reply" if to else "message",
            "sender": {"id": user, "username": user, "identity": {"badges": [{"type": b} for b in badges]}},
            "metadata": {"original_sender": {"username": to}} if to else {}}
    kick._handle_event("App\\Events\\ChatMessageEvent", data, "chan", w.add_message, None)


def test_a_reply_counts_as_the_first_message(window):
    window.first_chatters = FirstChatters(warm_up=0)
    say(window, "bob", "hi amy", to="amy")
    say(window, "bob", "later")
    window._flush_messages()
    assert [(m.text, m.first_chat, m.event_text) for m in window.messages.values()] == [
        ("hi amy", True, "First message in this session · Replying to amy"), ("later", False, "")]


def test_replies_do_not_pass_the_quiet_mode(window):
    window.view.own = {"kick": (re.compile("nobody"), "77", "me")}
    quiet = window.panels[0].quiet
    quiet.enabled = quiet.active = True
    quiet._since = time.monotonic()
    say(window, "bob", "plain")
    say(window, "bob", "to amy", to="amy")
    say(window, "bob", "to you", to="Me")  # an answer to you names you
    say(window, "mod", "mod to amy", to="amy", badges=("moderator",))
    window._flush_messages()
    text = window.view.toPlainText()
    assert "bob: to you" in text and "mod: mod to amy" in text
    assert "bob: plain" not in text and "bob: to amy" not in text and quiet.hidden == 2

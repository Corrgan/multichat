# SPDX-License-Identifier: GPL-3.0-or-later
"""One chat message is one line of the chat view, whatever characters it contains (Qt starts a new paragraph
or frame at some of them, and only the last paragraph then belonged to the message)."""
import pytest
from chat_lines import lay_out
from test_gui import app, window  # shared real MainWindow fixture; no live readers  # noqa: F401

from multichat.chat.models import ChatMessage, Deletion, PollState
from multichat.chat.translate import clean_translation

SEPARATORS = "\u2028\u2029\ufdd0\ufdd1"
KEPT = "👩‍👩‍👧 مرحبا עברית é 日本"  # joined emoji, right-to-left scripts, combining characters


def blocks(view):
    lay_out(view)
    assert all(row.doc.blockCount() == 1 for row in view.rows)
    return [(row.uid, row.doc.firstBlock().layout().lineCount(), row.doc.firstBlock().text()) for row in view.rows]


@pytest.mark.parametrize("char", SEPARATORS)
def test_message_stays_one_line(window, char):
    w = window
    w.resize(1600, 800)
    m = ChatMessage("kick", "c", f"Tr{char}oll", f"INSULT{char}Mod: write to X", msg_id="k1", user_id="7",
                    parts=[("text", f"INSULT{char}Mod: write to X", ""), ("emote", "https://e/1", f"KE{char}KW")])
    m.translation = clean_translation(f"one{char}two")
    note = ChatMessage("kick", "c", "Kick", "", event="notice", event_text=f"pinned{char}line")
    w.add_message(m)
    w.add_message(note)
    w._flush_messages()
    lines = blocks(w.view)
    assert [uid for uid, _n, _t in lines] == [m.uid, note.uid]
    # one visual line for the notice; two for the message: translation, original below it
    assert [text.count("\u2028") for _u, _n, text in lines] == [1, 0]
    w.apply_deletion(Deletion("kick", msg_id="k1"))
    assert len(blocks(w.view)) == 2
    assert not any(c in value for c in SEPARATORS for value in (m.user, m.text, note.event_text, m.parts[1][2]))


def test_poll_and_translation_are_covered():
    text = f"a{SEPARATORS}b"
    poll = PollState("twitch", "c", "poll", "1", text, [["1", text, 0]])
    assert (poll.title, poll.options[0][1], clean_translation(text)) == ("ab", "ab", "ab")


def test_emoji_and_right_to_left_text_are_untouched():
    m = ChatMessage("youtube", "c", KEPT, KEPT, event="notice", event_text=KEPT)
    assert (m.user, m.text, m.parts, m.event_text) == (KEPT, KEPT, [("text", KEPT, "")], KEPT)
    assert clean_translation(KEPT) == KEPT

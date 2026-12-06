# SPDX-License-Identifier: GPL-3.0-or-later
"""First message of a Kick/YouTube chatter in this session (after the channel's warm-up)."""
from multichat.chat.first_chatters import FirstChatters
from multichat.chat.models import ChatMessage


def test_marks_once_per_chatter_after_warm_up():
    f = FirstChatters(warm_up=600)
    early = ChatMessage("kick", "chan", "Regular", "hi")
    assert not f.is_first(early, now=1000)  # warm-up: everyone would be "new" right after connecting
    late = ChatMessage("kick", "chan", "Newbie", "hello")
    assert f.is_first(late, now=1700)
    assert not f.is_first(ChatMessage("kick", "chan", "newbie", "again"), now=1800)  # same chatter
    assert not f.is_first(ChatMessage("kick", "chan", "Regular", "back"), now=1900)  # seen in the warm-up
    other = ChatMessage("kick", "otherchan", "Newbie", "hi there")
    assert not f.is_first(other, now=1900)  # new channel: its own warm-up

# SPDX-License-Identifier: GPL-3.0-or-later
"""Stream summary after disconnecting a group."""
from multichat.chat.models import ChatMessage
from multichat.chat.session_stats import SessionStats


def test_counts_messages_chatters_and_events():
    s = SessionStats(start=1_000_000.0)
    assert s.empty()
    s.add(ChatMessage("twitch", "c", "A", "hi", user_id="1"))
    s.add(ChatMessage("twitch", "c", "a", "again", user_id="1"))
    s.add(ChatMessage("kick", "c", "B", "yo"))
    s.add(ChatMessage("twitch", "c", "Twitch", "", event="notice", event_text="slow mode"))  # not counted
    s.add(ChatMessage("twitch", "c", "New", "hello", user_id="9", parts=[("text", "hello", "")],
                      event="notice", event_text="First message"))  # a chat line with a note: counted
    s.add(ChatMessage("twitch", "c", "C", "", event="sub", event_value=3))
    s.add(ChatMessage("twitch", "c", "D", "", event="gift", event_value=5))
    s.add(ChatMessage("twitch", "c", "E", "Cheer100", event="bits", event_value=100))
    s.add(ChatMessage("kick", "c", "F", "", event="bits", event_value=50, event_text="Kicks"))
    s.add(ChatMessage("twitch", "c", "G", "", event="raid", event_value=42))
    s.add(ChatMessage("youtube", "v", "H", "", event="superchat", event_text="€5.00"))
    s.see_viewers(120)
    s.see_viewers(80)
    assert (s.messages, s.chatters, s.subs, s.gifted, s.bits, s.kicks) == (5, 4, 1, 5, 100, 50)
    assert (s.raids, s.raiders, s.superchats, s.peak_viewers) == (1, 42, 1, 120)
    text = s.text("Main", end=1_000_000.0 + 2 * 3600 + 5 * 60)
    assert "Main" in text and "Messages: 5 (Kick 1, Twitch 4)" in text and "(2 h 05 min)" in text
    assert "Raids: 1 (42 viewers)" in text and "Most viewers at once: 120" in text
    assert not s.empty()


def test_a_community_gift_is_counted_once():
    """Twitch sends the total and then one notice per recipient."""
    from multichat.chat.twitch_events import twitch_event

    s = SessionStats(start=1_000_000.0)

    def add(**tags):
        event, value, text = twitch_event({k.replace("_", "-"): v for k, v in tags.items()})
        s.add(ChatMessage("twitch", "c", "Gifter", "", event=event, event_value=value, event_text=text))

    add(msg_id="submysterygift", msg_param_mass_gift_count="3")
    for name in ("Ann", "Bob", "Cy"):
        add(msg_id="subgift", msg_param_community_gift_id="77", msg_param_recipient_display_name=name)
    assert s.gifted == 3
    add(msg_id="subgift", msg_param_recipient_display_name="Dee")  # a single gift to one person
    assert s.gifted == 4

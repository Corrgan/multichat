# SPDX-License-Identifier: GPL-3.0-or-later
"""Nothing goes to the wrong place unnoticed: polls of another channel, moderation shortcuts,
clicks on names while the chat moves, the send target and texts that could not be sent."""
from test_gui import app, window  # noqa: F401 – offline fixtures

from multichat.chat.models import ChatMessage, PollState


def _poll(source, pid="p1"):
    platform, channel = source.split(":", 1)
    state = PollState(platform, channel, "poll", pid, "Pizza?", [["0", "yes", 1], ["1", "no", 3]])
    state.source = source
    return state


def _shown_polls(panel):
    assert panel.poll_box.isHidden() == (not panel.poll_box.cards)
    return [key[0] for key in panel.poll_box.cards]


def test_reused_group_shows_no_poll_of_the_old_channel(window):
    w = window
    w.panels[0].rows["twitch"].edit.setText("first")
    old = w.add_group()
    old.rows["twitch"].edit.setText("streamer_a")
    w.add_message(_poll("twitch:streamer_a"))
    w._flush_messages()
    assert _shown_polls(old) == ["twitch:streamer_a"]
    old.poll_box.close_card(("twitch:streamer_a", "poll", "p1"))  # hidden by hand: only in that group
    w.add_message(_poll("twitch:streamer_a", "p2"))
    w._flush_messages()
    w.close_group(old)
    new = w.add_group()
    assert new is old  # the closed group's panel is reused
    assert _shown_polls(new) == []
    new.rows["twitch"].edit.setText("streamer_a")
    w.add_message(_poll("twitch:streamer_a"))
    w._flush_messages()
    assert _shown_polls(new) == ["twitch:streamer_a"]


def test_changed_channel_takes_only_its_own_poll_away(window):
    w = window
    panel = w.panels[0]
    panel.rows["twitch"].edit.setText("streamer_a")
    panel.rows["kick"].edit.setText("streamer_a")
    w.add_message(_poll("twitch:streamer_a"))
    w.add_message(_poll("kick:streamer_a"))
    w._flush_messages()
    assert sorted(_shown_polls(panel)) == ["kick:streamer_a", "twitch:streamer_a"]
    panel.name.setText("renamed")
    panel.rows["twitch"].edit.setText("streamer_b")
    assert _shown_polls(panel) == ["kick:streamer_a"]


def test_shortcuts_only_reach_a_user_of_a_visible_group(window, monkeypatch):
    """Ctrl+Shift+T/D timed out the user selected in another tab, without asking."""
    w = window
    w.accounts["twitch"].store.update("twitch", access_token="x", expires_at=9e12, user_name="Me", user_id="42")
    w.refresh_accounts()
    w.panels[0].rows["twitch"].edit.setText("one")
    second, third = w.add_group(), w.add_group()
    second.rows["twitch"].edit.setText("two")
    third.rows["twitch"].edit.setText("three")
    for channel in ("one", "two", "three"):
        w.mod.state.set("twitch", channel, True)
    victim = ChatMessage("twitch", "one", "Victim", "hi", user_id="7", msg_id="m1", source="twitch:one")
    w.add_message(victim)
    w._flush_messages()
    done = []
    monkeypatch.setattr(w.mod, "moderate", lambda m, action, seconds=0: done.append((m.user, action)))

    def press():
        done.clear()
        w.statusBar().clearMessage()
        w.mod.shortcut_timeout()
        w.mod.shortcut_delete()
        return list(done)

    both = [("Victim", "timeout"), ("Victim", "delete")]
    w.tabs.setCurrentIndex(0)
    w.mod.select(victim)
    assert press() == both
    w.tabs.setCurrentIndex(1)
    assert press() == [] and "Select a user first" in w.statusBar().currentMessage()
    w.tabs.setCurrentIndex(0)
    assert press() == both  # the selection itself stays
    # side by side: every group on screen counts, not only the active one
    third.side = False
    w.side_action.setChecked(True)
    w._side_active = second
    w._active_changed()
    assert w.active_panel() is second and press() == both
    w.panels[0].tick.setChecked(False)
    assert press() == []
    w.side_action.setChecked(False)
    w.tabs.setCurrentIndex(0)
    assert press() == both
    w.close_group(w.panels[0])
    assert press() == []  # the group is gone

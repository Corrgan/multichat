# SPDX-License-Identifier: GPL-3.0-or-later
"""Quiet mode: on during a flood, off once it has been calm for a while, keeps the team's lines."""
from multichat.chat.models import ChatMessage
from multichat.chat.quiet import QuietMode


def test_switches_on_in_a_flood_and_off_when_calm():
    q = QuietMode()
    assert q.feed(0.0, 500) is None and not q.active  # disabled: never on
    q.enabled = True
    t = 100.0
    for i in range(5):
        r = q.feed(t + i, 10)  # 10/s: normal busy chat
    assert not q.active
    for i in range(5):
        r = q.feed(t + 5 + i, 40)  # a raid: 40/s
        if r:
            break
    assert r is True and q.active
    assert q.feed(t + 20, 1) is None and q.active  # stays on for at least 30 s
    assert q.feed(t + 60, 1) is False and not q.active  # calm for 30 s: off
    q.active = True
    q.enabled = False
    assert q.feed(t + 61, 1) is False and not q.active  # switching it off in the menu ends it


def test_keeps_team_supporters_and_alerts():
    keep = QuietMode.keeps
    assert keep(ChatMessage("twitch", "c", "Mod", "hi", badges=("moderator",)))
    assert keep(ChatMessage("youtube", "v", "Member", "hi", badges=("subscriber",)))
    assert keep(ChatMessage("twitch", "c", "Raider", "", event="raid", event_value=300))
    assert not keep(ChatMessage("twitch", "c", "Raider1", "HYPE"))


def test_threshold_is_configurable():
    q = QuietMode(on_rate=100)  # a big channel: its normal 40/s doesn't count as a flood
    q.enabled = True
    assert not any(q.feed(float(i), 40) for i in range(10)) and not q.active
    assert any(q.feed(10.0 + i, 150) for i in range(5)) and q.active


def test_groups_keep_their_quiet_flag():
    from multichat.core.config import clean_groups

    groups = clean_groups([{"name": "Own", "channels": [], "quiet": True}, {"name": "Big", "channels": []}], {})
    assert [g["quiet"] for g in groups] == [True, False]

# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
import random
import time

from multichat.chat.message_log import MessageLog
from multichat.chat.models import ChatMessage, Deletion


def msg(text, user_id="", msg_id="", platform="twitch", parts=None):
    m = ChatMessage(platform, "chan", "User", text, msg_id=msg_id, user_id=user_id, parts=parts or [])
    return m


def test_each_group_keeps_its_newest():
    log = MessageLog(3)
    quiet = [msg(f"q{i}") for i in range(2)]
    for m in quiet:
        log.add(m, ["quiet"])
    for i in range(10):
        log.add(msg(f"b{i}"), ["busy"])
    texts = [m.text for m in log.messages.values()]
    assert texts == ["q0", "q1", "b7", "b8", "b9"]


def test_a_shared_message_stays_while_one_group_counts_it():
    log = MessageLog(2)
    shared = msg("shared")
    log.add(shared, ["a", "b"])
    log.add(msg("a1"), ["a"])
    log.add(msg("a2"), ["a"])  # a no longer counts it, b still does
    assert shared.uid in log.messages
    log.add(msg("b1"), ["b"])
    log.add(msg("b2"), ["b"])
    assert shared.uid not in log.messages and len(log) == 4


def test_no_group_no_storage():
    log = MessageLog(5)
    log.add(msg("x"), [])
    assert len(log) == 0


def test_indexes_find_and_forget():
    log = MessageLog(2)
    a = msg("a", user_id="7", msg_id="m1", parts=[("emote", "https://cdn/e.png", "E")])
    b = msg("b", user_id="7", msg_id="m2")
    c = msg("c", user_id="8", msg_id="m3", platform="kick")
    for m in (a, b, c):
        log.add(m, ["g"])
    assert log.for_deletion(Deletion("twitch", user_id="7")) == [b]  # a was pushed out
    assert log.with_image("https://cdn/e.png") == []
    assert log.for_deletion(Deletion("kick", msg_id="m3")) == [c]
    assert log.for_deletion(Deletion("twitch", msg_id="m3")) == []  # other platform
    assert log.for_deletion(Deletion("kick", clear_all=True)) == [c]
    assert not log._by_image and ("twitch", "m1") not in log._by_msg


def test_directly_removed_message_is_skipped():
    log = MessageLog(5)
    a = msg("a", user_id="7")
    log.add(a, ["g"])
    log.messages.pop(a.uid)
    assert log.for_deletion(Deletion("twitch", user_id="7")) == []


def test_regroup_counts_under_new_routing():
    log = MessageLog(2)
    ms = [msg(f"m{i}") for i in range(4)]
    for m in ms:
        log.add(m, ["a"])
    log.regroup(lambda m: ["a", "b"] if m.text != "m3" else [], {""})
    assert [m.text for m in log.messages.values()] == ["m2"]  # m0, m1 were already pushed out


def state(log):
    """Everything the log knows: order of the lines, each group's own ones, counters, indexes."""
    return (list(log.messages), {g: list(q) for g, q in log._groups.items() if q}, dict(log._count),
            log._by_msg, log._by_user, log._by_name, log._by_image)


def test_regroup_of_changed_sources_equals_a_full_recount():
    """Random groups, shared channels, sources that come, go and move, messages arriving out of uid order:
    recounting only what a change touches ends exactly where recounting the whole history does."""
    rnd = random.Random(5)
    skipped = 0
    for _round in range(60):
        log = MessageLog(rnd.choice((3, 8, 20)))
        sources = ["", "twitch:a", "twitch:b", "kick:a", "youtube:c"]
        route = {s: rnd.sample("ABCD", rnd.randint(0, 3)) for s in sources}
        for _step in range(12):
            new = [ChatMessage("twitch", "chan", f"U{rnd.randint(0, 4)}", "x", user_id=rnd.choice((None, "7", "u1")),
                               msg_id=f"m{rnd.random()}", source=rnd.choice(sources)) for _ in range(rnd.randint(0, 25))]
            rnd.shuffle(new)
            for m in new:
                log.add(m, route[m.source])
            changed = dict(route)
            for s in rnd.sample(sources, rnd.randint(0, 2)):
                changed[s] = rnd.sample("ABCD", rnd.randint(0, 3))
            full = MessageLog(log.per_group)
            for m in log.messages.values():
                full.add(m, changed[m.source])
            moved = {s for s in sources if set(route[s]) != set(changed[s])}
            before = log._groups.copy()
            log.regroup(lambda m, r=changed: r[m.source], moved)
            assert state(log) == state(full)
            skipped += all(log._groups.get(g) is q for g, q in before.items())
            route = changed
    assert skipped > 50  # the comparison above also covered steps that had nothing to recount


def test_messages_of_one_user():
    log = MessageLog(3)
    by_id, other, nameless, elsewhere = (msg("1", user_id="7"), msg("2", user_id="8"), msg("3"), msg("4", user_id="7", platform="kick"))
    for m in (by_id, other, nameless):
        log.add(m, ["g"])
    log.add(elsewhere, ["h"])
    assert log.of_user("twitch", "7") == [by_id] and log.of_user("kick", "7") == [elsewhere]
    assert log.of_user("twitch", "user") == [nameless]  # no ID from the platform: the lower-case name (user_key)
    assert log.of_user("twitch", "nobody") == []
    log.add(msg("5"), ["g"])  # pushes the first one out
    assert log.of_user("twitch", "7") == []
    # a user ID that reads like somebody's name: a ban by ID must not list the one without an ID
    assert log.for_deletion(Deletion("twitch", user_id="user")) == []


def test_lookups_do_not_scale_with_history():
    log = MessageLog(1000)
    for g in range(10):
        for i in range(1000):
            log.add(msg(f"{g}-{i}", user_id=str(i)), [g])
    start = time.perf_counter()
    for _ in range(200):
        log.for_deletion(Deletion("twitch", msg_id="nope"))
    assert time.perf_counter() - start < 0.05

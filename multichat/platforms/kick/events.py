# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""What Kick's website events mean beyond chat messages: subs, gifts, hosts, Kicks,
redeemed rewards, pinned messages, polls, bans. Pure functions over the event data;
kick.py reads the socket and builds the messages. The events are undocumented."""
from __future__ import annotations

import logging
import time
from collections import OrderedDict

from ...chat.models import PollState
from ...chat.poll_state import _dict, _num, _options, _str, _ts
from ...chat.twitch_events import duration_text
from ...core.i18n import _

log = logging.getLogger("multichat.chat")

def kick_event(name: str, data: dict) -> tuple[str, str, float, str] | None:
    """Kick's subscription, gift, host and Kicks events → (user, event, value, text).
    These are unofficial website events; unknown ones are logged in the verbose log."""
    def num(v) -> float:
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    if name.endswith("\\SubscriptionEvent") or name == "SubscriptionEvent":
        return str(data.get("username") or "?"), "sub", num(data.get("months")) or 1, ""
    if name.endswith("GiftedSubscriptionsEvent"):
        gifted = data.get("gifted_usernames") or []
        n = len(gifted) if isinstance(gifted, list) else 0
        text = str(gifted[0]) if n == 1 else ""
        return str(data.get("gifter_username") or "?"), "gift", n or 1, text
    if name.endswith("StreamHostEvent"):
        return str(data.get("host_username") or "?"), "raid", num(data.get("number_viewers")), ""
    if name.endswith("KicksGifted"):
        sender = data.get("sender") or {}
        gift = data.get("gift") or {}
        return str(sender.get("username") or "?"), "bits", num(gift.get("amount")), "Kicks"
    if not name.endswith(("ChatMessageEvent", "MessageDeletedEvent", "UserBannedEvent", "ChatroomClearEvent",
                          "RewardRedeemedEvent", "PinnedMessageCreatedEvent", "PollUpdateEvent")):
        log.debug("Kick event %s: %s", name, str(data)[:300])
    return None


_polls_shown: OrderedDict[tuple[str, str], None] = OrderedDict()  # a poll sends an update per vote
_predictions_shown: OrderedDict[tuple[str, str], None] = OrderedDict()  # (prediction ID, state) – an update per bet


def _first(store: OrderedDict, key) -> bool:
    """True the first time `key` is seen (the last 50 are remembered)."""
    if key in store:
        return False
    store[key] = None
    while len(store) > 50:
        store.popitem(last=False)
    return True


def kick_notice(name: str, data: dict, slug: str) -> tuple[str, str, str] | None:
    """What else Kick shows in its chat → (user, headline, message): redeemed rewards,
    pinned messages, polls, predictions (start and result), goals reached. These website events are undocumented – anything that does
    not look as expected is left to the verbose log (kick_event) instead of guessed at."""
    def text(value) -> str:
        return value.strip() if isinstance(value, str) else ""

    if name.endswith("RewardRedeemedEvent"):
        user, reward = text(data.get("username")), text(data.get("reward_title"))
        if user and reward:
            return user, _("{user} redeemed {reward}").format(user=user, reward=reward), text(data.get("user_input"))
    elif name.endswith("PinnedMessageCreatedEvent"):
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        sender = message.get("sender") if isinstance(message.get("sender"), dict) else {}
        user, content = text(sender.get("username")), text(message.get("content"))
        if user and content:
            return user, _("Pinned message"), content
    elif name.endswith("PollUpdateEvent"):
        poll = data.get("poll") if isinstance(data.get("poll"), dict) else {}
        title = text(poll.get("title"))
        options = [text(o.get("label")) for o in poll.get("options") or [] if isinstance(o, dict)]
        options = [o for o in options if o]
        if title and (slug, title) not in _polls_shown:
            _polls_shown[(slug, title)] = None
            while len(_polls_shown) > 50:
                _polls_shown.popitem(last=False)
            return "Kick", _("Poll: {title}").format(title=title), " · ".join(options)
    elif name.endswith(("PredictionCreated", "PredictionUpdated")):  # predictions-channel-<channel ID>
        p = data.get("prediction") if isinstance(data.get("prediction"), dict) else {}
        pid, title, state = text(p.get("id")), text(p.get("title")) or "?", text(p.get("state")).upper()
        outcomes = {text(o.get("id")): text(o.get("title")) for o in p.get("outcomes") or [] if isinstance(o, dict)}
        # every bet sends an update: one line when it starts (also when MultiChat connects during it) and one at the end
        if pid and state == "ACTIVE" and _first(_predictions_shown, (pid, "ACTIVE")):
            options = " / ".join(o for o in outcomes.values() if o)
            return "Kick", (_("Prediction: {title} – {options}").format(title=title, options=options) if options
                            else _("Prediction: {title}").format(title=title)), ""
        if pid and state == "RESOLVED" and _first(_predictions_shown, (pid, "END")):
            winner = outcomes.get(text(p.get("winning_outcome_id")), "")
            return "Kick", (_("Prediction ended: {title} – winner: {winner}").format(title=title, winner=winner) if winner
                            else _("Prediction ended: {title}").format(title=title)), ""
        if pid and state in ("CANCELLED", "CANCELED") and _first(_predictions_shown, (pid, "END")):
            return "Kick", _("Prediction canceled: {title}").format(title=title), ""
    elif name.endswith("GoalAchievedEvent"):  # channel_<channel ID>
        target = data.get("target_value")
        kind = text(data.get("type")).replace("_", " ")
        what = f"{target} {kind}".strip() if isinstance(target, int) and target > 0 else kind
        if _first(_predictions_shown, (text(data.get("id")) or what, "GOAL")):
            return "Kick", _("Goal reached: {goal}").format(goal=what) if what else _("Goal reached"), ""
    return None


def ban_notice(data: dict) -> str:
    """UserBannedEvent → "X was banned" / "X was timed out for 10 min" ("" if no name)."""
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    name = user.get("username") or user.get("slug")
    if not isinstance(name, str) or not name.strip():
        return ""
    minutes = data.get("duration")
    if data.get("permanent") or not isinstance(minutes, (int, float)) or minutes <= 0:
        return _("{user} was banned").format(user=name.strip())
    return _("{user} was timed out for {duration}").format(user=name.strip(), duration=duration_text(int(minutes) * 60))


def kick_state(name: str, data: dict, slug: str) -> PollState | None:
    """The poll/prediction box state (chat/poll_state.py): PollUpdateEvent (with the counts, on every vote) / PredictionCreated / PredictionUpdated → PollState."""
    if name.endswith("PollUpdateEvent"):
        p = _dict(data.get("poll"))
        if not _str(p.get("title")):
            return None
        left = _num(p.get("remaining"))
        # Kick polls have no ID: the title stands for it (one poll at a time per channel)
        return PollState("kick", slug, "poll", _str(p.get("title")), _str(p.get("title")),
                         _options(p.get("options"), "id", "label", lambda o: o.get("votes")),
                         "active" if left > 0 else "ended", ends_at=time.time() + left if left > 0 else 0)
    if name.endswith(("PredictionCreated", "PredictionUpdated")):
        p = _dict(data.get("prediction"))
        status = {"ACTIVE": "active", "LOCKED": "locked", "RESOLVED": "ended", "CANCELLED": "ended",
                  "CANCELED": "ended"}.get(_str(p.get("state")).upper())
        if not _str(p.get("id")) or not status:
            return None
        start = _ts(p.get("created_at"))
        return PollState("kick", slug, "prediction", p["id"], _str(p.get("title")),
                         _options(p.get("outcomes"), "id", "title", lambda o: o.get("total_vote_amount")), status,
                         ends_at=start + _num(p.get("duration")) if start else 0, winner=_str(p.get("winning_outcome_id")))
    return None

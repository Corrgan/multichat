# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Channels the logged-in user follows (Twitch) or subscribed to (YouTube) → suggested groups.
No Qt here: fetching, name matching and building the group entries. Kick has no public list."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..accounts import ApiError
from ..chat.models import source_key
from ..core.config import new_id

log = logging.getLogger("multichat")

LIVE_WORDS = ("official", "tv", "live", "gaming", "yt", "youtube", "twitch")  # trailing words that don't tell people apart


@dataclass
class Entry:
    platform: str
    channel: str  # as a group row takes it: Twitch login, YouTube channel ID
    name: str
    live: bool = False

    @property
    def key(self) -> str:
        return source_key(self.platform, self.channel)


@dataclass
class Row:
    """One person in the list: a Twitch channel, a YouTube channel, or both when the names suggest it is the same."""
    twitch: Entry | None = None
    youtube: Entry | None = None
    suggested: bool = False  # both set because the names match – only a suggestion until the user confirms it

    @property
    def live(self) -> bool:
        return bool(self.twitch and self.twitch.live)

    @property
    def title(self) -> str:
        return (self.twitch or self.youtube).name


@dataclass
class Follows:
    twitch: list[Entry] = field(default_factory=list)
    youtube: list[Entry] = field(default_factory=list)
    # platform → "ok" | "login" (not logged in) | "relogin" (login lacks the permission) | "error"
    state: dict[str, str] = field(default_factory=dict)
    error: dict[str, str] = field(default_factory=dict)


def norm(text: str) -> str:
    """Name for comparing: lower case, letters and digits only, no trailing words like "tv"."""
    out = "".join(c for c in text.casefold() if c.isalnum())
    for word in LIVE_WORDS:
        if out.endswith(word) and len(out) > len(word) + 2:
            out = out[: -len(word)]
    return out


def suggest(twitch: list[Entry], youtube: list[Entry]) -> list[Row]:
    """Rows of the list, live ones first. A Twitch and a YouTube channel are put in one row only if exactly one
    YouTube channel has the same normalised name (login or display name) – a suggestion, never final."""
    by_name: dict[str, list[Entry]] = {}
    for y in youtube:
        if n := norm(y.name):
            by_name.setdefault(n, []).append(y)
    taken: set[int] = set()
    rows: list[Row] = []
    for t in twitch:
        found = {id(y): y for n in (norm(t.channel), norm(t.name)) if n for y in by_name.get(n, [])
                 if id(y) not in taken}
        if len(found) == 1:
            y = next(iter(found.values()))
            taken.add(id(y))
            rows.append(Row(t, y, True))
        else:
            rows.append(Row(t))
    rows += [Row(youtube=y) for y in youtube if id(y) not in taken]
    return sorted(rows, key=lambda r: (not r.live, r.title.casefold()))


def build_groups(chosen: list[tuple[Row, bool]], folder: str) -> list[dict]:
    """Group entries (one streamer each, one channel per platform) for the chosen rows. chosen: (row, same
    person confirmed). A suggested pair that is not confirmed becomes two groups."""
    out = []
    for row, confirmed in chosen:
        parts = [[e] for e in (row.twitch, row.youtube) if e]
        if row.twitch and row.youtube and confirmed:
            parts = [[row.twitch, row.youtube]]
        for entries in parts:
            out.append({"id": new_id(), "name": entries[0].name[:40],
                        "channels": [{"platform": e.platform, "channel": e.channel, "video": True} for e in entries],
                        "side": True, "quiet": False, "folder": folder, "open": False, "watch": False})
    return out


def _problem(follows: Follows, platform: str, e: Exception) -> None:
    if isinstance(e, ApiError) and e.status in (401, 403):
        follows.state[platform] = "relogin"
    else:
        follows.state[platform] = "error"
        follows.error[platform] = str(e)[:200]
    log.info("Follows of %s unavailable: %s", platform, e)


async def fetch(accounts: dict) -> Follows:
    """Asks the logged-in platforms. Never raises: a platform that can't answer is left out and says why."""
    follows = Follows()
    tw = accounts.get("twitch")
    if tw is None or not tw.logged_in:
        follows.state["twitch"] = "login"
    else:
        try:
            followed = await tw.followed_channels()
            follows.twitch = [Entry("twitch", login, name) for login, name in followed]
            follows.state["twitch"] = "ok"
        except Exception as e:  # noqa: BLE001
            _problem(follows, "twitch", e)
        if follows.twitch:
            try:  # who is live right now (one request per 100)
                live = await tw.live_info([e.channel for e in follows.twitch])
                for e in follows.twitch:
                    e.live = e.channel in live
            except Exception as e:  # noqa: BLE001
                log.debug("Live state of the follows unavailable: %s", e)
    yt = accounts.get("youtube")
    if yt is None or not yt.logged_in:
        follows.state["youtube"] = "login"
    else:
        try:
            follows.youtube = [Entry("youtube", cid, name) for cid, name in await yt.subscriptions()]
            follows.state["youtube"] = "ok"
        except Exception as e:  # noqa: BLE001
            _problem(follows, "youtube", e)
    return follows

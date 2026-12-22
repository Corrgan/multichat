# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Twitch EventSub over WebSocket: what IRC doesn't carry (follows, channel point rewards
without a message, polls, predictions, hype trains, ad breaks) for the channels where you are
the broadcaster or a moderator. IRC stays the chat source; this only adds notice lines.

One session per login serves all those channels (Twitch allows 3 per token); the
subscriptions are created through the Helix API with the session's ID."""
from __future__ import annotations

import asyncio
import collections
import contextlib
import functools
import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace

import websockets

from ..accounts.oauth import ApiError
from ..core.i18n import _
from .models import Backoff, ChatMessage
from .poll_state import twitch_eventsub_state
from .twitch_eventsub_events import SUBSCRIPTIONS
from .twitch_hermes import HermesClient, _close, _num
from .twitch_hermes_events import HermesEvents

log = logging.getLogger("multichat.chat")

EVENTSUB_URL = "wss://eventsub.wss.twitch.tv/ws"
POLL = 5.0  # seconds between looks at the connected channels and the login
KEEPALIVE_BUFFER = 5.0  # seconds on top of keepalive_timeout_seconds before the session counts as dead
WELCOME_TIMEOUT = 10.0
DEFAULT_KEEPALIVE = 10
SEEN_IDS = 500  # message IDs remembered to drop the duplicates Twitch may deliver
# Twitch's EventSub servers never answer the closing handshake: waiting for it (websockets'
# default: 10 s) held up the window's shutdown, which allows only 3 s for all connections.
CLOSE_TIMEOUT = 0.5
DRAIN_QUIET, DRAIN_MAX = 0.5, 5.0  # reading what is left on an old connection: until it is silent, at most


class EventSubClient:
    """channels() → {source key: channel login} of the connected Twitch chats;
    emit(event, source key) hands a ChatMessage to the window."""

    def __init__(self, account, channels: Callable[[], dict[str, str]], emit: Callable, connect=None,
                 events: HermesEvents | None = None) -> None:
        self.account = account
        self.channels = channels
        self.emit = emit
        self.connect = connect or functools.partial(websockets.connect, close_timeout=CLOSE_TIMEOUT)
        self.events = events or HermesEvents()  # what was shown, shared with twitch_hermes
        self.seen: collections.deque = collections.deque(maxlen=SEEN_IDS)
        self.warned: set[tuple[str, str]] = set()  # (login, type) whose missing scope was logged already
        self.active: dict[str, set[str]] = {}  # login → types subscribed in the current session
        self._denied: set[tuple[str, str]] = set()  # (login, type) refused with 401/403 or revoked in the current session
        self._logins: dict[str, str] = {}  # broadcaster ID → login of the current session's channels
        self._told: set[tuple[str, str]] = set()  # (login, reason) of the revocations shown in the current session

    def covers(self, login: str, sub_type: str) -> bool:
        """Whether the current session brings this type for the channel (twitch_hermes leaves it out then)."""
        return sub_type in self.active.get(login, ())

    async def run(self) -> None:
        backoff = Backoff()
        url = EVENTSUB_URL
        while True:
            try:
                if await self._eligible():
                    await self._session(url, backoff)
                else:
                    await asyncio.sleep(POLL)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Twitch EventSub: %s", e, exc_info=not isinstance(e, (ValueError, ConnectionError)))
                await asyncio.sleep(backoff.next())

    async def _eligible(self) -> dict[str, tuple[str, bool]]:
        """{login: (broadcaster ID, you are the broadcaster)} of the connected channels where
        EventSub works for you. Empty when logged out."""
        acc = self.account
        if not acc.logged_in:
            return {}
        out: dict[str, tuple[str, bool]] = {}
        for login in sorted(set(self.channels().values())):
            try:
                if await acc.is_moderator(login):  # also in your own channel
                    bid = await acc.broadcaster_id(login)
                    out[login] = (bid, bid == acc.user_id)
            except ApiError as e:
                log.info("Twitch EventSub: skipping %s (%s)", login, e)
        return out

    async def _session(self, url: str, backoff: Backoff) -> None:
        """One EventSub session until it ends (returns: logged out or no channel left;
        raises: the connection failed or went silent → run() reconnects)."""
        acc = self.account
        generation = acc.session_gen
        ws = await self.connect(url)
        try:
            session = await self._welcome(ws)
            backoff.connected()  # only now: a server that refuses us keeps the delay growing
            self.active = subscribed = {}
            self._denied = set()  # 401/403 in this session need a new login – don't retry them every round
            self._logins, self._told = {}, set()
            last, due = time.monotonic(), 0.0
            while True:
                if time.monotonic() >= due:  # first round right after the welcome: Twitch wants the subscriptions within 10 s
                    eligible = await self._eligible()
                    if not eligible:
                        return
                    await self._subscribe(session["id"], eligible, subscribed)
                    due = time.monotonic() + POLL
                keepalive = _num(session.get("keepalive_timeout_seconds")) or DEFAULT_KEEPALIVE
                try:
                    raw = await asyncio.wait_for(ws.recv(), POLL)
                except asyncio.TimeoutError:
                    raw = None
                if raw is not None:
                    ws, session = await self._handle(raw, ws, session)
                    last = time.monotonic()  # after it: moving to a new server takes a while
                elif time.monotonic() - last > keepalive + KEEPALIVE_BUFFER:
                    raise ConnectionError("no keepalive from Twitch EventSub – reconnecting")
                if not acc.logged_in or acc.session_gen != generation:
                    return
        finally:
            self.active = {}
            await _close(ws)

    async def _welcome(self, ws) -> dict:
        msg = json.loads(await asyncio.wait_for(ws.recv(), WELCOME_TIMEOUT))
        if (msg.get("metadata") or {}).get("message_type") != "session_welcome":
            raise ValueError("EventSub: no welcome message")
        session = (msg.get("payload") or {}).get("session") or {}
        if not session.get("id"):
            raise ValueError("EventSub: welcome without a session ID")
        return session

    async def _handle(self, raw, ws, session: dict):
        """One message → the (possibly new) socket and session."""
        try:
            msg = json.loads(raw)
            meta, payload = msg["metadata"], msg.get("payload") or {}
            kind = meta["message_type"]
        except (ValueError, TypeError, KeyError):
            log.debug("Twitch EventSub: unreadable message")
            return ws, session
        if kind == "session_reconnect":
            return await self._move(ws, session, payload)
        if kind == "revocation":
            self._revoked(payload.get("subscription") or {})
        elif kind == "notification":
            mid = meta.get("message_id")
            if mid in self.seen:
                return ws, session
            self.seen.append(mid)
            self._notify(str(meta.get("subscription_type") or ""), payload.get("event"))
        return ws, session

    async def _move(self, ws, session: dict, payload: dict):
        """session_reconnect: the new connection first (the subscriptions carry over), then what Twitch
        still sent on the old one until the new one's welcome, and only then close it: no event is lost."""
        new_ws = None
        try:
            new_ws = await self.connect((payload.get("session") or {}).get("reconnect_url") or EVENTSUB_URL)
            new_session = await self._welcome(new_ws)
            end = time.monotonic() + DRAIN_MAX
            with contextlib.suppress(asyncio.TimeoutError, websockets.ConnectionClosed, OSError):
                while time.monotonic() < end:
                    raw = await asyncio.wait_for(ws.recv(), DRAIN_QUIET)
                    if '"session_reconnect"' not in str(raw):  # asked twice: we are on the way
                        await self._handle(raw, ws, session)
            await _close(ws)
        except BaseException as e:
            if new_ws is not None:
                await _close(new_ws)
            if not isinstance(e, Exception):
                raise
            # the old connection still works for up to 30 s; when Twitch closes it, run() starts a new session
            log.warning("Twitch EventSub: could not move to the new server (%s)", e)
            return ws, session
        log.info("Twitch EventSub: moved to a new server")
        return new_ws, new_session

    def _revoked(self, sub: dict) -> None:
        """Twitch ended a subscription: say so, and leave its kind (all of channel.poll.* …) to twitch_hermes."""
        sub_type, reason = str(sub.get("type") or ""), str(sub.get("status") or "?")
        log.warning("Twitch EventSub: subscription %s revoked (%s)", sub_type, reason)
        login = self._logins.get(str((sub.get("condition") or {}).get("broadcaster_user_id") or ""))
        if not login:
            return
        kind = sub_type.rsplit(".", 1)[0]  # "channel.poll" – or just "channel" (channel.follow)
        for t in SUBSCRIPTIONS:
            if t == sub_type or (kind != "channel" and t.startswith(kind + ".")):
                self._denied.add((login, t))
                self.active.get(login, set()).discard(t)
        if (login, reason) in self._told:  # one line, not one per type
            return
        self._told.add((login, reason))
        for key, channel in self.channels().items():
            if channel == login:
                self.emit(ChatMessage(platform="twitch", channel=channel, user="Twitch", text="", event="notice",
                                      event_text=_("Twitch no longer sends some events of this channel ({reason})").format(
                                          reason=reason.replace("_", " "))), key)

    def _notify(self, sub_type: str, event) -> None:
        login = str(event.get("broadcaster_user_login") or "").lower() if isinstance(event, dict) else ""
        if (login, sub_type) in self._denied:  # its kind was revoked in part: twitch_hermes brings all of it
            return
        text = self.events.eventsub_line(sub_type, event)
        if state := twitch_eventsub_state(sub_type, event, login):  # the box above the chat
            for key, channel in self.channels().items():
                if channel == login:
                    self.emit(replace(state), key)
        if not text:
            return
        follower = event if sub_type == "channel.follow" and isinstance(event, dict) else None
        for key, channel in self.channels().items():  # a channel that was disconnected meanwhile gets nothing
            if channel == login:
                if follower is not None:  # a real alert, shown under the follower's name
                    name = str(follower.get("user_name") or follower.get("user_login") or "")
                    self.emit(ChatMessage(platform="twitch", channel=channel, user=name or "Twitch", text="",
                                          user_id=str(follower.get("user_id") or "") or None,
                                          event="follow", event_text=text), key)
                    continue
                self.emit(ChatMessage(platform="twitch", channel=channel, user="Twitch", text="",
                                      event="notice", event_text=text), key)

    async def _subscribe(self, session_id: str, eligible, subscribed: dict[str, set[str]]) -> None:
        acc = self.account
        for login, (bid, own) in eligible.items():
            self._logins[str(bid)] = login
            # Per type, not per login: a type that failed with 429/5xx is tried again in the next round (every POLL s)
            # instead of staying missing until the connection is rebuilt (Fable review 29.11.2026).
            done = subscribed.setdefault(login, set())
            for sub_type, (version, broadcaster_only) in SUBSCRIPTIONS.items():
                if broadcaster_only and not own:
                    continue
                if sub_type in done or (login, sub_type) in self._denied:
                    continue
                condition = {"broadcaster_user_id": bid}
                if sub_type == "channel.follow":
                    condition["moderator_user_id"] = acc.user_id
                body = {"type": sub_type, "version": version, "condition": condition,
                        "transport": {"method": "websocket", "session_id": session_id}}
                try:
                    await acc.request("POST", f"{acc.API}/eventsub/subscriptions", json=body)
                    done.add(sub_type)
                except ApiError as e:
                    if e.status == 409:  # exists already
                        done.add(sub_type)
                    elif e.status in (401, 403):  # login from before the scope existed
                        self._denied.add((login, sub_type))
                        if (login, sub_type) not in self.warned:
                            self.warned.add((login, sub_type))
                            log.info("Twitch EventSub: can't subscribe to %s for %s (%s) – log in again to enable",
                                     sub_type, login, e)
                    elif ("retry", login, sub_type) not in self.warned:  # once; the retry runs every POLL s
                        self.warned.add(("retry", login, sub_type))
                        log.warning("Twitch EventSub: %s for %s: %s – retrying", sub_type, login, e)
                    else:
                        log.debug("Twitch EventSub: %s for %s still failing: %s", sub_type, login, e)


async def run_twitch_eventsub(account, channels: Callable[[], dict[str, str]], emit: Callable,
                              session: Callable | None = None) -> None:
    """Runs until cancelled; follows the login and the connected channels by itself. With
    session (→ the aiohttp session), the Twitch website's event feed runs alongside for
    the polls, predictions and hype trains EventSub doesn't bring (other people's channels)."""
    client = EventSubClient(account, channels, emit)
    if session is None:
        await client.run()
        return
    await asyncio.gather(client.run(), HermesClient(channels, emit, client.covers, session, events=client.events).run())

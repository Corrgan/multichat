# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Twitch login, sending and moderating (Helix API)."""
from __future__ import annotations

import logging
import re
import time

from ..chat.models import ChatMessage, viewer_count
from ..core.i18n import _
from ..platforms.twitch import twitch_channel
from .oauth import Account, ApiError

log = logging.getLogger("multichat.accounts")

MAX_EMOTES = 5000  # emote suggestions per channel
CHATTERS_TTL = 60  # seconds a channel's chatter list is reused for routing "@" mentions
MODERATED_RETRY = 600  # s until a login without user:read:moderated_channels is asked again
MAX_CHATTER_PAGES = 20  # 1000 per page
FOLLOWS_LIMIT = 3000  # followed channels listed at most


class TwitchAccount(Account):
    platform = "twitch"
    name = "Twitch"
    auth_url = "https://id.twitch.tv/oauth2/authorize"
    token_url = "https://id.twitch.tv/oauth2/token"
    revoke_url = "https://id.twitch.tv/oauth2/revoke"  # https://dev.twitch.tv/docs/authentication/revoke-tokens/
    # moderator:read:followers → followage on the user card,
    # user:read:moderated_channels → where you are a moderator,
    # user:read:emotes → emote suggestions with all emotes you can use,
    # moderator:read:chatters → who is in the chat, to send "@" mentions to the right platform,
    # channel:read:redemptions/polls/predictions/hype_train/ads → EventSub lines in your own channel (older logins lack these)
    # channel:manage:polls/predictions → start and end Twitch polls and predictions from MultiChat (older logins lack these)
    # user:read:follows → "From follows…" lists the channels you follow (older logins lack this: log in again)
    scopes = (
        "user:write:chat moderator:manage:banned_users moderator:manage:chat_messages "
        "moderator:read:followers user:read:moderated_channels user:read:emotes moderator:read:chatters "
        "channel:read:redemptions channel:read:polls channel:read:predictions channel:read:hype_train channel:read:ads "
        "channel:manage:polls channel:manage:predictions user:read:follows"
    )
    pkce = False
    API = "https://api.twitch.tv/helix"

    def extra_headers(self) -> dict:
        return {"Client-Id": self.creds("twitch")[0]}

    def _revocations(self, tokens: dict) -> list[dict]:
        return [{"data": {"client_id": self.creds("twitch")[0], "token": tokens["access_token"]}}]

    async def whoami(self) -> dict:
        u = (await self.request("GET", f"{self.API}/users"))["data"][0]
        return {"user_id": u["id"], "user_name": u["display_name"], **({"login": u["login"]} if u.get("login") else {})}

    @property
    def user_login(self) -> str:
        """The account's channel name. The display name is only for showing: it can be a localised one
        (加藤 for kato_jp). Logins from before the login name was stored: a name in plain letters
        differs from it in capitals only, else "" until own_login() has asked."""
        name = str(self.tokens.get("login") or self.user_name or "").lower()
        return name if re.fullmatch(r"[a-z0-9_]{1,25}", name) else ""

    async def own_login(self) -> str:
        if not self.user_login and self.logged_in:
            gen = self.session_gen
            who = await self.whoami()
            with self._state_lock:
                if gen == self.session_gen and self.logged_in:
                    self.store.update(self.platform, **who)
        return self.user_login

    async def broadcaster_id(self, channel: str) -> str:
        login = twitch_channel(channel)
        if login not in self._cache:
            data = (await self.request("GET", f"{self.API}/users", params={"login": login}))["data"]
            if not data:
                raise ApiError(_("Twitch channel “{channel}” not found").format(channel=login))
            self._cache[login] = data[0]["id"]
        return self._cache[login]

    async def live_info(self, logins: list[str]) -> dict[str, tuple[str, int | None]]:
        """Which of these channels (logins) are live right now → {login: (start of the stream
        as Twitch states it or "", viewers or None)}. One request per 100."""
        logins = sorted({login.lower() for login in logins})
        live: dict[str, tuple[str, int | None]] = {}
        for i in range(0, len(logins), 100):
            params = [("user_login", login) for login in logins[i:i + 100]] + [("first", "100")]
            res = await self.request("GET", f"{self.API}/streams", params=params)
            for s in (res or {}).get("data") or []:
                if isinstance(s, dict) and s.get("type", "live") == "live" and s.get("user_login"):
                    live[str(s["user_login"]).lower()] = (str(s.get("started_at") or ""), viewer_count(s.get("viewer_count")))
        return live

    async def followed_channels(self, limit: int = FOLLOWS_LIMIT) -> list[tuple[str, str]]:
        """(login, display name) of the channels the logged-in user follows. ApiError with status
        401/403 for a login from before the user:read:follows scope (log in again)."""
        out: list[tuple[str, str]] = []
        cursor = None
        for _page in range(limit // 100 + 1):
            params = {"user_id": self.user_id, "first": "100", **({"after": cursor} if cursor else {})}
            res = await self.request("GET", f"{self.API}/channels/followed", params=params) or {}
            for c in res.get("data") or []:
                if isinstance(c, dict) and c.get("broadcaster_login"):
                    out.append((str(c["broadcaster_login"]).lower(), str(c.get("broadcaster_name") or c["broadcaster_login"])))
            cursor = (res.get("pagination") or {}).get("cursor")
            if not cursor or len(out) >= limit:
                break
        return out[:limit]

    async def send(self, channel: str, text: str) -> None:
        bid = await self.broadcaster_id(channel)
        res = await self.request(
            "POST", f"{self.API}/chat/messages", json={"broadcaster_id": bid, "sender_id": self.user_id, "message": text}
        )
        info = (res or {}).get("data", [{}])[0]
        if info.get("is_sent") is False:
            raise ApiError(_("Twitch dropped the message: {reason}").format(reason=(info.get("drop_reason") or {}).get("message", "")))

    def _mod_params(self, bid: str) -> dict:
        return {"broadcaster_id": bid, "moderator_id": self.user_id}

    async def delete(self, msg: ChatMessage) -> None:
        bid = await self.broadcaster_id(msg.channel)
        await self.request("DELETE", f"{self.API}/moderation/chat", params={**self._mod_params(bid), "message_id": msg.msg_id})

    async def timeout(self, msg: ChatMessage, seconds: int) -> None:
        bid = await self.broadcaster_id(msg.channel)
        await self.request(
            "POST",
            f"{self.API}/moderation/bans",
            params=self._mod_params(bid),
            json={"data": {"user_id": msg.user_id, "duration": seconds}},
        )

    async def ban(self, msg: ChatMessage) -> None:
        bid = await self.broadcaster_id(msg.channel)
        await self.request(
            "POST", f"{self.API}/moderation/bans", params=self._mod_params(bid), json={"data": {"user_id": msg.user_id}}
        )

    async def unban(self, msg: ChatMessage) -> None:
        bid = await self.broadcaster_id(msg.channel)
        await self.request("DELETE", f"{self.API}/moderation/bans", params={**self._mod_params(bid), "user_id": msg.user_id})

    async def is_moderator(self, channel: str) -> bool | None:
        login = twitch_channel(channel)
        if login == await self.own_login():
            return True
        key = ("moderated", self.user_id)
        denied = self._cache.get(("moderated-denied", self.user_id))
        if key not in self._cache and denied and time.monotonic() - denied < MODERATED_RETRY:
            return None  # asked recently and the login lacks the scope – EventSub asks every 5 s
        if key not in self._cache:
            channels, cursor = set(), None
            try:
                for _page in range(10):  # 100 per page
                    params = {"user_id": self.user_id, "first": "100", **({"after": cursor} if cursor else {})}
                    res = await self.request("GET", f"{self.API}/moderation/channels", params=params)
                    channels |= {str(c.get("broadcaster_login", "")).lower() for c in res.get("data") or [] if isinstance(c, dict)}
                    cursor = (res.get("pagination") or {}).get("cursor")
                    if not cursor:
                        break
            except ApiError as e:
                if e.status in (401, 403):  # login from before this scope existed
                    log.info("Twitch: can't list moderated channels (%s) – log in again to enable", e)
                    self._cache[("moderated-denied", self.user_id)] = time.monotonic()
                    return None
                raise
            self._cache[key] = channels
        return login in self._cache[key]

    async def chatters(self, channel: str) -> set[str] | None:
        """Logins of the people connected to this channel's chat right now (also those who only
        watch), reused for a minute. None where Twitch doesn't tell: not a moderator there, or a
        login from before the moderator:read:chatters scope."""
        login = twitch_channel(channel)
        key = ("chatters", login)
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < CHATTERS_TTL:
            return hit[1]
        bid = await self.broadcaster_id(channel)
        names, cursor = set(), None
        try:
            for _page in range(MAX_CHATTER_PAGES):
                params = {"broadcaster_id": bid, "moderator_id": self.user_id, "first": "1000",
                          **({"after": cursor} if cursor else {})}
                res = await self.request("GET", f"{self.API}/chat/chatters", params=params)
                names |= {str(c.get("user_login", "")).lower() for c in res.get("data") or [] if isinstance(c, dict)}
                cursor = (res.get("pagination") or {}).get("cursor")
                if not cursor:
                    break
        except ApiError as e:
            if e.status in (401, 403):
                log.info("Twitch: can't list the chatters of %s (%s)", login, e)
                self._cache[key] = (time.monotonic(), None)  # don't ask (and refresh the token) on every message
                return None
            raise
        names.discard("")
        self._cache[key] = (time.monotonic(), names)
        return names

    async def usable_emotes(self, channel: str) -> tuple[list[tuple[str, str]], bool]:
        """([(code, image URL)], complete) – the Twitch emotes you can use in this channel:
        global, your subscriptions, follower emotes of the channel. complete=False: login
        without user:read:emotes – only global and channel emotes (some may need a sub)."""
        bid = await self.broadcaster_id(channel)
        out: dict[str, str] = {}

        def add(res: dict) -> None:
            template = res.get("template") or ""
            for e in res.get("data") or []:
                if not isinstance(e, dict) or not e.get("name") or not e.get("id"):
                    continue
                url = (template.replace("{{id}}", str(e["id"])).replace("{{format}}", "default")
                       .replace("{{theme_mode}}", "dark").replace("{{scale}}", "1.0") if template else "")
                url = url or (e.get("images") or {}).get("url_1x", "")
                if url.startswith("https://") and len(out) < MAX_EMOTES:
                    out.setdefault(str(e["name"])[:100], url)

        try:
            cursor = None
            for _page in range(30):
                params = {"user_id": self.user_id, "broadcaster_id": bid, **({"after": cursor} if cursor else {})}
                res = await self.request("GET", f"{self.API}/chat/emotes/user", params=params)
                add(res)
                cursor = (res.get("pagination") or {}).get("cursor")
                if not cursor or len(out) >= MAX_EMOTES:
                    break
            return list(out.items()), True
        except ApiError as e:
            if e.status not in (401, 403):
                raise
            log.info("Twitch: can't list your emotes (%s) – log in again for all of them", e)
        add(await self.request("GET", f"{self.API}/chat/emotes/global"))
        add(await self.request("GET", f"{self.API}/chat/emotes", params={"broadcaster_id": bid}))
        return list(out.items()), False

    async def user_info(self, msg: ChatMessage) -> dict:
        info: dict = {}
        if not msg.user_id:
            return info
        users = (await self.request("GET", f"{self.API}/users", params={"id": msg.user_id}) or {}).get("data") or []
        if users:
            info["created"] = users[0].get("created_at")
        try:
            bid = await self.broadcaster_id(msg.channel)
            res = await self.request("GET", f"{self.API}/channels/followers",
                                     params={"broadcaster_id": bid, "user_id": msg.user_id})
            info["following_since"] = (res.get("data") or [{}])[0].get("followed_at") or ""
        except ApiError as e:  # not a moderator there, or login without the scope
            log.debug("Twitch followage unavailable: %s", e)
        return info

    # ---- polls and predictions in your own channel (Helix; only the broadcaster's token) ---- #
    def owns(self, channel: str) -> bool:
        return bool(self.user_login) and twitch_channel(channel) == self.user_login

    native_poll_max = 5
    native_poll_every = 5

    @classmethod
    def native_poll_texts(cls) -> dict[str, str]:
        return {"label": _("Also as a Twitch poll (your channel, up to 5 options)"),
                "too_many": _("Twitch polls have at most 5 options"),
                "no_channel": _("Your Twitch channel is not in the active group"),
                "no_login": _("Log in to Twitch first")}

    def poll_target(self, channels: list[str]) -> str:
        return next((c for c in channels if self.logged_in and self.owns(c)), "")

    async def start_native_poll(self, target: str, question: str, options: list[str], seconds: int) -> tuple:
        return (await self.create_poll(question, options, seconds or 1800),)

    async def create_poll(self, title: str, choices: list[str], seconds: int) -> str:
        """Starts a Twitch poll (affiliates and partners; 2–5 choices, 15–1800 s) → its ID."""
        body = {"broadcaster_id": self.user_id, "title": title[:POLL_TITLE], "duration": max(15, min(1800, seconds)),
                "choices": [{"title": c[:CHOICE_TITLE]} for c in choices]}
        return (await self.request("POST", f"{self.API}/polls", json=body))["data"][0]["id"]

    async def poll_votes(self, poll_id: str) -> tuple[str, list[int]]:
        """(status, votes per choice in the order they were created)."""
        res = await self.request("GET", f"{self.API}/polls", params={"broadcaster_id": self.user_id, "id": poll_id})
        return _poll_state((res.get("data") or [{}])[0])

    async def end_poll(self, poll_id: str) -> tuple[str, list[int]]:
        """Ends it now (TERMINATED: the result stays visible) → (status, final votes)."""
        res = await self.request("PATCH", f"{self.API}/polls",
                                 json={"broadcaster_id": self.user_id, "id": poll_id, "status": "TERMINATED"})
        return _poll_state((res.get("data") or [{}])[0])

    async def create_prediction(self, title: str, outcomes: list[str], seconds: int) -> tuple[str, list[str]]:
        """Starts a prediction (channel points must be on; 2–10 outcomes, 1–1800 s to bet)
        → (its ID, the outcome IDs in order)."""
        body = {"broadcaster_id": self.user_id, "title": title[:PREDICTION_TITLE],
                "prediction_window": max(1, min(1800, seconds)), "outcomes": [{"title": o[:CHOICE_TITLE]} for o in outcomes]}
        data = (await self.request("POST", f"{self.API}/predictions", json=body))["data"][0]
        return data["id"], [o["id"] for o in data.get("outcomes") or []]

    async def end_prediction(self, prediction_id: str, status: str, winner: str | None = None) -> None:
        """status: LOCKED (no more bets), RESOLVED (with the winning outcome ID) or CANCELED (points back)."""
        body = {"broadcaster_id": self.user_id, "id": prediction_id, "status": status,
                **({"winning_outcome_id": winner} if winner else {})}
        await self.request("PATCH", f"{self.API}/predictions", json=body)

    async def prediction_status(self, prediction_id: str) -> str:
        """ACTIVE, LOCKED, RESOLVED or CANCELED; "" if this account has no such prediction (any more)."""
        res = await self.request("GET", f"{self.API}/predictions",
                                 params={"broadcaster_id": self.user_id, "id": prediction_id})
        data = (res or {}).get("data") or [{}]
        return str(data[0].get("status") or "").upper()


POLL_TITLE, PREDICTION_TITLE, CHOICE_TITLE = 60, 45, 25  # Twitch's limits


def _poll_state(data: dict) -> tuple[str, list[int]]:
    choices = data.get("choices") if isinstance(data, dict) else None
    votes = [int(c.get("votes") or 0) if isinstance(c, dict) else 0 for c in choices or []]
    return str(data.get("status") or "") if isinstance(data, dict) else "", votes

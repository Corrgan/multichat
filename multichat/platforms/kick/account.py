# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Kick login, sending and moderating (official Kick API)."""
from __future__ import annotations

import asyncio
import base64
import logging

from ...accounts.oauth import Account, ApiError
from ...chat.models import ChatMessage
from ...core.i18n import _
from . import kick_channel
from .chat import fetch_kick_user

log = logging.getLogger("multichat.accounts")


class KickAccount(Account):
    platform = "kick"
    name = "Kick"
    auth_url = "https://id.kick.com/oauth/authorize"
    token_url = "https://id.kick.com/oauth/token"
    # https://github.com/KickEngineering/KickDevDocs/blob/main/getting-started/generating-tokens-oauth2-flow.md
    revoke_url = "https://id.kick.com/oauth/revoke"
    scopes = "user:read channel:read chat:write moderation:ban moderation:chat_message:manage"
    API = "https://api.kick.com/public/v1"
    user_info_needs_login = False  # the website's user info is public

    def _revocations(self, tokens: dict) -> list[dict]:
        app = base64.b64encode(":".join(self.creds("kick")).encode()).decode()
        return [{"data": {"token": tokens[kind], "token_type_hint": kind}, "headers": {"Authorization": f"Basic {app}"}}
                for kind in ("refresh_token", "access_token") if tokens.get(kind)]

    async def whoami(self) -> dict:
        u = (await self.request("GET", f"{self.API}/users"))["data"][0]
        return {"user_id": u["user_id"], "user_name": u["name"]}

    async def broadcaster_id(self, channel: str) -> int:
        slug = kick_channel(channel)
        if slug not in self._cache:
            data = (await self.request("GET", f"{self.API}/channels", params={"slug": slug}))["data"]
            if not data:
                raise ApiError(_("Kick channel “{channel}” not found").format(channel=slug))
            self._cache[slug] = int(data[0]["broadcaster_user_id"])
        return self._cache[slug]

    async def send(self, channel: str, text: str) -> None:
        bid = await self.broadcaster_id(channel)
        await self.request("POST", f"{self.API}/chat", json={"broadcaster_user_id": bid, "content": text, "type": "user"})

    async def delete(self, msg: ChatMessage) -> None:
        await self.request("DELETE", f"{self.API}/chat/{msg.msg_id}")

    async def timeout(self, msg: ChatMessage, seconds: int) -> None:
        bid = await self.broadcaster_id(msg.channel)
        minutes = max(1, min(10080, round(seconds / 60)))  # Kick counts in minutes
        await self.request(
            "POST",
            f"{self.API}/moderation/bans",
            json={"broadcaster_user_id": bid, "user_id": int(msg.user_id), "duration": minutes},
        )

    async def ban(self, msg: ChatMessage) -> None:
        bid = await self.broadcaster_id(msg.channel)
        await self.request(
            "POST", f"{self.API}/moderation/bans", json={"broadcaster_user_id": bid, "user_id": int(msg.user_id)}
        )

    async def unban(self, msg: ChatMessage) -> None:
        bid = await self.broadcaster_id(msg.channel)
        await self.request(
            "DELETE", f"{self.API}/moderation/bans", json={"broadcaster_user_id": bid, "user_id": int(msg.user_id)}
        )

    async def user_info(self, msg: ChatMessage) -> dict:
        data = await asyncio.to_thread(fetch_kick_user, msg.channel, msg.user)
        if not isinstance(data, dict):
            return {}
        months = data.get("subscribed_for")
        return {
            "following_since": str(data.get("following_since") or ""),
            "subscribed_months": months if isinstance(months, int) and not isinstance(months, bool) else 0,
            "banned": bool(data.get("banned")),
        }

    async def is_moderator(self, channel: str) -> bool | None:
        # the public API can't list moderators – own channel only; otherwise the badges
        # on your own chat messages tell (see the moderation panel). By ID: the channel name can
        # differ from the user name ("some_name" → kick.com/some-name)
        return True if self.user_id and str(await self.broadcaster_id(channel)) == self.user_id else None

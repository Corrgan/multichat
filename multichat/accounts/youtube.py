# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""YouTube login, sending and moderating (YouTube Data API)."""
from __future__ import annotations

import logging
import time
from typing import ClassVar

from ..chat.models import ChatMessage
from ..core.i18n import _
from .oauth import Account, ApiError

log = logging.getLogger("multichat.accounts")
SUBSCRIPTIONS_LIMIT = 1000  # subscribed channels listed at most
from ..chat.youtube import find_live_video, youtube_target


class YouTubeAccount(Account):
    platform = "youtube"
    name = "YouTube"
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"
    # https://developers.google.com/identity/protocols/oauth2/web-server#tokenrevoke
    revoke_url = "https://oauth2.googleapis.com/revoke"
    scopes = "https://www.googleapis.com/auth/youtube.force-ssl"
    auth_extra: ClassVar[dict] = {"access_type": "offline", "prompt": "consent"}
    API = "https://www.googleapis.com/youtube/v3"

    def _revocations(self, tokens: dict) -> list[dict]:
        return [{"data": {"token": tokens.get("refresh_token") or tokens["access_token"]}}]  # one ends both

    async def whoami(self) -> dict:
        items = (await self.request("GET", f"{self.API}/channels", params={"part": "snippet", "mine": "true"})).get(
            "items"
        ) or []
        if not items:
            return {"user_id": "", "user_name": "(no channel)"}
        return {"user_id": items[0]["id"], "user_name": items[0]["snippet"]["title"]}

    async def recent_subscribers(self, limit: int = 10) -> list[tuple[str, str]]:
        """(channel ID, name) of the newest subscribers of the logged-in channel – newest first,
        only those with a public subscription list. 1 quota unit per call."""
        res = await self.request("GET", f"{self.API}/subscriptions", params={
            "part": "subscriberSnippet", "myRecentSubscribers": "true", "maxResults": limit})
        out = []
        for item in (res or {}).get("items") or []:
            snip = item.get("subscriberSnippet") or {}
            if cid := snip.get("channelId"):
                out.append((str(cid), str(snip.get("title") or cid)))
        return out

    async def subscriptions(self, limit: int = SUBSCRIPTIONS_LIMIT) -> list[tuple[str, str]]:
        """(channel ID, name) of the channels the logged-in user subscribed to, alphabetical. 1 quota
        unit per page of 50; at most `limit` (YouTube lists at most 1000 per run through the pages)."""
        out: list[tuple[str, str]] = []
        token = None
        for _page in range(limit // 50 + 1):
            params = {"part": "snippet", "mine": "true", "maxResults": "50", "order": "alphabetical",
                      **({"pageToken": token} if token else {})}
            res = await self.request("GET", f"{self.API}/subscriptions", params=params) or {}
            for item in res.get("items") or []:
                snip = item.get("snippet") or {}
                cid = (snip.get("resourceId") or {}).get("channelId")
                if cid:
                    out.append((str(cid), str(snip.get("title") or cid)))
            token = res.get("nextPageToken")
            if not token or len(out) >= limit:
                break
        return out[:limit]

    async def channel_handles(self, ids: list[str]) -> dict[str, str]:
        """{channel ID: @handle without the "@", lower case} for the channels that have one – one request per
        50 IDs (1 quota unit each). The subscriptions list itself doesn't say the handle."""
        out: dict[str, str] = {}
        for i in range(0, len(ids), 50):
            res = await self.request("GET", f"{self.API}/channels", params={
                "part": "snippet", "id": ",".join(ids[i:i + 50]), "maxResults": "50"}) or {}
            for item in res.get("items") or []:
                url = str((item.get("snippet") or {}).get("customUrl") or "")
                if item.get("id") and url.startswith("@"):
                    out[str(item["id"])] = url[1:].casefold()
        return out

    async def current_video(self, value: str) -> str:
        """The video ID directly, or for a channel input the running live stream (cached 60 s)."""
        kind, target = youtube_target(value)
        if kind == "video":
            return target
        hit = self._cache.get(("live", target))
        if hit and hit[1] > time.time():
            return hit[0]
        found = await find_live_video(target)
        if not found:
            raise ApiError(_("The YouTube channel is not live right now"))
        self._cache[("live", target)] = (found[0], time.time() + 60)
        return found[0]

    async def live_chat_id(self, video: str) -> str:
        vid = await self.current_video(video)
        if vid not in self._cache:
            items = (
                await self.request("GET", f"{self.API}/videos", params={"part": "liveStreamingDetails", "id": vid})
            ).get("items") or []
            chat_id = items and (items[0].get("liveStreamingDetails") or {}).get("activeLiveChatId")
            if not chat_id:
                raise ApiError(_("No active live chat for this video"))
            self._cache[vid] = chat_id
        return self._cache[vid]

    async def send(self, channel: str, text: str) -> None:
        chat_id = await self.live_chat_id(channel)
        await self.request(
            "POST",
            f"{self.API}/liveChat/messages",
            params={"part": "snippet"},
            json={
                "snippet": {
                    "liveChatId": chat_id,
                    "type": "textMessageEvent",
                    "textMessageDetails": {"messageText": text},
                }
            },
        )

    async def delete(self, msg: ChatMessage) -> None:
        await self.request("DELETE", f"{self.API}/liveChat/messages", params={"id": msg.msg_id})

    async def _ban(self, msg: ChatMessage, seconds: int | None) -> None:
        chat_id = await self.live_chat_id(msg.channel)
        snippet = {
            "liveChatId": chat_id,
            "type": "temporary" if seconds else "permanent",
            "bannedUserDetails": {"channelId": msg.user_id},
        }
        if seconds:
            snippet["banDurationSeconds"] = seconds
        res = await self.request("POST", f"{self.API}/liveChat/bans", params={"part": "snippet"}, json={"snippet": snippet})
        if res and res.get("id"):
            self._cache[("ban", msg.channel, msg.user_id)] = res["id"]

    async def timeout(self, msg: ChatMessage, seconds: int) -> None:
        await self._ban(msg, seconds)

    async def unban(self, msg: ChatMessage) -> None:
        # YouTube can only lift a ban by its ID, which only the ban request returns
        ban_id = self._cache.get(("ban", msg.channel, msg.user_id))
        if not ban_id:
            raise ApiError(_("YouTube can only lift bans made in MultiChat during this session"))
        await self.request("DELETE", f"{self.API}/liveChat/bans", params={"id": ban_id})
        self._cache.pop(("ban", msg.channel, msg.user_id), None)

    async def is_moderator(self, channel: str) -> bool | None:
        vid = await self.current_video(channel)
        items = (await self.request("GET", f"{self.API}/videos", params={"part": "snippet", "id": vid})).get("items") or []
        if items and items[0]["snippet"].get("channelId") == self.user_id:
            return True  # your own stream
        return None  # moderators of other channels aren't visible via the API

    async def user_info(self, msg: ChatMessage) -> dict:
        if not msg.user_id:
            return {}
        items = (await self.request("GET", f"{self.API}/channels", params={"part": "snippet", "id": msg.user_id})).get(
            "items") or []
        return {"created": items[0]["snippet"].get("publishedAt")} if items else {}

    async def ban(self, msg: ChatMessage) -> None:
        await self._ban(msg, None)

    # ---- polls in your own live chat (Data API: insert 20, list 5, transition 20 units) ---- #
    native_poll_max = 4
    native_poll_every = 20  # a read costs 5 quota units

    @classmethod
    def native_poll_texts(cls) -> dict[str, str]:
        return {"label": _("Also as a YouTube poll (your live stream, up to 4 options)"),
                "too_many": _("YouTube polls have at most 4 options"),
                "no_channel": _("No YouTube channel in the active group"),
                "no_login": _("Log in to YouTube first")}

    def poll_target(self, channels: list[str]) -> str:
        return next((c for c in channels if self.logged_in), "")

    async def start_native_poll(self, target: str, question: str, options: list[str], seconds: int) -> tuple:
        return await self.create_poll(target, question, options)

    async def create_poll(self, channel: str, question: str, options: list[str]) -> tuple[str, str]:
        """Starts a YouTube poll (2–4 options) in the live chat of `channel` → (chat ID, message ID)."""
        chat_id = await self.live_chat_id(channel)
        res = await self.request("POST", f"{self.API}/liveChat/messages", params={"part": "snippet"}, json={
            "snippet": {"liveChatId": chat_id, "type": "pollEvent", "pollDetails": {"metadata": {
                "questionText": question, "options": [{"optionText": o} for o in options]}}}})
        return chat_id, res["id"]

    async def poll_votes(self, chat_id: str, message_id: str) -> tuple[str, list[int]]:
        """(status, votes per option) of the running poll – the tally is only given to the channel owner."""
        res = await self.request("GET", f"{self.API}/liveChat/messages",
                                 params={"liveChatId": chat_id, "part": "snippet", "maxResults": "200"})
        item = res.get("activePollItem") if isinstance(res.get("activePollItem"), dict) else {}
        if item.get("id") != message_id:
            return "closed", []  # no longer the active poll
        return _yt_poll_state(item)

    async def end_poll(self, message_id: str) -> tuple[str, list[int]]:
        """Closes it → (status, final votes)."""
        res = await self.request("POST", f"{self.API}/liveChat/messages/transition",
                                 params={"id": message_id, "status": "closed", "part": "snippet"})
        return _yt_poll_state(res or {})


def _yt_poll_state(item: dict) -> tuple[str, list[int]]:
    meta = ((item.get("snippet") or {}).get("pollDetails") or {}).get("metadata") or {}
    votes = []
    for o in meta.get("options") or []:
        try:
            votes.append(int(o.get("tally") or 0) if isinstance(o, dict) else 0)
        except (TypeError, ValueError):
            votes.append(0)
    return str(meta.get("status") or ""), votes

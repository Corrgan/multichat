# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""YouTube live chat read directly from YouTube's web client API ("InnerTube").

This is what the chat in the browser does: the live chat page contains the first batch of
messages and a continuation token; get_live_chat returns new messages plus the next token
and how long to wait. No API key or login is needed and no API quota is used.

Unlike pytchat this also sees deleted messages and banned users. If YouTube changes
something and this reader fails, run_youtube falls back to pytchat (see youtube.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict

import aiohttp

from .alerts import parse_amount
from .models import ChatMessage, Deletion, Emit, Part, roles
from .poll_state import youtube_state
from .youtube_notices import _text, chat_command, notice

log = logging.getLogger("multichat.chat")

LIVE_CHAT_URL = "https://www.youtube.com/live_chat"
GET_LIVE_CHAT_URL = "https://www.youtube.com/youtubei/v1/live_chat/get_live_chat"
MIN_WAIT, MAX_WAIT = 1.0, 10.0  # seconds between polls (YouTube suggests a value)


class InnertubeError(RuntimeError):
    """The page or a response doesn't look as expected – the caller may fall back to pytchat."""


class ChatEnded(Exception):
    """No continuation any more: the stream (or its chat) has ended."""


class NoChat(ChatEnded):
    """The chat page has no chat: switched off, or the stream is over. The text: what YouTube says about it."""


def _find_json(page: str, marker: str) -> dict:
    """The JSON object that follows `marker` in the page (e.g. 'ytInitialData')."""
    i = page.find(marker)
    if i < 0:
        raise InnertubeError(f"{marker} not found on the live chat page")
    start = page.find("{", i)
    try:
        obj, _end = json.JSONDecoder().raw_decode(page, start)
    except ValueError as e:
        raise InnertubeError(f"{marker} is not valid JSON: {e}") from e
    return obj


def _cfg(page: str, key: str) -> str | None:
    m = re.search(rf'"{re.escape(key)}"\s*:\s*"([^"]+)"', page)
    return m.group(1) if m else None


# what a response in an unexpected shape raises while it is taken apart
_SHAPE_ERRORS = (KeyError, IndexError, TypeError, AttributeError, ValueError, OverflowError)


_KINDS = ("invalidationContinuationData", "timedContinuationData", "reloadContinuationData")
# continuations of a recording (pytchat knows the same two): the live chat is over
_REPLAY = ("liveChatReplayContinuationData", "playerSeekContinuationData")


def _continuation(conts: list) -> tuple[str, float]:
    """→ (token, seconds to wait) from a `continuations` list."""
    for c in conts or []:
        for kind in _KINDS:
            data = c.get(kind)
            if data and data.get("continuation"):
                try:
                    wait = int(data.get("timeoutMs") or 5000) / 1000
                except (TypeError, ValueError):
                    wait = 5.0
                return str(data["continuation"]), wait
    if any(c and not any(k in c for k in _KINDS + _REPLAY) for c in conts or []):  # there is more, but under a name we don't know
        raise InnertubeError(f"unknown continuation: {', '.join(k for c in conts for k in c)[:200]}")
    raise ChatEnded


def parse_page(page: str) -> tuple[dict, str, list]:
    """Live chat page → (client context, continuation, initial actions)."""
    data = _find_json(page, "ytInitialData")
    renderer = (data.get("contents") or {}).get("liveChatRenderer")
    if not renderer:
        # e.g. "chat is disabled for this live stream" or the stream is over
        msg = (data.get("contents") or {}).get("messageRenderer", {})
        text = "".join(r.get("text", "") for r in (msg.get("text") or {}).get("runs", []))
        raise NoChat(text.strip())
    # prefer "Live chat" (all messages) over the default "Top chat"
    token = None
    try:
        items = renderer["header"]["liveChatHeaderRenderer"]["viewSelector"]["sortFilterSubMenuRenderer"]["subMenuItems"]
        token = items[-1]["continuation"]["reloadContinuationData"]["continuation"]
    except (KeyError, IndexError, TypeError):
        pass
    if not token:
        token, _wait = _continuation(renderer.get("continuations"))
    version = _cfg(page, "INNERTUBE_CLIENT_VERSION") or _cfg(page, "clientVersion")
    if not version:
        raise InnertubeError("client version not found on the live chat page")
    context = {"client": {"clientName": "WEB", "clientVersion": version, "hl": "en", "gl": "US"}}
    visitor = _cfg(page, "VISITOR_DATA")
    if visitor:
        context["client"]["visitorData"] = visitor
    return context, token, renderer.get("actions") or []


def runs_to_parts(runs: list) -> list[Part]:
    parts: list[Part] = []
    for r in runs or []:
        if "text" in r:
            parts.append(("text", r["text"], ""))
        elif "emoji" in r:
            e = r["emoji"]
            name = (e.get("shortcuts") or [e.get("emojiId", "")])[0]
            thumbs = (e.get("image") or {}).get("thumbnails") or []
            url = thumbs[-1].get("url", "") if thumbs else ""
            if e.get("isCustomEmoji") and url.startswith("https://"):
                parts.append(("emote", url, name))
            else:  # standard emoji: the character itself
                parts.append(("text", e.get("emojiId") or name, ""))
    return parts


def _badges(r: dict) -> tuple:
    names = []
    for b in r.get("authorBadges") or []:
        badge = b.get("liveChatAuthorBadgeRenderer") or {}
        icon = (badge.get("icon") or {}).get("iconType")
        names.append(icon if icon else ("member" if badge.get("customThumbnail") else ""))
    return roles(names)


_RENDERERS = (
    "liveChatTextMessageRenderer", "liveChatPaidMessageRenderer", "liveChatMembershipItemRenderer",
    "liveChatPaidStickerRenderer", "liveChatSponsorshipsGiftPurchaseAnnouncementRenderer",
)


_POLL_ACTIONS = ("showLiveChatActionPanelAction", "updateLiveChatPollAction", "addBannerToLiveChatCommand",
                 "closeLiveChatActionPanelAction", "removeBannerForLiveChatCommand")


def parse_actions(actions: list, video_id: str) -> list:
    """InnerTube actions → ChatMessage/Deletion events (unknown kinds are skipped)."""
    events: list = []
    for a in actions:
        a = a.get("replayChatItemAction", {}).get("actions", [{}])[0] if "replayChatItemAction" in a else a
        if not isinstance(a, dict):
            continue
        if any(k in a for k in _POLL_ACTIONS) and (state := youtube_state(a, video_id)):
            events.append(state)  # the box above the chat
        rep = a.get("replaceChatItemAction")
        if isinstance(rep, dict) and isinstance(rep.get("replacementItem"), dict) and any(
                k in rep["replacementItem"] for k in _RENDERERS):
            # a held-back message released by YouTube: until now only a placeholder (not shown) stood there
            a = {"addChatItemAction": {"item": rep["replacementItem"]}}
        if "addChatItemAction" in a:
            item = a["addChatItemAction"].get("item") or {}
            kind = next((k for k in item if k in _RENDERERS), None)
            r = item.get(kind) if kind else None
            if not r or not r.get("id"):
                if note := notice(item, video_id):  # whatever else YouTube shows in the chat
                    events.append(note)
                continue
            parts = runs_to_parts((r.get("message") or {}).get("runs"))
            event, value, etext = "", 0.0, ""
            if kind in ("liveChatPaidMessageRenderer", "liveChatPaidStickerRenderer"):  # Super Chat / Sticker
                etext = _text(r.get("purchaseAmountText"))
                event, value = "superchat", parse_amount(etext)
            elif kind == "liveChatMembershipItemRenderer":  # new member or milestone
                event = "member"
                m = re.search(r"(\d+)", _text(r.get("headerPrimaryText")))  # "Member for 12 months"
                value = float(m.group(1)) if m else 1.0
            elif kind == "liveChatSponsorshipsGiftPurchaseAnnouncementRenderer":  # gifted memberships
                header = (r.get("header") or {}).get("liveChatSponsorshipsHeaderRenderer") or {}
                r = {**r, **header}  # author name/ID/badges live in the header
                m = re.search(r"(\d+)", _text(header.get("primaryText")))  # "Gifted 5 … memberships"
                event, value = "gift", float(m.group(1)) if m else 1.0
            if not parts and not event:
                continue
            events.append(ChatMessage(
                platform="youtube",
                channel=video_id,
                user=_text(r.get("authorName")) or "?",
                text="".join(p[1] if p[0] == "text" else p[2] for p in parts),
                parts=parts,
                # only strings: anything else would reach the overlay as invalid JSON (e.g. "msg_id": Infinity)
                msg_id=r["id"] if isinstance(r["id"], str) else None,
                user_id=r.get("authorExternalChannelId") if isinstance(r.get("authorExternalChannelId"), str) else None,
                badges=_badges(r),
                event=event, event_value=value, event_text=etext,
            ))
        # YouTube now sends remove…Action (Nov 2026: 20,000 in one night, mark…AsDeleted not once);
        # the old names stay for replays and older chats.
        elif "markChatItemAsDeletedAction" in a or "removeChatItemAction" in a:
            d = a.get("markChatItemAsDeletedAction") or a.get("removeChatItemAction")
            mid = d.get("targetItemId") if isinstance(d, dict) else None
            if isinstance(mid, str) and mid:
                events.append(Deletion("youtube", msg_id=mid))
        elif "markChatItemsByAuthorAsDeletedAction" in a or "removeChatItemByAuthorAction" in a:
            d = a.get("markChatItemsByAuthorAsDeletedAction") or a.get("removeChatItemByAuthorAction")
            uid = d.get("externalChannelId") if isinstance(d, dict) else None
            if isinstance(uid, str) and uid:
                events.append(Deletion("youtube", user_id=uid))
        elif "replaceChatItemAction" in a:  # a shown message replaced by a placeholder = removed by YouTube
            d = a["replaceChatItemAction"] if isinstance(a["replaceChatItemAction"], dict) else {}
            mid = d.get("targetItemId")
            if (isinstance(mid, str) and mid and isinstance(d.get("replacementItem"), dict)
                    and "liveChatPlaceholderItemRenderer" in d["replacementItem"]):
                events.append(Deletion("youtube", msg_id=mid))
        elif line := chat_command(a, video_id):  # polls, pinned messages
            events.append(line)
    return events


def _check_server(r, what: str) -> None:
    """Rate limit or server error: a network problem (reconnect), not a changed format (pytchat)."""
    if r.status == 429 or r.status >= 500:
        raise aiohttp.ClientError(f"{what} HTTP {r.status}")


MAX_SHOWN = 5000  # message IDs remembered per chat


def first_time(seen: OrderedDict, msg_id: str) -> bool:
    """Notes a shown message; False if it was shown before."""
    if msg_id in seen:
        return False
    seen[msg_id] = None
    while len(seen) > MAX_SHOWN:
        seen.popitem(last=False)
    return True


class InnertubeChat:
    """Reads one live chat until it ends. Raises InnertubeError if YouTube's format changed,
    aiohttp.ClientError/TimeoutError if YouTube can't be reached."""

    def __init__(self, video_id: str, headers: dict, cookies: dict, seen: OrderedDict | None = None) -> None:
        self.video_id = video_id
        self.headers = headers
        self.cookies = cookies
        # shown message IDs; the caller keeps them across reconnects (the page repeats the latest messages)
        self.seen: OrderedDict[str, None] = OrderedDict() if seen is None else seen

    def _new(self, events: list) -> list:
        out = []
        for ev in events:
            mid = getattr(ev, "msg_id", None) if isinstance(ev, ChatMessage) else None
            if mid and not first_time(self.seen, mid):
                continue
            out.append(ev)
        return out

    async def run(self, emit: Emit, on_connected=None, emotes_apply=None) -> None:
        async with aiohttp.ClientSession(
            trust_env=True, headers=self.headers, cookies=self.cookies, timeout=aiohttp.ClientTimeout(total=20)
        ) as s:
            async with s.get(LIVE_CHAT_URL, params={"is_popout": "1", "v": self.video_id}) as r:
                _check_server(r, "live chat page")
                if r.status != 200:
                    raise InnertubeError(f"live chat page HTTP {r.status}")
                page = await r.text()
            # A page or response that no longer has the expected shape must end up as
            # InnertubeError: that is what makes run_youtube fall back to pytchat. A bare
            # KeyError/TypeError would only be retried with this same reader forever.
            try:
                context, token, initial = parse_page(page)
                first = self._new(parse_actions(initial, self.video_id))
            except _SHAPE_ERRORS as e:
                raise InnertubeError(f"unexpected live chat page: {type(e).__name__}: {e}") from e
            for ev in first:
                emit(emotes_apply(ev) if emotes_apply else ev)
            unreachable = unexpected = 0  # failed polls in a row
            while True:
                try:
                    async with s.post(GET_LIVE_CHAT_URL, params={"prettyPrint": "false"},
                                      json={"context": context, "continuation": token}) as r:
                        _check_server(r, "get_live_chat")
                        if r.status != 200:
                            raise InnertubeError(f"get_live_chat HTTP {r.status}")
                        try:
                            data = await r.json(content_type=None)
                        except ValueError as e:
                            raise InnertubeError(f"get_live_chat did not return JSON: {e}") from e
                    try:
                        cont = (data.get("continuationContents") or {}).get("liveChatContinuation")
                        if cont is None:
                            raise ChatEnded
                        token, wait = _continuation(cont.get("continuations"))
                        events = self._new(parse_actions(cont.get("actions") or [], self.video_id))
                    except _SHAPE_ERRORS as e:
                        raise InnertubeError(f"unexpected get_live_chat response: {type(e).__name__}: {e}") from e
                    unreachable = unexpected = 0
                except InnertubeError as e:
                    unexpected += 1
                    if unexpected >= 5:
                        raise InnertubeError(f"get_live_chat keeps failing: {e}") from e
                    log.debug("YouTube InnerTube poll failed (%s), retrying", e)
                    await asyncio.sleep(3)
                    continue
                except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                    unreachable += 1
                    if unreachable >= 5:
                        raise aiohttp.ClientError(f"get_live_chat keeps failing: {type(e).__name__}: {e}") from e
                    log.debug("YouTube InnerTube poll failed (%s), retrying", e)
                    await asyncio.sleep(3)
                    continue
                if on_connected:  # only now: a page that loads while every poll fails must not reset the backoff
                    on_connected()
                    on_connected = None
                for ev in events:
                    emit(emotes_apply(ev) if emotes_apply else ev)
                await asyncio.sleep(min(MAX_WAIT, max(MIN_WAIT, wait)))

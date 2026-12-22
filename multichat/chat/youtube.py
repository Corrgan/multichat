# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""YouTube chat without an API key: our own InnerTube reader, pytchat as fallback.

Input: channel (@handle, channel URL, UC… ID) → the current live stream is found
automatically. Alternatively a video URL/ID.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import time
from collections import OrderedDict

from ..core.constants import BROWSER_UA
from .models import Backoff, ChatMessage, Emit, Part, Status, TTLCache, roles
from .models import with_extra_emotes as _extra
from .youtube_innertube import ChatEnded, InnertubeChat, InnertubeError, NoChat, first_time

log = logging.getLogger("multichat.chat")


YT_POLL = 60  # seconds between "is the channel live?" checks
YT_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept-Language": "en-US,en;q=0.8",
}
# skips the EU cookie consent page (consent.youtube.com)
YT_COOKIES = {"SOCS": "CAI", "CONSENT": "YES+cb"}
_YT_VIDEO_RE = re.compile(r"(?:v=|youtu\.be/|/live/|/shorts/)([\w-]{11})(?![\w-])")
_YT_CHANNEL_RE = re.compile(r"youtube\.com/((?:@|channel/|c/|user/)[^/?#\s]+)")
_YT_CANON_RE = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"')
_YT_TITLE_RE = re.compile(r'<meta name="title" content="([^"]*)"')
_YT_LIVE_RE = re.compile(r'"isLiveNow"\s*:\s*true')


def youtube_target(value: str) -> tuple[str, str]:
    """→ ("video", video_id) or ("channel", channel_url)."""
    v = value.strip()
    m = _YT_VIDEO_RE.search(v)
    if m:
        return "video", m.group(1)
    m = _YT_CHANNEL_RE.search(v)
    if m:
        return "channel", "https://www.youtube.com/" + m.group(1)
    if v.startswith("@"):
        return "channel", "https://www.youtube.com/" + v.split()[0]
    if re.fullmatch(r"UC[\w-]{22}", v):
        return "channel", f"https://www.youtube.com/channel/{v}"
    # A bare 11-character word is ambiguous: video IDs practically always contain a digit, capital, "-" or "_",
    # channel names like "handofblood" are all lowercase letters → treat those as @handle.
    if re.fullmatch(r"[\w-]{11}", v) and re.search(r"[0-9A-Z_-]", v):
        return "video", v
    return "channel", "https://www.youtube.com/@" + v


def youtube_video_id(value: str) -> str:
    kind, target = youtube_target(value)
    return target if kind == "video" else value.strip()


def parse_live_page(page: str) -> tuple[str, str] | None:
    """Parses the /live page of a channel → (video_id, title) or None."""
    m = _YT_CANON_RE.search(page)
    if not m or not _YT_LIVE_RE.search(page):
        return None  # not live (or only a scheduled stream)
    t = _YT_TITLE_RE.search(page)
    return m.group(1), html.unescape(t.group(1)) if t else ""


# "is the channel live?" – chat and video tile check every minute; one answer serves both
LIVE_CACHE = TTLCache(30)


def _get(url: str):
    from curl_cffi import requests as cf  # type: ignore

    return cf.get(url, impersonate="chrome", timeout=20, headers=YT_HEADERS, cookies=YT_COOKIES)


_YT_VIEWERS_RE = re.compile(r'"originalViewCount"\s*:\s*"(\d{1,9})"')
_YT_START_RE = re.compile(r'"startTimestamp"\s*:\s*"([^"]{10,40})"')
LIVE_STARTED: dict[str, str] = {}  # channel URL → start of its live stream as the page states it
LIVE_VIEWERS: dict[str, int] = {}  # channel URL → people watching its live stream ("… watching now")


def live_viewers(page: str) -> int | None:
    """"5,418 watching now" of the live video on a /live page (the counter block marked
    isLive); None if the page doesn't show one."""
    start = 0
    while (i := page.find('"videoViewCountRenderer":{', start)) >= 0:  # not the bare name in renderer lists
        block = page[i:i + 800]
        m = _YT_VIEWERS_RE.search(block) if '"isLive":true' in block else None
        if m:
            return int(m.group(1))
        start = i + 1
    return None


def live_now(channel_url: str) -> tuple[str, str] | None:
    """(video ID, title) of the channel's live stream, None if not live. Blocking; chat and
    video tile share one request (LIVE_CACHE). ValueError if the channel doesn't exist."""

    def load():
        r = _get(channel_url.rstrip("/") + "/live")
        if r.status_code == 404:
            raise ValueError("YouTube channel not found")
        if r.status_code != 200:
            raise RuntimeError(f"YouTube page HTTP {r.status_code}")
        if "consent." in str(r.url):
            raise RuntimeError("YouTube cookie consent page blocks the lookup")
        found = parse_live_page(r.text)
        started = _YT_START_RE.search(r.text) if found else None
        if started:
            LIVE_STARTED[channel_url] = started.group(1)
        else:
            LIVE_STARTED.pop(channel_url, None)
        viewers = live_viewers(r.text) if found else None
        if viewers is not None:
            LIVE_VIEWERS[channel_url] = viewers
        else:
            LIVE_VIEWERS.pop(channel_url, None)
        return found

    return LIVE_CACHE.fetch(channel_url, load)


def video_live_now(video_id: str) -> tuple[str, str] | None:
    """(video ID, title) if this very video is a live stream right now, else None (ended,
    scheduled or an ordinary video). Blocking, cached like live_now()."""
    url = f"https://www.youtube.com/watch?v={video_id}"

    def load():
        r = _get(url)
        if r.status_code != 200:
            raise RuntimeError(f"YouTube page HTTP {r.status_code}")
        if "consent." in str(r.url):
            raise RuntimeError("YouTube cookie consent page blocks the lookup")
        found = parse_live_page(r.text)
        return found if found and found[0] == video_id else None

    return LIVE_CACHE.fetch(url, load)


async def find_live_video(channel_url: str) -> tuple[str, str] | None:
    return await asyncio.to_thread(live_now, channel_url)


def _yt_parts(c) -> list[Part]:
    out: list[Part] = []
    for p in getattr(c, "messageEx", None) or [c.message]:
        if isinstance(p, dict):
            if p.get("url"):
                out.append(("emote", p["url"], p.get("txt", "")))
            else:
                out.append(("text", p.get("txt", ""), ""))
        else:
            out.append(("text", str(p), ""))
    return [p for p in out if p[1]]


def _yt_event(c) -> dict:
    kind = getattr(c, "type", "")
    if kind in ("superChat", "superSticker"):
        amount = str(getattr(c, "amountString", "") or "")
        return {"event": "superchat", "event_value": float(getattr(c, "amountValue", 0) or 0), "event_text": amount}
    if kind == "newSponsor":
        return {"event": "member", "event_value": 1}
    return {}


def chat_reader_mode() -> str:
    """MULTICHAT_YT_CHAT=innertube|pytchat forces a reader; default: InnerTube, pytchat as fallback."""
    mode = os.environ.get("MULTICHAT_YT_CHAT", "auto").lower()
    return mode if mode in ("innertube", "pytchat") else "auto"


MAX_CHATS = 40  # chats whose shown messages are remembered
# (channel field, video ID) → IDs of the messages shown. It outlives run_youtube(): YouTube sends the latest messages
# again on every connect. Per field: two groups can show the same stream through different ones.
_shown: OrderedDict[tuple[str, str], OrderedDict[str, None]] = OrderedDict()


def _shown_ids(value: str, vid: str) -> OrderedDict[str, None]:
    ids = _shown.setdefault((value, vid), OrderedDict())
    _shown.move_to_end((value, vid))
    while len(_shown) > MAX_CHATS:
        _shown.popitem(last=False)
    return ids


async def _read_pytchat(vid: str, emit: Emit, emotes, seen: OrderedDict, connected) -> None:
    """Reads the chat with pytchat until the stream ends."""
    import pytchat  # type: ignore

    # pytchat's default processor is a shared default argument with mutable renderers.
    # Readers can parse concurrently on worker threads and must own their processor state.
    chat = await asyncio.to_thread(
        pytchat.create, video_id=vid, interruptable=False, processor=pytchat.DefaultProcessor()
    )
    try:
        while chat.is_alive():
            items = await asyncio.to_thread(lambda: list(chat.get().sync_items()))
            if connected:  # only now: a chat that never answers must not reset the delays
                connected()
                connected = None
            for c in items:
                msg_id = getattr(c, "id", None)
                if msg_id and not first_time(seen, msg_id):
                    continue
                emit(
                    ChatMessage(
                        platform="youtube",
                        channel=vid,
                        user=c.author.name,
                        text=c.message,
                        parts=_extra(emotes, "youtube", vid, _yt_parts(c)),
                        **_yt_event(c),
                        msg_id=msg_id,
                        user_id=getattr(c.author, "channelId", None),
                        badges=roles(
                            n for n, on in (("owner", getattr(c.author, "isChatOwner", False)),
                                            ("moderator", getattr(c.author, "isChatModerator", False)),
                                            ("member", getattr(c.author, "isChatSponsor", False)),
                                            ("verified", getattr(c.author, "isVerified", False))) if on
                        ),
                    )
                )
            await asyncio.sleep(1)
    finally:
        try:  # stops pytchat's background fetching (also on disconnect)
            chat.terminate()
        except Exception:  # noqa: BLE001, S110 – best-effort cleanup, a failure changes nothing
            pass


async def _read_chat(vid: str, emit: Emit, emotes, connected, seen: OrderedDict | None = None) -> None:
    """Own InnerTube reader; if YouTube's format no longer matches it, pytchat takes over.
    Returns when the chat ends; NoChat if there is none."""
    mode = chat_reader_mode()
    seen = OrderedDict() if seen is None else seen
    if mode != "pytchat":
        def with_emotes(ev):
            if isinstance(ev, ChatMessage):
                ev.parts = _extra(emotes, "youtube", vid, ev.parts)
            return ev

        try:
            await InnertubeChat(vid, YT_HEADERS, YT_COOKIES, seen).run(emit, connected, with_emotes)
            return
        except NoChat:
            raise
        except ChatEnded:
            return
        except InnertubeError as e:
            if mode == "innertube":
                raise
            log.warning("YouTube: own chat reader failed (%s) – falling back to pytchat", e)
    await _read_pytchat(vid, emit, emotes, seen, connected)


def _ended_delay(rounds: int) -> int:
    """15 s, 30 s, 60 s, then every 2 min while a video stays ended, unreachable or without a chat."""
    return min(120, 15 * 2 ** min(rounds, 3))


async def run_youtube(value: str, emit: Emit, status: Status, emotes=None) -> None:
    kind, target = youtube_target(value)
    backoff = Backoff(first=15)
    ended = [0]  # rounds in a row in which the chat of `video` didn't connect
    video = ""
    while True:
        try:
            if kind == "video":
                vid, title = target, ""
            else:
                status("youtube", "looking for live stream …")
                found = await find_live_video(target)
                if not found:
                    nxt = time.strftime("%H:%M", time.localtime(time.time() + YT_POLL))
                    status("youtube", "not live – checking again at {time}", time=nxt)
                    await asyncio.sleep(YT_POLL)
                    continue
                vid, title = found
            if vid != video:
                video, ended[0] = vid, 0
            status("youtube", "connecting …")

            def connected(title=title, vid=vid) -> None:
                if title:
                    status("youtube", "live: {title}", title=title)
                else:
                    status("youtube", "connected ({channel})", channel=vid)
                backoff.connected()
                ended[0] = 0

            no_chat = None
            try:
                await _read_chat(vid, emit, emotes, connected, _shown_ids(value, vid))
            except NoChat as e:
                no_chat = str(e)
            # A finished stream left connected overnight, or a live one whose chat is switched off, used to load the
            # live_chat page every 15 s; grow to 2 min.
            delay = _ended_delay(ended[0])
            ended[0] += 1
            if no_chat:  # YouTube's own words, e.g. "Chat is disabled for this live stream."
                status("youtube", "no live chat: {reason} – checking again in {seconds} s",
                       reason=no_chat.rstrip(".")[:120], seconds=delay)
            elif no_chat is not None and kind == "channel":
                status("youtube", "live, but without a chat – checking again in {seconds} s", seconds=delay)
            elif kind == "video":
                status("youtube", "stream ended or chat unreachable – retrying in {seconds} s", seconds=delay)
            else:
                status("youtube", "stream ended – waiting for the next one")
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("YouTube chat %s: %s", value, e, exc_info=not isinstance(e, ValueError))
            delay = backoff.next()
            status("youtube", "error: {error} – retrying in {seconds} s", error=e, seconds=delay)
            await asyncio.sleep(delay)

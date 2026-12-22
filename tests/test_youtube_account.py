# SPDX-License-Identifier: GPL-3.0-or-later
"""Sending and moderating on YouTube (Data API): what goes over the wire. Only a fake API on a free port."""
import asyncio
import json

import aiohttp
import pytest
from aiohttp import web

from multichat.accounts import ApiError, FileBackend, SecretStore, YouTubeAccount
from multichat.accounts import youtube as yt
from multichat.chat.models import ChatMessage

VIDEO = "https://www.youtube.com/watch?v=abcdefghijk"


class Api:
    """asked: (method, path, query, JSON body) of every request; chats: video ID → live chat ID."""

    def __init__(self):
        self.asked, self.chats, self.refuse = [], {"abcdefghijk": "CHAT-1", "livevideo01": "CHAT-2"}, None
        self.owner = "UC-me"

    async def handle(self, request):
        path, query = request.path.removeprefix("/yt"), dict(request.query)
        body = await request.text()
        self.asked.append((request.method, path, query, json.loads(body) if body else None))
        if self.refuse == (request.method, path):
            return web.json_response({"error": {"message": "The request was refused."}}, status=403)
        if path == "/videos":
            details = {"activeLiveChatId": self.chats[query["id"]]} if query["id"] in self.chats else {}
            return web.json_response({"items": [{"liveStreamingDetails": details, "snippet": {"channelId": self.owner}}]})
        if request.method == "DELETE":
            return web.Response(status=204)
        return web.json_response({"id": f"BAN-{len(self.asked)}"})

    def sent(self, method, path):
        return [(query, body) for m, p, query, body in self.asked if (m, p) == (method, path)]


def with_account(tmp_path, scenario):
    async def run():
        api = Api()
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", api.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        session = aiohttp.ClientSession()
        store = SecretStore("tokens", FileBackend(tmp_path))
        store.replace("youtube", {"access_token": "AT", "expires_at": 9e12, "user_id": "UC-me", "user_name": "Me"})
        acc = YouTubeAccount(store, lambda _p: ("CID", "SECRET"), lambda: session)
        acc.API = f"http://127.0.0.1:{runner.addresses[0][1]}/yt"
        try:
            await scenario(acc, api)
        finally:
            await session.close()
            await runner.cleanup()

    asyncio.run(run())


def message(user="UC-troll", channel=VIDEO):
    return ChatMessage("youtube", channel, "Troll", "spam", msg_id="LCC.m1", user_id=user)


def test_send_and_delete(tmp_path):
    async def scenario(acc, api):
        await acc.send(VIDEO, "hello")
        await acc.send(VIDEO, "again")
        assert api.sent("GET", "/videos") == [({"part": "liveStreamingDetails", "id": "abcdefghijk"}, None)]  # asked once
        assert api.sent("POST", "/liveChat/messages") == [({"part": "snippet"}, {"snippet": {
            "liveChatId": "CHAT-1", "type": "textMessageEvent", "textMessageDetails": {"messageText": text}}})
            for text in ("hello", "again")]
        await acc.delete(message())
        assert api.sent("DELETE", "/liveChat/messages") == [({"id": "LCC.m1"}, None)]

    with_account(tmp_path, scenario)


def test_a_channel_is_resolved_to_its_live_stream(tmp_path, monkeypatch):
    live, looked = [("livevideo01", "title")], []

    async def find(target):
        looked.append(target)
        return live[0] if live else None

    monkeypatch.setattr(yt, "find_live_video", find)

    async def scenario(acc, api):
        await acc.send("@somebody", "hi")
        assert api.sent("POST", "/liveChat/messages")[0][1]["snippet"]["liveChatId"] == "CHAT-2"
        live.clear()
        acc._cache.clear()
        with pytest.raises(ApiError, match="not live"):
            await acc.send("@somebody", "too late")
        assert len(api.sent("POST", "/liveChat/messages")) == 1 and len(looked) == 2

    with_account(tmp_path, scenario)


def test_nothing_is_posted_without_a_live_chat(tmp_path):
    async def scenario(acc, api):
        api.chats.clear()  # the stream is over
        for action in (acc.send(VIDEO, "hi"), acc.ban(message())):
            with pytest.raises(ApiError, match="No active live chat"):
                await action
        assert [m for m, *_ in api.asked] == ["GET", "GET"]  # and the empty answer is not remembered

    with_account(tmp_path, scenario)


def test_timeout_ban_and_unban(tmp_path):
    async def scenario(acc, api):
        await acc.timeout(message("UC-a"), 600)
        await acc.ban(message("UC-b"))
        bans = api.sent("POST", "/liveChat/bans")
        assert [query for query, _ in bans] == [{"part": "snippet"}] * 2
        assert [body["snippet"] for _, body in bans] == [
            {"liveChatId": "CHAT-1", "type": "temporary", "bannedUserDetails": {"channelId": "UC-a"},
             "banDurationSeconds": 600},
            {"liveChatId": "CHAT-1", "type": "permanent", "bannedUserDetails": {"channelId": "UC-b"}}]
        ids = [f"BAN-{i + 1}" for i, a in enumerate(api.asked) if a[:2] == ("POST", "/liveChat/bans")]
        await acc.unban(message("UC-b"))  # each chatter's own ban, not the last one made
        await acc.unban(message("UC-a"))
        assert [query for query, _ in api.sent("DELETE", "/liveChat/bans")] == [{"id": ids[1]}, {"id": ids[0]}]
        with pytest.raises(ApiError, match="only lift bans made in MultiChat"):
            await acc.unban(message("UC-a"))  # already lifted
        assert len(api.sent("DELETE", "/liveChat/bans")) == 2

    with_account(tmp_path, scenario)


def test_a_refused_request_is_an_error_and_an_unban_can_be_tried_again(tmp_path):
    async def scenario(acc, api):
        api.refuse = ("POST", "/liveChat/messages")
        with pytest.raises(ApiError, match=r"YouTube \(403\): The request was refused"):
            await acc.send(VIDEO, "hi")
        await acc.ban(message())
        api.refuse = ("DELETE", "/liveChat/bans")
        with pytest.raises(ApiError, match="refused"):
            await acc.unban(message())
        api.refuse = None
        await acc.unban(message())  # the ban is still known
        assert len(api.sent("DELETE", "/liveChat/bans")) == 2

    with_account(tmp_path, scenario)


def test_moderator_only_known_for_the_own_stream(tmp_path):
    async def scenario(acc, api):
        assert await acc.is_moderator(VIDEO) is True
        api.owner = "UC-somebody-else"
        assert await acc.is_moderator(VIDEO) is None  # not "no": the API doesn't say

    with_account(tmp_path, scenario)

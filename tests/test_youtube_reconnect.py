# SPDX-License-Identifier: GPL-3.0-or-later
"""YouTube over reconnects: messages shown once, a live stream without a chat, an unknown continuation."""
import asyncio
import json
import sys
import types

import pytest
from test_gui import app, window  # noqa: F401 – fixtures

from multichat.chat import youtube
from multichat.chat import youtube_innertube as it

VID = "vid12345678"


def page(contents) -> str:
    return f'var ytInitialData = {json.dumps({"contents": contents})}; "INNERTUBE_CLIENT_VERSION":"2.1"'


def chat_page(*ids, continuations=None) -> str:
    """The live chat page with these messages, as YouTube sends its latest ones on every connect."""
    actions = [{"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {
        "id": i, "authorName": {"simpleText": "Viewer"}, "message": {"runs": [{"text": f"text {i}"}]}}}}} for i in ids]
    return page({"liveChatRenderer": {
        "continuations": continuations or [{"timedContinuationData": {"continuation": "A"}}], "actions": actions}})


class Resp:
    status = 200

    def __init__(self, text="", data=None):
        self._text, self._data = text, data

    async def text(self):
        return self._text

    async def json(self, content_type=None):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def fake_youtube(monkeypatch, pages, polls=()):
    """pages: the chat page of each connect (the last one repeats); polls: the answers of get_live_chat, then
    "no continuation" = the chat has ended. → the requests made"""
    pages, polls, requests = list(pages), list(polls), []

    class Session:
        def __init__(self, **kw):
            pass

        def get(self, *a, **kw):
            requests.append("page")
            return Resp(pages.pop(0) if len(pages) > 1 else pages[0])

        def post(self, *a, **kw):
            requests.append("poll")
            return Resp(data=polls.pop(0) if polls else {})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(it.aiohttp, "ClientSession", Session)
    return requests


def fake_pytchat(monkeypatch, *ids):
    """pytchat that sends these messages on every start and then ends. → its starts"""
    starts = []

    class Chat:
        def __init__(self, **kw):
            starts.append(kw)
            self.alive = True

        def is_alive(self):
            return self.alive

        def get(self):
            self.alive = False
            author = types.SimpleNamespace(name="Viewer", channelId="UC1")
            items = [types.SimpleNamespace(author=author, message=i, messageEx=[i], id=i, type="textMessage") for i in ids]
            return types.SimpleNamespace(sync_items=lambda: items)

        def terminate(self):
            pass

    monkeypatch.setitem(sys.modules, "pytchat", types.SimpleNamespace(create=Chat, DefaultProcessor=object))
    return starts


def read(monkeypatch, value=VID, rounds=1, live=(VID, "Title")):
    """One connection of the window (run_youtube) for some rounds. → (message IDs, statuses, waits between the rounds)"""
    ids, statuses, waits = [], [], []
    real = asyncio.sleep

    async def sleep(seconds):
        if seconds >= 10:  # not the pauses between two polls
            waits.append(seconds)
            if len(waits) >= rounds:
                raise asyncio.CancelledError
        await real(0)

    async def find(_url):
        return live() if callable(live) else live

    with monkeypatch.context() as m:
        m.setattr(youtube, "find_live_video", find)
        m.setattr(youtube.asyncio, "sleep", sleep)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(youtube.run_youtube(value, lambda ev: ids.append(ev.msg_id),
                                            lambda p, t, **kw: statuses.append(t.format(**kw))))
    return ids, statuses, waits


@pytest.mark.parametrize("value", [VID, "@examplechannel"])
def test_reconnect_shows_nothing_twice(monkeypatch, value):
    fake_youtube(monkeypatch, [chat_page("m1", "m2"), chat_page("m1", "m2", "m3")])
    assert read(monkeypatch, value)[0] == ["m1", "m2"]
    assert read(monkeypatch, value)[0] == ["m3"]  # "Reconnect": a new run_youtube(), the page repeats its latest


def test_another_field_with_the_same_stream_shows_everything(monkeypatch):
    fake_youtube(monkeypatch, [chat_page("m1")])
    assert read(monkeypatch, VID)[0] == ["m1"]
    assert read(monkeypatch, "@examplechannel")[0] == ["m1"]  # another group: its own lines


def test_clear_chat_does_not_bring_old_lines_back(window, monkeypatch):
    fake_youtube(monkeypatch, [chat_page("m1")])
    assert read(monkeypatch)[0] == ["m1"]
    window.clear_chat()
    assert read(monkeypatch)[0] == []


def test_pytchat_shows_nothing_twice(monkeypatch):
    monkeypatch.setenv("MULTICHAT_YT_CHAT", "pytchat")
    starts = fake_pytchat(monkeypatch, "m1", "m2")
    assert read(monkeypatch, rounds=2)[0] == ["m1", "m2"]
    assert read(monkeypatch)[0] == []
    assert len(starts) == 3


def test_pytchat_takes_over_without_repeating_our_reader(monkeypatch):
    fake_youtube(monkeypatch, [chat_page("m1"), "<html>a new format</html>"])
    fake_pytchat(monkeypatch, "m1", "m2")
    assert read(monkeypatch, rounds=2)[0] == ["m1", "m2"]


def test_remembered_messages_are_bounded(monkeypatch):
    monkeypatch.setattr(youtube, "MAX_CHATS", 2)
    monkeypatch.setattr(it, "MAX_SHOWN", 3)
    fake_youtube(monkeypatch, [chat_page(*"abcde")])
    for vid in ("vid0000000A", "vid0000000B", "vid0000000C"):
        read(monkeypatch, vid)
    assert [(key[1], list(ids)) for key, ids in youtube._shown.items()] == [
        ("vid0000000B", ["c", "d", "e"]), ("vid0000000C", ["c", "d", "e"])]

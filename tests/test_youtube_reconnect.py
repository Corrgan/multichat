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


DISABLED = page({"messageRenderer": {"text": {"runs": [{"text": "Chat is disabled for this live stream."}]}}})


@pytest.mark.parametrize(("html", "expected"), [
    (DISABLED, "no live chat: Chat is disabled for this live stream – checking again in {} s"),
    (page({}), "live, but without a chat – checking again in {} s"),
], ids=["disabled", "no-reason"])
def test_live_stream_without_a_chat_says_so_and_asks_less_often(monkeypatch, html, expected):
    requests = fake_youtube(monkeypatch, [html])
    ids, statuses, waits = read(monkeypatch, "@examplechannel", rounds=5)
    assert waits == [15, 30, 60, 120, 120] and requests == ["page"] * 5 and not ids
    assert [s for s in statuses if "chat" in s] == [expected.format(n) for n in waits]
    assert not any("stream ended" in s for s in statuses)


def test_fixed_video_without_a_chat_gives_the_reason(monkeypatch):
    fake_youtube(monkeypatch, [DISABLED])
    assert read(monkeypatch, VID)[1][-1] == "no live chat: Chat is disabled for this live stream – checking again in 15 s"


def test_another_stream_or_a_connected_chat_starts_the_delays_over(monkeypatch):
    streams = iter([(VID, "A"), (VID, "A"), ("vid0000000B", "B"), ("vid0000000B", "B"), ("vid0000000B", "B")])
    more = {"continuationContents": {"liveChatContinuation": {"continuations": [
        {"timedContinuationData": {"continuation": "B"}}]}}}
    fake_youtube(monkeypatch, [DISABLED, DISABLED, DISABLED, chat_page("m1"), DISABLED], [more])
    _ids, statuses, waits = read(monkeypatch, "@examplechannel", rounds=5, live=lambda: next(streams))
    assert waits == [15, 30, 15, 15, 30]  # 3rd: another stream, 4th: its chat was switched on, connected and ended
    assert "live: B" in statuses and "stream ended – waiting for the next one" in statuses


def test_pytchat_that_never_answers_does_not_reset_the_delays(monkeypatch):
    monkeypatch.setenv("MULTICHAT_YT_CHAT", "pytchat")
    fake_pytchat(monkeypatch)
    monkeypatch.setattr(sys.modules["pytchat"], "create", lambda **kw: types.SimpleNamespace(
        is_alive=lambda: False, terminate=lambda: None))
    _ids, statuses, waits = read(monkeypatch, VID, rounds=3)
    assert waits == [15, 30, 60] and not any(s.startswith("connected") for s in statuses)


def test_unknown_continuation_switches_to_pytchat(monkeypatch):
    renamed = [{"newKindContinuationData": {"continuation": "B"}}]
    starts = fake_pytchat(monkeypatch, "m1", "m2")
    poll = {"continuationContents": {"liveChatContinuation": {"continuations": renamed}}}
    requests = fake_youtube(monkeypatch, [chat_page("m1")], [poll] * 9)
    ids, statuses, _waits = read(monkeypatch, "@examplechannel")
    assert len(starts) == 1 and requests == ["page"] + ["poll"] * 5  # tried a few times, as for any odd answer
    assert ids == ["m1", "m2"] and "live: Title" in statuses
    fake_youtube(monkeypatch, [chat_page("m3", continuations=renamed)])  # already on the page
    read(monkeypatch, "@examplechannel")
    assert len(starts) == 2


@pytest.mark.parametrize("conts", [None, [], [{}], [{"timedContinuationData": {}}],
                                   [{"playerSeekContinuationData": {"continuation": "x"}}],
                                   [{"liveChatReplayContinuationData": {"continuation": "x"}}]])
def test_no_continuation_or_a_recording_is_the_end(conts):
    with pytest.raises(it.ChatEnded):
        it._continuation(conts)

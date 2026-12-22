# SPDX-License-Identifier: GPL-3.0-or-later
"""Own YouTube chat reader against a fake YouTube, and the fallback to pytchat."""
import asyncio
import json
import sys
import types

import aiohttp
import pytest
from aiohttp import web

from multichat.chat import youtube
from multichat.chat import youtube_innertube as it
from multichat.chat.models import ChatMessage, Deletion


def text_msg(mid, author, runs, channel="UCa"):
    return {"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {
        "id": mid, "authorName": {"simpleText": author}, "authorExternalChannelId": channel,
        "message": {"runs": runs}}}}}


INITIAL = {
    "contents": {"liveChatRenderer": {
        "continuations": [{"invalidationContinuationData": {"continuation": "TOP", "timeoutMs": 10000}}],
        "header": {"liveChatHeaderRenderer": {"viewSelector": {"sortFilterSubMenuRenderer": {"subMenuItems": [
            {"title": "Top chat", "continuation": {"reloadContinuationData": {"continuation": "TOP"}}},
            {"title": "Live chat", "continuation": {"reloadContinuationData": {"continuation": "ALL"}}},
        ]}}}},
        "actions": [text_msg("m1", "Alice", [{"text": "hello "}, {"emoji": {
            "emojiId": "UCx/abc", "shortcuts": [":wave:"], "isCustomEmoji": True,
            "image": {"thumbnails": [{"url": "https://yt3.example/e1=w24"}, {"url": "https://yt3.example/e1=w48"}]}}}])],
    }}
}
PAGE = ('<html><script>ytcfg.set({"INNERTUBE_API_KEY":"KEY","INNERTUBE_CLIENT_VERSION":"2.20261101.00.00",'
        '"VISITOR_DATA":"VD"});</script><script>window["ytInitialData"] = ' + json.dumps(INITIAL) + ';</script></html>')


def test_parse_page_prefers_live_chat():
    context, token, actions = it.parse_page(PAGE)
    assert token == "ALL" and context["client"]["clientVersion"] == "2.20261101.00.00"
    assert context["client"]["visitorData"] == "VD" and len(actions) == 1


def test_parse_actions():
    actions = [
        text_msg("m2", "Bob", [{"text": "hi "}, {"emoji": {"emojiId": "😀", "shortcuts": [":grin:"]}}]),
        {"addChatItemAction": {"item": {"liveChatPaidMessageRenderer": {
            "id": "p1", "authorName": {"simpleText": "Rich"}, "authorExternalChannelId": "UCr",
            "purchaseAmountText": {"simpleText": "€5.00"}, "message": {"runs": [{"text": "gg"}]}}}}},
        {"markChatItemAsDeletedAction": {"targetItemId": "m2"}},
        {"markChatItemsByAuthorAsDeletedAction": {"externalChannelId": "UCbad"}},
        {"addChatItemAction": {"item": {"liveChatViewerEngagementMessageRenderer": {"id": "x"}}}},
        {"addLiveChatTickerItemAction": {}},
        {"addChatItemAction": {"item": {"liveChatPaidStickerRenderer": {
            "id": "s1", "authorName": {"simpleText": "Sticky"}, "purchaseAmountText": {"simpleText": "$2.00"}}}}},
        {"addChatItemAction": {"item": {"liveChatMembershipItemRenderer": {
            "id": "mm", "authorName": {"simpleText": "Loyal"}, "headerPrimaryText": {"runs": [{"text": "Member for "},
                                                                                         {"text": "12"}, {"text": " months"}]}}}}},
        {"addChatItemAction": {"item": {"liveChatSponsorshipsGiftPurchaseAnnouncementRenderer": {
            "id": "g1", "authorExternalChannelId": "UCg", "header": {"liveChatSponsorshipsHeaderRenderer": {
                "authorName": {"simpleText": "Giver"}, "primaryText": {"runs": [{"text": "Gifted "}, {"text": "5"},
                                                                                {"text": " memberships"}]}}}}}}},
    ]
    ev = it.parse_actions(actions, "vid")
    assert isinstance(ev[0], ChatMessage) and ev[0].text == "hi 😀" and ev[0].user_id == "UCa"
    assert ev[1].text == "gg" and ev[1].user == "Rich"
    assert (ev[1].event, ev[1].event_value, ev[1].event_text) == ("superchat", 5.0, "€5.00")
    assert isinstance(ev[2], Deletion) and ev[2].msg_id == "m2"
    assert isinstance(ev[3], Deletion) and ev[3].user_id == "UCbad"
    sticker, member, gift = ev[4:]
    assert sticker.event == "superchat" and sticker.event_value == 2.0 and sticker.parts == []
    assert (member.event, member.event_value) == ("member", 12.0)
    assert (gift.user, gift.event, gift.event_value, gift.user_id) == ("Giver", "gift", 5.0, "UCg")
    assert len(ev) == 7


def test_reader_against_fake_youtube(monkeypatch, free_port):
    port = free_port()
    polls = []

    async def page(req):
        assert req.query["v"] == "vid12345678"
        return web.Response(text=PAGE, content_type="text/html")

    async def get_live_chat(req):
        body = await req.json()
        polls.append(body["continuation"])
        if len(polls) == 1:
            return web.json_response({"continuationContents": {"liveChatContinuation": {
                "continuations": [{"timedContinuationData": {"continuation": "NEXT", "timeoutMs": 100}}],
                "actions": [text_msg("m1", "Alice", [{"text": "dup"}]),  # already seen → skipped
                            text_msg("m3", "Carol", [{"text": "new"}])]}}})
        return web.json_response({"responseContext": {}})  # no continuation → stream ended

    async def run():
        app = web.Application()
        app.router.add_get("/live_chat", page)
        app.router.add_post("/get_live_chat", get_live_chat)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        monkeypatch.setattr(it, "LIVE_CHAT_URL", f"http://127.0.0.1:{port}/live_chat")
        monkeypatch.setattr(it, "GET_LIVE_CHAT_URL", f"http://127.0.0.1:{port}/get_live_chat")
        got, connected = [], []
        try:
            await youtube._read_chat("vid12345678", got.append, None, lambda: connected.append(1))
        finally:
            await runner.cleanup()
        return got, connected

    got, connected = asyncio.run(run())
    assert connected == [1] and polls == ["ALL", "NEXT"]
    assert [m.user for m in got] == ["Alice", "Carol"]
    assert got[0].parts[1] == ("emote", "https://yt3.example/e1=w48", ":wave:")


def test_falls_back_to_pytchat(monkeypatch):
    async def broken(self, emit, on_connected=None, emotes_apply=None):
        raise it.InnertubeError("ytInitialData not found on the live chat page")

    used = []

    class FakeChat:
        def is_alive(self):
            return not used

        def get(self):
            used.append(1)
            item = types.SimpleNamespace(author=types.SimpleNamespace(name="Viewer", channelId="UC1"),
                                         message="via pytchat", messageEx=["via pytchat"], id="p", type="textMessage")
            return types.SimpleNamespace(sync_items=lambda: [item])

        def terminate(self):
            pass

    monkeypatch.delenv("MULTICHAT_YT_CHAT", raising=False)
    monkeypatch.setattr(it.InnertubeChat, "run", broken)
    monkeypatch.setitem(sys.modules, "pytchat", types.SimpleNamespace(create=lambda **kw: FakeChat(), DefaultProcessor=object))
    got = []
    asyncio.run(youtube._read_chat("vid12345678", got.append, None, lambda: None))
    assert [m.text for m in got] == ["via pytchat"]


def test_changed_response_shape_falls_back_to_pytchat(monkeypatch, free_port):
    """YouTube answers in a shape the reader doesn't know (here: a list, and an action that
    is no dict): that must become InnertubeError → pytchat takes over, instead of the same
    reader being retried forever with a KeyError/AttributeError."""
    port = free_port()
    import sys
    import types

    polls = []

    async def page(req):
        return web.Response(text=PAGE, content_type="text/html")

    async def get_live_chat(req):
        polls.append(1)
        return web.json_response([{"unexpected": True}])  # not an object any more

    class FakeChat:
        def is_alive(self):
            return False

        def terminate(self):
            pass

    created = []

    async def fast_sleep(_s, _real=asyncio.sleep):
        await _real(0)

    async def run():
        app = web.Application()
        app.router.add_get("/live_chat", page)
        app.router.add_post("/get_live_chat", get_live_chat)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        monkeypatch.setattr(it, "LIVE_CHAT_URL", f"http://127.0.0.1:{port}/live_chat")
        monkeypatch.setattr(it, "GET_LIVE_CHAT_URL", f"http://127.0.0.1:{port}/get_live_chat")
        monkeypatch.setattr(it.asyncio, "sleep", fast_sleep)
        monkeypatch.delenv("MULTICHAT_YT_CHAT", raising=False)
        monkeypatch.setitem(sys.modules, "pytchat", types.SimpleNamespace(
            create=lambda **kw: created.append(kw) or FakeChat(), DefaultProcessor=object))
        try:
            await youtube._read_chat("vid12345678", lambda ev: None, None, lambda: None)
        finally:
            await runner.cleanup()

    asyncio.run(run())
    assert len(polls) == 5 and len(created) == 1  # gave up after 5 tries, pytchat was started


class _Resp:
    def __init__(self, status=200, data=None):
        self.status, self.data = status, data

    async def text(self):
        return PAGE

    async def json(self, content_type=None):
        return self.data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _run_offline(monkeypatch, post, rounds=3, page_status=200):
    """run_youtube against a fake session and clock: every failing request takes 20 s.
    → (reconnect delays, pytchat starts, messages, statuses)"""
    from multichat.chat import models

    now, delays, created, got, statuses = [1000.0], [], [], [], []
    monkeypatch.setattr(models, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(models.random, "uniform", lambda a, b: 1.0)
    monkeypatch.delenv("MULTICHAT_YT_CHAT", raising=False)

    class Session:
        def __init__(self, **kw):
            pass

        def get(self, *a, **kw):
            return _Resp(page_status)

        def post(self, *a, **kw):
            try:
                return post()
            except BaseException:
                now[0] += 20
                raise

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FakeChat:
        def is_alive(self):
            return False

        def terminate(self):
            pass

    async def fake_sleep(seconds, _real=asyncio.sleep):
        if statuses and statuses[-1].startswith(("error:", "stream ended")):
            delays.append(seconds)
            if len(delays) >= rounds:
                raise asyncio.CancelledError
        await _real(0)

    monkeypatch.setattr(it.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(it.asyncio, "sleep", fake_sleep)
    monkeypatch.setitem(sys.modules, "pytchat", types.SimpleNamespace(
        create=lambda **kw: created.append(kw) or FakeChat(), DefaultProcessor=object))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(youtube.run_youtube("vid12345678", got.append, lambda p, t, **kw: statuses.append(t.format(**kw))))
    return delays, len(created), got, statuses


def _raise(exc):
    def post():
        raise exc
    return post


@pytest.mark.parametrize("post", [
    _raise(aiohttp.ClientConnectionError("gone")),
    _raise(asyncio.TimeoutError()),
    lambda: _Resp(503),
    lambda: _Resp(429),
], ids=["connection", "timeout", "503", "429"])
def test_network_and_server_errors_reconnect_with_growing_delays(monkeypatch, post):
    delays, pytchat, got, _statuses = _run_offline(monkeypatch, post)
    assert pytchat == 0
    assert delays == [15, 30, 60]
    assert [m.user for m in got] == ["Alice"]  # the page repeats it on every reconnect: shown once


@pytest.mark.parametrize("status", [503, 429])
def test_page_server_error_does_not_switch_to_pytchat(monkeypatch, status):
    delays, pytchat, _got, _statuses = _run_offline(monkeypatch, None, page_status=status)
    assert pytchat == 0 and delays == [15, 30, 60]


def test_unexpected_status_still_switches_to_pytchat(monkeypatch):
    _delays, pytchat, _got, _statuses = _run_offline(monkeypatch, lambda: _Resp(404), rounds=1)
    assert pytchat == 1


@pytest.mark.parametrize("after", [1, 5], ids=["between-polls", "between-reconnects"])
def test_disconnect_takes_effect_while_waiting(monkeypatch, after):
    """Cancelling during the retry pause or the reconnect delay ends the reader at once."""
    monkeypatch.delenv("MULTICHAT_YT_CHAT", raising=False)
    posts, waits = [], []

    class Session:
        def __init__(self, **kw):
            pass

        def get(self, *a, **kw):
            return _Resp()

        def post(self, *a, **kw):
            posts.append(1)
            raise aiohttp.ClientConnectionError("gone")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    async def run():
        real, waiting = asyncio.sleep, asyncio.Event()

        async def sleep(seconds):
            waits.append(seconds)
            if len(waits) >= (1 if after == 1 else 5):  # 4 retry pauses, then the reconnect delay
                waiting.set()
                await real(3600)
            await real(0)

        monkeypatch.setattr(it.aiohttp, "ClientSession", Session)
        monkeypatch.setattr(it.asyncio, "sleep", sleep)
        task = asyncio.ensure_future(youtube.run_youtube("vid12345678", lambda ev: None, lambda p, t, **kw: None))
        await asyncio.wait_for(waiting.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)

    asyncio.run(run())
    assert (len(posts), waits[-1] > 3) == ((1, False) if after == 1 else (5, True))


def test_broken_page_shape_is_an_innertube_error():
    import pytest

    page = 'var ytInitialData = {"contents": {"liveChatRenderer": {"continuations": "oops"}}}; "INNERTUBE_CLIENT_VERSION":"2.1"'
    chat = it.InnertubeChat("vid12345678", {}, {})

    class Resp:
        status = 200

        async def text(self):
            return page

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Session:
        def __init__(self, **kw):
            pass

        def get(self, *a, **kw):
            return Resp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    real = it.aiohttp.ClientSession
    it.aiohttp.ClientSession = Session
    try:
        with pytest.raises(it.InnertubeError, match="unexpected live chat page"):
            asyncio.run(chat.run(lambda ev: None))
    finally:
        it.aiohttp.ClientSession = real


def test_parse_actions_current_deletion_actions():
    """Real shapes from a night of 248 live chats (Nov 2026): YouTube deletes with remove…Action,
    the old mark…AsDeleted names did not appear once – deleted messages stayed visible; messages
    YouTube held back and released later (placeholder → replaceChatItemAction) never showed."""
    ctp = {"clickTrackingParams": "CAEQl98BIhMIguy0lKaRmAMVDT2XCB3cliJ1ygEElORRXA=="}
    actions = [
        {**ctp, "removeChatItemAction": {"targetItemId": "ChwKGkNMSHJ0SXlta1pnREZjN0RQd1FkOWp3V3Rn"}},
        {**ctp, "removeChatItemByAuthorAction": {"externalChannelId": "UCHYn2SAkNrPpZQrisot5w7Q"}},
        {**ctp, "replaceChatItemAction": {"targetItemId": "held", "replacementItem": {
            "liveChatPlaceholderItemRenderer": {"id": "held", "timestampUsec": "1794997198849711"}}}},
        # a held-back message released: the placeholder (never shown) becomes the real message
        {**ctp, "replaceChatItemAction": {"targetItemId": "freed", "replacementItem": {"liveChatTextMessageRenderer": {
            "id": "freed", "message": {"runs": [{"text": "finally"}]}, "authorName": {"simpleText": "@late"},
            "authorExternalChannelId": "UClate"}}}},
        {"removeChatItemAction": {"targetItemId": 5}},  # not a string: ignored
        {"removeChatItemByAuthorAction": "broken"},
        {"replaceChatItemAction": None},
    ]
    ev = it.parse_actions(actions, "vid")
    assert [(type(e), e.msg_id, e.user_id) for e in ev] == [
        (Deletion, "ChwKGkNMSHJ0SXlta1pnREZjN0RQd1FkOWp3V3Rn", None),
        (Deletion, None, "UCHYn2SAkNrPpZQrisot5w7Q"),
        (Deletion, "held", None),
        (ChatMessage, "freed", "UClate"),
    ]
    assert (ev[3].user, ev[3].text) == ("@late", "finally")


def test_parse_actions_gifts_polls_and_pinned_messages():
    """Shapes from a Nov 2026 capture: gifts (giftMessageViewModel, 42,000 a night), a poll from
    start to end (one update per vote), a pinned message, the auto-generated chat summary."""
    from multichat.chat import alerts

    def poll(percent=None):
        return {"choices": [{"text": {"runs": [{"text": c}]}, "selected": False,
                             **({"votePercentage": {"simpleText": p}} if p else {})}
                            for c, p in zip(("Mustang", "Porsche GT3 RS"), percent or ("", ""))],
                "liveChatPollId": "poll1",
                "header": {"pollHeaderRenderer": {"pollQuestion": {"runs": [{"text": "Acordar o Renato com qual carro? "}]},
                                                  "liveChatPollType": "LIVE_CHAT_POLL_TYPE_CREATOR"}}}

    actions = [
        {"addChatItemAction": {"item": {"giftMessageViewModel": {
            "text": {"content": "sent Star", "styleRuns": [{"startIndex": 0, "length": 9}]},
            "authorName": {"content": "@syedmustafa3639 "}, "id": "gift1",
            "giftImageA11yLabel": "@syedmustafa3639 sent a gift, Star"}}}},
        {"showLiveChatActionPanelAction": {"panelToShow": {"liveChatActionPanelRenderer": {
            "contents": {"pollRenderer": poll()}, "id": "poll1", "targetId": "live-chat-action-panel"}}}},
        {"addBannerToLiveChatCommand": {"bannerRenderer": {"liveChatBannerRenderer": {
            "contents": {"pollRenderer": poll()}, "actionId": "poll1"}}}},  # the same poll as a banner: no 2nd line
        {"updateLiveChatPollAction": {"pollToUpdate": {"pollRenderer": poll(("30%", "70%"))}}},
        {"updateLiveChatPollAction": {"pollToUpdate": {"pollRenderer": poll(("24%", "76%"))}}},
        {"closeLiveChatActionPanelAction": {"targetPanelId": "poll1", "skipOnDismissCommand": True}},
        {"removeBannerForLiveChatCommand": {"targetActionId": "poll1"}},  # ended already: no 2nd line
        {"addBannerToLiveChatCommand": {"bannerRenderer": {"liveChatBannerRenderer": {
            "header": {"liveChatBannerHeaderRenderer": {"text": {"runs": [{"text": "Pinned by "}, {"text": "@IGN"}]}}},
            "contents": {"liveChatTextMessageRenderer": {"message": {"runs": [{"text": "Questions after the show"}]},
                                                         "authorName": {"simpleText": "@IGN"}}},
            "actionId": "pin1"}}}},
        {"addBannerToLiveChatCommand": {"bannerRenderer": {"liveChatBannerRenderer": {
            "contents": {"liveChatTextMessageRenderer": {"message": {"runs": [{"text": "Questions after the show"}]},
                                                         "authorName": {"simpleText": "@IGN"}}},
            "actionId": "pin1"}}}},  # sent again (reconnect): shown once
        {"addBannerToLiveChatCommand": {"bannerRenderer": {"liveChatBannerRenderer": {
            "contents": {"liveChatBannerChatSummaryRenderer": {"chatSummary": {"runs": [{"text": "Chat summary"}]}}},
            "actionId": "sum1"}}}},
        {"updateLiveChatPollAction": "broken"},
        {"closeLiveChatActionPanelAction": {"targetPanelId": 7}},
    ]
    ev = [e for e in it.parse_actions(actions, "vid") if isinstance(e, ChatMessage)]  # without the box's PollStates
    assert [(m.user, alerts.headline(m), m.text) for m in ev] == [
        ("@syedmustafa3639", "@syedmustafa3639 sent Star", ""),
        ("YouTube", "Poll: Acordar o Renato com qual carro? – Mustang / Porsche GT3 RS", ""),
        ("YouTube", "Poll ended: Acordar o Renato com qual carro?", "Mustang 24% · Porsche GT3 RS 76%"),
        ("@IGN", "Pinned message", "Questions after the show"),
    ]

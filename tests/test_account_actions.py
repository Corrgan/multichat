# SPDX-License-Identifier: GPL-3.0-or-later
"""A message Twitch drops, and lifting a ban on Twitch and Kick. Only the request is replaced."""
import asyncio

import pytest

from multichat.accounts import ApiError, FileBackend, SecretStore, TwitchAccount
from multichat.chat.models import ChatMessage
from multichat.platforms.kick.account import KickAccount


def account(cls, tmp_path, answers):
    """answers: (method, path) → response; acc.asked: (method, path, params, json) of each request."""
    store = SecretStore("tokens", FileBackend(tmp_path))
    store.replace(cls.platform, {"access_token": "AT", "expires_at": 9e12, "user_id": "1", "user_name": "Me"})
    acc = cls(store, lambda _p: ("CID", "SECRET"), lambda: None)
    acc.asked = []

    async def request(method, url, params=None, json=None):
        path = url.removeprefix(acc.API)
        acc.asked.append((method, path, params, json))
        return answers.get((method, path))

    acc.request = request
    return acc


@pytest.mark.parametrize(("sent", "error"), [
    ({"is_sent": True}, None),
    ({"is_sent": False, "drop_reason": {"code": "msg_rejected", "message": "Held by AutoMod"}},
     "Twitch dropped the message: Held by AutoMod"),
    ({"is_sent": False, "drop_reason": None}, "Twitch dropped the message"),
])
def test_a_message_twitch_drops_is_an_error(tmp_path, sent, error):
    """Twitch answers 200 to a message it doesn't post."""
    acc = account(TwitchAccount, tmp_path, {("GET", "/users"): {"data": [{"id": "999"}]},
                                            ("POST", "/chat/messages"): {"data": [sent]}})
    if error is None:
        asyncio.run(acc.send("somechannel", "hello"))
    else:
        with pytest.raises(ApiError, match=error):
            asyncio.run(acc.send("somechannel", "hello"))


def test_twitch_unban(tmp_path):
    acc = account(TwitchAccount, tmp_path, {("GET", "/users"): {"data": [{"id": "999"}]}})
    asyncio.run(acc.unban(ChatMessage("twitch", "somechannel", "Troll", "x", user_id="666")))
    assert acc.asked[-1] == ("DELETE", "/moderation/bans",
                             {"broadcaster_id": "999", "moderator_id": "1", "user_id": "666"}, None)


def test_kick_unban(tmp_path):
    acc = account(KickAccount, tmp_path, {("GET", "/channels"): {"data": [{"broadcaster_user_id": 555}]}})
    asyncio.run(acc.unban(ChatMessage("kick", "somechannel", "Troll", "x", user_id="88")))
    assert acc.asked[-1] == ("DELETE", "/moderation/bans", None, {"broadcaster_user_id": 555, "user_id": 88})


def test_an_unknown_kick_channel_moderates_nobody(tmp_path):
    acc = account(KickAccount, tmp_path, {("GET", "/channels"): {"data": []}})
    with pytest.raises(ApiError, match="Kick channel “nobody” not found"):
        asyncio.run(acc.ban(ChatMessage("kick", "nobody", "Troll", "x", user_id="88")))
    assert [a[0] for a in acc.asked] == ["GET"]

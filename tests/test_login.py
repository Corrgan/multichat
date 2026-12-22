# SPDX-License-Identifier: GPL-3.0-or-later
"""Logins that end, stay or fail halfway: token renewal, the browser login, logout. Only fake platforms."""
import asyncio
import json
import socket
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

import aiohttp
import pytest
from aiohttp import web
from test_moderation_context import app, wait_for, window  # noqa: F401 – shared fixtures

from multichat.accounts import FileBackend, SecretStore, TwitchAccount, YouTubeAccount, oauth
from multichat.platforms.kick.account import KickAccount

ACCOUNTS = {"twitch": TwitchAccount, "kick": KickAccount, "youtube": YouTubeAccount}


class Platform:
    """A fake token endpoint: `answer` = (status, body) of the next requests; asked: their form data."""

    def __init__(self):
        self.answer = (200, {"access_token": "NEW", "refresh_token": "NEW_RT", "expires_in": 3600})
        self.asked = []
        self.api = {}  # path → handler

    async def __aenter__(self):
        async def token(request):
            self.asked.append(dict(await request.post()))
            status, body = self.answer
            return web.Response(status=status, text=body if isinstance(body, str) else json.dumps(body))

        async def other(request):
            return await self.api[request.path](request)

        application = web.Application()
        application.router.add_post("/token", token)
        application.router.add_route("*", "/{path:.*}", other)
        self.runner = web.AppRunner(application, shutdown_timeout=0.1)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{self.runner.addresses[0][1]}"
        self.session = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *_exc):
        await self.session.close()
        await self.runner.cleanup()

    def account(self, tmp_path, platform="twitch", secret="SECRET"):
        """An account whose access token has run out."""
        store = SecretStore("tokens", FileBackend(tmp_path))
        store.replace(platform, {"access_token": "OLD", "refresh_token": "RT", "expires_at": 0,
                                 "user_id": "1", "user_name": "Me"})
        self.creds = ["CID", secret]
        acc = ACCOUNTS[platform](store, lambda _p: tuple(self.creds), lambda: self.session)
        acc.token_url = self.url + "/token"
        acc.told = []
        acc.on_trouble = acc.told.append
        return acc


@pytest.mark.parametrize(("platform", "status", "body"), [
    ("youtube", 400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}),
    ("kick", 401, {"error": "invalid_grant"}),
    ("twitch", 400, {"error": "Bad Request", "status": 400, "message": "Invalid refresh token"}),
    ("twitch", 401, {"status": 401, "message": "Invalid refresh token"}),
])
def test_a_rejected_refresh_token_logs_out(tmp_path, platform, status, body):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path, platform)
            p.answer = status, body
            with pytest.raises(oauth.ApiError, match="session expired"):
                await acc.request("GET", p.url)
            assert not acc.logged_in

    asyncio.run(run())


@pytest.mark.parametrize(("platform", "status", "body", "text"), [
    ("youtube", 401, {"error": "invalid_client", "error_description": "The OAuth client was not found."}, "client ID or secret"),
    ("youtube", 401, {"error": "unauthorized_client"}, "client ID or secret"),
    ("twitch", 400, {"status": 400, "message": "invalid client"}, "client ID or secret"),
    ("twitch", 403, {"status": 403, "message": "invalid client secret"}, "client ID or secret"),
    ("kick", 400, {"error": "Invalid request"}, "could not be renewed"),
    ("kick", 401, "[1]", "could not be renewed"),
    ("twitch", 503, "<html>unavailable</html>", "could not be renewed"),
])
def test_any_other_refusal_keeps_the_login_and_tells_once(tmp_path, platform, status, body, text):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path, platform)
            p.answer = status, body
            for _ in range(3):
                with pytest.raises(oauth.ApiError, match=text) as e:
                    await acc.request("GET", p.url)
                assert e.value.status is None  # 401/403 would be taken for a missing permission
            assert acc.logged_in and acc.tokens["refresh_token"] == "RT"
            assert len(acc.told) == 1 and text in acc.told[0]
            assert len(p.asked) == (3 if status >= 500 else 1)  # a refusal isn't asked for again at once …
            p.creds[1] = "CORRECTED"  # … unless the app data was corrected
            p.answer = Platform().answer
            await acc._refresh("OLD")
            assert acc.tokens["access_token"] == "NEW" and p.asked[-1]["client_secret"] == "CORRECTED"

    asyncio.run(run())


def test_no_network_keeps_the_login_and_tells_it(tmp_path):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            acc.token_url = "http://127.0.0.1:9/token"  # closed port
            for _ in range(2):
                with pytest.raises(aiohttp.ClientError):
                    await acc.request("GET", p.url)
            assert acc.logged_in and len(acc.told) == 1

    asyncio.run(run())


def _log_in(w, platform, **values):
    w.accounts[platform].store.replace(platform, {
        "access_token": "OLD", "refresh_token": "RT", "expires_at": 0, "user_id": "1", "user_name": "Me", **values})
    w.refresh_accounts()


def _token_answer(monkeypatch, acc, status, body):
    """The platform's token endpoint answers this (real _token_request, only the HTTP reply is replaced)."""
    class Reply:
        async def __aenter__(self):
            self.status = status
            return self

        async def __aexit__(self, *_exc):
            pass

        async def text(self):
            return json.dumps(body)

    class Session:
        def post(self, *_args, **_kw):
            return Reply()

    monkeypatch.setattr(acc, "_session", Session)


def test_a_kept_login_is_told_in_the_status_bar(window, app, monkeypatch):
    w = window
    _log_in(w, "kick")
    acc = w.accounts["kick"]
    _token_answer(monkeypatch, acc, 401, {"error": "invalid_client"})
    w.run(acc.request("GET", "http://127.0.0.1:9"), quiet=True)  # background work: nobody waits for it
    wait_for(app, lambda: "client ID or secret" in w.statusBar().currentMessage())
    assert acc.logged_in


def test_a_login_ended_by_the_platform_in_the_background_is_visible(window, app, monkeypatch):
    w = window
    _log_in(w, "twitch")
    _log_in(w, "kick", expires_at=9e12)
    for p in ("twitch", "kick"):
        w.panels[0].rows[p].edit.setText("chan")
    w.target.setCurrentIndex(w.target.findData("twitch:chan"))
    w.input.setText("for twitch only")
    generation = w.mod._account_gen.get("twitch", 0)
    acc = w.accounts["twitch"]
    monkeypatch.setattr(acc, "request", TwitchAccount.request.__get__(acc))  # not the fixture's
    _token_answer(monkeypatch, acc, 400, {"status": 400, "message": "Invalid refresh token"})
    sent = []

    async def send_to(platform, channel, text):
        sent.append(platform)

    monkeypatch.setattr(w, "send_to", send_to)
    w.run(acc.live_info(["chan"]), quiet=True)  # background work: nobody waits for it
    wait_for(app, lambda: "session expired" in w.statusBar().currentMessage())
    assert w.statusBar().currentMessage().startswith("Twitch") and not acc.logged_in
    assert [w.target.itemText(i) for i in range(w.target.count())] == ["Kick"]
    assert w.accounts_menu.actions()[0].text() == "Log in to Twitch …"
    assert w.mod._account_gen["twitch"] == generation + 1
    # the group's own choice waits for Twitch – nothing goes to Kick instead, the text stays
    assert w.target.currentIndex() == -1 and w.target.placeholderText() == "No target chosen"
    w.send()
    app.processEvents()
    assert sent == [] and w.input.text() == "for twitch only"
    _log_in(w, "twitch", expires_at=9e12)
    assert w.target.currentData() == "twitch:chan"


def test_a_late_notice_does_not_disturb_a_new_login(window, app):
    w = window
    _log_in(w, "kick", expires_at=9e12)  # logged in again before the notice reached the window
    w.bridge.account_lost.emit("kick")
    app.processEvents()
    assert "expired" not in w.statusBar().currentMessage() and not w.mod._account_gen.get("kick")


def _browser(monkeypatch, pages=None):
    """The user confirms at once; pages: what the browser shows (status, text)."""
    def confirm(url):
        state = parse_qs(urlparse(url).query)["state"][0]
        try:
            with urlopen(f"{oauth.REDIRECT_URI}?code=CODE&state={state}", timeout=10) as r:
                page = r.status, r.read().decode()
        except HTTPError as e:
            page = e.code, e.read().decode()
        except OSError as e:
            page = 0, str(e)
        if pages is not None:
            pages.append(page)
        return True

    monkeypatch.setattr(oauth.webbrowser, "open", confirm)


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("how", ["cancelled", "error", "rejected"])
def test_a_login_that_stops_halfway_changes_nothing(tmp_path, monkeypatch, before, how):
    """Between the token and whoami: another login takes over, the app closes, the platform fails."""
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            if not before:
                acc.logout()
            stored = acc.tokens
            _browser(monkeypatch)
            entered = asyncio.Event()
            used, meanwhile = [], []

            async def users(request):
                used.append(request.headers["Authorization"])
                meanwhile.append(acc.tokens)
                entered.set()
                if how == "cancelled":
                    await asyncio.sleep(30)
                return web.json_response({"message": "no"}, status=401 if how == "rejected" else 500)

            p.api["/helix/users"] = users
            acc.API = p.url + "/helix"
            login = asyncio.ensure_future(acc.login())
            await asyncio.wait_for(entered.wait(), 10)
            if how == "cancelled":
                login.cancel()
            await asyncio.wait([login])
            assert login.cancelled() if how == "cancelled" else isinstance(login.exception(), oauth.ApiError)
            assert used == ["Bearer NEW"] and [d["grant_type"] for d in p.asked] == ["authorization_code"]
            assert acc.tokens == stored and acc.logged_in is before
            assert meanwhile == [stored]  # not even for a moment: the app could be killed there
            assert SecretStore("tokens", FileBackend(tmp_path)).get("twitch") == stored
            await acc._refresh("OLD") if before else None  # the earlier login still works
            assert acc.tokens.get("user_name", "") == ("Me" if before else "")

    asyncio.run(run())


def test_the_login_timeout_does_not_wait_for_the_browser(tmp_path, monkeypatch):
    """$BROWSER may be a program that stays in the foreground until it is closed."""
    closed = threading.Event()
    monkeypatch.setattr(oauth.webbrowser, "open", lambda _url: closed.wait(20))
    monkeypatch.setattr(oauth, "LOGIN_TIMEOUT", 0.3)

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            acc.show_url = acc.told.append
            start = time.monotonic()
            with pytest.raises(oauth.ApiError, match="timed out"):
                await acc.login()
            assert time.monotonic() - start < 5
            assert acc.told == []  # a browser is open – no link to show

    try:
        asyncio.run(run())
    finally:
        closed.set()


@pytest.mark.parametrize("failure", [lambda _url: False, lambda _url: 1 / 0])
def test_without_a_browser_the_link_is_shown_and_the_login_goes_on(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(oauth.webbrowser, "open", failure)

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)

            async def users(_request):
                return web.json_response({"data": [{"id": "2", "display_name": "Other"}]})

            p.api["/helix/users"] = users
            acc.API = p.url + "/helix"
            shown = asyncio.get_running_loop().create_future()
            acc.show_url = shown.set_result
            login = asyncio.ensure_future(acc.login())
            state = parse_qs(urlparse(await asyncio.wait_for(shown, 10)).query)["state"][0]
            async with p.session.get(oauth.REDIRECT_URI, params={"code": "CODE", "state": state}) as r:
                assert r.status == 200
            await asyncio.wait_for(login, 10)
            assert acc.user_name == "Other"

    asyncio.run(run())


@pytest.mark.parametrize("answer", ["good", "wrong secret", "whoami fails"])
def test_the_browser_shows_how_the_login_ended(tmp_path, monkeypatch, answer):
    pages = []
    _browser(monkeypatch, pages)

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            shown_early = []

            async def users(_request):
                await asyncio.sleep(0.3)
                shown_early.extend(pages)
                if answer == "whoami fails":
                    return web.json_response({"message": "<b>no</b>"}, status=500)
                return web.json_response({"data": [{"id": "2", "display_name": "Other"}]})

            p.api["/helix/users"] = users
            acc.API = p.url + "/helix"
            if answer == "wrong secret":
                p.answer = 403, {"status": 403, "message": "invalid client secret"}
            result = (await asyncio.gather(acc.login(), return_exceptions=True))[0]
            for _ in range(200):
                if pages:
                    break
                await asyncio.sleep(0.01)
            assert shown_early == [] and len(pages) == 1
            status, text = pages[0]
            if answer == "good":
                assert result["user_id"] == "2" and status == 200 and "Logged in ✓" in text
            else:
                assert isinstance(result, oauth.ApiError) and status == 400
                assert "Login failed" in text and "Logged in" not in text and "<b>" not in text
                assert ("invalid client secret" if answer == "wrong secret" else "&lt;b&gt;no") in text

    asyncio.run(run())


REVOCATIONS = {
    "twitch": [({"client_id": "CID", "token": "OLD"}, None)],
    "youtube": [({"token": "RT"}, None)],
    "kick": [({"token": "RT", "token_type_hint": "refresh_token"}, "Basic Q0lEOlNFQ1JFVA=="),
             ({"token": "OLD", "token_type_hint": "access_token"}, "Basic Q0lEOlNFQ1JFVA==")],
}


@pytest.mark.parametrize("platform", list(REVOCATIONS))
def test_a_logout_revokes_the_tokens(tmp_path, platform):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path, platform)
            assert acc.revoke_url.startswith("https://")
            acc.revoke_url = p.url + "/revoke"
            tasks, got = [], []
            acc.revoke_later = lambda tokens: tasks.append(asyncio.ensure_future(acc.revoke(tokens)))

            async def revoke(request):
                got.append((dict(await request.post()), request.headers.get("Authorization")))
                return web.Response(status=500 if len(got) == 1 else 200)  # an error changes nothing

            p.api["/revoke"] = revoke
            assert acc.logout() and not acc.logged_in  # at once, before the platform answered
            await asyncio.gather(*tasks)
            assert got == REVOCATIONS[platform]
            acc.logout()
            assert len(tasks) == 1  # nothing left to revoke

    asyncio.run(run())


def test_a_logout_during_a_renewal_revokes_the_new_tokens(tmp_path):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            acc.revoke_url = p.url + "/revoke"
            entered, release, got = asyncio.Event(), asyncio.Event(), []

            async def token(_request):
                entered.set()
                await release.wait()
                return web.json_response(p.answer[1])

            async def revoke(request):
                got.append((await request.post())["token"])
                return web.Response()

            p.api.update({"/slow": token, "/revoke": revoke})
            acc.token_url = p.url + "/slow"
            renewal = asyncio.ensure_future(acc._refresh("OLD"))
            await entered.wait()
            acc.logout()
            release.set()
            with pytest.raises(oauth.ApiError):
                await renewal
            assert got == ["NEW"] and not acc.logged_in

    asyncio.run(run())


def test_a_new_login_waits_for_the_revocation(tmp_path, monkeypatch):
    """Google ends every login of the user in the app – a revocation that comes late would hit the new one."""
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path, "youtube")
            acc.revoke_url = p.url + "/revoke"
            release = asyncio.Event()

            async def revoke(_request):
                await release.wait()
                return web.Response()

            p.api["/revoke"] = revoke
            opened = []
            monkeypatch.setattr(oauth.webbrowser, "open", lambda _url: opened.append(release.is_set()) or True)
            acc.revoke_later = lambda tokens: asyncio.ensure_future(acc.revoke(tokens))
            acc.logout()
            await asyncio.sleep(0)
            login = asyncio.ensure_future(acc.login())
            await asyncio.sleep(0.3)
            assert opened == []
            release.set()
            for _ in range(200):
                if opened:
                    break
                await asyncio.sleep(0.01)
            assert opened == [True]
            login.cancel()
            await asyncio.wait([login])

    asyncio.run(run())


def test_the_logout_in_the_window_revokes_in_the_background(window, app, monkeypatch):
    w = window
    _log_in(w, "kick")
    acc, got = w.accounts["kick"], []

    async def revoke(tokens):
        got.append(tokens["refresh_token"])

    monkeypatch.setattr(acc, "revoke", revoke)
    w.logout("kick")
    assert not acc.logged_in and "Logged out of Kick" in w.statusBar().currentMessage()
    wait_for(app, lambda: got == ["RT"])


def test_a_login_the_platform_ended_is_not_revoked(tmp_path):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            acc.revoke_later = acc.told.append
            p.answer = 400, {"message": "Invalid refresh token"}
            with pytest.raises(oauth.ApiError):
                await acc._refresh("OLD")
            assert not acc.logged_in and acc.told == []

    asyncio.run(run())


@pytest.mark.parametrize("stored", [
    {"login": "kato_jp", "user_name": "加藤"},
    {"user_name": "加藤"},  # logged in with an older version: the login name is asked for once
    {"user_name": "Kato_JP"},  # the same, no need to ask
])
def test_the_own_twitch_channel_is_known_by_login_not_by_display_name(tmp_path, stored):
    from multichat.chat.twitch_eventsub import EventSubClient

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            acc.store.replace("twitch", {"access_token": "A", "refresh_token": "RT", "expires_at": 9e12,
                                         "user_id": "1", **stored})
            acc.API = p.url
            asked = []

            async def users(request):
                login = request.query.get("login")
                asked.append(login)
                user = {"id": "2", "login": "other", "display_name": "加藤"} if login == "other" else {
                    "id": "1", "login": "kato_jp", "display_name": "加藤"}
                return web.json_response({"data": [user]})

            async def moderated(_request):
                return web.json_response({"data": [{"broadcaster_login": "other"}]})

            p.api.update({"/users": users, "/moderation/channels": moderated})
            client = EventSubClient(acc, lambda: {"twitch:kato_jp": "kato_jp", "twitch:other": "other"}, None)
            for _ in range(2):
                assert await client._eligible() == {"kato_jp": ("1", True), "other": ("2", False)}
            assert await acc.is_moderator("https://twitch.tv/Kato_JP") is True
            assert acc.poll_target(["other", "Kato_JP"]) == "Kato_JP" and not acc.owns("other")
            assert asked.count(None) == ("login" not in stored and stored["user_name"] == "加藤")
            assert SecretStore("tokens", FileBackend(tmp_path)).get("twitch")["access_token"] == "A"

    asyncio.run(run())


def test_a_twitch_login_stores_the_login_name(tmp_path, monkeypatch):
    _browser(monkeypatch)

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            acc.API = p.url

            async def users(_request):
                return web.json_response({"data": [{"id": "1", "login": "kato_jp", "display_name": "加藤"}]})

            p.api["/users"] = users
            await acc.login()
            assert acc.tokens["login"] == "kato_jp" and acc.user_name == "加藤" and acc.owns("kato_jp")

    asyncio.run(run())


def test_the_own_kick_channel_is_known_by_id(tmp_path):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path, "kick")
            acc.store.update("kick", expires_at=9e12, user_id=7, user_name="some_name")
            acc.API = p.url

            async def channels(request):
                mine = request.query["slug"] == "some-name"
                return web.json_response({"data": [{"broadcaster_user_id": 7 if mine else 8}]})

            p.api["/channels"] = channels
            assert await acc.is_moderator("some-name") is True
            assert await acc.is_moderator("some_name") is None  # somebody else's channel, or not known

    asyncio.run(run())


def test_a_login_without_app_data_opens_nothing(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url: opened.append(url) or True)

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path, secret="")
            stored = acc.tokens
            with pytest.raises(oauth.ApiError, match="Client ID/secret missing"):
                await acc.login()
            assert opened == [] and p.asked == [] and acc.tokens == stored

    asyncio.run(run())


def test_a_callback_with_a_foreign_state_does_not_log_in(tmp_path, monkeypatch):
    """Any web page can call the local callback while it listens: only the state of this attempt counts."""
    urls = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url: urls.append(url) or True)

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)

            async def users(_request):
                return web.json_response({"data": [{"id": "2", "display_name": "Other"}]})

            p.api["/helix/users"] = users
            acc.API = p.url + "/helix"
            login = asyncio.ensure_future(acc.login())
            for _ in range(500):
                if urls:
                    break
                await asyncio.sleep(0.01)
            state = parse_qs(urlparse(urls[0]).query)["state"][0]
            for params in ({"code": "FOREIGN", "state": "guessed"}, {"code": "FOREIGN"}, {"error": "access_denied"}):
                async with p.session.get(oauth.REDIRECT_URI, params=params) as r:
                    assert r.status == 400 and "Invalid login state" in await r.text()
            assert not login.done() and p.asked == [] and acc.user_name == "Me"
            async with p.session.get(oauth.REDIRECT_URI, params={"code": "CODE", "state": state}) as r:
                assert r.status == 200
            await asyncio.wait_for(login, 10)
            assert [d["code"] for d in p.asked] == ["CODE"] and acc.user_name == "Other"

    asyncio.run(run())


def test_a_taken_port_is_said_and_keeps_the_login(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url: opened.append(url) or True)

    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            stored = acc.tokens
            with socket.socket() as other:  # another program listens there
                other.bind(("127.0.0.1", oauth.REDIRECT_PORT))
                other.listen()
                with pytest.raises(oauth.ApiError, match=f"Port {oauth.REDIRECT_PORT} in use"):
                    await acc.login()
            assert opened == [] and p.asked == [] and acc.tokens == stored

    asyncio.run(run())


def test_without_a_refresh_token_no_renewal_is_tried(tmp_path):
    async def run():
        async with Platform() as p:
            acc = p.account(tmp_path)
            acc.store.replace("twitch", {"access_token": "OLD", "expires_at": 0, "user_name": "Me"})
            with pytest.raises(oauth.ApiError, match="session expired") as e:
                await acc.request("GET", p.url)
            assert e.value.status == 401 and p.asked == []
            acc.logout()
            with pytest.raises(oauth.ApiError, match="Not logged in to Twitch"):
                await acc.request("GET", p.url)

    asyncio.run(run())

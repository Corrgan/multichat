# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Login (OAuth in the browser) plus sending and moderating per platform.

Each platform needs its own developer app (client ID + secret), created by the user.
REDIRECT_URI is entered as its redirect URL; for the login the app briefly starts a
local web server that receives the login code.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import hashlib
import html
import json
import logging
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import ClassVar
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from ..chat.models import ChatMessage
from ..core.i18n import _
from .store import TokenStore

log = logging.getLogger("multichat.accounts")

REDIRECT_PORT = 17563
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/callback"
LOGIN_TIMEOUT = 300
REVOKE_TIMEOUT = 5  # s for telling the platform about a logout
REFUSED_PAUSE = 30  # s until a token renewal the platform refused is asked for again (same token and app)

# What a token endpoint answers when the refresh token itself is dead – only then the login is over.
# RFC 6749 5.2 (Google) / Twitch: https://dev.twitch.tv/docs/authentication/refresh-tokens/
TOKEN_REJECTED = {"invalid_grant", "invalid refresh token"}
# … and when it is about the developer app (client ID/secret): the login is still good
APP_REJECTED = {"invalid_client", "unauthorized_client", "invalid client", "invalid client secret"}

# The login that is waiting for the browser. Only one can listen on REDIRECT_PORT – a new
# attempt cancels it (e.g. the platform showed an error page and never redirected back,
# which used to block every further login until the timeout or a restart).
_waiting: asyncio.Task | None = None

# The tokens of the login that is being completed, seen only by its own task: whoami() already
# needs them, but they are stored together with its answer – a login is saved whole or not at all.
_new_login: contextvars.ContextVar[dict | None] = contextvars.ContextVar("new_login", default=None)


async def _take_over_login() -> None:
    global _waiting
    old, _waiting = _waiting, asyncio.current_task()
    if old is not None and old is not _waiting and not old.done():
        log.info("Login: cancelling the earlier attempt that is still waiting")
        old.cancel()
        await asyncio.wait([old], timeout=5)  # its cleanup frees the port

SUCCESS_HTML = """<!doctype html><meta charset="utf-8"><title>MultiChat</title>
<body style="font-family:sans-serif;background:#18181b;color:#efeff1;display:grid;
place-items:center;height:100vh;margin:0"><div style="text-align:center">
<h2>{title}</h2><p>{text}</p>
</div></body>"""


def success_html() -> str:
    return SUCCESS_HTML.format(
        title=_("Logged in ✓"), text=_("You can close this window and return to MultiChat.")
    )


def failure_html(reason: str) -> str:
    # reason comes from the redirect query (error/error_description) – escape it, it is not ours
    return SUCCESS_HTML.format(title=_("Login failed"), text=html.escape(reason))


def _open_browser(url: str) -> asyncio.Future:
    """Opens the login page → future: whether a browser took it. In a thread of its own that nobody
    waits for: a browser that stays in the foreground ($BROWSER) returns only when it is closed."""
    loop = asyncio.get_running_loop()
    result: asyncio.Future = loop.create_future()

    def done(opened: bool) -> None:
        if not result.done():
            result.set_result(opened)

    def work() -> None:
        try:
            opened = bool(webbrowser.open(url))
        except Exception as e:  # noqa: BLE001 – the link is shown then
            log.warning("Opening the browser failed: %s", e)
            opened = False
        try:
            loop.call_soon_threadsafe(done, opened)
        except RuntimeError:  # the app was closed meanwhile
            pass

    threading.Thread(target=work, name="login-browser", daemon=True).start()
    return result


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None, reasons: set[str] = frozenset()) -> None:
        super().__init__(message)
        self.status = status  # HTTP status of the platform API, if any
        self.reasons = reasons  # token requests: what the platform says is wrong (_error_reasons)


def _error_reasons(text: str) -> set[str]:
    """"error", "error_description" and "message" of a token endpoint's answer, lower case."""
    try:
        body = json.loads(text)
    except ValueError:
        return set()
    if not isinstance(body, dict):
        return set()
    found = (body.get(k) for k in ("error", "error_description", "message"))
    return {v.strip().lower() for v in found if isinstance(v, str)}


def _short_error(text: str) -> str:
    try:
        body = json.loads(text)
    except Exception:  # noqa: BLE001
        return text[:200]
    if not isinstance(body, dict):
        return text[:200]
    err = body.get("error")
    if isinstance(err, dict):
        return err.get("message") or json.dumps(err)[:200]
    return body.get("message") or body.get("error_description") or str(err or text)[:200]


Creds = Callable[[str], tuple[str, str]]


class Account:
    platform = ""
    name = ""
    auth_url = ""
    token_url = ""
    revoke_url = ""
    scopes = ""
    pkce = True
    user_info_needs_login = True  # the user card's details (follow, subscription …) need this login
    native_poll_max = 0  # options a poll of the platform itself can have (0: it has none)
    native_poll_every = 0  # seconds between two reads of its votes

    @classmethod
    def native_poll_texts(cls) -> dict[str, str]:
        """label, too_many, no_channel, no_login – for the poll dialog (platforms with own polls)."""
        return {}

    def poll_target(self, channels: list[str]) -> str:
        """Which of the active group's channels (as entered) the platform's own poll runs in, "" = none."""
        return ""

    async def start_native_poll(self, target: str, question: str, options: list[str], seconds: int) -> tuple:
        """Starts the platform's own poll → the IDs poll_votes / end_poll take (end_poll: the last one)."""
        raise NotImplementedError
    auth_extra: ClassVar[dict] = {}

    def __init__(self, store: TokenStore, creds: Creds, session: Callable[[], aiohttp.ClientSession]) -> None:
        self.store = store
        self.creds = creds
        self._session = session
        self._cache: dict = {}
        self._refresh_lock: asyncio.Lock | None = None
        # bumped on every logout/login: a token response that arrives afterwards belongs to
        # the old session and must not write tokens back (logged in again by accident)
        self.session_gen = 0
        # Logout runs on Qt's thread; refresh/login run on the asyncio thread.
        # Generation checks and their token mutations must be one transaction.
        self._state_lock = threading.RLock()
        # called with the login URL if no browser could be opened (set by the UI)
        self.show_url: Callable[[str], None] | None = None
        # runs revoke(tokens) in the background after a logout (set by the UI)
        self.revoke_later: Callable[[dict], None] | None = None
        # renewals and revocations under way: a new login and the closing window wait for them
        self.busy: set[asyncio.Task] = set()
        # called when the platform ended the login (refresh token rejected), not on logout() (set by the UI)
        self.on_lost: Callable[[], None] | None = None
        # called with a text when the login could not be renewed but stays (set by the UI)
        self.on_trouble: Callable[[str], None] | None = None
        self._trouble = ""  # the text told last: background work fails every few seconds with the same one
        self._refused: tuple | None = None  # (refresh token, client ID, secret), until, text – see REFUSED_PAUSE

    # ---- State --------------------------------------------------------- #
    @property
    def session(self) -> aiohttp.ClientSession:
        return self._session()

    @property
    def tokens(self) -> dict:
        return self.store.get(self.platform)

    @property
    def logged_in(self) -> bool:
        return bool(self.tokens.get("access_token"))

    @property
    def user_name(self) -> str:
        return self.tokens.get("user_name", "")

    @property
    def user_id(self) -> str:
        return str(self.tokens.get("user_id", ""))

    def logout(self) -> bool:
        """The user's logout: ends the login here at once, in the background at the platform as well."""
        with self._state_lock:
            tokens = self.tokens
            try:
                return self._forget()
            finally:
                if tokens.get("access_token") and self.revoke_later:
                    self.revoke_later(tokens)

    def _forget(self) -> bool:
        with self._state_lock:
            self.session_gen += 1
            self._cache.clear()
            return self.store.delete(self.platform)

    def _revocations(self, tokens: dict) -> list[dict]:
        """The requests (data, headers) that make these tokens invalid at the platform."""
        return []

    async def revoke(self, tokens: dict) -> None:
        """Best effort – never raises: the login is already gone here."""
        task = asyncio.current_task()
        own = task not in self.busy  # else part of a renewal
        self.busy.add(task)
        try:
            for request in self._revocations(tokens):
                async with self.session.post(self.revoke_url, timeout=aiohttp.ClientTimeout(total=REVOKE_TIMEOUT),
                                             **request) as r:
                    log.info("%s: token revoked at the platform → HTTP %s", self.name, r.status)
        except Exception as e:  # noqa: BLE001
            log.info("%s: the token could not be revoked at the platform: %s", self.name, e or type(e).__name__)
        finally:
            if own:
                self.busy.discard(task)

    def extra_headers(self) -> dict:
        return {}

    # ---- OAuth ---------------------------------------------------------- #
    async def login(self) -> dict:
        cid, secret = self.creds(self.platform)
        if not cid or not secret:
            raise ApiError(_("Client ID/secret missing (Accounts → Set up developer apps)"))
        state = secrets.token_urlsafe(16)
        params = {
            "client_id": cid,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": self.scopes,
            "state": state,
            **self.auth_extra,
        }
        verifier = None
        if self.pkce:
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            params.update(code_challenge=challenge, code_challenge_method="S256")

        await _take_over_login()
        if self.busy:  # Google revokes per user and app – a late one would end the new login, too
            await asyncio.wait(set(self.busy), timeout=2 * REVOKE_TIMEOUT + 1)
        with self._state_lock:
            self.session_gen += 1
            gen = self.session_gen
        loop = asyncio.get_running_loop()
        code_fut: asyncio.Future = loop.create_future()
        outcome: asyncio.Future = loop.create_future()  # why the login failed, "" = it is complete

        async def callback(request: web.Request) -> web.Response:
            q = request.query
            if not secrets.compare_digest(q.get("state", ""), state):
                return web.Response(text=_("Invalid login state – please try again."), status=400)
            if "code" not in q:  # cancelled or refused: say so in the browser too, not "Logged in ✓"
                reason = q.get("error_description") or q.get("error") or _("Login cancelled")
                if not code_fut.done():
                    code_fut.set_exception(ApiError(reason))
                return web.Response(text=failure_html(reason), content_type="text/html", status=400)
            if not code_fut.done():
                code_fut.set_result(q["code"])
            reason = await asyncio.shield(outcome)  # the code still has to be exchanged for tokens
            if reason:
                return web.Response(text=failure_html(reason), content_type="text/html", status=400)
            return web.Response(text=success_html(), content_type="text/html")

        app = web.Application()
        app.router.add_get("/callback", callback)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            try:
                await web.TCPSite(runner, "localhost", REDIRECT_PORT).start()
            except OSError as e:
                raise ApiError(_("Port {port} in use – is a login already running? ({error})").format(port=REDIRECT_PORT, error=e)) from e
            url = f"{self.auth_url}?{urlencode(params)}"

            def browser(opened: asyncio.Future) -> None:
                if opened.cancelled() or opened.result() or code_fut.done():
                    return  # also when a browser in the foreground is closed after the login
                log.warning("%s login: no browser could be opened – showing the link", self.name)
                if self.show_url:
                    self.show_url(url)

            _open_browser(url).add_done_callback(browser)
            try:
                code = await asyncio.wait_for(code_fut, LOGIN_TIMEOUT)
            except asyncio.TimeoutError as e:
                raise ApiError(_("Login timed out")) from e
            who = await self._complete_login(code, cid, secret, verifier, gen)
            outcome.set_result("")
            return who
        except BaseException as e:
            cancelled = isinstance(e, asyncio.CancelledError)
            outcome.set_result(_("Login cancelled") if cancelled else str(e) or type(e).__name__)
            raise
        finally:
            await runner.cleanup()  # waits for the browser's page to go out

    async def _complete_login(self, code: str, cid: str, secret: str, verifier: str | None, gen: int) -> dict:
        """Code → tokens → whose they are → stored."""
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": cid,
            "client_secret": secret,
        }
        if verifier:
            data["code_verifier"] = verifier
        tokens = await self._token_request(data)
        mark = _new_login.set(tokens)
        try:
            who = await self.whoami()
        finally:
            _new_login.reset(mark)
        with self._state_lock:
            if gen != self.session_gen:
                raise ApiError(_("Login cancelled"))
            self.session_gen += 1  # a refresh started while the browser waited still belongs to the old account
            self.store.replace(self.platform, {**tokens, **who})
            self._cache.clear()
            self._trouble, self._refused = "", None
        return who

    async def _token_request(self, data: dict) -> dict:
        async with self.session.post(self.token_url, data=data, headers={"Accept": "application/json"}) as r:
            text = await r.text()
            status = r.status
        if status >= 400:
            log.warning("%s token request (%s) → HTTP %s: %s", self.name, data.get("grant_type"), status, text[:300])
            raise ApiError(
                _("{platform} login failed ({status}): {error}").format(platform=self.name, status=status, error=_short_error(text)),
                status=status,
                reasons=_error_reasons(text),
            )
        body = json.loads(text)
        out = {
            "access_token": body["access_token"],
            "expires_at": time.time() + float(body.get("expires_in") or 3600),
        }
        if body.get("refresh_token"):
            out["refresh_token"] = body["refresh_token"]
        return out

    async def _refresh(self, stale_token: str | None = None) -> None:
        """Renews the access token in a task of its own: the platform may have swapped the refresh
        token already, so its answer is stored even if the request that needs it is cancelled."""
        task = asyncio.ensure_future(self._renew(stale_token))
        self.busy.add(task)

        def done(task: asyncio.Task) -> None:
            self.busy.discard(task)
            if not task.cancelled():
                task.exception()  # seen, also when nobody waits any more

        task.add_done_callback(done)
        await asyncio.shield(task)

    async def _renew(self, stale_token: str | None) -> None:
        """Renews the access token. Several requests may need this at the same time; the
        platforms rotate refresh tokens, so only one refresh may run – the others reuse it."""
        if self._refresh_lock is None:
            self._refresh_lock = asyncio.Lock()
        async with self._refresh_lock:
            with self._state_lock:
                tok = self.tokens
                gen = self.session_gen
                if tok.get("access_token") != stale_token and tok.get("expires_at", 0) > time.time() + 60:
                    return  # another request refreshed it meanwhile
            rt = tok.get("refresh_token")
            expired = ApiError(_("{platform} session expired – please log in again").format(platform=self.name), status=401)
            if not rt:
                raise expired
            cid, secret = self.creds(self.platform)
            if self._refused and self._refused[0] == (rt, cid, secret) and time.monotonic() < self._refused[1]:
                raise ApiError(self._refused[2])
            try:
                new = await self._token_request(
                    {"grant_type": "refresh_token", "refresh_token": rt, "client_id": cid, "client_secret": secret}
                )
            except ApiError as e:
                rejected = bool(e.reasons & TOKEN_REJECTED)
                with self._state_lock:
                    if gen != self.session_gen or self.tokens.get("refresh_token") != rt:
                        raise expired from e  # a different session owns the store now
                    if rejected:
                        log.warning("%s: refresh token rejected – logging out", self.name)
                        self._forget()
                if rejected:
                    if self.on_lost:
                        self.on_lost()
                    raise expired from e
                text = self._renewal_failed(e)
                if e.status is not None and e.status < 500:
                    self._refused = (rt, cid, secret), time.monotonic() + REFUSED_PAUSE, text
                raise ApiError(text) from e  # no status: 401/403 would read as a missing permission
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError) as e:
                self._renewal_failed(e)
                raise
            with self._state_lock:
                # not by session_gen: a new login that is only being tried leaves the stored one valid
                discarded = self.tokens.get("refresh_token") != rt
                if not discarded:
                    self.store.update(self.platform, **new)
                logged_in = self.logged_in
            if discarded:
                log.info("%s: logged out during a token refresh – discarding the new token", self.name)
                if not logged_in:
                    await self.revoke(new)  # the logout only knew the old one
                raise expired
            self._trouble, self._refused = "", None

    def _renewal_failed(self, e: Exception) -> str:
        """The login stays, but the user has to know (once per reason) → what to show."""
        if getattr(e, "reasons", frozenset()) & APP_REJECTED:
            text = _("{platform} rejects the client ID or secret of your developer app – please check them "
                     "(Accounts → Set up developer apps). You stay logged in.").format(platform=self.name)
        else:
            text = _("{platform}: the login could not be renewed – MultiChat tries again, you stay logged in ({error})").format(
                platform=self.name, error=str(e) or type(e).__name__)
        log.warning("%s: token renewal failed, the login stays: %s", self.name, e or type(e).__name__)
        if text != self._trouble:
            self._trouble = text
            if self.on_trouble:
                self.on_trouble(text)
        return text

    async def request(self, method: str, url: str, *, _retry: bool = True,
                      _generation: int | None = None, **kw):
        expired = ApiError(_("{platform} session expired – please log in again").format(platform=self.name), status=401)
        with self._state_lock:
            gen = self.session_gen if _generation is None else _generation
            if gen != self.session_gen:
                raise expired
            new_login = _new_login.get()
            tok = new_login or self.tokens
            if not tok.get("access_token"):
                raise ApiError(_("Not logged in to {platform}").format(platform=self.name))
        if not new_login and tok.get("expires_at", 0) < time.time() + 60:
            await self._refresh(tok.get("access_token"))
        extra = kw.pop("headers", {})
        with self._state_lock:
            if gen != self.session_gen:
                raise expired
            token = (new_login or self.tokens).get("access_token")
            if not token:
                raise expired
            headers = {"Authorization": f"Bearer {token}", **self.extra_headers(), **extra}
        async with self.session.request(method, url, headers=headers, **kw) as r:
            text = await r.text()
            status = r.status
        with self._state_lock:
            if gen != self.session_gen:
                raise expired  # never retry an old action with a newly logged-in account
        if status == 401 and _retry and not new_login:  # a renewal would be the stored login's
            await self._refresh(token)
            return await self.request(method, url, _retry=False, _generation=gen, headers=extra, **kw)
        if status >= 400:
            log.warning("%s %s %s → HTTP %s: %s", self.name, method, url.split("?")[0], status, text[:300])
            raise ApiError(f"{self.name} ({status}): {_short_error(text)}", status=status)
        log.debug("%s %s %s → HTTP %s", self.name, method, url.split("?")[0], status)
        return json.loads(text) if text.strip() else None

    # ---- implemented by subclasses -------------------------------------- #
    async def whoami(self) -> dict:
        raise NotImplementedError

    async def send(self, channel: str, text: str) -> None:
        raise NotImplementedError

    async def delete(self, msg: ChatMessage) -> None:
        raise NotImplementedError

    async def timeout(self, msg: ChatMessage, seconds: int) -> None:
        raise NotImplementedError

    async def ban(self, msg: ChatMessage) -> None:
        raise NotImplementedError

    async def unban(self, msg: ChatMessage) -> None:
        raise NotImplementedError

    async def is_moderator(self, channel: str) -> bool | None:
        """True/False if known for this channel, None if the platform can't tell us."""
        return None

    async def user_info(self, msg: ChatMessage) -> dict:
        """Extra facts for the user card, e.g. {"created": iso, "following_since": iso}."""
        return {}

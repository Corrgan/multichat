# SPDX-License-Identifier: GPL-3.0-or-later
"""Test setup: isolated config/log directories and a headless Qt platform."""
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

_tmp = Path(tempfile.mkdtemp(prefix="multichat-tests-"))
for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
    os.environ[var] = str(_tmp / var.lower())
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["MULTICHAT_SECRETS"] = "file"  # never touch the real keyring from tests
os.environ["MULTICHAT_NO_UPDATE_CHECK"] = "1"  # no requests to GitHub from tests
os.environ["MULTICHAT_TEST_LOOPBACK_IMAGES"] = "1"  # image tests use servers on 127.0.0.1
os.environ["MULTICHAT_NO_LIVE_CHECK"] = "1"  # no "is the channel live?" lookups from tests
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture(scope="session", autouse=True)
def _session_qapplication():
    """Keep Qt's application/event dispatcher alive across GUI test modules.

    Module-local app fixtures reuse this instance. Without a session owner,
    their teardown can destroy QApplication while deferred network callbacks
    and QObject wrappers from an earlier module still exist.
    """
    from PyQt6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    yield application


@pytest.fixture(autouse=True)
def _local_http_only(monkeypatch):
    """GUI background account queries must never use platform APIs in a test."""
    import aiohttp
    request = aiohttp.ClientSession._request
    async def local_request(self, method, url, *args, **kwargs):
        if urlsplit(str(url)).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise aiohttp.ClientConnectionError("External HTTP is disabled in tests")
        return await request(self, method, url, *args, **kwargs)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", local_request)


@pytest.fixture(autouse=True)
def _no_external_curl(monkeypatch):
    """curl_cffi (Kick website, YouTube pages) resolves names itself: neither guard above reaches it."""
    from curl_cffi import requests as cf

    def guard(cls, method, url_index):
        real = getattr(cls, method)

        def local_only(self, *args, **kwargs):
            url = kwargs["url"] if "url" in kwargs else args[url_index]
            if urlsplit(str(url)).hostname not in ("127.0.0.1", "localhost", "::1"):
                raise cf.exceptions.ConnectionError(f"External HTTP is disabled in tests: {url}")
            return real(self, *args, **kwargs)
        monkeypatch.setattr(cls, method, local_only)

    for session in (cf.Session, cf.AsyncSession):
        guard(session, "request", 1)  # get/post/stream and the module functions end up here
        guard(session, "ws_connect", 0)


@pytest.fixture
def free_port():
    """Returns a function that picks an unused loopback port, so parallel runs don't collide."""
    import socket

    def pick() -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
    return pick


@pytest.fixture(autouse=True)
def _own_login_port(monkeypatch, free_port):
    """Login tests must not need the app's real callback port (a running MultiChat may hold it)."""
    from multichat.accounts import oauth

    port = free_port()
    monkeypatch.setattr(oauth, "REDIRECT_PORT", port)
    monkeypatch.setattr(oauth, "REDIRECT_URI", f"http://localhost:{port}/callback")


@pytest.fixture(scope="session", autouse=True)
def _offline_qt_network(_session_qapplication):
    """Emote/avatar URLs in test messages (https://e/1, www.twitch.tv …) must not reach the network:
    Qt's image loader is not covered by the aiohttp guard. Non-local requests go to a proxy on a
    closed local port and fail at once, as if offline (no DNS lookup); the tests' own servers stay direct."""
    from PyQt6.QtNetwork import QNetworkProxy, QNetworkProxyFactory

    class OfflineProxies(QNetworkProxyFactory):
        def queryProxy(self, query):
            if query.peerHostName() in ("127.0.0.1", "localhost", "::1"):
                return [QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)]
            return [QNetworkProxy(QNetworkProxy.ProxyType.HttpProxy, "127.0.0.1", 9)]  # discard port, closed

    QNetworkProxyFactory.setApplicationProxyFactory(OfflineProxies())
    yield
    QNetworkProxyFactory.setApplicationProxyFactory(None)


@pytest.fixture(autouse=True)
def _no_external_dns(monkeypatch):
    """requests/websockets have no guard of their own – fail name lookups as if offline."""
    import socket

    getaddrinfo = socket.getaddrinfo
    def local_getaddrinfo(host, *args, **kwargs):
        if host not in (None, "", "127.0.0.1", "localhost", "::1", "0.0.0.0"):
            raise socket.gaierror(socket.EAI_NONAME, f"External DNS is disabled in tests: {host}")
        return getaddrinfo(host, *args, **kwargs)
    monkeypatch.setattr(socket, "getaddrinfo", local_getaddrinfo)


@pytest.fixture(autouse=True)
def _fresh_shared_answers():
    """Kick/YouTube answers are shared for a few seconds – not between tests."""
    from multichat.chat import youtube
    from multichat.platforms.kick import chat as kick

    kick._channel_cache.clear()
    youtube.LIVE_CACHE.clear()
    youtube._shown.clear()
    yield


@pytest.fixture(autouse=True)
def _no_login_from_earlier_tests():
    """Each test starts logged out: windows share one token store in the session config dir,
    so a test that logs in would otherwise change the menus later tests see."""
    from multichat.accounts.store import SecretStore, choose_backend
    from multichat.core.config import CONF_DIR

    backend, files = choose_backend(CONF_DIR)
    SecretStore("tokens", backend, files).replace_all({})

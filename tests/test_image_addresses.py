# SPDX-License-Identifier: GPL-3.0-or-later
"""Images are never fetched from this computer or the local network – not by address, by a name that
resolves there, or through a redirect. Name lookups and connections are fakes here."""
import time

import pytest
from PyQt6.QtCore import QUrl
from PyQt6.QtNetwork import (
    QHostAddress,
    QHostInfo,
    QNetworkProxy,
    QNetworkProxyFactory,
    QNetworkReply,
    QNetworkRequest,
)
from PyQt6.QtWidgets import QApplication, QWidget
from test_image_limits import ReplyFactory, app  # noqa: F401

from multichat.chat.emotes import EmoteStore
from multichat.ui import image_io
from multichat.ui.image_io import ImageTransfers, allowed_image_url, public_address

PUBLIC = "1.2.3.4"


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.1.1", "100.64.0.1", "0.0.0.0", "224.0.0.251",
    "255.255.255.255", "::1", "::", "fe80::1", "fe80::1%eth0", "fd00::1", "ff02::fb", "::ffff:192.168.1.1",
    "64:ff9b::192.168.1.1", "2002:c0a8:101::1", "router"])
def test_local_addresses(address):
    assert not public_address(address)


@pytest.mark.parametrize("address", [
    PUBLIC, "2606:4700::1111", "::ffff:1.2.3.4", "64:ff9b::1.2.3.4",
    "198.18.0.7"])  # what VPN tools with "fake IP" answer for every name
def test_internet_addresses(address):
    assert public_address(address)


@pytest.mark.parametrize("url", [
    "https://192.168.1.1/x.png", "https://127.0.0.1:8443/x.png", "https://[::1]/x.png", "https://[::ffff:10.0.0.1]/x",
    "https://2130706433/x.png", "https://127.1/x.png", "https://localhost/x.png", "https://a.localhost./x.png",
    "http://cdn.example/x.png", "file:///etc/passwd"])
def test_address_in_the_url(url):
    assert not allowed_image_url(QUrl(url))


class Transfers:
    """ImageTransfers with direct connections, scripted name lookups and controlled replies."""

    def __init__(self, monkeypatch, names):
        self.parent = QWidget()
        self.transfers = ImageTransfers(self.parent, max_active=1, max_waiting=4, max_bytes=1000)
        self.net = ReplyFactory(self.transfers.nam)
        self.names, self.lookups = names, []
        self.loaded, self.failed = [], []
        self.transfers.loaded.connect(lambda key, _data: self.loaded.append(key))
        self.transfers.failed.connect(self.failed.append)
        monkeypatch.setattr(self.transfers.nam, "get", self.net.get)
        monkeypatch.setattr(image_io, "lookup_host", self.lookup)

    def lookup(self, host, slot):
        self.lookups.append((host, slot))

    def answer(self):
        host, slot = self.lookups[-1]
        info = QHostInfo()
        info.setHostName(host)
        info.setAddresses([QHostAddress(a) for a in self.names.get(host, [])])
        slot(info)

    def redirect(self, url):
        reply = self.net.replies[-1]
        reply.setAttribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute, 302)
        reply.setAttribute(QNetworkRequest.Attribute.RedirectionTargetAttribute, QUrl(url))
        reply.complete()


@pytest.fixture
def direct(app, monkeypatch):
    monkeypatch.setattr(image_io, "uses_proxy", lambda _url: False)
    made = []

    def make(**names):
        made.append(Transfers(monkeypatch, {k.replace("_", "."): v for k, v in names.items()}))
        return made[-1]

    yield make
    for t in made:
        t.transfers.shutdown()
        t.parent.close()


def test_name_is_looked_up_before_the_request(direct):
    t = direct(cdn_example=[PUBLIC, "2606:4700::1"])
    assert t.transfers.request("https://cdn.example/a.png")
    assert not t.net.requests and list(t.transfers.active) == ["https://cdn.example/a.png"]  # takes a slot already
    t.answer()
    request = t.net.requests[0]  # to the address that was checked – Qt doesn't look the name up again
    assert request.url().toString() == f"https://{PUBLIC}/a.png"
    assert request.peerVerifyName() == "cdn.example" and bytes(request.rawHeader(b"Host")) == b"cdn.example"
    t.net.replies[0].feed(b"ok")
    t.net.replies[0].complete()
    assert t.loaded == ["https://cdn.example/a.png"] and not t.failed


@pytest.mark.parametrize("addresses", [["192.168.1.1"], [PUBLIC, "127.0.0.1"], ["fd00::1"], []])
def test_name_leading_into_the_local_network(direct, addresses):
    t = direct(evil_example=addresses, cdn_example=[PUBLIC])
    assert t.transfers.request("https://evil.example/a.png") and t.transfers.request("https://cdn.example/b.png")
    t.answer()
    assert not t.net.requests and t.failed == ["https://evil.example/a.png"]
    t.answer()  # the slot is free again for the next one
    assert [r.peerVerifyName() for r in t.net.requests] == ["cdn.example"]


def test_next_address_if_there_is_no_connection(direct):
    t = direct(cdn_example=["2606:4700::1", PUBLIC])
    t.transfers.request("https://cdn.example:8443/a.png")
    t.answer()
    t.net.replies[0].setError(QNetworkReply.NetworkError.ConnectionRefusedError, "refused")
    t.net.replies[0].complete()
    assert [r.url().host() for r in t.net.requests] == [PUBLIC, "2606:4700::1"] and not t.failed
    assert bytes(t.net.requests[1].rawHeader(b"Host")) == b"cdn.example:8443"
    t.net.replies[1].setError(QNetworkReply.NetworkError.ConnectionRefusedError, "refused")
    t.net.replies[1].complete()
    assert len(t.net.requests) == 2 and t.failed == ["https://cdn.example:8443/a.png"]


@pytest.mark.parametrize("target, follows", [
    ("https://other.example/x", True), ("/b.png", True), ("https://inside.example/x", False), ("https://192.168.1.1/x", False),
    ("http://other.example/x", False), ("http://127.0.0.1:80/x", False)])
def test_redirects_are_checked(direct, target, follows):
    key = "https://cdn.example/a.png"
    t = direct(cdn_example=[PUBLIC], other_example=[PUBLIC], inside_example=["10.0.0.1"])
    t.transfers.request(key)
    t.answer()
    t.redirect(target)
    assert len(t.net.requests) == 1  # not before the lookup
    if target.startswith(("/", "https://other", "https://inside")):
        t.answer()
    assert len(t.net.requests) == 1 + follows and t.failed == ([] if follows else [key])
    if follows:
        t.net.replies[1].feed(b"ok")
        t.net.replies[1].complete()
        assert t.loaded == [key]


def test_endless_redirects_end(direct):
    t = direct(cdn_example=[PUBLIC])
    t.transfers.request("https://cdn.example/a.png")
    for _ in range(image_io.MAX_REDIRECTS + 1):
        t.answer()
        t.redirect("/again")
    assert len(t.net.requests) == image_io.MAX_REDIRECTS + 1 and t.failed == ["https://cdn.example/a.png"]


def test_with_qts_own_lookup(direct, monkeypatch):
    """The answer of the real QHostInfo reaches the transfer that waits for it."""
    lookup = image_io.lookup_host
    t = direct()
    monkeypatch.setattr(image_io, "lookup_host", lookup)
    monkeypatch.setattr(image_io, "allowed_image_url", lambda _url: True)
    monkeypatch.setattr(image_io, "public_address", lambda address: address in ("127.0.0.1", "::1"))
    assert t.transfers.request("https://localhost/a.png") and not t.net.requests
    end = time.monotonic() + 5
    while not t.net.requests and time.monotonic() < end:
        QApplication.processEvents()
    assert len(t.net.requests) == 1


def test_closing_during_a_lookup(direct):
    t = direct(cdn_example=[PUBLIC])
    t.transfers.request("https://cdn.example/a.png")
    t.transfers.shutdown()
    t.answer()
    assert not t.net.requests and not t.loaded and not t.failed


def test_proxy_resolves_names_itself(app, monkeypatch):
    """conftest's proxy factory: everything but loopback goes through a proxy. Names that only the proxy can
    resolve must keep working, so nothing is looked up here; plain local addresses stay forbidden."""
    assert image_io.uses_proxy(QUrl("https://cdn.example/a.png"))
    assert not image_io.uses_proxy(QUrl("http://127.0.0.1/a.png"))
    t = Transfers(monkeypatch, {})
    assert t.transfers.request("https://cdn.example/a.png")
    assert len(t.net.requests) == 1 and not t.lookups
    t.redirect("https://192.168.1.1/x")
    assert len(t.net.requests) == 1 and t.failed == ["https://cdn.example/a.png"]
    assert not t.transfers.request("https://192.168.1.1/a.png")
    t.transfers.shutdown()
    t.parent.close()


def test_proxy_choice_follows_qt(app, monkeypatch):
    kinds = QNetworkProxy.ProxyType
    for proxies, expected in (([], False), ([kinds.NoProxy], False), ([kinds.Socks5Proxy], True),
                              ([kinds.HttpProxy, kinds.NoProxy], True), ([kinds.FtpCachingProxy, kinds.NoProxy], False)):
        monkeypatch.setattr(QNetworkProxyFactory, "proxyForQuery",
                            staticmethod(lambda _query, p=proxies: [QNetworkProxy(kind) for kind in p]))
        assert image_io.uses_proxy(QUrl("https://cdn.example/")) is expected, proxies


def test_emote_services_only_name_their_own_servers():
    store = EmoteStore(lambda: None)

    def seven(url):
        return store._7tv_parse([{"name": "KEKW", "data": {"host": {"url": url, "files": [{"name": "2x.webp"}]}}}])

    def ffz(url):
        return store._ffz_parse({"1": {"emoticons": [{"name": "KEKW", "urls": {"2": url}}]}})

    assert seven("//cdn.7tv.app/emote/1") == {"KEKW": "https://cdn.7tv.app/emote/1/2x.webp"}
    assert ffz("https://cdn.frankerfacez.com/emote/1/2") == {"KEKW": "https://cdn.frankerfacez.com/emote/1/2"}
    for url in ("https://192.168.1.1:8443/admin", "https://evil.example/x", "https://evil7tv.app/x",
                "https://cdn.7tv.app.evil.example/x", "https://cdn.7tv.app@evil.example/x", "https://evil.example\\@cdn.7tv.app/x",
                "http://cdn.7tv.app/x"):
        assert not seven(url) and not ffz(url), url

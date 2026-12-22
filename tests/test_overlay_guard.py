# SPDX-License-Identifier: GPL-3.0-or-later
"""The overlay page cannot be embedded, OBS always gets its connection, and a port that is taken doesn't
switch the overlay off."""
import asyncio
import logging
import socket
import time

import aiohttp
from test_gui import app, window  # shared real MainWindow fixture; no live readers  # noqa: F401

from multichat.overlay import server
from multichat.overlay.server import MAX_CLIENTS, OverlayServer

OBS = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.6533.120 OBS/31.0.2 Safari/537.36"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def with_server(test):
    async def run():
        ov, port = OverlayServer(asyncio.get_running_loop()), free_port()
        await ov.start(port)
        try:
            async with aiohttp.ClientSession() as session:
                await asyncio.wait_for(test(ov, session, f"http://127.0.0.1:{port}"), 20)
        finally:
            await ov.stop()

    asyncio.run(run())


def test_page_cannot_be_embedded():
    async def test(_ov, session, url):
        async with session.get(url + "/") as r:
            assert r.status == 200
            assert r.headers["X-Frame-Options"] == "DENY"
            assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]

    with_server(test)


def test_obs_gets_a_place_in_a_full_list():
    async def test(ov, session, url):
        async def connect(agent):
            return await session.ws_connect(url + "/ws", headers={"User-Agent": agent, "Origin": url})

        first_obs = await connect(OBS)
        tabs = [await connect("Mozilla/5.0 Firefox/140.0") for _ in range(MAX_CLIENTS - 1)]
        second_obs = await connect(OBS)
        assert len(ov.clients) == MAX_CLIENTS
        assert (await asyncio.wait_for(tabs[0].receive(), 3)).type == aiohttp.WSMsgType.CLOSE  # the oldest tab
        ov.publish({"type": "test"})
        for ws in (first_obs, second_obs, tabs[1]):
            assert (await asyncio.wait_for(ws.receive_json(), 3)) == {"type": "test"}
        try:  # a tab gets no place from anybody
            await connect("Mozilla/5.0 Firefox/140.0")
            raise AssertionError("connected")
        except aiohttp.WSServerHandshakeError as e:
            assert e.status == 503

    with_server(test)


def test_only_obs_connections_are_not_replaced_by_each_other():
    async def test(ov, session, url):
        headers = {"User-Agent": OBS}
        sources = [await session.ws_connect(url + "/ws", headers=headers) for _ in range(MAX_CLIENTS)]
        async with session.get(url + "/ws", headers=headers) as r:
            assert r.status == 503
        assert len(ov.clients) == MAX_CLIENTS and not any(ws.closed for ws in sources)

    with_server(test)


def test_rejected_requests_warn_once_a_minute(caplog, monkeypatch):
    async def test(ov, session, url):
        async def bad(n):
            for _ in range(n):
                async with session.get(url + "/ws", headers={"Origin": "https://evil.example"}) as r:
                    assert r.status == 403

        with caplog.at_level(logging.WARNING, logger="multichat.overlay"):
            await bad(50)
            assert len(caplog.records) == 1
            ov._warned_at = time.monotonic() - server.WARN_EVERY
            await bad(1)
        assert len(caplog.records) == 2 and "49 more" in caplog.records[1].getMessage()

    with_server(test)


def spin(app, predicate, timeout=5):
    end = time.monotonic() + timeout
    while not predicate() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    return predicate()


def test_taken_port_keeps_the_setting_and_is_tried_again(window, app):
    w = window
    blocker = socket.create_server(("127.0.0.1", 0))
    port = w.config["overlay"]["port"] = blocker.getsockname()[1]
    try:
        w.overlay_action.setChecked(True)
        assert spin(app, lambda: str(port) in w.statusBar().currentMessage())
        assert w.overlay_action.isChecked() and w.config["overlay"]["enabled"] is True
        assert not w.overlay.running and w._overlay_retry.isActive()
        w.statusBar().clearMessage()
        w._overlay_retry.stop()
        w._overlay_retry.timeout.emit()  # the next attempt, still taken: no second message
        assert spin(app, w._overlay_retry.isActive)
        assert not w.statusBar().currentMessage()
        blocker.close()
        w._overlay_retry.stop()
        w._overlay_retry.timeout.emit()
        assert spin(app, lambda: w.overlay.running)
        assert spin(app, lambda: str(port) in w.statusBar().currentMessage())
        assert not w._overlay_retry.isActive()
    finally:
        blocker.close()
        w.overlay_action.setChecked(False)
        assert spin(app, lambda: not w.overlay.running)
    assert w.config["overlay"]["enabled"] is False and not w._overlay_retry.isActive()


def test_switched_off_while_the_port_is_taken(window, app):
    w = window
    with socket.create_server(("127.0.0.1", 0)) as blocker:
        w.config["overlay"]["port"] = blocker.getsockname()[1]
        w.overlay_action.setChecked(True)
        assert spin(app, w._overlay_retry.isActive)
        w.overlay_action.setChecked(False)
        assert not w._overlay_retry.isActive()
    assert not spin(app, lambda: w.overlay.running, 0.3)

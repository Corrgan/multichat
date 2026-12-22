# SPDX-License-Identifier: GPL-3.0-or-later
"""What starts only after the first frame, and that no chat message suffers from it."""
import asyncio
import threading

import pytest
from PyQt6.QtWidgets import QMainWindow
from test_gui import app, window  # reusable offline application fixtures  # noqa: F401

from multichat import app as main_app
from multichat.chat import translate
from multichat.chat.models import ChatMessage, Deletion
from multichat.core import logsetup

POLISH = "Dzień dobry wszystkim, jak się dzisiaj macie"


def settle(app, done, rounds=500):
    for _ in range(rounds):
        app.processEvents()
        if done():
            return True
        asyncio.run(asyncio.sleep(0.01))
    return False


@pytest.fixture
def slow_identifier(monkeypatch):
    """The language identifier isn't loaded yet; it is once the returned event is set."""
    assert translate.load_identifier()
    identifier, load, go = translate._identifier, translate.load_identifier, threading.Event()

    def slow():
        go.wait(10)
        translate._identifier = identifier
        return load()

    monkeypatch.setattr(translate, "_identifier", None)
    monkeypatch.setattr(translate, "_load_started", False)
    monkeypatch.setattr(translate, "load_identifier", slow)
    yield go
    go.set()


@pytest.fixture
def deepl(window, monkeypatch):
    sent = []

    async def fake(session, key, texts, lang, source=None, url=None, **_kw):
        sent.append((texts, source))
        return [("Hello " + t[:5], source) for t in texts]

    async def no_glossary(*_a):
        return ""

    monkeypatch.setattr(translate, "deepl", fake)
    monkeypatch.setattr(translate, "deepl_glossary", no_glossary)
    window.translations.set_key("k:fx")
    window.translations.cache.clear()
    window.config["translate_languages"] = ["pl", "ko"]
    yield sent
    window.translations.set_key("")
    window.config["translate_languages"] = None


def test_messages_before_the_identifier_is_loaded_are_translated_later(window, app, slow_identifier, deepl):
    w = window
    published = []
    w.overlay.publish = published.append
    type(w.overlay).running, before = property(lambda _s: True), type(w.overlay).running
    try:
        polish, twice = (ChatMessage("twitch", "chan", n, POLISH, user_id=n) for n in ("Ola", "Jan"))
        banned = ChatMessage("twitch", "chan", "Troll", "Wszyscy jesteście bardzo głupi ludzie", user_id="troll")
        english = ChatMessage("twitch", "chan", "Bob", "good evening everyone, how are you today")
        korean = ChatMessage("twitch", "chan", "Kim", "안녕하세요 반갑습니다")
        for m in (polish, twice, banned, english, korean):
            w.add_message(m)
        w._flush_messages()
        assert "Dzień dobry" in w.view.toPlainText()  # shown at once, without waiting
        assert settle(app, lambda: korean.translation)  # decided by its letters: needn't wait either
        assert not polish.translation
        w.apply_deletion(Deletion("twitch", user_id="troll"))

        slow_identifier.set()
        assert settle(app, lambda: polish.translation and twice.translation)
        settle(app, lambda: False, rounds=20)
    finally:
        type(w.overlay).running = before
    assert polish.translation == twice.translation == "Hello Dzień"
    assert w.view.toPlainText().count("Hello Dzień") == 2  # the lines on screen got it
    assert sum(p["text"] == "Hello Dzień" for p in published if p["type"] == "tr") == 2
    assert not english.translation and not banned.translation
    assert [t for texts, _s in deepl for t in texts].count(POLISH) == 1
    assert not w.translations.held


def test_translate_asked_for_before_the_identifier_is_loaded(window, app, slow_identifier, monkeypatch):
    """Without a DeepL key the language must be known: the request waits instead of being refused."""
    from multichat.chat import offline
    t = window.translations
    t.set_key("")
    monkeypatch.setattr(offline, "engine_available", lambda: True)
    monkeypatch.setattr(offline, "installed", lambda _pair: True)
    monkeypatch.setattr(t.offline, "translate", lambda texts, source, _lang: [f"from {source}" for _t in texts])
    window.statusBar().clearMessage()
    m = ChatMessage("twitch", "chan", "Ola", POLISH)
    t.translate_now(m)
    assert "not recognised" not in window.statusBar().currentMessage()
    slow_identifier.set()
    assert settle(app, lambda: m.translation)
    assert m.translation == "from pl"


def test_a_build_without_the_identifier_forgets_the_waiting_messages(window, app, slow_identifier, deepl, monkeypatch):
    def broken():
        slow_identifier.wait(10)
        monkeypatch.setattr(translate, "_load_failed", True)
        return False

    monkeypatch.setattr(translate, "load_identifier", broken)
    m = ChatMessage("twitch", "chan", "Ola", POLISH)
    window.add_message(m)
    window._flush_messages()
    assert len(window.translations.held) == 1
    slow_identifier.set()
    assert settle(app, lambda: not window.translations.held)
    assert not m.translation and not deepl


def test_first_frame_comes_before_what_can_wait(app):
    order = []

    class Window(QMainWindow):
        def paintEvent(self, event):
            super().paintEvent(event)
            order.append("drawn")

    win = Window()
    main_app.FirstFrame(win, lambda: order.append("then"))
    settle(app, lambda: False, rounds=5)
    assert order == []  # not shown yet
    win.show()
    assert settle(app, lambda: "then" in order)
    win.repaint()
    settle(app, lambda: False, rounds=5)
    assert order[0] == "drawn" and order.count("then") == 1
    win.close()


def test_a_window_that_is_never_drawn_doesnt_block_the_rest(app, monkeypatch):
    monkeypatch.setattr(main_app.FirstFrame, "WAIT_MS", 0)
    done, win = [], QMainWindow()
    main_app.FirstFrame(win, lambda: done.append(1))
    assert settle(app, lambda: done)
    win.show()
    settle(app, lambda: False, rounds=5)
    assert done == [1]
    win.close()


def test_building_the_window_starts_neither_thread(app, monkeypatch, request, caplog):
    started = []
    start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (started.append(self.name), start(self))[1])
    monkeypatch.setattr(translate, "_identifier", None)
    monkeypatch.setattr(translate, "_load_started", False)
    monkeypatch.setattr(logsetup, "_js_runtimes", lambda: "none found")
    with caplog.at_level("INFO"):
        logsetup.log_system_info()
        request.getfixturevalue("window")
        assert not [n for n in started if n in ("log-versions", "langid") or n.startswith("multichat-io-load")]
        assert "MultiChat" in caplog.text and "yt-dlp" not in caplog.text

        w = request.getfixturevalue("window")
        w.translations.preload(then=logsetup.log_versions)  # what main() does after the first frame
        w.translations._loader.shutdown()  # waits for it
    assert "yt-dlp" in caplog.text and "JavaScript runtimes" in caplog.text


def test_offline_engine_is_imported_beside_the_chat(window, app, monkeypatch):
    """The first message to translate offline doesn't stop the window for the import – and isn't lost."""
    from multichat.chat import offline
    assert translate.load_identifier()
    w, t = window, window.translations
    t.set_key("")
    t.cache.clear()
    w.config["translate_languages"] = ["uk", "ko"]
    ready, importing = threading.Event(), []

    def slow_import():
        if not ready.is_set():
            assert threading.current_thread() is not threading.main_thread(), "the window waits for the import"
            importing.append(1)
            ready.wait(20)
        return True

    monkeypatch.setattr(offline, "engine_available", slow_import)
    monkeypatch.setattr(offline, "installed", lambda _pair: True)
    monkeypatch.setattr(t.offline, "translate", lambda texts, source, _lang: [f"from {source}" for _t in texts])
    first, second, asked = (ChatMessage("twitch", "chan", n, x) for n, x in (
        ("Olena", "Що це за гра?"), ("Kim", "안녕하세요 반갑습니다"), ("Luc", "Bonjour à tous, c'est quoi ce jeu")))
    try:
        w.add_message(first)
        w.add_message(second)
        w._flush_messages()
        t.translate_now(asked)
        assert "Що це за гра?" in w.view.toPlainText()
        assert settle(app, lambda: importing)
        assert not first.translation
        ready.set()
        assert settle(app, lambda: first.translation and second.translation and asked.translation)
    finally:
        ready.set()
        w.config["translate_languages"] = None
    assert (first.translation, second.translation, asked.translation) == ("from uk", "from ko", "from fr")
    assert "from uk" in w.view.toPlainText() and len(importing) == 1


@pytest.mark.parametrize(("key", "models", "wanted"), [("", True, True), ("", False, False), ("k:fx", True, False)])
def test_offline_engine_is_only_preloaded_when_it_will_be_used(window, app, monkeypatch, key, models, wanted):
    from multichat.chat import offline
    imported, t = [], window.translations
    monkeypatch.setattr(offline, "engine_available", lambda: bool(imported.append(1)) or True)
    monkeypatch.setattr(offline, "installed", lambda _pair: models)
    t.set_key(key)
    t.preload()
    settle(app, lambda: t.engine_loaded, rounds=20)
    t.set_key("")
    assert bool(imported) == wanted

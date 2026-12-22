# SPDX-License-Identifier: GPL-3.0-or-later
"""Chat translation: language detection by script and the DeepL request (no network)."""
import asyncio

import pytest

from multichat.chat import translate as tr


@pytest.mark.parametrize("text, lang", [
    ("主播你好，今天玩什么游戏？", "zh"),
    ("こんにちは、今日は何を作りますか", "ja"),
    ("配信ありがとう", "ja"),  # kanji with kana is Japanese, not Chinese
    ("안녕하세요 반갑습니다", "ko"),
    ("Привіт, як справи? Дякую за стрім", "uk"),
    ("Слава Україні!", "uk"),
    ("Що це за гра?", "uk"),  # Ukrainian without its own letters
    ("Привет, как дела? Это стрим", "uk"),  # any Cyrillic chat text falls under the "Ukrainian" option
    ("Καλησπέρα σε όλους", "el"),
])
def test_detects_clear_scripts(text, lang):
    assert tr.detect(text) == lang


@pytest.mark.parametrize("text", [
    "KEKW 123 !!!",
    "",
])
def test_unclear_text_is_not_detected(text):
    assert tr.detect(text) is None


def test_one_foreign_character_does_not_decide():
    assert tr.detect("hello chat, 你 is a nice stream today") in (None, "en")  # English line, one Chinese name


def test_only_ukrainian_is_offered_for_cyrillic():
    # Bulgarian/Kyrgyz etc. are not offered separately: all Cyrillic text falls under "Ukrainian"
    assert not {"bg", "ky", "mk", "sr", "be", "kk"} & set(tr.LANGUAGES) and "uk" in tr.DEFAULT_ON
    assert len(set(tr.LANGUAGES)) == len(tr.LANGUAGES) and "zt" not in tr.LANGUAGES
    assert "uk" not in tr.SOURCES  # the exact Cyrillic source language is left to DeepL


@pytest.mark.parametrize("text, lang", [
    ("שלום לכולם מה המשחק", "he"),
    ("नमस्ते दोस्तों क्या हाल है", "hi"),
    ("สวัสดีครับทุกคน", "th"),
])
def test_detects_more_scripts(text, lang):
    assert tr.detect(text) == lang


@pytest.fixture
def identifier():
    assert tr.load_identifier()


@pytest.mark.parametrize("text, app, lang", [
    ("que pasa amigos todo bien", "de", "es"),
    ("c'est quoi ce jeu", "de", "fr"),
    ("what game is this", "de", "en"),
    ("jak się masz", "en", "pl"),
    ("ich bin gerade beim zocken", "de", "de"),  # the viewer's own language is recognised as such
    ("lol", "de", None),  # one word: never classified
    ("gg wp", "de", None),  # not sure enough
])
def test_detects_latin_languages_offline(identifier, text, app, lang):
    assert tr.detect(text, app) == lang


def test_latin_languages_are_only_translated_when_enabled(identifier):
    assert tr.wanted("what game is this", ["en"], "de") == "en"
    assert tr.wanted("what game is this", ["es", "fr"], "de") is None  # English, not enabled
    assert tr.wanted("what game is this", ["en"], "en") is None  # the app language itself


def test_latin_detection_waits_for_the_identifier(monkeypatch):
    started = []
    monkeypatch.setattr(tr, "_identifier", None)
    monkeypatch.setattr(tr, "_load_started", False)
    monkeypatch.setattr(tr.threading, "Thread", lambda **kw: type("T", (), {"start": lambda s: started.append(kw)})())
    assert tr.detect("what game is this", "de") is None  # not loaded yet: not classified
    assert started and started[0]["target"] is tr.load_identifier
    assert tr.detect("主播你好，今天玩什么？") == "zh"  # scripts need no identifier


def test_language_names_are_native_and_cover_all():
    names = tr.language_names()
    assert set(names) == set(tr.LANGUAGES)
    assert names["de"] == "Deutsch" and names["uk"] == "Українська" and names["es"] == "Español" and names["en"] == "English"
    assert list(names.values()) == sorted(names.values(), key=str.casefold)


def test_defaults_follow_the_app_language():
    assert tr.default_languages("de") == ["zh", "ja", "ko", "uk"]
    assert tr.default_languages("zh_CN") == ["ja", "ko", "uk"]
    assert tr.default_languages("ja") == ["zh", "ko", "uk"]
    assert tr.clean_languages(None) is None
    assert tr.clean_languages(["uk", "xx", "zh", 3]) == ["zh", "uk"]


def test_wanted_only_enabled_and_not_the_app_language():
    assert tr.wanted("主播你好，今天玩什么", ["zh"], "de") == "zh"
    assert tr.wanted("主播你好，今天玩什么", ["ja"], "de") is None
    assert tr.wanted("主播你好，今天玩什么", ["zh"], "zh_CN") is None


MIXED_LINES = (
    "主播你好，今天玩什么", "配信ありがとう", "안녕하세요 반갑습니다", "Привіт, як справи?", "Καλησπέρα σε όλους",
    "שלום לכולם מה המשחק", "नमस्ते दोस्तों क्या हाल है", "สวัสดีครับทุกคน", "مرحبا كيف حالكم اليوم يا شباب",
    "سلام بچه ها امروز چه بازی می کنید", "آپ سب کیسے ہیں آج کون سا کھیل ہے",
    "what game is this", "que pasa amigos todo bien", "jak się masz", "c'est quoi ce jeu", "ich bin gerade beim zocken",
    "kurwa", "hurensohn", "puta madre", "lol", "gg wp", "KEKW 123 !!!", "",
    # scripts mixed: which one decides must not depend on what is switched on
    "hello chat, 你 is a nice stream today", "hello 你好 ok", "Привет что за game is this", "مرحبا hello how are you",
    "lol 안녕하세요", "que это значит", "nice كيف", "ой ok",
)


@pytest.mark.parametrize("app", ["de", "en", "ja", "zh_CN"])
def test_switched_off_scripts_are_skipped_without_losing_a_translation(identifier, app):
    """wanted() stops early where no switched-on language can match; its answers stay those of
    the full detection, for every single language and for sets of them."""
    choices = [[code] for code in tr.LANGUAGES]
    choices += [[], list(tr.DEFAULT_ON), list(tr.LANGUAGES), ["ar", "pl"], ["fa", "uk"], ["zh", "en"], ["he", "ur", "tr"]]
    hits = 0
    for text in MIXED_LINES:
        full = tr.detect(text, app)
        for enabled in choices:
            expected = full if full in enabled and full != tr.base(app) else None
            assert tr.wanted(text, enabled, app) == expected, (text, enabled)
            hits += expected is not None
    assert hits > 60


@pytest.mark.parametrize("enabled, asked", [
    (tr.DEFAULT_ON, []),
    ([], []),
    (["de"], []),  # only the app language: never translated
    (["uk", "ar"], ["arabic"]),
    (["zh", "en"], ["latin"]),
    (["fa", "pl"], ["arabic", "latin"]),
])
def test_identifier_is_only_asked_for_scripts_that_are_switched_on(monkeypatch, enabled, asked):
    calls = []
    monkeypatch.setattr(tr, "_identify",
                        lambda _text, languages: calls.append("latin" if "en" in languages else "arabic"))
    monkeypatch.setattr(tr, "_insult_language", lambda _text: calls.append("insults"))
    tr.wanted("مرحبا كيف حالكم اليوم", enabled, "de")
    tr.wanted("what game is this", enabled, "de")
    assert [c for c in calls if c != "insults"] == asked
    assert ("insults" in calls) == ("latin" in asked)


class FakeResponse:
    def __init__(self, status, data):
        self.status, self.data = status, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def json(self, content_type=None):
        return self.data


class FakeSession:
    def __init__(self, status=200, data=None):
        self.status, self.data, self.calls = status, data, []

    def post(self, url, json=None, headers=None):
        self.calls.append((url, json, headers))
        return FakeResponse(self.status, self.data)


def test_deepl_request_and_answer():
    s = FakeSession(data={"translations": [{"text": "Hallo‮ Streamer", "detected_source_language": "ZH"}]})  # noqa: PLE2502 – bidi controls are the test input
    out = asyncio.run(tr.deepl(s, "abc:fx", ["主播你好"], "de", "zh"))
    assert out == [("Hallo Streamer", "zh")]  # direction overrides from the answer are removed
    url, body, headers = s.calls[0]
    assert url == "https://api-free.deepl.com/v2/translate"
    assert body == {"text": ["主播你好"], "target_lang": "DE", "source_lang": "ZH"}
    assert headers == {"Authorization": "DeepL-Auth-Key abc:fx"}
    asyncio.run(tr.deepl(s, "pro-key", ["x"], "zh_CN"))
    assert s.calls[1][0] == "https://api.deepl.com/v2/translate"
    assert s.calls[1][1] == {"text": ["x"], "target_lang": "ZH-HANS"}  # unknown source: DeepL detects it


@pytest.mark.parametrize("status, data", [(403, {}), (456, {}), (500, {}), (200, {"translations": []}),
                                          (200, ["no dict"])])
def test_deepl_errors_raise_a_readable_error(status, data):
    with pytest.raises(tr.TranslateError):
        asyncio.run(tr.deepl(FakeSession(status, data), "k", ["主播你好"], "de"))


# Fable review of the offline translation (01.12.2026)
def test_arabic_script_waits_for_the_identifier(monkeypatch):
    monkeypatch.setattr(tr, "_identifier", None)
    monkeypatch.setattr(tr, "_load_started", True)  # loading, not ready yet
    assert tr.detect("سلام چطوری خوبی؟ این بازی چیه") is None  # not sent as Arabic before it is known
    monkeypatch.setattr(tr, "_load_failed", True)
    assert tr.detect("مرحبا كيف حالك") == "ar"  # a build without the identifier still translates it


@pytest.mark.parametrize("text, lang", [
    ("مرحبا كيف حالك", "ar"),
    ("سلام چطوری خوبی؟ این بازی چیه", "fa"),
])
def test_arabic_script_languages(identifier, text, lang):
    assert tr.detect(text) == lang


@pytest.mark.parametrize("text", [
    "kako si brate, šta radiš danas",  # Croatian/Serbian: not offered, used to count as Slovenian
    "dobar dan svima, kako ste",
    "hoe gaan dit met julle almal vandag",  # Afrikaans, used to count as Dutch
])
def test_languages_we_do_not_offer_are_not_taken_for_a_neighbour(identifier, text):
    assert tr.detect(text, "de") is None

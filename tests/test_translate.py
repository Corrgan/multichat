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
    ("مرحبا كيف حالك", "ar"),
    ("Καλησπέρα σε όλους", "el"),
])
def test_detects_clear_scripts(text, lang):
    assert tr.detect(text) == lang


@pytest.mark.parametrize("text", [
    "hello chat, 你 is a nice stream today",  # one Chinese character in an English line
    "KEKW 123 !!!",
    "",
])
def test_unclear_text_is_not_detected(text):
    assert tr.detect(text) is None


def test_only_ukrainian_is_offered_for_cyrillic():
    assert [c for c in tr.LANGUAGES if c not in ("zh", "ja", "ko", "ar", "el")] == ["uk"] and "uk" in tr.DEFAULT_ON
    assert "uk" not in tr.SOURCES  # the exact Cyrillic source language is left to DeepL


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
    s = FakeSession(data={"translations": [{"text": "Hallo‮ Streamer", "detected_source_language": "ZH"}]})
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

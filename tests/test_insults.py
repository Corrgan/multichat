# SPDX-License-Identifier: GPL-3.0-or-later
"""Insult word list (chat/insults.py): language evidence for short abusive lines and the DeepL
glossary that keeps their translation untoned (no network). The words come from the data file."""
import asyncio
import json

import pytest

from multichat.chat import insults
from multichat.chat import translate as tr
from multichat.core.paths import resource

DATA = {k: v for k, v in json.loads(resource("insults.json").read_text(encoding="utf-8")).items()
        if not k.startswith("_")}


@pytest.fixture
def identifier():
    assert tr.load_identifier()


def _only_in(lang):
    """Words of lang that no other language lists."""
    others = {w for other, d in DATA.items() if other != lang for w in d["words"]}
    return [w for w in DATA[lang]["words"] if w not in others]


def test_data_file_is_consistent():
    assert set(DATA) <= set(tr.LATIN_LANGUAGES)  # Latin-script languages only (other scripts are detected by letters)
    for lang, d in DATA.items():
        for w in d["words"]:
            assert w == w.lower() and " " not in w, (lang, w)
        for p in d["phrases"]:
            assert p == p.lower() and " " in p, (lang, p)
        for target in insults.GLOSSARY_TARGETS:
            for term, meaning in d.get(target, {}).items():
                assert term in d["words"] or term in d["phrases"], (lang, target, term)
                assert meaning.strip() and "\t" not in meaning and "\n" not in meaning
        assert len(set(d["words"])) == len(d["words"])


@pytest.mark.parametrize("lang", sorted(DATA))
def test_a_single_insult_word_names_its_language(identifier, lang):
    word = _only_in(lang)[0]
    assert tr.detect(word, "ja") == lang  # one word: the identifier alone never decides
    assert tr.detect(word.upper(), "ja") == lang or lang == "tr"  # Turkish dotless i does not lower back


@pytest.mark.parametrize("lang", sorted(DATA))
def test_phrases_name_their_language(identifier, lang):
    for phrase in DATA[lang]["phrases"]:
        assert lang in insults.languages(phrase)[0]
        assert tr.detect(phrase, "ja") in insults.languages(phrase)[0] | {lang}


def test_insults_are_translated_only_if_their_language_is_enabled(identifier):
    word = _only_in("pl")[0]
    assert tr.wanted(word, ["pl"], "de") == "pl"  # a short insult line is still recognised
    assert tr.wanted(word, [], "de") is None
    assert tr.wanted("jak się masz", [], "de") is None


def test_english_swearing_is_not_translated_when_english_is_off(identifier):
    line = "my god fighting shamans is obnoxious as fuck"
    assert tr.wanted(line, ["pl", "es"], "de") is None
    assert tr.wanted(line, ["en"], "de") == "en"


def test_insults_in_the_app_language_are_not_translated(identifier):
    assert tr.wanted(_only_in("de")[0], [], "de") is None
    assert tr.wanted(_only_in("en")[0], [], "en") is None


def test_one_foreign_swear_word_does_not_make_a_line_foreign(identifier):
    # a German line with one English swear word: under a third of its words → not English
    line = f"was war das denn für ein {_only_in('en')[0]} heute"
    assert tr.detect(line, "de") != "en"


def test_shared_words_follow_the_identifier(identifier, monkeypatch):
    shared = {w: {lang} for lang, d in DATA.items() for w in d["words"]}
    for lang, d in DATA.items():
        for w in d["words"]:
            shared[w].add(lang)
    word, langs = next((w, ls) for w, ls in sorted(shared.items()) if len(ls) > 1)
    assert tr.detect(word, "ja") in langs


def test_ordinary_words_and_emotes_are_left_alone(identifier):
    for text in ("LUL", "fan of the game", "gg", "con", "hora"):
        assert not insults.languages(text)[0], text


def test_glossary_dictionaries():
    dicts = insults.glossary_dictionaries()
    pairs = [(d["source_lang"], d["target_lang"]) for d in dicts]
    assert len(pairs) == len(set(pairs)) and all(s != t for s, t in pairs)
    for d in dicts:
        lines = d["entries"].split("\n")
        assert all(len(line.split("\t")) == 2 for line in lines)
        assert d["entries_format"] == "tsv"
    assert insults.has_glossary("es", "de") and insults.has_glossary("es", "en")
    assert not insults.has_glossary("es", "ja") and not insults.has_glossary(None, "de")
    assert not insults.has_glossary("de", "de")
    assert insults.glossary_name().startswith(insults.GLOSSARY_PREFIX)
    assert insults.glossary_name() == insults.glossary_name()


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
    def __init__(self, listed=(), post_status=200):
        self.listed, self.post_status, self.calls = list(listed), post_status, []

    def get(self, url, headers=None):
        self.calls.append(("GET", url, None))
        return FakeResponse(200, {"glossaries": self.listed})

    def delete(self, url, headers=None):
        self.calls.append(("DELETE", url, None))
        return FakeResponse(204, None)

    def post(self, url, json=None, headers=None):
        self.calls.append(("POST", url, json))
        if url.endswith("/v2/translate"):
            return FakeResponse(200, {"translations": [{"text": "x", "detected_source_language": "ES"}]})
        return FakeResponse(self.post_status, {"glossary_id": "neu-1"})


def test_glossary_is_reused_by_name():
    s = FakeSession(listed=[{"name": insults.glossary_name(), "glossary_id": "da-1"},
                           {"name": "fremd", "glossary_id": "f"}])
    assert asyncio.run(tr.deepl_glossary(s, "k:fx")) == "da-1"
    assert [c[0] for c in s.calls] == ["GET"]  # foreign glossaries are left alone
    assert s.calls[0][1] == "https://api-free.deepl.com/v3/glossaries"


def test_glossary_of_an_older_word_list_is_replaced():
    s = FakeSession(listed=[{"name": insults.GLOSSARY_PREFIX + "alt", "glossary_id": "alt-1"}])
    assert asyncio.run(tr.deepl_glossary(s, "pro")) == "neu-1"
    assert ("DELETE", "https://api.deepl.com/v3/glossaries/alt-1", None) in s.calls
    post = next(c for c in s.calls if c[0] == "POST")
    assert post[2]["name"] == insults.glossary_name() and post[2]["dictionaries"] == insults.glossary_dictionaries()


def test_glossary_creation_failure_raises():
    with pytest.raises(tr.TranslateError):
        asyncio.run(tr.deepl_glossary(FakeSession(post_status=456), "k"))


def test_translate_request_uses_the_glossary_only_with_a_source_language():
    s = FakeSession()
    asyncio.run(tr.deepl(s, "k", ["x"], "de", "es", glossary="g-1"))
    assert s.calls[-1][2]["glossary_id"] == "g-1" and s.calls[-1][2]["source_lang"] == "ES"
    asyncio.run(tr.deepl(s, "k", ["x"], "de", None, glossary="g-1"))
    assert "glossary_id" not in s.calls[-1][2]

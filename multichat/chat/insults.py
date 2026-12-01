# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Insults and swear words per language (resources/insults.json), for moderators.

Not a filter: abusive lines are short and slangy, so the language identifier is rarely sure
of them and they went untranslated. A known insult is evidence of the line's language (also
for a single word), and such lines are translated whatever languages are enabled. The DeepL
glossary built from the same file keeps the translation from being toned down."""
from __future__ import annotations

import functools
import hashlib
import json
import re

from ..core.paths import resource

GLOSSARY_PREFIX = "MultiChat insults "
GLOSSARY_TARGETS = ("de", "en")  # app languages with glossary entries in the file
_TOKEN = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")  # words, hyphenated ones whole (foda-se, du-te)


@functools.cache
def _data() -> dict:
    raw = json.loads(resource("insults.json").read_text(encoding="utf-8"))
    return {lang: d for lang, d in raw.items() if not lang.startswith("_")}


@functools.cache
def _index() -> tuple[dict, list]:
    words: dict = {}
    phrases: list = []
    for lang, d in _data().items():
        for w in d.get("words", ()):
            words.setdefault(w, set()).add(lang)
        for p in d.get("phrases", ()):
            phrases.append((p, lang))
    return words, phrases


def _tokens(text: str) -> list[str]:
    # lower(), not casefold(): casefold turns ß into ss and ı stays distinct either way
    return _TOKEN.findall(text.lower())


def languages(text: str) -> tuple[set[str], int, int]:
    """(languages whose insults occur in text, words that are part of an insult, words in text)."""
    tokens = _tokens(text)
    words, phrases = _index()
    found: set[str] = set()
    hit = [False] * len(tokens)
    for i, t in enumerate(tokens):
        if t in words:
            found |= words[t]
            hit[i] = True
    for phrase, lang in phrases:
        p = phrase.split()
        for i in range(len(tokens) - len(p) + 1):
            if tokens[i:i + len(p)] == p:
                found.add(lang)
                hit[i:i + len(p)] = [True] * len(p)
    return found, sum(hit), len(tokens)


def glossary_dictionaries() -> list[dict]:
    """The DeepL v3 glossary dictionaries: one per (source language, app language) pair with entries."""
    out = []
    for source, d in sorted(_data().items()):
        for target in GLOSSARY_TARGETS:
            entries = d.get(target) or {}
            if source == target or not entries:
                continue
            tsv = "\n".join(f"{s}\t{t}" for s, t in sorted(entries.items()))
            out.append({"source_lang": source, "target_lang": target, "entries": tsv, "entries_format": "tsv"})
    return out


def has_glossary(source: str | None, app_lang: str) -> bool:
    target = app_lang.split("_")[0]
    return bool(source) and target in GLOSSARY_TARGETS and bool(_data().get(source, {}).get(target))


def glossary_name() -> str:
    """Name with a hash of the entries: a changed word list gets a new glossary, the old one is removed."""
    digest = hashlib.sha256(json.dumps(glossary_dictionaries(), sort_keys=True).encode()).hexdigest()[:12]
    return GLOSSARY_PREFIX + digest

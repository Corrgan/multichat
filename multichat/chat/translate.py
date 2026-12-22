# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Chat message translation: which language a message is in, and DeepL.

Languages with a script of their own are told apart by their letters. Text in Latin script
is classified by a small offline language identifier (py3langid, loaded in the background on
first use) – only when it is sure and the line has at least two words. A message that is not
clearly one language is never translated automatically (the right-click "Translate" works
for any message). The "Ukrainian" option covers all Cyrillic chat text: viewers switch
between languages, so DeepL is left to recognise the exact source language."""
from __future__ import annotations

import logging
import re
import threading

from ..core.i18n import _
from . import insults
from .models import _SPOOF_RE, _clean_text

log = logging.getLogger("multichat")

# languages with a script of their own: decided by the letters
SCRIPT_LANGUAGES = ("zh", "ja", "ko", "uk", "ar", "fa", "ur", "he", "hi", "bn", "th", "el")
# Latin-script languages: decided by the language identifier
LATIN_LANGUAGES = ("az", "ca", "cs", "da", "de", "en", "eo", "es", "et", "eu", "fi", "fr", "ga", "gl", "hu",
                   "id", "it", "lt", "lv", "ms", "nb", "nl", "pl", "pt", "ro", "sk", "sl", "sq", "sv", "sw",
                   "tl", "tr", "vi")
# source languages offered in the settings
LANGUAGES = SCRIPT_LANGUAGES + LATIN_LANGUAGES
DEFAULT_ON = ("zh", "ja", "ko", "uk")
MAX_TRANSLATION = 1000  # characters kept of a translation (DeepL can lengthen short CJK text)
MIN_CONFIDENCE = 0.6  # identifier probability needed for a Latin-script or Arabic-script language
MIN_WORDS = 2  # words (2+ letters) a Latin-script line needs before it is classified

_HANGUL = r"ᄀ-ᇿ㄰-㆏가-힯"
_KANA = r"぀-ヿㇰ-ㇿｦ-ﾟ"
_HAN = r"㐀-䶿一-鿿豈-﫿"
_SCRIPTS = {
    "hangul": re.compile(f"[{_HANGUL}]"),
    "kana": re.compile(f"[{_KANA}]"),
    "japanese": re.compile(f"[{_KANA}{_HAN}]"),
    "han": re.compile(f"[{_HAN}]"),
    "cyrillic": re.compile(r"[Ѐ-ӿ]"),
    "arabic": re.compile(r"[؀-ۿݐ-ݿ]"),
    "greek": re.compile(r"[Ͱ-Ͽ]"),
}
_SCRIPTS.update({
    "hebrew": re.compile("[֐-׿]"),
    "devanagari": re.compile("[ऀ-ॿ]"),
    "bengali": re.compile("[ঀ-৿]"),
    "thai": re.compile("[฀-๿]"),
    "latin": re.compile("[A-Za-zÀ-ɏḀ-ỿ]"),
})
_LETTER = re.compile(r"[^\W\d_]")
# two kana or han characters in a row: Japanese and Chinese text has that, the single ones in
# kaomoji don't (the middle dots and the arm "彡" don't count)
_CJK_RUN = re.compile(f"(?:(?![・･彡])[{_KANA}{_HAN}]){{2}}")
_WORD = re.compile(r"[^\W\d_]{2,}")
_ARABIC_SCRIPT = ("ar", "fa", "ur")
_ID_CODE = {"nb": "no"}  # our code -> the identifier's code where they differ
_PLAIN_NAMES = {"en": "English", "es": "Español", "zh": "中文", "id": "Bahasa Indonesia", "ms": "Bahasa Melayu"}

# app language -> DeepL target code
TARGETS = {"de": "DE", "en": "EN-US", "es": "ES", "fr": "FR", "ja": "JA", "zh_CN": "ZH-HANS"}
# source languages named to DeepL (others are left to its own detection); Cyrillic text ("uk")
# is always left to DeepL's detection
SOURCES = {"zh": "ZH", "ja": "JA", "ko": "KO", "ar": "AR", "el": "EL", "cs": "CS", "da": "DA", "de": "DE",
           "en": "EN", "es": "ES", "et": "ET", "fi": "FI", "fr": "FR", "hu": "HU", "id": "ID", "it": "IT",
           "lt": "LT", "lv": "LV", "nb": "NB", "nl": "NL", "pl": "PL", "pt": "PT", "ro": "RO", "sk": "SK",
           "sl": "SL", "sv": "SV", "tr": "TR"}

_identifier = None  # py3langid LanguageIdentifier once loaded
_load_failed = False  # py3langid unusable in this build
_lock = threading.Lock()
_load_started = False


def load_identifier() -> bool:
    """Load the language identifier now (about a second); False if py3langid is unusable."""
    global _identifier, _load_failed
    with _lock:
        if _identifier is None:
            try:
                from py3langid.langid import MODEL_FILE, LanguageIdentifier
                # all of its ~97 languages: a language we do not offer must win as itself instead of
                # being counted for its closest offered neighbour (Croatian as Slovenian)
                ident = LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)
            except Exception:  # without it only Latin-script detection is off
                log.exception("Language identifier unavailable")
                _load_failed = True
                return False
            _identifier = ident
    return True


def _ready_identifier():
    """The identifier if loaded; otherwise start loading it in the background and return None
    (messages before it is ready are simply not classified)."""
    global _load_started
    if _identifier is None and not _load_started:
        _load_started = True
        threading.Thread(target=load_identifier, name="langid", daemon=True).start()
    return _identifier


def undecided(source: str | None) -> bool:
    """Whether detect() may answer otherwise than source once the identifier is loaded (not for
    the languages decided by their letters)."""
    by_letters = source in SCRIPT_LANGUAGES and source not in _ARABIC_SCRIPT
    return _identifier is None and not _load_failed and not by_letters


def _identify(text: str, candidates) -> str | None:
    """The most likely of candidates if it is also the most likely language overall and the
    identifier is sure enough among the candidates, else None."""
    ident = _ready_identifier()
    if ident is None:
        return None
    codes = {_ID_CODE.get(c, c): c for c in candidates}
    ranking = ident.rank(text)
    if not ranking or ranking[0][0] not in codes:
        return None  # a language we do not offer (or the line is too unclear)
    total = sum(p for c, p in ranking if c in codes)
    code, p = ranking[0]
    return codes[code] if total > 0 and p / total >= MIN_CONFIDENCE else None


def language_names() -> dict[str, str]:
    """The offered source languages, each named in its own language ("Deutsch", "Español"), sorted."""
    from PyQt6.QtCore import QLocale
    names = {}
    for code in LANGUAGES:
        # Qt names the default country's variant ("American English", "简体中文"): plain names instead
        name = _PLAIN_NAMES.get(code) or QLocale(code).nativeLanguageName() or code
        names[code] = name[:1].upper() + name[1:]
    return dict(sorted(names.items(), key=lambda kv: kv[1].casefold()))


def base(lang: str) -> str:
    """App language code -> source language code ("zh_CN" -> "zh")."""
    return lang.split("_")[0]


def default_languages(app_lang: str) -> list[str]:
    """Languages translated out of the box: the CJK languages and Ukrainian, minus the app's own."""
    return [c for c in DEFAULT_ON if c != base(app_lang)]


def clean_languages(value) -> list[str] | None:
    """The configured list (None = not chosen yet: follow default_languages)."""
    if not isinstance(value, list):
        return None
    return [c for c in LANGUAGES if c in value]


def detect(text: str, app_lang: str | None = None, among=None) -> str | None:
    """Language of text if it is clear, else None. With `among` only these languages matter:
    the identifier (~0.4 ms per line) is not asked for a script none of them is written in.

    A script must hold at least a third of the letters (and two of them), so an English
    line with one Chinese name stays English. Latin-script and Arabic-script text is
    classified by the identifier and only accepted when the best of all its languages is
    an offered one (the app languages are all among them), so a line in the viewer's own
    language or in a language we do not offer is not taken for its closest neighbour."""
    letters = len(_LETTER.findall(text))
    if not letters:
        return None

    def enough(script: str) -> bool:
        n = len(_SCRIPTS[script].findall(text))
        return n >= 2 and n * 3 >= letters

    if enough("hangul"):
        return "ko"
    cjk_text = _CJK_RUN.search(text)
    if cjk_text and _SCRIPTS["kana"].search(text) and enough("japanese"):
        return "ja"  # Japanese mixes kana and kanji; kanji alone read as Chinese
    for script, lang in (("han", "zh"), ("cyrillic", "uk"), ("hebrew", "he"), ("devanagari", "hi"),
                         ("bengali", "bn"), ("thai", "th"), ("greek", "el")):
        if enough(script) and (lang != "zh" or cjk_text):
            return lang
    if enough("arabic"):
        if among is not None and not among.intersection(_ARABIC_SCRIPT):
            return None
        # without the identifier (not loaded yet) Persian or Urdu must not be sent as Arabic;
        # only a build without it at all falls back to Arabic
        return "ar" if _load_failed else _identify(text, _ARABIC_SCRIPT)
    if enough("latin"):
        if among is not None and not among.intersection(LATIN_LANGUAGES):
            return None
        lang = _identify(text, LATIN_LANGUAGES) if len(_WORD.findall(text)) >= MIN_WORDS else None
        return lang or _insult_language(text)
    return None


def _insult_language(text: str) -> str | None:
    """Language of the insults in a Latin-script line the identifier is unsure of (or too short
    for), if they make up at least a third of its words. Several candidates: the one the
    identifier ranks highest."""
    found, hits, words = insults.languages(text)
    found &= set(LATIN_LANGUAGES)
    if not found or hits * 3 < words:
        return None
    if len(found) == 1:
        return next(iter(found))
    ident = _ready_identifier()
    if ident is None:
        return min(found)
    order = {code: i for i, (code, _p) in enumerate(ident.rank(text))}
    return min(found, key=lambda c: (order.get(_ID_CODE.get(c, c), len(order)), c))


def wanted(text: str, enabled, app_lang: str) -> str | None:
    """Source language if this message should be translated automatically: only a configured
    language (user 2026-12-09: English lines with a swear word were translated although English
    was off). Insults only help detect() name the language of short lines."""
    targets = set(enabled) - {base(app_lang)}
    lang = detect(text, app_lang, targets) if targets else None
    return lang if lang in targets else None


class TranslateError(Exception):
    """A translation failed; str() is a translated message for the status bar."""


def deepl_url(key: str) -> str:
    # free-plan keys end in ":fx" and only work on the free endpoint
    host = "api-free.deepl.com" if key.endswith(":fx") else "api.deepl.com"
    return f"https://{host}/v2/translate"


def glossaries_url(key: str) -> str:
    return deepl_url(key).replace("/v2/translate", "/v3/glossaries")


async def deepl(session, key: str, texts: list[str], app_lang: str, source: str | None = None,
                url: str | None = None, glossary: str | None = None) -> list[tuple[str, str]]:
    """Translate texts into the app language. Returns (translation, detected source code) per text.
    A glossary (id) only applies with a known source language, as DeepL requires."""
    body = {"text": texts, "target_lang": TARGETS.get(app_lang, "EN-US")}
    if source in SOURCES:
        body["source_lang"] = SOURCES[source]
        if glossary:
            body["glossary_id"] = glossary
    headers = {"Authorization": f"DeepL-Auth-Key {key}"}
    async with session.post(url or deepl_url(key), json=body, headers=headers) as r:
        if r.status == 403:
            raise TranslateError(_("DeepL rejected the key"))
        if r.status == 456:
            raise TranslateError(_("DeepL quota for this month used up"))
        if r.status != 200:
            raise TranslateError(_("DeepL error {status}").format(status=r.status))
        data = await r.json(content_type=None)
    items = data.get("translations") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(texts):
        raise TranslateError(_("DeepL sent an unexpected answer"))
    out = []
    for item in items:
        item = item if isinstance(item, dict) else {}
        detected = str(item.get("detected_source_language") or "").lower()
        out.append((clean_translation(item.get("text") or ""), detected))
    return out


async def deepl_glossary(session, key: str, url: str | None = None) -> str:
    """Id of the insult glossary (insults.py) in this DeepL account: an existing one with the
    current name, else a new one; glossaries of older word lists are deleted. Raises on failure."""
    url = url or glossaries_url(key)
    headers = {"Authorization": f"DeepL-Auth-Key {key}"}
    name = insults.glossary_name()
    async with session.get(url, headers=headers) as r:
        if r.status != 200:
            raise TranslateError(_("DeepL error {status}").format(status=r.status))
        listed = (await r.json(content_type=None) or {}).get("glossaries") or []
    found = None
    for g in listed:
        if not isinstance(g, dict) or not str(g.get("name", "")).startswith(insults.GLOSSARY_PREFIX):
            continue
        if g.get("name") == name and found is None:
            found = str(g.get("glossary_id") or "")
        else:  # an older word list (or a duplicate): remove, glossaries count against the account
            async with session.delete(f"{url}/{g.get('glossary_id')}", headers=headers):
                pass
    if found:
        return found
    body = {"name": name, "dictionaries": insults.glossary_dictionaries()}
    async with session.post(url, json=body, headers=headers) as r:
        if r.status not in (200, 201):
            raise TranslateError(_("DeepL error {status}").format(status=r.status))
        data = await r.json(content_type=None) or {}
    gid = str(data.get("glossary_id") or "")
    if not gid:
        raise TranslateError(_("DeepL sent an unexpected answer"))
    return gid


def clean_translation(text: str) -> str:
    """A translation as shown above the original in the same line: no direction overrides or
    line breaks, at most MAX_TRANSLATION characters (DeepL and the offline models alike)."""
    return " ".join(_SPOOF_RE.sub(" ", _clean_text(text)).split())[:MAX_TRANSLATION]

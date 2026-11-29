# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Chat message translation: which language a message is in (by its script), and DeepL.

Only languages that can be told apart by their letters are detected – a message that is
not clearly one of them is never translated automatically (the right-click "Translate"
works for any message). Russian is deliberately not offered: Ukrainian is detected by
its own letters, and Cyrillic text without them stays untouched."""
from __future__ import annotations

import logging
import re

from ..core.i18n import _
from .models import _SPOOF_RE, _clean_text

log = logging.getLogger("multichat")

# source languages offered in the settings, in display order
LANGUAGES = ("zh", "ja", "ko", "uk", "ar", "el")
DEFAULT_ON = ("zh", "ja", "ko", "uk")
MAX_TRANSLATION = 1000  # characters kept of a translation (DeepL can lengthen short CJK text)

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
_UKRAINIAN = re.compile(r"[іїєґІЇЄҐ]")
_RUSSIAN = re.compile(r"[ыэъёЫЭЪЁ]")
_LETTER = re.compile(r"[^\W\d_]")

# app language -> DeepL target code
TARGETS = {"de": "DE", "en": "EN-US", "es": "ES", "fr": "FR", "ja": "JA", "zh_CN": "ZH-HANS"}
SOURCES = {"zh": "ZH", "ja": "JA", "ko": "KO", "uk": "UK", "ar": "AR", "el": "EL"}


def language_names() -> dict[str, str]:
    """Names of the offered source languages in the app language (literals for the catalogs)."""
    return {"zh": _("Chinese"), "ja": _("Japanese"), "ko": _("Korean"), "uk": _("Ukrainian"),
            "ar": _("Arabic"), "el": _("Greek")}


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


def detect(text: str) -> str | None:
    """Language of text if its script says so clearly, else None.

    At least a third of the letters (and two of them) must be in the script, so an
    English line with one Chinese name stays English."""
    letters = len(_LETTER.findall(text))
    if not letters:
        return None

    def enough(script: str) -> bool:
        n = len(_SCRIPTS[script].findall(text))
        return n >= 2 and n * 3 >= letters

    if enough("hangul"):
        return "ko"
    if _SCRIPTS["kana"].search(text) and enough("japanese"):
        return "ja"  # Japanese mixes kana and kanji; kanji alone read as Chinese
    if enough("han"):
        return "zh"
    if enough("cyrillic"):
        # Ukrainian only by its own letters; Russian letters (or both) leave it undetected
        return "uk" if _UKRAINIAN.search(text) and not _RUSSIAN.search(text) else None
    if enough("arabic"):
        return "ar"
    if enough("greek"):
        return "el"
    return None


def wanted(text: str, enabled, app_lang: str) -> str | None:
    """Source language if this message should be translated automatically."""
    lang = detect(text)
    return lang if lang and lang in enabled and lang != base(app_lang) else None


class TranslateError(Exception):
    """A translation failed; str() is a translated message for the status bar."""


def deepl_url(key: str) -> str:
    # free-plan keys end in ":fx" and only work on the free endpoint
    host = "api-free.deepl.com" if key.endswith(":fx") else "api.deepl.com"
    return f"https://{host}/v2/translate"


async def deepl(session, key: str, texts: list[str], app_lang: str, source: str | None = None,
                url: str | None = None) -> list[tuple[str, str]]:
    """Translate texts into the app language. Returns (translation, detected source code) per text."""
    body = {"text": texts, "target_lang": TARGETS.get(app_lang, "EN-US")}
    if source in SOURCES:
        body["source_lang"] = SOURCES[source]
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
        # shown above the original in the same line: no direction overrides or line breaks
        text = " ".join(_SPOOF_RE.sub(" ", _clean_text(item.get("text") or "")).split())[:MAX_TRANSLATION]
        detected = str(item.get("detected_source_language") or "").lower()
        out.append((text, detected))
    return out

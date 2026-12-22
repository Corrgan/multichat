# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Copying chat lines: the pictures in them turn back into words."""
from __future__ import annotations

import html
import itertools
import logging
import re
from collections.abc import Callable

from PyQt6.QtCore import QMimeData
from PyQt6.QtGui import QTextCursor

log = logging.getLogger("multichat")

PICTURE = "\ufffc"  # what stands for an image in a document's text
# The images of a line's HTML in the order of the text: address, rest of the tag – or the character
# above itself, which somebody typed
PICTURES = re.compile(rf"<img src=['\"]([^'\"]*)['\"]([^>]*)>|{PICTURE}")
_FRAGMENT = re.compile(r"<!--StartFragment-->(.*)<!--EndFragment-->", re.DOTALL)


def _cut(text: str, start: int, end: int | None) -> tuple[str, str]:
    """(before, selected): document positions count UTF-16 units, an emoji is two."""
    units = text.encode("utf-16-le", "surrogatepass")
    selected = units[2 * start:] if end is None else units[2 * start:2 * end]
    return units[:2 * start].decode("utf-16-le", "surrogatepass"), selected.decode("utf-16-le", "surrogatepass")


def _with_names(text: str, names: list[str]) -> str:
    pieces = text.split(PICTURE)
    words = [*names[: len(pieces) - 1], ""]
    return "".join(itertools.chain.from_iterable(zip(pieces, words, strict=True)))


def _names(markup: str, name: Callable[[str], str]) -> list[str]:
    if PICTURE in markup:
        return [PICTURE if m[1] is None else name(html.unescape(m[1])) for m in PICTURES.finditer(markup)]
    # the same without the regular expression, which takes 7 ms for 1000 lines
    return [name(html.unescape(tag[1:tag.index(tag[0], 1)])) for tag in markup.split("<img src=")[1:]]


def line_text(row, start: int, end: int | None, name: Callable[[str], str]) -> str:
    before, text = _cut(row.text, start, end)
    return _with_names(text, _names(row.html, name)[before.count(PICTURE):]) if PICTURE in text else text


def _paragraph(line: tuple[str, str | None]) -> str:
    part, bg = line
    background = f";background-color:{bg}" if bg else ""
    return f"<p style='margin:0{background}'>{part}</p>"


def _fragment(row, start: int, end: int | None) -> str:
    """The HTML of a part of a line, cut out of its document."""
    cursor = QTextCursor(row.doc)
    last = row.doc.characterCount() - 1
    cursor.setPosition(min(start, last))
    cursor.setPosition(last if end is None else min(end, last), QTextCursor.MoveMode.KeepAnchor)
    found = _FRAGMENT.search(cursor.selection().toHtml())
    return found[1] if found else ""


class ChatMime(QMimeData):
    """Chat lines as clipboard data. parts: (row, start, end or None) – positions in the row's document;
    name: what a picture is in the text (an emote is what you type for it, a platform icon its tag).

    Whole lines are taken as they were rendered: making text and HTML out of 1000 documents takes far too
    long. And text and HTML are put together when somebody asks for them – most programs want one of the
    two. What the lines were when they were copied is noted at once, they may change or leave the chat."""

    def __init__(self, parts, name: Callable[[str], str]) -> None:
        super().__init__()
        self._name = name
        self._whole: list[tuple[str, str]] = []  # (text, HTML) of the whole lines
        self._texts: list[str | None] = []  # of the others; None: the next whole line
        self._rich: list[tuple[str, str | None]] = []  # (HTML, background)
        for row, start, end in parts:
            whole = start == 0 and end is None
            if whole:
                self._whole.append((row.text, row.html))
            self._texts.append(None if whole else line_text(row, start, end, name))
            self._rich.append((row.html if whole else _fragment(row, start, end), row.bg))
        self._made: dict[str, str] = {}

    def text(self) -> str:
        if "text/plain" not in self._made:
            # all whole lines in one go: a third of the time
            names = _names("".join(markup for _text, markup in self._whole), self._name)
            texts = iter(_with_names("\n\0".join(text for text, _markup in self._whole), names).split("\n\0"))
            self._made["text/plain"] = "\n".join(next(texts) if line is None else line for line in self._texts)
        return self._made["text/plain"]

    def html(self) -> str:
        if "text/html" not in self._made:
            lines = "\n".join(map(_paragraph, self._rich))
            self._made["text/html"] = f"<html><body><!--StartFragment-->{lines}<!--EndFragment--></body></html>"
        return self._made["text/html"]

    def formats(self) -> list[str]:
        return ["text/plain", "text/html"]

    def hasFormat(self, kind: str) -> bool:
        return kind in self.formats()

    def retrieveData(self, kind, _type):
        try:  # an exception that leaves this method ends the program
            return {"text/plain": self.text, "text/html": self.html}[kind]() if kind in self.formats() else None
        except Exception:
            log.exception("Copied chat lines could not be put together")
            return None

# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Copying chat lines: the pictures in them turn back into words."""
from __future__ import annotations

import html
import re
from collections.abc import Callable

from PyQt6.QtCore import QMimeData
from PyQt6.QtGui import QTextCursor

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


def line_text(row, start: int, end: int | None, name: Callable[[str], str]) -> str:
    before, text = _cut(row.text, start, end) if start or end is not None else ("", row.text)
    if PICTURE not in text:
        return text
    names = [name(html.unescape(m[1])) if m[1] is not None else PICTURE for m in PICTURES.finditer(row.html)]
    pieces = text.split(PICTURE)
    names = names[before.count(PICTURE):][: len(pieces) - 1]
    return "".join(piece + word for piece, word in zip(pieces, [*names, ""], strict=True))


def _rich(row, start: int, end: int | None) -> str:
    if start == 0 and end is None:
        part = row.html
    else:
        cursor = QTextCursor(row.doc)
        last = row.doc.characterCount() - 1
        cursor.setPosition(min(start, last))
        cursor.setPosition(last if end is None else min(end, last), QTextCursor.MoveMode.KeepAnchor)
        found = _FRAGMENT.search(cursor.selection().toHtml())
        part = found[1] if found else ""
    background = f";background-color:{row.bg}" if row.bg else ""
    return f"<p style='margin:0{background}'>{part}</p>"


def chat_mime(parts, name: Callable[[str], str]) -> QMimeData:
    """Chat lines as clipboard data. parts: (row, start, end or None) – positions in the row's document;
    name: what a picture is in the text (an emote is what you type for it, a platform icon its tag). Whole
    lines are taken as they were rendered: making text and HTML out of 1000 documents takes far too long."""
    data = QMimeData()
    data.setText("\n".join(line_text(row, start, end, name) for row, start, end in parts))
    lines = "\n".join(_rich(row, start, end) for row, start, end in parts)
    data.setHtml(f"<html><body><!--StartFragment-->{lines}<!--EndFragment--></body></html>")
    return data

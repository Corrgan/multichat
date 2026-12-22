# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Copying chat lines: the pictures in them turn back into words."""
from __future__ import annotations

import itertools

from PyQt6.QtCore import QMimeData
from PyQt6.QtGui import QTextCursor

from ..platforms import all_platforms

_BADGES = {url: p.tag for p in all_platforms() for url in p.favicons}
_PICTURE = "\ufffc"  # what stands for an image in a document's text


def selection_mime(cursor: QTextCursor, emote_codes: dict[str, str]) -> QMimeData:
    """The selection as clipboard data: an emote is what you type for it, a platform icon its tag, other
    icons are left out. The rich text flavour stays as Qt makes it."""
    pieces = cursor.selectedText().split(_PICTURE)
    text = [pieces[0]]
    at = cursor.selectionStart()  # document positions count UTF-16 units: an emoji is two
    walk = QTextCursor(cursor)
    for before, after in itertools.pairwise(pieces):
        at += len(before.encode("utf-16-le", "surrogatepass")) // 2 + 1
        walk.setPosition(at)  # charFormat() is that of the character before the position
        fmt = walk.charFormat()
        if fmt.isImageFormat():
            url = fmt.toImageFormat().name()
            text.append(emote_codes.get(url) or _BADGES.get(url, ""))
        else:
            text.append(_PICTURE)  # somebody typed the character itself
        text.append(after)
    data = QMimeData()
    data.setHtml(cursor.selection().toHtml())
    # as QTextDocument.toPlainText() does with line separators, line breaks and no-break spaces
    data.setText("".join(text).translate({0x2029: "\n", 0x2028: "\n", 0xA0: " "}))
    return data

# SPDX-License-Identifier: GPL-3.0-or-later
"""Copied chat lines carry the emote names, not invisible picture characters."""
import pytest
from PyQt6.QtGui import QClipboard, QTextCursor
from PyQt6.QtWidgets import QApplication

from multichat.chat.models import ChatMessage
from multichat.ui.chat_view import ChatView

KEKW, LUL = "https://cdn.example/kekw.png", "https://cdn.example/lul.png"


def _view(*messages) -> ChatView:
    view = ChatView()
    view.append_many(view.items(messages))
    return view


def _copied(view) -> str:
    view.selectAll()
    view.copy()
    return QApplication.clipboard().text(QClipboard.Mode.Clipboard)


def test_copy_puts_the_emote_names_back():
    parts = [("text", "😀 hi ", ""), ("emote", KEKW, "KEKW"), ("emote", KEKW, "KEKW"), ("text", " bye ", ""),
             ("emote", LUL, "LUL")]
    view = _view(ChatMessage("twitch", "chan", "Anna", "x", parts=parts, badges=("moderator",)),
                 ChatMessage("kick", "chan", "Bob", "second", parts=[("emote", LUL, "LUL")]))
    first, second = _copied(view).split("\n")
    assert first.endswith("Anna: 😀 hi KEKWKEKW bye LUL")
    assert second.endswith("Bob: LUL")
    assert "\ufffc" not in first + second
    assert " TW " in first and " KI " in second  # the platform icon is its tag


def test_copy_part_of_a_line():
    view = _view(ChatMessage("twitch", "chan", "Anna", "x", parts=[("text", "😀 a ", ""), ("emote", KEKW, "KEKW"),
                                                                   ("text", " b", "")]))
    cur = view.document().find("a ")
    cur.setPosition(cur.selectionStart())
    cur.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
    view.setTextCursor(cur)
    view.copy()
    assert QApplication.clipboard().text() == "a KEKW b"


def test_a_typed_picture_character_stays():
    view = _view(ChatMessage("twitch", "chan", "Anna", "a \ufffc b"))
    assert _copied(view).endswith("Anna: a \ufffc b")


@pytest.fixture(autouse=True)
def _empty_clipboard():
    yield
    QApplication.clipboard().clear()

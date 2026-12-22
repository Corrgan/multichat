# SPDX-License-Identifier: GPL-3.0-or-later
"""Text from the platforms (stream titles, emote codes, names) is never shown as HTML in tooltips, status
lines and message boxes."""
import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QTextDocument
from PyQt6.QtWidgets import QLineEdit, QMessageBox
from test_gui import app, window  # shared real MainWindow fixture; no live readers  # noqa: F401

from multichat.chat.models import ChatMessage
from multichat.ui import chat_view
from multichat.ui.emote_complete import EmoteCompleter
from multichat.ui.widgets import CopyLabel, plain_text

HTML = "<h1>Won</h1> <img src='file:///x'>"


def shown(text):
    """What a widget with automatic format shows for this text."""
    if not Qt.mightBeRichText(text):
        return text
    doc = QTextDocument()
    doc.setHtml(text)
    return doc.toPlainText()


def test_plain_text():
    assert plain_text("KEKW\n7TV") == "KEKW\n7TV"  # ordinary text is left alone
    assert shown(plain_text(HTML)) == HTML
    assert shown(plain_text(f"{HTML}\n7TV & <b>")) == f"{HTML}\n7TV & <b>"


def test_status_line_and_its_tooltip(app):
    label = CopyLabel(HTML)
    assert label.textFormat() == Qt.TextFormat.PlainText and label.text() == HTML
    assert shown(label.toolTip()).startswith(HTML)


def test_emote_tooltips(window, monkeypatch):
    tips = []
    monkeypatch.setattr(chat_view.QToolTip, "showText", lambda _pos, text, _w: tips.append(text))
    monkeypatch.setattr(window.view, "emote_tip_at", lambda _pos: f"{HTML}\nKick")
    window.view._show_emote_tip(QPoint(1, 1), QPoint(1, 1))
    assert [shown(t) for t in tips] == [f"{HTML}\nKick"]

    edit = QLineEdit()
    code = "kek<b>w</b>"
    completer = EmoteCompleter(edit, lambda: {code: "http://x/y"})
    edit.setText(":kek")
    completer._edited()
    assert shown(completer.model.item(0).toolTip()) == code
    completer.shutdown()


def test_ban_question(window, monkeypatch):
    asked = []

    def question(_parent, _title, text, *_a, **_k):
        asked.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", question)
    window.mod.moderate(ChatMessage("twitch", "c", "<h1>Bob</h1>", "x", user_id="1"), "ban")
    assert len(asked) == 1 and "<h1>Bob</h1>" in shown(asked[0])


@pytest.mark.parametrize("kind", ["open", "closed"])
def test_remove_group_question(window, monkeypatch, kind):
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda _p, _t, text, *_a: asked.append(text) or QMessageBox.StandardButton.No)
    panel = window.add_group()
    panel.rows["twitch"].edit.setText("somebody")
    panel.name.setText("<b>x</b>")
    gid = panel.gid
    if kind == "closed":
        window.close_group(panel)
    window.delete_group(gid)
    assert len(asked) == 1 and "<b>x</b>" in shown(asked[0])

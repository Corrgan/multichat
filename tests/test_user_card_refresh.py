# SPDX-License-Identifier: GPL-3.0-or-later
"""The user card shows a ban or unban at once, not the answer remembered for five minutes."""
import asyncio

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox
from test_gui import app, window  # noqa: F401 – fixtures

from multichat.chat.models import ChatMessage


def _settle():
    for _ in range(20):
        QApplication.processEvents()
        asyncio.run(asyncio.sleep(0.01))


@pytest.mark.parametrize("action,before,after", [("ban", "no", "yes"), ("unban", "yes", "no"),
                                                 ("timeout", "no", "yes")])
def test_card_follows_moderation(window, monkeypatch, action, before, after):
    w = window
    banned = [before == "yes"]

    async def info(_msg):
        return {"banned": banned[0]}

    async def act(*_a):
        banned[0] = after == "yes"

    acc = w.accounts["kick"]
    monkeypatch.setattr(acc, "user_info", info)
    monkeypatch.setattr(acc, "user_info_needs_login", False)
    monkeypatch.setattr(acc, action, act)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    m = ChatMessage("kick", "chan", "Bob", "hi", msg_id="k1", user_id="2")
    w.add_message(m)
    w._flush_messages()
    w.mod.open_card(m)
    _settle()
    label = w.mod.card.info_labels["banned"]
    assert label.text() == before
    w.mod.moderate(m, action, 600)
    _settle()
    assert label.text() == after


def test_answer_asked_before_the_ban_is_not_remembered(window, monkeypatch):
    w = window
    answers, gate = [], asyncio.Event()

    async def info(_msg):
        answers.append(len(answers))
        if len(answers) == 1:
            await gate.wait()
            return {"banned": False}
        return {"banned": True}

    acc = w.accounts["kick"]
    monkeypatch.setattr(acc, "user_info", info)
    monkeypatch.setattr(acc, "user_info_needs_login", False)
    m = ChatMessage("kick", "chan", "Bob", "hi", msg_id="k1", user_id="2")
    w.add_message(m)
    w._flush_messages()
    seen = []
    w.mod.user_info(m, seen.append)
    _settle()
    w.mod.forget_info(m)
    w.loop.call_soon_threadsafe(gate.set)  # the old answer arrives after the ban
    _settle()
    w.mod.user_info(m, seen.append)
    _settle()
    assert seen[-1] == {"banned": True}
    w.mod.user_info(m, seen.append)  # the new answer is remembered as before
    _settle()
    assert len(answers) == 2



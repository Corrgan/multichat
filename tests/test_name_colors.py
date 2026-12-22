# SPDX-License-Identifier: GPL-3.0-or-later
"""Name colours from the platforms stay readable in the chat and on the user card."""
import colorsys
import re

import pytest
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QMainWindow

from multichat.chat.models import ChatMessage, user_key
from multichat.ui import chat_view
from multichat.ui.moderation.actions import ModActions
from multichat.ui.moderation.widgets import UserCard


def _contrast(a: str, b: str) -> float:  # independent of the code under test
    def lum(c):
        q = QColor(c)
        r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
                   for v in (q.redF(), q.greenF(), q.blueF()))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    low, high = sorted((lum(a), lum(b)))
    return (high + 0.05) / (low + 0.05)


def _name_color(view, message) -> str:
    view.rebuild(view.items([message]))
    return re.search(r"color:\s*(#[0-9a-fA-F]{6})[^\"]*\">" + message.user, view.toHtml()).group(1)


COLORS = ["#0000ff", "#000000", "#8a2be2", "#b22222", "#008000", "#00008b"]


@pytest.mark.parametrize("color", COLORS)
def test_dark_name_is_readable_and_keeps_its_hue(color):
    view = chat_view.ChatView()
    shown = _name_color(view, ChatMessage("twitch", "chan", "Zed", "hi", color=color))
    assert _contrast(shown, "#18181b") >= 4.5
    if color != "#000000":
        hue = colorsys.rgb_to_hls(*QColor(color).getRgbF()[:3])[0]
        assert abs(colorsys.rgb_to_hls(*QColor(shown).getRgbF()[:3])[0] - hue) < 0.02


def test_readable_on_highlighted_and_selected_lines():
    view = chat_view.ChatView()
    first = ChatMessage("twitch", "chan", "Zed", "hi", color="#0000ff", first_chat=True)
    assert _contrast(_name_color(view, first), chat_view.FIRST_BG) >= 4.5
    view.selected = ("twitch", user_key(first))
    assert _contrast(_name_color(view, first), "#3a3a55") >= 4.5


def test_bright_name_is_left_alone():
    view = chat_view.ChatView()
    assert _name_color(view, ChatMessage("twitch", "chan", "Zed", "hi", color="#ffff00")) == "#ffff00"


@pytest.mark.parametrize("window,color", [("#efefef", "#ffff00"), ("#323232", "#0000ff")])
def test_user_card_title_readable_on_light_and_dark_windows(window, color):
    host = QMainWindow()
    mod = ModActions(host, type("Notes", (), {"get": lambda self, m: {}})())
    card = UserCard(mod, host)
    palette = card.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(window))
    card.setPalette(palette)
    card._load_info = lambda m: None
    card._refresh_live = lambda: None
    card.show_user(ChatMessage("twitch", "chan", "Zed", "hi", color=color))
    shown = re.search(r"color:(#[0-9a-f]{6})", card.title.text()).group(1)
    assert _contrast(shown, window) >= 4.5
    card.close()

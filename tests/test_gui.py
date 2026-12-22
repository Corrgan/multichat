# SPDX-License-Identifier: GPL-3.0-or-later
"""Main window without network: chat rendering, filters, moderation menu, languages."""
import asyncio
import os

import pytest
from chat_lines import background, drawn
from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox

from multichat.chat.models import ChatMessage, Deletion
from multichat.chat.twitch import twitch_parts
from multichat.core import i18n
from multichat.core.config import clean_groups, load_config
from multichat.platforms.kick.chat import kick_parts
from multichat.ui import main_window
from multichat.ui.dialogs import AboutDialog

KAPPA = "https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/2.0"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, monkeypatch):
    async def idle(value, emit, status, emotes=None):
        status("twitch", "connected (#{channel})", channel=value)
        await asyncio.sleep(3600)

    from multichat.platforms import all_platforms

    for platform in all_platforms():
        monkeypatch.setattr(platform.runtime(), "run_chat", idle)

    async def no_eventsub(*_a):
        await asyncio.sleep(3600)

    monkeypatch.setattr(all_platforms()[0].runtime(), "run_account_events", no_eventsub)
    cfg = load_config()
    cfg["video"]["enabled"] = False
    cfg["extra_emotes"] = False
    cfg["groups"] = clean_groups(None, {})  # earlier tests saved their channels in the shared settings
    cfg["active_group"], cfg["side_by_side"] = 0, False
    w = main_window.MainWindow(cfg)
    yield w
    w.close()
    i18n.set_language("en")


def test_chat_and_moderation_menu(window, monkeypatch):
    w = window
    img = QImage(28, 28, QImage.Format.Format_ARGB32)
    img.fill(QColor("#f5c542"))
    w.view.cache[KAPPA] = img
    w.add_message(ChatMessage("twitch", "chan", "Alice", "Kappa hi <b>world</b>",
                              parts=twitch_parts("Kappa hi <b>world</b>", "25:0-4"), color="#FF4500", msg_id="m1", user_id="1"))
    w.add_message(ChatMessage("kick", "chan", "Bob", "hey KEKW", parts=kick_parts("hey [emote:1:KEKW]"), msg_id="k1", user_id="2"))
    w.add_message(ChatMessage("youtube", "vid", "Carol", "greetings", msg_id="y1", user_id="UC3"))
    troll = ChatMessage("twitch", "chan", "Troll", "spam spam", msg_id="m2", user_id="9")
    w.add_message(troll)
    w._flush_messages()  # messages are shown in batches
    alice, bob = list(w.messages.values())[:2]
    assert "<b>world</b>" in w.view.toPlainText()  # HTML in messages is shown as text
    w.apply_deletion(Deletion("twitch", user_id="9"))
    assert troll.deleted and not alice.deleted
    w.filters["kick"].setChecked(False)
    w._render_now()
    assert "Bob" not in w.view.toPlainText()
    w.filters["kick"].setChecked(True)
    w._render_now()
    assert "Bob" in w.view.toPlainText()

    shown = []
    monkeypatch.setattr(QMenu, "exec", lambda self, *a: shown.append([x.text() for x in self.actions()]))
    w.on_name_context(QUrl(f"msg:{alice.uid}"))  # right click: menu
    assert any(t.startswith("Log in to Twitch") for t in shown[0])
    w.accounts["twitch"].store.update("twitch", access_token="x", expires_at=9e12, user_name="TestUser")
    w.refresh_accounts()
    assert not w.input.isEnabled()  # logged in, but no Twitch channel in this group yet
    w.panels[0].rows["twitch"].edit.setText("chan")
    assert w.input.isEnabled() and w.target.count() == 1
    w.on_name_context(QUrl(f"msg:{alice.uid}"))
    assert "Delete message" in shown[1] and "Ban …" in shown[1] and "Unban" in shown[1]
    w.mention(bob)
    assert w.input.text().startswith("@Bob")
    w.logout("twitch")


def test_selection_action_bar_and_user_card(window, app, monkeypatch):
    w = window
    answers = {"chan": False, "ownchan": None}

    async def is_mod(channel):
        return answers[channel]

    async def info(msg):
        return {"created": "2020-01-01T00:00:00Z", "following_since": ""}

    acc = w.accounts["twitch"]
    monkeypatch.setattr(acc, "is_moderator", is_mod)
    monkeypatch.setattr(acc, "user_info", info)
    acc.store.update("twitch", access_token="x", expires_at=9e12, user_name="Me", user_id="42")
    w.refresh_accounts()

    def settle():
        for _ in range(30):
            app.processEvents()
            asyncio.run(asyncio.sleep(0.01))

    first = ChatMessage("twitch", "chan", "Alice", "first", msg_id="a1", user_id="1")
    w.add_message(first)
    w.add_message(ChatMessage("twitch", "chan", "Bob", "other", msg_id="b1", user_id="2"))
    w._flush_messages()
    settle()
    bar = w.panels[0].action_bar
    assert not bar.card.isEnabled()  # nothing selected yet
    w.on_anchor(QUrl(f"msg:{first.uid}"))  # left click selects
    assert w.mod.selected is first and bar.card.isEnabled()
    asked = []
    monkeypatch.setattr(w.translations, "translate_now", asked.append)
    assert bar.translate.isEnabled()
    bar.translate.click()  # 🌐 in the bar: translate the selected user's last message on demand
    assert asked == [first]
    other = w.add_group()  # the other group's bar stays empty: Alice chats in the first group
    assert not other.action_bar.card.isEnabled() and bar.isVisibleTo(w.panels[0])
    w.tabs.setCurrentIndex(0)
    # Twitch said: not a moderator in #chan → mod buttons hidden, menu says so
    assert w.mod.is_mod(first) is False and bar.ban.isHidden() and bar.delete.isHidden()
    shown = []
    monkeypatch.setattr(QMenu, "exec", lambda self, *a: shown.append([x.text() for x in self.actions()]))
    w.on_name_context(QUrl(f"msg:{first.uid}"))
    assert "You are not a moderator in this channel" in shown[0] and "Ban …" not in shown[0]
    # your own message with a moderator badge wins over the API answer
    w.add_message(ChatMessage("twitch", "chan", "Me", "hi", user_id="42", badges=("moderator",)))
    w._flush_messages()
    settle()
    assert w.mod.is_mod(first) is True and not bar.ban.isHidden() and bar.ban.isEnabled()

    # newer message of the selected user → actions use it
    second = ChatMessage("twitch", "chan", "Alice", "second", msg_id="a2", user_id="1")
    w.add_message(second)
    w._flush_messages()
    assert w.mod.selected is second and w.mod.last_deletable(first) is second
    assert "background:#3a3a55" in w.view.message_html(second)  # selected name is highlighted

    done = []

    async def fake_delete(msg):
        done.append(msg.msg_id)

    monkeypatch.setattr(acc, "delete", fake_delete)
    bar.delete.click()
    settle()
    assert done == ["a2"] and second.deleted
    w.mod.open_card(second)
    card = w.mod.card
    assert card.isVisible() and card.info_labels["seen"].text() == "2"  # filled right away
    assert "second" in card.history.toPlainText()
    settle()
    assert card.info_labels["created"].text().startswith("2020-01-01")
    assert card.info_labels["following"].text() == "not following"
    assert "delete: second" in card.actions.text()
    card.notes.setPlainText("watch this one")
    w.mod.notes.save()
    w.saver.wait()
    from multichat.ui.moderation import ModNotes
    again = ModNotes(w.mod.notes.path)
    assert again.get(second)["note"] == "watch this one"
    assert again.get(second)["actions"][-1]["a"].startswith("delete")
    bar.clear.click()
    assert w.mod.selected is None and w.view.selected is None
    w.logout("twitch")


def test_font_size(window):
    w = window
    w.add_message(ChatMessage("twitch", "chan", "Alice", "hello"))
    w._flush_messages()
    w.change_font(2)
    assert w.view.font_px == 16 and w.config["chat_font"] == 16 and "font-size:16px" in w.view.styleSheet()
    assert w.view.emote_h > 22
    for _ in range(100):
        w.change_font(2)
    assert w.view.font_px == 40
    w.change_font(0)
    assert w.view.font_px == 14 and w.view.emote_h == 22


def rows(w, group=0):
    return w.panels[group].rows


def test_connect_disconnect(window, app):
    w = window
    rows(w)["twitch"].edit.setText("examplechan")
    w.connect_all()
    status = rows(w)["twitch"].status
    for _ in range(50):
        app.processEvents()
        if status.full.startswith("connected"):
            break
        asyncio.run(asyncio.sleep(0.02))
    assert status.full == "connected (#examplechan)"
    w.disconnect_all()
    app.processEvents()
    assert w.readers == {} and status.full == "disconnected"


def test_single_channel_connect_disconnect(window, app):
    w = window
    r = rows(w)
    r["twitch"].edit.setText("examplechan")
    r["kick"].edit.setText("examplekick")
    panel = w.panels[0]
    w.connect_group(panel)
    assert set(w.readers) == {"twitch:examplechan", "kick:examplekick"}
    assert r["youtube"].button.isEnabled() is False  # nothing entered
    w.toggle_row(r["kick"])  # disconnect only Kick
    app.processEvents()
    assert set(w.readers) == {"twitch:examplechan"} and r["kick"].status.full == "disconnected"
    assert panel.connect_btn.text() == "Reconnect" and panel.disconnect_btn.isEnabled()
    old_gen = w.conn_gen["kick:examplekick"]
    w.toggle_row(r["kick"])  # and back
    assert set(w.readers) == {"twitch:examplechan", "kick:examplekick"}
    assert w.conn_gen["kick:examplekick"] == old_gen + 1
    w.disconnect_all()
    assert w.readers == {} and not panel.disconnect_btn.isEnabled()


def test_several_channels_and_groups(window, app, monkeypatch):
    w = window
    first = w.panels[0]
    assert set(first.rows) == {"twitch", "kick", "youtube"}  # one channel per platform
    first.rows["twitch"].edit.setText("twitch.tv/Chan_A")
    first.rows["youtube"].edit.setText("@first_yt")
    assert first.rows["twitch"].key() == "twitch:chan_a"
    assert first.title() == "chan_a" and w.tabs.tabText(0) == "chan_a"  # unnamed: first channel (top to bottom)
    first.rows["twitch"].edit.setText("")
    assert first.title() == "@first_yt"
    first.rows["twitch"].edit.setText("chan_a")

    group_b = w.add_group()
    assert group_b.title() == "Group 2"  # nothing entered yet
    group_b.rows["kick"].edit.setText("examplekick")
    assert w.tabs.tabText(1) == "examplekick"
    group_b.name.setText("Other streamer")
    group_b.rows["twitch"].edit.setText("chan_a")  # also in the first group
    group_c = w.add_group()
    group_c.rows["twitch"].edit.setText("chan_b")  # a second Twitch channel: its own group
    assert [w.tabs.tabText(i) for i in range(w.tabs.count())] == ["chan_a", "Other streamer", "chan_b"]
    w.connect_all()
    assert set(w.readers) == {"twitch:chan_a", "twitch:chan_b", "kick:examplekick", "youtube:@first_yt"}

    # messages go to the groups that contain their channel
    def msg(source, text, **kw):
        platform, channel = source.split(":")
        m = ChatMessage(platform, channel, "User", text, **kw)
        w._emit(m, source)
        return m

    w.tabs.setCurrentIndex(0)
    assert first.isVisibleTo(w) and not group_b.isVisibleTo(w)  # tabs: only the active group
    msg("twitch:chan_b", "only in third")
    msg("kick:examplekick", "only in second @testuser")  # Kick: you're logged in there as TestUser too
    msg("twitch:chan_a", "in both")
    w.accounts["twitch"].store.update("twitch", access_token="x", expires_at=9e12, user_name="TestUser")
    w.accounts["kick"].store.update("kick", access_token="x", expires_at=9e12, user_name="TestUser")
    w.refresh_accounts()
    app.processEvents()
    w._flush_messages()
    w._render_timer.stop()
    w._render_now()
    w.logout("kick")
    text_a, text_b, text_c = first.view.toPlainText(), group_b.view.toPlainText(), group_c.view.toPlainText()
    assert "only in third" in text_c and "only in third" not in text_a + text_b
    assert "only in second" in text_b and "only in second" not in text_a
    assert "in both" in text_a and "in both" in text_b and "in both" not in text_c
    assert group_b.unread == 2 and group_b.mentions == 1  # counter on the hidden tab
    assert w.tabs.tabText(1) == "Other streamer (@2)"
    w.tabs.setCurrentIndex(1)
    assert group_b.unread == 0 and w.tabs.tabText(1) == "Other streamer"

    # a ban in one Twitch channel leaves the other channel alone
    a1 = msg("twitch:chan_a", "a", user_id="7", msg_id="m1")
    b1 = msg("twitch:chan_b", "b", user_id="7", msg_id="m2")
    app.processEvents()
    w._flush_messages()
    from multichat.chat.models import Deletion as D

    w._emit(D("twitch", user_id="7"), "twitch:chan_a")
    app.processEvents()
    assert a1.deleted and not b1.deleted

    # sending: the active group's channels you're logged in for
    w.tabs.setCurrentIndex(2)
    assert [w.target.itemText(i) for i in range(w.target.count())] == ["Twitch"]
    w.tabs.setCurrentIndex(1)
    assert [w.target.itemText(i) for i in range(w.target.count())] == ["Twitch"]  # Kick: not logged in

    # side by side (chat and videos of each group next to each other) and back
    w.side_action.setChecked(True)
    assert all(pn.isVisibleTo(w) for pn in w.panels) and w.tabs.isVisibleTo(w)  # tabs stay: tick boxes pick the groups
    assert [w.side.widget(i) for i in range(w.side.count())] == w.panels
    w.side_action.setChecked(False)
    assert w.tabs.count() == 3 and [pn.isVisibleTo(w) for pn in w.panels] == [False, True, False]

    # settings round trip
    w.save_config()
    groups = w.config["groups"]
    assert groups[1]["name"] == "Other streamer" and groups[0]["name"] == ""
    assert [c["channel"] for c in groups[0]["channels"]] == ["chan_a", "@first_yt"]

    # disconnecting a group keeps channels another group still shows
    w.disconnect_group(group_b)
    assert set(w.readers) == {"twitch:chan_a", "twitch:chan_b", "youtube:@first_yt"}
    w.remove_group(group_b) if not group_b.keys() else None
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    w.remove_group(group_b)
    w.remove_group(group_c)
    assert len(w.panels) == 1 and w.tabs.count() == 1 and first.isVisibleTo(w)
    w.disconnect_all()
    w.logout("twitch")


def test_old_settings_become_the_first_group(tmp_path):
    from multichat.core.config import clean_groups

    groups = clean_groups(None, {"twitch": "a", "kick": "", "youtube": "@b"})
    assert groups == [{"name": "", "channels": [
        {"platform": "twitch", "channel": "a", "video": True},
        {"platform": "kick", "channel": "", "video": True},
        {"platform": "youtube", "channel": "@b", "video": True}], "side": True, "quiet": False}]
    bad = clean_groups([{"name": 5, "channels": [{"platform": "twitch", "channel": f"c{i}"} for i in range(9)]
                         + [{"platform": "nope"}, "junk"]}, "junk"], {})
    assert len(bad) == 1 and len(bad[0]["channels"]) == 1 and bad[0]["name"] == ""  # one per platform


@pytest.mark.parametrize("lang,view,help_", [("en", "View", "Help"), ("de", "Ansicht", "Hilfe"),
                                             ("ja", "表示", "ヘルプ"), ("zh_CN", "视图", "帮助")])
def test_languages_and_about(app, monkeypatch, lang, view, help_):
    i18n.set_language(lang)
    cfg = load_config()
    cfg["video"]["enabled"] = False
    cfg["language"] = "auto"
    w = main_window.MainWindow(cfg)
    try:
        menus = [a.text() for a in w.menuBar().actions()]
        assert menus[0] == view and menus[-1] == help_
        langmenu = [a.menu() for a in w.menuBar().actions()[0].menu().actions() if a.menu()][-1]  # last submenu
        assert sum(a.isChecked() for a in langmenu.actions()) == 1 and sum(a.isCheckable() for a in langmenu.actions()) == 7
        asked, restarted = [], []
        monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: (asked.append(a[2]), QMessageBox.StandardButton.No)[1]))
        monkeypatch.setattr(main_window, "restart_app", lambda *a: restarted.append(1))
        w.change_language("fr")
        assert w.config["language"] == "fr" and asked and not restarted
        AboutDialog(w).close()
    finally:
        w.close()
        i18n.set_language("en")


def test_send_403_explains_restrictions(window, monkeypatch):
    from multichat.accounts import ApiError

    async def forbidden(channel, text):
        raise ApiError("Kick (403): Forbidden", status=403)

    monkeypatch.setattr(window.accounts["kick"], "send", forbidden)
    with pytest.raises(ApiError) as e:
        asyncio.run(window.send_to("kick", "examplechan", "hi"))
    assert e.value.status == 403 and "followers" in str(e.value) and "Forbidden" in str(e.value)


def test_batching_keeps_order_and_limit(window):
    w = window
    for i in range(1200):
        w.add_message(ChatMessage("twitch", "chan", f"u{i}", f"m{i}"))
    assert not w.messages  # nothing rendered before the flush
    w._flush_messages()
    assert len(w.messages) == main_window.MAX_MESSAGES
    users = [m.user for m in w.messages.values()]
    assert users[0] == "u200" and users[-1] == "u1199"


def test_first_message_mark_only_where_the_platform_has_none(window):
    """Twitch flags a chatter's first message itself; for the others MultiChat derives it."""
    from multichat.chat.first_chatters import FirstChatters

    w = window
    w.first_chatters = FirstChatters(warm_up=0)
    for platform in ("twitch", "kick", "youtube"):
        w.add_message(ChatMessage(platform, "chan", f"new_{platform}", "hello"))
    w._flush_messages()
    marked = {m.platform for m in w.messages.values() if m.event_text == i18n._("First message in this session")}
    assert marked == {"kick", "youtube"}
    assert {m.platform for m in w.messages.values() if m.first_chat} == {"kick", "youtube"}


def test_first_message_highlighted(window):
    """A chatter's first message: greenish line and a NEW label before the name; others unchanged."""
    from multichat.ui.chat_view import FIRST_BG

    v = window.view
    first = ChatMessage("kick", "c", "Newbie", "hello", first_chat=True)
    plain = ChatMessage("kick", "c", "Regular", "hello")
    (_, first_html, first_bg), (_, plain_html, plain_bg) = v.items([first, plain])
    assert first_bg == FIRST_BG and plain_bg is None
    assert i18n._("NEW") in first_html and i18n._("NEW") not in plain_html
    assert first_html.index(i18n._("NEW")) < first_html.index("Newbie")  # label before the name


def test_channel_input_normalisation():
    n = main_window.MainWindow.normalize_channel
    assert n("twitch", "https://www.twitch.tv/ExampleChan") == "examplechan"
    assert n("twitch", "#examplechan") == "examplechan"
    assert n("kick", "kick.com/example-chan") == "example-chan"
    assert n("twitch", "bad name\r\nPRIVMSG #x :hi") is None
    assert n("kick", "../../api") is None
    assert n("youtube", "@examplechannel") == "@examplechannel"


def test_no_video_when_tiles_are_off(window, monkeypatch):
    started = []
    from multichat.video.tiles import VideoPanel

    monkeypatch.setattr(VideoPanel, "set_entries", lambda self, entries, shown=True: started.append(entries))
    row = window.panels[0].rows["kick"]
    row.edit.setText("examplekick")
    window.toggle_row(row)
    window.toggle_row(row)
    assert started == []  # video tiles are switched off in this window


def test_update_notice_and_login_link(window, app):
    w = window
    w._show_update("9.90", "https://github.com/Corrgan/multichat/releases/tag/v9.90")
    assert any("9.90" in a.text() for a in w.menuBar().actions())
    w._show_login_url("https://id.example/authorize?x=1")
    app.processEvents()
    box = next(b for b in w.findChildren(QMessageBox) if "authorize" in b.informativeText())
    copy = next(b for b in box.buttons() if b.text() == "Copy link")
    copy.click()
    assert QApplication.clipboard().text() == "https://id.example/authorize?x=1"
    box.close()


def test_update_check_builds_its_own_link(window, monkeypatch):
    shown = []
    window.bridge.update.connect(lambda v, url: shown.append((v, url)))

    class Resp:
        def __init__(self, data):
            self.status, self.data = 200, data

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def json(self):
            return self.data

    def fake_get(data):
        return lambda *a, **k: Resp(data)

    async def run(data):
        monkeypatch.setattr(window.session, "get", fake_get(data))
        await window._check_update()

    asyncio.run(run({"tag_name": "v9.90", "html_url": "https://evil.example/download"}))
    asyncio.run(run({"tag_name": "v9.99<script>", "html_url": "https://evil.example/"}))
    QApplication.processEvents()
    assert shown == [("9.90", "https://github.com/Corrgan/multichat/releases/tag/v9.90")]


def test_autoscroll_pauses_and_resumes(window, app):
    w = window
    w.resize(500, 400)
    w.show()
    for i in range(80):
        w.add_message(ChatMessage("twitch", "chan", "User", f"line {i}"))
    w._flush_messages()
    app.processEvents()
    view, bar = w.view, w.view.verticalScrollBar()
    assert view.follow and bar.value() == bar.maximum() > 0 and view.jump.isHidden()
    # content growing later (e.g. images loading) keeps it at the bottom
    view.append_many(["<p style='font-size:60px'>tall</p>"])
    app.processEvents()
    assert view.follow and bar.value() == bar.maximum()
    bar.setValue(0)  # the user scrolls up → paused
    assert not view.follow and not view.jump.isHidden()
    w.add_message(ChatMessage("twitch", "chan", "User", "while paused"))
    w._flush_messages()
    assert bar.value() == 0 and "while paused" not in view.toPlainText()
    assert view.unseen == 1 and "(1)" in view.jump.text()
    view.jump.click()  # jump to the newest
    w._render_now()
    app.processEvents()
    assert view.follow and view.jump.isHidden() and bar.value() == bar.maximum()
    assert "while paused" in view.toPlainText()
    bar.setValue(0)
    bar.setValue(bar.maximum())  # scrolling back down by hand also resumes
    assert view.follow


def test_alert_highlight_and_settings(window, monkeypatch):
    from multichat.overlay.server import message_payload
    from multichat.ui import dialogs

    w = window
    w.view.alerts_cfg = dict(w.config["alerts"], min_bits=100)
    sub = ChatMessage("twitch", "chan", "Alice", "still here", event="sub", event_value=12, event_text="Tier 1")
    small = ChatMessage("twitch", "chan", "Bob", "", event="bits", event_value=5)
    raid = ChatMessage("twitch", "chan", "Carol", "", event="raid", event_value=42)
    items = w.view.items([sub, small, raid])
    assert items[0][2] and "resubscribed (12 months)" in items[0][1]
    assert items[1][2] is None and "cheered 5 bits" in items[1][1]  # below the minimum: no highlight
    assert items[2][2] and "href='msg:'" in items[2][1]  # name stays clickable (the line knows its message)
    w.view.rebuild(items)
    assert "Carol is raiding with 42 viewers" in w.view.toPlainText()
    p = message_payload(sub, w.view.alerts_cfg)
    assert p["alert"] and p["event"] == "sub" and p["headline"].startswith("Alice resubscribed")
    assert message_payload(small, w.view.alerts_cfg)["alert"] is False

    dlg = dialogs.AlertsDialog(w, w.config["alerts"])
    dlg.checks["raid"].setChecked(False)
    dlg.mins["min_bits"].setValue(500)
    values = dlg.values()
    assert values["raid"] is False and values["min_bits"] == 500 and values["sub"] is True


def test_deletion_updates_single_lines(window):
    w = window
    msgs = [ChatMessage("twitch", "chan", f"u{i}", f"text {i}", msg_id=f"m{i}", user_id=str(i)) for i in range(300)]
    msgs.append(ChatMessage("twitch", "chan", "Zed", "", event="raid", event_value=9))
    for m in msgs:
        w.add_message(m)
    w._flush_messages()
    w._render_now()
    blocks = len(w.view.shown_uids())
    called = []
    w.render_all = lambda: called.append(1)  # must not be needed
    w.apply_deletion(Deletion("twitch", msg_id="m150"))
    assert not called and len(w.view.shown_uids()) == blocks
    text = w.view.toPlainText()
    assert "text 150 (deleted)" in text and "text 149" in text and "text 151 (deleted)" not in text
    # the alert line keeps its highlight when it changes
    raid = msgs[-1]
    w.view.update_messages(w.view.items([raid]))
    w.show()
    drawn(w.view)
    assert background(w.view, raid.uid) and not background(w.view, msgs[-2].uid)


def test_watchdog_reports_stalls(window, caplog):
    import logging
    import time as _time

    w = window
    stats = w._perf_stats()
    assert {"messages/s", "chat lines", "animations playing"} <= stats.keys()
    wd = w.watchdog
    with caplog.at_level(logging.DEBUG, logger="multichat.perf"):
        wd._last = _time.monotonic() - 0.6  # the event loop was blocked for ~500 ms
        wd._tick()
        wd._summary_at = 0
        wd._tick()
    text = caplog.text
    assert "Window was busy for" in text and "Last minute: 1 stalls" in text


def test_about_dialog_fits_its_text(window, app):
    from PyQt6.QtGui import QFont

    from multichat.ui.dialogs import AboutDialog

    old = app.font()
    try:
        big = QFont(old)
        big.setPointSizeF(18)
        app.setFont(big)
        dlg = AboutDialog(window)
        dlg.show()
        app.processEvents()
        assert dlg.height() >= dlg.layout().totalHeightForWidth(dlg.width()) - 1  # nothing cut off
        dlg.close()
    finally:
        app.setFont(old)


def test_changed_channel_stops_its_old_chat(window, app):
    w = window
    row = w.panels[0].rows["kick"]
    row.edit.setText("examplekick")
    w.toggle_row(row)
    assert "kick:examplekick" in w.readers
    row.edit.setText("otherkick")  # the old channel's chat must not keep running unseen
    assert "kick:examplekick" not in w.readers
    stray = ChatMessage("kick", "examplekick", "User", "late message")
    stray.source = "kick:examplekick"
    assert w.panels_for(stray) == []  # a late message of it goes nowhere (not into group 1)
    row.edit.setText("")


def test_mention_counter_matches_whole_names(window, app):
    w = window
    w.accounts["twitch"].store.update("twitch", access_token="x", expires_at=9e12, user_name="Me")
    w.refresh_accounts()
    second = w.add_group()
    second.rows["twitch"].edit.setText("examplechan")
    w.tabs.setCurrentIndex(0)
    for text in ("hi @meow", "hey @Me!", "@me", "me too", "some memes"):
        m = ChatMessage("twitch", "examplechan", "User", text)
        m.source = "twitch:examplechan"
        w.add_message(m)
    w._flush_messages()
    assert second.unread == 5 and second.mentions == 3  # with or without @, whole word only
    w.logout("twitch")


def test_video_settings_stay_bounded():
    from multichat.core import config

    many = {f"twitch:chan{i}": "720p" for i in range(config.MAX_REMEMBERED + 50)}
    kept = config._newest(many)
    assert len(kept) == config.MAX_REMEMBERED and "twitch:chan149" in kept and "twitch:chan0" not in kept


def test_busy_group_does_not_push_out_a_quiet_one(window, app, monkeypatch):
    from multichat.ui import window_messages as mw

    monkeypatch.setattr(mw, "MAX_MESSAGES", 50)
    w = window
    w.message_log.per_group = 50
    w.panels[0].rows["twitch"].edit.setText("quietchan")
    busy = w.add_group()
    busy.rows["twitch"].edit.setText("busychan")

    def msg(chan, text):
        m = ChatMessage("twitch", chan, "User", text)
        m.source = f"twitch:{chan}"
        w.add_message(m)

    for i in range(30):
        msg("quietchan", f"quiet {i}")
    for i in range(400):
        msg("busychan", f"busy {i}")
        if i % 25 == 0:
            w._flush_messages()
    w._flush_messages()
    quiet = [m for m in w.messages.values() if m.channel == "quietchan"]
    noisy = [m for m in w.messages.values() if m.channel == "busychan"]
    assert len(quiet) == 30  # all kept – only the busy group is trimmed
    assert 50 <= len(noisy) <= 60 and noisy[-1].text == "busy 399"


def test_overlay_payloads_carry_source_and_groups(window):
    from multichat.chat.models import Deletion as D
    from multichat.overlay.server import deletion_payload, message_payload

    m = ChatMessage("twitch", "examplechan", "User", "hi")
    m.source = "twitch:examplechan"
    p = message_payload(m, None, [2])
    assert p["source"] == "twitch:examplechan" and p["groups"] == [2]
    d = deletion_payload(D("twitch", user_id="7", source="twitch:examplechan"))
    assert d["source"] == "twitch:examplechan" and d["user_id"] == "7"
    assert window.overlay_url(2).endswith("&group=2") and "group" not in window.overlay_url()


def test_removed_group_is_reused_empty(window, app, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    w = window
    g = w.add_group()
    g.name.setText("Old")
    g.rows["kick"].edit.setText("examplekick")
    w.connect_group(g)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    w.remove_group(g)
    assert g not in w.panels and g.isHidden() and "kick:examplekick" not in w.readers
    again = w.add_group()
    assert again is g  # the same widgets – its video players are not destroyed and rebuilt
    assert again.title() == "Group 2" and not again.keys() and again.view.toPlainText() == ""
    assert w.tabs.count() == 2 and w.side.widget(w.side.count() - 1) is again


def test_tiles_are_cleaned_up_in_every_group(window, monkeypatch):
    from multichat.video.tiles import VideoPanel

    calls = []
    monkeypatch.setattr(VideoPanel, "forget", lambda self, keep: calls.append((self, frozenset(keep))))
    w = window
    w.add_group()
    if any(pn.video is None for pn in w.panels):
        if os.environ.get("MULTICHAT_REQUIRE_MPV") == "1":
            pytest.fail("Native video panels are required in this test environment")
        pytest.skip("libmpv unavailable: no native video panels")
    calls.clear()
    w.panels[0].rows["kick"].edit.setText("examplekick")
    panels_seen = {pn for pn, _keep in calls}
    assert panels_seen == {pn.video for pn in w.panels}  # not just the last group


def test_overlapping_groups_keep_each_groups_newest(window, monkeypatch):
    """Group A: shared + busy channel, group B: only the shared one. A keeps its newest 50,
    B its shared lines – no newer lines of A make room for older shared ones."""
    from multichat.ui import window_messages as mw

    monkeypatch.setattr(mw, "MAX_MESSAGES", 50)
    w = window
    w.message_log.per_group = 50
    a = w.panels[0]
    a.rows["twitch"].edit.setText("sharedchan")
    a.rows["kick"].edit.setText("busykick")
    b = w.add_group()
    b.rows["twitch"].edit.setText("sharedchan")

    def msg(platform, chan, text):
        m = ChatMessage(platform, chan, "User", text)
        m.source = f"{platform}:{chan}"
        w.add_message(m)

    for i in range(30):
        msg("twitch", "sharedchan", f"shared {i}")
    for i in range(400):
        msg("kick", "busykick", f"busy {i}")
        if i % 20 == 0:
            w._flush_messages()
    w._flush_messages()
    in_a = [m.text for m in w.messages.values() if a in w.panels_for(m)]
    assert in_a[-50:] == [f"busy {i}" for i in range(350, 400)]  # A's newest 50 are all there
    assert [m.text for m in w.messages.values() if b in w.panels_for(m)] == [f"shared {i}" for i in range(30)]


def test_reused_group_follows_new_messages(window, app, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    w = window
    g = w.add_group()
    g.view._set_follow(False)  # scrolled up in the old group
    g.view.note_unseen(7)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    w.remove_group(g)
    again = w.add_group()
    assert again is g and again.view.follow and again.view.unseen == 0 and again.view.jump.isHidden()


def test_local_moderation_only_touches_its_channel(window, app, monkeypatch):
    w = window
    a = ChatMessage("twitch", "chan_a", "Troll", "in a", msg_id="1", user_id="7")
    b = ChatMessage("twitch", "chan_b", "Troll", "in b", msg_id="2", user_id="7")
    a.source, b.source = "twitch:chan_a", "twitch:chan_b"
    for m in (a, b):
        w.add_message(m)
    w._flush_messages()
    acc = w.accounts["twitch"]

    async def ok(*_a):
        return None

    monkeypatch.setattr(acc, "timeout", ok)
    w.run = lambda coro, then=None, **kw: (coro.close(), then and then(None))
    w.mod.moderate(a, "timeout", 60)
    assert a.deleted and not b.deleted


def test_mentions_are_highlighted(window):
    from multichat.ui.chat_view import MENTION_BG

    w = window
    w.accounts["twitch"].store.update("twitch", access_token="x", expires_at=9e12, user_name="Me", user_id="42")
    w.refresh_accounts()
    v = w.view

    def bg(text, user="Someone", uid="1", platform="twitch"):
        return v.items([ChatMessage(platform, "c", user, text, user_id=uid)])[0][2]

    assert bg("hey @me") == MENTION_BG and bg("me too") == MENTION_BG
    assert bg("some memes") is None and bg("@meow") is None
    assert bg("talking about me", user="Me", uid="42") is None  # your own message
    assert bg("hi me", platform="kick") is None  # not logged in to Kick as "Me"
    w.logout("twitch")
    assert bg("hey @me") is None


def test_back_at_the_bottom_rebuilds_only_that_group(window, app):
    w = window
    other = w.add_group()
    rebuilt = []
    for pn in w.panels:
        pn.view.rebuild = lambda items, pn=pn: rebuilt.append(pn)
    w._render_timer.stop()
    first = w.panels[0]
    w.tabs.setCurrentIndex(0)
    for pn in w.panels:
        pn.rows["twitch"].edit.setText("chan")
    w.add_message(ChatMessage("twitch", "chan", "Alice", "Hi", source="twitch:chan"))
    w._flush_messages()
    rebuilt.clear()
    first.view.held = True
    w._follow_changed(first, True)
    w._render_now()
    w._render_now()
    assert rebuilt == []  # nothing is missing
    first.view.shown_uids = lambda: [-1]  # a gap that lines at the end do not close
    w._follow_changed(first, True)
    w._render_now()  # finds the gap
    w._render_now()
    assert rebuilt == [first]
    rebuilt.clear()
    w.render_all()  # e.g. a filter: all groups
    w._render_now()
    assert rebuilt == [first]  # hidden tabs defer their rebuild until activation
    assert other in w._render_pending
    w.tabs.setCurrentIndex(1)
    from PyQt6.QtTest import QTest
    for _ in range(100):
        QTest.qWait(10)
        if other in rebuilt:
            break
    assert rebuilt == [first, other]


def test_full_rebuild_yields_between_visible_groups(window, app):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest
    w = window
    for _ in range(9):
        w.add_group()
    w.toggle_side_by_side(True)
    w._render_timer.stop()
    w._render_pending.clear()
    rebuilt, heartbeats = [], []
    for pn in w.panels:
        pn.view.rebuild = lambda items, pn=pn: rebuilt.append(pn)
    pulse = QTimer(interval=0)
    pulse.timeout.connect(lambda: heartbeats.append(len(rebuilt)))
    pulse.start()
    w.render_all()
    w._render_now()
    assert len(rebuilt) == 1
    for _ in range(100):
        QTest.qWait(10)
        if len(rebuilt) == 10:
            break
    pulse.stop()
    assert len(rebuilt) == 10 and len(set(rebuilt)) == 10
    assert any(0 < n < 10 for n in heartbeats)


def test_close_finishes_background_cancellation_and_stops_rendering(window):
    import threading
    w = window
    started, cancelled = threading.Event(), threading.Event()
    async def pending_query():
        started.set()
        try:
            await asyncio.sleep(3600)
        finally:
            cancelled.set()
    future = w.run(pending_query())
    assert started.wait(1)
    w.render_all()
    w.close()
    assert cancelled.is_set() and future.cancelled()
    assert w.session.closed and not w._loop_thread.is_alive() and w.loop.is_closed()
    assert not w._render_timer.isActive() and not w._render_step_timer.isActive()
    late = w.run(pending_query())
    assert late.cancelled()
    before = len(w._incoming)
    message = ChatMessage("twitch", "chan", "Late", "after close")
    w.bridge.message.emit(message)
    w._emit(message, "twitch:chan")
    w.bridge.incoming.emit(False)
    w.bridge.incoming.emit(True)
    w.apply_deletion(Deletion("twitch", clear_all=True))
    w.render_all()
    assert len(w._incoming) == before
    assert not w._flush_timer.isActive() and not w._render_timer.isActive()


def test_deferred_rebuild_observes_latest_deletion_and_route(window, app):
    from PyQt6.QtTest import QTest
    w = window
    first, other = w.panels[0], w.add_group()
    for pn in (first, other):
        pn.rows["twitch"].edit.setText("chan")
    w.tabs.setCurrentIndex(0)
    message = ChatMessage("twitch", "chan", "Alice", "visible before deletion", msg_id="m", source="twitch:chan")
    w.add_message(message)
    w.render_all()
    w._render_now()
    assert other in w._render_pending
    w.apply_deletion(Deletion("twitch", msg_id="m", source="twitch:chan"))
    w.tabs.setCurrentIndex(1)
    for _ in range(100):
        QTest.qWait(10)
        if "visible before deletion (deleted)" in other.view.toPlainText():
            break
    assert message.deleted
    assert "visible before deletion (deleted)" in other.view.toPlainText()
    other.rows["twitch"].edit.setText("different")
    w._render_now()
    assert not other.view.retained_messages


def test_enter_on_an_emote_suggestion_does_not_send(window, app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    w = window
    w.accounts["twitch"].store.update("twitch", access_token="x", expires_at=9e12, user_name="Me", user_id="42")
    w.panels[0].rows["twitch"].edit.setText("examplechan")
    w.refresh_accounts()
    w._native_emotes["twitch:examplechan"] = {"PogChamp": "https://e/pog", "Kappa": "https://e/kappa"}
    sent = []
    w.send_to = lambda platform, channel, text: sent.append(text) or _done()
    w.run = lambda coro, **kw: coro.close() if hasattr(coro, "close") else None
    w.show()
    w.input.setFocus()
    QTest.keyClicks(w.input, "gg :po")
    assert w.emote_complete.visible()
    QTest.keyClick(w.emote_complete.completer.popup(), Qt.Key.Key_Return)
    assert w.input.text() == "gg PogChamp " and sent == []  # Enter picked the emote only
    QTest.keyClick(w.input, Qt.Key.Key_Return)
    assert sent == ["gg PogChamp"]
    w.logout("twitch")


async def _done():
    return None


def test_shared_chat_message_shows_once_per_group(window):
    """Twitch shared chat: two channels of one session in a group bring every message twice
    (same shared_id) – the group shows the first copy; a group with only one of them shows its copy."""
    w = window
    a = w.panels[0]
    a.rows["twitch"].edit.setText("chan_a")
    a.rows["kick"].edit.setText("chan_b")  # stands in for a second channel of the session
    b = w.add_group()
    b.rows["kick"].edit.setText("chan_b")

    def msg(platform, chan, text, shared):
        m = ChatMessage(platform, chan, "User", text, shared_id=shared)
        m.source = f"{platform}:{chan}"
        w.add_message(m)

    msg("twitch", "chan_a", "hello", "s1")
    msg("kick", "chan_b", "hello", "s1")
    msg("kick", "chan_b", "plain", "")
    w._flush_messages()
    assert [m.text for m in w.messages.values() if a in w.panels_for(m)] == ["hello", "plain"]
    assert [m.text for m in w.messages.values() if b in w.panels_for(m)] == ["hello", "plain"]


def test_chat_poll_counts_the_active_group_and_shows_the_result(window, monkeypatch):
    w = window
    a = w.panels[0]
    a.rows["twitch"].edit.setText("chan_a")
    a.rows["kick"].edit.setText("chan_b")
    sent, published = [], []
    monkeypatch.setattr(w, "_send_options", lambda: [("twitch:chan_a", "twitch", "chan_a", "Twitch")])
    monkeypatch.setattr(w, "_send_all", lambda text, options: sent.append((text, [o[0] for o in options])))
    monkeypatch.setattr(type(w.overlay), "running", property(lambda self: True))
    monkeypatch.setattr(w.overlay, "publish", published.append)
    w.start_poll("Next game?", ["WoW", "Werkstatt"], 0, announce=True)
    assert sent == [("Poll: Next game? – !1 WoW / !2 Werkstatt", ["twitch:chan_a"])]
    assert w.poll_bar.isVisibleTo(w) and published[-1]["state"] == "active" and published[-1]["groups"] == [1]

    def chat(platform, chan, user, text):
        m = ChatMessage(platform, chan, user, text, user_id=user)
        m.source = f"{platform}:{chan}"
        w.add_message(m)

    chat("twitch", "chan_a", "Alice", "!1")
    chat("kick", "chan_b", "Bob", "!2")
    chat("kick", "chan_b", "Carol", "!2 klar")
    chat("youtube", "other", "Dave", "!1")  # not in this group
    w._flush_messages()
    assert w.poll.counts == [1, 2]
    assert [b.value() for b in w.poll_bar.bars] == [33, 67] and "Werkstatt – 2 (67 %)" in w.poll_bar.bars[1].text()
    w.start_poll_dialog()  # a second one while it runs: refused, no dialog
    assert "running" in w.statusBar().currentMessage()
    w.end_poll()
    assert sent[-1][0] == "Poll ended: Next game? – winner: Werkstatt (3 votes) – WoW 33% · Werkstatt 67%"
    assert published[-1]["state"] == "ended" and w.poll_bar.close_btn.isVisibleTo(w)
    chat("twitch", "chan_a", "Late", "!1")
    w._flush_messages()
    assert w.poll.counts == [1, 2]
    w.close_poll()
    assert not w.poll_bar.isVisibleTo(w) and w.poll is None and published[-1]["state"] == "closed"


def test_poll_dialog_needs_a_question_and_two_options(window):
    from multichat.ui.poll import PollDialog

    d = PollDialog(window, can_send=False)
    ok = d.bb.button(d.bb.StandardButton.Ok)
    assert not ok.isEnabled() and not d.announce.isEnabled()
    d.question.setText("Pizza?")
    d.options[0].setText("Ja")
    assert not ok.isEnabled()
    d.options[3].setText("Nein")  # gaps are fine
    assert ok.isEnabled() and d.choices() == ["Ja", "Nein"]
    d.close()


def test_poll_dialog_platform_poll_limits(window):
    from multichat.ui.poll import PollDialog

    d = PollDialog(window, can_send=False, reasons={"youtube": "Log in to YouTube first"})
    assert list(d.native) == ["twitch", "youtube"]
    assert d.native["twitch"].isEnabled() and not d.native["youtube"].isEnabled()
    assert d.native["youtube"].toolTip() == "Log in to YouTube first"
    d = PollDialog(window, can_send=False)
    for i in range(5):
        d.options[i].setText(f"o{i}")
    assert d.native["twitch"].isEnabled() and not d.native["youtube"].isEnabled()  # YouTube: at most 4
    d.options[5].setText("o5")
    assert not d.native["twitch"].isEnabled() and "at most 5" in d.native["twitch"].toolTip()
    d.close()


def _wait(app, predicate, timeout=3):
    import time as _t

    end = _t.monotonic() + timeout
    while _t.monotonic() < end and not predicate():
        app.processEvents()
        _t.sleep(0.005)
    assert predicate(), "expected result did not arrive"


def test_poll_with_twitch_and_youtube_polls_alongside(window, app, monkeypatch):
    """The platforms' own polls run alongside: their votes are added, the chat's !1 there doesn't count."""
    w = window
    a = w.panels[0]
    a.rows["twitch"].edit.setText("corrgan")
    a.rows["kick"].edit.setText("corrgan")
    a.rows["youtube"].edit.setText("@corrgan")
    tw, yt = w.accounts["twitch"], w.accounts["youtube"]
    monkeypatch.setattr(type(tw), "logged_in", property(lambda self: True))
    monkeypatch.setattr(type(yt), "logged_in", property(lambda self: True))
    monkeypatch.setattr(type(tw), "user_name", property(lambda self: "Corrgan"))
    calls, votes = [], {"twitch": [2, 0], "youtube": [1, 3]}

    def fake(platform, name, result):
        async def f(*args):
            calls.append((platform, name, args))
            return result() if callable(result) else result
        monkeypatch.setattr(w.accounts[platform], name, f)

    fake("twitch", "create_poll", "tp1")
    fake("twitch", "poll_votes", lambda: ("ACTIVE", votes["twitch"]))
    fake("twitch", "end_poll", lambda: ("TERMINATED", [4, 0]))
    fake("youtube", "create_poll", ("chat1", "ym1"))
    fake("youtube", "poll_votes", lambda: ("active", votes["youtube"]))
    fake("youtube", "end_poll", lambda: ("closed", [1, 5]))
    sent = []
    monkeypatch.setattr(w, "_send_options", lambda: [("twitch:corrgan", "twitch", "corrgan", "Twitch"),
                                                     ("kick:corrgan", "kick", "corrgan", "Kick")])
    monkeypatch.setattr(w, "_send_all", lambda text, options: sent.append((options[0][1], text)))
    assert w._native_reasons() == {"twitch": "", "youtube": ""}
    w.start_poll("Next game?", ["WoW", "Werkstatt"], 0, announce=True, natives={"twitch", "youtube"})
    _wait(app, lambda: set(w._native) == {"twitch", "youtube"})
    # Twitch's once its poll has started
    assert sent == [("kick", "Poll: Next game? – !1 WoW / !2 Werkstatt"), ("twitch", "Poll: Next game? – WoW / Werkstatt")]
    assert calls[0] == ("twitch", "create_poll", ("Next game?", ["WoW", "Werkstatt"], 1800))
    for chan, platform, user in (("corrgan", "twitch", "T"), ("corrgan", "kick", "K")):
        m = ChatMessage(platform, chan, user, "!2", user_id=user)
        m.source = f"{platform}:{chan}"
        w.add_message(m)
    w._flush_messages()
    w._native_wait = {"twitch": 1, "youtube": 1}
    w._poll_second()
    _wait(app, lambda: w.poll.native == {"twitch": [2, 0], "youtube": [1, 3]})
    assert w.poll.counts == [3, 4]  # Twitch 2/0 + YouTube 1/3 + Kick's !2 (Twitch's !2 doesn't count)
    w.end_poll()
    _wait(app, lambda: len(sent) == 4)
    assert w.poll.counts == [5, 6] and sent[2][1].startswith("Poll ended: Next game? – winner: Werkstatt (11 votes)")
    assert {c[:2] for c in calls} >= {("twitch", "end_poll"), ("youtube", "end_poll")}


def test_platform_poll_refused_lets_the_chat_count_again(window, app, monkeypatch):
    w = window
    w.panels[0].rows["twitch"].edit.setText("corrgan")
    tw = w.accounts["twitch"]
    monkeypatch.setattr(type(tw), "logged_in", property(lambda self: True))
    monkeypatch.setattr(type(tw), "user_name", property(lambda self: "Corrgan"))

    async def refused(*args):
        from multichat.accounts import ApiError
        raise ApiError("Twitch (403): The broadcaster is not a partner or affiliate.", status=403)

    monkeypatch.setattr(tw, "create_poll", refused)
    w.start_poll("Q?", ["a", "b"], 0, announce=False, natives={"twitch"})
    _wait(app, lambda: "twitch" not in w.poll.native)
    assert "affiliate" in w.statusBar().currentMessage()
    m = ChatMessage("twitch", "corrgan", "T", "!1", user_id="t")
    m.source = "twitch:corrgan"
    w.add_message(m)
    w._flush_messages()
    assert w.poll.counts == [1, 0]
    w.end_poll()


def test_twitch_prediction_lock_and_resolve(window, app, monkeypatch):
    w = window
    w.panels[0].rows["twitch"].edit.setText("corrgan")
    tw = w.accounts["twitch"]
    monkeypatch.setattr(type(tw), "logged_in", property(lambda self: True))
    monkeypatch.setattr(type(tw), "user_name", property(lambda self: "Corrgan"))
    calls = []

    async def create(title, outcomes, seconds):
        calls.append(("create", title, outcomes, seconds))
        return "pr1", ["o1", "o2"]

    async def end(pid, status, winner=None):
        calls.append(("end", pid, status, winner))

    monkeypatch.setattr(tw, "create_prediction", create)
    monkeypatch.setattr(tw, "end_prediction", end)
    w.start_prediction("Boss?", ["Ja", "Nein"], 120)
    _wait(app, lambda: w.prediction is not None)
    assert w.prediction_bar.isVisibleTo(w) and [b.text() for b in w.prediction_bar.buttons] == [
        "Lock bets", "Winner: Ja", "Winner: Nein", "Cancel (points back)"]
    w.prediction_bar.buttons[0].click()
    _wait(app, lambda: w.prediction["locked"])
    assert next(b.text() for b in w.prediction_bar.buttons) == "Winner: Ja"
    w.prediction_bar.buttons[1].click()  # Nein wins
    _wait(app, lambda: w.prediction is None)
    assert calls[-1] == ("end", "pr1", "RESOLVED", "o2") and not w.prediction_bar.isVisibleTo(w)


@pytest.mark.parametrize(("source", "status"), [("eventsub", "resolved"), ("eventsub", "canceled"),
                                               ("hermes", "RESOLVED"), ("hermes", "CANCELED")])
def test_twitch_prediction_bar_goes_when_it_ends_elsewhere(window, app, monkeypatch, source, status):
    """Resolved or canceled on the Twitch website (or by a moderator): the bar above the input must
    not stay and block the next prediction."""
    from multichat.chat.poll_state import twitch_eventsub_state, twitch_hermes_state

    w = window
    w.panels[0].rows["twitch"].edit.setText("corrgan")

    async def create(title, outcomes, seconds):
        return "pr1", ["o1", "o2"]

    monkeypatch.setattr(w.accounts["twitch"], "create_prediction", create)
    w.start_prediction("Boss?", ["Ja", "Nein"], 120)
    _wait(app, lambda: w.prediction is not None)

    def report(pid, what):
        if source == "eventsub":
            kind = "progress" if what == "ACTIVE" else "end"
            s = twitch_eventsub_state(f"channel.prediction.{kind}",
                                      {"id": pid, "title": "Boss?", "status": what, "outcomes": []}, "corrgan")
        else:
            s = twitch_hermes_state("prediction", {"data": {"event": {"id": pid, "status": what, "outcomes": []}}},
                                    "corrgan")
        s.source = "twitch:corrgan"
        w.add_message(s)
        w._flush_messages()

    report("pr1", "ACTIVE")
    report("other", status)  # somebody else's prediction
    assert w.prediction is not None and w.prediction_bar.isVisibleTo(w)
    report("pr1", status)
    assert w.prediction is None and not w.prediction_bar.isVisibleTo(w)


def _wait_for(app, predicate, timeout=3):
    import time as _t

    end = _t.monotonic() + timeout
    while _t.monotonic() < end and not predicate():
        app.processEvents()
        _t.sleep(0.005)
    assert predicate(), "expected result did not arrive"


def test_poll_box_shows_polls_and_votes_with_the_website_login(window, app, monkeypatch):
    """Running polls/predictions of a group's channels in a box above its chat, like the websites:
    a button per option with its share; voting only with the option on and the website login."""
    from PyQt6.QtWidgets import QToolButton

    from multichat.chat.models import PollState

    w = window
    w.panels[0].rows["kick"].edit.setText("corrgan")
    w.config["web_vote"] = False

    def state(**kw):
        s = PollState(**{"platform": "kick", "channel": "corrgan", "kind": "poll", "id": "ja oder nein",
                         "title": "ja oder nein", "options": [["0", "ja", 1], ["1", "ne", 3]], **kw})
        s.source = "kick:corrgan"
        return s

    w.add_message(state())
    w._flush_messages()
    box = w.panels[0].poll_box
    card = next(iter(box.cards.values()))
    assert box.isVisibleTo(w) and [b.text() for b in card.buttons] == ["ja   25 % · 1", "ne   75 % · 3"]
    assert not card.buttons[0].isEnabled() and "Accounts" in card.buttons[0].toolTip()  # voting is off
    monkeypatch.setattr(w.web, "has", lambda platform: platform == "kick")
    w.config["web_vote"] = True
    w._refresh_votes()
    assert card.buttons[0].isEnabled()
    calls = []

    async def poll(_web, slug, option):
        calls.append(("poll", slug, option))

    async def pred(_web, slug, outcome, amount):
        calls.append(("pred", slug, outcome, amount))

    from multichat.platforms.kick import vote as kick_vote
    monkeypatch.setattr(kick_vote, "poll", poll)
    monkeypatch.setattr(kick_vote, "prediction", pred)
    card.buttons[1].click()
    _wait_for(app, lambda: card.chosen == 1)
    assert calls == [("poll", "corrgan", 1)] and card.buttons[1].text().startswith("✔ ne")
    # a channel bet (prediction): asks for the points
    from multichat.ui import vote as vote_ui
    monkeypatch.setattr(vote_ui.QInputDialog, "getInt", lambda *a, **k: (250, True))
    w.add_message(state(kind="prediction", id="pr1", title="Boss?", options=[["o1", "Klar", 0], ["o2", "Nee", 0]]))
    w._flush_messages()
    bet = box.cards[("kick:corrgan", "prediction", "pr1")]
    bet.buttons[0].click()
    _wait_for(app, lambda: bet.chosen == 0)
    assert calls[-1] == ("pred", "corrgan", "o1", 250)
    w.add_message(state(kind="prediction", id="pr1", title="Boss?", options=[["o1", "Klar", 250], ["o2", "Nee", 750]],
                        status="ended", winner="o2"))
    w._flush_messages()
    assert bet.buttons[1].text().startswith("🏆") and not bet.buttons[0].isEnabled() and bet.info.text() == "ended"
    bet.ended_at -= 60
    box.tick()
    assert ("kick:corrgan", "prediction", "pr1") not in box.cards and len(box.cards) == 1
    w.add_message(state(id="neu", title="neu?"))  # a new Kick poll replaces the old one
    w._flush_messages()
    assert list(box.cards) == [("kick:corrgan", "poll", "neu")]
    x = next(b for b in box.cards[("kick:corrgan", "poll", "neu")].findChildren(QToolButton) if b.text() == "×")
    x.click()  # × hides it, also its later updates (a real click: clicked(bool) once swallowed the key)
    w.add_message(state(id="neu", title="neu?"))
    w._flush_messages()
    assert not box.cards and not box.isVisibleTo(w)
    other = state(id="x")
    other.source = "kick:somebodyelse"  # not in this group
    w.add_message(other)
    w._flush_messages()
    assert not box.cards


def test_vote_dialog_is_readable_at_once(window, app):
    """It opened too narrow: the warning wrapped into a long column and had to be dragged wider."""
    from PyQt6.QtGui import QFont

    from multichat.ui.vote import WebVoteDialog

    old = app.font()
    try:
        for size in (10, 16):
            f = QFont(old)
            f.setPointSizeF(size)
            app.setFont(f)
            dlg = WebVoteDialog(window, window.web, False)
            dlg.show()
            app.processEvents()
            assert dlg.width() >= dlg.fontMetrics().averageCharWidth() * 90
            assert dlg.height() >= dlg.layout().totalHeightForWidth(dlg.width()) - 1  # nothing cut off
            dlg.close()
    finally:
        app.setFont(old)


def test_poll_box_says_why_your_own_twitch_prediction_takes_no_bets(window, monkeypatch):
    """Twitch doesn't let the broadcaster bet in their own predictions: say so instead of greyed buttons."""
    from multichat.chat.models import PollState

    w = window
    w.panels[0].rows["twitch"].edit.setText("corrganx")
    monkeypatch.setattr(w.web, "has", lambda platform: True)
    monkeypatch.setattr(w.web, "name", lambda platform: "corrganx")
    w.config["web_vote"] = True
    for kind, chan in (("prediction", "corrganx"), ("poll", "corrganx")):
        s = PollState("twitch", chan, kind, f"{kind}1", "Q?", [["a", "A", 0], ["b", "B", 0]])
        s.source = "twitch:corrganx"
        w.add_message(s)
    w._flush_messages()
    box = w.panels[0].poll_box
    bet, poll = box.cards[("twitch:corrganx", "prediction", "prediction1")], box.cards[("twitch:corrganx", "poll", "poll1")]
    assert not bet.buttons[0].isEnabled() and "own channel" in bet.buttons[0].toolTip()
    assert poll.buttons[0].isEnabled()  # a poll in your own channel: you may vote


def test_vote_dialog_shows_a_failed_take_over_as_copyable_text(window, app, monkeypatch):
    """The Flatpak hint carries a command – the status bar shows it 12 s and can't be copied."""
    from PyQt6.QtCore import Qt

    from multichat.accounts.web import NotLoggedIn
    from multichat.ui.vote import WebVoteDialog

    def refuse(platform, browser):
        raise NotLoggedIn("Allow it once:\n\nflatpak override --user --filesystem=~/.mozilla/firefox:ro x")

    monkeypatch.setattr(window.web, "take_over", refuse)
    dlg = WebVoteDialog(window, window.web, True)
    dlg.show()
    dlg.take_over("twitch")
    _wait_for(app, lambda: getattr(dlg, "error_box", None) is not None)
    box = dlg.error_box
    assert "flatpak override" in box.text()
    assert box.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    assert dlg.status["twitch"].text() != "reading …"
    box.close()
    dlg.close()


def test_side_by_side_shows_only_ticked_groups(window):
    from PyQt6.QtWidgets import QTabBar
    w = window
    for _ in range(3):
        w.add_group()
    w.toggle_side_by_side(True)
    ticks = [w.tabs.tabButton(i, QTabBar.ButtonPosition.LeftSide) for i in range(4)]
    assert all(t.isChecked() and not t.isHidden() for t in ticks)
    assert w._visible_panels() == w.panels
    ticks[1].setChecked(False)
    ticks[2].setChecked(False)
    assert w._visible_panels() == [w.panels[0], w.panels[3]]
    assert [pn.isHidden() for pn in w.panels] == [False, True, True, False]
    assert w.active_panel() in (w.panels[0], w.panels[3])
    assert [g["side"] for g in (pn.to_config() for pn in w.panels)] == [True, False, False, True]
    ticks[0].setChecked(False)
    ticks[3].setChecked(False)  # the last one stays
    assert ticks[3].isChecked() and w._visible_panels() == [w.panels[3]]
    w.tabs.setCurrentIndex(3)
    assert w.active_panel() is w.panels[3]
    w.toggle_side_by_side(False)  # tabs again: the ticks are hidden, one group on screen
    assert all(t.isHidden() for t in ticks)
    assert sum(not pn.isHidden() for pn in w.panels) == 1
    w.remove_group(w.panels[1])  # removed and reused: shown side by side again
    again = w.add_group()
    assert again.side and again.tick.isChecked()  # tick box is off the tab until side by side


def test_side_flag_survives_config_cleaning():
    from multichat.core.config import clean_groups
    groups = clean_groups([{"name": "a", "channels": [], "side": False}, {"name": "b", "channels": []},
                           {"name": "c", "channels": [], "side": "x"}], {})
    assert [g["side"] for g in groups] == [False, True, True]


def test_side_by_side_from_menu_starts_with_selected_tab(window):
    from PyQt6.QtWidgets import QTabBar
    w = window
    for _ in range(4):
        w.add_group()
    w.tabs.setCurrentIndex(2)
    resized = []
    w.resize = lambda *a: resized.append(a)
    w.isMaximized = lambda: True  # a maximized window is never resized
    w.side_action.trigger()
    ticks = [w.tabs.tabButton(i, QTabBar.ButtonPosition.LeftSide) for i in range(5)]
    assert [t.isChecked() for t in ticks] == [False, False, True, False, False]
    assert w._visible_panels() == [w.panels[2]] and w.active_panel() is w.panels[2]
    ticks[4].setChecked(True)
    ticks[0].setChecked(True)
    assert w._visible_panels() == [w.panels[0], w.panels[2], w.panels[4]]
    from PyQt6.QtTest import QTest
    QTest.qWait(20)
    assert resized == []
    w.side_action.trigger()  # off and on again: the selected tab only, again
    w.tabs.setCurrentIndex(4)
    w.side_action.trigger()
    assert w._visible_panels() == [w.panels[4]]


# second Fable review (20.11.2026)
def test_s1_window_session_keeps_no_cookies(window):
    # the web votes send the browser cookies themselves; a jar would attach the cookies
    # their answers set to every later anonymous request to the same site
    import aiohttp
    assert isinstance(window.session.cookie_jar, aiohttp.DummyCookieJar)


def test_p3_resolves_get_a_larger_thread_pool(window):
    async def workers():
        return await asyncio.get_running_loop().run_in_executor(None, lambda: None)
    asyncio.run_coroutine_threadsafe(workers(), window.loop).result(5)
    assert window.loop._default_executor._max_workers == 32


def test_messages_are_translated_into_the_app_language(window, app, monkeypatch):
    from multichat.chat import translate
    w = window
    calls, published = [], []

    async def fake_deepl(session, key, texts, lang, source=None, url=None):
        calls.append((key, texts, lang, source))
        return [("Hello streamer", source or "uk") for _t in texts]

    monkeypatch.setattr(translate, "deepl", fake_deepl)
    assert translate.load_identifier()  # loaded now, not in the background: deterministic detection
    monkeypatch.setattr(type(w.overlay), "running", property(lambda self: True))
    monkeypatch.setattr(w.overlay, "publish", published.append)
    w.config["translate_languages"] = None  # defaults: zh/ja/ko/uk
    t = w.translations
    t.set_key("k:fx")
    t.cache.clear()

    def settle(done):
        for _ in range(200):
            app.processEvents()
            if done():
                return
            asyncio.run(asyncio.sleep(0.01))

    zh = ChatMessage("twitch", "chan", "Li", "主播你好，今天玩什么？")
    zh2 = ChatMessage("twitch", "chan", "Wang", "主播你好，今天玩什么？")  # same text: one request
    cy = ChatMessage("twitch", "chan", "Olena", "Що це за гра?")  # Cyrillic: DeepL detects the language
    en = ChatMessage("twitch", "chan", "Bob", "hello")
    for m in (zh, zh2, cy, en):
        w.add_message(m)
    w._flush_messages()
    settle(lambda: zh.translation and cy.translation)
    assert zh.translation == zh2.translation == cy.translation == "Hello streamer"
    assert sorted(calls) == [("k:fx", ["Що це за гра?"], "en", "uk"), ("k:fx", ["主播你好，今天玩什么？"], "en", "zh")]
    assert not en.translation  # the app language itself is never translated
    shown = w.view.toPlainText()
    assert "Hello streamer" in shown and "主播你好" in shown  # translation and original
    assert {p["lid"] for p in published if p["type"] == "tr"} == {zh.uid, zh2.uid, cy.uid}

    # cached: a repeat gets its translation before it is shown, also in the overlay payload
    again = ChatMessage("twitch", "chan", "Zhao", "主播你好，今天玩什么？")
    w.add_message(again)
    w._flush_messages()
    assert again.translation == "Hello streamer" and len(calls) == 2
    assert [p for p in published if p["type"] == "msg"][-1]["tr"] == "Hello streamer"

    # right-click "Translate" works for any message (French is not enabled); the detected
    # language is named to DeepL, an unclear one is left to DeepL
    fr = ChatMessage("twitch", "chan", "Luc", "Bonjour à tous, c'est quoi ce jeu")
    t.translate_now(fr)
    settle(lambda: fr.translation)
    assert fr.translation == "Hello streamer" and calls[-1][3] == "fr"
    short = ChatMessage("twitch", "chan", "Max", "xD")
    t.translate_now(short)
    settle(lambda: short.translation)
    assert short.translation == "Hello streamer" and calls[-1][3] is None

    # without a key nothing is sent
    t.set_key("")
    t.cache.clear()
    other = ChatMessage("twitch", "chan", "Kim", "안녕하세요 반갑습니다")
    w.add_message(other)
    w._flush_messages()
    settle(lambda: False)
    assert not other.translation and len(calls) == 4


def test_insults_are_translated_with_the_glossary(window, app, monkeypatch):
    """A short abusive line in an enabled language is recognised and translated, with the insult glossary;
    the glossary is set up once per key, and a failure leaves translation working without it."""
    import json

    from multichat.chat import translate
    from multichat.core.paths import resource
    data = json.loads(resource("insults.json").read_text(encoding="utf-8"))
    word = data["pl"]["words"][0]
    w = window
    calls, setups = [], []

    async def fake_deepl(session, key, texts, lang, source=None, url=None, glossary=None):
        calls.append((texts, source, glossary))
        return [("translated", source) for _t in texts]

    async def fake_glossary(session, key, url=None):
        setups.append(key)
        if key == "bad":
            raise translate.TranslateError("nope")
        return "g-1"

    monkeypatch.setattr(translate, "deepl", fake_deepl)
    monkeypatch.setattr(translate, "deepl_glossary", fake_glossary)
    assert translate.load_identifier()
    w.config["translate_languages"] = ["pl"]
    t = w.translations
    t.set_key("k:fx")
    t.cache.clear()
    t.glossary = None

    def settle(done):
        for _ in range(200):
            app.processEvents()
            if done():
                return
            asyncio.run(asyncio.sleep(0.01))

    m = ChatMessage("twitch", "chan", "Jan", word)
    m2 = ChatMessage("twitch", "chan", "Ola", word + " " + word)
    plain = ChatMessage("twitch", "chan", "Ewa", "my god fighting shamans is obnoxious as fuck")  # English swearing, English not enabled
    for x in (m, m2, plain):
        w.add_message(x)
    w._flush_messages()
    settle(lambda: m.translation and m2.translation)
    assert m.translation == "translated" and not plain.translation
    assert all(src == "pl" and g == "g-1" for _texts, src, g in calls) and setups == ["k:fx"]

    t.set_key("bad")
    t.cache.clear()
    calls.clear()
    m3 = ChatMessage("twitch", "chan", "Jan", word + "!")
    w.add_message(m3)
    w._flush_messages()
    settle(lambda: m3.translation)
    assert m3.translation == "translated" and calls == [([word + "!"], "pl", None)]
    t.set_key("")


def test_without_a_key_installed_offline_models_translate(window, app, monkeypatch):
    from multichat.chat import offline
    w = window
    t = w.translations
    t.set_key("")
    t.cache.clear()
    t.hinted = False
    t.paused_until = 0.0
    w.config["translate_languages"] = ["zh", "uk"]
    calls = []

    def fake_translate(texts, source, lang):
        calls.append((source, list(texts), lang))
        return [f"{source}>{lang}" for _t in texts]

    monkeypatch.setattr(offline, "engine_available", lambda: True)
    monkeypatch.setattr(offline, "installed", lambda pair: True)
    monkeypatch.setattr(t.offline, "translate", fake_translate)

    def settle(done):
        for _ in range(300):
            app.processEvents()
            if done():
                return
            asyncio.run(asyncio.sleep(0.01))

    zh = ChatMessage("twitch", "chan", "Li", "主播你好，今天玩什么？")
    uk = ChatMessage("twitch", "chan", "Olena", "Що це за гра?")
    ru = ChatMessage("twitch", "chan", "Ivan", "Привет, как дела?")
    for m in (zh, uk, ru):
        w.add_message(m)
    w._flush_messages()
    settle(lambda: zh.translation and uk.translation and ru.translation)
    assert (zh.translation, uk.translation, ru.translation) == ("zh>en", "uk>en", "ru>en")
    assert {c[0] for c in calls} == {"zh", "uk", "ru"}  # Cyrillic split by the actual language, per message

    # a model missing: nothing is sent, a hint names the dialog
    monkeypatch.setattr(offline, "installed", lambda pair: pair[0] != "ko")
    w.config["translate_languages"] = ["ko"]
    calls.clear()
    ko = ChatMessage("twitch", "chan", "Kim", "안녕하세요 반갑습니다")
    w.add_message(ko)
    w._flush_messages()
    settle(lambda: False)
    assert not ko.translation and not calls
    assert "View" in w.statusBar().currentMessage()
    w.config["translate_languages"] = None


def test_translate_dialog_offers_and_downloads_missing_models(window, app, monkeypatch):
    from multichat.chat import offline
    from multichat.ui.dialogs import TranslateDialog
    monkeypatch.setattr(offline, "engine_available", lambda: False)
    dlg = TranslateDialog(window, ["zh"], "")
    assert not dlg.offline_button.isEnabled() and "not available" in dlg.offline_label.text()
    dlg.reject()

    have = set()
    monkeypatch.setattr(offline, "engine_available", lambda: True)
    monkeypatch.setattr(offline, "installed", lambda pair: pair in have)
    monkeypatch.setattr(offline, "download", lambda pair, progress=None, cancel=None: (have.add(pair), progress(1, 1)))
    dlg = TranslateDialog(window, ["zh"], "")
    assert dlg.offline_button.isEnabled() and "1 not downloaded" in dlg.offline_label.text()  # app English: zh→en only
    dlg.offline_button.click()
    for _ in range(200):
        app.processEvents()
        if "ready" in dlg.offline_label.text():
            break
        asyncio.run(asyncio.sleep(0.01))
    assert "ready" in dlg.offline_label.text() and not dlg.offline_button.isEnabled()
    dlg.checks["ko"].setChecked(True)
    assert "1 not downloaded" in dlg.offline_label.text()
    dlg.reject()


# Fable review of the offline translation (01.12.2026)
def test_offline_translation_runs_one_batch_at_a_time_in_its_own_thread(window, app, monkeypatch):
    import threading

    from multichat.chat import offline
    from multichat.chat import translate as tr
    w = window
    t = w.translations
    t.set_key("")
    t.cache.clear()
    t.paused_until = 0.0
    w.config["translate_languages"] = ["zh", "ja", "uk"]
    running, most, threads, release = [0], [0], set(), threading.Event()

    def slow_translate(texts, source, lang):
        threads.add(threading.current_thread().name)
        running[0] += 1
        most[0] = max(most[0], running[0])
        release.wait(5)
        running[0] -= 1
        # a model repeating itself: line breaks, a direction override, far too long
        return [f"{source}\n\u202e" + "a" * 5000 for _t in texts]

    monkeypatch.setattr(offline, "engine_available", lambda: True)
    monkeypatch.setattr(offline, "installed", lambda pair: True)
    monkeypatch.setattr(t.offline, "translate", slow_translate)

    def settle(done, rounds=300):
        for _ in range(rounds):
            app.processEvents()
            if done():
                return
            asyncio.run(asyncio.sleep(0.01))

    msgs = [ChatMessage("twitch", "chan", "Li", f"主播你好，今天玩什么？{i}") for i in range(60)]
    msgs += [ChatMessage("twitch", "chan", "Ai", "こんにちは、今日は何を作りますか"),
             ChatMessage("twitch", "chan", "Ivan", "Здравствуйте")]
    for m in msgs:
        w.add_message(m)
    w._flush_messages()
    settle(lambda: running[0] == 1)
    settle(lambda: False, rounds=30)
    assert running[0] == 1 and t.offline_busy and t.queue  # the rest waits instead of filling the pool
    release.set()
    settle(lambda: all(m.translation for m in msgs), rounds=600)
    assert all(m.translation for m in msgs)
    assert most[0] == 1 and threads == {"translate_0"}  # never the shared network pool
    assert msgs[-1].translation.startswith("ru ")  # Russian without its own letters: the Russian model
    for m in msgs:
        assert "\n" not in m.translation and "\u202e" not in m.translation
        assert len(m.translation) <= tr.MAX_TRANSLATION
    assert not t.offline_busy and not t.queue and not t.waiting
    w.config["translate_languages"] = None


def test_closing_the_dialog_during_a_download_says_so_and_hints_again(window, app, monkeypatch):
    import threading

    from PyQt6.QtWidgets import QDialog

    from multichat.chat import offline
    from multichat.ui import dialogs
    gate, stopped = threading.Event(), []

    def blocking_download(pair, progress=None, cancel=None):
        gate.wait(5)
        stopped.append(cancel.is_set())
        raise offline.DownloadError("cancelled")

    monkeypatch.setattr(offline, "engine_available", lambda: True)
    monkeypatch.setattr(offline, "installed", lambda pair: False)
    monkeypatch.setattr(offline, "download", blocking_download)
    dlg = dialogs.TranslateDialog(window, ["zh"], "")
    dlg.offline_button.click()
    assert not dlg.ok_button.isEnabled()  # OK would silently stop the download
    dlg.reject()
    gate.set()
    for _ in range(100):
        if stopped:
            break
        asyncio.run(asyncio.sleep(0.01))
    assert dlg.download_cancelled and stopped == [True]

    # through the menu: the status bar says so, and the "models missing" hint comes again
    class Closed(dialogs.TranslateDialog):
        def exec(self):
            self.download_cancelled = True
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr("multichat.ui.main_window.TranslateDialog", Closed)
    window.translations.hinted = True
    window.edit_translation()
    assert not window.translations.hinted
    assert window.statusBar().currentMessage() == "Model download cancelled"


def test_tabs_without_tick_have_no_gap(window):
    """Not side by side: no (hidden) tick box on the tabs – it left an empty gap before the
    group's name (Windows build, 08.12.2026)."""
    from PyQt6.QtWidgets import QTabBar
    w = window
    w.add_group()
    left = QTabBar.ButtonPosition.LeftSide
    assert all(w.tabs.tabButton(i, left) is None for i in range(2))
    narrow = w.tabs.tabRect(0).width()
    w.toggle_side_by_side(True)
    assert all(w.tabs.tabButton(i, left) is w.panels[i].tick and not w.panels[i].tick.isHidden() for i in range(2))
    assert w.tabs.tabRect(0).width() > narrow
    w.toggle_side_by_side(False)
    assert all(w.tabs.tabButton(i, left) is None for i in range(2))
    assert w.tabs.tabRect(0).width() == narrow
    w.toggle_side_by_side(True)  # the same tick boxes come back
    assert w.tabs.tabButton(1, left) is w.panels[1].tick

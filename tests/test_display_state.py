# SPDX-License-Identifier: GPL-3.0-or-later
"""What the window shows is what is really going on: pause, quiet mode, channel status,
emote service outages, the chat log, mentions/translation details, first chatters."""
import asyncio
import json

from test_gui import app, window  # noqa: F401 – offline fixtures

from multichat.chat.models import ChatMessage, Deletion


def _msg(channel, user, text="hi", **kw):
    return ChatMessage("twitch", channel, user, text, source=f"twitch:{channel}", **kw)


def test_pause_applies_to_new_and_reused_groups(window):
    w = window
    w.pause_action.setChecked(True)
    new = w.add_group()
    assert new.view.paused and not new.view.follow  # a new group during the pause stands still too
    w.close_group(new)
    w.pause_action.setChecked(False)  # the closed group is not among the open ones
    reused = w.add_group()
    assert reused is new and not reused.view.paused and reused.view.follow
    reused.rows["twitch"].edit.setText("chan")
    w.add_message(_msg("chan", "Alice", "after the pause"))
    w._flush_messages()
    while w._catch_up:  # just resumed: added in the next turn of the event loop
        w._render_step()
    assert "after the pause" in reused.view.toPlainText()


def test_quiet_mode_lines_stay_hidden_in_a_rebuild(window):
    w = window
    panel = w.panels[0]
    panel.rows["twitch"].edit.setText("chan")
    panel.quiet.enabled, panel.quiet.on_rate = True, 3
    for i in range(30):
        w.add_message(_msg("chan", f"user{i}", f"spam{i}"))
    w.add_message(_msg("chan", "Mod", "keep me", badges=("moderator",)))
    w._flush_messages()
    assert panel.quiet.active
    assert "spam" not in panel.view.toPlainText() and "keep me" in panel.view.toPlainText()
    w.filters["kick"].setChecked(False)  # any full re-render
    w._render_now()
    assert "spam" not in panel.view.toPlainText() and "keep me" in panel.view.toPlainText()
    panel.quiet.enabled = False  # switched off: everything is shown again, as before
    w.render_all()
    w._render_now()
    assert "spam7" in panel.view.toPlainText()
    w.filters["kick"].setChecked(True)  # saved settings are shared between tests


def test_reused_group_takes_the_current_quiet_rate(window):
    w = window
    closed = w.add_group()
    w.close_group(closed)
    w.config["quiet_rate"] = 40
    reused = w.add_group()
    assert reused is closed and reused.quiet.on_rate == 40
    w.config["quiet_rate"] = 15


def test_channel_status_follows_the_real_connection(window):
    w = window
    row = w.panels[0].rows["twitch"]
    row.edit.setText("somechan")
    w.toggle_row(row)
    w.set_status("twitch:somechan", "connected (somechan)")
    second = w.add_group()
    second.rows["twitch"].edit.setText("somechan")
    other = second.rows["twitch"]
    assert other.status.full == "connected (somechan)"  # same connection, same status
    assert "connected (somechan)" in other.status.toolTip()
    row.edit.setText("somechanx")
    assert row.status.full == "–"  # nothing is connected under this name
    second.rows["twitch"].edit.setText("")
    row.edit.setText("somechan")  # the change stopped the chat: still not connected
    assert "twitch:somechan" not in w.readers and row.status.full == "–"


def test_invalid_channel_note_survives_edits_elsewhere(window):
    w = window
    row = w.panels[0].rows["twitch"]
    row.edit.setText("not valid!")
    w.toggle_row(row)
    note = row.status.full
    assert note != "–"
    w.panels[0].rows["kick"].edit.setText("abc")
    assert row.status.full == note


def test_emote_service_outage_keeps_the_old_set_and_retries_later(monkeypatch):
    from multichat.chat import emotes

    clock = [1000.0]
    monkeypatch.setattr(emotes.time, "monotonic", lambda: clock[0])
    down = set()
    calls = []

    class Response:
        content_length = None

        def __init__(self, url):
            self.url = url
            self.status = 503 if any(d in url for d in down) else 200
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def iter_chunked(self, size):
            seven = {"name": "seven", "data": {"host": {"url": "//cdn.7tv.app/e/1", "files": []}}}
            if "7tv.io/v3/users" in self.url:
                yield json.dumps({"emote_set": {"emotes": [seven]}}).encode()
            elif "emote-sets" in self.url:
                yield json.dumps({"emotes": [seven]}).encode()
            elif "betterttv" in self.url and "users" in self.url:
                yield json.dumps({"channelEmotes": [{"id": "0" * 24, "code": "bEmote"}]}).encode()
            elif "betterttv" in self.url:
                yield json.dumps([{"id": "1" * 24, "code": "bGlobal"}]).encode()
            else:
                yield b"{}"

    class Session:
        def get(self, url, **kwargs):
            calls.append(url)
            return Response(url)

    async def run():
        s = emotes.EmoteStore(Session)
        key = ("twitch", "chan")

        down.add("7tv.io")  # one service is out while the channel connects
        await s.load_channel("twitch", "chan", "123")
        assert set(s.channels[key]) == {"bEmote"}
        assert not s._needs_load(key, "123")  # not at once …
        down.clear()
        clock[0] += 3600
        assert s._needs_load(key, "123")  # … but again later, not only after the 6 h
        await s.load_channel("twitch", "chan", "123")
        assert set(s.channels[key]) == {"bEmote", "seven"}

        down.update(("7tv.io", "betterttv", "frankerfacez"))  # everything out at the next refresh
        clock[0] += emotes.CHANNEL_TTL
        await s.load_channel("twitch", "chan", "123")
        assert set(s.channels[key]) == {"bEmote", "seven"}

        counts = await s.load_global()
        assert counts == {} and not s.global_loaded  # 503 is not "loaded, no emotes"

    asyncio.run(run())


def test_global_emotes_are_retried_on_their_own(monkeypatch):
    from multichat.chat import emotes

    monkeypatch.setattr(emotes, "RETRY_FAILED", 0.01, raising=False)

    async def run():
        s = emotes.EmoteStore(lambda: None)
        answers = [OSError("no network yet")]

        async def fake_json(url):
            if answers:
                raise answers[0]
            return [{"id": "1" * 24, "code": "bGlobal"}] if "betterttv" in url else None

        s._json = fake_json
        await s.load_global()
        assert not s.global_loaded
        answers.clear()  # the network is back
        for _ in range(100):
            await asyncio.sleep(0.01)
            if s.global_loaded:
                break
        assert s.global_loaded and "bGlobal" in s.global_

    asyncio.run(run())


def test_switched_off_emote_services_are_not_asked():
    from multichat.chat import emotes

    async def run():
        s = emotes.EmoteStore(lambda: None)
        asked = []

        async def fake_json(url):
            asked.append(url)

        s._json = fake_json
        s.enabled = False
        s.schedule_channel("twitch", "chan", "123")
        await asyncio.sleep(0.02)
        assert asked == []
        s.enabled = True  # switched on again: the next line of the chat loads them
        s.schedule_channel("twitch", "chan", "123")
        await asyncio.sleep(0.02)
        assert len(asked) == 3

    asyncio.run(run())


def test_chat_log_reports_a_write_error_once_and_recovers(window, tmp_path):
    w = window
    log = w.chat_log
    log.folder = tmp_path / "blocked"
    log.folder.write_text("a file where the folder should be")
    w.chatlog_action.setChecked(True)
    w.statusBar().clearMessage()
    shown = []
    w.statusBar().messageChanged.connect(shown.append)
    w.panels[0].rows["twitch"].edit.setText("chan")
    for text in ("one", "two", "three"):
        w.add_message(_msg("chan", "Alice", text))
        w._flush_messages()
    assert len([t for t in shown if "Chat log" in t]) == 1  # said once, and visibly
    log.folder = tmp_path / "ok"  # the disk works again
    w.add_message(_msg("chan", "Alice", "four"))
    w._flush_messages()
    lines = [json.loads(x) for p in log.folder.glob("*.jsonl") for x in p.read_text().splitlines()]
    assert [x["text"] for x in lines] == ["four"]
    w.chatlog_action.setChecked(False)


def test_chat_log_flush_error_is_not_silent_and_no_line_is_glued(tmp_path):
    from multichat.chat.chat_log import ChatLog

    errors = []
    log = ChatLog(tmp_path)
    log.on_error = errors.append
    log.set_enabled(True)
    first = ChatMessage("kick", "chan", "U", "first")
    log.write(first)
    log.flush()
    path = next(tmp_path.glob("*.jsonl"))
    with path.open("a") as f:
        f.write('{"half": ')  # what a full disk leaves behind

    class Full:
        def write(self, _line):
            pass

        def flush(self):
            raise OSError(28, "No space left on device")

        close = flush

    name = next(iter(log._files))
    log._files[name].close()
    log._files[name] = Full()
    log.write(first)
    log.flush()
    log.flush()
    assert len(errors) == 1
    log.write(ChatMessage("kick", "chan", "U", "after"))
    log.flush()
    assert json.loads(path.read_text().splitlines()[-1])["text"] == "after"
    log.close()


def test_chat_log_records_deletions_and_bans(window, tmp_path):
    w = window
    w.chat_log.folder = tmp_path
    w.chatlog_action.setChecked(True)
    w.panels[0].rows["twitch"].edit.setText("chan")
    w.add_message(_msg("chan", "Troll", "bad words", user_id="9", msg_id="m1"))
    for ev in (Deletion("twitch", msg_id="m1", source="twitch:chan"),
               Deletion("twitch", user_id="9", source="twitch:chan"),
               Deletion("twitch", clear_all=True, source="twitch:chan")):
        w.apply_deletion(ev)
    w.chatlog_action.setChecked(False)
    files = list(tmp_path.glob("*.jsonl"))
    assert len(files) == 1  # the same file as the channel's messages
    lines = [json.loads(x) for x in files[0].read_text().splitlines()]
    assert lines[0]["text"] == "bad words" and "event" not in lines[0]
    assert [x.get("event") for x in lines[1:]] == ["deletion"] * 3
    assert (lines[1]["msg_id"], lines[2]["user_id"], lines[3]["clear_all"]) == ("m1", "9", True)
    for x in lines[1:]:  # the act itself and nothing more: no name, no text again
        assert x["user"] == x["text"] == "" and (x["platform"], x["channel"]) == ("twitch", "chan")
        assert set(x) <= {"ts", "platform", "channel", "user", "user_id", "msg_id", "text", "event", "clear_all"}


def test_mentions_are_exact():
    from multichat.ui.chat_view import own_pattern
    from multichat.ui.window_send import route_mentions

    seen = {"anna": {"twitch:c"}, "max": {"kick:c"}, "anna lena": {"youtube:c"}}
    assert route_mentions("@anna-lena hi", seen) == (set(), {"anna-lena"})
    assert route_mentions("@max.muster hi", seen) == (set(), {"max.muster"})
    assert route_mentions("mail a@anna.de", seen) == (set(), set())
    assert route_mentions("@anna. @max- @@anna", seen)[0] == {"twitch:c", "kick:c"}
    assert route_mentions("@Anna Lena hi", seen)[0] == {"youtube:c"}
    me = own_pattern("Anna")
    assert all(me.search(t) for t in ("@Anna hi", "hi anna!", "thanks @anna.", "@@anna"))
    assert not any(me.search(t) for t in ("@anna-lena hi", "@anna.muster", "a@anna.de", "annabelle"))


def test_kaomoji_are_not_japanese():
    from multichat.chat.translate import detect

    for face in ("(ﾉ◕ヮ◕)ﾉ", "(ノಠ益ಠ)ノ彡┻━┻", "lol (ﾟДﾟ)", "(・・;)"):
        assert detect(face, "de") not in ("ja", "zh"), face
    assert detect("こんにちは", "de") == "ja"
    assert detect("これ見て (ﾉ◕ヮ◕)ﾉ", "de") == "ja"
    assert detect("你好吗", "de") == "zh"


def test_offline_translation_leaves_links_and_names_alone(monkeypatch):
    from multichat.chat import offline

    class Mangle:
        def translate(self, texts):  # what a real tokenizer does to punctuation, and more
            return [" ".join(offline.BPE.TOKENS.findall(t)).upper() for t in texts]

    monkeypatch.setattr(offline, "installed", lambda pair: True)
    monkeypatch.setattr(offline.Translator, "_model", lambda self, pair: Mangle())
    out = offline.Translator().translate(
        ["@Max_92 mira https://youtu.be/dQw4w9WgXcQ ya", "@ann", "hola", "www.a.de/x?y=1 bien"], "es", "de")
    assert out == ["@Max_92 MIRA https://youtu.be/dQw4w9WgXcQ YA", "@ann", "HOLA", "www.a.de/x?y=1 BIEN"]


def test_full_translation_queue_drops_the_oldest(window, monkeypatch):
    from multichat.ui import translation

    monkeypatch.setattr(translation, "MAX_WAITING", 3)
    t = window.translations
    msgs = {text: _msg("chan", "U", text) for text in ("asked", "a", "b", "c", "d")}
    t._request(msgs["asked"], ("asked", "de"), "es", asked=True)
    for text in ("a", "b", "c", "d"):
        t._request(msgs[text], (text, "de"), "es", asked=False)
    t.timer.stop()
    assert [k[0] for k, _s in t.queue] == ["asked", "c", "d"]
    assert set(t.waiting) == {k for k, _s in t.queue}


def test_first_chatter_warm_up_starts_again_after_a_disconnect(window, monkeypatch):
    from multichat.chat import first_chatters

    clock = [1000.0]
    monkeypatch.setattr(first_chatters.time, "time", lambda: clock[0])
    w = window
    w.panels[0].rows["kick"].edit.setText("chan")

    def write(user):
        m = ChatMessage("kick", "chan", user, "hi", source="kick:chan", parts=[("text", "hi", "")])
        w.add_message(m)
        w._flush_messages()
        return m.first_chat

    w.connect_key("kick", "chan")
    assert not write("early")
    clock[0] += 60
    w.disconnect_key("kick:chan")
    clock[0] += first_chatters.WARM_UP
    w.connect_key("kick", "chan")
    assert not write("someone")  # just connected: everyone would be "new"
    clock[0] += first_chatters.WARM_UP
    assert write("newbie") and not write("early")

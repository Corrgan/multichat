# SPDX-License-Identifier: GPL-3.0-or-later
"""Import of followed channels: the API calls (fake answers only), name matching, the dialog and the groups it adds."""
import asyncio

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QLabel
from test_gui import app, window  # noqa: F401 – shared fixtures

from multichat.accounts import ApiError, FileBackend, SecretStore, TwitchAccount, YouTubeAccount
from multichat.ui import follows
from multichat.ui.follows import Entry, Follows
from multichat.ui.follows_dialog import FollowsDialog


def account(cls, tmp_path):
    store = SecretStore("tokens", FileBackend(tmp_path))
    acc = cls(store, lambda p: ("CID", "SECRET"), lambda: None)
    store.replace(cls.platform, {"access_token": "x", "expires_at": 9e12, "user_id": "42", "user_name": "Me"})
    return acc


def test_twitch_needs_the_follows_scope_and_pages(tmp_path):
    assert "user:read:follows" in TwitchAccount.scopes.split()
    acc = account(TwitchAccount, tmp_path)
    calls = []

    async def fake(method, url, params=None, **kw):
        calls.append((url.rsplit("/helix", 1)[1], dict(params)))
        if not params.get("after"):
            return {"data": [{"broadcaster_login": "alice", "broadcaster_name": "Alice"}], "pagination": {"cursor": "c1"}}
        return {"data": [{"broadcaster_login": "bob", "broadcaster_name": "BoB"}, {"nope": 1}], "pagination": {}}

    acc.request = fake
    assert asyncio.run(acc.followed_channels()) == [("alice", "Alice"), ("bob", "BoB")]
    assert calls[0] == ("/channels/followed", {"user_id": "42", "first": "100"}) and calls[1][1]["after"] == "c1"


def test_twitch_follows_stop_at_the_limit(tmp_path):
    acc = account(TwitchAccount, tmp_path)

    async def endless(method, url, params=None, **kw):
        return {"data": [{"broadcaster_login": f"c{i}", "broadcaster_name": f"C{i}"} for i in range(100)], "pagination": {"cursor": "more"}}

    acc.request = endless
    assert len(asyncio.run(acc.followed_channels(limit=250))) == 250


def test_youtube_subscriptions_page_through(tmp_path):
    acc = account(YouTubeAccount, tmp_path)
    pages = []

    async def fake(method, url, params=None, **kw):
        pages.append(dict(params))
        if "pageToken" not in params:
            return {"items": [{"snippet": {"title": "One", "resourceId": {"channelId": "UC1"}}}], "nextPageToken": "t2"}
        return {"items": [{"snippet": {"title": "Two", "resourceId": {"channelId": "UC2"}}}, {"snippet": {}}]}

    acc.request = fake
    assert asyncio.run(acc.subscriptions()) == [("UC1", "One"), ("UC2", "Two")]
    assert pages[0]["mine"] == "true" and pages[0]["part"] == "snippet" and pages[1]["pageToken"] == "t2"


def test_youtube_subscriptions_stop_at_1000(tmp_path):
    acc = account(YouTubeAccount, tmp_path)

    async def endless(method, url, params=None, **kw):
        return {"items": [{"snippet": {"title": "x", "resourceId": {"channelId": "UC" + params.get("pageToken", "0") + str(i)}}}
                          for i in range(50)], "nextPageToken": params.get("pageToken", "0") + "1"}

    acc.request = endless
    assert len(asyncio.run(acc.subscriptions())) == 1000


def test_fetch_explains_each_platform(tmp_path):
    class Acc:
        def __init__(self, logged_in=True, **fns):
            self.logged_in = logged_in
            for k, v in fns.items():
                setattr(self, k, v)

    async def followed():
        return [("alice", "Alice"), ("bob", "Bob")]

    async def live_info(logins):
        assert logins == ["alice", "bob"]
        return {"bob": ("", 5)}

    async def subs():
        raise ApiError("Missing scope", status=403)

    result = asyncio.run(follows.fetch({"twitch": Acc(followed_channels=followed, live_info=live_info),
                                        "youtube": Acc(subscriptions=subs)}))
    assert [(e.channel, e.live) for e in result.twitch] == [("alice", False), ("bob", True)]
    assert result.state == {"twitch": "ok", "youtube": "relogin"}

    async def old_twitch():
        raise ApiError("Missing scope: user:read:follows", status=401)

    async def broken():
        raise RuntimeError("boom")

    result = asyncio.run(follows.fetch({"twitch": Acc(followed_channels=old_twitch), "youtube": Acc(False)}))
    assert result.state == {"twitch": "relogin", "youtube": "login"} and not result.twitch  # no crash
    result = asyncio.run(follows.fetch({"twitch": Acc(followed_channels=broken), "youtube": None}))
    assert result.state == {"twitch": "error", "youtube": "login"} and result.error["twitch"] == "boom"


def test_a_failing_live_lookup_keeps_the_list(tmp_path):
    class Tw:
        logged_in = True

        async def followed_channels(self):
            return [("alice", "Alice")]

        async def live_info(self, logins):
            raise RuntimeError("down")

    result = asyncio.run(follows.fetch({"twitch": Tw()}))
    assert [e.channel for e in result.twitch] == ["alice"] and result.state["twitch"] == "ok"


# ---- matching ------------------------------------------------------------------- #
def test_matching_only_suggests_and_needs_a_unique_name():
    tw = [Entry("twitch", "alice", "Alice", live=True), Entry("twitch", "bob_gaming", "Bob_Gaming"),
          Entry("twitch", "carol", "Carol"), Entry("twitch", "dave", "Dave")]
    yt = [Entry("youtube", "UCa", "Alice"), Entry("youtube", "UCb", "Bob Gaming"), Entry("youtube", "UCc1", "Carol"),
          Entry("youtube", "UCc2", "CAROL"), Entry("youtube", "UCe", "Eve")]
    rows = follows.suggest(tw, yt)
    by = {r.title: r for r in rows}
    assert rows[0].title == "Alice" and rows[0].live  # live first
    assert by["Alice"].suggested and by["Alice"].youtube.channel == "UCa"
    assert by["Bob_Gaming"].suggested and by["Bob_Gaming"].youtube.channel == "UCb"
    carol = next(r for r in rows if r.twitch and r.twitch.channel == "carol")
    assert not carol.suggested and carol.youtube is None  # two YouTube channels fit: no suggestion
    assert not by["Dave"].suggested
    assert sorted(r.title for r in rows if r.twitch is None) == ["CAROL", "Carol", "Eve"]


def test_build_groups_pair_only_when_confirmed():
    row = follows.Row(Entry("twitch", "alice", "Alice"), Entry("youtube", "UCa", "Alice"), True)
    alone = follows.Row(Entry("twitch", "bob", "Bob"))
    one = follows.build_groups([(row, True), (alone, False)], "f1")
    assert [[c["platform"] for c in g["channels"]] for g in one] == [["twitch", "youtube"], ["twitch"]]
    two = follows.build_groups([(row, False)], "f1")
    assert [[c["platform"] for c in g["channels"]] for g in two] == [["twitch"], ["youtube"]]  # not confirmed: two groups
    assert all(g["folder"] == "f1" and g["open"] is False and g["watch"] is False and g["id"] for g in one + two)
    assert len({g["id"] for g in one + two}) == 4


# ---- dialog and window ------------------------------------------------------------ #
def make_follows():
    return Follows(
        twitch=[Entry("twitch", "alice", "Alice", live=True), Entry("twitch", "bob", "Bob"), Entry("twitch", "have", "Have")],
        youtube=[Entry("youtube", "UCa", "Alice"), Entry("youtube", "UCz", "Zed")],
        state={"twitch": "ok", "youtube": "ok"})


def test_dialog_lists_unknown_channels_and_collects_ticks(app):
    dlg = FollowsDialog(None, make_follows(), [("f1", "One"), ("f2", "Two")], existing={"twitch:have"})
    assert [r.title for r in dlg.rows] == ["Alice", "Bob", "Zed"]  # "have" is in a group already
    assert dlg.table.item(0, 1).text().startswith("● ") and dlg.table.item(0, 3).flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert not dlg.table.item(1, 3).flags() & Qt.ItemFlag.ItemIsUserCheckable  # nothing to confirm for Bob
    assert dlg.chosen() == []  # nothing is ticked for you
    dlg.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    dlg.table.item(2, 0).setCheckState(Qt.CheckState.Checked)
    assert [(r.title, same) for r, same in dlg.chosen()] == [("Alice", False), ("Zed", False)]  # the match is not confirmed
    dlg.table.item(0, 3).setCheckState(Qt.CheckState.Checked)
    assert next((r.title, same) for r, same in dlg.chosen()) == ("Alice", True)
    dlg.filter.setText("zed")
    assert [dlg.table.isRowHidden(i) for i in range(3)] == [True, True, False]
    dlg._tick_all(False)
    assert [r.title for r, _s in dlg.chosen()] == ["Alice"]  # only the shown ones were unticked
    assert dlg.target() == ("f1", "")


def test_dialog_tells_what_is_missing(app):
    f = Follows(state={"twitch": "relogin", "youtube": "login"})
    dlg = FollowsDialog(None, f, [("f1", "One")], set())
    text = " ".join(lab.text() for lab in dlg.findChildren(QLabel))
    assert "log in again" in text and "not logged in" in text and "Kick" in text and not dlg.rows


def test_window_adds_the_ticked_channels_as_groups_in_a_new_folder(window, monkeypatch):
    w = window
    before = len(w.catalog)

    def fake_exec(self):
        self.table.item(0, 0).setCheckState(Qt.CheckState.Checked)  # Alice, not confirmed as one person
        self.table.item(3, 0).setCheckState(Qt.CheckState.Checked)  # Zed (row 2 is Have)
        self.new_folder.setText("Followed")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FollowsDialog, "exec", fake_exec)
    w._follows_ready(make_follows())
    assert len(w.catalog) == before + 3  # Alice twice (Twitch, YouTube), Zed
    new = w.catalog[before:]
    folder = w.folders[-1]
    assert folder["name"] == "Followed" and all(g["folder"] == folder["id"] and g["open"] is False for g in new)
    assert [g["channels"][0]["channel"] for g in new] == ["alice", "UCa", "UCz"]
    assert len(w.panels) == 1  # the new groups are in the sidebar, not opened
    assert [gids for fid, gids in w.sidebar.structure() if fid == folder["id"]] == [[g["id"] for g in new]]
    # twitch of the new groups is now looked at for live status, YouTube not (no ⭐)
    assert "twitch:alice" in w.live_watch.targets() and "youtube:UCa" not in w.live_watch.targets()
    w.save_config()
    assert w.config["folders"][-1]["name"] == "Followed" and len(w.config["groups"]) == before + 3


def test_window_cancel_adds_nothing(window, monkeypatch):
    w = window
    before, folders = len(w.catalog), len(w.folders)
    monkeypatch.setattr(FollowsDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    w._follows_ready(make_follows())
    assert len(w.catalog) == before and len(w.folders) == folders

    def nothing_ticked(self):
        self.new_folder.setText("Empty")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FollowsDialog, "exec", nothing_ticked)
    w._follows_ready(make_follows())
    assert len(w.catalog) == before and len(w.folders) == folders  # no empty folder is left behind


def test_import_runs_fetch_on_the_loop(window, monkeypatch):
    w = window
    seen = []
    monkeypatch.setattr(follows, "fetch", lambda accounts, entered=(): seen.append(set(accounts)) or asyncio.sleep(0))
    monkeypatch.setattr(w, "run", lambda coro, **kw: (coro.close(), seen.append(kw["then"].__name__))[0])
    w.import_follows()
    w.import_follows()  # while one is running a second click does nothing
    assert seen[1] == "_follows_ready" and len(seen) == 2 and {"twitch", "youtube", "kick"} <= seen[0]
    w._follows_busy = False


# ---- not offered again: channels a group already has ------------------------------ #
def test_known_youtube_reads_ids_handles_and_urls():
    ids, handles = follows.known_youtube([
        "UCabcdefghijklmnopqrstuv", "https://www.youtube.com/channel/UC0123456789abcdefghijkl", "@Some_Handle",
        "https://www.youtube.com/@Other.Handle/live", "dQw4w9WgXcQ", "https://www.youtube.com/c/oldname", "", "  "])
    assert ids == {"UCabcdefghijklmnopqrstuv", "UC0123456789abcdefghijkl"}
    assert handles == {"some_handle", "other.handle"}  # videos and the old /c/ names say nothing to compare


def test_channel_handles_ask_per_fifty_ids(tmp_path):
    acc = account(YouTubeAccount, tmp_path)
    asked = []

    async def fake(method, url, params=None, **kw):
        asked.append(params["id"].split(","))
        return {"items": [{"id": i, "snippet": {"customUrl": "@H" + i}} for i in params["id"].split(",")[:2]]
                + [{"id": "x", "snippet": {"customUrl": "oldcustom"}}, {"id": "y", "snippet": {}}]}

    acc.request = fake
    got = asyncio.run(acc.channel_handles([f"UC{i}" for i in range(120)]))
    assert [len(a) for a in asked] == [50, 50, 20] and got["UC0"] == "huc0" and "x" not in got and len(got) == 6


def fake_youtube(subs, handles=None, fail=False):
    asked = []

    class Yt:
        logged_in = True

        async def subscriptions(self):
            return subs

        async def channel_handles(self, ids):
            asked.append(list(ids))
            if fail:
                raise ApiError("quota", status=403)
            return handles or {}

    yt = Yt()
    yt.asked = asked
    return yt


def uc(n):
    return "UC" + str(n).ljust(22, "x")


UC1, UC2, UC3, UC4, UC9 = (uc(n) for n in (1, 2, 3, 4, 9))


def test_subscriptions_already_in_a_group_are_left_out():
    subs = [(UC1, "One"), (UC2, "Two"), (UC3, "Three"), (UC4, "Four")]
    yt = fake_youtube(subs, {UC2: "two_handle", UC3: "other"})
    result = asyncio.run(follows.fetch({"youtube": yt}, [UC1, "https://www.youtube.com/@Two_Handle", "dQw4w9WgXcQ"]))
    assert [e.channel for e in result.youtube] == [UC3, UC4] and result.already == 2
    assert yt.asked == [[UC2, UC3, UC4]]  # only the candidates, and only because a group has a handle


def test_no_handle_in_the_groups_means_no_extra_request():
    yt = fake_youtube([(UC1, "One"), (UC2, "Two")])
    result = asyncio.run(follows.fetch({"youtube": yt}, [UC2, "https://www.youtube.com/channel/" + UC9]))
    assert [e.channel for e in result.youtube] == [UC1] and yt.asked == []


def test_handle_lookup_failing_keeps_the_list():
    yt = fake_youtube([(UC1, "One")], fail=True)
    result = asyncio.run(follows.fetch({"youtube": yt}, ["@someone"]))
    assert [e.channel for e in result.youtube] == [UC1] and result.state["youtube"] == "ok"


def test_twitch_names_are_compared_without_case_and_as_urls(window, monkeypatch):
    w = window
    w.panels[0].rows["twitch"].edit.setText("Alice")  # typed with capitals
    other = w.add_group()
    other.rows["twitch"].edit.setText("https://www.twitch.tv/BoB")
    w.add_group().rows["youtube"].edit.setText("@Zed_Handle")
    w.save_config()
    seen = []

    def look(self):
        seen.append(([r.title for r in self.rows], self.findChildren(QLabel)))
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(FollowsDialog, "exec", look)
    follows_data = Follows(
        twitch=[Entry("twitch", "alice", "ALICE"), Entry("twitch", "bob", "Bob"), Entry("twitch", "carol", "Carol")],
        youtube=[Entry("youtube", "UCz", "Zed")], state={"twitch": "ok", "youtube": "ok"}, already=1)
    w._follows_ready(follows_data)
    titles, labels = seen[0]
    assert titles == ["Carol", "Zed"]  # login and display name differ in case only: the same channel
    assert any("3 channels are already in a group" in lab.text() for lab in labels)  # 2 Twitch here + 1 left out earlier

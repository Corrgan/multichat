# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Settings in ~/.config/multichat/config.json."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from ..platforms import KEYS

# defaults for the alert highlighting (multichat.chat.alerts imports them from here)
DEFAULT_ALERTS = {
    "sub": True, "gift": True, "raid": True, "bits": True, "superchat": True, "member": True,
    "follow": True, "yt_subs": False,  # yt_subs: ask YouTube for new subscribers (costs API quota, off by default)
    "min_bits": 1, "min_gift": 1, "min_raid": 1, "min_superchat": 0,
}

CONF_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "multichat"
CONFIG = CONF_DIR / "config.json"
OVERLAY_PORT = 17564
SIDEBAR_WIDTH = 230


def write_private(path: Path, data: dict) -> None:
    """Writes JSON readable only by the user – via a temporary file, so a crash or a full
    disk while saving never leaves a half-written file behind."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    # O_NOFOLLOW: never write through a symlink left at the temporary name. fchmod: the mode
    # argument only applies when the file is created – a left-over temp file with wider
    # permissions would otherwise become the settings/token file as it is.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
    except (AttributeError, OSError):  # not on this platform/filesystem
        pass
    # errors="ignore" drops only half surrogates (a text field's length limit can cut an emoji in two);
    # they can't be written as UTF-8 and would block every save
    with os.fdopen(fd, "w", encoding="utf-8", errors="ignore") as f:
        background = threading.current_thread() is not threading.main_thread()
        for i, piece in enumerate(json.JSONEncoder(indent=2, ensure_ascii=False).iterencode(data), 1):
            f.write(piece)
            if background and i % 1000 == 0:  # about 1 ms of work
                time.sleep(0.0002)  # lets the window have Python's lock – it would wait 5 ms each time
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class SaveThread:
    """Writes files without the window waiting for the disk: one after the other in the order given,
    and of the states of one file that are waiting only the newest."""

    def __init__(self) -> None:
        self._pool: ThreadPoolExecutor | None = ThreadPoolExecutor(1, thread_name_prefix="save")
        self._jobs: dict = {}  # file → what writes its newest state
        self._lock = threading.Lock()
        self._last: Future | None = None

    def save(self, name: str, job) -> None:
        """job() writes the file; it handles its own errors."""
        if self._pool is None:  # closed: nothing waits any more
            job()
            return
        with self._lock:
            self._jobs[name] = job
        self._last = self._pool.submit(self._run, name)

    def _run(self, name: str) -> None:
        with self._lock:
            job = self._jobs.pop(name, None)
        if job is not None:  # else an earlier turn already wrote this state
            job()

    def wait(self) -> None:
        """Returns when everything given so far is written (or has failed)."""
        if self._last is not None:
            self._last.exception()

    def close(self) -> None:
        self.wait()
        if self._pool is not None:
            self._pool.shutdown()
            self._pool = None


def _backup_broken(reason: str) -> str:
    """Keeps an unreadable config.json as config.json.bad-<time> instead of overwriting it."""
    dest = CONFIG.with_name(f"config.json.bad-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        CONFIG.replace(dest)
    except OSError:
        return f"{CONFIG} is unreadable ({reason})"
    return f"{CONFIG} was unreadable ({reason}) – kept as {dest.name}, starting with defaults"


MAX_HIGHLIGHT_WORDS = 30


def clean_words(words) -> list[str]:
    """Highlight words: strings only, trimmed, no empty ones or duplicates, at most 30 of 40 characters."""
    out: list[str] = []
    for w in words:
        if isinstance(w, str):
            w = w.strip()[:40]
            if w and w.lower() not in (x.lower() for x in out):
                out.append(w)
    return out[:MAX_HIGHLIGHT_WORDS]


def load_config() -> dict:
    """Settings with defaults. Unknown or wrongly typed values are ignored, so a damaged or
    hand-edited file never stops the app; a file that isn't JSON at all is kept as a backup.
    Problems are reported in cfg["_warnings"] (logged once logging is set up)."""
    cfg = {
        "channels": {p: "" for p in KEYS},
        "show": {p: True for p in KEYS},
        "on_top": False,
        "extra_emotes": True,
        "debug_log": False,
        "check_updates": True,
        "language": "auto",
        "chat_font": 14,
        "usercard_docked": False,
        "web_vote": False,  # vote buttons in the poll box with the website login (ui/vote.py)
        # all groups: [{"id", "name", "channels": [{"platform", "channel", "video"}], "side", "quiet", "folder", "open",
        # "watch"}]; "open" groups are the tabs, the others only live in the sidebar
        "groups": clean_groups(None, {}),
        "folders": [],  # [{"id", "name"}] – the sidebar's folders in their order (see organize)
        "sidebar": True,  # View → Group sidebar
        "sidebar_width": SIDEBAR_WIDTH,
        "collapsed_folders": [],  # IDs of the sidebar folders that are closed
        "active_group": 0,
        "side_by_side": False,
        "alerts": dict(DEFAULT_ALERTS),
        "video": {"enabled": True, "low_latency": True, "low_resources": False, "quality": {}, "volume": {}, "audio": None,
                  "sizes": [440, 860]},
        "overlay": {"enabled": False, "port": OVERLAY_PORT},
        # source languages translated automatically (chat/translate.py); None = not chosen yet, the
        # defaults then follow the app language
        "translate_languages": None,
        # own highlight words (View → Highlight words): lines containing one get a colour and count on the tab
        "highlight_words": [],
        "quiet_rate": 15,  # View → Quiet mode …: lines per second that switch it on (per group, chat/quiet.py)
        "chat_log": False,  # View → Save chat log on this computer (chat/chat_log.py)
        "_warnings": [],
    }
    organize(cfg)  # the default group gets its ID and folder
    if not CONFIG.exists():
        return cfg
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")  # noqa: TRY004 – handled with the JSON errors below
    except (OSError, ValueError) as e:
        cfg["_warnings"].append(_backup_broken(str(e)))
        return cfg

    def pick(src, default):
        """src if it has the type of default (bool/int/str/list/dict), else default."""
        if isinstance(default, bool):
            return src if isinstance(src, bool) else default
        if isinstance(default, int):
            return src if isinstance(src, int) and not isinstance(src, bool) else default
        return src if isinstance(src, type(default)) else default

    for p in KEYS:  # migrate the format of the first version
        if isinstance(data.get(p), str):
            cfg["channels"][p] = data[p]
    if data.get("apps"):
        cfg["apps"] = True  # marker: older version kept the developer apps here (see load_config_apps)
    for p in KEYS:
        cfg["channels"][p] = pick((data.get("channels") or {}).get(p) if isinstance(data.get("channels"), dict) else None, cfg["channels"][p])
        cfg["show"][p] = pick((data.get("show") or {}).get(p) if isinstance(data.get("show"), dict) else None, True)
    cfg["groups"] = clean_groups(data.get("groups"), cfg["channels"])
    cfg["folders"] = clean_folders(data.get("folders"))
    cfg["sidebar"] = pick(data.get("sidebar"), True)
    cfg["sidebar_width"] = max(160, min(2000, pick(data.get("sidebar_width"), SIDEBAR_WIDTH)))
    cfg["collapsed_folders"] = [f for f in pick(data.get("collapsed_folders"), [])
                                if isinstance(f, str) and _ID_RE.fullmatch(f)][:500]
    organize(cfg)
    cfg["active_group"] = max(0, min(len(cfg["groups"]) - 1, pick(data.get("active_group"), 0)))
    cfg["side_by_side"] = pick(data.get("side_by_side"), False)
    for key in ("on_top", "extra_emotes", "debug_log", "check_updates", "web_vote", "chat_log"):
        cfg[key] = pick(data.get(key), cfg[key])
    cfg["language"] = pick(data.get("language"), "auto") or "auto"
    cfg["chat_font"] = max(9, min(40, pick(data.get("chat_font"), 14)))
    cfg["usercard_docked"] = pick(data.get("usercard_docked"), False)
    al = data.get("alerts") if isinstance(data.get("alerts"), dict) else {}
    for k, default in DEFAULT_ALERTS.items():
        value = pick(al.get(k), default)
        cfg["alerts"][k] = max(0, min(1_000_000, value)) if k.startswith("min_") else value
    cfg["quiet_rate"] = max(3, min(500, pick(data.get("quiet_rate"), 15)))
    words = data.get("highlight_words")
    if isinstance(words, list):
        cfg["highlight_words"] = clean_words(words)
    langs = data.get("translate_languages")
    if isinstance(langs, list):
        cfg["translate_languages"] = [c for c in langs if isinstance(c, str)][:20]
    ov = data.get("overlay") if isinstance(data.get("overlay"), dict) else {}
    cfg["overlay"]["enabled"] = pick(ov.get("enabled"), False)
    port = pick(ov.get("port"), OVERLAY_PORT)
    cfg["overlay"]["port"] = port if 1024 <= port <= 65535 else OVERLAY_PORT
    vid = data.get("video") if isinstance(data.get("video"), dict) else {}
    v = cfg["video"]
    v["enabled"] = pick(vid.get("enabled"), True)
    v["low_latency"] = pick(vid.get("low_latency"), True)
    v["low_resources"] = pick(vid.get("low_resources"), False)
    # per platform ("twitch") or per channel ("twitch:somechannel")
    v["quality"] = _newest({k: q for k, q in pick(vid.get("quality"), {}).items() if _video_key(k) and isinstance(q, str)})
    v["volume"] = _newest({k: max(0, min(100, n)) for k, n in pick(vid.get("volume"), {}).items()
                           if _video_key(k) and isinstance(n, int) and not isinstance(n, bool)})
    v["audio"] = vid.get("audio") if _video_key(vid.get("audio")) else None
    sizes = vid.get("sizes")
    if isinstance(sizes, list) and len(sizes) == 2 and all(isinstance(n, int) and n >= 0 for n in sizes):
        v["sizes"] = sizes
    return cfg


MAX_PER_PLATFORM = 1  # channels per platform in one group (more channels: more groups)
MAX_CHANNEL_LEN = 200  # YouTube video URLs are the longest entries


MAX_REMEMBERED = 100  # channels whose video quality/volume is kept


def _newest(d: dict) -> dict:
    """The last MAX_REMEMBERED entries (newer ones are written later) – every channel ever
    entered would otherwise stay in the settings file."""
    return dict(list(d.items())[-MAX_REMEMBERED:])


def _video_key(k) -> bool:
    if not isinstance(k, str):
        return False
    platform, _sep, channel = k.partition(":")
    return platform in KEYS and len(channel) <= MAX_CHANNEL_LEN and not any(c.isspace() for c in channel)


def clean_groups(raw, old_channels: dict) -> list[dict]:
    """Validated channel groups. Older settings had one channel per platform – they become
    the first group. There is always at least one group."""
    groups = []
    for g in raw if isinstance(raw, list) else []:
        if not isinstance(g, dict):
            continue
        name = g.get("name") if isinstance(g.get("name"), str) else ""
        channels, count = [], {p: 0 for p in KEYS}
        for c in g.get("channels") if isinstance(g.get("channels"), list) else []:
            if not isinstance(c, dict) or c.get("platform") not in KEYS:
                continue
            value = c.get("channel") if isinstance(c.get("channel"), str) else ""
            value = value.strip()[:MAX_CHANNEL_LEN]
            if count[c["platform"]] >= MAX_PER_PLATFORM:
                continue
            count[c["platform"]] += 1
            channels.append({"platform": c["platform"], "channel": value,
                             "video": c.get("video") if isinstance(c.get("video"), bool) else True})
        side = g.get("side") if isinstance(g.get("side"), bool) else True  # shown side by side
        quiet = g.get("quiet") is True  # quiet mode during raids/spam (off unless chosen for the group)
        group = {"name": name.strip()[:40], "channels": channels, "side": side, "quiet": quiet}  # "" → "Group N" in the UI language
        # sidebar fields only where the file has them (older files don't: see organize)
        for field, kind in (("id", str), ("folder", str), ("open", bool), ("watch", bool)):
            if isinstance(g.get(field), kind):
                group[field] = g[field][:40] if kind is str else g[field]
        groups.append(group)
    if not groups:  # first start or settings from before groups existed
        groups.append({
            "name": "",
            "channels": [{"platform": p, "channel": (old_channels.get(p) or "").strip()[:MAX_CHANNEL_LEN], "video": True}
                         for p in KEYS],
            "side": True,
            "quiet": False,
        })
    return groups


DEFAULT_FOLDER = "default"  # id of the folder that older settings' groups go into (name "": shown in the UI language)
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def clean_folders(raw) -> list[dict]:
    """Validated sidebar folders [{"id", "name"}]; unique IDs, names up to 40 characters."""
    out: list[dict] = []
    for f in raw if isinstance(raw, list) else []:
        if not isinstance(f, dict) or not isinstance(f.get("id"), str) or not _ID_RE.fullmatch(f["id"]):
            continue
        if any(f["id"] == o["id"] for o in out):
            continue
        out.append({"id": f["id"], "name": f["name"].strip()[:40] if isinstance(f.get("name"), str) else ""})
    return out


def organize(cfg: dict) -> None:
    """Brings the groups and folders of cfg into the sidebar model (idempotent) – also the
    migration of settings from before the sidebar: every group gets an ID, goes into the
    default folder and stays open (a tab), as it was. Always at least one folder, and at
    least one open group. Nothing is dropped."""
    folders = clean_folders(cfg.get("folders"))
    if not folders:
        folders = [{"id": DEFAULT_FOLDER, "name": ""}]
    known = {f["id"] for f in folders}
    seen: set[str] = set()
    for g in cfg["groups"]:
        if not isinstance(g.get("id"), str) or not _ID_RE.fullmatch(g["id"]) or g["id"] in seen:
            g["id"] = new_id()
        seen.add(g["id"])
        if g.get("folder") not in known:
            g["folder"] = folders[0]["id"]
        g["open"] = g["open"] if isinstance(g.get("open"), bool) else True
        g["watch"] = g["watch"] if isinstance(g.get("watch"), bool) else False
    if not any(g["open"] for g in cfg["groups"]):
        cfg["groups"][0]["open"] = True
    cfg["folders"] = folders


def save_config(cfg: dict) -> None:
    write_private(CONFIG, {k: v for k, v in cfg.items() if not k.startswith("_")})


def load_config_apps() -> dict:
    """Developer apps from config.json of older versions (now in the secret store)."""
    try:
        return dict(json.loads(CONFIG.read_text()).get("apps") or {})
    except Exception:  # noqa: BLE001
        return {}

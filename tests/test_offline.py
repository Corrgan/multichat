# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline translation: model routing, verified download and safe unpacking, and the real engine
path with a tiny generated model (no network, no downloaded models)."""
import hashlib
import io
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from multichat.chat import offline


def test_catalog_covers_every_offered_language_and_the_app_languages():
    from multichat.chat import translate as tr
    for lang in tr.LANGUAGES:
        if lang != "en":
            assert (lang, "en") in offline.CATALOG, lang
    assert ("ru", "en") in offline.CATALOG  # Cyrillic text under the "Ukrainian" option
    for target in offline.APP_TARGETS.values():
        assert ("en", target) in offline.CATALOG
    for ver, size, sha, tok in offline.CATALOG.values():
        assert size > 1_000_000 and len(sha) == 64 and tok in ("spm", "bpe") and ver[0].isdigit()


def test_route_goes_through_english():
    assert offline.route("zh", "de") == [("zh", "en"), ("en", "de")]
    assert offline.route("zh", "en") == [("zh", "en")]
    assert offline.route("en", "de") == [("en", "de")]
    assert offline.route("ja", "ja") == [("ja", "en")]  # never reached: the app language is not translated
    assert offline.route("de", "zh_CN") == [("de", "en"), ("en", "zh")]


def test_needed_pairs_bring_both_cyrillic_models_for_ukrainian():
    assert offline.needed_pairs(["uk"], "de") == [("uk", "en"), ("en", "de"), ("ru", "en")]
    assert offline.needed_pairs(["en", "zh"], "en") == [("zh", "en")]


@pytest.mark.parametrize("text, source", [
    ("Привіт з Києва", "uk"), ("Що це за гра?", "uk"), ("Привет, как дела?", "ru"),
    ("Это очень круто", "ru"), ("Слава Україні", "uk"), ("Дякую друже", "uk"),
    # Russian without its own letters or listed words used to go to the Ukrainian model
    ("Давай играть", "ru"), ("Здравствуйте", "ru"), ("хороший стрим", "ru"), ("пожалуйста помогите", "ru"),
])
def test_cyrillic_source(text, source):
    assert offline.cyrillic_source(text) == source


def archive(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def fake_pair(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    data = archive({"translate-xx_en-1_0/model/model.bin": b"weights", "translate-xx_en-1_0/model/config.json": b"{}",
                    "translate-xx_en-1_0/sentencepiece.model": b"spm", "translate-xx_en-1_0/README.md": b"skip",
                    "translate-xx_en-1_0/stanza/xx/tokenize.pt": b"skip",
                    "translate-xx_en-1_0/../../evil.txt": b"outside", "/abs.txt": b"outside"})
    monkeypatch.setitem(offline.CATALOG, ("xx", "en"), ("1.0", len(data), hashlib.sha256(data).hexdigest(), "spm"))
    return data, tmp_path


def test_download_verifies_and_unpacks_only_model_files(fake_pair):
    data, root = fake_pair
    seen, progress = [], []
    offline.download(("xx", "en"), progress=lambda d, t: progress.append((d, t)),
                     opener=lambda req, timeout: (seen.append(req.full_url), io.BytesIO(data))[1])
    assert seen == ["https://argos-net.com/v1/translate-xx_en-1_0.argosmodel"]
    assert offline.installed(("xx", "en")) and progress[-1] == (len(data), len(data))
    files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert files == ["multichat/translate/xx_en-1.0/model/config.json", "multichat/translate/xx_en-1.0/model/model.bin",
                     "multichat/translate/xx_en-1.0/sentencepiece.model"]


@pytest.mark.parametrize("body", [b"tampered", b"x" * 10_000_000])
def test_download_rejects_wrong_or_oversized_data(fake_pair, body):
    with pytest.raises(offline.DownloadError):
        offline.download(("xx", "en"), opener=lambda req, timeout: io.BytesIO(body))
    assert not offline.installed(("xx", "en"))
    assert not list((fake_pair[1] / "multichat" / "translate").glob("xx_en*"))


def test_download_can_be_cancelled(fake_pair):
    stop = threading.Event()
    stop.set()
    with pytest.raises(offline.DownloadError):
        offline.download(("xx", "en"), opener=lambda req, timeout: io.BytesIO(fake_pair[0]), cancel=stop)
    assert not offline.installed(("xx", "en"))


def test_cancel_after_the_last_chunk_stops_before_installing(fake_pair):
    stop = threading.Event()
    with pytest.raises(offline.DownloadError):
        offline.download(("xx", "en"), progress=lambda d, t: stop.set(), cancel=stop,
                         opener=lambda req, timeout: io.BytesIO(fake_pair[0]))
    assert not offline.installed(("xx", "en"))


def test_two_downloads_of_one_model_fetch_it_once(fake_pair):
    data, _root = fake_pair
    fetched, errors, gate = [], [], threading.Barrier(2)

    def opener(req, timeout):
        fetched.append(req.full_url)
        return io.BytesIO(data)

    def run():
        gate.wait()
        try:
            offline.download(("xx", "en"), opener=opener)
        except Exception as e:  # noqa: BLE001 – collected for the assert
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not errors and len(fetched) == 1 and offline.installed(("xx", "en"))


def test_download_clears_leftovers_of_earlier_runs(fake_pair):
    data, root = fake_pair
    base = root / "multichat" / "translate"
    stale, fresh, old_ver, other = (base / ".download-old", base / ".download-new", base / "xx_en-0.9",
                                    base / "notes")
    for d in (stale, fresh, old_ver, other):
        d.mkdir(parents=True)
        (d / "model.zip").write_bytes(b"x")
    hour_ago = time.time() - 7200
    os.utime(stale / "model.zip", (hour_ago, hour_ago))
    os.utime(stale, (hour_ago, hour_ago))
    offline.download(("xx", "en"), opener=lambda req, timeout: io.BytesIO(data))
    assert not stale.exists() and not old_ver.exists()  # a killed download, an older catalog version
    assert fresh.exists() and other.exists()  # possibly a second instance's download; not ours
    assert offline.installed(("xx", "en"))


def test_bpe_round_trip(tmp_path):
    codes = tmp_path / "bpe.model"
    codes.write_text("#version: 0.2\nh e\nhe l\nl o</w>\nhel lo</w>\n", encoding="utf-8")
    bpe = offline.BPE(codes)
    assert bpe.encode("hello, xy") == ["hello", ",", "x@@", "y"]
    assert offline.BPE.decode(["it", "&apos;", "s", "x@@", "y", "!"]) == "it's xy!"


def test_translator_chains_models_and_needs_them_installed(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, path, tokenizer):
            self.pair = tuple(path.name.split("-")[0].split("_"))

        def translate(self, texts):
            calls.append((self.pair, texts))
            return [f"{self.pair[1]}:{t}" for t in texts]

    monkeypatch.setattr(offline, "_Model", Fake)
    monkeypatch.setattr(offline, "installed", lambda pair: True)
    t = offline.Translator()
    assert t.translate(["你好" * 400], "zh", "de") == ["de:en:" + ("你好" * 400)[:offline.MAX_CHARS]]
    assert [p for p, _t in calls] == [("zh", "en"), ("en", "de")]
    monkeypatch.setattr(offline, "installed", lambda pair: pair != ("en", "de"))
    with pytest.raises(offline.DownloadError):
        t.translate(["hi"], "zh", "de")


def test_translator_keeps_only_the_recently_used_models(monkeypatch):
    loaded = []

    class Fake:
        def __init__(self, path, tokenizer):
            loaded.append(path.name.split("-")[0])

        def translate(self, texts):
            return texts

    monkeypatch.setattr(offline, "_Model", Fake)
    monkeypatch.setattr(offline, "installed", lambda pair: True)
    monkeypatch.setattr(offline, "MAX_MODELS", 2)
    t = offline.Translator()
    for source in ("zh", "ja", "zh", "ko", "zh", "ja"):
        t.translate(["x"], source, "en")
    assert loaded == ["zh_en", "ja_en", "ko_en", "ja_en"]  # ja was the least recently used when ko came
    assert list(t._models) == [("zh", "en"), ("ja", "en")]


engine = pytest.mark.skipif(not offline.engine_available(), reason="ctranslate2/sentencepiece not installed")


@engine
def test_probe_translates_through_the_real_engine():
    assert isinstance(offline.probe(), str)


@engine
def test_bpe_model_through_the_real_engine(tmp_path):
    import numpy as np
    from ctranslate2 import specs
    (tmp_path / "bpe.model").write_text("#version: 0.2\nh e\nhe l\nl o</w>\nhel lo</w>\n", encoding="utf-8")
    offline._tiny_model(tmp_path / "model", ["<unk>", "<s>", "</s>", "hello", ",", "x@@", "y", "!"], np, specs)
    out = offline._Model(tmp_path, "bpe").translate(["hello, xy", "hello"])
    assert len(out) == 2 and all(isinstance(t, str) for t in out)


@engine
@pytest.mark.skipif(sys.platform != "linux", reason="looks into /proc")
def test_window_is_not_stopped_while_the_engine_is_loaded_in_a_thread():
    """In a process of its own, where it isn't loaded yet: the native library must be there before the
    import asks for it, because the import keeps Python's lock."""
    code = """
import sys
from multichat.chat import offline
maps = lambda: open("/proc/self/maps").read()
assert "libctranslate2" not in maps() and "ctranslate2" not in sys.modules
offline._load_library()
print("loaded" if "libctranslate2" in maps() and "ctranslate2" not in sys.modules else "missing")
assert offline.engine_available()
offline.probe()
print("works")
"""
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False,
                         cwd=Path(__file__).resolve().parents[1])
    assert res.stdout.split() == ["loaded", "works"], res.stderr[-2000:]

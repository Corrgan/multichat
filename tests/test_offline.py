# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline translation: model routing, verified download and safe unpacking (no network, no real models)."""
import hashlib
import io
import threading
import zipfile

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
    ("Это очень круто", "ru"), ("Слава", "uk"),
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


def test_bpe_round_trip(tmp_path):
    codes = tmp_path / "bpe.model"
    codes.write_text("#version: 0.2\nh e\nhe l\nl o</w>\nhel lo</w>\n", encoding="utf-8")
    bpe = offline.BPE(codes)
    assert bpe.encode("hello, xy") == ["hello", ",", "x@@", "y"]
    assert offline.BPE.decode(["it", "&apos;", "s", "x@@", "y", "!"]) == "it's xy!"


def test_translator_chains_models_and_needs_them_installed(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, pair):
            self.pair = pair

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

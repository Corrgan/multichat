# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Offline chat translation without a DeepL key: OPUS-MT models (Argos Translate packages, CC-BY 4.0)
run with CTranslate2 on the CPU.

Models are downloaded on demand – when a language is ticked in View → Translation – into
$XDG_DATA_HOME/multichat/translate, each checked against the SHA-256 pinned in CATALOG and
unpacked without trusting paths from the archive. Everything goes through English: a source
model x→en, then en→app language (none when the app is English).

Cyrillic text falls under the "Ukrainian" option; the source model is chosen per message by its
letters and common words, because viewers switch between languages."""
from __future__ import annotations

import ctypes
import hashlib
import html
import importlib.util
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections import OrderedDict
from pathlib import Path

log = logging.getLogger("multichat")

URL = "https://argos-net.com/v1/translate-{src}_{tgt}-{ver}.argosmodel"
# (source, target): (package version, size in bytes, SHA-256, tokenizer) – argospm index, checked 2026-12-01
CATALOG: dict[tuple[str, str], tuple[str, int, str, str]] = {
    ("ar", "en"): ("1.0", 81869670, "bc98cd4e27ca1cebfae9b7086b2ebc635e4dbed45e7cb5f0891cb7d22feacfad", "spm"),
    ("az", "en"): ("1.5", 120826770, "6d5c5d44d268433aaa33b75ac0e50b857bb20350652dcf5b5dbbe10e07990981", "spm"),
    ("bn", "en"): ("1.9", 70704005, "1fdc080e676a930bae436b82bf856077191b1497c086d3d3d15cf63a7ad476fe", "spm"),
    ("ca", "en"): ("1.7", 75431251, "d1fd06e9f3d919440b05470b3268b8c9077f15519f2a375e19d78825020c8771", "spm"),
    ("cs", "en"): ("1.9.6", 71354355, "f1683b1ac5e826c7e3db2b0ea5d73191cdd695d6523b112363d8a769203dcb62", "bpe"),
    ("da", "en"): ("1.9", 69084740, "cf0e4ddc78a6cc4c9093fcd8b5f22285fc5d0a8fe8650940cdc913da6295c585", "bpe"),
    ("de", "en"): ("1.3", 150512831, "becc2b0011f8249fcb89be9ecb75ba0d876b1fab93c28ee6ff0420936897d637", "spm"),
    ("el", "en"): ("1.9", 72161252, "51fa664c561a25d48150ab1d334e2f43e43c082c37bc82222b7c98804614563c", "spm"),
    ("en", "de"): ("1.3", 150508297, "6cd847f0c06c9c66013e6b0932e07fd54a6d90894659c02bf6c5247b72fb25b1", "spm"),
    ("en", "es"): ("1.0", 87503191, "d698d0ef87ad70d5d184b7fa6965905bf4368f09a2bb9ffb165a79bac96af0c4", "spm"),
    ("en", "fr"): ("1.9", 65472327, "3a65ed83364f4e7b06e30f9dd823db1934899ed3ce839e63f46dc7b09dc797b4", "spm"),
    ("en", "ja"): ("1.1", 120470284, "16300cc4eaa85320520cabcf433b63d01be40ef6966251de72043a083408f716", "spm"),
    ("en", "zh"): ("1.9", 70743021, "433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab", "spm"),
    ("eo", "en"): ("1.5", 119504066, "56cd5977acfc7626bc99f2d1d60c5016f5102d6118403fa2f87933778a188b5d", "spm"),
    ("es", "en"): ("1.9", 285208831, "c54df2b62fceaf54a3ce5d97db6bf56efd7940063329f6778f4212d2acb370d4", "bpe"),
    ("et", "en"): ("1.9", 156230482, "385c288fa814f60734a0668672f205b71e1e81c5a5d4862b96a41dba649618f0", "spm"),
    ("eu", "en"): ("1.9", 75734576, "8660002a61a6fb23c67f4b454bf615ecc95557acdf93086b20b785734b374271", "spm"),
    ("fa", "en"): ("1.5", 118419119, "ee79b584708fefff1cf61181fcb89b9c207b3bfeb2287c5610c3399dd034074c", "spm"),
    ("fi", "en"): ("1.9", 69019776, "7be1ad3a02c160ac1a2a33697b59a20ae49cbfe92f4cb34fd6185841a7bd00fe", "bpe"),
    ("fr", "en"): ("1.9", 66585033, "3b3052fee6bb1e8e8e632a26a723eb2a2c7710dfe73ba61ffd9b83e85d4f14c1", "spm"),
    ("ga", "en"): ("1.1", 95546270, "1c38c173a9e885fc4bd1fc9c683a2d213eba810b77dad46c3152f640fab7a7ee", "spm"),
    ("gl", "en"): ("1.9", 75843745, "2bf8e715366e906260ba1ef77f1f935555e0dcc40f013add9a8801767f1aa34e", "spm"),
    ("he", "en"): ("1.5", 115704948, "ff8ac0ce734a82f8508ff39eaa90c110f66a2df3a93f03cf6ca72c4a60093470", "spm"),
    ("hi", "en"): ("1.1", 102381771, "f99eadf297073c0f5a320df5d634ebb73e9ab0b819404edf7bd0a0daf6b1ce43", "spm"),
    ("hu", "en"): ("1.9", 71809926, "aa47290c64ba26a59dff60da464a4eb4466841241594b4dd023ab597b9f6faba", "bpe"),
    ("id", "en"): ("1.9", 68650073, "b494f6109dd7ceae32cb44cc721a14039abce938dc773a70087e73301ef4fed4", "bpe"),
    ("it", "en"): ("1.0", 87190224, "d2dd23b8b702f612b8127f07c7a0391f5f2a8b93344e6ddc9dd93c81824e85cb", "spm"),
    ("ja", "en"): ("1.1", 117155716, "623e3477959a815eb0a5ef53e09079ae8f1f9d3bbcd230473baf28c03fb83335", "spm"),
    ("ko", "en"): ("1.1", 118852077, "6da8f3db6ca40f42b1875570a1c06856f6e17c7ef62845d85de217ba548c1471", "spm"),
    ("lt", "en"): ("1.9", 71408160, "8ae06df7e47a344c9e58edfd92156333d7e4e69ede9adb7a77c17bcfa498dac7", "bpe"),
    ("lv", "en"): ("1.9", 71393221, "a61c1b467ce51f5449496fc6a4e01fba098a1a3b1f1dafcafb12a512a3aef485", "spm"),
    ("ms", "en"): ("1.9", 68979493, "4582268f79c733749a58566f5d796cf7749000633fddf406b3c23e808ebcb3b0", "spm"),
    ("nb", "en"): ("1.9", 67407741, "ee2e3b3541abecb51566b095d3409d97c61b920c9e37956d211fb8b9e9e7d027", "spm"),
    ("nl", "en"): ("1.8", 69944805, "f49ac90c5812e0cb86a2858f4cfa61accec8709612728e6f805f0771c9a91e0e", "spm"),
    ("pl", "en"): ("1.9", 71696499, "07eda9edbd6ae5121df7c1d7bd847030423269b8c5056f1c222495c4a81e1721", "spm"),
    ("pt", "en"): ("1.9", 69447231, "ae76df6f650895c16f2b582065014fab496755ca846ecb19fae81d51f332a38e", "spm"),
    ("ro", "en"): ("1.9", 70545301, "21dba44a9a2455d385264ff103e9eaa5bfc6c0b83eef69e6d1df4c497bcd00af", "bpe"),
    ("ru", "en"): ("1.9", 156239112, "e9ba8bf722d10a4a4c39f74289d5938fd47eac08dbe4ed0afd22d89445a5c3ac", "spm"),
    ("sk", "en"): ("1.9", 71441991, "864f50eec15c0bb2978130cec3457d16ae5645a2737d58a3c290dcb63aa0eae5", "spm"),
    ("sl", "en"): ("1.9", 71989365, "dc7d0b60329aaa941067bb14068f977e4cf10b86c336a36bb6b14e912d49371d", "spm"),
    ("sq", "en"): ("1.9", 70457340, "3cdafddb8067bc056d7495639830d1551d2c2a892d27531a8aac789cd0b15884", "spm"),
    ("sv", "en"): ("1.5", 94928329, "b4afa5e9ad1834e80bf3f87c74f497bab118d358dbf174320d3e5acdfcdae2f8", "spm"),
    ("sw", "en"): ("1.11", 75702951, "2db0e60b4af88a60a540469190c2fd549d9d007389e93259f74c27817c3b5448", "spm"),
    ("th", "en"): ("1.9", 71737116, "b6642c07389b156f568aa08c64140243bc1b1926f82df2559a2eae08316f84ce", "spm"),
    ("tl", "en"): ("1.9", 71472754, "fa5638666100e86aaba09095b990ad5ab1209f6636efe00924aa14e06458dc7c", "spm"),
    ("tr", "en"): ("1.5", 120561223, "15217905586561fac843efb5730aabff9a1534d5a9aa3f6ebcc0f9641394ac2d", "spm"),
    ("uk", "en"): ("1.9", 76077099, "374fd797fd403875c241d018398c77f239b092c6ba5ed7488320838fa1532850", "bpe"),
    ("ur", "en"): ("1.9", 69679858, "0d722bb7c4686a58ad1361202b192294cb939518d6f851741e68b36bb2e56d73", "spm"),
    ("vi", "en"): ("1.9", 65895840, "ebd51b7189b13eccb9238a5777de1d343008c4c05284a8b89610242364433953", "spm"),
    ("zh", "en"): ("1.9", 74481402, "62e7af5a3a48b530e47b7b3e5c78c2de79073ecd815750d2bf3ab35b4a67da2d", "spm"),
}
APP_TARGETS = {"de": "de", "es": "es", "fr": "fr", "ja": "ja", "zh_CN": "zh"}  # app language -> model target
MAX_CHARS = 500  # longer messages are cut before translating (chat lines; keeps the CPU time bounded)
MAX_MODELS = 4  # models kept loaded (each a few hundred MB of RAM); the least recently used goes first

_UK_LETTERS = re.compile("[іїєґІЇЄҐ]")
_RU_LETTERS = re.compile("[ыэъёЫЭЪЁ]")
_UK_WORDS = set("що це як дуже чому де коли хто тебе мені вже треба його її або але дякую привіт будь".split())  # noqa: SIM905 – a plain word list reads better
_RU_WORDS = set("что это как очень почему где когда кто тебя мне уже надо его её или но спасибо привет".split())  # noqa: SIM905 – a plain word list reads better


def models_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "multichat" / "translate"


def _load_library() -> None:
    """Loads CTranslate2's native library (0.15 s) without Python's lock. The import holds the lock
    meanwhile, so the window would stand still even with the import in another thread; now the import
    finds the library loaded. Where this doesn't work, the import does it all."""
    if os.name != "posix" or "ctranslate2" in sys.modules:
        return
    try:
        spec = importlib.util.find_spec("ctranslate2")
        dlopen = ctypes.CDLL(None).dlopen  # as a foreign function: ctypes.CDLL(path) keeps the lock
        dlopen.argtypes, dlopen.restype = [ctypes.c_char_p, ctypes.c_int], ctypes.c_void_p
        for lib in Path(spec.origin).parent.glob("_ext*.so") if spec and spec.origin else ():
            dlopen(os.fsencode(lib), os.RTLD_NOW)
    except (AttributeError, OSError, ValueError) as e:
        log.debug("CTranslate2's library is loaded by its import: %s", e)


def engine_available() -> bool:
    _load_library()
    try:
        import ctranslate2  # noqa: F401
        import sentencepiece  # noqa: F401
    except ImportError:
        return False
    return True


def cyrillic_source(text: str) -> str:
    """Model source code for Cyrillic chat text (all of it is offered as "Ukrainian")."""
    if _UK_LETTERS.search(text):
        return "uk"
    if _RU_LETTERS.search(text):
        return "ru"
    # Ukrainian text almost always has one of its own letters; without them the line is far
    # more likely Russian, unless typical Ukrainian words say otherwise
    words = set(re.findall(r"\w+", text.lower()))
    return "uk" if len(words & _UK_WORDS) > len(words & _RU_WORDS) else "ru"


def route(source: str, app_lang: str) -> list[tuple[str, str]]:
    """Model pairs to translate from source into the app language, via English."""
    target = APP_TARGETS.get(app_lang, "en")
    pairs = []
    if source != "en":
        pairs.append((source, "en"))
    if target != "en" and source != target:
        pairs.append(("en", target))
    return pairs


def needed_pairs(languages, app_lang: str) -> list[tuple[str, str]]:
    """All models the enabled languages need (Ukrainian brings the second Cyrillic model along)."""
    out: list[tuple[str, str]] = []
    for lang in languages:
        for src in (("uk", "ru") if lang == "uk" else (lang,)):
            for pair in route(src, app_lang):
                if pair in CATALOG and pair not in out:
                    out.append(pair)
    return out


def _model_path(pair) -> Path:
    ver = CATALOG[pair][0]
    return models_dir() / f"{pair[0]}_{pair[1]}-{ver}"


def installed(pair) -> bool:
    return pair in CATALOG and (_model_path(pair) / "model" / "model.bin").is_file()


def missing(languages, app_lang: str) -> list[tuple[str, str]]:
    return [p for p in needed_pairs(languages, app_lang) if not installed(p)]


def download_size(pairs) -> int:
    return sum(CATALOG[p][1] for p in pairs)


class DownloadError(Exception):
    pass


_download_lock = threading.Lock()  # one download at a time (also across dialogs opened again)
_MODEL_DIR = re.compile(r"[a-z]{2,3}_[a-z]{2,3}-[\d.]+")


def _cleanup(base: Path) -> None:
    """Remove what earlier runs left behind: unfinished downloads (the app was closed or killed
    during one) and models of older catalog versions. Call with _download_lock held."""
    current = {_model_path(p).name for p in CATALOG}
    now = time.time()
    for d in base.iterdir():
        if not d.is_dir() or d.is_symlink():
            continue
        if d.name.startswith(".download-"):
            # untouched for an hour: not a download of a second instance (MULTICHAT_ALLOW_MULTIPLE)
            leftover = now - max([d.stat().st_mtime] + [f.stat().st_mtime for f in d.iterdir()]) > 3600
        else:
            leftover = bool(_MODEL_DIR.fullmatch(d.name)) and d.name not in current
        if leftover:
            shutil.rmtree(d, ignore_errors=True)


_KEEP = re.compile(r"(model/[\w.-]+|sentencepiece\.model|bpe\.model|metadata\.json)")


def _unpack(archive: Path, dest: Path) -> None:
    """Extract only the files the engine needs; names come from the archive, so they are matched, not trusted."""
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split("/", 1)
            if len(parts) != 2 or not _KEEP.fullmatch(parts[1]):
                continue
            target = dest / parts[1]
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def download(pair, progress=None, opener=None, cancel: threading.Event | None = None) -> None:
    """Fetch, verify and install one model (blocking; call it from a worker thread).
    progress(done_bytes, total_bytes) is called from this thread."""
    with _download_lock:
        if installed(pair):
            return  # another download got it meanwhile
        base = models_dir()
        base.mkdir(parents=True, exist_ok=True)
        _cleanup(base)
        _download(pair, base, progress, opener, cancel)


def _download(pair, base: Path, progress, opener, cancel: threading.Event | None) -> None:
    ver, size, sha, _tok = CATALOG[pair]
    url = URL.format(src=pair[0], tgt=pair[1], ver=ver.replace(".", "_"))

    def check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise DownloadError("cancelled")

    with tempfile.TemporaryDirectory(dir=base, prefix=".download-") as tmp:
        archive = Path(tmp) / "model.zip"
        digest, done = hashlib.sha256(), 0
        request = urllib.request.Request(url, headers={"User-Agent": "MultiChat"})
        with (opener or urllib.request.urlopen)(request, timeout=60) as r, open(archive, "wb") as out:
            while chunk := r.read(1 << 16):  # small reads: a cancel takes effect quickly
                check_cancel()
                done += len(chunk)
                if done > size:
                    raise DownloadError("larger than expected")
                digest.update(chunk)
                out.write(chunk)
                if progress:
                    progress(done, size)
        if digest.hexdigest() != sha:
            raise DownloadError("checksum mismatch")
        check_cancel()
        unpacked = Path(tmp) / "unpacked"
        _unpack(archive, unpacked)
        if not (unpacked / "model" / "model.bin").is_file():
            raise DownloadError("model files missing in the archive")
        final = _model_path(pair)
        if final.exists():
            shutil.rmtree(final)
        unpacked.rename(final)


_CJK = "\u3000-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef"
_NAME = rf"[^\W{_CJK}]"  # a name stops where Japanese or Chinese text follows without a space
# links and "@names": the models would take them apart, so they never see them
_KEEP_AS_IS = re.compile(rf"((?:https?://|www\.)[^\s{_CJK}]+|\b[\w-]+(?:\.[\w-]+)+/[^\s{_CJK}]*"
                         rf"|(?<!\w)@(?:{_NAME}(?:(?:{_NAME}|[.\-])*{_NAME})?|\w+))")


class BPE:
    """subword-nmt codes (version 0.2, "</w>" marks a word end); "@@ " joins pieces again."""

    TOKENS = re.compile(r"\w+|[^\w\s]")

    def __init__(self, path: Path) -> None:
        lines = path.read_text(encoding="utf-8").splitlines()
        if lines and lines[0].startswith("#version"):
            lines = lines[1:]
        self.ranks: dict[tuple[str, str], int] = {}
        for i, line in enumerate(lines):
            a, _, b = line.partition(" ")
            if b and (a, b) not in self.ranks:
                self.ranks[(a, b)] = i
        self.cache: dict[str, list[str]] = {}

    def word(self, w: str) -> list[str]:
        if w in self.cache:
            return self.cache[w]
        parts = list(w[:-1]) + [w[-1] + "</w>"]
        while len(parts) > 1:
            rank, i = min((self.ranks.get((parts[i], parts[i + 1]), 1 << 30), i) for i in range(len(parts) - 1))
            if rank == 1 << 30:
                break
            parts[i:i + 2] = [parts[i] + parts[i + 1]]
        parts[-1] = parts[-1].removesuffix("</w>")
        parts = [p for p in parts if p]
        out = [p + "@@" for p in parts[:-1]] + parts[-1:]
        if len(self.cache) < 50000:
            self.cache[w] = out
        return out

    def encode(self, text: str) -> list[str]:
        return [p for w in self.TOKENS.findall(text) for p in self.word(w)]

    @staticmethod
    def decode(tokens: list[str]) -> str:
        s = " ".join(tokens).replace("@@ ", "")
        s = html.unescape(s)  # Moses-escaped output (&apos; &quot; &amp;)
        s = re.sub(r"(\w) ' (\w)", r"\1'\2", s)  # "it ' s" → "it's"
        s = re.sub(r"\s+([.,!?;:%)\]}»”])", r"\1", s)
        return re.sub(r"([(\[{«“])\s+", r"\1", s).strip()


class _Model:
    def __init__(self, path: Path, tokenizer: str) -> None:
        import ctranslate2
        self.translator = ctranslate2.Translator(str(path / "model"), device="cpu", inter_threads=1,
                                                 intra_threads=max(1, min(4, (os.cpu_count() or 2) // 2)))
        if tokenizer == "bpe":
            bpe = BPE(path / "bpe.model")
            self.encode, self.decode = bpe.encode, BPE.decode
        else:
            import sentencepiece
            sp = sentencepiece.SentencePieceProcessor(model_file=str(path / "sentencepiece.model"))
            self.encode = lambda t: sp.encode(t, out_type=str)
            self.decode = lambda toks: sp.decode(toks).replace("▁", " ").strip()

    def translate(self, texts: list[str]) -> list[str]:
        results = self.translator.translate_batch([self.encode(t) for t in texts], beam_size=2,
                                                  max_decoding_length=256)
        return [self.decode(r.hypotheses[0]) for r in results]


class Translator:
    """Loaded models (lazily; the MAX_MODELS most recently used stay loaded). Thread-safe;
    meant for a worker thread."""

    def __init__(self) -> None:
        self._models: OrderedDict[tuple[str, str], _Model] = OrderedDict()
        self._lock = threading.Lock()

    def _model(self, pair) -> _Model:
        with self._lock:
            if pair in self._models:
                self._models.move_to_end(pair)
            else:
                self._models[pair] = _Model(_model_path(pair), CATALOG[pair][3])
                while len(self._models) > MAX_MODELS:
                    self._models.popitem(last=False)  # freed once no running translation uses it
            return self._models[pair]

    def translate(self, texts: list[str], source: str, app_lang: str) -> list[str]:
        """Translate texts of one source language into the app language. Raises if a model is missing."""
        # text between links and names; odd entries of each split are those, kept as they are
        split = [_KEEP_AS_IS.split(t[:MAX_CHARS]) for t in texts]
        todo = [(parts, i) for parts in split for i in range(0, len(parts), 2) if re.search(r"[^\W\d_]", parts[i])]
        out = [parts[i].strip() for parts, i in todo]
        for pair in route(source, app_lang):
            if not installed(pair):
                raise DownloadError(f"model {pair[0]}→{pair[1]} not installed")
            if out:
                out = self._model(pair).translate(out)
        for (parts, i), text in zip(todo, out):
            old = parts[i]  # keep the spaces around the links and names
            parts[i] = old[:len(old) - len(old.lstrip())] + text + old[len(old.rstrip()):]
        return ["".join(parts) for parts in split]


def probe() -> str:
    """Build a tiny random model (a few KB) and translate with it through the real engine path
    (CTranslate2 + SentencePiece + this module's _Model). For --selftest and the tests: catches a
    bundle that imports the engine but cannot translate. Returns the (meaningless) output."""
    import io

    import numpy as np
    import sentencepiece
    from ctranslate2 import specs

    with tempfile.TemporaryDirectory(prefix="multichat-probe-") as tmp:
        path = Path(tmp)
        buf = io.BytesIO()
        sentencepiece.SentencePieceTrainer.train(
            sentence_iterator=iter(["hallo welt wie geht es", "привет мир как дела", "hello world"] * 5),
            model_writer=buf, vocab_size=30, model_type="char", minloglevel=2,
            normalization_rule_name="identity")  # the built-in rules need data files only the trainer reads
        (path / "sentencepiece.model").write_bytes(buf.getvalue())
        sp = sentencepiece.SentencePieceProcessor(model_proto=buf.getvalue())
        _tiny_model(path / "model", [sp.id_to_piece(i) for i in range(sp.get_piece_size())], np, specs)
        out = _Model(path, "spm").translate(["hallo welt"])
    if len(out) != 1 or not isinstance(out[0], str):
        raise RuntimeError(f"unexpected probe output {out!r}")
    return out[0]


def _tiny_model(path: Path, vocab: list[str], np, specs) -> None:
    """A one-layer Transformer with random weights over vocab, saved in CTranslate2's format."""
    d, ff, n = 8, 16, len(vocab)
    spec = specs.TransformerSpec.from_config(num_layers=1, num_heads=1)
    rng = np.random.default_rng(0)

    def shape(name: str) -> tuple:
        if name.endswith(("gamma", "beta")):
            return (d,)
        if "embeddings" in name or "projection" in name:
            return (n, d)
        if "ffn/linear_0" in name:
            return (ff, d)
        if "ffn/linear_1" in name:
            return (d, ff)
        if "self_attention/linear_0" in name:
            return (3 * d, d)  # query, key and value in one
        if "/attention/linear_1" in name:
            return (2 * d, d)  # key and value of the encoder output
        return (d, d)

    for name, value in spec.variables().items():
        if value is not None:
            continue
        obj, parts = spec, name.split("/")
        for part in parts[:-1]:
            if hasattr(obj, part):
                obj = getattr(obj, part)
            else:  # "layer_0" -> layer[0]
                attr, index = part.rsplit("_", 1)
                obj = getattr(obj, attr)[int(index)]
        if name.endswith("gamma"):
            array = np.ones(shape(name), np.float32)
        elif name.endswith("beta"):
            array = np.zeros(shape(name), np.float32)
        else:
            array = (rng.standard_normal(shape(name)) * 0.1).astype(np.float32)
        setattr(obj, parts[-1], array)
    spec.register_source_vocabulary(vocab)
    spec.register_target_vocabulary(vocab)
    spec.validate()
    spec.optimize(quantization=None)
    path.mkdir(parents=True)
    spec.save(str(path))

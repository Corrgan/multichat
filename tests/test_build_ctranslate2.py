# SPDX-License-Identifier: GPL-3.0-or-later
"""packaging/build-ctranslate2.py: the checks that keep MKL/OpenMP and foreign run paths out of the
bundled CTranslate2, and the license texts it adds to the wheel (no compiler, no network)."""
import base64
import csv
import hashlib
import importlib.util
import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def build():
    spec = importlib.util.spec_from_file_location("build_ctranslate2", ROOT / "packaging/build-ctranslate2.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_patch_setup_keeps_only_origin_and_ships_the_library(build, tmp_path):
    setup = tmp_path / "setup.py"
    setup.write_text("import os\n" + build.RPATH_LINES + build.PACKAGE_DATA + "setup()\n", encoding="utf-8")
    build.patch_setup(setup)
    text = setup.read_text(encoding="utf-8")
    assert "/usr/local/lib" not in text and "library_rpaths" not in text
    assert '-Wl,-rpath,$ORIGIN' in text and '"ctranslate2": ["libctranslate2.so.*"]' in text


def test_patch_setup_refuses_an_unexpected_setup_py(build, tmp_path):
    setup = tmp_path / "setup.py"
    setup.write_text("setup()\n" + build.PACKAGE_DATA, encoding="utf-8")  # run path lines changed upstream
    with pytest.raises(ValueError, match="review the source update"):
        build.patch_setup(setup)


@pytest.fixture
def extracted(tmp_path):
    pkg = tmp_path / "ctranslate2"
    pkg.mkdir()
    (pkg / "_ext.cpython-312-x86_64-linux-gnu.so").write_bytes(b"ext")
    (pkg / "libctranslate2.so.4").write_bytes(b"lib")
    return tmp_path


def fake_elf(build, monkeypatch, ext=None, lib=None, symbols=""):
    info = {"_ext": ext or (["libc.so.6", "libctranslate2.so.4"], ["$ORIGIN"], ""),
            "libctranslate2": lib or (["libc.so.6", "libstdc++.so.6"], [], "libctranslate2.so.4")}
    monkeypatch.setattr(build, "elf_info", lambda path: info[path.name.split(".")[0]])
    monkeypatch.setattr(build.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=symbols, stderr=""))


def test_check_extension_accepts_the_bundled_library_via_origin(build, monkeypatch, extracted):
    fake_elf(build, monkeypatch)
    evidence = build.check_extension(extracted)
    assert set(evidence) == {"_ext.cpython-312-x86_64-linux-gnu.so", "libctranslate2.so.4"}
    assert evidence["libctranslate2.so.4"]["sha256"] == hashlib.sha256(b"lib").hexdigest()


@pytest.mark.parametrize("ext, lib, symbols", [
    ((["libctranslate2.so.4"], ["$ORIGIN", "/usr/local/lib"], ""), None, ""),  # upstream's extra run path
    (None, (["libgomp.so.1"], [], "libctranslate2.so.4"), ""),  # OpenMP runtime
    (None, (["libmkl_rt.so.2"], [], "libctranslate2.so.4"), ""),  # Intel MKL
    (None, None, "U mkl_malloc\n"),  # MKL linked in statically
    ((["libctranslate2.so.3"], ["$ORIGIN"], ""), None, ""),  # a library that is not the bundled one
])
def test_check_extension_rejects_mkl_openmp_and_foreign_paths(build, monkeypatch, extracted, ext, lib, symbols):
    fake_elf(build, monkeypatch, ext, lib, symbols)
    with pytest.raises(ValueError):
        build.check_extension(extracted)


def test_add_licenses_adds_texts_and_a_valid_record(build, tmp_path):
    root = tmp_path / "CTranslate2"
    root.mkdir()
    (root / "LICENSE").write_text("MIT ctranslate2")
    for name, place in build.PLACES.items():
        (root / place).mkdir(parents=True, exist_ok=True)
        (root / place / "LICENSE").write_text(f"license {name}")
    wheel = tmp_path / "ctranslate2-4.9.1-cp312-cp312-linux_x86_64.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("ctranslate2/__init__.py", "")
        z.writestr("ctranslate2-4.9.1.dist-info/METADATA", "Name: ctranslate2\n")
        z.writestr("ctranslate2-4.9.1.dist-info/RECORD", "")
    build.add_licenses(wheel, root, [{"name": "ctranslate2"}], {"_ext.so": {}})

    with zipfile.ZipFile(wheel) as z:
        files = {n: z.read(n) for n in z.namelist()}
    lic = "ctranslate2-4.9.1.dist-info/licenses/multichat-native/"
    assert {n[len(lic):] for n in files if n.startswith(lic)} == {
        "ctranslate2/LICENSE", "cpu_features/LICENSE", "spdlog/LICENSE", "ruy/LICENSE", "cpuinfo/LICENSE"}
    assert files[lic + "ruy/LICENSE"] == b"license ruy"  # its own, not cpuinfo's inside its tree
    record = list(csv.reader(io.StringIO(files["ctranslate2-4.9.1.dist-info/RECORD"].decode())))
    listed = {row[0]: row[1] for row in record}
    assert set(listed) == set(files)
    for name, hashed in listed.items():
        if name.endswith("RECORD"):
            continue
        expected = base64.urlsafe_b64encode(hashlib.sha256(files[name]).digest()).decode().rstrip("=")
        assert hashed == "sha256=" + expected, name
    build_info = json.loads(files["ctranslate2-4.9.1.dist-info/multichat-native-build.json"])
    assert "-DWITH_MKL=OFF" in build_info["cmake"]


def test_add_licenses_fails_without_a_license_text(build, tmp_path):
    root = tmp_path / "CTranslate2"
    (root / "third_party/spdlog").mkdir(parents=True)
    (root / "LICENSE").write_text("MIT")
    wheel = tmp_path / "w.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("ctranslate2-4.9.1.dist-info/METADATA", "")
    with pytest.raises(ValueError, match="No license text"):
        build.add_licenses(wheel, root, [], {})

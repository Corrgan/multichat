#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a CTranslate2 wheel without Intel MKL, from hash-pinned sources (offline chat translation).

The PyPI wheels link Intel MKL statically – a proprietary library that cannot ship inside
MultiChat's GPL bundle. This build uses the Ruy backend (Apache-2.0) instead, no OpenMP
runtime. Like the official wheels, libctranslate2.so (with Ruy, cpuinfo, cpu_features and
spdlog built in statically) ships next to the Python extension, which finds it through
$ORIGIN; the run paths upstream's setup.py adds (/usr/local/lib …) are replaced by that. Both
files are checked for MKL/OpenMP and for foreign library paths.

Sources: ctranslate2-sources.json (CTranslate2, the submodules it needs, pybind11). The caller
supplies cmake, a C++17 compiler, binutils, Python headers, setuptools and wheel.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_secure_lxml", HERE / "build-secure-lxml.py")
_lxml = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_lxml)
digest, source_archive, unpack, run = _lxml.digest, _lxml.source_archive, _lxml.unpack, _lxml.run

NAMES = {"ctranslate2", "cpu_features", "ruy", "cpuinfo", "spdlog", "pybind11", "sentencepiece"}
# license texts of the installed sentencepiece wheel (PyPI ships none); paths inside its sdist
SENTENCEPIECE_LICENSES = ("sentencepiece/LICENSE", "sentencepiece/third_party/darts_clone/LICENSE",
                          "sentencepiece/third_party/libsais/LICENSE")
# where each dependency goes inside the CTranslate2 tree (git submodules are not in the archive)
PLACES = {"cpu_features": "third_party/cpu_features", "spdlog": "third_party/spdlog", "ruy": "third_party/ruy",
          "cpuinfo": "third_party/ruy/third_party/cpuinfo"}
CMAKE_FLAGS = ["-DCMAKE_BUILD_TYPE=Release", "-DWITH_MKL=OFF", "-DWITH_RUY=ON", "-DOPENMP_RUNTIME=NONE",
               "-DBUILD_CLI=OFF", "-DBUILD_SHARED_LIBS=ON",
               # CMake 4 rejects cpu_features' cmake_minimum_required(3.0); older CMake ignores this
               "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"]
RPATH_LINES = ('    for path in library_rpaths:\n        ldflags.append("-Wl,-rpath,%s" % path)\n'
               '    ldflags.append("-Wl,-rpath,/usr/local/lib64:/usr/local/lib")\n')
PACKAGE_DATA = "package_data = {}\n"
FORBIDDEN = ("mkl_", "libiomp", "libgomp", "omp_get")


def place_dependencies(sources: dict[str, Path]) -> Path:
    root = sources["ctranslate2"]
    for name in ("cpu_features", "spdlog", "ruy", "cpuinfo"):  # ruy before its own cpuinfo
        target = root / PLACES[name]
        if target.exists():
            if any(target.iterdir()):
                raise ValueError(f"{PLACES[name]} is not empty in the CTranslate2 archive")
            target.rmdir()
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(sources[name]), target)
    return root


def patch_setup(setup_py: Path) -> None:
    """Only $ORIGIN as run path, and ship the bundled libctranslate2 as package data."""
    text = setup_py.read_text(encoding="utf-8")
    if text.count(RPATH_LINES) != 1 or text.count(PACKAGE_DATA) != 1:
        raise ValueError("Unexpected setup.py in CTranslate2 – review the source update")
    text = text.replace(RPATH_LINES, '    ldflags.append("-Wl,-rpath,$ORIGIN")\n')
    text = text.replace(PACKAGE_DATA, 'package_data = {"ctranslate2": ["libctranslate2.so.*"]}\n')
    setup_py.write_text(text, encoding="utf-8")


def elf_info(path: Path) -> tuple[list[str], list[str], str]:
    """(NEEDED, RPATH/RUNPATH entries, SONAME)."""
    dynamic = subprocess.run(["readelf", "-d", str(path)], capture_output=True, text=True, check=True).stdout
    def values(tag):
        return [line.split("[", 1)[1].rstrip("]") for line in dynamic.splitlines() if tag in line]
    return sorted(values("(NEEDED)")), values("PATH)"), next(iter(values("(SONAME)")), "")


def check_extension(extracted: Path) -> dict:
    """_ext may only need the bundled libctranslate2 (found via $ORIGIN) and system libraries;
    neither file may need or reference MKL/OpenMP or carry another run path."""
    ext = next(extracted.glob("ctranslate2/_ext*.so"))
    libs = list(extracted.glob("ctranslate2/libctranslate2.so.*"))
    if len(libs) != 1:
        raise ValueError("Expected exactly one bundled libctranslate2")
    evidence = {}
    for path, run_paths in ((ext, ["$ORIGIN"]), (libs[0], [])):
        needed, paths, _soname = elf_info(path)
        if paths != run_paths:
            raise ValueError(f"{path.name}: unexpected run path {paths}")
        own = [n for n in needed if "ctranslate2" in n]
        if any(f in n for n in needed for f in FORBIDDEN) or own not in ([], [libs[0].name]):
            raise ValueError(f"{path.name}: unexpected dynamic dependency {needed}")
        symbols = subprocess.run(["nm", "-D", str(path)], capture_output=True, text=True, check=True).stdout
        if any(f in symbols for f in FORBIDDEN):
            raise ValueError(f"{path.name}: MKL/OpenMP symbols")
        evidence[path.name] = {"needed": needed, "sha256": digest(path.read_bytes())}
    return evidence


def add_licenses(wheel: Path, root: Path, pins: list[dict], evidence: dict) -> None:
    """Ship the license texts of the statically linked dependencies (and the build record) in dist-info,
    then regenerate RECORD – collect-licenses.py picks them up for the AppImage."""
    import base64
    import csv
    import hashlib
    import io
    with zipfile.ZipFile(wheel) as bundle:
        contents = {n: bundle.read(n) for n in bundle.namelist() if not n.endswith("/")}
        attributes = {n: bundle.getinfo(n) for n in contents}
    metadata = next(n.rsplit("/", 1)[0] for n in contents if n.endswith(".dist-info/METADATA"))
    contents[f"{metadata}/multichat-native-build.json"] = (json.dumps(
        {"sources": pins, "extension": evidence, "cmake": CMAKE_FLAGS, "builder_sha256": digest(Path(__file__).read_bytes()),
         "linkage": "bundled libctranslate2.so (Ruy, cpuinfo, cpu_features, spdlog built in; no MKL/OpenMP); "
                    "built from hash-verified source"}, indent=2) + "\n").encode()
    for name in ("ctranslate2", "cpu_features", "spdlog", "ruy", "cpuinfo"):
        tree = root if name == "ctranslate2" else root / PLACES[name]
        found = ([tree / "LICENSE"] if name == "ctranslate2" else  # the Flatpak inventory wants one per module
                 [p for p in sorted(tree.rglob("*")) if p.is_file() and _lxml.LICENSE_FILE.match(p.name)
                  and not p.relative_to(tree).as_posix().startswith("third_party/")])
        if not found:
            raise ValueError(f"No license text found for {name}")
        for p in found:
            contents[f"{metadata}/licenses/multichat-native/{name}/{p.relative_to(tree).as_posix()}"] = p.read_bytes()
    record_path = f"{metadata}/RECORD"
    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    for n, data in sorted(contents.items()):
        if n != record_path:
            writer.writerow([n, "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("="),
                             len(data)])
    writer.writerow([record_path, "", ""])
    contents[record_path] = record.getvalue().encode()
    replacement = wheel.with_suffix(".tmp")
    with zipfile.ZipFile(replacement, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for n, data in sorted(contents.items()):
            info = attributes.get(n)
            if info is None:
                info = zipfile.ZipInfo(n)
                info.external_attr = 0o100644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
            bundle.writestr(info, data)
    replacement.replace(wheel)


def add_sentencepiece_licenses(prefix: Path | None, sdist: Path, version: str) -> None:
    """The hash-locked sentencepiece wheel declares Apache-2.0 but ships no license text; add the texts from its
    pinned sdist to the installed dist-info and RECORD, so the bundles carry them (collect-licenses/inventory)."""
    import base64
    import hashlib
    site = (Path(sysconfig.get_path("platlib", vars={"base": str(prefix), "platbase": str(prefix)}))
            if prefix else Path(sysconfig.get_path("platlib")))
    info = site / f"sentencepiece-{version}.dist-info"
    metadata = (info / "METADATA").read_text(encoding="utf-8")
    if f"\nVersion: {version}\n" not in metadata:
        raise ValueError(f"Installed sentencepiece is not {version}: {info}")
    rows = []
    for member in SENTENCEPIECE_LICENSES:
        data = (sdist / member).read_bytes()
        relative = Path("licenses") / Path(member).relative_to("sentencepiece")
        (info / relative).parent.mkdir(parents=True, exist_ok=True)
        (info / relative).write_bytes(data)
        hashed = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        rows.append(f"{info.name}/{relative.as_posix()},sha256={hashed},{len(data)}\n")
    record = info / "RECORD"
    lines = [line for line in record.read_text(encoding="utf-8").splitlines(keepends=True)
             if not line.startswith(f"{info.name}/licenses/")]
    record.write_text("".join(lines) + "".join(rows), encoding="utf-8")


def install(wheel: Path, work: Path, env: dict, prefix: Path | None) -> None:
    requirement = work / "install-wheel.txt"
    requirement.write_text(f"{wheel.resolve().as_uri()} --hash=sha256:{digest(wheel.read_bytes())}\n")
    command = [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", "--require-hashes",
               "--force-reinstall", "-r", str(requirement)]
    if prefix:
        command.extend(("--prefix", str(prefix)))
    run(command, work, env)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-cache", type=Path)
    parser.add_argument("--manifest", type=Path, default=HERE / "ctranslate2-sources.json")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--install-prefix", type=Path)
    parser.add_argument("--jobs", type=int, default=max(1, min(4, os.cpu_count() or 1)))
    options = parser.parse_args()
    if not sys.platform.startswith("linux"):
        raise SystemExit("Linux-only build")
    pins = json.loads(options.manifest.read_text(encoding="utf-8"))["sources"]
    if {pin["name"] for pin in pins} != NAMES:
        raise ValueError("Unexpected CTranslate2 source plan")
    options.work.mkdir(parents=True, exist_ok=True)
    options.output.mkdir(parents=True, exist_ok=True)
    cache = options.source_cache or options.work / "downloads"
    build = Path(tempfile.mkdtemp(prefix="build-", dir=options.work.resolve()))
    sources = {pin["name"]: unpack(source_archive(pin, cache, options.offline), build) for pin in pins}
    root = place_dependencies(sources)
    patch_setup(root / "python" / "setup.py")
    env = os.environ.copy()
    prefix = build / "prefix"
    run(["cmake", "-S", str(root), "-B", str(build / "cmake"), f"-DCMAKE_INSTALL_PREFIX={prefix}", *CMAKE_FLAGS],
        build, env)
    run(["cmake", "--build", str(build / "cmake"), "-j", str(options.jobs)], build, env)
    run(["cmake", "--install", str(build / "cmake")], build, env)
    library = next(p for p in sorted(prefix.glob("lib*/libctranslate2.so.*")) if not p.is_symlink())
    shutil.copyfile(library, root / "python" / "ctranslate2" / elf_info(library)[2])  # under its SONAME
    # pybind11 only as build-time headers/helpers, from its verified sdist
    run([sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation",
         "--target", str(build / "pybind11-site"), str(sources["pybind11"])], build, env)
    env |= {"CTRANSLATE2_ROOT": str(prefix),
            "PYTHONPATH": os.pathsep.join(filter(None, (str(build / "pybind11-site"), env.get("PYTHONPATH"))))}
    version = next(pin["version"] for pin in pins if pin["name"] == "ctranslate2")
    for old in options.output.glob(f"ctranslate2-{version}-*.whl"):
        old.unlink()
    run([sys.executable, "-m", "pip", "wheel", "--no-index", "--no-deps", "--no-build-isolation",
         "-w", str(options.output.resolve()), str(root / "python")], build, env)
    tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    wheels = list(options.output.glob(f"ctranslate2-{version}-{tag}-*.whl"))
    if len(wheels) != 1:
        raise ValueError("Expected exactly one newly built ctranslate2 wheel")
    wheel = wheels[0]
    with zipfile.ZipFile(wheel) as bundle:
        bundle.extractall(build / "verify-wheel")
    evidence = check_extension(build / "verify-wheel")
    add_licenses(wheel, root, pins, evidence)
    (options.output / "ctranslate2-build.json").write_text(json.dumps(
        {"wheel": wheel.name, "sha256": digest(wheel.read_bytes()), "builder_sha256": digest(Path(__file__).read_bytes()),
         "cmake": CMAKE_FLAGS, "extension": evidence, "sources": pins}, indent=2) + "\n", encoding="utf-8")
    if options.install or options.install_prefix:
        install(wheel, build, env, options.install_prefix)
        add_sentencepiece_licenses(options.install_prefix, sources["sentencepiece"],
                                   next(pin["version"] for pin in pins if pin["name"] == "sentencepiece"))
    print(json.dumps(evidence, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
# Builds MultiChat-windows-x86_64.zip (unzip and run multichat.exe; no installer) in the repository root.
#
#   MPV_DIR=<folder from build-windows-mpv.sh> packaging/build-windows.sh
#
# Runs in Git Bash on Windows (GitHub Actions: shell bash) with Python 3.12, CMake and the Visual Studio
# Build Tools. Same hash-checked dependencies as the AppImage; lxml is built from pinned sources with
# corrected static libxml2/libxslt (build-secure-lxml.py). Not bundled yet: the offline translation engine
# (the PyPI CTranslate2 wheels for Windows contain Intel MKL, which cannot ship in a GPL bundle).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."  # repository root
BUILD="build-windows"
ROOTW="$(pwd -W)"  # Git Bash: D:/a/… – the Windows Python tools need Windows paths
OUT="MultiChat-windows-x86_64.zip"
: "${MPV_DIR:?set MPV_DIR to the output folder of packaging/build-windows-mpv.sh}"
[ -f "$MPV_DIR/libmpv-2.dll" ] || { echo "ERROR: $MPV_DIR/libmpv-2.dll is missing"; exit 1; }

echo "==> Python environment"
"${PYTHON:-python}" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else "ERROR: the release lock requires Python 3.12")'
mkdir -p "$BUILD"
[ -d "$BUILD/venv" ] || "${PYTHON:-python}" -m venv "$BUILD/venv"
PY="$BUILD/venv/Scripts/python.exe"
"$PY" -m pip install -q --require-hashes -r packaging/requirements-lock.txt
"$PY" packaging/build-secure-lxml.py --work "$BUILD/secure-lxml" --output "$BUILD/secure-lxml/wheels" --install --reuse-verified-wheel

echo "==> PyInstaller"
# Windows wants an .ico for the .exe; Qt's image plugins convert the app icon
"$PY" -c 'import sys; from PyQt6.QtGui import QImage; img = QImage(sys.argv[1]); sys.exit(0 if not img.isNull() and img.save(sys.argv[2], "ICO") else "ERROR: icon conversion failed")' \
  multichat/resources/io.github.Corrgan.MultiChat.png "$BUILD/multichat.ico"
# locate python-mpv without importing it (the import already needs libmpv-2.dll)
MPV_PY="$("$PY" -c 'import importlib.util; print(importlib.util.find_spec("mpv").origin)')"
# --add-data uses ";" as separator on Windows; ctranslate2 (offline translation) is not part of this build
"$PY" -m PyInstaller --noconfirm --clean --windowed --name multichat \
  --icon "$ROOTW/$BUILD/multichat.ico" \
  --distpath "$BUILD/dist" --workpath "$BUILD/work" --specpath "$BUILD" \
  --collect-all pytchat --collect-all curl_cffi --collect-submodules yt_dlp --collect-all yt_dlp_ejs --collect-all streamlink --collect-all keyring --collect-data py3langid \
  --hidden-import PyQt6.QtNetwork --hidden-import PyQt6.QtOpenGLWidgets \
  --exclude-module mpv --exclude-module ctranslate2 --add-data "$MPV_PY;." \
  --paths "$ROOTW" --add-data "$ROOTW/multichat/resources;multichat/resources" \
  --hidden-import queue --hidden-import concurrent.futures --hidden-import ctypes.util \
  packaging/entry.py
APP="$BUILD/dist/multichat"
# python-mpv loads libmpv-2.dll from its own folder (_internal, next to mpv.py) and resolves the DLLs
# libmpv needs from the same folder
cp "$MPV_DIR"/*.dll "$APP/_internal/"

echo "==> License texts"
DOC="$APP/licenses"
mkdir -p "$DOC"
cp LICENSE THIRD_PARTY_NOTICES.md README.md AUTHORS.md docs/LOGIN.md "$DOC/"
"$PY" packaging/collect-licenses.py "$DOC/python" --toc "$BUILD/work/multichat/Analysis-00.toc" --pyinstaller-bootloader
cp -r "$MPV_DIR/licenses" "$DOC/native"
cp "$MPV_DIR/native-build.json" "$DOC/native/"

echo "==> ZIP"
rm -f "$OUT"
"$PY" - "$APP" "$OUT" <<'PY'
import pathlib, sys, zipfile
app, out = pathlib.Path(sys.argv[1]), sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
    for path in sorted(app.rglob("*")):
        if path.is_file():
            bundle.write(path, pathlib.Path("MultiChat") / path.relative_to(app))
PY
echo
echo "Done: $(pwd)/$OUT"

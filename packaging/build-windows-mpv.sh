#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
# Builds libmpv-2.dll for the Windows release in an MSYS2 UCRT64 shell (GitHub Actions: msys2/setup-msys2).
#
#   packaging/build-windows-mpv.sh <output-dir>
#
# FFmpeg and mpv are built from the same pinned sources as the Flatpak (packaging/flatpak/…yml):
# FFmpeg n9.0.2 with the seven reviewed backports in packaging/patches/ffmpeg (packaging/SECURITY.md),
# mpv v0.42.0. The remaining libraries (libass, libplacebo, LuaJIT, FreeType, HarfBuzz …) come from the
# signed MSYS2 package repository. <output-dir> receives libmpv-2.dll with every non-system DLL it needs,
# plus licenses/ (one folder per component) and native-build.json (sources and DLL hashes).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."  # repository root
ROOT="$PWD"
OUT="$(mkdir -p "$1" && cd "$1" && pwd)"
WORK="${WORK_DIR:-$ROOT/build-windows-mpv}"
PREFIX="$WORK/prefix"
mkdir -p "$WORK" "$PREFIX"
[ "${MSYSTEM:-}" = "UCRT64" ] || { echo "ERROR: run in an MSYS2 UCRT64 shell"; exit 1; }

FFMPEG_TAG=n9.0.2
FFMPEG_COMMIT=946fcce07b6dcd0331c8cc609192aeff5e1924f8
MPV_TAG=v0.42.0
MPV_COMMIT=b0841e8c4d156b8403dc1876c4cbd9011eb583f3

# fetch <url> <tag> <commit> <dir>: shallow checkout of a tag, verified against the pinned commit
fetch() {
  rm -rf "$4"
  git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$2" "$1" "$4"
  local got
  got="$(git -C "$4" rev-parse HEAD)"
  [ "$got" = "$3" ] || { echo "ERROR: $2 of $1 is $got, expected $3"; exit 1; }
}

echo "==> FFmpeg $FFMPEG_TAG + backports"
fetch https://github.com/FFmpeg/FFmpeg.git "$FFMPEG_TAG" "$FFMPEG_COMMIT" "$WORK/ffmpeg"
for patch in "$ROOT"/packaging/patches/ffmpeg/*.patch; do
  git -C "$WORK/ffmpeg" apply --verbose "$patch"
done
# Flatpak options minus the Linux-only parts (gnutls → Windows' own TLS (schannel), libdrm/vaapi →
# d3d11va/dxva2, detected automatically)
(cd "$WORK/ffmpeg" && ./configure --prefix="$PREFIX" \
  --disable-debug --disable-doc --disable-static --disable-programs \
  --disable-encoders --enable-encoder=png --disable-devices \
  --disable-libssh --disable-libxml2 --enable-shared --enable-gpl --enable-version3 \
  --enable-schannel && make -j"$(nproc)" && make install)

echo "==> mpv $MPV_TAG"
fetch https://github.com/mpv-player/mpv.git "$MPV_TAG" "$MPV_COMMIT" "$WORK/mpv"
export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig"
meson setup "$WORK/mpv-build" "$WORK/mpv" --prefix="$PREFIX" --buildtype=release \
  -Dlibmpv=true -Dcplayer=false -Dbuild-date=false -Dlua=luajit -Djavascript=disabled \
  -Dgl=enabled -Dvulkan=disabled -Dlibarchive=disabled -Dlibbluray=disabled -Ddvdnav=disabled \
  -Dcdda=disabled -Drubberband=disabled -Duchardet=disabled -Dvapoursynth=disabled \
  -Dmanpage-build=disabled -Dhtml-build=disabled -Dwerror=false
meson compile -C "$WORK/mpv-build"
meson install -C "$WORK/mpv-build"

echo "==> Collecting libmpv-2.dll and its DLLs"
rm -rf "$OUT"/*.dll "$OUT/licenses"
cp "$PREFIX/bin/libmpv-2.dll" "$OUT/"
# Everything libmpv needs that is not part of Windows itself (ntldd resolves through PATH)
PATH="$PREFIX/bin:$PATH" ntldd -R "$OUT/libmpv-2.dll" | awk '{print $3}' | tr '\\' '/' | while read -r dll; do
  case "$dll" in
    */Windows/*|*/WINDOWS/*|not|"") ;;          # system DLLs stay with Windows
    *) cp -n "$(cygpath -u "$dll")" "$OUT/" ;;
  esac
done
echo "    $(ls "$OUT"/*.dll | wc -l) DLLs"

echo "==> Licenses"
mkdir -p "$OUT/licenses"
for src in ffmpeg mpv; do
  (cd "$WORK/$src" && find . -maxdepth 1 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' \) \
     -exec install -Dm644 {} "$OUT/licenses/$src/{}" \;)
done
# MSYS2 packages that own a bundled DLL ship their license texts in /ucrt64/share/licenses/<package>
for dll in "$OUT"/*.dll; do
  owner="$(pacman -Qqo "/ucrt64/bin/$(basename "$dll")" 2>/dev/null || true)"
  [ -n "$owner" ] || continue
  if [ -d "/ucrt64/share/licenses/${owner#mingw-w64-ucrt-x86_64-}" ]; then
    cp -rn "/ucrt64/share/licenses/${owner#mingw-w64-ucrt-x86_64-}" "$OUT/licenses/"
  fi
  echo "$(basename "$dll") $owner $(pacman -Q "$owner" | cut -d' ' -f2)" >> "$OUT/licenses/msys2-packages.txt"
done

python3 - "$OUT" "$FFMPEG_TAG" "$FFMPEG_COMMIT" "$MPV_TAG" "$MPV_COMMIT" <<'PY'
import hashlib, json, pathlib, sys
out, ff_tag, ff_commit, mpv_tag, mpv_commit = sys.argv[1:]
root = pathlib.Path(out)
patches = sorted(p.name for p in pathlib.Path("packaging/patches/ffmpeg").glob("*.patch"))
record = {
    "sources": {"ffmpeg": {"tag": ff_tag, "commit": ff_commit, "patches": patches},
                "mpv": {"tag": mpv_tag, "commit": mpv_commit}},
    "dlls": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.glob("*.dll"))},
}
(root / "native-build.json").write_text(json.dumps(record, indent=2) + "\n")
PY
echo "Done: $OUT"

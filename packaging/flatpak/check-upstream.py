#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare all monitored native versions with Flathub's mpv manifest.

FFmpeg is the exception: Flathub's mpv uses the runtime's FFmpeg and builds none, so ours is compared
with the latest point release of the same branch in FFmpeg's own repository (n9.0.2 → n9.0.x).

Exit 0: complete comparison, same versions. Exit 1: complete comparison, different
versions (not necessarily newer). Exit 2: unknown because input/network parsing failed.
Unsupported formats fail closed; this stdlib checker is not a general YAML parser.
"""
from __future__ import annotations

import json
import posixpath
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

OURS = Path(__file__).resolve().parent / "io.github.Corrgan.MultiChat.yml"
API = "https://api.github.com/repos/flathub/io.mpv.Mpv"
RAW = "https://raw.githubusercontent.com/flathub/io.mpv.Mpv"
FFMPEG_API = "https://api.github.com/repos/FFmpeg/FFmpeg"
NOT_FROM_FLATHUB = ("ffmpeg",)  # not read from Flathub's manifest, whether it builds it or not
MODULES = ("luajit", "libass", "ffmpeg", "libplacebo", "hwdata", "libdisplay-info", "mpv", "deno")
GIT_ORIGINS = {
    "luajit": {"https://github.com/openresty/luajit2.git"},
    "libass": {"https://github.com/libass/libass.git"},
    "ffmpeg": {"https://github.com/FFmpeg/FFmpeg.git", "https://git.ffmpeg.org/ffmpeg.git"},
    "libplacebo": {"https://code.videolan.org/videolan/libplacebo.git"},
    "mpv": {"https://github.com/mpv-player/mpv.git"},
}
ARCHIVE_URLS = {  # per module: the accepted download URLs, group 1 = the version
    "hwdata": (
        r"https://github\.com/vcrhonek/hwdata/archive/refs/tags/v(\d+(?:\.\d+)+)\.tar\.gz",
        r"https://api\.github\.com/repos/vcrhonek/hwdata/tarball/v(\d+(?:\.\d+)+)",
    ),
    "libdisplay-info": (
        (r"https://gitlab\.freedesktop\.org/emersion/libdisplay-info/-/archive/"
         r"(\d+(?:\.\d+)+)/libdisplay-info-\1\.tar\.gz"),
        (r"https://gitlab\.freedesktop\.org/emersion/libdisplay-info/-/releases/"
         r"(\d+(?:\.\d+)+)/downloads/libdisplay-info-\1\.tar\.xz"),
    ),
    "deno": (
        (r"https://github\.com/denoland/deno/releases/download/v(\d+(?:\.\d+)+)/"
         r"deno-(?:x86_64|aarch64)-unknown-linux-gnu\.zip"),
    ),
}
LUAJIT_INCLUDE = "shared-modules/luajit/luajit.json"
MAX_RESPONSE = 1024 * 1024
MAX_DEPTH = 6  # nesting of modules and module files
MAX_INCLUDES = 20


class ManifestError(ValueError):
    pass


def _scalar(value: str) -> str:
    value = re.sub(r"\s+#.*$", "", value).strip()
    if value.startswith(("'", '"')):
        if len(value) < 2 or value[-1] != value[0]:
            raise ManifestError("Unterminated quoted scalar")
        value = value[1:-1]
    if not value or re.search(r"[\s'\"{}[\]&*!|>]", value):
        raise ManifestError(f"Unsupported scalar: {value!r}")
    return value


def _json(text: str):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ManifestError(f"Duplicate JSON key: {key}")
            out[key] = value
        return out
    return json.loads(text, object_pairs_hook=unique)


def _get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "MultiChat-native-version-check",
                                                 "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if getattr(response, "status", 200) != 200:
                raise ManifestError(f"Upstream response was not HTTP 200: {url}")
            data = response.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as error:
        raise ManifestError(f"HTTP {error.code} {error.reason}: {url}") from error
    if len(data) > MAX_RESPONSE:
        raise ManifestError("Upstream response exceeds the size limit")
    return data.decode("utf-8")


def _sources(block: list[str]) -> list[dict[str, str]]:
    sections = [i for i, line in enumerate(block) if re.fullmatch(r"    sources:\s*(?:#.*)?", line)]
    if len(sections) != 1:
        raise ManifestError("Expected one ordinary sources list")
    entries: list[dict[str, str]] = []
    for line in block[sections[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if len(line) - len(line.lstrip()) <= 4:
            break
        first = re.fullmatch(r"      - ([A-Za-z][\w-]*):(?:[ \t]+(.*))?", line)
        field = first or re.fullmatch(r"        ([A-Za-z][\w-]*):(?:[ \t]+(.*))?", line)
        if first:
            entries.append({})
        if field:
            if not entries:
                raise ManifestError("Source field outside a list entry")
            key, value = field.groups()
            if key in {"type", "url", "tag", "commit", "sha256", "path"}:
                if key in entries[-1]:
                    raise ManifestError(f"Duplicate source field: {key}")
                entries[-1][key] = _scalar(value)
        elif re.match(r"      \S|        [^ ]", line):
            raise ManifestError("Unsupported sources structure")
    if not entries:
        raise ManifestError("Empty sources list")
    return entries


def _version(name: str, sources: list[dict]) -> str:
    candidates = []
    for source in sources:
        kind = source.get("type")
        if kind == "git":
            if source.get("url") not in GIT_ORIGINS.get(name, set()):
                raise ManifestError(f"{name}: unrecognized Git origin")
            if not re.fullmatch(r"[0-9a-f]{40}", source.get("commit", "")):
                raise ManifestError(f"{name}: missing or invalid Git commit")
            tag = source.get("tag", "")
            if not re.fullmatch(r"[vn]?\d+(?:\.\d+)+(?:[-+._][A-Za-z0-9]+)*", tag):
                raise ManifestError(f"{name}: missing or unsupported version tag")
            candidates.append(tag)
        elif kind in {"archive", "file"}:
            if "url" not in source:
                if kind == "file" and "path" in source:
                    continue  # e.g. mpv's local metainfo
                raise ManifestError(f"{name}: source lacks a URL")
            match = next(filter(None, (re.fullmatch(p, source["url"]) for p in ARCHIVE_URLS.get(name, ()))), None)
            if not match or not re.fullmatch(r"[0-9a-f]{64}", source.get("sha256", "")):
                raise ManifestError(f"{name}: unrecognized or unpinned download")
            candidates.append(match.group(1))
        elif kind == "patch" and "path" in source and "url" not in source:
            continue  # Local reviewed backports do not change the declared upstream version.
        elif kind != "shell":
            raise ManifestError(f"{name}: unsupported source type")
    if not candidates or len(set(candidates)) != 1:
        raise ManifestError(f"{name}: missing or conflicting version pins")
    if name != "deno" and len(candidates) != 1:
        raise ManifestError(f"{name}: multiple primary sources")
    return candidates[0]


def _lines(text: str) -> list[str]:
    lines = text.splitlines()
    if any("\t" in line[:len(line) - len(line.lstrip())] for line in lines):
        raise ManifestError("Tab indentation is unsupported")
    return lines


def _key(lines: list[str], key: str) -> int | None:
    """Index of the single column-0 `key:` line of a module (or manifest), None if absent."""
    found = [i for i, line in enumerate(lines) if re.fullmatch(rf"{key}:\s*(?:#.*)?", line)]
    if len(found) > 1:
        raise ManifestError(f"Duplicate {key} list")
    return found[0] if found else None


def _items(lines: list[str], start: int) -> list[list[str]]:
    """The entries of the indented list after lines[start], each dedented to column 0
    (first line without its "- "). Only plain block lists are supported (fail closed)."""
    items: list[list[str]] = []
    indent = None
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            if items:
                items[-1].append("")
            continue
        depth = len(line) - len(line.lstrip())
        if depth == 0:
            break
        if indent is None:
            indent = depth
        if depth == indent and line[depth:].startswith("- "):
            items.append([line[depth + 2:]])
        elif depth >= indent + 2 and items:
            items[-1].append(line[indent + 2:])
        else:
            raise ManifestError("Unsupported modules structure")
    return items


def _canonical(block: list[str]) -> list[str]:
    """A column-0 module as an item of a top-level modules list ("  - name: …", fields at 4)."""
    return ["  - " + block[0]] + [("    " + line) if line else line for line in block[1:]]


def _include_path(base: str, raw: str) -> str:
    path = posixpath.normpath(posixpath.join(base, raw))
    if path.startswith(("../", "/")) or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*\.(?:ya?ml|json)", path):
        raise ManifestError(f"Unsupported module include: {raw}")
    return path


def versions(manifest: str, include: Callable[[str], dict | str] | None = None,
             ignored_includes: tuple[str, ...] = (), skip: tuple[str, ...] = ()) -> dict[str, str]:
    """Extract every monitored module or raise instead of silently comparing a subset.

    Modules may be nested (`modules:` inside a module) and the upstream manifest includes
    whole module files (modules/*.yaml, themselves with nested modules) and LuaJIT from
    shared-modules; include(path) returns a YAML file's text or the shared JSON module.
    skip: monitored modules that are neither read nor required here."""
    lines = _lines(manifest)
    root = _key(lines, "modules")
    if root is None:
        raise ManifestError("Expected one top-level modules list")
    out: dict[str, str] = {}
    fetched: set[str] = set()

    def record(name: str, sources: list) -> None:
        if name in out:
            raise ManifestError(f"Duplicate monitored module: {name}")
        out[name] = _version(name, sources)

    def walk(items: list[list[str]], base: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise ManifestError("Modules nested too deeply")
        for block in items:
            name_field = re.fullmatch(r"name:\s+(.+)", block[0].strip())
            if name_field:
                module(block, name_field, base, depth)
                continue
            if any(line.strip() for line in block[1:]):
                raise ManifestError("Unsupported modules structure")
            raw = _scalar(block[0])
            if raw in ignored_includes:
                continue
            if include is None:
                raise ManifestError(f"Unsupported module include: {raw}")
            path = _include_path(base, raw)
            if path in fetched or len(fetched) >= MAX_INCLUDES:
                raise ManifestError(f"Repeated or too many module includes: {path}")
            fetched.add(path)
            if path == LUAJIT_INCLUDE:
                included = include(path)
                if (not isinstance(included, dict) or included.get("name") != "luajit"
                        or not isinstance(included.get("sources"), list) or "modules" in included):
                    raise ManifestError("Unexpected LuaJIT module content")
                if not included["sources"] or not all(isinstance(s, dict) for s in included["sources"]):
                    raise ManifestError("Invalid included sources")
                record("luajit", included["sources"])
            elif re.fullmatch(r"modules/[\w.-]+\.ya?ml", path):
                text = include(path)
                if not isinstance(text, str):
                    raise ManifestError(f"Unexpected content of {path}")
                file_lines = _lines(text)
                start = next((i for i, line in enumerate(file_lines)
                              if line.strip() and not line.startswith("#")), None)
                first = re.fullmatch(r"name:\s+(.+)", file_lines[start]) if start is not None else None
                if not first:
                    raise ManifestError(f"{path}: expected a module file")
                module(file_lines[start:], first, posixpath.dirname(path), depth + 1)
            else:
                raise ManifestError(f"Unsupported module include: {raw}")

    def module(block: list[str], name_field, base: str, depth: int) -> None:
        name = _scalar(name_field.group(1))
        if name in MODULES and name not in skip:
            if any(re.match(r"name:", line) for line in block[1:]):
                raise ManifestError(f"{name}: duplicate module name field")
            record(name, _sources(_canonical(block)))
        nested = _key(block, "modules")
        if nested is not None:
            walk(_items(block, nested), base, depth + 1)

    walk(_items(lines, root), "", 0)
    missing = set(MODULES) - set(skip) - out.keys()
    if missing:
        raise ManifestError("Missing monitored modules: " + ", ".join(sorted(missing)))
    return out


def upstream_versions() -> dict[str, str]:
    # Resolve one parent commit so the manifest and submodule descriptor agree.
    reference = _json(_get(f"{API}/git/ref/heads/master"))
    parent = reference.get("object", {})
    revision = parent.get("sha", "")
    if parent.get("type") != "commit" or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ManifestError("Invalid upstream branch reference")

    def include(path: str) -> dict | str:
        if path != LUAJIT_INCLUDE:  # a module file of the mpv repository, at the same commit
            return _get(f"{RAW}/{revision}/{path}")
        descriptor = _json(_get(f"{API}/contents/shared-modules?ref={revision}"))
        subrevision = descriptor.get("sha", "")
        if (descriptor.get("type") != "submodule"
                or descriptor.get("submodule_git_url") != "https://github.com/flathub/shared-modules.git"
                or not re.fullmatch(r"[0-9a-f]{40}", subrevision)):
            raise ManifestError("Unrecognized shared-modules provenance")
        return _json(_get(f"https://raw.githubusercontent.com/flathub/shared-modules/{subrevision}/luajit/luajit.json"))

    return versions(_get(f"{RAW}/{revision}/io.mpv.Mpv.yaml"), include=include, skip=NOT_FROM_FLATHUB)


def ffmpeg_branch(tag: str) -> str:
    """Our release tag → its branch ("n9.0.2" → "n9.0")."""
    match = re.fullmatch(r"(n\d+\.\d+)(?:\.\d+)?", tag)
    if not match:
        raise ManifestError(f"ffmpeg: not a release tag: {tag}")
    return match.group(1)


def latest_ffmpeg(branch: str) -> str:
    """The highest point release tag of an FFmpeg branch (no -dev or -rc tags)."""
    url = f"{FFMPEG_API}/git/matching-refs/tags/{branch}"
    refs = _json(_get(url))
    releases = {}
    for ref in refs if isinstance(refs, list) else []:
        name = ref.get("ref") if isinstance(ref, dict) else None
        match = re.fullmatch(rf"refs/tags/({re.escape(branch)}(?:\.(\d+))?)", name) if isinstance(name, str) else None
        if match:
            releases[int(match.group(2) or 0)] = match.group(1)
    if not releases:
        raise ManifestError(f"ffmpeg: no release tag of {branch} in the answer of {url}")
    return releases[max(releases)]


def main() -> int:
    try:
        ours = versions(OURS.read_text(encoding="utf-8"), ignored_includes=("python-deps.json",))
        theirs = upstream_versions()
        branch = ffmpeg_branch(ours["ffmpeg"])
        theirs["ffmpeg"] = latest_ffmpeg(branch)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        print(f"Native library comparison UNKNOWN: {error}", file=sys.stderr)
        return 2
    different = [(name, ours[name], theirs[name]) for name in MODULES if ours[name] != theirs[name]]
    for name, local, remote in different:
        if name == "ffmpeg":
            print(f"- **ffmpeg**: we use {local!r}, the latest {branch} release of FFmpeg itself is {remote!r} "
                  "(compared with FFmpeg, not Flathub)")
        else:
            print(f"- **{name}**: we use {local!r}, Flathub's mpv uses {remote!r}")
    if not different:
        print("All monitored native library versions match Flathub's io.mpv.Mpv; ffmpeg is the latest "
              f"{branch} release of FFmpeg itself (compared with FFmpeg, not Flathub).")
    return 1 if different else 0


if __name__ == "__main__":
    sys.exit(main())

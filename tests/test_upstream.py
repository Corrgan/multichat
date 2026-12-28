# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the real updater entry point; replace only local input/HTTP boundaries."""
import importlib.util
import io
import json
import re
from pathlib import Path
from urllib.error import HTTPError

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCAL = (ROOT / "packaging/flatpak/io.github.Corrgan.MultiChat.yml").read_text(encoding="utf-8")
REMOTE = LOCAL.replace("  - python-deps.json\n", "")
PARENT = "a" * 40
SUBMODULE = "b" * 40


def checker():
    spec = importlib.util.spec_from_file_location("upstream_check", ROOT / "packaging/flatpak/check-upstream.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def refs(*tags):
    return [{"ref": f"refs/tags/{tag}"} for tag in tags]


OUR_FFMPEG = re.search(r"/FFmpeg\.git .*\n        tag: (n9\.0\.\d+)\n", LOCAL)[1]
RELEASES = refs("n9.0", "n9.0.1", OUR_FFMPEG)


def http(monkeypatch, module, manifest=REMOTE, *, error=None, submodule=None, included=None,
         ffmpeg=RELEASES):
    calls = []

    def urlopen(request, timeout):
        url = request.full_url
        calls.append(url)
        assert timeout == 30
        if error:
            raise error
        if url == f"{module.API}/git/ref/heads/master":
            body = json.dumps({"object": {"type": "commit", "sha": PARENT}}).encode()
        elif url == f"{module.RAW}/{PARENT}/io.mpv.Mpv.yaml":
            body = manifest.encode() if isinstance(manifest, str) else manifest
        elif url == f"{module.API}/contents/shared-modules?ref={PARENT}":
            body = json.dumps(submodule or {
                "type": "submodule", "sha": SUBMODULE,
                "submodule_git_url": "https://github.com/flathub/shared-modules.git",
            }).encode()
        elif url == f"https://raw.githubusercontent.com/flathub/shared-modules/{SUBMODULE}/luajit/luajit.json":
            body = json.dumps(included).encode()
        elif url == f"{module.FFMPEG_API}/git/matching-refs/tags/n9.0":
            body = json.dumps(ffmpeg).encode()
        else:
            pytest.fail(f"Unexpected/unpinned HTTP request: {url}")
        return io.BytesIO(body)

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
    return calls


@pytest.mark.parametrize("body", [
    "", "modules: []\n", "modules:\n", '{"modules": {"ffmpeg": {"tag": "n9.0.3"}}}',
    "modules:\n  - name: ffmpeg\n    sources:\n      - type: git\n"
    "        url: https://github.com/FFmpeg/FFmpeg.git\n"
    "        tag: n9.0.2\n        commit: " + "c" * 40 + "\n",
    b"\xff\xfe",
])
def test_incomplete_or_restructured_remote_is_unknown_not_success(body, monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, body)
    assert module.main() == 2
    out = capsys.readouterr()
    assert "UNKNOWN" in out.err
    assert "match" not in out.out.lower()


def test_complete_same_versions_succeed(monkeypatch, capsys):
    module = checker()
    calls = http(monkeypatch, module)
    assert module.main() == 0
    out = capsys.readouterr()
    assert "All monitored native library versions match" in out.out
    assert not out.err and len(calls) == 3


def test_complete_difference_reports_versions_without_claiming_theirs_is_newer(monkeypatch, capsys):
    module = checker()
    # An older declared upstream version is still a difference, not evidence we are behind.
    remote = REMOTE.replace("tag: v0.42.0", "tag: v0.40.0")
    http(monkeypatch, module, remote)
    assert module.main() == 1
    out = capsys.readouterr()
    assert "**mpv**" in out.out and "v0.42.0" in out.out and "v0.40.0" in out.out
    assert "match" not in out.out.lower() and "newer" not in out.out.lower()
    assert not out.err


@pytest.mark.parametrize("error", [
    HTTPError("https://example.invalid", 503, "unavailable", {}, None),
    TimeoutError("slow upstream"),
])
def test_network_error_is_unknown(monkeypatch, capsys, error):
    module = checker()
    http(monkeypatch, module, error=error)
    assert module.main() == 2
    out = capsys.readouterr()
    assert "UNKNOWN" in out.err and not out.out


def test_http_error_names_the_url(monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, error=HTTPError("https://example.invalid", 404, "Not Found", {}, None))
    assert module.main() == 2
    err = capsys.readouterr().err
    assert "HTTP 404 Not Found" in err and f"{module.API}/git/ref/heads/master" in err


@pytest.mark.parametrize("body", [
    REMOTE + "\n" + re.search(r"  - name: luajit\b.*?(?=\n  - )", REMOTE, re.DOTALL).group(),
    REMOTE.replace("tag: v0.42.0", "tag: v0.42.0\n        tag: v0.42.1"),
    REMOTE.replace("https://github.com/libass/libass.git", "https://example.invalid/libass.git"),
    REMOTE.replace("        commit: b0841e8c4d156b8403dc1876c4cbd9011eb583f3\n", ""),
    REMOTE + "\n  - unknown-module.json\n",
    REMOTE.replace("        tag: v0.42.0\n", "        x-checker-data:\n          tag: v0.42.0\n"),
    REMOTE.replace("- name: mpv\n", "- name:mpv\n"),
    REMOTE.replace("tag: v0.42.0", "tag:v0.42.0"),
])
def test_duplicate_unknown_or_unpinned_sources_never_report_match(body, monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, body)
    assert module.main() == 2
    out = capsys.readouterr()
    assert "UNKNOWN" in out.err and not out.out


@pytest.mark.parametrize("body", ["modules: []\n", LOCAL + "\n" + re.search(
    r"  - name: luajit\b.*?(?=\n  - )", LOCAL, re.DOTALL).group()])
def test_local_manifest_is_also_validated_before_network(body, tmp_path, monkeypatch, capsys):
    module = checker()
    path = tmp_path / "manifest.yml"
    path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(module, "OURS", path)
    calls = http(monkeypatch, module)
    assert module.main() == 2
    assert not calls
    assert "UNKNOWN" in capsys.readouterr().err


def test_missing_local_manifest_is_unknown(tmp_path, monkeypatch, capsys):
    module = checker()
    monkeypatch.setattr(module, "OURS", tmp_path / "absent.yml")
    calls = http(monkeypatch, module)
    assert module.main() == 2 and not calls
    assert "UNKNOWN" in capsys.readouterr().err


def test_real_submodule_shape_is_resolved_at_its_parent_commit(monkeypatch, capsys):
    module = checker()
    block = re.search(r"  - name: luajit\b.*?(?=\n  - )", REMOTE, re.DOTALL).group()
    tag = re.search(r"        tag: (\S+)", block).group(1)
    commit = re.search(r"        commit: (\S+)", block).group(1)
    remote = REMOTE.replace(block, "  - shared-modules/luajit/luajit.json\n")
    calls = http(monkeypatch, module, remote, included={
        "name": "luajit", "sources": [{
            "type": "git", "url": "https://github.com/openresty/luajit2.git", "tag": tag, "commit": commit,
            "x-checker-data": {"tag-pattern": "^v.*$"},
        }],
    })
    assert module.main() == 0
    assert len(calls) == 5
    assert PARENT in calls[1] and PARENT in calls[2] and SUBMODULE in calls[3]
    assert "match" in capsys.readouterr().out


def test_submodule_provenance_mismatch_is_unknown_and_not_followed(monkeypatch, capsys):
    module = checker()
    block = re.search(r"  - name: luajit\b.*?(?=\n  - )", REMOTE, re.DOTALL).group()
    remote = REMOTE.replace(block, "  - shared-modules/luajit/luajit.json\n")
    calls = http(monkeypatch, module, remote, submodule={
        "type": "submodule", "sha": SUBMODULE, "submodule_git_url": "https://example.invalid/untrusted.git",
    })
    assert module.main() == 2 and len(calls) == 3
    assert "provenance" in capsys.readouterr().err


def test_conflicting_architecture_versions_are_unknown(monkeypatch, capsys):
    module = checker()
    addition = (
        "\n      - type: file\n"
        "        url: https://github.com/denoland/deno/releases/download/v2.9.9/deno-aarch64-unknown-linux-gnu.zip\n"
        "        sha256: " + "c" * 64 + "\n"
    )
    remote = REMOTE.replace("        dest-filename: deno.zip", "        dest-filename: deno.zip" + addition)
    http(monkeypatch, module, remote)
    assert module.main() == 2
    assert "conflicting" in capsys.readouterr().err

GITLAB = "https://gitlab.freedesktop.org/emersion/libdisplay-info/-/releases"


def block(name):
    return re.search(rf"  - name: {name}\b.*?(?=\n  - |\Z)", REMOTE, re.DOTALL).group()


@pytest.mark.parametrize(("name", "url", "version"), [
    ("hwdata", "https://api.github.com/repos/vcrhonek/hwdata/tarball/v{v}", "0.999"),
    ("libdisplay-info", GITLAB + "/{v}/downloads/libdisplay-info-{v}.tar.xz", "0.999.0"),
])
def test_flathubs_new_download_urls_give_the_version(name, url, version, monkeypatch, capsys):
    module = checker()
    changed = re.sub(r"(        url: )\S+", lambda m: m.group(1) + url.format(v=version), block(name))
    http(monkeypatch, module, REMOTE.replace(block(name), changed))
    assert module.main() == 1, capsys.readouterr().err
    out = capsys.readouterr().out
    assert f"**{name}**" in out and f"'{version}'" in out


@pytest.mark.parametrize(("name", "url"), [
    ("hwdata", "https://api.github.com/repos/someone/hwdata/tarball/v0.414"),
    ("hwdata", "https://api.github.com/repos/vcrhonek/hwdata/tarball/master"),
    ("hwdata", "https://api.github.com/repos/vcrhonek/hwdata/tarball/v0.414/extra"),
    ("libdisplay-info", GITLAB + "/0.4.0/downloads/libdisplay-info-0.3.0.tar.xz"),
    ("libdisplay-info", GITLAB + "/0.4.0/libdisplay-info-0.4.0.tar.xz"),
    ("libdisplay-info", GITLAB.replace("gitlab.freedesktop.org", "example.invalid")
                        + "/0.4.0/downloads/libdisplay-info-0.4.0.tar.xz"),
])
def test_other_download_urls_stay_unknown(name, url, monkeypatch, capsys):
    module = checker()
    changed = re.sub(r"(        url: )\S+", lambda m: m.group(1) + url, block(name))
    http(monkeypatch, module, REMOTE.replace(block(name), changed))
    assert module.main() == 2
    assert f"{name}: unrecognized" in capsys.readouterr().err


def test_new_download_url_without_sha256_stays_unknown(monkeypatch, capsys):
    module = checker()
    changed = re.sub(r"(        url: )\S+", r"\1https://api.github.com/repos/vcrhonek/hwdata/tarball/v0.414",
                     re.sub(r"\n        sha256: \S+", "", block("hwdata")))
    http(monkeypatch, module, REMOTE.replace(block("hwdata"), changed))
    assert module.main() == 2
    assert "hwdata: unrecognized or unpinned" in capsys.readouterr().err


WITHOUT_FFMPEG = REMOTE.replace(block("ffmpeg"), "")


@pytest.mark.parametrize("manifest", [
    WITHOUT_FFMPEG, REMOTE, REMOTE.replace(f"tag: {OUR_FFMPEG}", "tag: n8.0.1"),
    REMOTE.replace("https://github.com/FFmpeg/FFmpeg.git", "https://example.invalid/other.git"),
], ids=["gone", "back", "back-older", "back-in-another-shape"])
def test_ffmpeg_is_compared_with_ffmpeg_not_flathub(manifest, monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, manifest)
    assert module.main() == 0, capsys.readouterr().err
    assert "release of FFmpeg itself (compared with FFmpeg, not Flathub)" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["luajit", "libass", "libplacebo", "hwdata", "libdisplay-info", "mpv", "deno"])
def test_any_other_missing_module_is_unknown(name, monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, WITHOUT_FFMPEG.replace(block(name), ""))
    assert module.main() == 2
    out = capsys.readouterr()
    assert "UNKNOWN" in out.err and not out.out


def test_our_own_manifest_must_still_have_ffmpeg(tmp_path, monkeypatch, capsys):
    module = checker()
    path = tmp_path / "manifest.yml"
    path.write_text(LOCAL.replace(block("ffmpeg"), ""), encoding="utf-8")
    monkeypatch.setattr(module, "OURS", path)
    calls = http(monkeypatch, module)
    assert module.main() == 2 and not calls
    assert "Missing monitored modules: ffmpeg" in capsys.readouterr().err


def test_highest_point_release_of_our_branch_counts(monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, WITHOUT_FFMPEG, ffmpeg=refs(
        "n9.0", "n9.0.100", "n9.0.99", OUR_FFMPEG, "n9.0.101-rc1", "n9.0-dev", "n9.0.102-dev", "n9.1.5", "n9.01"))
    assert module.main() == 1
    out = capsys.readouterr().out
    assert f"**ffmpeg**: we use '{OUR_FFMPEG}', the latest n9.0 release of FFmpeg itself is 'n9.0.100'" in out
    assert "not Flathub" in out


@pytest.mark.parametrize("answer", [
    [], refs("n9.0-dev", "n9.0.3-rc1", "n8.0.1"), {"message": "Not Found"}, ["n9.0.2"], [{"ref": 5}],
])
def test_useless_ffmpeg_tag_answer_is_unknown(answer, monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, WITHOUT_FFMPEG, ffmpeg=answer)
    assert module.main() == 2
    out = capsys.readouterr()
    assert "UNKNOWN" in out.err and "ffmpeg" in out.err and not out.out


def test_nested_monitored_duplicate_is_unknown(monkeypatch, capsys):
    module = checker()
    libass = re.search(r"  - name: libass\b.*?(?=\n  - )", REMOTE, re.DOTALL).group()
    nested = "\n".join(("    " + line) if line else line for line in libass.splitlines())
    remote = REMOTE + "\n  - name: helper\n    modules:\n" + nested + "\n"
    http(monkeypatch, module, remote)
    assert module.main() == 2
    assert "Duplicate monitored module: libass" in capsys.readouterr().err


def module_file(block: str) -> str:
    """A top-level modules entry as a standalone module file (column 0, like Flathub's modules/*.yaml)."""
    lines = block.splitlines()
    return "\n".join([lines[0][4:]] + [line[4:] for line in lines[1:]]) + "\n"


def test_included_module_files_with_nested_modules_are_followed(monkeypatch, capsys):
    """Flathub's layout since 11/2026: the manifest includes modules/mpv.yaml, which nests the
    libraries (some of them nested again) and includes modules/ffmpeg.yaml and LuaJIT itself."""
    module = checker()
    blocks = {name: re.search(rf"  - name: {name}\b.*?(?=\n  - |\Z)", REMOTE, re.DOTALL).group().rstrip()
              for name in module.MODULES}
    luajit = blocks["luajit"]
    tag = re.search(r"        tag: (\S+)", luajit).group(1)
    commit = re.search(r"        commit: (\S+)", luajit).group(1)

    def indent(text, by):
        return "\n".join((" " * by + line) if line else line for line in text.splitlines())

    hwdata = indent(blocks["hwdata"], 4)
    display = blocks["libdisplay-info"] + "\n    modules:\n" + hwdata
    mpv = module_file(blocks["mpv"] + "\n    modules:\n      - ../shared-modules/luajit/luajit.json\n"
                      + "\n".join(indent(blocks[n], 4) for n in ("libass", "libplacebo"))
                      + "\n      - ffmpeg.yaml\n" + indent(display, 4))
    deno = module_file("  - name: yt-dlp-ejs\n    sources:\n      - type: file\n        path: x.whl\n"
                       "    modules:\n" + indent(blocks["deno"], 4))
    remote = re.sub(r"(?ms)^modules:\n.*", "modules:\n  - modules/mpv.yaml\n  - modules/yt-dlp.yaml\n", REMOTE)
    files = {"modules/mpv.yaml": mpv, "modules/ffmpeg.yaml": module_file(blocks["ffmpeg"]),
             "modules/yt-dlp.yaml": deno}
    calls = http(monkeypatch, module, remote, included={
        "name": "luajit", "sources": [{"type": "git", "url": "https://github.com/openresty/luajit2.git",
                                       "tag": tag, "commit": commit}],
    })
    served = module.urllib.request.urlopen

    def urlopen(request, timeout):
        for path, text in files.items():
            if request.full_url == f"{module.RAW}/{PARENT}/{path}":
                calls.append(request.full_url)
                return io.BytesIO(text.encode())
        return served(request, timeout)

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
    assert module.main() == 0, capsys.readouterr().err
    assert "match" in capsys.readouterr().out
    assert sum(PARENT in c and "/modules/" in c for c in calls) == 3


@pytest.mark.parametrize("include", ["../etc/passwd.yaml", "/abs/mpv.yaml", "modules/x.sh", "other/mpv.yaml"])
def test_include_outside_the_module_files_is_unknown(include, monkeypatch, capsys):
    module = checker()
    http(monkeypatch, module, REMOTE + f"\n  - {include}\n")
    assert module.main() == 2
    assert "UNKNOWN" in capsys.readouterr().err


def workflow_script(step):
    import textwrap

    source = (ROOT / ".github/workflows/flatpak-upstream.yml").read_text(encoding="utf-8")
    block = re.search(r"      - name: " + re.escape(step) + r"\n(.*?)(?=\n      -|\Z)", source, re.DOTALL).group(1)
    return textwrap.dedent(block.split("        run: |\n", 1)[1])


def bash():
    import os
    import shutil

    executable = Path("C:/Program Files/Git/bin/bash.exe") if os.name == "nt" else None
    if executable and executable.is_file():
        return str(executable)
    executable = shutil.which("bash")
    if not executable:
        pytest.skip("Bash is required to exercise the GitHub workflow shell")
    return executable


@pytest.mark.parametrize("code,status,success", [(0, "match", True), (1, "different", True), (2, "unknown", False)])
def test_workflow_separates_unknown_from_real_version_difference(tmp_path, code, status, success):
    import os
    import subprocess

    output = tmp_path / "output"
    script = f"python3() {{ return {code}; }}\n" + workflow_script("Compare with Flathub's io.mpv.Mpv")
    result = subprocess.run(
        [bash(), "--noprofile", "--norc", "-e", "-c", script], cwd=tmp_path,
        env=os.environ | {"GITHUB_OUTPUT": output.as_posix()}, check=False, capture_output=True, text=True,
    )
    assert (result.returncode == 0) is success, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8").strip() == f"result={status}"
    source = (ROOT / ".github/workflows/flatpak-upstream.yml").read_text(encoding="utf-8")
    assert "if: steps.check.outputs.result == 'different'" in source


@pytest.mark.parametrize("response,exit_code,success,creates", [
    ("", 7, False, False), ("not-a-number", 0, False, False),
    ("1", 0, True, False), ("0", 0, True, True),
])
def test_issue_lookup_errors_do_not_masquerade_as_existing_issue(tmp_path, response, exit_code, success, creates):
    import os
    import subprocess

    calls = tmp_path / "calls"
    (tmp_path / "report.md").write_text("fixture version differences\n", encoding="utf-8")
    script = (
        "gh() {\n"
        '  if [ "$1 $2" = "issue list" ]; then\n'
        f"    printf '%s' '{response}'\n    return {exit_code}\n"
        "  fi\n"
        '  printf "%s\\n" "$*" >> "$TEST_GH_CALLS"\n'
        "}\n"
    ) + workflow_script("Open a reminder issue")
    result = subprocess.run(
        [bash(), "--noprofile", "--norc", "-e", "-c", script], cwd=tmp_path,
        env=os.environ | {"GITHUB_REPOSITORY": "test/repo", "TITLE": "fixture reminder",
                          "TEST_GH_CALLS": calls.as_posix()}, check=False, capture_output=True, text=True,
    )
    assert (result.returncode == 0) is success, result.stdout + result.stderr
    assert (calls.exists() and "issue create" in calls.read_text()) is creates
    if not success:
        assert "already exists" not in result.stdout



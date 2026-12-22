# SPDX-License-Identifier: GPL-3.0-or-later
"""Build and CI helpers: update grouping, python-deps artifact, ldconfig, upstream reminder, metainfo."""
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_upstream import bash, workflow_script

ROOT = Path(__file__).resolve().parents[1]


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_dependabot_groups_updates_but_not_the_pinned_lxml():
    config = text(".github/dependabot.yml")
    pip, actions = config.split("package-ecosystem: github-actions")
    assert re.search(r'groups:\n +python:\n +patterns: \["\*"\]\n +exclude-patterns:.*\n +- lxml\b', pip)
    assert "groups:" in actions


def test_stale_python_deps_are_offered_without_write_access():
    workflow = text(".github/workflows/tests.yml")
    assert "generate-python-deps.py" in workflow and "name: flatpak-python-deps" in workflow
    assert "contents: read" in workflow and not re.search(r"^\s+[\w-]+: write\b", workflow, re.MULTILINE)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ELF bundle")
def test_prune_bundle_finds_ldconfig_outside_the_path(tmp_path, monkeypatch):
    """A normal Debian user has no /sbin in PATH; the build must not stop after PyInstaller."""
    spec = importlib.util.spec_from_file_location("prune", ROOT / "packaging/prune-bundle.py")
    prune = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prune)
    monkeypatch.setenv("PATH", str(tmp_path))
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    prune.main(bundle)
    assert not re.search(r"\$\(ldconfig ", text("packaging/build-appimage.sh"))


# the step's own script with a shell function in place of gh (as tests/test_upstream.py does)
FAKE_GH = """gh() {
  echo "$1 $2" >> calls
  case "$2" in
    list) if [ -f posted ]; then case "$*" in *length*) echo 1 ;; *) echo 7 ;; esac; else echo 0; fi ;;
    view) cat posted ;;
    create|comment) for last; do :; done; cat "$last" >> posted ;;
  esac
}
"""


def test_upstream_reminder_is_updated_when_the_report_changes(tmp_path):
    script = FAKE_GH + workflow_script("Open a reminder issue")
    env = os.environ | {"GITHUB_REPOSITORY": "test/repo", "TITLE": "fixture reminder"}

    def run(report):
        (tmp_path / "report.md").write_text(report, encoding="utf-8")
        (tmp_path / "calls").write_text("", encoding="utf-8")
        subprocess.run([bash(), "--noprofile", "--norc", "-e", "-c", script], cwd=tmp_path, env=env,
                       check=True, capture_output=True, timeout=20)
        return (tmp_path / "calls").read_text(encoding="utf-8").splitlines()

    assert run("ffmpeg 9.0.2\n") == ["issue list", "issue create"]
    assert run("ffmpeg 9.0.2\n") == ["issue list", "issue list", "issue view"]  # nothing new: stay quiet
    assert run("ffmpeg 9.0.3\n") == ["issue list", "issue list", "issue view", "issue comment"]
    assert run("ffmpeg 9.0.3\n") == ["issue list", "issue list", "issue view"]


def test_release_needs_a_metainfo_entry_for_its_version():
    version = re.search(r'__version__ = "(.+?)"', text("multichat/__init__.py")).group(1)
    newest = re.search(r'<release version="(.+?)"', text("packaging/io.github.Corrgan.MultiChat.metainfo.xml")).group(1)
    assert newest == version
    assert r'grep -qF "<release version=\"$V\""' in text(".github/workflows/build.yml")

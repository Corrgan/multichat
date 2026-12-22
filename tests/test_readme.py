# SPDX-License-Identifier: GPL-3.0-or-later
"""What the README tells users to install and to expect."""
from pathlib import Path

import pytest

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")


def test_names_the_oldest_javascript_runtimes_yt_dlp_takes():
    runtimes = pytest.importorskip("yt_dlp.utils._jsruntime")
    node, deno = (cls.MIN_SUPPORTED_VERSION for cls in (runtimes.NodeJsRuntime, runtimes.DenoJsRuntime))
    assert f"Node.js ≥ {node[0]}" in README
    assert f"Deno ≥ {deno[0]}.{deno[1]}" in README
    # Debian and Ubuntu package an older Node.js: no install line may suggest it is enough
    assert "apt install libmpv2 nodejs" not in README

def test_says_which_follows_are_shown():
    assert "Follows aren't part of the chat" not in README
    assert "Twitch follows" in README and "YouTube subscribers" in README

# SPDX-License-Identifier: GPL-3.0-or-later
"""build.yml: a release only comes from a pushed tag, and a running release build is not cancelled."""
import re
from pathlib import Path

import pytest

WORKFLOW = (Path(__file__).resolve().parents[1] / ".github/workflows/build.yml").read_text(encoding="utf-8")


def evaluate(expression: str, event: str, ref: str) -> bool:
    """The few GitHub expression operators these two settings use, evaluated for one kind of run."""
    python = expression.replace("&&", " and ").replace("||", " or ")
    python = re.sub(r"!(?!=)", " not ", python)
    python = python.replace("github.event_name", repr(event)).replace("github.ref_type",
                                                                      repr("tag" if "/tags/" in ref else "branch"))
    python = python.replace("github.ref", repr(ref))
    return bool(eval(python.strip(), {"__builtins__": {}}, {"startsWith": str.startswith, "true": True, "false": False}))


def setting(pattern: str) -> str:
    value = re.search(pattern, WORKFLOW, re.MULTILINE).group(1).strip()
    return value.removeprefix("${{").removesuffix("}}").strip()


@pytest.mark.parametrize("event, ref, releases", [
    ("push", "refs/tags/v1.6", True),
    ("workflow_dispatch", "refs/tags/v1.6", False),  # "Run workflow" on a tag builds artifacts only
    ("workflow_dispatch", "refs/heads/main", False),
    ("pull_request", "refs/pull/1/merge", False),
])
def test_release_only_for_a_pushed_tag(event, ref, releases):
    condition = setting(r"^  release:\n(?:    .*\n)*?    if: (.+)$")
    assert evaluate(condition, event, ref) is releases


@pytest.mark.parametrize("event, ref, cancels", [
    ("push", "refs/tags/v1.6", False),
    ("workflow_dispatch", "refs/heads/main", True),
    ("pull_request", "refs/pull/1/merge", True),
])
def test_running_release_is_not_cancelled(event, ref, cancels):
    assert evaluate(setting(r"^  cancel-in-progress: (.+)$"), event, ref) is cancels


def test_manual_runs_do_not_share_the_release_group():
    """Even without cancel-in-progress, a newer run replaces a *pending* one of the same group."""
    group = setting(r"^  group: (.+)$")
    assert "github.event_name" in group and "github.ref" in group

"""Load GitHub YAML (workflows, dependabot.yml) with string `on` keys."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

PINNED_ACTION_RE = re.compile(
    r"^(?P<action>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)@(?P<sha>[0-9a-f]{40})$"
)


def is_pinned_action(uses: object, expected_action: str | None = None) -> bool:
    """Return True when *uses* pins a 40-hex commit SHA (optionally for *expected_action*)."""
    if not isinstance(uses, str):
        return False
    match = PINNED_ACTION_RE.fullmatch(uses)
    if match is None:
        return False
    return expected_action is None or match.group("action") == expected_action


def load_github_yaml(path: Path) -> dict:
    """Parse *path* with SafeLoader and restore the `on` key.

    PyYAML 1.1 treats `on` as boolean True; GitHub Actions keys are strings.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    if True in data and "on" not in data:
        data["on"] = data.pop(True)
    return data

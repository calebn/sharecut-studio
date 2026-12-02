"""Committed pstack bake-in: never Fast, never xhigh/max effort."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PSTACK_RELATIVE = (".cursor/rules/pstack-models.mdc",)
_FORBIDDEN_EFFORT = frozenset({"fast", "xhigh", "max"})
_SHARED_PROSE = ("AGENTS.md", ".agents/README.md", ".agents/skills/sharecut-poteto")
_TIER_WORDS = re.compile(
    r"\b(?:haiku|sonnet|fable)\b|\bclaude-opus\b|\bopus(?=\s+(?:seat|judge|tier|model)s?\b)",
    re.IGNORECASE,
)


def _pstack_text() -> str:
    return (ROOT / PSTACK_RELATIVE[0]).read_text(encoding="utf-8")


def _role_slugs(text: str) -> list[str]:
    slugs: list[str] = []
    in_frontmatter = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "---":
            in_frontmatter = not in_frontmatter
            continue
        if in_frontmatter or not stripped or stripped.startswith("#"):
            continue
        _role, sep, values = line.partition(":")
        assert sep, f"expected role line with a colon: {line!r}"
        slugs.extend(part.strip() for part in values.split(",") if part.strip())
    return slugs


def test_pstack_models_file_has_budget_and_swarm() -> None:
    text = _pstack_text()
    assert "description: pstack per-role model choices (overrides skill defaults)" in text
    assert "alwaysApply: true" in text
    assert "# budget: medium (high)" in text
    assert "swarm workers: grok-4.7-high" in text


def _tracked(*pathspecs: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", *pathspecs],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [path for path in out.split("\0") if path]


def test_only_cursor_tracks_a_pstack_models_file() -> None:
    assert _tracked("*pstack-models*") == [".cursor/rules/pstack-models.mdc"]


def test_shared_prose_names_no_models() -> None:
    slugs = set(_role_slugs(_pstack_text()))
    assert "grok-4.7-high" in slugs
    files = _tracked(*_SHARED_PROSE)
    assert {"AGENTS.md", ".agents/README.md", ".agents/skills/sharecut-poteto/SKILL.md"} <= set(
        files
    )
    hits: list[str] = []
    for rel in files:
        text = (ROOT / rel).read_text(encoding="utf-8")
        hits += [f"{rel}: {slug}" for slug in sorted(slugs) if slug in text]
        hits += [f"{rel}: {m.group(0)}" for m in _TIER_WORDS.finditer(text)]
    assert hits == []


def test_tier_pattern_flags_models_not_the_opus_codec() -> None:
    flagged = ["Opus judge", "claude-opus-5-5", "a sonnet seat", "haiku"]
    allowed = ["ext: opus", "Export Opus audio at 64 kbps"]
    assert [s for s in flagged if _TIER_WORDS.search(s)] == flagged
    assert [s for s in allowed if _TIER_WORDS.search(s)] == []


def test_pstack_models_forbid_fast_xhigh_max_effort() -> None:
    for slug in _role_slugs(_pstack_text()):
        tokens = set(slug.split("-"))
        forbidden = sorted(tokens & _FORBIDDEN_EFFORT)
        assert forbidden == [], f"{slug} uses forbidden effort {forbidden}"
        assert "-fast" not in slug


def test_cursor_pstack_models_is_tracked_not_gitignored() -> None:
    tracked = subprocess.run(
        [
            "git",
            "-C",
            str(ROOT),
            "check-ignore",
            "--no-index",
            "-q",
            "--",
            ".cursor/rules/pstack-models.mdc",
        ],
        check=False,
    )
    assert tracked.returncode == 1
    ignored = subprocess.run(
        [
            "git",
            "-C",
            str(ROOT),
            "check-ignore",
            "--no-index",
            "-q",
            "--",
            ".cursor/not-pstack.json",
        ],
        check=False,
    )
    assert ignored.returncode == 0

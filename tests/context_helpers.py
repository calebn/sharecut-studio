"""The transcript context of a bare folder of YAML files, for tests."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from podcast_mcp.project.transcript_context import (
    TranscriptContext,
    context_over_files,
    context_to_dict,
)


def read_files(workspace: Path, *, defaults: Mapping[str, Any] | None = None) -> TranscriptContext:
    """What the files of ``workspace`` alone say."""
    return context_over_files(workspace, {}, defaults=defaults)


def write_files(ctx: TranscriptContext, workspace: Path) -> Path:
    """Write the episode's ``transcript_context.yaml`` so the files alone read as ``ctx``."""
    path = workspace / "transcript_context.yaml"
    path.unlink(missing_ok=True)
    held = _differences(dict(context_to_dict(ctx)), dict(context_to_dict(read_files(workspace))))
    held["vocabulary_revision"] = ctx.vocabulary_revision
    path.write_text(yaml.safe_dump(held, sort_keys=False), encoding="utf-8")
    return path


def _differences(full: dict[str, Any], lower: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in full.items():
        if isinstance(value, dict) and isinstance(lower.get(key), dict):
            if nested := _differences(value, lower[key]):
                out[key] = nested
        elif key not in lower or lower[key] != value:
            out[key] = value
    return out

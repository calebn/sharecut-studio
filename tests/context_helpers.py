"""The transcript context of a bare folder of YAML files, for tests."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.project.transcript_context import TranscriptContext, context_over_files


def read_files(workspace: Path, *, defaults: Mapping[str, Any] | None = None) -> TranscriptContext:
    """What the files of ``workspace`` alone say."""
    return context_over_files(workspace, {}, defaults=defaults)

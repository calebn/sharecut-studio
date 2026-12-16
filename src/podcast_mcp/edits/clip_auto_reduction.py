"""Per-clip automatic audio reduction baseline guard."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import StrictBool

from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedError


@dataclass(frozen=True)
class ClipAutoReductionBaseline:
    """Saved auto_reduction flag captured when a clip edit began."""

    auto_reduction: StrictBool


class ClipAutoReductionChangedError(CodedError, ValueError):
    code = "clip_auto_reduction_changed"


def require_clip_auto_reduction_baseline(
    project: EpisodeProject, clip_id: str, expected: ClipAutoReductionBaseline
) -> None:
    """Refuse the mutation before writing if ``clip_id`` is missing or differs from ``expected``."""
    clip = next((item for item in project.clips if item.id == clip_id), None)
    if clip is None or clip.auto_reduction != expected.auto_reduction:
        raise ClipAutoReductionChangedError(
            "This clip changed. Nothing was saved. Toggle auto reduction again."
        )

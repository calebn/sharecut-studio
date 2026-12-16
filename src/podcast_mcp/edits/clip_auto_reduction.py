"""Per-clip automatic audio reduction baseline guard and clip helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import StrictBool

from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.coded_error import CodedError, CodedValueError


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


def clip_auto_reduction_payload(clip: Clip) -> dict[str, bool]:
    """Emit ``{"auto_reduction": False}`` only while automatic reduction is bypassed."""
    return {} if clip.auto_reduction else {"auto_reduction": False}


def clip_copy_extras(clip: Clip) -> dict[str, Any]:
    """Optional bleed fields preserved in range clipboard extracts."""
    extras: dict[str, Any] = clip_auto_reduction_payload(clip)
    if clip.bleed_restore is not None:
        extras["bleed_restore"] = clip.bleed_restore.model_dump(mode="json")
    return extras


def pasted_auto_reduction(
    raw: dict[str, Any],
    index: int,
    error_cls: type[Exception],
) -> bool:
    """Validate optional ``auto_reduction`` on a pasted extract (defaulting to True)."""
    value = raw.get("auto_reduction", True)
    if not isinstance(value, bool):
        raise error_cls(
            "paste_bad_extract", f"extract {index} has an invalid auto_reduction {value!r}"
        )
    return value


def set_clip_auto_reduction(
    project: EpisodeProject,
    clip_id: str,
    auto_reduction: bool,
    summarize: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Enable or bypass automatic track bleed reduction on one clip."""
    clip = next((c for c in project.clips if c.id == clip_id), None)
    if not clip:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    clip.auto_reduction = bool(auto_reduction)
    return summarize(project, operation="set_clip_auto_reduction", affected_tracks=[clip.track_id])

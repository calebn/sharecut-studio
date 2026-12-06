"""Document-sync ducking adapter; domain planning lives in ``edits/ducking.py``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from typing_extensions import TypedDict

from podcast_mcp.edits.ducking import (
    DuckingPlans as DuckingPlans,
)
from podcast_mcp.edits.ducking import (
    DuckingTrackPlan as DuckingTrackPlan,
)
from podcast_mcp.edits.ducking import (
    SegmentLibrary as SegmentLibrary,
)
from podcast_mcp.edits.ducking import (
    plan_ducking as plan_ducking,
)
from podcast_mcp.edits.ducking import (
    select_targets as select_targets,
)
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.util.coded_error import CodedValueError

DUCKING_TIMING_KEYS = frozenset(
    {"attack_sec", "hold_sec", "release_sec", "min_gap_sec", "min_speech_sec"}
)


class DuckingTimingOverrides(TypedDict, total=False):
    """Validated optional ducking timing overrides."""

    attack_sec: float
    hold_sec: float
    release_sec: float
    min_gap_sec: float
    min_speech_sec: float


def validate_ducking_timing(timing: object) -> DuckingTimingOverrides:
    """Validate optional ducking timing overrides and drop ``None`` values."""
    if timing is None:
        return {}
    if not isinstance(timing, Mapping):
        raise CodedValueError(
            "timing must be an object with optional attack_sec, hold_sec, release_sec, "
            "min_gap_sec, min_speech_sec keys.",
            code="ducking_bad_param",
        )
    unknown = sorted(set(timing) - DUCKING_TIMING_KEYS)
    if unknown:
        allowed = ", ".join(sorted(DUCKING_TIMING_KEYS))
        raise CodedValueError(
            f"Unknown ducking timing key(s): {', '.join(unknown)}. Allowed keys: {allowed}.",
            code="ducking_bad_param",
        )
    cleaned: dict[str, object] = {}
    for key, value in timing.items():
        if value is None:
            continue
        if isinstance(value, bool):
            raise CodedValueError(
                f"Ducking timing {key!r} must be a number, not a boolean.",
                code="ducking_bad_param",
            )
        cleaned[str(key)] = value
    return cast(DuckingTimingOverrides, cleaned)


def check_plan_token(plans: DuckingPlans, expected: str | None) -> None:
    if expected is not None and expected != plans.token:
        raise DocumentConflictError(
            "The project changed since this ducking was planned, so nothing was applied. "
            "Run a dry run again and apply the new plan."
        )

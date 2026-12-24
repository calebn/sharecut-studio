"""The timing map a copied clip carries on the clipboard, so a paste plays in sync (#1449)."""

from __future__ import annotations

from typing import Any

from podcast_mcp.edits.paste_values import (
    PASTE_EDGE_TOLERANCE_SEC,
    PasteRejectedError,
    paste_number,
)
from podcast_mcp.models import Clip
from podcast_mcp.models.clip_timing import MAX_TIMING_STEPS, ClipTiming, QuietSpan, TimingStep


def clip_timing_payload(clip: Clip) -> dict[str, Any]:
    """``{"timing": {"steps": [{"at", "delta_sec"}], "drift_ppm"?}}`` for a clip that has a map."""
    if clip.timing is None:
        return {}
    steps = [{"at": step.at, "delta_sec": step.delta_sec} for step in clip.timing.steps]
    drift = {"drift_ppm": clip.timing.drift_ppm} if clip.timing.drift_ppm else {}
    return {"timing": {"steps": steps, **drift}}


def _pasted_step(raw: dict[str, Any], index: int) -> TimingStep:
    at, delta = paste_number(raw, "at", index), paste_number(raw, "delta_sec", index)
    # The clipboard leaves the certified quiet span out. A skip lies inside it.
    quiet = QuietSpan(start_s=at, end_s=at - delta) if delta < 0 else None
    return TimingStep(at=at, delta_sec=delta, quiet=quiet)


def pasted_timing(
    raw: dict[str, Any],
    index: int,
    source: tuple[float, float],
    relative_start: float,
    duration: float,
) -> ClipTiming | None:
    """The timing map of a pasted extract; refused when it does not fit what was copied."""
    value = raw.get("timing")
    if value is None:
        return None
    try:
        steps = value["steps"]
        if len(steps) > MAX_TIMING_STEPS:
            raise PasteRejectedError(
                "paste_bad_extract", f"extract {index} has more than {MAX_TIMING_STEPS} steps"
            )
        drift = paste_number(value, "drift_ppm", index) if "drift_ppm" in value else 0.0
        timing = ClipTiming(steps=[_pasted_step(step, index) for step in steps], drift_ppm=drift)
        timing.validate_within(*source)
        end = timing.timeline_end(relative_start, *source)
    except PasteRejectedError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise PasteRejectedError(
            "paste_bad_extract", f"extract {index} has an invalid timing map"
        ) from exc
    if end > duration + PASTE_EDGE_TOLERANCE_SEC:
        raise PasteRejectedError(
            "paste_bad_range", f"extract {index} plays past the {duration} s that were copied"
        )
    return timing

from __future__ import annotations

from enum import StrEnum
from typing import Any

from podcast_mcp.engines.mute_regions import same_region_span
from podcast_mcp.engines.session_timeline import map_timeline_spans_over_clips
from podcast_mcp.models import Clip, ClipOffSpeakerMuteRegion, FadeCurve


class MuteOwnership(StrEnum):
    ORDINARY = "ordinary"
    OFF_SPEAKER = "off_speaker"


def nonempty_off_speaker_regions_payload(clip: Clip) -> dict[str, Any]:
    return (
        {
            "off_speaker_mute_regions": [
                r.model_dump(mode="json") for r in clip.off_speaker_mute_regions
            ]
        }
        if clip.off_speaker_mute_regions
        else {}
    )


def nonzero_gain_payload(clip: Clip) -> dict[str, Any]:
    return {"gain_db": clip.gain_db} if clip.gain_db else {}


def nonlinear_fade_curves_payload(clip: Clip) -> dict[str, Any]:
    return {
        key: curve.value
        for key, curve in (
            ("fade_in_curve", clip.fade_in_curve),
            ("fade_out_curve", clip.fade_out_curve),
        )
        if curve is not FadeCurve.LINEAR
    }


def off_speaker_source_regions(
    clip: Clip, start: float, end: float
) -> list[ClipOffSpeakerMuteRegion]:
    spans = map_timeline_spans_over_clips([clip], [(start, end)], merge_gap=0.0)
    if not spans:
        return []
    bounds = ClipOffSpeakerMuteRegion(start_s=float(spans[0][0]), end_s=float(spans[-1][1]))
    # Reuse a previously saved exact bounding region so its Restore still owns the write.
    if len(spans) == 1 or bounds in clip.off_speaker_mute_regions:
        return [bounds]
    # Separate regions cannot encode an outer fade already in progress at a skip.
    first_piece_end = float(spans[0][1])
    last_piece_start = float(spans[-1][0])
    if (
        first_piece_end < bounds.start_s + bounds.fade_out_ms / 1000
        or last_piece_start > bounds.end_s - bounds.fade_in_ms / 1000
    ):
        return [bounds]
    return [
        ClipOffSpeakerMuteRegion(
            start_s=float(lo),
            end_s=float(hi),
            fade_out_ms=bounds.fade_out_ms if index == 0 else 0,
            fade_in_ms=bounds.fade_in_ms if index == len(spans) - 1 else 0,
        )
        for index, (lo, hi) in enumerate(spans)
    ]


def add_off_speaker_mute(clip: Clip, region: ClipOffSpeakerMuteRegion) -> bool:
    if region in clip.off_speaker_mute_regions:
        return False
    clip.off_speaker_mute_regions = sorted(
        [*clip.off_speaker_mute_regions, region.model_copy(deep=True)],
        key=lambda r: (r.start_s, r.end_s, r.fade_out_ms, r.fade_in_ms),
    )
    return True


def remove_off_speaker_mute(clip: Clip, start_s: float, end_s: float) -> bool:
    """Drop the region spanning ``[start_s, end_s]`` (within 1 ms); neighbours stay whole."""
    kept = [
        r
        for r in clip.off_speaker_mute_regions
        if not same_region_span(r.start_s, r.end_s, start_s, end_s)
    ]
    if len(kept) == len(clip.off_speaker_mute_regions):
        return False
    clip.off_speaker_mute_regions = kept
    return True

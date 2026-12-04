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


def off_speaker_source_spans(clip: Clip, start: float, end: float) -> list[tuple[float, float]]:
    spans = [
        (float(lo), float(hi))
        for lo, hi in map_timeline_spans_over_clips([clip], [(start, end)], merge_gap=0.0)
    ]
    if len(spans) > 1:
        # An exact preexisting bounding region owns its Restore; nested writes would survive it.
        bounds = (spans[0][0], spans[-1][1])
        if (
            ClipOffSpeakerMuteRegion(start_s=bounds[0], end_s=bounds[1])
            in clip.off_speaker_mute_regions
        ):
            return [bounds]
    return spans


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

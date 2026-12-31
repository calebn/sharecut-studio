"""Mutes that hand the sound of one recording from one lane of a speaker split to another."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from podcast_mcp.edits.timeline_ops import mute_room_tone_fill
from podcast_mcp.engines.mute_regions import add_source_mute, merge_mute_regions, spans_touch
from podcast_mcp.engines.split_lanes import nominal_mute_span
from podcast_mcp.models import Clip, ClipMuteRegion, EpisodeProject
from podcast_mcp.models.timeline import MUTE_FADE_MS
from podcast_mcp.util.intervals import subtract_intervals

_EPS = 1e-9
_LEAST_SEC = 1e-6

Span = tuple[float, float]


def hand_over_mute(span: Span, duration: float, fade_ms: int) -> ClipMuteRegion:
    """A mute whose fades are centred on the span's edges; none at the media's ends."""
    half = fade_ms / 2000.0
    start, end = span
    at_start, at_end = start <= _EPS, end >= duration - _EPS
    return ClipMuteRegion(
        start_s=start if at_start else max(0.0, start - half),
        end_s=end if at_end else end + half,
        fade_out_ms=0 if at_start else fade_ms,
        fade_in_ms=0 if at_end else fade_ms,
    )


def _lowered_leftovers(region: ClipMuteRegion, span: Span, fade_ms: int) -> list[ClipMuteRegion]:
    """A lowered region minus ``span``: each piece keeps its gain and original edge fades."""
    return [
        region.model_copy(
            update={
                "start_s": lo,
                "end_s": hi,
                "fade_out_ms": region.fade_out_ms if lo <= region.start_s + _EPS else fade_ms,
                "fade_in_ms": region.fade_in_ms if hi >= region.end_s - _EPS else fade_ms,
            }
        )
        for lo, hi in subtract_intervals([(region.start_s, region.end_s)], [span])
        if hi > lo + _EPS
    ]


def open_span(
    project: EpisodeProject, clip: Clip, span: Span, duration: float, fade_ms: int
) -> None:
    """Open ``span`` in ``clip``: what is left of a mute over it ends in a hand-over fade."""
    hole = hand_over_mute(span, duration, fade_ms)
    kept: list[ClipMuteRegion] = []
    for region in clip.mute_regions:
        if region.end_s <= hole.start_s + _EPS or region.start_s >= hole.end_s - _EPS:
            kept.append(region)
            continue
        if region.gain_db is not None:
            kept += _lowered_leftovers(region, span, fade_ms)
            continue
        whole = nominal_mute_span(region)
        for left in subtract_intervals([whole], [span]):
            if left[1] <= left[0] + _EPS:
                continue
            update = hand_over_mute(left, duration, fade_ms).model_dump(exclude={"fill", "gain_db"})
            # The end away from the hole stays as it was.
            if left[0] == whole[0]:
                update |= {"start_s": region.start_s, "fade_out_ms": region.fade_out_ms}
            if left[1] == whole[1]:
                update |= {"end_s": region.end_s, "fade_in_ms": region.fade_in_ms}
            if region.fill is not None:
                update["fill"] = mute_room_tone_fill(project, clip, *left) or region.fill
            kept.append(region.model_copy(update=update))
    clip.mute_regions = merge_mute_regions(kept)


def close_span(clip: Clip, span: Span, duration: float, fade_ms: int) -> None:
    """Mute ``span`` in ``clip``, also past its edges where a mute that :func:`open_span` cut
    goes on there: dragging the edge out then plays what the lane plays elsewhere."""
    region = hand_over_mute(span, duration, fade_ms)
    if not add_source_mute(clip, region) and any(
        spans_touch(r.start_s, r.end_s, region.start_s, region.end_s) for r in clip.mute_regions
    ):
        clip.mute_regions = merge_mute_regions([*clip.mute_regions, region])


def quieted(
    clips: Iterable[Clip], spans: Sequence[Span]
) -> list[tuple[Clip, list[ClipMuteRegion]]]:
    """What each of ``clips`` plays lowered or silent within ``spans`` of the recording.

    A mute that goes on past a span is cut there. Its other part, or the hand-over, joins it.
    """
    found: list[tuple[Clip, list[ClipMuteRegion]]] = []
    for clip in clips:
        soft: list[ClipMuteRegion] = []
        hard: list[ClipMuteRegion] = []
        for region in clip.mute_regions:
            lowered = region.gain_db is not None
            lo, hi = (region.start_s, region.end_s) if lowered else nominal_mute_span(region)
            cut_ms = 0 if lowered else MUTE_FADE_MS
            for start, end in spans:
                if min(hi, end) - max(lo, start) <= _LEAST_SEC:
                    continue
                update: dict[str, float] = {}
                if lo < start - _LEAST_SEC:
                    update |= {"start_s": start, "fade_out_ms": cut_ms}
                if hi > end + _LEAST_SEC:
                    update |= {"end_s": end, "fade_in_ms": cut_ms}
                (soft if lowered else hard).append(region.model_copy(update=update))
        if soft or hard:
            found.append((clip, [*soft, *hard]))
    return found


def add_mutes(clip: Clip, regions: Iterable[ClipMuteRegion]) -> None:
    for region in regions:
        add_source_mute(clip, region)

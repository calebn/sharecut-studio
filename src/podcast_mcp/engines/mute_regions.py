"""Clip-local mute-in-place spans (source-media seconds).

Applied MUTE decisions write ``Clip.mute_regions`` instead of rippling. Render
fades the clip out over the start of each region and back in over its end, at the
region's own fade lengths, and lays the region's room-tone ``fill`` under it
(digital silence without one), so timeline length is unchanged.

Only muting and unmuting move a region's edges. A clip cut through a region (split,
trim, roll, ripple delete, partial copy) keeps the region whole, past its own source
edges, so each piece stays silent up to the cut and fades only where the region does.
A trim keeps even a region its clip no longer overlaps: render ignores the part outside
the window, and extending the edge back plays the mute again. A roll gives both clips
over one recording the union of their regions, so a mute the join crosses stays silent.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import replace
from itertools import pairwise
from typing import Any, TypeVar

from podcast_mcp.engines.audio import MuteEnvelope, MuteSampleEnvelope
from podcast_mcp.engines.dragged_clips import RecordingTranscripts
from podcast_mcp.engines.ranges import subtract_ranges_from_intervals
from podcast_mcp.engines.session_timeline import map_timeline_spans_over_clips
from podcast_mcp.engines.split_lanes import (
    given_away,
    part_on_lane,
    recording_lanes,
    split_for_track,
)
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    ClipMuteRegion,
    EpisodeProject,
    FadeCurve,
    RoomToneFill,
    Transcript,
)
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.intervals import HalfOpenIntervalIndex

REGION_TOUCH_SEC = 1e-6
_BORROW_SLACK_SEC = 0.01

_RangeMute = TypeVar("_RangeMute", bound=ClipMuteRegion)


def range_mute_regions(
    clip: Clip,
    start: float,
    end: float,
    region_type: type[_RangeMute],
    existing: Sequence[_RangeMute],
) -> list[_RangeMute]:
    # Plan the same boundaries the ordinary writer and its Restore receipt will keep.
    merge_gap = REGION_TOUCH_SEC if region_type is ClipMuteRegion else 0.0
    spans = map_timeline_spans_over_clips([clip], [(start, end)], merge_gap=merge_gap)
    if not spans:
        return []
    bounds = region_type(start_s=float(spans[0][0]), end_s=float(spans[-1][1]))
    # Keep existing Restore ownership and fades that cannot be split at a skip.
    if len(spans) == 1 or bounds in existing:
        return [bounds]
    if (
        spans[0][1] < bounds.start_s + bounds.fade_out_ms / 1000
        or spans[-1][0] > bounds.end_s - bounds.fade_in_ms / 1000
    ):
        return [bounds]
    return [
        region_type(
            start_s=float(lo),
            end_s=float(hi),
            fade_out_ms=bounds.fade_out_ms if index == 0 else 0,
            fade_in_ms=bounds.fade_in_ms if index == len(spans) - 1 else 0,
        )
        for index, (lo, hi) in enumerate(spans)
    ]


def _linear_gain(region: ClipMuteRegion) -> float:
    """Gain a region holds: 0 for a mute, 10**(dB/20) for a lowered span."""
    return 0.0 if region.gain_db is None else math.pow(10.0, region.gain_db / 20.0)


def _with_span(region: ClipMuteRegion, start: float, end: float) -> ClipMuteRegion:
    return region.model_copy(update={"start_s": start, "end_s": end})


def sample_mute_envelopes(
    envelopes: Sequence[MuteEnvelope],
    duration: float,
    sample_rate: int,
    *,
    source_start: float = 0.0,
    origin: int = 0,
) -> tuple[MuteSampleEnvelope, ...]:
    return tuple(
        envelope.samples(sample_rate, source_start=source_start, origin=origin)
        for envelope in envelopes
        if envelope.end > envelope.start + 1e-6 and envelope.end > 0 and envelope.start < duration
    )


def _envelopes(regions: Sequence[ClipMuteRegion], origin: float) -> list[MuteEnvelope]:
    """``regions`` as envelopes from ``origin`` that never overlap: the quietest region counts.

    Regions of one gain that touch are one envelope, which fades out as the first does and back
    in as the last does. Between two gains only the quieter one fades, from gain to gain and not
    by way of full level, so every sample has one gain whatever the regions' fills.
    """
    ordered = sorted(regions, key=lambda r: (r.start_s, r.end_s))
    fade_out: dict[tuple[float, float], int] = {}
    fade_in: dict[tuple[float, float], int] = {}
    for region in ordered:
        fade_out.setdefault((region.start_s, _linear_gain(region)), region.fade_out_ms)
        fade_in.setdefault((region.end_s, _linear_gain(region)), region.fade_in_ms)
    held: list[MuteEnvelope] = []
    active: list[ClipMuteRegion] = []
    begun = 0
    for start, end in pairwise(sorted({at for r in ordered for at in (r.start_s, r.end_s)})):
        while begun < len(ordered) and ordered[begun].start_s <= start:
            active.append(ordered[begun])
            begun += 1
        active = [region for region in active if region.end_s > start]
        if not active:
            continue
        gain = min(map(_linear_gain, active))
        last = held[-1] if held else None
        if last is not None and last.gain == gain and start - last.end <= REGION_TOUCH_SEC:
            held[-1] = replace(last, end=end)
        else:
            held.append(MuteEnvelope(start, end, 0.0, 0.0, gain))
    out: list[MuteEnvelope] = []
    for index, envelope in enumerate(held):
        start, end, gain = envelope.start, envelope.end, envelope.gain
        left = held[index - 1] if index else None
        right = held[index + 1] if index + 1 < len(held) else None
        before = left.gain if left and start - left.end <= REGION_TOUCH_SEC else 1.0
        after = right.gain if right and right.start - end <= REGION_TOUCH_SEC else 1.0
        out.append(
            MuteEnvelope(
                start - origin,
                end - origin,
                fade_out.get((start, gain), 0) / 1000.0 if before > gain else 0.0,
                fade_in.get((end, gain), 0) / 1000.0 if after > gain else 0.0,
                gain,
                before,
                after,
            )
        )
    return out


def mute_regions_overlapping(
    regions: list[ClipMuteRegion],
    src_start: float,
    src_end: float,
) -> list[ClipMuteRegion]:
    """``regions`` that overlap ``[src_start, src_end)``, whole, for a clip over that range."""
    return merge_mute_regions(
        [r for r in regions if r.end_s > src_start + 1e-9 and r.start_s < src_end - 1e-9]
    )


def merge_mute_regions(regions: list[ClipMuteRegion]) -> list[ClipMuteRegion]:
    """Coalesce overlapping/adjacent source spans that share a fill.

    A merged region fades out as its first part does and back in as its last does.
    """
    if not regions:
        return []
    ordered = sorted(regions, key=lambda r: (r.start_s, r.end_s))
    merged: list[ClipMuteRegion] = [ordered[0]]
    for region in ordered[1:]:
        prev = merged[-1]
        if (
            region.fill == prev.fill
            and region.gain_db == prev.gain_db
            and region.start_s <= prev.end_s + REGION_TOUCH_SEC
        ):
            last = region if region.end_s > prev.end_s else prev
            merged[-1] = prev.model_copy(
                update={"end_s": last.end_s, "fade_in_ms": last.fade_in_ms}
            )
        else:
            merged.append(region)
    return merged


def _mute_region_row(region: ClipMuteRegion) -> dict[str, Any]:
    row: dict[str, Any] = {
        "start_s": float(region.start_s),
        "end_s": float(region.end_s),
        "fade_out_ms": region.fade_out_ms,
        "fade_in_ms": region.fade_in_ms,
    }
    if region.fill is not None:
        row["fill"] = region.fill.model_dump()
    if region.gain_db is not None:
        row["gain_db"] = region.gain_db
    return row


def mute_regions_payload(regions: Sequence[ClipMuteRegion]) -> list[dict[str, Any]]:
    """Sorted region dicts (span, fades, optional fill) for hashes, list_clips, paste."""
    if not regions:
        return []
    if len(regions) == 1:
        return [_mute_region_row(regions[0])]
    return sorted(
        (_mute_region_row(r) for r in regions),
        key=lambda row: (row["start_s"], row["end_s"]),
    )


def _without_span(regions: list[ClipMuteRegion], start: float, end: float) -> list[ClipMuteRegion]:
    """``regions`` minus ``[start, end)``; each remaining piece keeps its fill and fades."""
    return [
        _with_span(region, s, e)
        for region in regions
        for s, e in subtract_ranges_from_intervals([(region.start_s, region.end_s)], [(start, end)])
    ]


def add_source_mute(clip: Clip, region: ClipMuteRegion) -> bool:
    """Mute ``region`` (source-media seconds, with its fill and fades) in ``clip``.

    The new span replaces whatever fill an existing region had under it.
    """
    if not mute_regions_overlapping([region], clip.source_start, clip.source_end):
        return False
    kept = _without_span(clip.mute_regions, region.start_s, region.end_s)
    clip.mute_regions = merge_mute_regions([*kept, region])
    return True


def muted_source_spans(project: EpisodeProject) -> dict[str, list[ClipMuteRegion]]:
    """Authored hard-mute spans for acoustic planning; Restore does not veto detection."""
    by_track: dict[str, list[ClipMuteRegion]] = {}
    for clip in project.clips:
        by_track.setdefault(clip.track_id, []).extend(
            ClipMuteRegion(start_s=r.start_s, end_s=r.end_s)
            for r in clip.mute_regions
            if r.gain_db is None
        )
    return {
        track_id: merge_mute_regions(regions) for track_id, regions in by_track.items() if regions
    }


REGION_MATCH_SEC = 1e-3


def same_region_span(a_start: float, a_end: float, b_start: float, b_end: float) -> bool:
    """True when two source spans are the same region within :data:`REGION_MATCH_SEC`."""
    return abs(a_start - b_start) <= REGION_MATCH_SEC and abs(a_end - b_end) <= REGION_MATCH_SEC


def spans_touch(a_start: float, a_end: float, b_start: float, b_end: float) -> bool:
    """True when two source spans overlap or abut within :data:`REGION_TOUCH_SEC`."""
    return a_start <= b_end + REGION_TOUCH_SEC and a_end >= b_start - REGION_TOUCH_SEC


def source_span_is_muted(regions: Sequence[ClipMuteRegion], start: float, end: float) -> bool:
    """True when merged ``regions`` fully cover ``[start, end)`` (within 1 ms)."""
    return any(r.start_s <= start + 1e-3 and r.end_s >= end - 1e-3 for r in regions)


def subtract_source_mute(clip: Clip, start: float, end: float) -> bool:
    """Remove overlap of ``[start, end)`` from ``clip.mute_regions``."""
    if end <= start + 1e-9 or not clip.mute_regions:
        return False
    remaining = _without_span(clip.mute_regions, start, end)
    if remaining == clip.mute_regions:
        return False
    clip.mute_regions = remaining
    return True


def mute_spans_for_source_window(
    clip: Clip,
    src_start: float,
    src_end: float,
    extra: Sequence[ClipMuteRegion] = (),
) -> tuple[MuteEnvelope, ...]:
    """Intersecting mute envelopes relative to ``src_start``; endpoints stay unclipped.

    ``extra`` regions (e.g. ignored-word spans, #633) are merged in without being
    written to ``clip.mute_regions``.
    """
    window = src_end - src_start
    envelopes = _envelopes([*clip.mute_regions, *extra], src_start)
    return tuple(e for e in envelopes if e.end > 0 and e.start < window)


def room_tone_fills_for_source_window(
    clip: Clip, src_start: float, src_end: float
) -> tuple[tuple[MuteEnvelope, RoomToneFill], ...]:
    """``clip``'s filled mutes that intersect the window, relative to ``src_start``.

    Endpoints stay unclipped, as in :func:`mute_spans_for_source_window`, so the fill
    fades in and out across the region's own fades.
    """
    window = src_end - src_start
    return tuple(
        (env, region.fill)
        for region in clip.mute_regions
        if region.fill is not None
        for env in _envelopes([region], src_start)
        if env.end > 0 and env.start < window
    )


def _ignored_spans(transcripts: Iterable[Transcript]) -> list[tuple[float, float]]:
    """The ignored words' source spans, with those that a cut archived: the rest stays silent."""
    return [
        (word.start, word.end)
        for transcript in transcripts
        for word in (*transcript.words, *(entry.word for entry in transcript.archived_words))
        if word.ignored and word.end > word.start
    ]


class IgnoredWordRegions:
    """Ignored-word spans (#633) per clip, computed at render time.

    Read-only: nothing is written to ``clip.mute_regions``. The unclamped span list
    is built once per ``(track_id, source_id)`` transcript, so looping over C clips
    of one source costs O(W + C·k) rather than O(C·W). A clip that was dragged to another
    lane keeps the ignored words of the lane it was recorded on. The lanes of a speaker split
    play one recording, so each is also silent in its part of a sibling's ignored word.
    """

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self._transcripts = RecordingTranscripts(project)
        self._raw: dict[tuple[str, str | None], list[ClipMuteRegion]] = {}
        self._borrowed: dict[str, dict[str, list[ClipMuteRegion]]] = {}

    def _raw_for(self, track_id: str, source_id: str | None) -> list[ClipMuteRegion]:
        key = (track_id, source_id)
        cached = self._raw.get(key)
        if cached is None:
            transcripts = self._transcripts.of_recording(track_id, source_id)
            spans = _ignored_spans(transcripts)
            lanes = recording_lanes(self._project, track_id)
            if lanes and source_id in self._project.equivalent_source_ids(track_id, None):
                for lane in lanes:
                    theirs = self._transcripts.of_recording(lane, None)
                    # A clip dragged here from ``lane`` has its words already.
                    if lane != track_id and not any(
                        t is own for own in transcripts for t in theirs
                    ):
                        said = _ignored_spans(theirs)
                        spans += part_on_lane(self._project, track_id, lane, said) if said else []
            regions = [ClipMuteRegion(start_s=start, end_s=end) for start, end in spans]
            cached = self._raw.setdefault(key, regions)
        return cached

    def raw_for_source(self, track_id: str, source_id: str | None) -> list[ClipMuteRegion]:
        return self._raw_for(track_id, source_id)

    def for_clip(self, clip: Clip) -> list[ClipMuteRegion]:
        """Ignored spans for ``clip``'s transcript that overlap its source range."""
        lo = clip.source_start + 1e-9
        hi = clip.source_end - 1e-9
        indexed: (
            dict[tuple[str, str | None], tuple[list[ClipMuteRegion], HalfOpenIntervalIndex | None]]
            | None
        ) = self.__dict__.get("_indexed")
        if indexed is None:
            indexed = self.__dict__["_indexed"] = {}
        key = (clip.track_id, clip.source_id)
        cached = indexed.get(key)
        if cached is not None:
            raw, idx = cached
        else:
            raw = self._raw_for(clip.track_id, clip.source_id)
            idx = HalfOpenIntervalIndex.build((r.start_s, r.end_s) for r in raw) if raw else None
            indexed[key] = (raw, idx)
        if idx is None:
            return []
        upper = bisect_left(idx.starts, hi)
        if upper == 0 or idx.max_ends[upper - 1] <= lo:
            return []
        lower = bisect_right(idx.max_ends, lo, 0, upper)
        if idx.ends_nondecreasing:
            ordinals = idx.ordinals[lower:upper]
        elif upper - lower == 1:
            ordinals = (idx.ordinals[lower],)
        else:
            ends = idx.ends
            idx_ordinals = idx.ordinals
            ordinals = tuple(idx_ordinals[i] for i in range(lower, upper) if ends[i] > lo)
        if not ordinals:
            return []
        if len(ordinals) == 1:
            return [raw[ordinals[0]]]
        return merge_mute_regions([raw[i] for i in ordinals])

    def for_render(self, clip: Clip) -> list[ClipMuteRegion]:
        """What a render silences besides ``clip.mute_regions``: :meth:`for_clip`, and the audio
        beside the clip that a blend borrows where another lane of a speaker split has it.

        A clip cut after the split has no mute for what lies past its edges.
        """
        return [*self.for_clip(clip), *self._lane_borrowed(clip.track_id).get(clip.id, ())]

    def silences(self, track_id: str, source_id: str | None) -> bool:
        """Whether :meth:`for_render` has something for a clip of this recording on the track."""
        return bool(self._raw_for(track_id, source_id) or self._lane_borrowed(track_id))

    def _lane_borrowed(self, track_id: str) -> dict[str, list[ClipMuteRegion]]:
        found = self._borrowed.get(track_id)
        if found is None:
            found = self._borrowed[track_id] = _given_beside_blends(self._project, track_id)
        return found


def _given_beside_blends(project: EpisodeProject, track_id: str) -> dict[str, list[ClipMuteRegion]]:
    """By clip id, the hand-over mutes past the edges of a split lane's crossfaded clips."""
    split = split_for_track(project, track_id)
    if split is None or track_id not in recording_lanes(project, track_id):
        return {}
    clips = sorted(
        (c for c in project.clips if c.track_id == track_id), key=lambda c: c.timeline_start
    )
    joins = [pair for pair in pairwise(clips) if pair[1].join_in_mode is ClipJoinMode.CROSSFADE]
    if not joins:
        return {}
    given = given_away(split, track_id)
    starts, ends = [r.start_s for r in given], [r.end_s for r in given]
    own = project.equivalent_source_ids(track_id, None)
    found: dict[str, list[ClipMuteRegion]] = {}
    for left, right in joins:
        # A blend borrows half its length on each side, at least one step of it.
        reach = max(left.fade_out_ms, right.fade_in_ms) / 2000.0 + _BORROW_SLACK_SEC
        after = given[
            bisect_left(starts, left.source_end) : bisect_left(starts, left.source_end + reach)
        ]
        before = given[
            bisect_right(ends, right.source_start - reach) : bisect_right(ends, right.source_start)
        ]
        for clip, regions in ((left, after), (right, before)):
            if regions and clip.source_id in own:
                found.setdefault(clip.id, []).extend(regions)
    return found


def ignored_word_regions(project: EpisodeProject) -> IgnoredWordRegions:
    """Return a shared :class:`IgnoredWordRegions` inside a ``frozen_state`` block."""
    return frozen(
        ("ignored_word_regions", id(project)),
        lambda: IgnoredWordRegions(project),
        keep=project,
    )


def nonzero_gain_payload(clip: Clip) -> dict[str, Any]:
    """Return clip gain payload only when non-zero so zero-gain hashes stay compact."""
    return {"gain_db": clip.gain_db} if clip.gain_db else {}


def nonlinear_fade_curves_payload(clip: Clip) -> dict[str, Any]:
    """Return clip fade curves only when non-linear."""
    if clip.fade_in_curve is FadeCurve.LINEAR and clip.fade_out_curve is FadeCurve.LINEAR:
        return {}
    out: dict[str, Any] = {}
    if clip.fade_in_curve is not FadeCurve.LINEAR:
        out["fade_in_curve"] = clip.fade_in_curve.value
    if clip.fade_out_curve is not FadeCurve.LINEAR:
        out["fade_out_curve"] = clip.fade_out_curve.value
    return out

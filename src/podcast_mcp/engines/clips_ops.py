"""Clip join geometry, crossfade borrow rules, and clip-operation facade."""

from __future__ import annotations

import math
import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from itertools import pairwise
from operator import attrgetter
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import alignment_key, mute_regions, split_lanes
from podcast_mcp.engines import clips_ranges as _ranges
from podcast_mcp.engines import clips_trim_roll as _trim_roll
from podcast_mcp.engines.clips_ranges import (
    RangeEdgeFade as RangeEdgeFade,
)
from podcast_mcp.engines.clips_ranges import (
    clip_clear_of_range as clip_clear_of_range,
)
from podcast_mcp.engines.clips_ranges import (
    clip_split_origin as clip_split_origin,
)
from podcast_mcp.engines.clips_ranges import (
    move_clips as move_clips,
)
from podcast_mcp.engines.clips_ranges import (
    pin_clip_source_id as pin_clip_source_id,
)
from podcast_mcp.engines.clips_ranges import (
    place_clips_at as place_clips_at,
)
from podcast_mcp.engines.clips_ranges import (
    shell_copy_clip as shell_copy_clip,
)
from podcast_mcp.engines.clips_ranges import (
    shift_clips_timeline as shift_clips_timeline,
)
from podcast_mcp.engines.clips_ranges import (
    split_micro_fade_ms as split_micro_fade_ms,
)
from podcast_mcp.engines.clips_ranges import (
    update_timeline_duration as update_timeline_duration,
)
from podcast_mcp.engines.clips_trim_roll import (
    _MIN_CLIP_SPAN_SEC as _MIN_CLIP_SPAN_SEC,
)
from podcast_mcp.engines.clips_trim_roll import (
    StepStop as StepStop,
)
from podcast_mcp.engines.clips_trim_roll import (
    _validate_edge,
)
from podcast_mcp.engines.clips_trim_roll import (
    clip_index as clip_index,
)
from podcast_mcp.engines.clips_trim_roll import (
    no_legal_range_message as no_legal_range_message,
)
from podcast_mcp.engines.clips_trim_roll import (
    previous_clip as previous_clip,
)
from podcast_mcp.engines.clips_trim_roll import (
    recording_key as recording_key,
)
from podcast_mcp.engines.clips_trim_roll import (
    step_limit_stop as step_limit_stop,
)
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import Clip, ClipJoinMode, EditMode, EpisodeProject
from podcast_mcp.util.batch_scope import _frozen, frozen
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.contracts import contract_constant

JOIN_GAP_TOLERANCE_SEC: float = contract_constant(
    "join-length-limits.json", "join_gap_tolerance_sec"
)
"""Largest timeline gap (seconds) between neighbouring clips still treated as a join."""


def new_clip_id() -> str:
    return f"clip_{uuid.uuid4().hex[:8]}"


_TIMELINE_START = attrgetter("timeline_start")


def _clips_by_track(project: EpisodeProject) -> dict[str, list[Clip]]:
    def build() -> dict[str, list[Clip]]:
        grouped: dict[str, list[Clip]] = {}
        for clip in project.clips:
            grouped.setdefault(clip.track_id, []).append(clip)
        for track_clips in grouped.values():
            track_clips.sort(key=_TIMELINE_START)
        return grouped

    return frozen(("clips_by_track", id(project)), build, keep=project)


def clips_for_track(project: EpisodeProject, track_id: str) -> list[Clip]:
    if _frozen.get() is not None:
        return list(_clips_by_track(project).get(track_id, ()))
    return sorted(
        (c for c in project.clips if c.track_id == track_id),
        key=_TIMELINE_START,
    )


def clips_for_track_readonly(project: EpisodeProject, track_id: str) -> list[Clip]:
    """Return ``track_id``'s timeline-sorted clips without copying inside ``frozen_state``."""
    if _frozen.get() is not None:
        return _clips_by_track(project).get(track_id) or []
    return sorted(
        (c for c in project.clips if c.track_id == track_id),
        key=_TIMELINE_START,
    )


def clips_abut(left: Clip, right: Clip) -> bool:
    """True when ``right`` starts within :data:`JOIN_GAP_TOLERANCE_SEC` of ``left``'s end.

    The single join rule shared by clip editing, audio audit and rendering. Overlaps
    (negative gaps) also count as abutting.
    """
    return right.timeline_start - left.timeline_end <= JOIN_GAP_TOLERANCE_SEC


def clips_touch(left: Clip, right: Clip) -> bool:
    """True when ``right`` starts at or before ``left``'s end, to within float noise.

    Render plays every gap as silence (#2496), so only a seam with no gap can blend: a
    crossfade across a gap would have to move audio to close it.
    """
    return right.timeline_start - left.timeline_end <= SPAN_EPS_S


def abutting_pairs(clips: Sequence[Clip]) -> list[tuple[Clip, Clip]]:
    """Neighbouring ``(left, right)`` pairs of timeline-sorted ``clips`` that form a join."""
    return [(left, right) for left, right in pairwise(clips) if clips_abut(left, right)]


SPLICE_SOURCE_EPS_SEC = 1e-4
"""Smallest source discontinuity (seconds) between neighbouring clips that counts as a splice."""


def is_splice(left: Clip, right: Clip) -> bool:
    """True when ``right`` does not resume where ``left`` stopped in the source.

    A split clip (continuous source) is not a splice; a cut, a ripple delete or a
    clip moved in from another source is. The single rule shared by join QA and
    the audition context.
    """
    if left.source_id != right.source_id:
        return True
    return abs(float(right.source_start) - float(left.source_end)) >= SPLICE_SOURCE_EPS_SEC


def splice_joins(clips: Sequence[Clip]) -> list[tuple[Clip, Clip]]:
    """Neighbouring ``(left, right)`` pairs of timeline-sorted ``clips`` whose source is discontinuous."""
    return [(left, right) for left, right in pairwise(clips) if is_splice(left, right)]


JOIN_INSTANT_EPS_SEC = 1e-3
"""Clip edges within this many timeline seconds of each other sit on one join instant."""


def clip_edges_at(
    project: EpisodeProject, timeline_sec: float, edge: str
) -> dict[str, Clip | None]:
    """Per dialogue track, the clip whose ``in`` (start) or ``out`` (end) edge sits at ``timeline_sec``.

    A session-wide cut (ripple) leaves an edge on every track at the same instant; a
    track-local punch leaves one on its own track only. ``None`` marks a track without
    an edge there.
    """
    from podcast_mcp.util.tracks import dialogue_track_ids

    _validate_edge(edge)
    return {
        tid: next(
            (
                c
                for c in clips_for_track(project, tid)
                if abs((c.timeline_start if edge == "in" else c.timeline_end) - timeline_sec)
                <= JOIN_INSTANT_EPS_SEC
            ),
            None,
        )
        for tid in dialogue_track_ids(project)
    }


def is_session_join(project: EpisodeProject, timeline_sec: float, edge: str) -> bool:
    """True when every dialogue track has a clip edge at ``timeline_sec``."""
    edges = clip_edges_at(project, timeline_sec, edge)
    return bool(edges) and all(c is not None for c in edges.values())


def set_track_clips(project: EpisodeProject, track_id: str, clips: list[Clip]) -> None:
    track = project.track_by_id(track_id)
    previous = clips_for_track(project, track_id)
    if track is not None and (clips or previous):
        track.timeline_empty = not clips
    entries = project.meta.ingest_alignment
    if track is not None and entries:
        old_ids = {clip.id for clip in previous}
        for original in previous:
            entry = entries.get(alignment_key.ingest_alignment_key(track, original, per_clip=True))
            if entry is None or entry.align_method != "manual":
                continue
            for clip in clips:
                if (
                    clip.id not in old_ids
                    and clip.source_id == original.source_id
                    and clip.source_start >= original.source_start - 1e-9
                    and clip.source_end <= original.source_end + 1e-9
                ):
                    entries.setdefault(
                        alignment_key.ingest_alignment_key(track, clip, per_clip=True),
                        entry.model_copy(),
                    )
    project.clips = [c for c in project.clips if c.track_id != track_id] + clips


def split_clip_at(
    clip: Clip, timeline_time: float, *, defaults: EffectiveConfig
) -> tuple[Clip, Clip]:
    """Split clip at session timeline position.

    The two new inner edges get only :func:`split_micro_fade_ms`, clamped to each piece's
    length; the outer edges keep the clip's fades and curves.
    """
    return _ranges.split_clip_at(clip, timeline_time, defaults=defaults, new_id=new_clip_id)


def _cut_timeline_range_from_clips(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
    ripple: bool,
) -> list[Clip]:
    return _ranges.cut_timeline_range_from_clips(
        clips,
        timeline_start,
        timeline_end,
        defaults=defaults,
        ripple=ripple,
        new_id=new_clip_id,
    )


def remove_timeline_range_from_clips(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
) -> list[Clip]:
    """Remove [timeline_start, timeline_end) from clip list; ripple subsequent clips."""
    return _cut_timeline_range_from_clips(
        clips, timeline_start, timeline_end, defaults=defaults, ripple=True
    )


def slice_timeline_range_from_clips(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
) -> list[Clip]:
    """Copies of the material :func:`remove_timeline_range_from_clips` takes out of the range.

    A clip that crosses an edge is split exactly as the removal splits it. Timeline starts are
    relative to ``timeline_start``, so the slice can be placed at any seam.
    """
    return _ranges.slice_timeline_range_from_clips(
        clips, timeline_start, timeline_end, defaults=defaults, new_id=new_clip_id
    )


def punch_timeline_range_from_clips(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
) -> list[Clip]:
    """Remove audio in [timeline_start, timeline_end) but keep timeline length.

    Leaves a silence hole so peer tracks stay aligned (no ripple shift).
    """
    return _cut_timeline_range_from_clips(
        clips, timeline_start, timeline_end, defaults=defaults, ripple=False
    )


def extract_clips_in_timeline_range(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    edge_fade: RangeEdgeFade,
) -> list[Clip]:
    """Return new clip copies for content in [timeline_start, timeline_end).

    A range end inside a clip is a new edge. With :meth:`RangeEdgeFade.cut` that edge gets
    the cut's linear fade, clamped to the piece (and a fade join on the in edge), instead of
    the clip's own fade from its far edge. :meth:`RangeEdgeFade.keep_clip_fades` copies the
    clip's fades as they are, except a crossfade's that the range leaves out.
    ``gui/web/src/edit/selectionClipboard.ts`` ``extractClipsInRange`` follows the same rule.
    """
    return _ranges.extract_clips_in_timeline_range(
        clips, timeline_start, timeline_end, edge_fade=edge_fade, new_id=new_clip_id
    )


def source_duration_sec(project: EpisodeProject, clip: Clip) -> float | None:
    """Length of the recording ``clip`` plays: its source's, else its track media's; ``None`` if unmeasured."""
    if clip.source_id is not None:
        source = project.source_by_id(clip.source_id)
        if source is None:
            raise CodedValueError(
                f"unknown source recording {clip.source_id!r}", code="clip_source_missing"
            )
        return float(source.duration_sec) if source.duration_sec is not None else None
    track = project.track_by_id(clip.track_id)
    if track is None or track.media is None or track.media.duration_sec is None:
        return None
    return float(track.media.duration_sec)


def trim_edge_limits(
    project: EpisodeProject, clip: Clip, edge: str, mode: EditMode
) -> tuple[float, float]:
    """Source range ``(lo, hi)`` a clip's ``in`` or ``out`` edge may move to.

    Expansion stops at the neighbouring clip's source on the same track (and at the
    media end when known); contraction keeps ``_MIN_CLIP_SPAN_SEC`` of the clip. A gap
    trim moves only this edge, so it also stops at the next clip on the timeline (out) or the
    previous clip's end or timeline 0 (in), measured at the rate a drifting recorder plays.
    """
    _validate_edge(edge)
    track_clips = clips_for_track(project, clip.track_id)
    duration = source_duration_sec(project, clip) if edge == "out" else None
    return _trim_roll.trim_edge_limits(
        project, clip, edge, mode, track_clips=track_clips, duration=duration
    )


CrossfadeBlocked = Literal["not_abutting", "no_fade_out", "no_fade_in", "no_headroom"]


def _authored_block_reason(left: Clip, right: Clip) -> CrossfadeBlocked | None:
    if not clips_touch(left, right):
        return "not_abutting"
    if left.fade_out_ms <= 0:
        return "no_fade_out"
    if right.fade_in_ms <= 0:
        return "no_fade_in"
    return None


def crossfade_block_reason(
    left: Clip, right: Clip, project: EpisodeProject
) -> CrossfadeBlocked | None:
    """Why a crossfade-mode join renders as a plain fade/cut, or ``None`` when it blends.

    ``no_headroom`` means the recordings have no room to borrow from at the seam
    (or a length is unmeasured), so render plays the fades. ``None`` for a join
    that is not in crossfade mode.
    """
    if right.join_in_mode != ClipJoinMode.CROSSFADE:
        return None
    reason = _authored_block_reason(left, right)
    if reason is None and crossfade_borrow_sec(project, left, right) <= 0:
        return "no_headroom"
    return reason


def uses_crossfade_join(prev: Clip, clip: Clip) -> bool:
    return (
        clip.join_in_mode == ClipJoinMode.CROSSFADE and _authored_block_reason(prev, clip) is None
    )


def crossfade_ms_at_join(left: Clip, right: Clip) -> int:
    """Overlap (ms) render uses at the join, ``0`` when it is not a crossfade."""
    if not uses_crossfade_join(left, right):
        return 0
    vals = [left.fade_out_ms, right.fade_in_ms]
    return max(min(vals), max(vals) // 2)


_MutedSpan = tuple[float, float, str | None]


class MuteIndex:
    """Where a recording is silent on a lane, for the room a blend may borrow beside a join.

    The lanes of a speaker split count as the one recording they play. A hand-over between them
    leaves it the audio, on another lane, and every other mute counts on each of them. So they
    all borrow the same, and their blends sum to the one the recording had before the split.
    """

    def __init__(
        self, project: EpisodeProject, *, ignored: mute_regions.IgnoredWordRegions | None = None
    ) -> None:
        self._project = project
        self._ignored = (
            ignored if ignored is not None else mute_regions.ignored_word_regions(project)
        )
        self._spans: dict[tuple[str, str | None], list[_MutedSpan]] = {}
        for clip in project.clips:
            for r in clip.mute_regions:
                self._spans.setdefault((clip.track_id, clip.source_id), []).append(
                    (r.start_s, r.end_s, clip.id)
                )
        self._sorted: dict[tuple[str, str | None], tuple[list[float], list[_MutedSpan], float]] = {}
        self._aliases: dict[tuple[str, str | None], frozenset[str | None]] = {}

    def _muted(self, track_id: str, source_id: str | None) -> list[_MutedSpan]:
        return [
            *self._spans.get((track_id, source_id), ()),
            *(
                (r.start_s, r.end_s, None)
                for r in self._ignored.raw_for_source(track_id, source_id)
            ),
        ]

    def _across_split(
        self, track_id: str, source_id: str | None, spans: list[_MutedSpan]
    ) -> list[_MutedSpan]:
        lanes = split_lanes.recording_lanes(self._project, track_id)
        if not lanes:
            return spans
        own = split_lanes.own_silence(self._project, track_id)
        found = [(lo, hi, owner) for start, end, owner in spans for lo, hi in own((start, end))]
        if source_id is not None:
            return found
        clips = [c for c in self._project.clips if c.source_id is None and c.track_id in lanes]
        at = {_place(clip): clip.id for clip in clips if clip.track_id == track_id}
        twins = {clip.id: at.get(_place(clip)) for clip in clips}
        for lane in lanes:
            if lane != track_id:
                own = split_lanes.own_silence(self._project, lane)
                found += [
                    (lo, hi, twins.get(owner) if owner is not None else None)
                    for start, end, owner in self._muted(lane, None)
                    for lo, hi in own((start, end))
                ]
        return found

    def _group(
        self, track_id: str, source_id: str | None
    ) -> list[tuple[list[float], list[_MutedSpan], float]]:
        key = (track_id, source_id)
        if (aliases := self._aliases.get(key)) is None:
            aliases = self._aliases[key] = self._project.equivalent_source_ids(
                track_id, source_id
            ) | {source_id}
        groups = []
        for sid in aliases:
            if (built := self._sorted.get((track_id, sid))) is None:
                spans = self._muted(track_id, sid)
                if None in aliases:
                    spans = self._across_split(track_id, sid, spans)
                spans.sort(key=lambda span: (span[0], span[1]))
                built = self._sorted[(track_id, sid)] = (
                    [sp[0] for sp in spans],
                    spans,
                    max((sp[1] - sp[0] for sp in spans), default=0.0) + 2 * _EDGE_TOUCH_SEC,
                )
            groups.append(built)
        return groups

    def room_after(self, clip: Clip, reach: float) -> float:
        edge = clip.source_end
        room = math.inf
        for starts, spans, longest in self._group(clip.track_id, clip.source_id):
            for i in range(bisect_left(starts, edge - longest), len(spans)):
                start, end, owner = spans[i]
                if start > edge + reach:
                    break
                if owner == clip.id and abs(end - edge) <= _EDGE_TOUCH_SEC:
                    room = 0.0
                elif end > edge:
                    room = min(room, 0.0 if start <= edge else start - edge)
        return room

    def room_before(self, clip: Clip, reach: float) -> float:
        edge = clip.source_start
        room = math.inf
        for starts, spans, longest in self._group(clip.track_id, clip.source_id):
            lo = bisect_left(starts, edge - reach - longest)
            for i in range(lo, bisect_right(starts, edge + _EDGE_TOUCH_SEC)):
                start, end, owner = spans[i]
                if owner == clip.id and abs(start - edge) <= _EDGE_TOUCH_SEC:
                    room = 0.0
                elif start < edge and end >= edge - reach:
                    room = min(room, 0.0 if end >= edge else edge - end)
        return room


def _place(clip: Clip) -> tuple[float, float, float]:
    return round(clip.source_start, 6), round(clip.source_end, 6), round(clip.timeline_start, 6)


def mute_index(project: EpisodeProject) -> MuteIndex:
    return frozen(("mute_index", id(project)), lambda: MuteIndex(project), keep=project)


_EDGE_TOUCH_SEC = 0.001
_BORROW_STEP_SEC = 0.005
_MIN_BLEND_SEC = 0.020
_BLEND_SLACK_SEC = 1e-9
_BLEND_FIT_MARGIN_SEC = 1e-4
_MAX_BLEND_SEC = 30.0


def crossfade_borrow_limit_sec(overlap_ms: int) -> float:
    """Most a join can borrow per side before recording and mute limits apply."""
    return max(overlap_ms / 2000.0, _BORROW_STEP_SEC)


def _gap_room(project: EpisodeProject, left: Clip, right: Clip) -> float:
    """Room a cut's removed span leaves each side to borrow: half the source gap.

    ``left`` and ``right`` of one recording with ``right`` starting past where
    ``left`` ends (a cut took the span between) may each borrow at most half of
    it, so the two borrowed spans never overlap and no removed audio plays
    twice. Contiguous clips (a split, gap under ``SPLICE_SOURCE_EPS_SEC``), a
    right clip that starts before the left ends, and clips of different
    recordings have no such cap (``inf``).
    """
    if left.track_id != right.track_id:
        return math.inf
    if left.source_id != right.source_id and right.source_id not in (
        project.equivalent_source_ids(left.track_id, left.source_id)
    ):
        return math.inf
    raw_gap = float(right.source_start) - float(left.source_end)
    if raw_gap < SPLICE_SOURCE_EPS_SEC:  # the raw comparison ``is_splice`` makes, before rounding
        return math.inf
    return round(raw_gap, 6) / 2.0


def crossfade_borrow_sec(
    project: EpisodeProject, left: Clip, right: Clip, index: MuteIndex | None = None
) -> float:
    """Seconds each side of a blending join borrows from its recording (half the overlap).

    The blend is centred on the seam: ``left`` plays on past its end and ``right``
    starts before its start, each by this much, so the join adds and removes no
    time on the lane. The borrow shrinks to the room the recordings have beyond
    the two edges (an unmeasured recording has none) and to a quarter of either
    clip, so the two joins of a short clip never meet. Across a cut in one
    recording (``right`` starts past ``left``'s end) it is also capped at half
    the removed span, so no removed audio is heard twice; a gap too small to
    leave a 20 ms blend plays the stored fades. A right clip inside the left one
    has nothing to fade away from, and where the clips overlap the borrow stops at
    the left clip's start, so the blend never outlasts the left audio. A right clip that
    ends past the left one by less than the borrow cannot hold the blend, so the borrow
    stops short of that distance. A blend longer than ``_MAX_BLEND_SEC`` (ffmpeg's
    ``acrossfade`` takes at most 60 s) does not blend and plays as a cut or fade. ``0`` when
    the join does not blend. Pass one ``MuteIndex`` when scanning many joins.
    """
    ms = crossfade_ms_at_join(left, right)
    if ms <= 0 or right.timeline_end <= left.timeline_end + SPAN_EPS_S:
        return 0.0
    try:
        left_total = source_duration_sec(project, left)
        right_total = source_duration_sec(project, right)
    except CodedValueError:
        return 0.0
    if left_total is None or right_total is None:
        return 0.0
    room = min(
        left_total - left.source_end,
        right.source_start,
        (left.source_end - left.source_start) * 0.25,
        (right.source_end - right.source_start) * 0.25,
        _gap_room(project, left, right),
    )
    shared = left.timeline_end - right.timeline_start
    if shared > SPAN_EPS_S:
        room = min(room, right.timeline_start - left.timeline_start - _BLEND_FIT_MARGIN_SEC)
    room = min(room, right.timeline_end - left.timeline_end - _BLEND_FIT_MARGIN_SEC)
    index = index or MuteIndex(project)
    reach = crossfade_borrow_limit_sec(ms)
    room = min(room, index.room_after(left, reach), index.room_before(right, reach))
    if 2 * room + _BLEND_SLACK_SEC < min(ms / 1000.0, _MIN_BLEND_SEC):
        return 0.0
    steps = math.floor(min(reach, room) / _BORROW_STEP_SEC + 1e-9)
    borrow = round(steps * _BORROW_STEP_SEC, 6) if steps >= 1 else 0.0
    if borrow > 0 and 2 * borrow + max(0.0, shared) > _MAX_BLEND_SEC:
        return 0.0
    return borrow


def join_render_fields(
    prev: Clip | None, clip: Clip, project: EpisodeProject, index: MuteIndex | None = None
) -> dict[str, Any]:
    """Effective render of the join into ``clip`` (flat fields for ``list_clips`` rows).

    The fields are what render does given the recordings' lengths:
    ``join_borrow_sec`` (present only while the join blends) is the seconds each
    side borrows and ``join_crossfade_ms`` the overlap that gives (twice it). Where the
    clips overlap on the timeline the rendered blend also spans that shared time; the
    browser adds it to the same fields.
    """
    if prev is None:
        return {
            "join_left_clip_id": None,
            "join_render_mode": None,
            "join_crossfade_ms": 0,
            "join_crossfade_blocked": None,
        }
    blends = clip.join_in_mode == ClipJoinMode.CROSSFADE
    borrow = crossfade_borrow_sec(project, prev, clip, index) if blends else 0.0
    blocked = _authored_block_reason(prev, clip) if blends else None
    if blends and blocked is None and borrow <= 0:
        blocked = "no_headroom"
    overlap_ms = round(borrow * 2000)
    fields: dict[str, Any] = {
        "join_left_clip_id": prev.id,
        "join_render_mode": "crossfade" if blends and blocked is None else clip.join_in_mode.value,
        "join_crossfade_ms": overlap_ms if blocked is None else 0,
        "join_crossfade_blocked": blocked,
    }
    if borrow > 0:
        fields["join_borrow_sec"] = borrow
    return fields


def _same_recording(project: EpisodeProject, first: Clip, second: Clip) -> bool:
    return _trim_roll.same_clip_recording(project, first, second)


def neighbour_clips(
    project: EpisodeProject,
    left_clip_id: str,
    right_clip_id: str,
) -> tuple[Clip, Clip, list[Clip], int]:
    """Resolve ``left``/``right`` as adjacent clips on one track.

    Returns ``(left, right, track_clips, left_index)``; raises ``ValueError`` otherwise.
    """
    return _trim_roll.neighbour_clips(
        project, left_clip_id, right_clip_id, clips_for_track_fn=clips_for_track
    )


def roll_clip_join(
    project: EpisodeProject,
    left_clip_id: str,
    right_clip_id: str,
    delta_sec: float,
) -> tuple[Clip, Clip]:
    """Roll the join between two abutting clips on the same track.

    Both edges move by the same source delta (left ``source_end``, right
    ``source_start``). Clips stay timeline-flush; the pair's total duration is
    unchanged so later clips do not ripple. Cutaway gap size is preserved when
    both edges move equally. Clips over one recording share the union of their mute
    regions, since the join can hand a muted span from one to the other.
    """
    if not math.isfinite(delta_sec):
        raise CodedValueError(
            "delta_sec must be finite. Pass a finite number of seconds.",
            code="delta_sec_not_finite",
        )
    left, right, _, _ = neighbour_clips(project, left_clip_id, right_clip_id)
    lo, hi = roll_join_limits(project, left_clip_id, right_clip_id)
    return _trim_roll.apply_roll_clip_join(project, left, right, lo, hi, delta_sec)


def roll_join_limits(
    project: EpisodeProject, left_clip_id: str, right_clip_id: str
) -> tuple[float, float]:
    """Legal source-clock delta for a roll, shared by UI context and mutation.

    Refuses clips with a gap between them (``roll_needs_abutting_clips``): a roll keeps
    the pair flush, so it would pull the right clip across the gap.
    """
    left, right, track_clips, left_idx = neighbour_clips(project, left_clip_id, right_clip_id)
    touches = clips_touch(left, right)
    if not touches:
        raise CodedValueError(
            "These clips have a gap between them, so there is no join to roll. "
            "Move one clip to touch the other, or trim an edge instead.",
            code="roll_needs_abutting_clips",
        )
    left_duration = source_duration_sec(project, left)
    return _trim_roll.roll_join_limits(
        project,
        left,
        right,
        track_clips,
        left_idx,
        touches=touches,
        left_duration=left_duration,
    )


def roll_step_stop(
    project: EpisodeProject, left_clip_id: str, right_clip_id: str, delta_sec: float
) -> StepStop | None:
    """The correction that held a roll short of ``delta_sec``, if one did.

    Only the right clip's first correction can stop a later roll and only the left
    clip's last one an earlier roll. Compared in delta space, like the limits.
    """
    lo, hi = roll_join_limits(project, left_clip_id, right_clip_id)
    left, right, _, _ = neighbour_clips(project, left_clip_id, right_clip_id)
    return _trim_roll.roll_step_stop(left, right, lo, hi, delta_sec)

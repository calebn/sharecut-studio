from __future__ import annotations

import copy
import hashlib
import hmac
import math
import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from itertools import pairwise
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig, join_micro_fade_ms
from podcast_mcp.engines.alignment_key import ingest_alignment_key
from podcast_mcp.engines.mute_regions import merge_mute_regions, mute_regions_overlapping
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.session_timeline import (
    clip_timeline_overlap_to_source,
    clip_timeline_point_to_source,
)
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EditMode,
    EpisodeProject,
    FadeCurve,
    SourceRecording,
)
from podcast_mcp.models.clip_timing import MIN_STEP_GAP_SEC
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.contracts import contract_constant
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.tracks import recording_audio_path, unknown_track
from podcast_mcp.util.workspace_paths import workspace_relpath

JOIN_GAP_TOLERANCE_SEC: float = contract_constant(
    "join-length-limits.json", "join_gap_tolerance_sec"
)
"""Largest timeline gap (seconds) between neighbouring clips still treated as a join."""


def new_clip_id() -> str:
    return f"clip_{uuid.uuid4().hex[:8]}"


def split_micro_fade_ms(defaults: EffectiveConfig) -> int:
    """The fade a split or a range cut gives the new edge it makes inside a clip.

    ``inaudible_cuts.micro_fade_ms``, floored at 1 ms as ``recommend_micro_fades`` floors it,
    so a zero or negative setting never leaves a hard edge where the clip used to play on.
    """
    return max(1, join_micro_fade_ms(defaults))


def _piece_ms(source_start: float, source_end: float) -> int:
    """A piece's length in whole ms, the bound a fade on it is clamped to."""
    return max(0, math.floor((source_end - source_start) * 1000 + 1e-6))


@dataclass(frozen=True, slots=True)
class RangeEdgeFade:
    """What a range end that falls inside a clip gets when the range is extracted.

    There is no default: each caller names the rule. :meth:`cut` is for content that is cut
    or moved (the range end is a new edge, so it gets a linear ``ms`` fade and never the
    clip's far-edge fade). :meth:`keep_clip_fades` is for a plain copy, which carries the
    clip's own fades and curves as they are (``copy_segment``, Studio Copy).
    """

    keep_clip: bool
    ms: int

    @classmethod
    def cut(cls, ms: int) -> RangeEdgeFade:
        if ms < 0:
            raise CodedValueError(
                f"a cut edge fade cannot be negative: {ms}", code="cut_edge_fade_negative"
            )
        return cls(keep_clip=False, ms=ms)

    @classmethod
    def keep_clip_fades(cls) -> RangeEdgeFade:
        return cls(keep_clip=True, ms=0)


_ATOMS = (str, int, float, bool, type(None), Enum)


def shell_copy_clip(clip: Clip, update: Mapping[str, Any] | None = None) -> Clip:
    """``clip.model_copy(deep=True, update=update)`` without deep-copying the usual empty lists.

    Every field value that is not an atom gets a fresh ``[]`` or a deep copy, so a field added
    to Clip is separated from the original the day it exists. Values go in through ``__dict__``
    because assigning a field would add it to ``model_fields_set``, which decides whether the
    optional automatic fields are dumped. ``update`` keys are written as ``model_copy`` writes
    them, uncopied and marked set.
    """
    shell = clip.model_copy(update=update)
    values = shell.__dict__
    for name, value in values.items():
        if isinstance(value, _ATOMS) or (update is not None and name in update):
            continue
        values[name] = [] if type(value) is list and not value else copy.deepcopy(value)
    return shell


def clip_clear_of_range(clip: Clip, timeline_start: float, timeline_end: float) -> bool:
    """True when the clip lies wholly before or after the range, so a cut leaves its source alone."""
    return clip.timeline_end <= timeline_start + 1e-9 or clip.timeline_start >= timeline_end - 1e-9


def _split_parents() -> dict[str, str]:
    return scoped("clip_split_parents", dict)


def clip_split_origin(clip_id: str | None, before_ids: set[str | None]) -> str | None:
    parents = _split_parents()
    while clip_id is not None and clip_id not in before_ids and clip_id in parents:
        clip_id = parents[clip_id]
    return clip_id


def clips_for_track(project: EpisodeProject, track_id: str) -> list[Clip]:
    return sorted(
        (c for c in project.clips if c.track_id == track_id),
        key=lambda c: c.timeline_start,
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

    if edge not in ("in", "out"):
        raise CodedValueError(
            f"edge must be 'in' or 'out', got {edge!r}. Pass \"in\" or \"out\".",
            code="edge_invalid",
        )
    out: dict[str, Clip | None] = {}
    for tid in dialogue_track_ids(project):
        out[tid] = next(
            (
                c
                for c in clips_for_track(project, tid)
                if abs((c.timeline_start if edge == "in" else c.timeline_end) - timeline_sec)
                <= JOIN_INSTANT_EPS_SEC
            ),
            None,
        )
    return out


def is_session_join(project: EpisodeProject, timeline_sec: float, edge: str) -> bool:
    """True when every dialogue track has a clip edge at ``timeline_sec``."""
    edges = clip_edges_at(project, timeline_sec, edge)
    return bool(edges) and all(c is not None for c in edges.values())


def set_track_clips(project: EpisodeProject, track_id: str, clips: list[Clip]) -> None:
    track = project.track_by_id(track_id)
    previous = clips_for_track(project, track_id)
    if track is not None:
        if clips:
            track.timeline_empty = False
        elif previous:
            track.timeline_empty = True
    entries = project.meta.ingest_alignment
    if track is not None and entries:
        old_ids = {clip.id for clip in previous}
        for original in previous:
            entry = entries.get(ingest_alignment_key(track, original, per_clip=True))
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
                        ingest_alignment_key(track, clip, per_clip=True), entry.model_copy()
                    )
    project.clips = [c for c in project.clips if c.track_id != track_id] + clips


def _timed_split_point(clip: Clip, timeline_time: float) -> tuple[float, float]:
    """``(source_split, right_timeline_start)`` for a split of a clip with a timing map.

    A time in a hole, or a rounding before any step, splits at the next piece's source start.
    """
    pieces, scale = clip.virtual_pieces(), clip.time_scale
    for index, (src_a, src_b, tl_a) in enumerate(pieces):
        tl_b = tl_a + (src_b - src_a) * scale
        following = pieces[index + 1] if index + 1 < len(pieces) else None
        if following and tl_b - 1e-9 <= timeline_time < max(tl_b, following[2]):
            return following[0], following[2]
        if tl_a <= timeline_time < tl_b:
            return src_a + (timeline_time - tl_a) / scale, timeline_time
    raise CodedValueError(
        "split time must be strictly inside clip timeline bounds. Pick a time between the clip's start and end.",
        code="split_outside_clip",
    )


def split_clip_at(
    clip: Clip, timeline_time: float, *, defaults: EffectiveConfig
) -> tuple[Clip, Clip]:
    """Split clip at session timeline position.

    The two new inner edges get only :func:`split_micro_fade_ms`, clamped to each piece's
    length; the outer edges keep the clip's fades and curves.
    """
    tl_end = clip.timeline_end
    if timeline_time <= clip.timeline_start + 1e-9 or timeline_time >= tl_end - 1e-9:
        raise CodedValueError(
            "split time must be strictly inside clip timeline bounds. Pick a time between the clip's start and end.",
            code="split_outside_clip",
        )
    if clip.timing is None:
        source_split, after_start = (
            clip_timeline_point_to_source(clip, timeline_time),
            timeline_time,
        )
    else:
        source_split, after_start = _timed_split_point(clip, timeline_time)
    fade = split_micro_fade_ms(defaults)
    before = clip.model_copy(
        deep=True,
        update={
            "id": new_clip_id(),
            "source_end": source_split,
            "fade_out_ms": min(fade, _piece_ms(clip.source_start, source_split)),
            "fade_out_curve": FadeCurve.LINEAR,
        },
    )
    after = clip.model_copy(
        deep=True,
        update={
            "id": new_clip_id(),
            "source_start": source_split,
            "timeline_start": after_start,
            "fade_in_ms": min(fade, _piece_ms(source_split, clip.source_end)),
            "fade_in_curve": FadeCurve.LINEAR,
            "join_in_mode": ClipJoinMode.FADE,
        },
    )
    if clip.timing is not None:
        before.timing = clip.timing.sliced(before.source_start, source_split)
        after.timing = clip.timing.sliced(source_split, after.source_end)
    before.mute_regions = mute_regions_overlapping(
        clip.mute_regions, before.source_start, before.source_end
    )
    after.mute_regions = mute_regions_overlapping(
        clip.mute_regions, after.source_start, after.source_end
    )
    _split_parents().update({before.id: clip.id, after.id: clip.id})
    return before, after


def shift_clips_timeline(clips: list[Clip], from_time: float, delta_sec: float) -> None:
    for c in clips:
        if c.timeline_start >= from_time - 1e-9:
            c.timeline_start += delta_sec


def remove_timeline_range_from_clips(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
) -> list[Clip]:
    """Remove [timeline_start, timeline_end) from clip list; ripple subsequent clips."""
    if timeline_end <= timeline_start:
        return clips
    duration = timeline_end - timeline_start
    out: list[Clip] = []

    def closed(moved: Clip) -> float:
        # Rounding can leave the first clip a hair before 0, and such a project can't be saved.
        return max(moved.timeline_start - duration, 0.0)

    for clip in clips:
        tl_end = clip.timeline_end
        if clip_clear_of_range(clip, timeline_start, timeline_end):
            if clip.timeline_start >= timeline_end - 1e-9:
                out.append(shell_copy_clip(clip, {"timeline_start": closed(clip)}))
            else:
                out.append(clip)
            continue

        if clip.timeline_start >= timeline_start - 1e-9 and tl_end <= timeline_end + 1e-9:
            continue

        working = clip
        if working.timeline_start < timeline_start - SPAN_EPS_S:
            before, working = split_clip_at(working, timeline_start, defaults=defaults)
            out.append(before)

        if timeline_end <= working.timeline_start + 1e-9:
            out.append(working.model_copy(deep=True, update={"timeline_start": closed(working)}))
            continue

        tl_end = working.timeline_end
        if tl_end > timeline_end + 1e-9:
            _, after = split_clip_at(working, timeline_end, defaults=defaults)
            out.append(after.model_copy(deep=True, update={"timeline_start": closed(after)}))
    return sorted(out, key=lambda c: c.timeline_start)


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
    out: list[Clip] = []
    for clip in clips:
        if clip_clear_of_range(clip, timeline_start, timeline_end):
            continue
        working = clip
        if working.timeline_start < timeline_start - SPAN_EPS_S:
            _, working = split_clip_at(working, timeline_start, defaults=defaults)
            if working.timeline_start >= timeline_end - 1e-9:
                continue  # the range is inside a hole of the timing map, with no audio in it
        if working.timeline_end > timeline_end + 1e-9:
            working, _ = split_clip_at(working, timeline_end, defaults=defaults)
        relative_start = working.timeline_start - timeline_start
        out.append(working.model_copy(deep=True, update={"timeline_start": relative_start}))
    return sorted(out, key=lambda c: c.timeline_start)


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
    if timeline_end <= timeline_start:
        return clips
    out: list[Clip] = []
    for clip in clips:
        tl_end = clip.timeline_end
        if tl_end <= timeline_start + 1e-9 or clip.timeline_start >= timeline_end - 1e-9:
            out.append(clip)
            continue

        if clip.timeline_start >= timeline_start - 1e-9 and tl_end <= timeline_end + 1e-9:
            # Fully inside the punch - drop (silence hole remains).
            continue

        working = clip
        if working.timeline_start < timeline_start - SPAN_EPS_S:
            before, working = split_clip_at(working, timeline_start, defaults=defaults)
            out.append(before)

        if timeline_end <= working.timeline_start + 1e-9:
            out.append(working)
            continue

        tl_end = working.timeline_end
        if tl_end > timeline_end + 1e-9:
            _, after = split_clip_at(working, timeline_end, defaults=defaults)
            # Keep after at timeline_end (no shift) so the hole duration is preserved.
            out.append(after)
    return sorted(out, key=lambda c: c.timeline_start)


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
    clip's fades as they are. ``gui/web/src/edit/selectionClipboard.ts``
    ``extractClipsInRange`` follows the same rule.
    """
    extracted: list[Clip] = []
    for clip in clips:
        tl_end = clip.timeline_end
        ov_start = max(timeline_start, clip.timeline_start)
        ov_end = min(timeline_end, tl_end)
        if ov_end <= ov_start + 1e-9:
            continue
        cut_in = not edge_fade.keep_clip and clip.timeline_start < timeline_start - 1e-6
        cut_out = not edge_fade.keep_clip and tl_end > timeline_end + 1e-6
        if (src_bounds := clip_timeline_overlap_to_source(clip, ov_start, ov_end)) is None:
            continue
        src_start, src_end = src_bounds
        src_end = src_end if clip.timing is None else clip.timing.end_on_step(src_end)
        cut_ms = min(edge_fade.ms, _piece_ms(src_start, src_end))
        timing = None if clip.timing is None else clip.timing.sliced(src_start, src_end)
        placed_at = ov_start
        if clip.timing is not None:
            for piece_a, piece_b, piece_tl in clip.virtual_pieces():
                if piece_b > src_start:
                    placed_at = piece_tl + max(0.0, src_start - piece_a) * clip.time_scale
                    break
        extracted.append(
            Clip(
                id=new_clip_id(),
                track_id=clip.track_id,
                source_start=src_start,
                source_end=src_end,
                timeline_start=max(placed_at - timeline_start, 0.0),
                source_id=clip.source_id,
                fade_in_ms=cut_ms if cut_in else clip.fade_in_ms,
                fade_out_ms=cut_ms if cut_out else clip.fade_out_ms,
                fade_in_curve=FadeCurve.LINEAR if cut_in else clip.fade_in_curve,
                fade_out_curve=FadeCurve.LINEAR if cut_out else clip.fade_out_curve,
                gain_db=clip.gain_db,
                join_in_mode=ClipJoinMode.FADE if cut_in else clip.join_in_mode,
                mute_regions=mute_regions_overlapping(clip.mute_regions, src_start, src_end),
                auto_reduction=clip.auto_reduction,
                bleed_restore=clip.bleed_restore.model_copy(deep=True)
                if clip.bleed_restore
                else None,
                timing=timing,
            )
        )
    return extracted


def place_clips_at(
    clips: list[Clip],
    extracted: list[Clip],
    insert_at: float,
) -> list[Clip]:
    """Insert extracted clips (relative timeline) at insert_at on a track."""
    placed = [
        c.model_copy(deep=True, update={"timeline_start": insert_at + c.timeline_start})
        for c in extracted
    ]
    merged = clips + placed
    return sorted(merged, key=lambda c: c.timeline_start)


def update_timeline_duration(project: EpisodeProject) -> None:
    end = 0.0
    for clip in project.clips:
        end = max(end, clip.timeline_end)
    project.timeline.duration_sec = end if end > 0 else project.timeline.duration_sec


_MIN_CLIP_SPAN_SEC: float = contract_constant("trim-edge-limits.json", "min_clip_span_sec")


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


def recording_key(project: EpisodeProject, clip: Clip, *, secret: bytes) -> str | None:
    """Opaque identity of the recording ``clip`` plays; ``None`` when it has none.

    Keys are workspace-scoped, with ``rec_`` followed by 16 lowercase hex digits.
    Clips playing the same file share a key. The key names no recording file.
    """
    try:
        path = workspace_relpath(
            project,
            recording_audio_path(project, clip.track_id, clip.source_id, from_project=True),
        )
    except (CodedError, ValueError):
        return None
    workspace = project.workspace_path().expanduser().resolve()
    message = f"podcast-mcp:recording-key:v1\0{workspace}\0{path}".encode()
    return f"rec_{hmac.new(secret, message, hashlib.sha256).hexdigest()[:16]}"


def _same_recording(project: EpisodeProject, first: Clip, second: Clip) -> bool:
    if first.track_id == second.track_id and first.source_id == second.source_id:
        return True
    return same_recording(
        recording_audio_path(project, first.track_id, first.source_id, from_project=True),
        recording_audio_path(project, second.track_id, second.source_id, from_project=True),
    )


def _first_step_clearance(clip: Clip) -> float:
    """Latest source second the in edge may take without reaching the first timing step."""
    if clip.timing is None or not clip.timing.steps:
        return math.inf
    return max(clip.source_start, clip.timing.steps[0].at - MIN_STEP_GAP_SEC)


def _last_step_clearance(clip: Clip) -> float:
    """Earliest source second the out edge may take after the last timing step and its skip."""
    if clip.timing is None or not clip.timing.steps:
        return -math.inf
    last = clip.timing.steps[-1]
    return min(clip.source_end, last.at + max(0.0, -last.delta_sec) + MIN_STEP_GAP_SEC)


@dataclass(frozen=True, slots=True)
class StepStop:
    """A timing correction that held an edge or join short of what was asked."""

    clip_id: str
    edge: Literal["in", "out"]
    step_at_sec: float
    stopped_at_sec: float


def step_limit_stop(
    clip: Clip, edge: Literal["in", "out"], requested: float, applied_limit: float
) -> StepStop | None:
    """The correction that held a trim at ``applied_limit``, if one did.

    Reads the clamp, not the neighbours: the request went past the limit it was held
    to, and that limit is the correction's clearance. A tie with another bound reports
    the correction, which does bind.
    """
    if clip.timing is None or not clip.timing.steps:
        return None
    if edge == "in":
        if requested > applied_limit + SPAN_EPS_S and (
            _first_step_clearance(clip) <= applied_limit + SPAN_EPS_S
        ):
            return StepStop(clip.id, "in", clip.timing.steps[0].at, applied_limit)
        return None
    if requested < applied_limit - SPAN_EPS_S and (
        _last_step_clearance(clip) >= applied_limit - SPAN_EPS_S
    ):
        return StepStop(clip.id, "out", clip.timing.steps[-1].at, applied_limit)
    return None


def no_legal_range_message(clip: Clip) -> str:
    """Why an edge cannot move at all; names the correction only on a corrected clip."""
    if clip.timing is None:
        return (
            "This edge cannot move: the neighbouring clip or the end of the recording "
            "leaves it no legal position."
        )
    return (
        "This edge cannot move: the clip's timing correction, the neighbouring clip or "
        "the end of the recording leaves it no legal position."
    )


def trim_edge_limits(
    project: EpisodeProject, clip: Clip, edge: str, mode: EditMode
) -> tuple[float, float]:
    """Source range ``(lo, hi)`` a clip's ``in`` or ``out`` edge may move to.

    Expansion stops at the neighbouring clip's source on the same track (and at the
    media end when known); contraction keeps ``_MIN_CLIP_SPAN_SEC`` of the clip. A gap
    trim moves only this edge, so it also stops at the next clip on the timeline (out) or the
    previous clip's end or timeline 0 (in), measured at the rate a drifting recorder plays.
    """
    if edge not in ("in", "out"):
        raise CodedValueError(
            f"edge must be 'in' or 'out', got {edge!r}. Pass \"in\" or \"out\".",
            code="edge_invalid",
        )
    track_clips = clips_for_track(project, clip.track_id)
    idx = clip_index(track_clips, clip.id)
    prev = previous_clip(track_clips, clip.id)
    nxt = track_clips[idx + 1] if idx + 1 < len(track_clips) else None
    others = [c for c in track_clips if c.id != clip.id]
    if edge == "out":
        duration = source_duration_sec(project, clip)
        hi = duration if duration is not None else clip.source_end
        if nxt is not None and _same_recording(project, clip, nxt):
            hi = min(hi, float(nxt.source_start))
        if mode is EditMode.GAP:
            following = [
                c.timeline_start
                for c in others
                if c.timeline_start >= clip.timeline_end - SPAN_EPS_S
            ]
            if following:
                room = min(following) - clip.timeline_end
                hi = min(hi, clip.source_end + max(0.0, room) / clip.time_scale)
        return max(clip.source_start + _MIN_CLIP_SPAN_SEC, _last_step_clearance(clip)), hi
    lo = (
        max(0.0, float(prev.source_end))
        if prev is not None and _same_recording(project, clip, prev)
        else 0.0
    )
    if mode is EditMode.GAP:
        preceding = max(
            (c.timeline_end for c in others if c.timeline_end <= clip.timeline_start + SPAN_EPS_S),
            default=0.0,
        )
        room = clip.timeline_start - preceding
        lo = max(lo, clip.source_start - max(0.0, room) / clip.time_scale)
    return lo, min(clip.source_end - _MIN_CLIP_SPAN_SEC, _first_step_clearance(clip))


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


class MuteIndex:
    def __init__(self, project: EpisodeProject) -> None:
        from podcast_mcp.engines.mute_regions import IgnoredWordRegions

        self._project = project
        self._ignored = IgnoredWordRegions(project)
        self._spans: dict[tuple[str, str | None], list[tuple[float, float, str | None]]] = {}
        for clip in project.clips:
            for r in clip.mute_regions:
                self._spans.setdefault((clip.track_id, clip.source_id), []).append(
                    (r.start_s, r.end_s, clip.id)
                )
        self._sorted: dict[
            tuple[str, str | None], tuple[list[float], list[tuple[float, float, str | None]], float]
        ] = {}
        self._aliases: dict[tuple[str, str | None], frozenset[str | None]] = {}

    def _group(
        self, track_id: str, source_id: str | None
    ) -> list[tuple[list[float], list[tuple[float, float, str | None]], float]]:
        key = (track_id, source_id)
        aliases = self._aliases.get(key)
        if aliases is None:
            aliases = self._project.equivalent_source_ids(track_id, source_id) | {source_id}
            self._aliases[key] = aliases
        groups = []
        for sid in aliases:
            built = self._sorted.get((track_id, sid))
            if built is None:
                spans = list(self._spans.get((track_id, sid), ()))
                spans += [
                    (r.start_s, r.end_s, None) for r in self._ignored.raw_for_source(track_id, sid)
                ]
                spans.sort(key=lambda span: (span[0], span[1]))
                built = (
                    [sp[0] for sp in spans],
                    spans,
                    max((sp[1] - sp[0] for sp in spans), default=0.0) + 2 * _EDGE_TOUCH_SEC,
                )
                self._sorted[(track_id, sid)] = built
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
    return {
        "join_left_clip_id": prev.id,
        "join_render_mode": (
            "crossfade"
            if clip.join_in_mode == ClipJoinMode.CROSSFADE and blocked is None
            else clip.join_in_mode.value
        ),
        "join_crossfade_ms": overlap_ms if blocked is None else 0,
        "join_crossfade_blocked": blocked,
        **({"join_borrow_sec": borrow} if borrow > 0 else {}),
    }


def clip_index(track_clips: Sequence[Clip], clip_id: str) -> int:
    """Index of ``clip_id`` in ``track_clips``; ``ValueError`` when it is not there."""
    idx = next((i for i, c in enumerate(track_clips) if c.id == clip_id), None)
    if idx is None:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    return idx


def previous_clip(track_clips: Sequence[Clip], clip_id: str) -> Clip | None:
    """Clip before ``clip_id`` in ``track_clips`` (None for the first); ``ValueError`` if absent."""
    idx = clip_index(track_clips, clip_id)
    return track_clips[idx - 1] if idx > 0 else None


def neighbour_clips(
    project: EpisodeProject,
    left_clip_id: str,
    right_clip_id: str,
) -> tuple[Clip, Clip, list[Clip], int]:
    """Resolve ``left``/``right`` as adjacent clips on one track.

    Returns ``(left, right, track_clips, left_index)``; raises ``ValueError`` otherwise.
    """
    left = next((c for c in project.clips if c.id == left_clip_id), None)
    right = next((c for c in project.clips if c.id == right_clip_id), None)
    if left is None:
        raise CodedValueError(f"unknown left_clip_id: {left_clip_id!r}", code="clip_not_found")
    if right is None:
        raise CodedValueError(f"unknown right_clip_id: {right_clip_id!r}", code="clip_not_found")
    if left.track_id != right.track_id:
        raise CodedValueError(
            "join requires clips on the same track. Pick two neighbouring clips on one track.",
            code="clips_not_adjacent",
        )
    track_clips = clips_for_track(project, left.track_id)
    left_idx = clip_index(track_clips, left_clip_id)
    if left_idx + 1 >= len(track_clips) or track_clips[left_idx + 1].id != right_clip_id:
        raise CodedValueError(
            "right clip must be the next clip after left on the track. Pick two neighbouring clips on one track.",
            code="clips_not_adjacent",
        )
    return left, right, track_clips, left_idx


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
    delta = min(max(float(delta_sec), lo), hi)
    if abs(delta) < 1e-12:
        return left, right

    if left.timing is not None:
        left.timing.validate_within(left.source_start, left.source_end + delta)
    if right.timing is not None:
        right.timing.validate_within(right.source_start + delta, right.source_end)
    left.source_end += delta
    right.source_start += delta
    right.timeline_start = left.timeline_end
    if _same_recording(project, left, right):
        shared = merge_mute_regions(left.mute_regions + right.mute_regions)
        left.mute_regions = shared
        right.mute_regions = [r.model_copy() for r in shared]
    update_timeline_duration(project)
    return left, right


def roll_join_limits(
    project: EpisodeProject, left_clip_id: str, right_clip_id: str
) -> tuple[float, float]:
    """Legal source-clock delta for a roll, shared by UI context and mutation.

    Refuses clips with a gap between them (``roll_needs_abutting_clips``): a roll keeps
    the pair flush, so it would pull the right clip across the gap.
    """
    left, right, track_clips, left_idx = neighbour_clips(project, left_clip_id, right_clip_id)
    if not clips_touch(left, right):
        raise CodedValueError(
            "These clips have a gap between them, so there is no join to roll. "
            "Move one clip to touch the other, or trim an edge instead.",
            code="roll_needs_abutting_clips",
        )
    prev = track_clips[left_idx - 1] if left_idx > 0 else None
    nxt = track_clips[left_idx + 2] if left_idx + 2 < len(track_clips) else None
    left_duration = source_duration_sec(project, left)
    left_room = (left_duration - left.source_end) if left_duration is not None else 0.0
    max_pos = min(left_room, right.source_end - right.source_start - _MIN_CLIP_SPAN_SEC)
    if nxt is not None and _same_recording(project, right, nxt):
        max_pos = min(max_pos, float(nxt.source_start) - right.source_start)
    right_floor = (
        float(prev.source_end)
        if prev is not None and _same_recording(project, right, prev)
        else 0.0
    )
    max_neg = min(
        left.source_end - left.source_start - _MIN_CLIP_SPAN_SEC,
        right.source_start - right_floor,
    )
    max_pos = min(max_pos, _first_step_clearance(right) - right.source_start)
    max_neg = min(max_neg, left.source_end - _last_step_clearance(left))
    return -max(0.0, max_neg), max(0.0, max_pos)


def roll_step_stop(
    project: EpisodeProject, left_clip_id: str, right_clip_id: str, delta_sec: float
) -> StepStop | None:
    """The correction that held a roll short of ``delta_sec``, if one did.

    Only the right clip's first correction can stop a later roll and only the left
    clip's last one an earlier roll. Compared in delta space, like the limits.
    """
    lo, hi = roll_join_limits(project, left_clip_id, right_clip_id)
    left, right, _, _ = neighbour_clips(project, left_clip_id, right_clip_id)
    if delta_sec > 0:
        if (
            right.timing is not None
            and delta_sec > hi + SPAN_EPS_S
            and _first_step_clearance(right) - right.source_start <= hi + SPAN_EPS_S
        ):
            return StepStop(right.id, "in", right.timing.steps[0].at, right.source_start + hi)
        return None
    if (
        left.timing is not None
        and delta_sec < lo - SPAN_EPS_S
        and left.source_end - _last_step_clearance(left) <= -lo + SPAN_EPS_S
    ):
        return StepStop(left.id, "out", left.timing.steps[-1].at, left.source_end + lo)
    return None


def pin_clip_source_id(project: EpisodeProject, clip: Clip) -> None:
    """Bind ``clip.source_id`` to the media currently on its track.

    Required before changing ``track_id`` so render keeps the originating file
    (``resolve_clip_audio_path`` falls back to destination ``track.media``).
    """
    if clip.source_id and project.source_by_id(clip.source_id) is not None:
        return
    track = project.track_by_id(clip.track_id)
    if track is None or track.media is None:
        return
    path = track.media.path
    existing = next((s for s in project.sources if s.path == path), None)
    if existing is None:
        sid = f"src_{uuid.uuid4().hex[:8]}"
        project.sources.append(
            SourceRecording(
                id=sid,
                path=path,
                duration_sec=track.media.duration_sec,
                sample_rate=track.media.sample_rate,
                channels=track.media.channels,
            )
        )
        clip.source_id = sid
        return
    clip.source_id = existing.id


def move_clips(project: EpisodeProject, moves: Sequence[Mapping[str, Any]]) -> list[Clip]:
    """Reposition clips in time and/or onto another track (no shuffle/ripple).

    Each item is ``{clip_id, timeline_start, track_id}``. Gaps and overlap are
    allowed. Inter-track moves pin ``source_id`` to the originating media.
    """
    if not moves:
        raise CodedValueError(
            "clips must be a non-empty list. Pass at least one clip to move.",
            code="missing_argument",
        )
    seen: set[str] = set()
    parsed: list[tuple[Clip, float, str]] = []
    for raw in moves:
        cid = str(raw["clip_id"])
        if cid in seen:
            raise CodedValueError(
                f"duplicate clip_id: {cid!r}. Name each clip once.", code="duplicate_clip_id"
            )
        seen.add(cid)
        clip = next((c for c in project.clips if c.id == cid), None)
        if clip is None:
            raise CodedValueError(f"unknown clip_id: {cid!r}", code="clip_not_found")
        tl = float(raw["timeline_start"])
        if not math.isfinite(tl) or tl < 0:
            raise CodedValueError(
                f"timeline_start must be >= 0, got {tl!r}. Pick a start at or after 0.",
                code="out_of_range",
            )
        tid = str(raw["track_id"])
        if project.track_by_id(tid) is None:
            raise unknown_track(tid)
        parsed.append((clip, tl, tid))
    for clip, tl, tid in parsed:
        if tid != clip.track_id:
            pin_clip_source_id(project, clip)
            if not clip.source_id:
                raise CodedValueError(
                    f"cannot move clip {clip.id!r} to another track without origin media. Move it within its own track instead.",
                    code="clip_move_needs_media",
                )
            clip.track_id = tid
        destination = project.track_by_id(tid)
        if destination is not None:
            destination.timeline_empty = False
        clip.timeline_start = tl
    update_timeline_duration(project)
    return [c for c, _, _ in parsed]

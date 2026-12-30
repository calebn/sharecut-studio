"""Placement proof for a source cut: which lanes play the origin, where it lands, and what holds it.

The bottom of the cut-safety stack. Nothing here reads audio; ``cut_effects`` and ``cut_safety``
build on these types and checks."""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from heapq import nsmallest
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from podcast_mcp.edits.cut_quality import fade_reach_sec
from podcast_mcp.edits.pending_ops import require_track_id
from podcast_mcp.edits.placement_spans import span_around_cuts, whole_span
from podcast_mcp.edits.ripple import ripple_track_ids
from podcast_mcp.edits.session_air import GeometricPause, MeasuredPause
from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.clips_ops import uses_crossfade_join
from podcast_mcp.engines.main_play import main_line
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineClipSpan,
    clip_timeline_overlap_to_source,
)
from podcast_mcp.engines.split_lanes import is_sibling_copy, split_siblings, without_given
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    TranscriptWord,
)
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import recording_audio_path
from podcast_mcp.util.workspace_paths import resolve_under_workspace

if TYPE_CHECKING:
    from pathlib import Path

    from podcast_mcp.config.defaults import EffectiveConfig
    from podcast_mcp.edits.timeline_ops import LaneUnavailable
    from podcast_mcp.engines.session_timeline import TimelineSourceSpan
    from podcast_mcp.models import AppliedEditRecord


SOURCE_GEOMETRY_TOLERANCE_SEC = 1e-6
_DRIFT = 1e-3
"""How much longer or shorter a clip's clock may make a word than its recording has it."""
_WORDS_BESIDE = 40
"""How many words on each side of a pause are looked at for the one that plays next to it."""


class DuplicateSourceOccurrence(ValueError):
    """A completed edit reused or replayed one source occurrence."""


def pending_pad_source_spans(
    project: EpisodeProject,
    besides: EditDecision,
    *,
    timeline: SessionTimeline | None = None,
    removed_timeline_spans: Sequence[tuple[float, float]] = (),
    rippled_tracks: Collection[str] = (),
    gone: Collection[str] = (),
) -> dict[str, list[tuple[float, float]]]:
    """Per track, the source that pending cuts other than ``besides`` and the ``gone`` still play."""
    st = timeline or SessionTimeline(project, frozen=True)
    spans: dict[str, list[tuple[float, float]]] = {}
    for other in project.edit_decisions:
        if (
            other.id == besides.id
            or other.id in gone
            or other.applied
            or other.exact_range is not None
            or other.track_id is None
            or other.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
            or None not in project.equivalent_source_ids(other.track_id, other.source_id)
        ):
            continue
        mapped = st.map_source_span(other.track_id, SourceSec(other.start), SourceSec(other.end))
        if not mapped:
            continue
        if (
            timeline is not None
            and removed_timeline_spans
            and other.track_id in rippled_tracks
            and not subtract_intervals(
                [(float(s), float(e)) for s, e in mapped], removed_timeline_spans
            )
        ):
            continue
        spans.setdefault(other.track_id, []).append((other.start, other.end))
    return spans


@dataclass(frozen=True)
class CutScopeHold:
    edit_id: str
    peers: tuple[str, ...]
    reason: Literal[
        "peer_speech",
        "source_geometry",
        "stored_track_pause",
        "speaker_bleed",
        "scope_unavailable",
        "pause_not_shorter",
        "pause_imperceptible",
        "media_extent_unavailable",
        "operation_scope",
        "pause_air",
        "pause_join",
        "acoustic_edge",
    ] = "peer_speech"
    unavailable_lanes: tuple[LaneUnavailable, ...] = ()
    detail: str | None = None


def source_remove_lanes(
    timeline: SessionTimeline,
    edit: EditDecision,
    start: TimelineSec,
    end: TimelineSec,
) -> frozenset[str]:
    track_id = require_track_id(edit)
    if edit.source_timeline_span is not None:
        source_ids = timeline.equivalent_source_ids(track_id, edit.source_id)
        plays = timeline.lane_player()
        selected = frozenset(
            clip.track_id
            for clip in timeline.clips_near(float(start), float(end))
            if clip.source_id in source_ids
            and plays(clip, track_id)
            and min(float(end), clip.timeline_end) > max(float(start), clip.timeline_start) + 1e-9
        )
        if selected:
            return selected
    return timeline.origin_placement_lanes(track_id, start, end)


def inspect_source_remove_placement(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    check_witness: bool = True,
    timeline: SessionTimeline | None = None,
) -> tuple[TimelineSec, TimelineSec] | CutScopeHold:
    if (
        edit.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        or edit.exact_range is not None
        or edit.timebase != "source"
    ):
        raise CodedValueError(
            "ordinary source remove or mute required. Use a remove or mute edit.",
            code="edit_type_invalid",
        )
    if not (math.isfinite(edit.start) and math.isfinite(edit.end) and 0 <= edit.start < edit.end):
        return CutScopeHold(edit.id, (), "source_geometry")
    pause = edit.type == EditDecisionType.REMOVE and is_pause_reason(edit.reason)
    if pause and edit.scope == "track":
        return CutScopeHold(edit.id, (), "stored_track_pause")
    track_id = require_track_id(edit)
    st = timeline or SessionTimeline(project)
    span: tuple[TimelineSec, TimelineSec] | None
    if edit.source_timeline_span is not None:
        source_ids = st.equivalent_source_ids(track_id, edit.source_id)
        if st.lane_clips(track_id):
            spans = st.map_placements_source_span(
                track_id, source_ids, SourceSec(edit.start), SourceSec(edit.end)
            )
        elif None in source_ids:
            spans = st.map_source_span(track_id, SourceSec(edit.start), SourceSec(edit.end))
        else:
            spans = []
        expected = edit.source_timeline_span
        if len(spans) > 1:  # it also plays in a copy of its passage
            nearest = min(abs(float(start) - expected.start) for start, _ in spans)
            spans = [s for s in spans if abs(float(s[0]) - expected.start) == nearest]
        source = edit.start, edit.end
        whole = whole_span(project, track_id, edit.source_id, source, spans, timeline=st)
        span = whole or _around_cuts(st, project, edit)
        if span is None or (
            check_witness
            and (abs(span[0] - expected.start) > 1e-6 or abs(span[1] - expected.end) > 1e-6)
        ):
            return CutScopeHold(edit.id, (), "source_geometry")
        if check_witness:
            span = TimelineSec(expected.start), TimelineSec(expected.end)
        if whole and _witnessed_source_span_has_unsafe_overlap(st, edit, *span):
            return CutScopeHold(edit.id, (), "source_geometry")
    else:
        if edit.source_id is not None:
            return CutScopeHold(edit.id, (), "source_geometry")
        span = st.exact_source_span(
            track_id, SourceSec(edit.start), SourceSec(edit.end)
        ) or _placed_in_the_episode(st, edit)
    if span is None:
        track = project.track_by_id(track_id)
        origin = origin_resolver(project)
        if (
            track
            and track.media
            and not track.timeline_empty
            and not any(c.track_id == track_id or origin(c) == track_id for c in project.clips)
            and (track.media.duration_sec is None or not math.isfinite(track.media.duration_sec))
        ):
            return CutScopeHold(edit.id, (), "media_extent_unavailable")
        return CutScopeHold(edit.id, (), "source_geometry")
    lanes = source_remove_lanes(st, edit, *span)
    allowed = (
        {track_id}
        if edit.scope == "track" or edit.type == EditDecisionType.MUTE
        else set(ripple_track_ids(project, [track_id]))
    )
    if not lanes or not lanes <= allowed:
        return CutScopeHold(
            edit.id, (), "source_geometry" if edit.scope == "track" else "operation_scope"
        )
    return span


def _around_cuts(
    st: SessionTimeline, project: EpisodeProject, edit: EditDecision
) -> tuple[TimelineSec, TimelineSec] | None:
    """Where a cut's words play when earlier cuts took some; a pause is only cut whole."""
    if edit.type != EditDecisionType.REMOVE or is_pause_reason(edit.reason):
        return None
    source = edit.start, edit.end
    return span_around_cuts(project, require_track_id(edit), edit.source_id, source, timeline=st)


def _placed_in_the_episode(
    st: SessionTimeline, edit: EditDecision
) -> tuple[TimelineSec, TimelineSec] | None:
    """Where the episode plays the words of a cut that a teaser, say, plays as well."""
    track_id = require_track_id(edit)
    names = st.equivalent_source_ids(track_id, None)
    start, end = SourceSec(edit.start), SourceSec(edit.end)
    places = st.map_placements_source_span(track_id, names, start, end)
    if sum(float(b - a) for a, b in places) <= (edit.end - edit.start) * (1 + _DRIFT):
        return None  # it plays once
    if any(
        clip.track_id != track_id and clip.source_start < edit.end and clip.source_end > edit.start
        for clip in st.lane_clips(track_id)
        if clip.source_id in names
    ):
        return None  # another track plays the recording, not a copy of the passage
    line = main_line(st, track_id, source_ids=names)
    span = None if line is None else line.exact_source_span(track_id, start, end)
    if span is None or _witnessed_source_span_has_unsafe_overlap(st, edit, *span):
        return None
    return span


def _witnessed_source_span_has_unsafe_overlap(
    timeline: SessionTimeline,
    edit: EditDecision,
    start: TimelineSec,
    end: TimelineSec,
) -> bool:
    track_id = require_track_id(edit)
    source_ids = timeline.equivalent_source_ids(track_id, edit.source_id)
    lo_window, hi_window = float(start), float(end)
    plays = timeline.lane_player()
    clips = timeline.clips_near(lo_window, hi_window)
    selected_pieces = []
    for clip in clips:
        lo = max(lo_window, clip.timeline_start)
        hi = min(hi_window, clip.timeline_end)
        if (
            hi <= lo + SOURCE_GEOMETRY_TOLERANCE_SEC
            or clip.source_id not in source_ids
            or not plays(clip, track_id)
        ):
            continue
        selected_pieces.append((clip, lo, hi))

    selected_lanes = {clip.track_id for clip, _, _ in selected_pieces}
    protected_lanes = selected_lanes | {track_id}
    for clip in clips:
        if clip.track_id not in protected_lanes:
            continue
        lo = max(lo_window, clip.timeline_start)
        hi = min(hi_window, clip.timeline_end)
        if hi <= lo + SOURCE_GEOMETRY_TOLERANCE_SEC:
            continue
        if clip.source_id not in source_ids or not plays(clip, track_id):
            return True
        expected_lo = edit.start + (lo - lo_window) / clip.time_scale
        expected_hi = edit.start + (hi - lo_window) / clip.time_scale
        actual = clip_timeline_overlap_to_source(clip, lo, hi)
        if actual is None:
            return True
        actual_lo, actual_hi = actual
        if (
            abs(actual_lo - expected_lo) > SOURCE_GEOMETRY_TOLERANCE_SEC
            or abs(actual_hi - expected_hi) > SOURCE_GEOMETRY_TOLERANCE_SEC
        ):
            return True

    if not selected_pieces:
        return False
    boundaries = sorted(
        {
            lo_window,
            hi_window,
            *(lo for _, lo, _ in selected_pieces),
            *(hi for _, _, hi in selected_pieces),
        }
    )
    for left, right in pairwise(boundaries):
        if right <= left + SOURCE_GEOMETRY_TOLERANCE_SEC:
            continue
        covering = [
            clip
            for clip, lo, hi in selected_pieces
            if lo <= left + SOURCE_GEOMETRY_TOLERANCE_SEC
            and hi >= right - SOURCE_GEOMETRY_TOLERANCE_SEC
        ]
        if len(covering) != 1:
            return True
    return False


@dataclass(frozen=True)
class CutRejected:
    """A candidate analysis refused, counted as ``skip`` in the proposal's skip counts."""

    skip: str
    unavailable_lanes: tuple[LaneUnavailable, ...] = ()


@dataclass(frozen=True)
class OriginalQuietSupport:
    pieces: tuple[TimelineClipSpan, ...]

    @property
    def seconds(self) -> float:
        return sum(
            hi - lo
            for lo, hi in merge_intervals(
                (float(piece.source_start), float(piece.source_end)) for piece in self.pieces
            )
        )


def _inside_known_pad(clip: Clip, pads: Sequence[tuple[float, float]]) -> bool:
    """Whether a clip is a tile cut from a recorded pad's samples, not original audio.

    A copy of samples is not the audio it copies, so the original clip that those samples
    came from stays original quiet.
    """
    return any(
        lo - SOURCE_GEOMETRY_TOLERANCE_SEC <= clip.source_start
        and clip.source_end <= hi + SOURCE_GEOMETRY_TOLERANCE_SEC
        for lo, hi in pads
    )


def is_pad_record(record: AppliedEditRecord) -> bool:
    """Whether an edit-log record put a room-tone pad on the timeline."""
    gap = record.params.get("replace_gap_sec")
    return record.operation in {"fill_with_room_tone", "insert_room_tone_pad"} or (
        isinstance(gap, (int, float))
        and not isinstance(gap, bool)
        and math.isfinite(gap)
        and gap > 0
        and record.params.get("mute") is not True
    )


PAD_SAMPLE_UNRESOLVED_ERRORS = (CodedError, OSError, ValueError)


def pad_sample_well_formed(sample: object) -> bool:
    """Whether a pad sample names its recording as ``original_pause_support`` requires."""
    return (
        isinstance(sample, dict)
        and isinstance(sample.get("track_id"), str)
        and bool(sample["track_id"])
        and "source_id" in sample
        and (
            sample["source_id"] is None
            or (isinstance(sample["source_id"], str) and bool(sample["source_id"]))
        )
    )


def pad_sample_recording(project: EpisodeProject, sample: dict[str, Any]) -> Path:
    """The resolved file a well-formed pad sample names; raises ``PAD_SAMPLE_UNRESOLVED_ERRORS``."""
    return recording_audio_path(project, sample["track_id"], sample["source_id"]).resolve(
        strict=True
    )


def pad_sample_range(sample: dict[str, Any]) -> tuple[float, float] | None:
    """A pad sample's source range, or ``None`` when the check rejects it (non-finite, lo < 0, hi <= lo)."""
    lo, hi = sample.get("source_start"), sample.get("source_end")
    if (
        not isinstance(lo, (int, float))
        or isinstance(lo, bool)
        or not isinstance(hi, (int, float))
        or isinstance(hi, bool)
        or not math.isfinite(lo)
        or not math.isfinite(hi)
        or lo < 0
        or hi <= lo
    ):
        return None
    return lo, hi


def _placements_of(
    project: EpisodeProject, track_id: str, media: Path, images: Sequence[TimelineClipSpan]
) -> list[TimelineClipSpan]:
    """The ``images`` that play ``track_id``'s recording, less its split siblings' copies."""
    siblings = split_siblings(project, track_id)
    placements = []
    for image in images:
        clip_track = project.track_by_id(image.clip.track_id)
        if clip_track is None or is_sibling_copy(image.clip, siblings):
            continue
        try:
            if same_recording(resolve_clip_audio_path(project, clip_track, image.clip), media):
                placements.append(image)
        except (CodedError, OSError, ValueError):
            continue
    return placements


def _word_spans(
    st: SessionTimeline,
    track_id: str,
    words: Sequence[TranscriptWord],
    place: tuple[float, float] | None,
    *,
    after: bool,
) -> list[tuple[TimelineSec, TimelineSec] | None]:
    """Where words beside a pause play: next to *place*, the pause's own, if the show repeats."""
    if place is None:
        return [st.exact_source_span(track_id, SourceSec(w.start), SourceSec(w.end)) for w in words]
    names = st.equivalent_source_ids(track_id, None)
    found = st.map_placements_word_spans(track_id, names, [(w.start, w.end) for w in words])
    eps = SOURCE_GEOMETRY_TOLERANCE_SEC
    out: list[tuple[TimelineSec, TimelineSec] | None] = []
    for word, spans in zip(words, found, strict=True):
        beside = [
            span
            for span in spans
            if abs(float(span[1] - span[0]) / (word.end - word.start) - 1) <= _DRIFT
            and (span[0] >= place[1] - eps if after else span[1] <= place[0] + eps)
        ]
        out.append(min(beside, default=None) if after else max(beside, default=None))
    return out


def _spans_beside(
    st: SessionTimeline,
    track_id: str,
    words: tuple[TranscriptWord, TranscriptWord],
    place: tuple[float, float] | None,
) -> tuple[tuple[TimelineSec, TimelineSec] | None, tuple[TimelineSec, TimelineSec] | None]:
    (before,) = _word_spans(st, track_id, words[:1], place, after=False)
    (after,) = _word_spans(st, track_id, words[1:], place, after=True)
    return before, after


def _repeated_place(
    st: SessionTimeline, track_id: str, span: tuple[float, float] | None
) -> tuple[float, float] | None:
    """*span* where the show plays a part of the track twice or out of order, else ``None``."""
    names = st.equivalent_source_ids(track_id, None)
    return span if span and main_line(st, track_id, source_ids=names) is not None else None


def _overlaps(image: TimelineClipSpan, start: TimelineSec, end: TimelineSec) -> bool:
    return (
        image.timeline_start < end - SOURCE_GEOMETRY_TOLERANCE_SEC
        and image.timeline_end > start + SOURCE_GEOMETRY_TOLERANCE_SEC
    )


@dataclass(frozen=True)
class _PauseSupportContext:
    project: EpisodeProject
    track_id: str
    before: TranscriptWord
    after: TranscriptWord
    observation: GeometricPause | MeasuredPause
    before_span: tuple[TimelineSec, TimelineSec]
    after_span: tuple[TimelineSec, TimelineSec]
    place: tuple[float, float] | None
    images: list[TimelineClipSpan]
    same_media: list[TimelineClipSpan]
    known_pads: list[tuple[float, float]]
    allowed: set[str]
    ignored: IgnoredWordRegions


def _all_timeline_images(project: EpisodeProject, st: SessionTimeline) -> list[TimelineClipSpan]:
    images: list[TimelineClipSpan] = []
    for track in project.tracks:
        lane: Sequence[TimelineClipSpan] = st.lane_clip_spans(track.id)
        if not lane and (
            not track.timeline_empty
            and track.media is not None
            and track.media.duration_sec is not None
            and math.isfinite(track.media.duration_sec)
        ):
            clip = full_span_clip(track.id, track.media.duration_sec)
            lane = [
                TimelineClipSpan(
                    TimelineSec(0),
                    TimelineSec(track.media.duration_sec),
                    SourceSec(0),
                    SourceSec(track.media.duration_sec),
                    clip,
                )
            ]
        images.extend(lane)
    return images


def _media_is_room_tone_bed(project: EpisodeProject, media: Path) -> bool:
    for track in project.tracks:
        bed_source = project.source_by_id(room_tone_source_id(track.id))
        if track.room_tone is not None and bed_source is not None:
            try:
                if same_recording(resolve_under_workspace(project, bed_source.path), media):
                    return True
            except (CodedError, OSError, ValueError):
                continue
    return False


def _known_pad_ranges(
    project: EpisodeProject, media: Path
) -> list[tuple[float, float]] | CutRejected:
    known_pads: list[tuple[float, float]] = []
    for record in project.editorial.edit_log:
        pad_purpose = is_pad_record(record)
        if "pad_samples" not in record.params:
            if pad_purpose:
                return CutRejected("source_geometry")
            continue
        samples = record.params["pad_samples"]
        if not isinstance(samples, (list, tuple)):
            return CutRejected("source_geometry")
        for sample in samples:
            if not pad_sample_well_formed(sample):
                return CutRejected("source_geometry")
            try:
                referenced = pad_sample_recording(project, sample)
            except PAD_SAMPLE_UNRESOLVED_ERRORS:
                return CutRejected("source_geometry")
            if not same_recording(referenced, media):
                continue
            pad_range = pad_sample_range(sample)
            if pad_range is None:
                return CutRejected("source_geometry")
            known_pads.append(pad_range)
    return known_pads


def _quiet_pieces_for_placement(
    ctx: _PauseSupportContext, placement: TimelineSourceSpan
) -> list[TimelineClipSpan]:
    matches = [
        image
        for image in ctx.same_media
        if image.source_start <= placement.source_start + 1e-6
        and image.source_end >= placement.source_end - 1e-6
        and image.timeline_start <= placement.timeline_start + 1e-6
        and image.timeline_end >= placement.timeline_end - 1e-6
    ]
    if len(matches) != 1 or matches[0].clip.track_id not in ctx.allowed:
        return []
    clip = matches[0].clip
    if _inside_known_pad(clip, ctx.known_pads):
        return []
    clip_track = ctx.project.track_by_id(clip.track_id)
    lane_clips = sorted(
        (image.clip for image in ctx.images if image.clip.track_id == clip.track_id),
        key=lambda c: c.timeline_start,
    )
    at = lane_clips.index(clip)
    if (
        clip_track is None
        or clip_track.muted
        or (
            (at > 0 and uses_crossfade_join(lane_clips[at - 1], clip))
            or (at + 1 < len(lane_clips) and uses_crossfade_join(clip, lane_clips[at + 1]))
        )
    ):
        return []
    duplicated = [
        (float(other.source_start), float(other.source_end))
        for other in ctx.same_media
        if other.clip is not clip
        and not _inside_known_pad(other.clip, ctx.known_pads)
        and (ctx.place is None or _overlaps(other, ctx.before_span[1], ctx.after_span[0]))
    ]
    silenced = [
        (region.start_s, region.end_s)
        for region in [*clip.mute_regions, *ctx.ignored.for_clip(clip)]
    ]
    # What a speaker split gave to another lane still plays there.
    excluded = without_given(ctx.project, ctx.track_id, silenced) + duplicated
    pieces: list[TimelineClipSpan] = []
    for lo, hi in subtract_intervals(
        [
            (
                max(ctx.before.end, float(placement.source_start)),
                min(ctx.after.start, float(placement.source_end)),
            )
        ],
        excluded,
    ):
        tl_a, src_a = float(placement.timeline_start), float(placement.source_start)
        shift, scale = tl_a - src_a, clip.time_scale
        on, off = (scale - 1.0), (1.0 - 1.0 / scale)  # both 0.0 without clock drift
        for quiet_lo, quiet_hi in subtract_intervals(
            [(lo + shift + (lo - src_a) * on, hi + shift + (hi - src_a) * on)],
            [(sound.lo, sound.hi) for sound in ctx.observation.activity],
        ):
            pieces.append(
                TimelineClipSpan(
                    TimelineSec(quiet_lo),
                    TimelineSec(quiet_hi),
                    SourceSec(quiet_lo - shift - (quiet_lo - tl_a) * off),
                    SourceSec(quiet_hi - shift - (quiet_hi - tl_a) * off),
                    clip,
                )
            )
    return pieces


def original_pause_support(
    project: EpisodeProject,
    track_id: str,
    words: tuple[TranscriptWord, TranscriptWord],
    observation: GeometricPause | MeasuredPause,
    *,
    timeline: SessionTimeline | None = None,
    span: tuple[float, float] | None = None,
) -> OriginalQuietSupport | CutRejected:
    st = timeline or SessionTimeline(project)
    place = _repeated_place(st, track_id, span)
    before, after = words
    before_span, after_span = _spans_beside(st, track_id, words, place)
    if before_span is None or after_span is None or before_span[1] > after_span[0]:
        return CutRejected("source_geometry")
    origin = project.track_by_id(track_id)
    if origin is None or origin.media is None:
        return CutRejected("source_geometry")
    try:
        media = resolve_under_workspace(project, origin.media.path).resolve()
    except (CodedError, OSError, ValueError):
        return CutRejected("source_geometry")
    images = _all_timeline_images(project, st)
    same_media = _placements_of(project, track_id, media, images)
    if _media_is_room_tone_bed(project, media):
        return OriginalQuietSupport(())
    known_pads = _known_pad_ranges(project, media)
    if isinstance(known_pads, CutRejected):
        return known_pads
    ctx = _PauseSupportContext(
        project=project,
        track_id=track_id,
        before=before,
        after=after,
        observation=observation,
        before_span=before_span,
        after_span=after_span,
        place=place,
        images=images,
        same_media=same_media,
        known_pads=known_pads,
        allowed=set(ripple_track_ids(project, [track_id])),
        ignored=IgnoredWordRegions(project),
    )
    pieces: list[TimelineClipSpan] = []
    cursor = float(before_span[1])
    for placement in sorted(
        st.map_timeline_spans(track_id, before_span[1], after_span[0]),
        key=lambda piece: piece.timeline_start,
    ):
        if abs(float(placement.timeline_start) - cursor) > 1e-6:
            return CutRejected("source_geometry")
        cursor = float(placement.timeline_end)
        pieces.extend(_quiet_pieces_for_placement(ctx, placement))
    if abs(cursor - float(after_span[0])) > 1e-6:
        return CutRejected("source_geometry")
    return OriginalQuietSupport(tuple(pieces))


def pause_neighbours(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    timeline: SessionTimeline | None = None,
    span: tuple[float, float] | None = None,
) -> tuple[TranscriptWord | None, TranscriptWord | None]:
    """The kept words a pause sits between, from the transcript with no source id.

    A lane of a speaker split that says nothing on one side of the pause has the next word
    that another lane of the split says there: they are one recording. With *span*, the pause's
    place, a word cut there can still play in a copy of the passage: it is not beside the pause.
    """
    st = timeline or SessionTimeline(project)
    place = _repeated_place(st, track_id, span)

    def nearest(words: list[TranscriptWord], *, after: bool) -> TranscriptWord | None:
        count = 1 if place is None else _WORDS_BESIDE
        words = nsmallest(count, words, key=lambda w: w.start if after else -w.end)
        if place is None:
            return next(iter(words), None)
        spans = _word_spans(st, track_id, words, place, after=after)
        heard = [(span, word) for span, word in zip(spans, words, strict=True) if span is not None]
        pick = min if after else max
        return pick(heard, key=lambda found: found[0], default=(None, None))[1]

    def around(lanes: Iterable[str]) -> tuple[TranscriptWord | None, TranscriptWord | None]:
        words = [
            word
            for lane in lanes
            if (transcript := project.transcript_for_source(lane, None)) is not None
            for word in transcript.words
            if not word.suppressed and not word.ignored and word.end > word.start
        ]
        return (
            nearest([w for w in words if w.end <= start + 1e-6], after=False),
            nearest([w for w in words if w.start >= end - 1e-6], after=True),
        )

    before, after = around([track_id])
    if before is None or after is None:
        others = around(sorted(split_siblings(project, track_id)))
        before, after = before or others[0], after or others[1]
    return before, after


def pause_words(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    timeline: SessionTimeline | None = None,
    span: tuple[float, float] | None = None,
) -> tuple[TranscriptWord, TranscriptWord] | CutRejected:
    before, after = pause_neighbours(project, track_id, start, end, timeline=timeline, span=span)
    if before is None or after is None:
        return CutRejected("no_air")
    st = timeline or SessionTimeline(project)
    place = _repeated_place(st, track_id, span)
    if None in _spans_beside(st, track_id, (before, after), place):
        return CutRejected("source_geometry")
    return before, after


class HeldPauseSpan(NamedTuple):
    lo: float
    hi: float
    word_gap: float


def held_pause_observation_span(
    project: EpisodeProject,
    edit: EditDecision,
    span: tuple[float, float],
    words: tuple[TranscriptWord, TranscriptWord],
    defaults: EffectiveConfig,
    *,
    timeline: SessionTimeline | None = None,
) -> HeldPauseSpan:
    """The timeline span a held pause is observed over and the gap between its words."""
    track_id = require_track_id(edit)
    st = timeline or SessionTimeline(project)
    place = _repeated_place(st, track_id, span)
    before_span, after_span = _spans_beside(st, track_id, words, place)
    assert before_span is not None and after_span is not None
    reach = fade_reach_sec(project, edit, defaults)
    return HeldPauseSpan(
        min(float(span[0]) - reach, float(before_span[0])),
        max(float(span[1]) + reach, float(after_span[1])),
        float(after_span[0] - before_span[1]),
    )

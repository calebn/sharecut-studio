from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple, cast

from pydantic import ValidationError

from podcast_mcp.config.defaults import DEFAULT_MICRO_FADE_MS, EffectiveConfig, join_micro_fade_ms
from podcast_mcp.edits.clip_fades import ClipFadeEdit
from podcast_mcp.edits.clipping_regions import clip_clipping_payload, clip_clipping_truncated
from podcast_mcp.edits.comment_remap import (
    remap_review_anchors_for_cuts,
    shift_review_anchors_for_insert,
)
from podcast_mcp.edits.cut_speech import cut_speech_params
from podcast_mcp.edits.edit_log import archive_timeline_op, seam_source_by_track
from podcast_mcp.edits.inaudible_cuts import optimize_timeline_cut_range
from podcast_mcp.edits.join_modes import (
    auto_join_fade_cap_ms,
    clamp_clip_fades,
    join_fade_max_ms,
)
from podcast_mcp.edits.pad_binding import PadSeam, reusable_selection
from podcast_mcp.edits.reinsert import capture_anchors, capture_seams
from podcast_mcp.edits.ripple import (
    RippleRemoval,
    TrackExtent,
    TrimPlan,
    apply_trim_geometry,
    ripple_insert_clips,
    ripple_remove_clips,
    ripple_track_ids,
)
from podcast_mcp.edits.session_air import GeometricPause, MeasuredPause
from podcast_mcp.edits.split_restorer import build_rejoin_split, make_split_pair, split_piece
from podcast_mcp.edits.transcript_search import (
    TranscriptMatch,
    search_transcript,
    timeline_span_for_source,
)
from podcast_mcp.engines.clips_ops import (
    JOIN_GAP_TOLERANCE_SEC,
    MuteIndex,
    RangeEdgeFade,
    clips_for_track,
    extract_clips_in_timeline_range,
    join_render_fields,
    new_clip_id,
    place_clips_at,
    punch_timeline_range_from_clips,
    recording_key,
    remove_timeline_range_from_clips,
    set_track_clips,
    source_duration_sec,
    split_clip_at,
    split_micro_fade_ms,
    update_timeline_duration,
)
from podcast_mcp.engines.clips_ops import (
    move_clips as move_clips_bounds,
)
from podcast_mcp.engines.clips_ops import (
    roll_clip_join as roll_clip_join_bounds,
)
from podcast_mcp.engines.mute_regions import (
    IgnoredWordRegions,
    mute_regions_overlapping,
    mute_regions_payload,
    nonlinear_fade_curves_payload,
    nonzero_gain_payload,
)
from podcast_mcp.engines.room_tone import (
    OwnQuietSample,
    RecordedBedSample,
    SampleAbsent,
)
from podcast_mcp.engines.room_tone_synth import (
    MUTE_FADE_SLACK_SEC,
    SynthSample,
    register_synth_source,
    room_tone_for_gap,
)
from podcast_mcp.engines.room_tone_tiles import CROSSFADE_MS, tile_span
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    origin_track_id_for_clip,
    shift_at,
)
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.engines.transcript_sync import (
    apply_batch_transcript_removes,
    apply_source_transcript_removes,
    restore_archived_words,
    timeline_removes_by_transcript,
)
from podcast_mcp.models import (
    CLIP_GAIN_MAX_DB,
    CLIP_GAIN_MIN_DB,
    BoundPadLane,
    ChapterMarker,
    Clip,
    ClipBleedRestore,
    ClipJoinMode,
    ClipMuteRegion,
    CutSpeech,
    EditMode,
    EpisodeProject,
    FadeCurve,
    ReinsertClips,
    RoomToneFill,
    SplitClipPair,
    TrackRole,
)
from podcast_mcp.util.change_summary import change_summary
from podcast_mcp.util.coded_error import CodedError, CodedKeyError, CodedValueError
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.text import normalize_text
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.tracks import dialogue_track_ids, recording_audio_path, unknown_track


def _edge_on_timeline(
    original: Clip, source_edge: float, side: Literal["left", "right"]
) -> float | None:
    if original.timing is None:
        return source_edge + shift_at(original, source_edge)
    for src_a, src_b, tl_a in original.virtual_pieces():
        if side == "left" and src_a + 1e-6 < source_edge <= src_b + 1e-6:
            return tl_a + (source_edge - src_a) * original.time_scale
        if side == "right" and src_a - 1e-6 <= source_edge < src_b - 1e-6:
            return tl_a + (source_edge - src_a) * original.time_scale
    return None


def _optimized_ripple_span(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    use_inaudible_opt: bool | None,
    *,
    defaults: EffectiveConfig,
    timeline: SessionTimeline | None = None,
) -> tuple[float, float]:
    """The median of each dialogue track's inaudible-optimized bounds for one cut."""
    opts = [
        optimize_timeline_cut_range(
            project,
            tid,
            timeline_start,
            timeline_end,
            force_enabled=use_inaudible_opt,
            timeline=timeline,
            defaults=defaults,
        )
        for tid in dialogue_track_ids(project)
    ]
    if not opts:
        return timeline_start, timeline_end
    starts, ends = sorted(o.start for o in opts), sorted(o.end for o in opts)
    mid = len(opts) // 2
    return (starts[0], ends[-1]) if ends[mid] <= starts[mid] else (starts[mid], ends[mid])


def plan_ripple_delete(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    edited_track_ids: list[str] | tuple[str, ...] = (),
    use_inaudible_opt: bool | None = None,
    timeline: SessionTimeline | None = None,
    defaults: EffectiveConfig,
) -> RippleRemoval:
    """The span :func:`_write_ripple_delete` removes after inaudible optimization.

    ``edited_track_ids`` name whose speech the cut means to remove; the speech guard
    protects every other track's speech in the span.
    """
    if timeline_end <= timeline_start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )
    s, e = _optimized_ripple_span(
        project,
        timeline_start,
        timeline_end,
        use_inaudible_opt,
        defaults=defaults,
        timeline=timeline,
    )
    return RippleRemoval.of(
        [TrackExtent(tid, s, e) for tid in dict.fromkeys(edited_track_ids)], unselected=[(s, e)]
    )


@dataclass(frozen=True)
class RippledSpan:
    """One span a ripple removed: its seam clocks and, when restorable, how to put it back."""

    start: float
    end: float
    per_track_source: dict[str, list[float]]
    inverse: ReinsertClips | None
    chapters_before: tuple[ChapterMarker, ...] = ()


def _write_ripple_delete(
    project: EpisodeProject,
    removal: RippleRemoval,
    *,
    record_log: bool = True,
    params: dict[str, Any] | None = None,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
    remap_anchors: bool = True,
    restorable: bool = True,
    spans_out: list[RippledSpan] | None = None,
    pad_follows: bool = False,
) -> dict[str, Any]:
    """Ripple-remove ``removal`` on every :func:`ripple_track_ids` track.

    Spans apply latest first, each with its transcript archive, comment remap and
    (with ``record_log``) one applied-edit record carrying its :class:`ReinsertClips`
    inverse. ``spans_out`` receives every span in timeline order with the same inverse,
    so a caller that archives on its own (``record_log=False``) writes one record per
    span. The returned change summary echoes the first span's ``timeline_start``/
    ``timeline_end`` and ``per_track_source`` (``{track_id: [pre, post]}`` seam clocks
    from :func:`seam_source_by_track`). Add the key to any schema or typed output built
    over it. ``remap_anchors=False`` leaves comments and chapters where they are; that
    caller owns the anchors, so the cut has no inverse unless ``restorable`` and
    ``remap_anchors`` both hold. The combined transcript is left to the commit hook
    (``ws.mutate`` or a pipeline step).
    """
    tracks = ripple_track_ids(project, removal.edited_track_ids)
    done: list[RippledSpan] = []
    for start, end in reversed(removal.spans):
        bounds = [(start, end)]
        comments, chapters = project.review.comments, project.editorial.chapters
        clips_before = ripple_remove_clips(project, bounds, tracks, defaults=defaults)
        apply_batch_transcript_removes(project, bounds, clips_before)
        collapse = not pad_follows or start != removal.spans[0][0]
        if remap_anchors:
            remap_review_anchors_for_cuts(project, bounds, collapse=collapse)
        per_track_source = seam_source_by_track(clips_before, start, end)
        inverse = None
        if restorable and remap_anchors:
            seams, edges = capture_seams(clips_before, project, start, end, defaults=defaults)
            inverse = ReinsertClips(
                duration_sec=end - start,
                tracks=seams,
                anchors=capture_anchors(project, comments, chapters, start, end, collapse=collapse),
                edges=edges,
            )
        done.append(RippledSpan(start, end, per_track_source, inverse, tuple(chapters)))
        if record_log:
            archive_timeline_op(
                project,
                operation="ripple_delete",
                track_ids=tracks,
                timeline_start=start,
                timeline_end=end,
                params={
                    **(params or {}),
                    "per_track_source": per_track_source,
                    **cut_speech_params(cut_speech),
                },
                inverse=inverse,
            )
    update_timeline_duration(project)
    spans = done[::-1]
    first = spans[0]
    if spans_out is not None:
        spans_out.extend(spans)
    return change_summary(
        project,
        operation="ripple_delete",
        affected_tracks=tracks,
        **{
            **(params or {}),
            "timeline_start": first.start,
            "timeline_end": first.end,
            "span_count": len(spans),
            "per_track_source": first.per_track_source,
            **cut_speech_params(cut_speech),
        },
    )


def ripple_delete_range(
    project: EpisodeProject,
    removal: RippleRemoval,
    *,
    record_log: bool = True,
    params: dict[str, Any] | None = None,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
    remap_anchors: bool = False,
) -> dict[str, Any]:
    """Ripple-remove ``removal`` for a caller that remaps comments and rebuilds on its own."""
    return _write_ripple_delete(
        project,
        removal,
        record_log=record_log,
        params=params,
        cut_speech=cut_speech,
        defaults=defaults,
        remap_anchors=remap_anchors,
    )


def _write_punch_delete(
    project: EpisodeProject,
    track_id: str,
    timeline_start: float,
    timeline_end: float,
    *,
    record_log: bool = True,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Remove audio on one track only; leave a silence hole (no peer ripple).

    Like :func:`_write_ripple_delete`, the returned summary echoes the held
    ``timeline_start``/``timeline_end`` and ``per_track_source`` (seam clocks)
    even with ``record_log=False``.
    """
    clips_before = clips_for_track(project, track_id)
    updated = punch_timeline_range_from_clips(
        clips_before, timeline_start, timeline_end, defaults=defaults
    )
    set_track_clips(project, track_id, updated)

    removes_by_transcript = timeline_removes_by_transcript(
        project, clips_before, [(timeline_start, timeline_end)]
    )
    if removes_by_transcript:
        apply_source_transcript_removes(project, removes_by_transcript)
    update_timeline_duration(project)
    per_track_source = seam_source_by_track({track_id: clips_before}, timeline_start, timeline_end)
    if record_log:
        archive_timeline_op(
            project,
            operation="punch_delete",
            track_ids=[track_id],
            timeline_start=timeline_start,
            timeline_end=timeline_end,
            params={
                "use_inaudible_opt": False,
                "scope": "track",
                "per_track_source": per_track_source,
            },
        )
    return change_summary(
        project,
        operation="punch_delete",
        affected_tracks=[track_id],
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        use_inaudible_opt=False,
        per_track_source=per_track_source,
    )


def plan_ripple_delete_text(
    project: EpisodeProject,
    query: str,
    *,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> RippleRemoval:
    """The ripple removal for the first transcript match of ``query``, its speaker edited."""
    matches = search_transcript(project, query, defaults=defaults)
    if not matches:
        raise CodedValueError(f"no transcript match for {query!r}", code="no_transcript_match")
    m = matches[0]
    if m.timeline_start is None or m.timeline_end is None:
        raise CodedValueError(
            f"transcript match for {query!r} falls in removed timeline material. Search for a phrase that is still on the timeline.",
            code="transcript_match_removed",
        )
    return plan_ripple_delete(
        project,
        m.timeline_start,
        m.timeline_end,
        edited_track_ids=[m.track_id],
        use_inaudible_opt=use_inaudible_opt,
        defaults=defaults,
    )


def insert_gap(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    *,
    defaults: EffectiveConfig,
    shift_anchors: bool = False,
) -> dict[str, Any]:
    tracks = ripple_track_ids(project)
    ripple_insert_clips(project, at_time, duration_sec, tracks, defaults=defaults)
    if shift_anchors:
        shift_review_anchors_for_insert(project, at_time, duration_sec)
    # Words stay in source coordinates; only clip placement moves.
    return change_summary(
        project,
        operation="insert_gap",
        affected_tracks=tracks,
        at_time=at_time,
        duration_sec=duration_sec,
    )


def move_segment(
    project: EpisodeProject,
    source_start: float,
    source_end: float,
    insert_at: float,
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    if source_end <= source_start:
        raise CodedValueError(
            "source_end must be after source_start. Pick a source_end later than source_start.",
            code="range_end_before_start",
        )
    duration = source_end - source_start
    insert_point = insert_at
    if insert_at > source_end:
        insert_point = insert_at - duration
    elif insert_at > source_start:
        insert_point = source_start
    tracks = ripple_track_ids(project)
    extracted_by_track: dict[str, list[Clip]] = {}
    for tid in tracks:
        extracted_by_track[tid] = extract_clips_in_timeline_range(
            clips_for_track(project, tid),
            source_start,
            source_end,
            edge_fade=RangeEdgeFade.cut(split_micro_fade_ms(defaults)),
        )
    # Clip-only ripple: keep transcript words (source clocks). Moving remaps
    # them via the new clip placements; deleting words would orphan the audio.
    ripple_remove_clips(project, [(source_start, source_end)], tracks, defaults=defaults)
    remap_review_anchors_for_cuts(project, [(source_start, source_end)])
    insert_gap(project, insert_point, duration, defaults=defaults)
    for tid in tracks:
        clips = clips_for_track(project, tid)
        merged = place_clips_at(clips, extracted_by_track[tid], insert_point)
        set_track_clips(project, tid, merged)
    update_timeline_duration(project)
    return change_summary(
        project,
        operation="move_segment",
        affected_tracks=tracks,
        source_start=source_start,
        source_end=source_end,
        insert_at=insert_at,
    )


def _tightest_timeline_match(
    matches: list[TranscriptMatch], *, label: str, query: str
) -> TranscriptMatch:
    """Prefer the shortest mapped span (word-level over containing utterances)."""
    candidates = [
        (float(m.timeline_start), float(m.timeline_end), m)
        for m in matches
        if m.timeline_start is not None and m.timeline_end is not None
    ]
    if not candidates:
        raise CodedValueError(
            f"{label} match for {query!r} falls in removed timeline material. Search for a phrase that is still on the timeline.",
            code="transcript_match_removed",
        )
    return min(candidates, key=lambda c: (c[1] - c[0], c[0]))[2]


def _exact_phrase_match(project: EpisodeProject, query: str) -> TranscriptMatch | None:
    """Contiguous word-sequence match (avoids substring hits inside longer lines)."""

    q_words = normalize_text(query).split()
    if not q_words:
        return None
    best: TranscriptMatch | None = None
    best_len = float("inf")
    for transcript in project.transcripts:
        words = [w for w in transcript.words if not w.suppressed]
        if len(words) < len(q_words):
            continue
        norms = [normalize_text(w.text) for w in words]
        tr = project.track_by_id(transcript.track_id)
        sp = tr.speaker if tr else transcript.track_id
        for i in range(len(norms) - len(q_words) + 1):
            if norms[i : i + len(q_words)] != q_words:
                continue
            src_start = float(words[i].start)
            src_end = float(words[i + len(q_words) - 1].end)
            tl_start, tl_end = timeline_span_for_source(
                project, transcript.track_id, transcript.source_id, src_start, src_end
            )
            if tl_start is None or tl_end is None:
                continue
            span = float(tl_end) - float(tl_start)
            if span >= best_len - 1e-9:
                continue
            best_len = span
            best = TranscriptMatch(
                track_id=transcript.track_id,
                source_id=transcript.source_id,
                start=src_start,
                end=src_end,
                text=" ".join(w.text for w in words[i : i + len(q_words)]),
                speaker=sp,
                word_start_index=i,
                word_end_index=i + len(q_words) - 1,
                timeline_start=float(tl_start),
                timeline_end=float(tl_end),
            )
    return best


def _resolve_move_match(
    project: EpisodeProject, query: str, *, label: str, defaults: EffectiveConfig
) -> TranscriptMatch:
    exact = _exact_phrase_match(project, query)
    if exact is not None:
        return exact
    matches = search_transcript(project, query, defaults=defaults)
    if not matches:
        raise CodedValueError(f"no {label} match for {query!r}", code="no_transcript_match")
    return _tightest_timeline_match(matches, label=label, query=query)


def move_by_text(
    project: EpisodeProject,
    source_query: str,
    destination_query: str,
    position: str = "after",
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    src = _resolve_move_match(project, source_query, label="source", defaults=defaults)
    dst = _resolve_move_match(project, destination_query, label="destination", defaults=defaults)
    insert_at = cast(float, dst.timeline_end if position == "after" else dst.timeline_start)
    src_start = cast(float, src.timeline_start)
    src_end = cast(float, src.timeline_end)
    # Destination inside the moved span is a no-op after insert-point collapse;
    # fail loudly so agents pick a destination outside the source.
    if src_start < insert_at < src_end:
        raise CodedValueError(
            "destination lies inside the source span; choose a destination outside "
            "the text being moved",
            code="move_destination_inside_source",
        )
    return move_segment(project, src_start, src_end, insert_at, defaults=defaults)


def split_clip(
    project: EpisodeProject,
    track_id: str,
    at_time: float,
    *,
    defaults: EffectiveConfig,
    pairs_out: list[SplitClipPair] | None = None,
) -> dict[str, Any]:
    clips = clips_for_track(project, track_id)
    new_clips: list[Clip] = []
    pieces: list[dict[str, str]] = []
    split = False
    for clip in clips:
        tl_end = clip.timeline_end
        if not split and clip.timeline_start < at_time < tl_end:
            before, after = split_clip_at(clip, at_time, defaults=defaults)
            pair = make_split_pair(clip, before, after)
            if pairs_out is not None:
                pairs_out.append(pair)
            pieces.append(split_piece(pair))
            new_clips.extend([before, after])
            split = True
        else:
            new_clips.append(clip)
    if not split:
        raise CodedValueError(
            f"no clip at timeline {at_time} on track {track_id}", code="no_clip_at_time"
        )
    new_clips.sort(key=lambda c: c.timeline_start)
    set_track_clips(project, track_id, new_clips)
    update_timeline_duration(project)
    return change_summary(
        project, operation="split_clip", affected_tracks=[track_id], split_pieces=pieces
    )


def split_clips_at(
    project: EpisodeProject,
    at_time: float,
    track_ids: list[str] | None = None,
    *,
    record_log: bool = True,
    defaults: EffectiveConfig,
    pairs_out: list[SplitClipPair] | None = None,
) -> dict[str, Any]:
    """Split clips on one or more tracks at a shared timeline timecode.

    Tracks with no clip at *at_time* are skipped. Raises if none split.
    When *track_ids* is None/empty, uses all dialogue tracks.
    """
    tracks = list(track_ids) if track_ids else dialogue_track_ids(project)
    if not tracks:
        raise CodedValueError(
            "no tracks to split. Pass at least one track.", code="no_tracks_to_split"
        )
    affected: list[str] = []
    skipped: list[str] = []
    pieces: list[dict[str, str]] = []
    pairs: list[SplitClipPair] = []
    for tid in tracks:
        try:
            result = split_clip(project, tid, at_time, defaults=defaults, pairs_out=pairs)
            pieces.extend(result["split_pieces"])
            affected.append(tid)
        except ValueError:
            skipped.append(tid)
    if not affected:
        raise CodedValueError(
            f"no clip at timeline {at_time} on tracks {tracks}", code="no_clip_at_time"
        )
    split_source_by_track = {p.track_id: p.split_source_sec for p in pairs}
    if pairs_out is not None:
        pairs_out.extend(pairs)
    if record_log:
        archive_timeline_op(
            project,
            operation="split_clips_at",
            track_ids=affected,
            timeline_start=at_time,
            timeline_end=at_time,
            params={
                "at_time": at_time,
                "track_ids": affected,
                "skipped_track_ids": skipped,
                "split_source_by_track": split_source_by_track,
            },
            inverse=build_rejoin_split(pairs),
        )
    return change_summary(
        project,
        operation="split_clips_at",
        affected_tracks=affected,
        at_time=at_time,
        skipped_track_ids=skipped,
        split_source_by_track=split_source_by_track,
        split_pieces=pieces,
    )


def _clips_by_id(project: EpisodeProject, clip_ids: list[str]) -> list[Clip]:
    if not clip_ids:
        raise CodedValueError(
            "clip_ids required. Pass at least one clip id.", code="clip_ids_required"
        )
    by_id = {c.id: c for c in project.clips}
    missing = [cid for cid in clip_ids if cid not in by_id]
    if missing:
        raise CodedKeyError(f"unknown clip_id(s): {missing}", code="clip_not_found")
    return [by_id[cid] for cid in clip_ids]


def plan_delete_clips(project: EpisodeProject, clip_ids: list[str]) -> RippleRemoval:
    """What a ripple delete of ``clip_ids`` removes; each clip selects only its own extent."""
    return RippleRemoval.of(
        TrackExtent(c.track_id, c.timeline_start, c.timeline_end)
        for c in _clips_by_id(project, clip_ids)
    )


def _write_ripple_delete_clips(
    project: EpisodeProject,
    clip_ids: list[str],
    removal: RippleRemoval,
    *,
    record_log: bool = True,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Ripple-delete the selected clips' spans on every :func:`ripple_track_ids` track."""
    track_ids = sorted({c.track_id for c in _clips_by_id(project, clip_ids)})
    report = _write_ripple_delete(
        project,
        removal,
        record_log=False,
        cut_speech=cut_speech,
        defaults=defaults,
        restorable=False,
    )
    if record_log:
        archive_timeline_op(
            project,
            operation="ripple_delete_clips",
            track_ids=track_ids,
            params={
                "clip_ids": list(clip_ids),
                "mode": EditMode.RIPPLE.value,
                "cut_spans": {
                    tid: [list(r) for r in removal.spans] for tid in report["affected_tracks"]
                },
                **cut_speech_params(cut_speech),
            },
        )
    return change_summary(
        project,
        operation="ripple_delete_clips",
        affected_tracks=report["affected_tracks"],
        clip_ids=list(clip_ids),
        mode=EditMode.RIPPLE.value,
        **cut_speech_params(cut_speech),
    )


def _write_punch_delete_clips(
    project: EpisodeProject,
    clip_ids: list[str],
    *,
    record_log: bool = True,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Delete the selected clips and leave silence in their place; nothing else moves."""
    clips = _clips_by_id(project, clip_ids)
    track_ids = sorted({c.track_id for c in clips})
    # Snapshot ranges before mutating (clip ids change under punch).
    jobs = [(c.track_id, c.timeline_start, c.timeline_end) for c in clips]
    punched: dict[str, list[list[float]]] = {}
    for track_id, start, end in sorted(jobs, key=lambda j: j[1], reverse=True):
        _write_punch_delete(
            project,
            track_id,
            start,
            end,
            record_log=False,
            defaults=defaults,
        )
        punched.setdefault(track_id, []).append([start, end])
    if record_log:
        archive_timeline_op(
            project,
            operation="delete_clips",
            track_ids=track_ids,
            params={"clip_ids": list(clip_ids), "mode": EditMode.GAP.value, "cut_spans": punched},
        )
    return change_summary(
        project,
        operation="delete_clips",
        affected_tracks=track_ids,
        clip_ids=list(clip_ids),
        mode=EditMode.GAP.value,
    )


def _write_punch_delete_range(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    track_ids: list[str],
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Leave silence over ``[timeline_start, timeline_end)`` on ``track_ids``; nothing moves."""
    if timeline_end <= timeline_start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )
    if not track_ids:
        raise CodedValueError(
            "track_ids required. Pass at least one track id.", code="track_ids_empty"
        )
    for tid in track_ids:
        _write_punch_delete(
            project,
            tid,
            timeline_start,
            timeline_end,
            defaults=defaults,
        )
    return change_summary(
        project,
        operation="punch_delete",
        affected_tracks=list(track_ids),
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        mode=EditMode.GAP.value,
    )


def duplicate_segment(
    project: EpisodeProject,
    source_start: float,
    source_end: float,
    insert_at: float,
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    duration = source_end - source_start
    tracks = ripple_track_ids(project)
    extracted_by_track: dict[str, list[Clip]] = {}
    for tid in tracks:
        extracted_by_track[tid] = extract_clips_in_timeline_range(
            clips_for_track(project, tid),
            source_start,
            source_end,
            edge_fade=RangeEdgeFade.cut(split_micro_fade_ms(defaults)),
        )
    insert_gap(project, insert_at, duration, defaults=defaults)
    for tid in tracks:
        clips = clips_for_track(project, tid)
        merged = place_clips_at(clips, extracted_by_track[tid], insert_at)
        set_track_clips(project, tid, merged)
    update_timeline_duration(project)
    return change_summary(project, operation="duplicate_segment", affected_tracks=tracks)


def copy_segment(
    project: EpisodeProject,
    start: float,
    end: float,
    track_ids: list[str] | None = None,
) -> dict[str, Any]:
    """The clipboard Studio Copy holds for ``[start, end)``: ``duration`` + ``extracts``.

    Mirrors ``extractClipsInRange`` (``gui/web/src/edit/selectionClipboard.ts``) in copy
    mode: every track with clips in range, or only ``track_ids``. A copy keeps each clip's
    own fades and curves, also where the range ends inside a clip
    (:meth:`RangeEdgeFade.keep_clip_fades`); Studio Cut, ``move_segment`` and
    ``duplicate_segment`` give those edges the split micro fade instead. ``paste_segment``
    takes it back.
    """
    if end <= start:
        raise CodedValueError(
            "end must be after start. Pick an end later than the start.",
            code="range_end_before_start",
        )
    tracks = track_ids or list(dict.fromkeys(c.track_id for c in project.clips))
    extracts = [
        {
            "track_id": clip.track_id,
            "source_start": clip.source_start,
            "source_end": clip.source_end,
            "relative_timeline_start": clip.timeline_start,
            "source_id": clip.source_id,
            "fade_in_ms": clip.fade_in_ms,
            "fade_out_ms": clip.fade_out_ms,
            **nonzero_gain_payload(clip),
            **nonlinear_fade_curves_payload(clip),
            "join_in_mode": clip.join_in_mode.value,
            "mute_regions": mute_regions_payload(clip.mute_regions),
            **(
                {"bleed_restore": clip.bleed_restore.model_dump(mode="json")}
                if clip.bleed_restore is not None
                else {}
            ),
            **({} if clip.auto_reduction else {"auto_reduction": False}),
        }
        for tid in tracks
        for clip in extract_clips_in_timeline_range(
            clips_for_track(project, tid), start, end, edge_fade=RangeEdgeFade.keep_clip_fades()
        )
    ]
    return {"duration": end - start, "extracts": extracts}


class PasteRejectedError(CodedError, ValueError):
    """A clipboard the project cannot take; ``code`` names why (also the message prefix)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}", code=code)


DEFAULT_SHORTEN_GAP_SEC = 0.35

_PASTE_EDGE_TOLERANCE_SEC = 1e-3


def _paste_number(raw: dict[str, Any], key: str, index: int) -> float:
    try:
        value = float(raw[key])
    except (KeyError, TypeError, ValueError):
        raise PasteRejectedError(
            "paste_bad_extract", f"extract {index} requires a numeric {key}"
        ) from None
    if not math.isfinite(value):
        raise PasteRejectedError("paste_bad_extract", f"extract {index} {key} must be finite")
    return value


def _paste_source_limit(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> float | None:
    if source_id is not None:
        source = project.source_by_id(source_id)
        return source.duration_sec if source else None
    track = project.track_by_id(track_id)
    return track.media.duration_sec if track and track.media else None


def _pasted_gain_db(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
        return 0.0
    return round(min(CLIP_GAIN_MAX_DB, max(CLIP_GAIN_MIN_DB, float(raw))), 2)


def _pasted_fade_curve(raw: dict[str, Any], key: str, index: int) -> FadeCurve:
    value = raw.get(key, FadeCurve.LINEAR.value)
    try:
        return FadeCurve(value)
    except ValueError:
        raise PasteRejectedError(
            "paste_bad_extract", f"extract {index} has an unknown {key} {value!r}"
        ) from None


def _pasted_auto_reduction(raw: dict[str, Any], index: int) -> bool:
    value = raw.get("auto_reduction", True)
    if not isinstance(value, bool):
        raise PasteRejectedError(
            "paste_bad_extract", f"extract {index} has an invalid auto_reduction {value!r}"
        )
    return value


def _clips_from_paste(
    project: EpisodeProject, extracts: list[dict[str, Any]], *, mode: EditMode
) -> dict[str, list[Clip]]:
    roles = (
        (TrackRole.DIALOGUE, TrackRole.MUSIC, TrackRole.SFX)
        if mode is EditMode.GAP
        else (TrackRole.DIALOGUE,)
    )
    by_track: dict[str, list[Clip]] = {
        track.id: [] for track in project.tracks if track.role in roles
    }
    for index, raw in enumerate(extracts):
        tid = str(raw.get("track_id"))
        if tid not in by_track:
            raise PasteRejectedError(
                "paste_unknown_track", f"extract {index} names unknown track {tid!r}"
            )
        source_id = raw.get("source_id")
        if source_id is not None and project.source_by_id(str(source_id)) is None:
            raise PasteRejectedError(
                "paste_unknown_source", f"extract {index} names unknown source {source_id!r}"
            )
        src_start = _paste_number(raw, "source_start", index)
        src_end = _paste_number(raw, "source_end", index)
        relative_start = (
            _paste_number(raw, "relative_timeline_start", index)
            if "relative_timeline_start" in raw
            else 0.0
        )
        limit = _paste_source_limit(project, tid, None if source_id is None else str(source_id))
        if (
            src_start < 0
            or src_end <= src_start
            or relative_start < 0
            or (limit is not None and src_end > limit + _PASTE_EDGE_TOLERANCE_SEC)
        ):
            raise PasteRejectedError(
                "paste_bad_range",
                f"extract {index} source range [{src_start}, {src_end}) with timeline offset "
                f"{relative_start} does not fit track {tid!r}"
                + (f" (source length {limit})" if limit is not None else ""),
            )
        try:
            join_mode = ClipJoinMode(str(raw.get("join_in_mode", ClipJoinMode.FADE.value)))
        except ValueError:
            join_mode = ClipJoinMode.FADE
        parsed_mutes: list[ClipMuteRegion] = []
        mute_raw = raw.get("mute_regions") or []
        if isinstance(mute_raw, list):
            for item in mute_raw:
                try:
                    parsed_mutes.append(ClipMuteRegion.model_validate(item))
                except ValidationError:
                    continue

        try:
            restore = (
                ClipBleedRestore.model_validate(raw["bleed_restore"])
                if raw.get("bleed_restore") is not None
                else None
            )
        except (ValidationError, TypeError) as exc:
            raise PasteRejectedError(
                "paste_bad_extract", f"extract {index} has invalid automatic mute or bleed Restore"
            ) from exc
        by_track[tid].append(
            Clip(
                id=new_clip_id(),
                track_id=tid,
                source_start=src_start,
                source_end=src_end,
                timeline_start=relative_start,
                source_id=None if source_id is None else str(source_id),
                fade_in_ms=int(raw.get("fade_in_ms", 0) or 0),
                fade_out_ms=int(raw.get("fade_out_ms", 0) or 0),
                fade_in_curve=_pasted_fade_curve(raw, "fade_in_curve", index),
                fade_out_curve=_pasted_fade_curve(raw, "fade_out_curve", index),
                gain_db=_pasted_gain_db(raw.get("gain_db")),
                join_in_mode=join_mode,
                mute_regions=mute_regions_overlapping(parsed_mutes, src_start, src_end),
                auto_reduction=_pasted_auto_reduction(raw, index),
                bleed_restore=restore,
            )
        )
    return by_track


def paste_segment(
    project: EpisodeProject,
    insert_at: float,
    duration: float,
    extracts: list[dict[str, Any]],
    *,
    mode: EditMode,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Paste pre-extracted clips at ``insert_at`` on their own tracks.

    Ripple opens ``duration`` of time on every :func:`ripple_track_ids` track first.
    Gap pastes over: it replaces ``[insert_at, insert_at + duration)`` on the named
    dialogue, music or sound-effect tracks. A clipboard naming an ineligible track,
    unknown source or impossible range raises ``PasteRejectedError`` before anything changes.
    """
    if not math.isfinite(duration) or duration <= 0:
        raise CodedValueError(
            "duration must be positive. Pass more than 0 seconds.", code="out_of_range"
        )
    by_track = {
        tid: clips
        for tid, clips in _clips_from_paste(project, extracts, mode=mode).items()
        if clips
    }
    if mode is EditMode.RIPPLE:
        affected = ripple_track_ids(project, by_track)
        ripple_insert_clips(project, insert_at, duration, affected, defaults=defaults)
    else:
        affected = sorted(by_track)
        overwritten = {tid: clips_for_track(project, tid) for tid in affected}
        for tid, clips in overwritten.items():
            set_track_clips(
                project,
                tid,
                punch_timeline_range_from_clips(
                    clips, insert_at, insert_at + duration, defaults=defaults
                ),
            )
        apply_batch_transcript_removes(project, [(insert_at, insert_at + duration)], overwritten)
    for tid, extracted in by_track.items():
        merged = place_clips_at(clips_for_track(project, tid), extracted, insert_at)
        set_track_clips(project, tid, merged)
    update_timeline_duration(project)
    return change_summary(
        project,
        operation="paste_segment",
        affected_tracks=affected,
        insert_at=insert_at,
        duration=duration,
        mode=mode.value,
    )


def set_clip_fade(
    project: EpisodeProject,
    clip_id: str,
    fade_in_ms: int,
    fade_out_ms: int,
    *,
    fade_in_curve: FadeCurve | None = None,
    fade_out_curve: FadeCurve | None = None,
) -> dict[str, Any]:
    """Set one clip's edge fades. A manual edit: only the clip bounds apply, and the result
    reports the applied lengths and whether they were clamped to the clip.
    """
    clip = next((c for c in project.clips if c.id == clip_id), None)
    if not clip:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    applied = _write_clip_fade(clip, fade_in_ms, fade_out_ms, fade_in_curve, fade_out_curve)
    return change_summary(
        project,
        operation="set_clip_fade",
        affected_tracks=[clip.track_id],
        fade_in_ms=applied.fade_in_ms,
        fade_out_ms=applied.fade_out_ms,
        clamped=applied.clamped,
    )


def set_clips_fade(project: EpisodeProject, fades: Sequence[ClipFadeEdit]) -> dict[str, Any]:
    """Set every edit's fades and curves as ``set_clip_fade`` does; an unknown clip changes none."""
    by_id = {c.id: c for c in project.clips}
    missing = next((f.clip_id for f in fades if f.clip_id not in by_id), None)
    if missing is not None:
        raise CodedValueError(f"unknown clip_id: {missing!r}", code="clip_not_found")
    applied = [
        (
            fade.clip_id,
            _write_clip_fade(
                by_id[fade.clip_id],
                fade.fade_in_ms,
                fade.fade_out_ms,
                fade.fade_in_curve,
                fade.fade_out_curve,
            ),
        )
        for fade in fades
    ]
    return change_summary(
        project,
        operation="set_clips_fade",
        affected_tracks=sorted({by_id[f.clip_id].track_id for f in fades}),
        clamped=any(a.clamped for _, a in applied),
        fades=[
            {
                "clip_id": clip_id,
                "fade_in_ms": a.fade_in_ms,
                "fade_out_ms": a.fade_out_ms,
                "clamped": a.clamped,
            }
            for clip_id, a in applied
        ],
    )


class _AppliedFade(NamedTuple):
    fade_in_ms: int
    fade_out_ms: int
    clamped: bool


def _write_clip_fade(
    clip: Clip,
    fade_in_ms: int,
    fade_out_ms: int,
    fade_in_curve: FadeCurve | None,
    fade_out_curve: FadeCurve | None,
) -> _AppliedFade:
    want = (int(fade_in_ms), int(fade_out_ms))
    clip.fade_in_ms, clip.fade_out_ms = clamp_clip_fades(clip, *want)
    if fade_in_curve is not None:
        clip.fade_in_curve = fade_in_curve
    if fade_out_curve is not None:
        clip.fade_out_curve = fade_out_curve
    return _AppliedFade(
        clip.fade_in_ms, clip.fade_out_ms, (clip.fade_in_ms, clip.fade_out_ms) != want
    )


def set_clip_gain(project: EpisodeProject, clip_id: str, gain_db: float) -> dict[str, Any]:
    clip = next((c for c in project.clips if c.id == clip_id), None)
    if not clip:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    clip.gain_db = _checked_gain_db(gain_db)
    return change_summary(project, operation="set_clip_gain", affected_tracks=[clip.track_id])


def set_clips_gain(project: EpisodeProject, gains: Sequence[tuple[str, float]]) -> dict[str, Any]:
    by_id = {c.id: c for c in project.clips}
    missing = next((cid for cid, _ in gains if cid not in by_id), None)
    if missing is not None:
        raise CodedValueError(f"unknown clip_id: {missing!r}", code="clip_not_found")
    for cid, gain_db in gains:
        by_id[cid].gain_db = _checked_gain_db(gain_db)
    return change_summary(
        project,
        operation="set_clips_gain",
        affected_tracks=sorted({by_id[cid].track_id for cid, _ in gains}),
    )


def set_clip_auto_reduction(
    project: EpisodeProject, clip_id: str, auto_reduction: bool
) -> dict[str, Any]:
    """Enable or bypass automatic track bleed reduction on one clip."""
    clip = next((c for c in project.clips if c.id == clip_id), None)
    if not clip:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    clip.auto_reduction = bool(auto_reduction)
    return change_summary(
        project, operation="set_clip_auto_reduction", affected_tracks=[clip.track_id]
    )


def _checked_gain_db(value: float) -> float:
    if not CLIP_GAIN_MIN_DB <= value <= CLIP_GAIN_MAX_DB:
        raise CodedValueError(
            f"gain_db must be between {CLIP_GAIN_MIN_DB:g} and {CLIP_GAIN_MAX_DB:g} dB",
            code="invalid_clip_gain",
        )
    return round(float(value), 2)


def _write_trim_clip_edge(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Apply a :func:`~podcast_mcp.edits.ripple.plan_trim` plan on an unpublished candidate.

    Rippling trims move every scope track by the same amount, so the episode stays in
    sync; a gap trim moves only the grabbed edge.
    """
    clip = next(c for c in project.clips if c.id == plan.clip_id)
    previous = (clip.source_start, clip.source_end, clip.timeline_start, clip.timeline_end)
    clips_before = apply_trim_geometry(project, plan, defaults=defaults)
    if plan.removal is not None:
        apply_batch_transcript_removes(project, list(plan.removal.spans), clips_before)
        remap_review_anchors_for_cuts(project, list(plan.removal.spans))
    restore_archived_words(project, {move.track_id for move in plan.moves})
    clip = next(c for c in project.clips if c.id == plan.clip_id)
    clip_ids = [move.clip_id for move in plan.moves]
    archive_timeline_op(
        project,
        operation="trim_clip_edge",
        track_ids=plan.track_ids,
        source_start=clip.source_start,
        source_end=clip.source_end,
        timeline_start=clip.timeline_start,
        timeline_end=clip.timeline_end,
        params={
            "edge": plan.edge,
            "mode": plan.mode.value,
            "clip_ids": clip_ids,
            "previous_source_start": previous[0],
            "previous_source_end": previous[1],
            "previous_timeline_start": previous[2],
            "previous_timeline_end": previous[3],
            **cut_speech_params(cut_speech),
        },
    )
    return change_summary(
        project,
        operation="trim_clip_edge",
        affected_tracks=plan.track_ids,
        clip_id=plan.clip_id,
        edge=plan.edge,
        source_sec=plan.moves[0].source_sec,
        mode=plan.mode.value,
        clip_ids=clip_ids,
        **cut_speech_params(cut_speech),
    )


def move_clips(
    project: EpisodeProject, clips: list[dict[str, Any]], *, defaults: EffectiveConfig
) -> dict[str, Any]:
    """Reposition clips (session timeline + optional track). Not MoveSegment."""

    if not isinstance(clips, list) or not clips:
        raise CodedValueError(
            "clips must be a non-empty list. Pass at least one clip to move.",
            code="missing_argument",
        )
    before: dict[str, tuple[str, float, float]] = {}
    for raw in clips:
        if not isinstance(raw, Mapping):
            raise CodedValueError(
                "each clip move must be an object. Pass each move as an object with a clip id and a new start.",
                code="clip_move_invalid",
            )
        cid = str(raw["clip_id"])
        clip = next((c for c in project.clips if c.id == cid), None)
        if clip is None:
            raise CodedValueError(f"unknown clip_id: {cid!r}", code="clip_not_found")
        before[cid] = (clip.track_id, clip.timeline_start, clip.timeline_end)
    moved = move_clips_bounds(project, clips)
    track_ids = sorted({c.track_id for c in moved} | {t for t, _, _ in before.values()})
    tl_lo = min(c.timeline_start for c in moved)
    tl_hi = max(c.timeline_end for c in moved)
    for _tid, old_start, old_end in before.values():
        tl_lo = min(tl_lo, old_start)
        tl_hi = max(tl_hi, old_end)
    archive_timeline_op(
        project,
        operation="move_clips",
        track_ids=track_ids,
        timeline_start=tl_lo,
        timeline_end=tl_hi,
        params={
            "clips": [
                {
                    "clip_id": c.id,
                    "track_id": c.track_id,
                    "timeline_start": c.timeline_start,
                    "previous_track_id": before[c.id][0],
                    "previous_timeline_start": before[c.id][1],
                }
                for c in moved
            ]
        },
    )
    return change_summary(
        project,
        operation="move_clips",
        affected_tracks=track_ids,
        clip_ids=[c.id for c in moved],
    )


def roll_clip_join(
    project: EpisodeProject,
    left_clip_id: str,
    right_clip_id: str,
    delta_sec: float,
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    left = next((c for c in project.clips if c.id == left_clip_id), None)
    right = next((c for c in project.clips if c.id == right_clip_id), None)
    if not left or not right:
        raise CodedValueError("unknown clip id for roll join", code="clip_not_found")
    old_left_end = left.source_end
    old_right_start = right.source_start
    old_right_tl = right.timeline_start
    roll_clip_join_bounds(project, left_clip_id, right_clip_id, delta_sec)
    restore_archived_words(project, {left.track_id})
    left = next(c for c in project.clips if c.id == left_clip_id)
    right = next(c for c in project.clips if c.id == right_clip_id)
    archive_timeline_op(
        project,
        operation="roll_clip_join",
        track_ids=[left.track_id],
        source_start=left.source_end,
        source_end=right.source_start,
        timeline_start=left.timeline_end,
        timeline_end=right.timeline_start,
        params={
            "left_clip_id": left_clip_id,
            "right_clip_id": right_clip_id,
            "delta_sec": delta_sec,
            "previous_left_source_end": old_left_end,
            "previous_right_source_start": old_right_start,
            "previous_right_timeline_start": old_right_tl,
        },
    )
    return change_summary(
        project,
        operation="roll_clip_join",
        affected_tracks=[left.track_id],
        left_clip_id=left_clip_id,
        right_clip_id=right_clip_id,
        delta_sec=delta_sec,
        left_source_end=left.source_end,
        right_source_start=right.source_start,
    )


def plan_shorten_word_gaps(
    project: EpisodeProject,
    max_gap_sec: float = DEFAULT_SHORTEN_GAP_SEC,
    *,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> RippleRemoval | None:
    """Pause excess beyond ``max_gap_sec`` between each track's words, or ``None``.

    Each span is edited by the track whose pause it shortens; another track talking in
    that pause is the speech the guard protects.
    """
    st = SessionTimeline(project)
    spans: list[TrackExtent] = []
    for tr in project.transcripts:
        words = tr.words
        source_spans: list[tuple[SourceSec, SourceSec]] = []
        for i in range(len(words) - 1):
            gap = words[i + 1].start - words[i].end
            if gap > max_gap_sec:
                trim = gap - max_gap_sec
                src_start = words[i].end
                src_end = words[i].end + trim
                source_spans.append((SourceSec(src_start), SourceSec(src_end)))
        for mapped in st.map_source_spans(tr.track_id, source_spans):
            for s, e in mapped:
                start, end = _optimized_ripple_span(
                    project, float(s), float(e), use_inaudible_opt, defaults=defaults
                )
                spans.append(TrackExtent(tr.track_id, start, end))
    return RippleRemoval.of(spans) if spans else None


def list_clips(
    project: EpisodeProject,
    track_id: str | None = None,
    *,
    secret: bytes,
    include_timing_steps: bool = False,
    defaults: EffectiveConfig | None = None,
) -> dict[str, Any]:
    clips = project.clips
    if track_id:
        clips = [c for c in clips if c.track_id == track_id]
    by_track: dict[str, list[dict[str, Any]]] = {}
    sources = {s.id: s for s in project.sources}
    prev_by_track: dict[str, Clip] = {}
    mutes = MuteIndex(project)
    recordings: dict[tuple[str, str | None], tuple[float | None, str | None]] = {}
    ignored_words = IgnoredWordRegions(project)
    micro_fade_ms = (
        max(0, join_micro_fade_ms(defaults)) if defaults is not None else DEFAULT_MICRO_FADE_MS
    )
    for c in sorted(clips, key=lambda x: (x.track_id, x.timeline_start)):
        src = sources.get(c.source_id) if c.source_id else None
        ignored = ignored_words.for_clip(c)
        if (c.track_id, c.source_id) not in recordings:
            known = c.source_id is None or src is not None
            recordings[c.track_id, c.source_id] = (
                source_duration_sec(project, c) if known else None,
                recording_key(project, c, secret=secret),
            )
        duration, key = recordings[c.track_id, c.source_id]
        prev = prev_by_track.get(c.track_id)
        prev_by_track[c.track_id] = c
        timed = (
            {
                "timing_steps": len(c.timing.steps),
                "timing_summary": c.timing.summary(),
                **({"timing": c.timing.row_payload(micro_fade_ms)} if include_timing_steps else {}),
            }
            if c.timing is not None
            else {}
        )
        by_track.setdefault(c.track_id, []).append(
            {
                "id": c.id,
                "track_id": c.track_id,
                "source_start": c.source_start,
                "source_end": c.source_end,
                "timeline_start": c.timeline_start,
                "timeline_end": c.timeline_end,
                "fade_in_ms": c.fade_in_ms,
                "fade_out_ms": c.fade_out_ms,
                **nonzero_gain_payload(c),
                **nonlinear_fade_curves_payload(c),
                "join_in_mode": c.join_in_mode.value,
                **join_render_fields(prev, c, project, mutes),
                "source_id": c.source_id,
                "source_duration_sec": duration,
                "recording_key": key,
                "origin_track_id": origin_track_id_for_clip(project, c),
                "mute_regions": mute_regions_payload(c.mute_regions),
                **({} if c.auto_reduction else {"auto_reduction": False}),
                # Transcript-ignored words render as mutes without being stored on the clip.
                **({"ignored_word_regions": mute_regions_payload(ignored)} if ignored else {}),
                "clipping_regions": clip_clipping_payload(src, c.source_start, c.source_end),
                "clipping_truncated": clip_clipping_truncated(src, c.source_end),
                **timed,
            }
        )
    return {
        "tracks": by_track,
        "clip_count": len(clips),
        "join_fade_limit_ms": auto_join_fade_cap_ms(project, defaults or {}),
        "join_fade_limit_default_ms": join_fade_max_ms(defaults or {}),
    }


def _pad_samples(clips: Sequence[Clip]) -> list[dict[str, Any]]:
    return [
        {
            "track_id": clip.track_id,
            "source_id": clip.source_id,
            "source_start": clip.source_start,
            "source_end": clip.source_end,
        }
        for clip in clips
    ]


def fill_with_room_tone(
    project: EpisodeProject,
    track_id: str,
    *,
    sample_duration_sec: float = 0.25,
    min_gap_sec: float = JOIN_GAP_TOLERANCE_SEC,
    within: tuple[float, float] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Fill timeline gaps between clips with the track's room tone (``engines/room_tone.py``).

    ``within`` limits the fill to the clip-free time inside ``[start, end)``; clips are
    never touched, only gaps between clips count, and a range that fills nothing raises
    ``no_source`` or ``nothing_to_fill``.

    Only gaps wider than ``min_gap_sec`` are filled; the default is the shared join
    tolerance, so a short gap at a join is left alone and plays as silence between the
    render's declick fades (#2496). A gap with no room tone near it stays a gap.
    """
    clips = clips_for_track(project, track_id)
    if within is not None:
        if not project.track_by_id(track_id):
            raise unknown_track(track_id)
        if len(clips) < 2:
            raise CodedValueError("no gap to fill in that range", code="nothing_to_fill")
    if len(clips) < 2:
        return change_summary(
            project, operation="fill_with_room_tone", affected_tracks=[track_id], pad_samples=[]
        )

    track = project.track_by_id(track_id)
    if not track:
        raise unknown_track(track_id)
    if not track.media and track.room_tone is None:
        raise CodedValueError(f"track {track_id} has no media", code="track_has_no_media")

    new_clips: list[Clip] = []
    inserted: list[Clip] = []
    absent: SampleAbsent | None = None
    covered = 0.0
    chosen: list[tuple[float, float]] = []
    for i, clip in enumerate(clips):
        new_clips.append(clip)
        if i + 1 >= len(clips):
            break
        covered = max(covered, clip.timeline_end)
        gap_start = covered if within is not None else clip.timeline_end
        gap_end = clips[i + 1].timeline_start
        if within is not None:
            gap_start, gap_end = max(gap_start, within[0]), min(gap_end, within[1])
        gap = gap_end - gap_start
        if gap <= min_gap_sec:
            continue
        span = room_tone_for_gap(
            project,
            track_id,
            gap_sec=gap,
            seed_sec=gap_start,
            near_sec=clip.source_end,
            near_source_id=clip.source_id,
            timeline_sec=gap_start,
            duration_sec=min(sample_duration_sec, gap),
            also_taken=tuple(chosen),
        )
        if isinstance(span, SampleAbsent):
            absent = span
            continue
        if isinstance(span, OwnQuietSample):
            sample_src, src_end, source_id = span.sample.start, span.sample.end, None
            chosen.append((sample_src, src_end))
        else:
            sample_src, src_end, source_id = span.start, span.end, span.source_id
        fills = _tiled_fill_clips(track_id, source_id, sample_src, src_end, gap_start, gap_end)
        new_clips.extend(fills)
        inserted.extend(fills)

    if within is not None and not inserted:
        if absent is not None:
            raise CodedValueError(f"no room tone available ({absent.cause})", code="no_source")
        raise CodedValueError("no gap to fill in that range", code="nothing_to_fill")
    set_track_clips(project, track_id, sorted(new_clips, key=lambda c: c.timeline_start))
    update_timeline_duration(project)
    # Fill clips duplicate existing source audio; word times are untouched.
    samples = _pad_samples(inserted)
    if inserted:
        archive_timeline_op(
            project,
            operation="fill_with_room_tone",
            track_ids=[track_id],
            params={
                "pad_samples": samples,
                "clips": [{"clip_id": clip.id, "track_id": clip.track_id} for clip in inserted],
            },
        )
    return change_summary(
        project,
        operation="fill_with_room_tone",
        affected_tracks=[track_id],
        pad_samples=samples,
    )


def mute_room_tone_fill(
    project: EpisodeProject, clip: Clip, src_start: float, src_end: float
) -> RoomToneFill | None:
    """Room tone to lay under ``clip``'s muted ``[src_start, src_end)``.

    An unavailable sample leaves this existing in-place mute unfilled.
    """
    lo, hi = max(src_start, clip.source_start), min(src_end, clip.source_end)
    if hi <= lo:
        return None
    length = hi - lo
    span = room_tone_for_gap(
        project,
        clip.track_id,
        gap_sec=length,
        seed_sec=lo,
        slack_sec=MUTE_FADE_SLACK_SEC,
        near_sec=(lo + hi) / 2.0,
        near_source_id=clip.source_id,
        duration_sec=length,
    )
    if isinstance(span, SampleAbsent):
        return None
    if isinstance(span, OwnQuietSample):
        start, end, source_id = span.sample.start, span.sample.end, None
    else:
        start, end, source_id = span.start, span.end, span.source_id
    return RoomToneFill(start_s=start, end_s=end, source_id=source_id)


@dataclass(frozen=True)
class LaneSample:
    track_id: str
    selection: OwnQuietSample | RecordedBedSample
    seam: PadSeam


@dataclass(frozen=True)
class LaneWithoutPlayback:
    track_id: str


@dataclass(frozen=True)
class LaneUnavailable:
    track_id: str
    cause: SampleAbsent | str


@dataclass(frozen=True)
class PauseEdgeFade:
    track_id: str
    source_id: str | None
    source_sec: float
    side: Literal["left", "right"]
    milliseconds: int
    _media: Path = field(repr=False)
    timeline_sec: float
    source_start: float
    source_end: float
    inherited_ms: int


@dataclass(frozen=True)
class RoomTonePad:
    at_time: float
    seconds: float
    lanes: tuple[LaneSample | LaneWithoutPlayback | LaneUnavailable, ...]


def _project_pad_lane(
    project: EpisodeProject,
    tid: str,
    at_time: float,
    removal: RippleRemoval | None,
    *,
    defaults: EffectiveConfig,
) -> list[Clip] | LaneUnavailable:

    track = project.track_by_id(tid)
    clips = clips_for_track(project, tid)
    if not clips and track is not None and not track.timeline_empty and track.media:
        duration = track.media.duration_sec
        if duration is None or not math.isfinite(duration) or duration <= 0:
            return LaneUnavailable(tid, "media_extent_unavailable")
        if any(origin_track_id_for_clip(project, c) == tid for c in project.clips):
            return LaneUnavailable(tid, "implicit_playback_with_parked_source")
        clips = [full_span_clip(tid, duration)]
    if removal:
        for start, end in sorted(removal.spans, reverse=True):
            clips = remove_timeline_range_from_clips(clips, start, end, defaults=defaults)
    else:
        clips = [
            piece
            for clip in clips
            for piece in (
                split_clip_at(clip, at_time, defaults=defaults)
                if clip.timeline_start + 1e-9 < at_time < clip.timeline_end - 1e-9
                else [clip]
            )
        ]
    return clips


def bind_pause_effects(
    project: EpisodeProject,
    at_time: float,
    removal: RippleRemoval,
    *,
    observation: GeometricPause | MeasuredPause,
    splice_fade_ms: int,
    defaults: EffectiveConfig,
) -> tuple[PauseEdgeFade, ...] | LaneUnavailable:
    """Bind finite effects to canonical survivors, preserving authored source fades."""

    duration = sum(end - start for start, end in removal.spans)
    fades: list[PauseEdgeFade] = []
    for tid in ripple_track_ids(project, removal.edited_track_ids):
        clips = _project_pad_lane(project, tid, at_time, removal, defaults=defaults)
        if isinstance(clips, LaneUnavailable):
            return clips
        originals = clips_for_track(project, tid)
        track = project.track_by_id(tid)
        if not originals and clips and track is not None and track.media is not None:
            extent = track.media.duration_sec
            if extent is None or not math.isfinite(extent):
                return LaneUnavailable(tid, "media_extent_unavailable")
            originals = [full_span_clip(tid, extent)]
        for clip in clips:
            for side in ("left", "right"):
                timeline_edge = clip.timeline_end if side == "left" else clip.timeline_start
                if abs(timeline_edge - at_time) > 1e-6:
                    continue
                source_edge = clip.source_end if side == "left" else clip.source_start
                try:
                    media = recording_audio_path(project, tid, clip.source_id).resolve(strict=True)
                except (CodedError, OSError, ValueError):
                    return LaneUnavailable(tid, "effect_media_unavailable")
                before_edge = at_time if side == "left" else at_time + duration
                matches = [
                    original
                    for original in originals
                    if original.source_id == clip.source_id
                    and original.source_start - 1e-6 <= clip.source_start
                    and original.source_end + 1e-6 >= clip.source_end
                    and (placed := _edge_on_timeline(original, source_edge, side)) is not None
                    and abs(placed - before_edge) <= 1e-6
                ]
                if len(matches) != 1 or track is None:
                    return LaneUnavailable(tid, "effect_source_geometry")
                original = matches[0]
                authored_edge = original.source_end if side == "left" else original.source_start
                inherited = (
                    (original.fade_out_ms if side == "left" else original.fade_in_ms)
                    if abs(source_edge - authored_edge) <= 1e-6
                    else 0
                )
                activity = [
                    sound
                    for sound in observation.activity
                    if sound.track_id == tid
                    and sound.media is not None
                    and same_recording(sound.media, media)
                ]
                footprint_s = (
                    clip.source_end - clip.source_start
                    if clip.timing is None
                    else clip.timeline_end - clip.timeline_start
                )
                original_start = before_edge - footprint_s if side == "left" else before_edge
                original_end = before_edge if side == "left" else before_edge + footprint_s
                if side == "left":
                    quiet_start = max(
                        [original_start]
                        + [
                            min(sound.hi, before_edge)
                            for sound in activity
                            if sound.lo < before_edge - 1e-6 and sound.hi > original_start
                        ]
                    )
                    capacity = max(0.0, before_edge - quiet_start)
                else:
                    quiet_end = min(
                        [original_end]
                        + [
                            max(sound.lo, before_edge)
                            for sound in activity
                            if sound.hi > before_edge + 1e-6 and sound.lo < original_end
                        ]
                    )
                    capacity = max(0.0, quiet_end - before_edge)
                capacity_ms = max(0, math.floor(capacity * 1000.0 + 1e-6))
                if min(inherited, footprint_s * 1000.0) > capacity_ms + 1e-6:
                    return LaneUnavailable(tid, "unsafe_inherited_fade")
                milliseconds = max(inherited, min(splice_fade_ms, capacity_ms))
                edge_a, edge_b, _ = clip.virtual_pieces()[-1 if side == "left" else 0]
                footprint = min(
                    milliseconds / 1000.0,
                    clip.source_end - clip.source_start,
                    footprint_s,
                    edge_b - edge_a,
                )
                fades.append(
                    PauseEdgeFade(
                        tid,
                        clip.source_id,
                        source_edge,
                        "left" if side == "left" else "right",
                        milliseconds,
                        media,
                        at_time,
                        source_edge - footprint if side == "left" else source_edge,
                        source_edge if side == "left" else source_edge + footprint,
                        inherited,
                    )
                )
    return tuple(fades)


def room_tone_pad(
    project: EpisodeProject,
    at_time: float,
    seconds: float,
    *,
    sample_duration_sec: float | None = None,
    avoid: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    also_taken: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    bound: Mapping[str, BoundPadLane] | None = None,
    defaults: EffectiveConfig,
) -> RoomTonePad:
    """Pick every lane's sample at the current seam before inserting a pad.

    ``bound`` is the edit's bound lanes (``pad_binding.usable_lanes``): a lane that still
    answers this seam plays its bound sample, with the tile seed it was bound with, instead
    of a fresh pick. ``also_taken`` is, per track, source the caller knows other pads will
    play that the project does not yet.
    """
    tracks = ripple_track_ids(project)
    lanes: list[LaneSample | LaneWithoutPlayback | LaneUnavailable] = []
    for tid in tracks:
        clips = _project_pad_lane(project, tid, at_time, None, defaults=defaults)
        if isinstance(clips, LaneUnavailable):
            lanes.append(clips)
            continue
        if not clips:
            lanes.append(LaneWithoutPlayback(tid))
            continue
        excluded = list((avoid or {}).get(tid, ()))
        left = [c for c in clips if abs(c.timeline_end - at_time) <= 1e-6]
        right = [c for c in clips if abs(c.timeline_start - at_time) <= 1e-6]
        if not left:
            before = [c for c in clips if c.timeline_end <= at_time + 1e-6]
            left = [max(before, key=lambda c: c.timeline_end)] if before else []
        if not right:
            after = [c for c in clips if c.timeline_start >= at_time - 1e-6]
            right = [min(after, key=lambda c: c.timeline_start)] if after else []
        seam = left[-1] if left else right[0] if right else None
        if seam is None:
            lanes.append(LaneUnavailable(tid, "missing_seam"))
            continue
        near = seam.source_end if left else seam.source_start
        request_sec = min(seconds, sample_duration_sec) if sample_duration_sec else seconds
        at_seam = PadSeam(near, seam.source_id, request_sec, at_time)
        kept = (bound or {}).get(tid)
        if kept is not None and (held := reusable_selection(project, tid, kept, at_seam, excluded)):
            lanes.append(LaneSample(tid, held, replace(at_seam, seed_sec=kept.seed_sec)))
            continue
        selected = room_tone_for_gap(
            project,
            tid,
            gap_sec=seconds,
            seed_sec=at_time,
            near_sec=near,
            near_source_id=seam.source_id,
            timeline_sec=at_time,
            duration_sec=request_sec,
            avoid=excluded,
            also_taken=(also_taken or {}).get(tid, ()),
        )
        lanes.append(
            LaneUnavailable(tid, selected)
            if isinstance(selected, SampleAbsent)
            else LaneSample(tid, selected, at_seam)
        )
    return RoomTonePad(at_time, seconds, tuple(lanes))


def _tiled_fill_clips(
    track_id: str,
    source_id: str | None,
    span_start: float,
    span_end: float,
    gap_start: float,
    gap_end: float,
    seed_sec: float | None = None,
) -> list[Clip]:
    """Clips that fill ``[gap_start, gap_end)`` from ``[span_start, span_end)`` of a source.

    The edges fade for 10 ms. The joins between repeats of a span shorter than the gap blend
    over ``CROSSFADE_MS``, borrowing only audio inside the span. ``seed_sec`` (the gap's
    start when None) orders the tiles.
    """
    tiles = tile_span(
        span_start,
        span_end,
        gap_end - gap_start,
        seed_sec=gap_start if seed_sec is None else seed_sec,
    )
    clips: list[Clip] = []
    t = gap_start
    for index, tile in enumerate(tiles):
        blends_in, blends_out = tile.reach_in > 0, tile.reach_out > 0
        clips.append(
            Clip(
                id=new_clip_id(),
                track_id=track_id,
                source_start=tile.source_start,
                source_end=tile.source_start + tile.length,
                timeline_start=t,
                source_id=source_id,
                fade_in_ms=CROSSFADE_MS if blends_in else (10 if index == 0 else 0),
                fade_out_ms=CROSSFADE_MS if blends_out else (10 if index + 1 == len(tiles) else 0),
                fade_in_curve=FadeCurve.LINEAR,
                fade_out_curve=FadeCurve.LINEAR,
                join_in_mode=ClipJoinMode.CROSSFADE if blends_in else ClipJoinMode.FADE,
            )
        )
        t += tile.length
    return clips


def insert_bound_room_tone_pad(
    project: EpisodeProject, pad: RoomTonePad, *, defaults: EffectiveConfig
) -> dict[str, Any]:
    """Insert one common gap and tile exactly the samples already measured."""
    at_time, duration_sec = pad.at_time, pad.seconds
    insert_gap(project, at_time, duration_sec, defaults=defaults, shift_anchors=True)
    inserted: list[Clip] = []
    for lane in pad.lanes:
        if not isinstance(lane, LaneSample):
            continue
        tid, selected = lane.track_id, lane.selection
        if isinstance(selected, OwnQuietSample):
            sample_src, src_end, source_id = selected.sample.start, selected.sample.end, None
        else:
            if isinstance(selected, SynthSample):
                # Bound on a preview's scratch copy: the live project has not seen it yet.
                register_synth_source(project, selected)
            sample_src, src_end, source_id = selected.start, selected.end, selected.source_id
        fills = _tiled_fill_clips(
            tid,
            source_id,
            sample_src,
            src_end,
            at_time,
            at_time + duration_sec,
            seed_sec=lane.seam.seed_sec,
        )
        set_track_clips(
            project,
            tid,
            sorted(clips_for_track(project, tid) + fills, key=lambda c: c.timeline_start),
        )
        inserted.extend(fills)
    update_timeline_duration(project)
    return change_summary(
        project,
        operation="insert_room_tone_pad",
        affected_tracks=[lane.track_id for lane in pad.lanes],
        at_time=at_time,
        duration_sec=duration_sec,
        pad_samples=_pad_samples(inserted),
    )


def insert_room_tone_pad(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    *,
    sample_duration_sec: float | None = None,
    avoid: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Open a timeline hole at ``at_time`` and fill it with room-tone clips.

    Used after filler/NL ripple deletes when ``replace_gap_sec`` is set so the
    flanking words keep a natural beat of air instead of butting together. ``avoid``
    is, per track, the source seconds its room tone may not be taken from.
    """
    if duration_sec <= 0:
        raise CodedValueError(
            "duration_sec must be positive. Pass more than 0 seconds.", code="out_of_range"
        )
    pad = room_tone_pad(
        project,
        at_time,
        duration_sec,
        sample_duration_sec=sample_duration_sec,
        avoid=avoid,
        defaults=defaults,
    )
    return insert_bound_room_tone_pad(project, pad, defaults=defaults)

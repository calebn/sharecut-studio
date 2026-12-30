"""Per-clip timeline operations: split, fades, gain, move, roll join, and listing."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from podcast_mcp.config.defaults import DEFAULT_MICRO_FADE_MS, EffectiveConfig, join_micro_fade_ms
from podcast_mcp.edits.clip_fades import ClipFadeEdit
from podcast_mcp.edits.clip_range_seal import studio_clip_fields
from podcast_mcp.edits.clipping_regions import clip_clipping_payload, clip_clipping_truncated
from podcast_mcp.edits.comment_anchors import sync_comment_anchors
from podcast_mcp.edits.edit_log import archive_timeline_op
from podcast_mcp.edits.envelope_follow import levels_follow_moves
from podcast_mcp.edits.handed_words import words_follow_moves
from podcast_mcp.edits.join_modes import (
    auto_join_fade_cap_ms,
    clamp_clip_fades,
    join_fade_max_ms,
)
from podcast_mcp.edits.moved_clips import places_follow_moves
from podcast_mcp.edits.split_restorer import build_rejoin_split, make_split_pair, split_piece
from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    join_render_fields,
    mute_index,
    recording_key,
    set_track_clips,
    source_duration_sec,
    split_clip_at,
    update_timeline_duration,
)
from podcast_mcp.engines.clips_ops import (
    move_clips as move_clips_bounds,
)
from podcast_mcp.engines.clips_ops import (
    roll_clip_join as roll_clip_join_bounds,
)
from podcast_mcp.engines.mute_regions import ignored_word_regions, mute_regions_payload
from podcast_mcp.engines.transcript_sync import words_follow_clips
from podcast_mcp.models import (
    CLIP_GAIN_MAX_DB,
    CLIP_GAIN_MIN_DB,
    Clip,
    ClipJoinMode,
    EpisodeProject,
    FadeCurve,
    SplitClipPair,
)
from podcast_mcp.util.change_summary import change_summary
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import dialogue_track_ids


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


def _checked_gain_db(value: float) -> float:
    if not CLIP_GAIN_MIN_DB <= value <= CLIP_GAIN_MAX_DB:
        raise CodedValueError(
            f"gain_db must be between {CLIP_GAIN_MIN_DB:g} and {CLIP_GAIN_MAX_DB:g} dB",
            code="invalid_clip_gain",
        )
    return round(float(value), 2)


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
    joined = {str(c["track_id"]) for c in clips if c["track_id"] != before[str(c["clip_id"])][0]}
    with (
        words_follow_moves(project, clips, joined),
        places_follow_moves(project, clips),
        levels_follow_moves(project, clips, defaults),
    ):
        moved = move_clips_bounds(project, clips)
    sync_comment_anchors(project)
    track_ids = sorted({c.track_id for c in moved} | {t for t, _, _ in before.values()})
    spans = [(c.timeline_start, c.timeline_end) for c in moved]
    spans += [old[1:] for old in before.values()]
    archive_timeline_op(
        project,
        operation="move_clips",
        track_ids=track_ids,
        timeline_start=min(start for start, _ in spans),
        timeline_end=max(end for _, end in spans),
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
    with words_follow_clips(project, {left.track_id}):
        roll_clip_join_bounds(project, left_clip_id, right_clip_id, delta_sec)
    sync_comment_anchors(project)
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
    mutes = mute_index(project)
    origin = origin_resolver(project)
    recordings: dict[tuple[str, str | None], tuple[float | None, str | None, bool]] = {}
    ignored_words = ignored_word_regions(project)
    micro_fade_ms = (
        max(0, join_micro_fade_ms(defaults)) if defaults is not None else DEFAULT_MICRO_FADE_MS
    )
    linear_curve = FadeCurve.LINEAR
    crossfade_mode = ClipJoinMode.CROSSFADE
    fade_curve_values = {curve: curve.value for curve in FadeCurve}
    join_mode_values = {mode: mode.value for mode in ClipJoinMode}
    current_tid: str | None = None
    prev_clip: Clip | None = None
    track_rows: list[dict[str, Any]] = []
    for c in sorted(clips, key=lambda x: (x.track_id, x.timeline_start)):
        tid = c.track_id
        if tid != current_tid:
            current_tid = tid
            prev = None
            track_rows = by_track.setdefault(tid, [])
        else:
            prev = prev_clip
        prev_clip = c
        src = sources.get(c.source_id) if c.source_id else None
        rec_key = (tid, c.source_id)
        rec = recordings.get(rec_key)
        if rec is None:
            known = c.source_id is None or src is not None
            rec = recordings[rec_key] = (
                source_duration_sec(project, c) if known else None,
                recording_key(project, c, secret=secret),
                bool(ignored_words.raw_for_source(tid, c.source_id)),
            )
        duration, key, has_ignored = rec
        join_mode_str = join_mode_values[c.join_in_mode]
        row: dict[str, Any] = {
            "id": c.id,
            "track_id": tid,
            "source_start": c.source_start,
            "source_end": c.source_end,
            "timeline_start": c.timeline_start,
            "timeline_end": c.timeline_end,
            "fade_in_ms": c.fade_in_ms,
            "fade_out_ms": c.fade_out_ms,
        }
        if c.gain_db:
            row["gain_db"] = c.gain_db
        if c.fade_in_curve is not linear_curve:
            row["fade_in_curve"] = fade_curve_values[c.fade_in_curve]
        if c.fade_out_curve is not linear_curve:
            row["fade_out_curve"] = fade_curve_values[c.fade_out_curve]
        row["join_in_mode"] = join_mode_str
        if prev is None:
            row["join_left_clip_id"] = None
            row["join_render_mode"] = None
            row["join_crossfade_ms"] = 0
            row["join_crossfade_blocked"] = None
        elif c.join_in_mode is not crossfade_mode:
            row["join_left_clip_id"] = prev.id
            row["join_render_mode"] = join_mode_str
            row["join_crossfade_ms"] = 0
            row["join_crossfade_blocked"] = None
        else:
            row.update(join_render_fields(prev, c, project, mutes))
        row["source_id"] = c.source_id
        row["source_duration_sec"] = duration
        row["recording_key"] = key
        row["origin_track_id"] = tid if c.source_id is None else origin(c)
        row["mute_regions"] = mute_regions_payload(c.mute_regions) if c.mute_regions else []
        if not c.auto_reduction:
            row["auto_reduction"] = False
        if has_ignored:
            ignored = ignored_words.for_clip(c)
            if ignored:
                # Transcript-ignored words render as mutes without being stored on the clip.
                row["ignored_word_regions"] = mute_regions_payload(ignored)
        row["clipping_regions"] = (
            clip_clipping_payload(src, c.source_start, c.source_end)
            if src is not None and src.clipping_regions
            else []
        )
        row["clipping_truncated"] = (
            clip_clipping_truncated(src, c.source_end)
            if src is not None and src.clipping_truncated
            else False
        )
        if c.timing is not None:
            row["timing_steps"] = len(c.timing.steps)
            row["timing_summary"] = c.timing.summary()
        if include_timing_steps and not (
            c.auto_reduction
            and c.timing is None
            and c.bleed_restore is None
            and c.segment_ref is None
        ):
            row.update(studio_clip_fields(c, micro_fade_ms))
        track_rows.append(row)
    return {
        "tracks": by_track,
        "clip_count": len(clips),
        "join_fade_limit_ms": auto_join_fade_cap_ms(project, defaults or {}),
        "join_fade_limit_default_ms": join_fade_max_ms(defaults or {}),
    }

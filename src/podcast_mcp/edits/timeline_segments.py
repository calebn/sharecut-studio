"""Segment-level timeline operations: gap insert, move, duplicate, copy, and paste."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, cast

from pydantic import ValidationError

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import clip_auto_reduction as clip_ar
from podcast_mcp.edits.clip_copy_timing import clip_timing_payload, pasted_timing
from podcast_mcp.edits.comment_anchors import sync_comment_anchors
from podcast_mcp.edits.comment_remap import (
    move_review_anchors_with_segment,
    shift_review_anchors_for_insert,
)
from podcast_mcp.edits.envelope_ripple import copy_levels, move_levels, paste_levels
from podcast_mcp.edits.part_times import check_insert_time, part_of_the_show
from podcast_mcp.edits.paste_values import (
    PASTE_EDGE_TOLERANCE_SEC,
    PasteRejectedError,
    paste_number,
    pasted_fade_curve,
    pasted_gain_db,
    pasted_mutes,
)
from podcast_mcp.edits.ripple import (
    ripple_insert_clips,
    ripple_remove_clips,
    ripple_track_ids,
)
from podcast_mcp.edits.transcript_search import TranscriptMatch, phrase_place
from podcast_mcp.engines.clips_ops import (
    RangeEdgeFade,
    clips_for_track,
    extract_clips_in_timeline_range,
    new_clip_id,
    place_clips_at,
    punch_timeline_range_from_clips,
    set_track_clips,
    split_micro_fade_ms,
    update_timeline_duration,
)
from podcast_mcp.engines.crossfade_ends import within
from podcast_mcp.engines.mute_regions import (
    mute_regions_overlapping,
    mute_regions_payload,
    nonlinear_fade_curves_payload,
    nonzero_gain_payload,
)
from podcast_mcp.engines.transcript_sync import words_follow_clips
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    ClipJoinMode,
    EditMode,
    EpisodeProject,
    TrackRole,
)
from podcast_mcp.models.clipboard import CopiedLevels
from podcast_mcp.util.change_summary import change_summary
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import dialogue_track_ids


def insert_gap(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    *,
    defaults: EffectiveConfig,
    shift_anchors: bool = False,
    levels: bool = True,
    tracks: list[str] | None = None,
) -> dict[str, Any]:
    tracks = ripple_track_ids(project) if tracks is None else tracks
    ripple_insert_clips(project, at_time, duration_sec, tracks, defaults=defaults, levels=levels)
    if shift_anchors:
        shift_review_anchors_for_insert(project, at_time, duration_sec, track_ids=tracks)
    # Words stay in source coordinates; only clip placement moves.
    return change_summary(
        project,
        operation="insert_gap",
        affected_tracks=tracks,
        at_time=at_time,
        duration_sec=duration_sec,
    )


def _moved_pieces(
    clips: Sequence[Clip], start: float, end: float, edge_fade: RangeEdgeFade
) -> list[Clip]:
    """What *clips* play in ``[start, end)``, from its start. A clip moved whole stays that clip."""
    pieces: list[Clip] = []
    for clip in within(clips, start, end, edge_fade.ms):
        for piece in extract_clips_in_timeline_range([clip], start, end, edge_fade=edge_fade):
            if start - 1e-9 <= clip.timeline_start and clip.timeline_end <= end + 1e-9:
                # Its id is how a cut knows its room tone, and its bounds how a segment is known.
                piece = clip.model_copy(deep=True, update={"timeline_start": piece.timeline_start})
            piece.segment_ref = clip.segment_ref
            pieces.append(piece)
    return pieces


def move_segment(
    project: EpisodeProject,
    source_start: float,
    source_end: float,
    insert_at: float,
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    source_start, source_end, insert_at = part_of_the_show(
        project, source_start, source_end, insert_at
    )
    duration = source_end - source_start
    insert_point = insert_at - duration if insert_at > source_end else insert_at
    tracks = ripple_track_ids(project)
    if source_start <= insert_at <= source_end:  # it is there already
        return _moved_summary(project, tracks, source_start, source_end, insert_at)
    edge_fade = RangeEdgeFade.cut(split_micro_fade_ms(defaults))
    extracted_by_track = {
        tid: _moved_pieces(clips_for_track(project, tid), source_start, source_end, edge_fade)
        for tid in tracks
    }
    # Clip-only ripple: the words are on source clocks, so they follow their clips.
    ripple_remove_clips(
        project, [(source_start, source_end)], tracks, defaults=defaults, levels=False
    )
    insert_gap(project, insert_point, duration, defaults=defaults, levels=False, tracks=tracks)
    move_levels(project, source_start, source_end, insert_point, tracks)
    for tid in tracks:
        clips = clips_for_track(project, tid)
        merged = place_clips_at(clips, extracted_by_track[tid], insert_point)
        set_track_clips(project, tid, merged)
    move_review_anchors_with_segment(project, source_start, source_end, insert_point)
    update_timeline_duration(project)
    return _moved_summary(project, tracks, source_start, source_end, insert_at)


def _moved_summary(
    project: EpisodeProject,
    tracks: list[str],
    source_start: float,
    source_end: float,
    insert_at: float,
) -> dict[str, Any]:
    return change_summary(
        project,
        operation="move_segment",
        affected_tracks=tracks,
        source_start=source_start,
        source_end=source_end,
        insert_at=insert_at,
    )


def phrase_on_timeline(
    project: EpisodeProject, query: str, *, label: str, at: float | None = None
) -> TranscriptMatch:
    """Where the show first says *query*, or the place nearest to second *at*, with its times."""
    match = phrase_place(project, query, at)
    if match is None:
        raise CodedValueError(f"no {label} match for {query!r}", code="no_transcript_match")
    if match.timeline_start is None or match.timeline_end is None:
        raise CodedValueError(
            f"{label} match for {query!r} falls in removed timeline material. Search for a phrase that is still on the timeline.",
            code="transcript_match_removed",
        )
    return match


def move_by_text(
    project: EpisodeProject,
    source_query: str,
    destination_query: str,
    position: str = "after",
    *,
    at: tuple[float | None, float | None] = (None, None),
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    src = phrase_on_timeline(project, source_query, label="source", at=at[0])
    dst = phrase_on_timeline(project, destination_query, label="destination", at=at[1])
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


def duplicate_segment(
    project: EpisodeProject,
    source_start: float,
    source_end: float,
    insert_at: float,
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    source_start, source_end, insert_at = part_of_the_show(
        project, source_start, source_end, insert_at
    )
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
    insert_gap(project, insert_at, duration, defaults=defaults, shift_anchors=True, levels=False)
    copy_levels(project, source_start, source_end, insert_at, tracks)
    for tid in tracks:
        clips = clips_for_track(project, tid)
        merged = place_clips_at(clips, extracted_by_track[tid], insert_at)
        set_track_clips(project, tid, merged)
    sync_comment_anchors(project)
    update_timeline_duration(project)
    return change_summary(project, operation="duplicate_segment", affected_tracks=tracks)


def copy_segment(
    project: EpisodeProject,
    start: float,
    end: float,
    track_ids: list[str] | None = None,
) -> dict[str, Any]:
    """The clipboard Studio Copy holds for ``[start, end)``: ``duration`` + ``extracts``, and
    ``levels``, the volume curve of each copied track, where one of them has any.

    Mirrors ``extractClipsInRange`` (``gui/web/src/edit/selectionClipboard.ts``) in copy
    mode: every track with clips in range, or only ``track_ids``. A copy keeps each clip's
    own fades and curves, also where the range ends inside a clip, but not the length of
    a crossfade it leaves out (:meth:`RangeEdgeFade.keep_clip_fades`); Studio Cut, ``move_segment`` and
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
            **clip_ar.clip_copy_extras(clip),
            **clip_timing_payload(clip),
        }
        for tid in tracks
        for clip in extract_clips_in_timeline_range(
            clips_for_track(project, tid), start, end, edge_fade=RangeEdgeFade.keep_clip_fades()
        )
    ]
    drawn = {
        env.track_id: [p.model_dump() for p in env.points]
        for env in project.mix.automation_envelopes
        if env.is_volume
    }
    curves = [
        {"track_id": tid, "points": drawn.get(tid, [])}
        for tid in tracks
        if any(e["track_id"] == tid for e in extracts)
    ]
    any_drawn = any(curve["points"] for curve in curves)
    levels = {"levels": {"start": start, "curves": curves}} if any_drawn else {}
    return {"duration": end - start, "extracts": extracts, **levels}


def _paste_source_limit(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> float | None:
    if source_id is not None:
        source = project.source_by_id(source_id)
        return source.duration_sec if source else None
    track = project.track_by_id(track_id)
    return track.media.duration_sec if track and track.media else None


def _clips_from_paste(
    project: EpisodeProject, extracts: list[dict[str, Any]], *, mode: EditMode, duration: float
) -> dict[str, list[Clip]]:
    by_track: dict[str, list[Clip]] = {
        track.id: []
        for track in project.tracks
        if track.role in (TrackRole.DIALOGUE, TrackRole.MUSIC, TrackRole.SFX)
    }
    named = {str(raw.get("track_id")) for raw in extracts} & by_track.keys()
    if mode is EditMode.RIPPLE and named and named.isdisjoint(dialogue_track_ids(project)):
        raise PasteRejectedError(
            "paste_unknown_track",
            f"the clipboard holds only {sorted(named)}, and no speaker to make room for; "
            "paste it over with mode gap",
        )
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
        src_start = paste_number(raw, "source_start", index)
        src_end = paste_number(raw, "source_end", index)
        relative_start = (
            paste_number(raw, "relative_timeline_start", index)
            if "relative_timeline_start" in raw
            else 0.0
        )
        limit = _paste_source_limit(project, tid, None if source_id is None else str(source_id))
        if (
            src_start < 0
            or src_end <= src_start
            or relative_start < 0
            or (limit is not None and src_end > limit + PASTE_EDGE_TOLERANCE_SEC)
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
                fade_in_curve=pasted_fade_curve(raw, "fade_in_curve", index),
                fade_out_curve=pasted_fade_curve(raw, "fade_out_curve", index),
                gain_db=pasted_gain_db(raw.get("gain_db")),
                join_in_mode=join_mode,
                mute_regions=mute_regions_overlapping(pasted_mutes(raw), src_start, src_end),
                auto_reduction=clip_ar.pasted_auto_reduction(raw, index, PasteRejectedError),
                bleed_restore=restore,
                timing=pasted_timing(raw, index, (src_start, src_end), relative_start, duration),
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
    levels: CopiedLevels | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Paste pre-extracted clips at ``insert_at`` on their own tracks.

    Ripple opens ``duration`` of time on every :func:`ripple_track_ids` track first, and on the
    music and effect tracks of a passage that brings them; it needs a speaker's clip.
    Gap pastes over: it replaces ``[insert_at, insert_at + duration)`` on the named
    dialogue, music or sound-effect tracks. A clipboard naming an ineligible track,
    unknown source or impossible range raises ``PasteRejectedError`` before anything changes.
    """
    if not math.isfinite(duration) or duration <= 0:
        raise CodedValueError(
            "duration must be positive. Pass more than 0 seconds.", code="out_of_range"
        )
    check_insert_time(insert_at)
    by_track = {
        tid: clips
        for tid, clips in _clips_from_paste(project, extracts, mode=mode, duration=duration).items()
        if clips
    }
    if mode is EditMode.RIPPLE:
        affected = ripple_track_ids(project, by_track)
        ripple_insert_clips(project, insert_at, duration, affected, defaults=defaults)
        shift_review_anchors_for_insert(project, insert_at, duration, track_ids=affected)
    else:
        affected = sorted(by_track)
    with words_follow_clips(project, set(by_track)):
        for tid, extracted in by_track.items():
            clips = clips_for_track(project, tid)
            if mode is not EditMode.RIPPLE:
                clips = punch_timeline_range_from_clips(
                    clips, insert_at, insert_at + duration, defaults=defaults
                )
            set_track_clips(project, tid, place_clips_at(clips, extracted, insert_at))
    if levels is not None:
        paste_levels(project, levels, insert_at, duration, by_track)
    sync_comment_anchors(project)
    update_timeline_duration(project)
    return change_summary(
        project,
        operation="paste_segment",
        affected_tracks=affected,
        insert_at=insert_at,
        duration=duration,
        mode=mode.value,
    )

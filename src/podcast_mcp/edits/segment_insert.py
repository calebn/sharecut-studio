"""Put a saved segment on the timeline: tracks, sources, clips and an optional chapter.

The project half of Insert. ``services/document/segment_insert.py`` copies and verifies the audio
first; this runs inside the undoable mutation and only edits the project. It opens time
with the same ripple as ``insert_gap`` and ``paste_segment`` do, so later content, chapters
and review comments move with it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.chapter_rules import chapter_in_second, chapter_title, time_taken_message
from podcast_mcp.edits.comment_remap import (
    shift_review_anchors_for_insert,
)
from podcast_mcp.edits.envelope_ripple import hold_full_level, lane_level
from podcast_mcp.edits.interval_remap import start_after_insert
from podcast_mcp.edits.ripple import (
    holds_only_segments,
    ripple_insert_clips,
    ripple_track_ids,
)
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    new_clip_id,
    place_clips_at,
    set_track_clips,
    update_timeline_duration,
)
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EpisodeProject,
    FadeCurve,
    SourceRecording,
    Track,
    TrackRole,
)
from podcast_mcp.models.timeline import SegmentRef
from podcast_mcp.segments.model import SegmentFile
from podcast_mcp.segments.position import Placement, parse_placement
from podcast_mcp.util.change_summary import change_summary
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import STAGED_ROLES

# A clip may run this far past its file's probed length (container rounding).
_DURATION_SLACK_SEC = 0.05
_MAX_SEGMENT_SEC = 24 * 3600.0
_MAX_FADE_MS = 3_600_000
_MIN_CLIP_SEC = 0.001
_SAME_LEVEL_DB = 0.05


@dataclass(frozen=True)
class SegmentAudio:
    """One segment audio file after it was copied into the project and probed."""

    source_id: str
    path: str
    duration_sec: float
    sample_rate: int
    channels: int


def timeline_end(project: EpisodeProject) -> float:
    return max((clip.timeline_end for clip in project.clips), default=0.0)


def check_position(project: EpisodeProject, at: float) -> None:
    """Refuse a position that is not on the timeline: before 0, past its end or not a number."""
    end = timeline_end(project)
    if not math.isfinite(at) or at < 0 or at > end + 1e-6:
        raise CodedValueError(
            f"{at!r} s is not on the timeline, which runs from 0 to {end:g} s. "
            "Pick a time inside it.",
            code="segment_position_out_of_range",
        )


def check_placement(segment: SegmentFile, placement: object) -> None:
    """Refuse an unknown placement, or ``own_lane`` for a dialogue segment, before any change.

    A dialogue segment gets a speaker track, which would join every later ripple and trigger
    ducking, so it cannot sit "beside" the dialogue without being part of it.
    Raises ``segment_placement_invalid`` and ``segment_placement_unsupported``.
    """
    placement = parse_placement(placement)
    if placement == "own_lane" and segment.role is TrackRole.DIALOGUE:
        raise CodedValueError(
            f"The segment {segment.name!r} is a dialogue segment, so it cannot be laid on its "
            "own lane without moving anything: it would become a speaker track. Insert it with "
            "ripple, or save it with a music, sfx, intro or outro role.",
            code="segment_placement_unsupported",
        )


def _unique_track_id(project: EpisodeProject, preferred: str) -> str:
    base = slug_track_id(preferred)
    taken = {t.id for t in project.tracks}
    if base not in taken:
        return base
    i = 2
    while f"{base}_{i}" in taken:
        i += 1
    return f"{base}_{i}"


def _free_label(project: EpisodeProject, label: str) -> str:
    """``label``, or ``label (segment)`` when a track or speaker already goes by it.

    A new dialogue track's label is also its speaker, and speaker-keyed edits would
    otherwise treat the segment as that speaker.
    """
    taken = {t.label.casefold() for t in project.tracks} | {
        t.speaker.casefold() for t in project.tracks if t.speaker
    }
    candidate, n = label, 1
    while candidate.casefold() in taken:
        candidate = f"{label} (segment)" if n == 1 else f"{label} (segment {n})"
        n += 1
    return candidate


def _lane_for(project: EpisodeProject, segment: SegmentFile) -> Track | None:
    """The first track of the segment's role that plays it at the level it was saved with.

    A muted track is left out of the mix. The mix sets the gain of one with a recording from how
    loud that is, and fades it, on every run.
    """
    for track in project.tracks:
        if track.role is not segment.role or track.muted:
            continue
        if track.media and track.role in STAGED_ROLES:
            continue
        if abs(track.output_gain_db - segment.fader_db) >= _SAME_LEVEL_DB:
            continue
        if lane_level(project, track.id) == 1.0:
            return track
    return None


def _makes_room(project: EpisodeProject, segment: SegmentFile) -> list[str]:
    """The recorded track of the segment's role, like an outro. It would play over the insert."""
    if segment.role is TrackRole.DIALOGUE:
        return []
    for track in project.tracks:
        if track.role is segment.role and not track.muted:
            clips = clips_for_track(project, track.id)
            if clips and not holds_only_segments(clips):
                return [track.id]
    return []


def map_lanes(
    project: EpisodeProject, segment: SegmentFile, placement: Placement = "ripple"
) -> dict[int, str]:
    """The track each segment lane lands on, creating the tracks that do not exist yet.

    Lane 0 of a segment whose role is not dialogue goes on the project's first track of that
    role that plays it at its saved level, so a sting lands beside the last one (see
    ``_lane_for``). Every other lane gets a track of its own, named for the segment, with the
    segment's role and level. A dialogue segment always gets its own track: it is not any
    speaker's voice. With ``own_lane`` no lane reuses a track, so nothing already on the
    timeline shares a track with the segment.
    """
    lanes = sorted({clip.lane for clip in segment.clips})
    mapping: dict[int, str] = {}
    for lane in lanes:
        if placement == "ripple" and lane == lanes[0] and segment.role is not TrackRole.DIALOGUE:
            existing = _lane_for(project, segment)
            if existing is not None:
                mapping[lane] = existing.id
                continue
        label = _free_label(
            project, segment.name if lane == lanes[0] else f"{segment.name} {lane + 1}"
        )
        track = Track(
            id=_unique_track_id(project, label),
            label=label,
            role=segment.role,
            speaker=label if segment.role is TrackRole.DIALOGUE else None,
            fader_db=segment.fader_db,
            timeline_empty=True,
        )
        project.tracks.append(track)
        mapping[lane] = track.id
    return mapping


class SegmentChapter(NamedTuple):
    added: str | None
    skipped: str | None


def segment_chapter(
    project: EpisodeProject, segment: SegmentFile, at: float, placement: Placement
) -> SegmentChapter:
    title = chapter_title(segment.chapter_title or "")
    if not title:
        return SegmentChapter(None, None)
    after = (
        [
            c.model_copy(update={"time": start_after_insert(c.time, at, segment.duration_sec)})
            for c in project.chapters
        ]
        if placement == "ripple"
        else list(project.chapters)
    )
    holder = chapter_in_second(after, at)
    if holder is None:
        return SegmentChapter(title, None)
    return SegmentChapter(None, f"{segment.name} gets no chapter. {time_taken_message(holder)}")


def check_layout(segment: SegmentFile) -> None:
    """Refuse a layout no real segment has, before any audio is copied.

    Raises ``segment_media_invalid`` for a layout over a day, a fade over an hour, or a clip
    shorter than a millisecond.
    """
    if segment.duration_sec > _MAX_SEGMENT_SEC:
        raise CodedValueError(
            f"The layout of segment {segment.name!r} is {segment.duration_sec:g} s long, "
            f"more than the {_MAX_SEGMENT_SEC:g} s an insert accepts.",
            code="segment_media_invalid",
        )
    for clip in segment.clips:
        if (
            max(clip.fade_in_ms, clip.fade_out_ms) > _MAX_FADE_MS
            or clip.duration_sec < _MIN_CLIP_SEC
        ):
            raise CodedValueError(
                f"A clip of segment {segment.name!r} has a fade over an hour or is shorter "
                "than a millisecond.",
                code="segment_media_invalid",
            )


def insert_segment(
    project: EpisodeProject,
    segment: SegmentFile,
    audio: Mapping[str, SegmentAudio],
    at: float,
    *,
    defaults: EffectiveConfig,
    placement: Placement = "ripple",
) -> dict[str, Any]:
    """Insert ``segment`` at timeline second ``at``, moving later content by its length.

    With ``placement="own_lane"`` nothing moves: no ripple, no split clip, no shifted chapter,
    comment, pending edit or volume envelope, and every lane goes on a new track. The segment's
    chapter, its title with edge spaces and invisible format/control characters stripped, is added unless another chapter starts in
    ``at``'s printed second once the insert is done; then the audio still goes in and the
    result's ``chapter_skipped`` names the holder.

    ``audio`` maps each media name of the segment to its copy in the project. Raises
    ``segment_position_out_of_range`` before anything changes.
    """
    check_placement(segment, placement)
    check_position(project, at)
    check_layout(segment)
    chapter = segment_chapter(project, segment, at, placement)
    for clip in segment.clips:
        copy = audio[clip.audio]
        if clip.duration_sec > copy.duration_sec + _DURATION_SLACK_SEC:
            raise CodedValueError(
                f"The audio {clip.audio} of segment {segment.name!r} is shorter than its layout "
                f"says ({copy.duration_sec:g} s, not {clip.duration_sec:g} s).",
                code="segment_media_invalid",
            )
    duration = segment.duration_sec
    for name, copy in audio.items():
        if project.source_by_id(copy.source_id) is None:
            project.sources.append(
                SourceRecording(
                    id=copy.source_id,
                    path=copy.path,
                    label=f"{segment.name} ({name})",
                    duration_sec=copy.duration_sec,
                    sample_rate=copy.sample_rate,
                    channels=copy.channels,
                )
            )
    lanes = map_lanes(project, segment, placement)
    ref = SegmentRef(
        segment_id=segment.id, version=segment.version, content_sha256=segment.content_sha256
    )
    by_track: dict[str, list[Clip]] = {tid: [] for tid in dict.fromkeys(lanes.values())}
    for clip in segment.clips:
        track_id = lanes[clip.lane]
        by_track[track_id].append(
            Clip(
                id=new_clip_id(),
                track_id=track_id,
                source_id=audio[clip.audio].source_id,
                source_start=0.0,
                source_end=clip.duration_sec,
                timeline_start=clip.offset_sec,
                fade_in_ms=clip.fade_in_ms,
                fade_out_ms=clip.fade_out_ms,
                fade_in_curve=FadeCurve.LINEAR,
                fade_out_curve=FadeCurve.LINEAR,
                join_in_mode=clip.join_in_mode,
                segment_ref=ref,
            )
        )
    affected: list[str] = []
    if placement == "ripple":
        affected = ripple_track_ids(project, [*by_track, *_makes_room(project, segment)])
        ripple_insert_clips(project, at, duration, affected, defaults=defaults)
        shift_review_anchors_for_insert(project, at, duration, track_ids=affected)
        hold_full_level(project, at, duration, by_track)
    for track_id, placed in by_track.items():
        set_track_clips(
            project, track_id, place_clips_at(clips_for_track(project, track_id), placed, at)
        )
    if chapter.added:
        project.chapters.append(ChapterMarker(time=at, title=chapter.added))
        project.chapters.sort(key=lambda marker: marker.time)
    update_timeline_duration(project)
    extra: dict[str, Any] = {} if placement == "ripple" else {"placement": placement}
    if chapter.added:
        extra["chapter_added"] = chapter.added
    if chapter.skipped:
        extra["chapter_skipped"] = chapter.skipped
    return change_summary(
        project,
        operation="insert_segment",
        affected_tracks=affected,
        segment_id=segment.id,
        segment_version=segment.version,
        at=at,
        duration_sec=duration,
        tracks={str(lane): track_id for lane, track_id in lanes.items()},
        **extra,
    )

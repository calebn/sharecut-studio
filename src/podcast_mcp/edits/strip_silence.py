from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.cut_application import implicit_full_span_clips
from podcast_mcp.edits.ripple import ripple_remove_clips
from podcast_mcp.engines.clips_ops import clips_for_track, set_track_clips
from podcast_mcp.engines.level_profile import (
    PROFILE_SAMPLE_RATE,
    file_frame_levels_db,
    file_level_profile,
)
from podcast_mcp.engines.ranges import SPAN_EPS_S, merge_timeline_ranges
from podcast_mcp.engines.session_timeline import source_span_on_timeline
from podcast_mcp.engines.silence import SilenceInterval, quiet_intervals
from podcast_mcp.engines.transcript_sync import words_follow_clips
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.tracks import recording_audio_path


def _heard_silences(
    clips: Iterable[Clip], silences: Mapping[str | None, Sequence[SilenceInterval]]
) -> list[tuple[float, float]]:
    """Timeline spans where ``clips`` play silence, joined across a cut that kept both sides of it.

    Clips on a track may overlap, so a span counts only while none of them is sounding.
    """
    quiet: list[tuple[float, float]] = []
    sounding: list[tuple[float, float]] = []
    for clip in clips:
        runs = silences[clip.source_id]
        first = bisect_right(runs, clip.source_start, key=lambda run: run.end)
        after = bisect_left(runs, clip.source_end, key=lambda run: run.start)
        of_clip = [
            span
            for run in runs[first:after]
            for span in source_span_on_timeline(
                clip, max(run.start, clip.source_start), min(run.end, clip.source_end)
            )
        ]
        played = source_span_on_timeline(clip, clip.source_start, clip.source_end)
        quiet += of_clip
        sounding += subtract_intervals(played, of_clip)
    # Rounding can leave a sliver of sound at a clip edge, so what it split is joined again.
    return merge_timeline_ranges(subtract_intervals(merge_timeline_ranges(quiet), sounding))


def _without_padding(
    silences: Iterable[tuple[float, float]], keep_padding_sec: float
) -> list[tuple[float, float]]:
    """What strip removes: each silence less the air kept at both of its ends.

    Padding comes from inside the silence, so short speech between two silences is never
    touched. A silence no longer than twice the padding stays whole.
    """
    padded = [(start + keep_padding_sec, end - keep_padding_sec) for start, end in silences]
    return [(start, end) for start, end in padded if end > start + 1e-9]


DEFAULT_STRIP_OVER_VOICE_FLOOR_DB = 0.0
DEFAULT_STRIP_MIN_DURATION_SEC = 0.5


def strip_silence(
    project: EpisodeProject,
    track_id: str,
    *,
    over_voice_floor_db: float = DEFAULT_STRIP_OVER_VOICE_FLOOR_DB,
    min_duration_sec: float = DEFAULT_STRIP_MIN_DURATION_SEC,
    keep_padding_sec: float = 0.05,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Take the silences a track plays out of it and close it up; other tracks stay put.

    Silence is 10 ms frames under the recording's own audibility floor
    (``LevelProfile.audibility_floor_db``) plus ``over_voice_floor_db``, read from the same
    frames as the floor, so the same recording at any gain keeps the same islands. A
    recording with no live audio is silence end to end, and one whose voice does not
    stand out of its room (no contrast) has no silence to strip.

    It works on the clips as they stand, so what an earlier cut took stays out, and clips keep
    their gain, clock correction and own fades. ``min_duration_sec`` counts what still plays of
    a silence, across a cut too. A track with no clip of its own plays its whole recording.

    Strip keeps speech islands as they are (no ``optimize_source_cut_range``); the joins it
    makes get micro-fades.
    """
    track = project.track_by_id(track_id)
    if not track or not track.media:
        raise CodedValueError(
            f"track {track_id!r} not found or has no media",
            code="track_has_no_media" if track else "track_not_found",
        )

    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    def silences_of(source_id: str | None) -> list[SilenceInterval]:
        src = recording_audio_path(project, track_id, source_id, from_project=True)
        FFmpegEngine().probe(src).require_duration_sec()
        levels = file_frame_levels_db(src, PROFILE_SAMPLE_RATE)
        floor_db = file_level_profile(src, levels=levels).audibility_floor_db
        return quiet_intervals(levels, under_db=floor_db + over_voice_floor_db, min_duration_sec=0)

    clips = clips_for_track(project, track_id) or implicit_full_span_clips(project, [track_id])
    silences = {source_id: silences_of(source_id) for source_id in {c.source_id for c in clips}}
    heard = [
        (start, end)
        for start, end in _heard_silences(clips, silences)
        if end - start >= min_duration_sec - SPAN_EPS_S
    ]
    removes = _without_padding(heard, keep_padding_sec)
    if removes:
        set_track_clips(project, track_id, clips)
        with words_follow_clips(project, {track_id}):
            ripple_remove_clips(project, removes, [track_id], defaults=defaults)
        clips = clips_for_track(project, track_id)

    return {
        "track_id": track_id,
        "silence_intervals": len(heard),
        "clips_created": len(clips),
        "removed_sec": sum(end - start for start, end in removes),
        "timeline_duration_sec": project.timeline.duration_sec,
    }

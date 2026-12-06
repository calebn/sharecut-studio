from __future__ import annotations

from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.inaudible_cuts import recommend_micro_fades
from podcast_mcp.engines.clips_ops import (
    new_clip_id,
    set_track_clips,
    update_timeline_duration,
)
from podcast_mcp.engines.level_profile import (
    PROFILE_SAMPLE_RATE,
    file_level_profile,
    frame_levels_db,
)
from podcast_mcp.engines.ranges import merge_timeline_ranges, subtract_ranges_from_intervals
from podcast_mcp.engines.silence import SilenceInterval, quiet_intervals
from podcast_mcp.engines.transcript_sync import apply_source_transcript_removes, rebuild_combined
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, FadeCurve
from podcast_mcp.util.coded_error import CodedValueError


def _kept_source_ranges(
    duration: float,
    silences: list[SilenceInterval],
    keep_padding_sec: float,
) -> list[tuple[float, float]]:
    """Return speech islands after subtracting silence (padding stays as retained air).

    Padding is taken from the *interior* of each silence interval so short speech
    between nearby silences is never dropped. Silences shorter than
    ``2 * keep_padding_sec`` emit no remove and stay fully retained.
    """
    if duration <= 0:
        return []
    if not silences:
        return [(0.0, duration)]
    removes: list[tuple[float, float]] = []
    for s in silences:
        a = max(0.0, s.start + keep_padding_sec)
        b = min(duration, s.end - keep_padding_sec)
        if b > a + 1e-9:
            removes.append((a, b))
    removes = merge_timeline_ranges(removes)
    if not removes:
        return [(0.0, duration)]
    return [
        (a, b)
        for a, b in subtract_ranges_from_intervals([(0.0, duration)], removes)
        if b > a + 1e-6
    ]


DEFAULT_STRIP_OVER_VOICE_FLOOR_DB = 0.0
DEFAULT_STRIP_MIN_DURATION_SEC = 0.5


def strip_silence(
    project: EpisodeProject,
    track_id: str,
    *,
    over_voice_floor_db: float = DEFAULT_STRIP_OVER_VOICE_FLOOR_DB,
    min_duration_sec: float = DEFAULT_STRIP_MIN_DURATION_SEC,
    keep_padding_sec: float = 0.05,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Rebuild a track from speech islands between detected silences.

    Silence is 10 ms frames under the recording's own audibility floor
    (``LevelProfile.audibility_floor_db``) plus ``over_voice_floor_db``, read from the same
    frames as the floor, so the same recording at any gain keeps the same islands. A
    recording with no live audio is silence end to end, and one whose voice does not
    stand out of its room (no contrast) has no silence to strip.

    ``use_inaudible_opt`` is accepted for API compatibility but ignored: strip
    keeps speech islands as-is (no ``optimize_source_cut_range``). Micro-fades
    still apply at rebuilt joins via ``recommend_micro_fades``.
    """
    del use_inaudible_opt
    track = project.track_by_id(track_id)
    if not track or not track.media:
        raise CodedValueError(
            f"track {track_id!r} not found or has no media",
            code="track_has_no_media" if track else "track_not_found",
        )

    src = Path(track.media.path)
    if not src.is_absolute():
        src = project.workspace_path() / src

    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    duration = FFmpegEngine().probe(src).require_duration_sec()
    levels = frame_levels_db(
        load_mono_full(src, sample_rate=PROFILE_SAMPLE_RATE), PROFILE_SAMPLE_RATE
    )
    floor_db = file_level_profile(src, levels=levels).audibility_floor_db
    silences = quiet_intervals(
        levels, under_db=floor_db + over_voice_floor_db, min_duration_sec=min_duration_sec
    )
    kept = _kept_source_ranges(duration, silences, keep_padding_sec)

    timeline_cursor = 0.0
    new_clips: list[Clip] = []
    fades = recommend_micro_fades(defaults=defaults)
    for src_start, src_end in kept:
        new_clips.append(
            Clip(
                id=new_clip_id(),
                track_id=track_id,
                source_start=src_start,
                source_end=src_end,
                timeline_start=timeline_cursor,
                fade_in_ms=fades["fade_in_ms"] if timeline_cursor > 0 else 0,
                fade_out_ms=fades["fade_out_ms"],
                fade_in_curve=FadeCurve.LINEAR,
                fade_out_curve=FadeCurve.LINEAR,
                join_in_mode=ClipJoinMode.FADE,
            )
        )
        timeline_cursor += src_end - src_start

    set_track_clips(project, track_id, new_clips)
    update_timeline_duration(project)
    # Words stay in source coordinates; drop only those in removed source ranges.
    removed_ranges: list[tuple[float, float]] = []
    cursor = 0.0
    for src_start, src_end in kept:
        if src_start > cursor + 1e-6:
            removed_ranges.append((cursor, src_start))
        cursor = max(cursor, src_end)
    if cursor < duration - 1e-6:
        removed_ranges.append((cursor, duration))
    apply_source_transcript_removes(project, {track_id: removed_ranges})
    rebuild_combined(project, defaults=defaults)

    removed_sec = duration - sum(e - s for s, e in kept)
    return {
        "track_id": track_id,
        "silence_intervals": len(silences),
        "clips_created": len(new_clips),
        "removed_sec": removed_sec,
        "timeline_duration_sec": project.timeline.duration_sec,
    }

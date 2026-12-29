"""Cut a segment out of a project's timeline and put it in the library."""

from __future__ import annotations

import math
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path

from podcast_mcp.engines.clips_ops import (
    RangeEdgeFade,
    clips_for_track,
    extract_clips_in_timeline_range,
)
from podcast_mcp.engines.crossfade_ends import within
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mute_regions import (
    IgnoredWordRegions,
    room_tone_fills_for_source_window,
)
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import Clip, Track, TrackRole
from podcast_mcp.segments.model import (
    SEGMENT_JSON,
    MediaEntry,
    SegmentClip,
    SegmentFile,
    SegmentKind,
    segment_id_for,
    segment_json,
)
from podcast_mcp.segments.store import AddResult, SegmentStore, sha256_file
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.segment_audio import (
    Run,
    blended_runs,
    has_talk,
    render_run,
    segment_levels,
)
from podcast_mcp.services.media import restore_freed
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError

EDGE_SEC = 120.0
# ``FFmpegEngine.extract_segment`` never cuts less than this, so a shorter clip would not
# match the duration the segment records.
MIN_CLIP_SEC = 0.01
_EPS = 1e-6
MAX_CLOCK_SEC = 24 * 3600.0
_CLOCK = re.compile(r"^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)$|^(\d+(?:\.\d+)?)$")


def parse_clock(text: str) -> float:
    """Seconds from ``90``, ``1:30`` or ``1:02:03.5``."""
    match = _CLOCK.fullmatch(text.strip())
    if match is None:
        raise CodedValueError(
            f"{text!r} is not a time. Use 1:30 or 90.", code="segment_range_invalid"
        )
    if match.group(4) is not None:
        total = float(match.group(4))
    else:
        hours, minutes, seconds = match.group(1), int(match.group(2)), float(match.group(3))
        if minutes >= 60 or seconds >= 60:
            raise CodedValueError(
                f"{text!r} is not a time: minutes and seconds go up to 59. "
                "Use 1:15 for one minute fifteen.",
                code="segment_range_invalid",
            )
        total = int(hours or 0) * 3600 + minutes * 60 + seconds
    if not math.isfinite(total) or total > MAX_CLOCK_SEC:
        raise CodedValueError(
            f"{text!r} is longer than the {MAX_CLOCK_SEC // 3600:g} hours a range can name.",
            code="segment_range_invalid",
        )
    return total


def parse_range(text: str) -> tuple[float, float]:
    """A timeline range such as ``0:00-0:22``."""
    start, dash, end = text.partition("-")
    if not dash:
        raise CodedValueError(
            f"{text!r} is not a range. Use 0:00-0:22.", code="segment_range_invalid"
        )
    return parse_clock(start), parse_clock(end)


def guess_kind(start: float, end: float, timeline_end: float) -> SegmentKind:
    if start <= EDGE_SEC:
        return "intro"
    if end >= timeline_end - EDGE_SEC:
        return "outro"
    return "other"


def _selected(
    project: EpisodeProject,
    clip_ids: Sequence[str] | None,
    time_range: tuple[float, float] | None,
) -> list[Clip]:
    if (clip_ids is None) == (time_range is None):
        raise CodedValueError(
            "Choose the clips with clip_ids or a time range, not both and not neither.",
            code="segment_selection_invalid",
        )
    if clip_ids is not None:
        by_id = {clip.id: clip for clip in project.clips}
        missing = [clip_id for clip_id in clip_ids if clip_id not in by_id]
        if missing:
            raise CodedValueError(
                f"There is no clip {missing[0]} in this project.", code="segment_clip_unknown"
            )
        chosen = [by_id[clip_id] for clip_id in dict.fromkeys(clip_ids)]
    else:
        assert time_range is not None
        start, end = time_range
        if end <= start:
            raise CodedValueError(
                "The range must end after it starts.", code="segment_range_invalid"
            )
        # What the range plays is what is saved: a muted track isn't heard in it.
        heard = {track.id for track in project.tracks if not track.muted}
        chosen = []
        lanes = [within(clips_for_track(project, tid), start, end, 0) for tid in heard]
        held = {clip.id: clip for lane in lanes for clip in lane}
        for original in (held[clip.id] for clip in project.clips if clip.id in held):
            for piece in extract_clips_in_timeline_range(
                [original], start, end, edge_fade=RangeEdgeFade.cut(0)
            ):
                # A cut made by the range is not a clip edge, so it gets no fade. The id tells
                # what is beside the clip in the episode.
                chosen.append(
                    piece.model_copy(
                        update={"id": original.id, "timeline_start": piece.timeline_start + start}
                    )
                )
    if not chosen:
        raise CodedValueError(
            "Nothing plays in that selection. Pick a part with clips on tracks that aren't muted.",
            code="segment_selection_empty",
        )
    return sorted(chosen, key=lambda clip: clip.timeline_start)


def _refuse_unrenderable(clip: Clip) -> None:
    """Raise for clip processing the capture cannot bake in, instead of capturing other audio.

    Only regions inside the saved source window count; a range capture drops the rest.
    """
    reason: str | None = None
    start, end = clip.source_start, clip.source_end
    if clip.timing is not None:
        reason = "a timing map"
    elif clip.bleed_restore and any(
        r.start_s < end and r.end_s > start for r in clip.bleed_restore.regions
    ):
        reason = "bleed restore"
    elif room_tone_fills_for_source_window(clip, clip.source_start, clip.source_end):
        reason = "room-tone fills under mutes"
    if reason is not None:
        raise CodedValueError(
            f"Clip {clip.id} uses {reason}, which a saved segment cannot carry yet, so it would "
            "sound different from the episode. Pick clips without it.",
            code="segment_render_unsupported",
        )


def _lane_for(
    run: Run, ends: dict[tuple[str, int], float], lanes: dict[tuple[str, int], int]
) -> int:
    """One lane per track, plus another for each run that overlaps an earlier one on it."""
    sub = 0
    while (run.track.id, sub) in ends and run.start < ends[(run.track.id, sub)] - _EPS:
        sub += 1
    key = (run.track.id, sub)
    ends[key] = run.end
    return lanes.setdefault(key, len(lanes))


def _track_of(project: EpisodeProject, clip: Clip) -> Track:
    track = project.track_by_id(clip.track_id)
    if track is None:
        raise CodedValueError(f"Track {clip.track_id} is missing.", code="segment_clip_unknown")
    return track


def capture_segment(
    workspace: ProjectWorkspace,
    *,
    name: str,
    directory: Path,
    kind: SegmentKind | None = None,
    clip_ids: Sequence[str] | None = None,
    time_range: tuple[float, float] | None = None,
    role: TrackRole | None = None,
) -> SegmentFile:
    """Write a segment folder (``segment.json`` and FLAC audio) into ``directory``.

    Layout offsets count from the earliest selected clip. The role is ``role``, or
    ``dialogue`` when a dialogue track is among the clips, or else that of the first clip's
    track. A range cut through the middle of a clip carries no fade at the cut. Clips that
    overlap on one track get separate lanes, and clips that crossfade share one file.

    The audio is the clip's source window with its mute regions, ignored words and clip gain
    baked in, as the episode renders them, and with its track's volume points and what the track
    plays below the loudest one, whose level is the segment's fader. The processing chain,
    linear fades and the other joins are not baked in. Clips with a timing map, or with bleed
    restore or room-tone fills under mutes in the saved window, are refused
    (``segment_render_unsupported``), since the episode would sound different.
    """
    segment_id = segment_id_for(name)
    project = workspace.project
    clips = _selected(project, clip_ids, time_range)
    for clip in clips:
        _refuse_unrenderable(clip)
        if round(clip.source_end - clip.source_start, 6) < MIN_CLIP_SEC:
            raise CodedValueError(
                f"Clip {clip.id} is shorter than {MIN_CLIP_SEC} s in this selection. "
                "Move the range edge or pick whole clips.",
                code="segment_clip_too_short",
            )
    placed = [(_track_of(project, clip), clip) for clip in clips]
    first_track = placed[0][0]
    tracks = list({track.id: track for track, _ in placed}.values())
    talk = has_talk(tracks)
    levels = segment_levels(tracks)
    origin = clips[0].timeline_start
    end = max(clip.timeline_end for clip in clips)
    timeline_end = max((clip.timeline_end for clip in project.clips), default=end)
    chosen_kind = kind or guess_kind(origin, end, timeline_end)
    curve = str(workspace.effective_config().get("render", {}).get("crossfade_curve", "tri"))

    lane_ends: dict[tuple[str, int], float] = {}
    lanes: dict[tuple[str, int], int] = {}
    ignored_words = IgnoredWordRegions(project)
    engine = FFmpegEngine()
    directory.mkdir(parents=True, exist_ok=True)
    segment_clips: list[SegmentClip] = []
    media: dict[str, MediaEntry] = {}
    with tempfile.TemporaryDirectory(prefix="segment-cut-") as scratch:
        for index, run in enumerate(blended_runs(project, placed), start=1):
            cut = render_run(
                project,
                run,
                Path(scratch) / f"cut-{index}.wav",
                engine=engine,
                ignored=ignored_words,
                offset_db=levels.offsets_db[run.track.id],
                with_talk=talk,
                crossfade_curve=curve,
            )
            audio = f"clip-{index:02d}.flac"
            rate, channels, chunks = engine.stream_pcm_f32(cut)
            engine.encode_flac_f32(chunks, directory / audio, sample_rate=rate, channels=channels)
            path = directory / audio
            media[audio] = MediaEntry(sha256=sha256_file(path), bytes=path.stat().st_size)
            fade_in_ms, fade_out_ms = run.fades
            segment_clips.append(
                SegmentClip(
                    audio=audio,
                    offset_sec=round(run.start - origin, 6),
                    duration_sec=round(run.duration, 6),
                    fade_in_ms=fade_in_ms,
                    fade_out_ms=fade_out_ms,
                    join_in_mode=run.clips[0].join_in_mode,
                    lane=_lane_for(run, lane_ends, lanes),
                )
            )
    segment = SegmentFile(
        id=segment_id,
        name=name.strip(),
        kind=chosen_kind,
        role=role or (TrackRole.DIALOGUE if talk else first_track.role),
        fader_db=levels.fader_db,
        clips=segment_clips,
        media=media,
    )
    write_text_atomic(directory / SEGMENT_JSON, segment_json(segment))
    return segment


def save_segment(
    workspace: ProjectWorkspace,
    store: SegmentStore,
    *,
    name: str,
    kind: SegmentKind | None = None,
    clip_ids: Sequence[str] | None = None,
    time_range: tuple[float, float] | None = None,
    role: TrackRole | None = None,
) -> AddResult:
    """Capture a segment from the project and add it to ``store``."""
    restore_freed(workspace)
    with tempfile.TemporaryDirectory(prefix="segment-capture-") as scratch:
        capture_segment(
            workspace,
            name=name,
            directory=Path(scratch),
            kind=kind,
            clip_ids=clip_ids,
            time_range=time_range,
            role=role,
        )
        return store.add(Path(scratch))

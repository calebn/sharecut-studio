"""The integer sample grid that a track's stem and its windows share."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.engines.audio import delay_frames
from podcast_mcp.engines.clip_sources import (
    _cached_gate_fill,
    _fill_source_path,
    _hole_fill_paths,
    _placement_source_path,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_probe import audio_start_sec, probe_media
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.coded_error import CodedValueError

_MAX_GRID_RATE = 192_000


@dataclass(frozen=True)
class TrackGrid:
    """One integer sample grid for every clip of a track, so a window and the stem agree (#2456).

    ``atrim`` rounds a piece's start and end separately, so pieces cut from float seconds
    drift from ``timeline_start * rate`` and drift differently in a window. Placing every
    clip on whole samples, with source times from ``MediaSeek.sample_time``, makes a joined
    run's pieces sum to the clip edges exactly, whichever clip the render starts at.
    """

    rate: int
    seeks: Mapping[Path, MediaSeek]

    def frame(self, seconds: float) -> int:
        return delay_frames(seconds, self.rate)

    def source_frame(self, path: Path, seconds: float) -> int:
        return self.seeks[path].first_sample(seconds, self.rate)

    def source_time(self, path: Path, frame: int) -> float:
        return self.seeks[path].sample_time(frame, self.rate)


def track_grid(
    project: EpisodeProject,
    track: Track,
    clips: list[Clip],
    eng: FFmpegEngine | None = None,
    *,
    window: tuple[float, float] | None = None,
    forced_rate: int | None = None,
) -> TrackGrid | None:
    """Choose the sample grid for a track's stem and its windows.

    If ``graph_rate`` supplies ``forced_rate``, FFmpeg resamples every recording
    before ``atrim``. The grid uses that rate even for mixed-rate recordings.

    Otherwise, the grid uses a rate shared by the recordings and fills.
    Return None when rates differ, a required rate is unavailable, or the
    rate exceeds the grid limit. The render then uses float placement with
    sample-rounded delays. Errors from ``audio_start_sec`` propagate.

    A ``window`` limits the seek table. Without a forced rate, the rate check
    also considers clips outside the window so the window and stem use the
    same placement rule. Without ``eng``, use the shared ``audio_start_sec``
    probe for the container lead.
    """
    lead_of = eng.audio_start_sec if eng is not None else audio_start_sec
    # The grid-or-float choice reads every clip of the track, so a window takes the same
    # placement rule as the stem; only the seek table is limited to the window's clips. A
    # clip outside the window that the window never reads (missing or unprobeable file) is
    # skipped: the stem reports it, and the window renders without it.
    recordings: dict[Path, None] = {}
    others: dict[Path, None] = {}
    optional: dict[Path, None] = {}
    source_paths: dict[Any, Any] = {}
    fill_paths: dict[str | None, Path] = {}
    seen_clean_inside: set[str | None] = set()
    seen_clean_any: set[str | None] = set()
    for clip in clips:
        inside = window is None or (
            clip.timeline_end > window[0] and clip.timeline_start < window[1]
        )
        clean = (
            clip.timing is None
            and not clip.mute_regions
            and clip.auto_reduction
            and not (clip.bleed_restore and clip.bleed_restore.regions)
        )
        source_id = clip.source_id
        if clean:
            if inside:
                if source_id in seen_clean_inside:
                    continue
            elif source_id in seen_clean_any:
                continue
        found: dict[Path, None] = {}
        try:
            path = _placement_source_path(project, track, clip, source_paths)
            found[path] = None
            if (fill := _cached_gate_fill(project, track, path, source_paths)) is not None:
                found[fill] = None
            if clip.timing is not None and any(step.delta_sec > 0 for step in clip.timing.steps):
                found.update(_hole_fill_paths(project, track))
            for region in clip.mute_regions:
                if region.fill is not None:
                    p = _fill_source_path(project, track, clip, region.fill.source_id, fill_paths)
                    found[p] = None
        except (FileNotFoundError, CodedValueError):
            if inside:
                raise
            continue
        if clean:
            seen_clean_any.add(source_id)
            if inside:
                seen_clean_inside.add(source_id)
        if inside:
            recordings[path] = None
            others.update({fill_path: None for fill_path in found if fill_path != path})
        else:
            optional.update(found)

    def seeks() -> dict[Path, MediaSeek]:
        return {path: MediaSeek.at(0.0, lead_sec=lead_of(path)) for path in recordings}

    if forced_rate is not None:
        return TrackGrid(forced_rate, seeks())
    rates = set()
    for path in (*recordings, *others, *optional):
        probe = probe_media(path)
        if probe is None:
            if path in optional and path not in recordings and path not in others:
                continue
            return None
        rates.add(probe.sample_rate)
    if len(rates) != 1:
        return None
    rate = rates.pop()
    if rate > _MAX_GRID_RATE:
        return None
    return TrackGrid(rate, seeks())

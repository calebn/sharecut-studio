"""Hear where a recorded camera segment sits, from the sync sound in its file (#6040).

The page records the person's own sound into their camera's file, the same that is in their
landed WAV. The measurement is the one that lines up imported cameras. It is told where to look,
so it reads only the stretch of the WAV around the place that the clock gives.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.sync_sound_times import sync_sound_times
from podcast_mcp.engines.video_probe_parser import parse_video_probe_payload
from podcast_mcp.engines.video_segment_sound import SOUND_SHIFT_MAX_SEC
from podcast_mcp.engines.video_sound_sync import sync_from_sound
from podcast_mcp.engines.video_sync import CameraSyncMeasurement, FloatArray
from podcast_mcp.models.video import MAX_SYNC_STEPS
from podcast_mcp.services.media.camera_sound_sync import UNREADABLE_SOUND, FileSound

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Stretch:
    """A stretch of a file's sound, loaded once for each rate. Its own time starts at zero."""

    load: Callable[[int], FloatArray | NDArray[np.float32]]
    duration_sec: float
    kept: dict[int, NDArray[np.float32]] = field(default_factory=dict)

    def read(self, start_sec: float, duration_sec: float, sample_rate: int) -> FloatArray:
        whole = self.kept.get(sample_rate)
        if whole is None:
            whole = self.kept[sample_rate] = self.load(sample_rate).astype(np.float32)
        out = np.zeros(round(duration_sec * sample_rate), dtype=np.float64)
        first = round(start_sec * sample_rate)
        low, high = max(0, first), min(whole.size, first + out.size)
        if high > low:
            out[low - first : high - first] = whole[low:high]
        return out


def hear_segment(
    path: Path,
    lead_path: Path,
    *,
    lead_source_id: str,
    offset_sec: float,
    first_pts_sec: float,
    length_sec: float,
    on_progress: Callable[[float], None] = lambda _share: None,
) -> CameraSyncMeasurement | None:
    """Where *path* is in *lead_path*, or None where the sound can't tell.

    *offset_sec* is the clock's answer: the lead's second minus the one on the file's own clock.
    """
    engine = FFmpegEngine()
    try:
        meta = parse_video_probe_payload(engine.probe_video_json(path))
        if not meta.audio_streams:
            return None
        clock = meta.container_start_sec
        seconds = max(0.0, first_pts_sec - clock) + length_sec
        lead_seconds = engine.probe(lead_path).duration_sec
        begin = max(0.0, clock + offset_sec - SOUND_SHIFT_MAX_SEC)
        end = min(lead_seconds, clock + offset_sec + seconds + SOUND_SHIFT_MAX_SEC)
        if end <= begin:
            return None
        place = clock + offset_sec - begin
        lead, camera = FileSound(lead_path, lead_seconds), FileSound(path, seconds)
        times = sync_sound_times(path, clock)
        found = sync_from_sound(
            _Stretch(lambda rate: lead.read(begin, end - begin, rate), end - begin),
            _Stretch(
                lambda rate: times.lay(camera.read(0.0, times.decoded_sec, rate), rate, seconds),
                seconds,
            ),
            media_id=path.stem,
            lead_source_id=lead_source_id,
            same_microphone=True,
            offsets=(place - SOUND_SHIFT_MAX_SEC, place + SOUND_SHIFT_MAX_SEC),
            on_progress=on_progress,
        )
    except UNREADABLE_SOUND:
        log.warning("the sync sound of a camera segment can't be read", exc_info=True)
        return None
    if not found.director_eligible or len(found.steps) > MAX_SYNC_STEPS:
        return None
    return replace(
        found,
        offset_sec=found.offset_sec + begin - clock * (1.0 + found.drift_ppm * 1e-6),
        steps=tuple(replace(step, at_sec=step.at_sec + clock) for step in found.steps),
    )


__all__ = ["hear_segment"]

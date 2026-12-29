"""A track's room-tone floor, quiet runs and sample checks.

The track is read once as 10 ms frame levels (:class:`TrackFloor`). Its noise floor is
the 10th percentile of its live frames (digital silence excluded), as the breath detector
reads one cut's context. A *quiet run* is a stretch where every frame is live and within
``FLOOR_BAND_DB`` of the floor: room tone is steady, so a click, a breath or a syllable
ends the run, and ``SPEECH_GUARD_SEC`` is trimmed from each end that meets louder audio
or digital silence, where a word's attack or tail, or a gate's, still sits at the floor.
The speech level is the 90th percentile of the frames above that band, so a track with
little speech still measures its voice rather than its floor.

A track with more digital silence than quiet live frames is gated: its bed is the
silence, and its live frames are speech whose quiet onsets and tails would pass for a
floor. It has no quiet runs, so no room tone, and the result does not hang on the voice
detector. Its floor and speech level are still measured: the gate fill reads its speech
level for the same credibility rule (``engines/gate_fill.py``).

Spectral flatness is not a check: on the lab tape the room floor's flatness (median
0.019, 10th percentile 0.005) overlaps voice and bleed (median 0.005), so no threshold
separates them; the floor band does.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import numpy as np

from podcast_mcp.engines.snr_adaptive import (
    MIN_SNR_BELOW_SPEECH_DB,
    PERIODICITY_BELOW_SPEECH_DB,
    classify_track_floor,
)
from podcast_mcp.engines.ungated_audio import held_mono_full
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db_stream
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.tracks import track_audio_path

log = logging.getLogger("podcast_mcp.engines.room_tone")

FRAME_SEC = 0.01
# Silero's rate. Levels see up to 8 kHz, where hiss and sibilance sit.
SAMPLE_RATE = 16000
# The held decode is the stream's samples; slices keep the RMS squares as small as the stream's.
_HELD_CHUNK = SAMPLE_RATE * 60
FLOOR_PERCENTILE = 10.0
SPEECH_PERCENTILE = 90.0
# Every frame of a quiet run sits within this of the floor.
FLOOR_BAND_DB = 10.0
# A sample's RMS sits within this of the floor ...
MAX_ABOVE_FLOOR_DB = 6.0
# ... and at least this far under the speech level (#5587: 15 dB SNR floor; bleed and voice
# are rejected separately by peer-envelope correlation and speech-band periodicity).
MIN_BELOW_SPEECH_DB = MIN_SNR_BELOW_SPEECH_DB
MAX_SPEECH_PROB = 0.5
# A shorter run is a scrap between sounds; tiling it reads as a flutter, not a room.
MIN_SAMPLE_SEC = 0.25
# Trimmed from each end of a quiet run that meets speech or digital silence: there a
# word's attack or reverb tail, or a gate opening or closing, sits at the floor's level
# while it is still voice, which no level check or absent voice detector can catch.
SPEECH_GUARD_SEC = 0.15
Span = tuple[float, float]
"""Half-open ``(start, end)`` in source seconds."""


@dataclass(frozen=True)
class TrackFloor:
    """One track's source audio as room-tone candidates.

    ``runs`` are the quiet runs, in source seconds; none on a gated track. ``speech_db`` is
    None when no frame rises above the floor band.
    """

    path: Path
    floor_db: float
    speech_db: float | None
    runs: tuple[Span, ...]


@dataclass(frozen=True)
class Sample:
    """A window of track audio measured as a room-tone candidate."""

    start: float
    end: float
    rms_db: float
    speech_prob: float | None
    periodic_voice: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class LiveFloor:
    floor: TrackFloor
    gated: bool


@dataclass(frozen=True)
class DigitalSilence:
    path: Path


@dataclass(frozen=True)
class Unmeasured:
    cause: Literal["missing_file", "unreadable_file"]
    path: Path


FloorRead = LiveFloor | DigitalSilence | Unmeasured
Check = Callable[[Sample, TrackFloor], bool]


def _is_unvoiced(s: Sample, t: TrackFloor) -> bool:
    near = t.speech_db is not None and s.rms_db > t.speech_db - PERIODICITY_BELOW_SPEECH_DB
    return (s.speech_prob is None or s.speech_prob < MAX_SPEECH_PROB) and not (
        near and s.periodic_voice
    )


# A sample is room tone only when every row holds; the name is the reason it is not.
CHECKS: tuple[tuple[str, Check], ...] = (
    ("above_floor", lambda s, t: s.rms_db <= t.floor_db + MAX_ABOVE_FLOOR_DB),
    (
        "near_speech",
        lambda s, t: t.speech_db is None or s.rms_db <= t.speech_db - MIN_BELOW_SPEECH_DB,
    ),
    ("voiced", _is_unvoiced),
)


def rejection(sample: Sample, track: TrackFloor) -> str | None:
    """The first ``CHECKS`` row ``sample`` fails, or None when it is room tone."""
    return next((name for name, holds in CHECKS if not holds(sample, track)), None)


def _warm_floors(project: EpisodeProject) -> None:
    """Measure every dialogue recording's floor side by side, so the picks that follow read them cached."""
    paths: list[Path] = []
    for track in project.tracks:
        if track.role == TrackRole.DIALOGUE and track.media is not None:
            try:
                paths.append(track_audio_path(project, track.id))
            except (OSError, ValueError):
                continue
    run_parallel(paths, track_floor)


def _voice_detector_missing() -> bool:
    from podcast_mcp.engines.vad_silero import get_shared_vad

    return get_shared_vad() is None


def _speech_prob(audio: np.ndarray) -> float | None:
    from podcast_mcp.engines.vad_silero import get_shared_vad

    vad = get_shared_vad()
    if vad is None or audio.size == 0:
        return None
    return float(np.max(vad.speech_probs(audio)))


_FLOOR_FLIGHTS: dict[tuple[Path, FileRevision, str | None], list[Any]] = {}
_FLOOR_FLIGHTS_LOCK = threading.Lock()


def _floor_single_flight(
    path: Path, revision: FileRevision, content_sha256: str | None
) -> FloorRead:
    """A second thread asking for a file revision being measured waits for the first."""
    key = (path, revision, content_sha256)
    with _FLOOR_FLIGHTS_LOCK:
        flight = _FLOOR_FLIGHTS.setdefault(key, [threading.Lock(), 0])
        flight[1] += 1
    try:
        with flight[0]:
            return _track_floor(path, revision, content_sha256)
    finally:
        with _FLOOR_FLIGHTS_LOCK:
            flight[1] -= 1
            if flight[1] == 0:
                del _FLOOR_FLIGHTS[key]


def track_floor(path: Path, *, content_sha256: str | None = None) -> FloorRead:
    """Live, digital or unreadable source facts cached per file revision."""
    try:
        resolved = path.resolve(strict=True)
        return _floor_single_flight(resolved, file_revision(resolved), content_sha256)
    except FileNotFoundError:
        return Unmeasured("missing_file", path)
    except Exception as exc:
        log.warning("room tone levels unavailable for %s: %s", path, exc)
        return Unmeasured("unreadable_file", path)


@lru_cache(maxsize=64)
def _track_floor(
    path: Path, revision: FileRevision, content_sha256: str | None = None
) -> FloorRead:
    """Decode ``path`` once per file revision into its floor, speech level and quiet runs."""
    del revision  # part of the cache key: a replaced file is measured again
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    frame = round(SAMPLE_RATE * FRAME_SEC)
    try:
        held = held_mono_full(path, sample_rate=SAMPLE_RATE) if content_sha256 is None else None
        chunks = (
            (held[i : i + _HELD_CHUNK] for i in range(0, held.size, _HELD_CHUNK))
            if held is not None
            else FFmpegEngine().stream_mono_f32(path, sample_rate=SAMPLE_RATE)
        )
        frames = frame_rms_db_stream(chunks, frame, frame, floor_db=DIGITAL_SILENCE_DB)
    except FileNotFoundError:
        return Unmeasured("missing_file", path)
    except Exception as exc:
        log.warning("room tone levels unavailable for %s: %s", path, exc)
        return Unmeasured("unreadable_file", path)
    if frames.size == 0 or not np.all(np.isfinite(frames)):
        return Unmeasured("unreadable_file", path)
    classified = classify_track_floor(
        frames,
        frame_sec=FRAME_SEC,
        floor_percentile=FLOOR_PERCENTILE,
        floor_band_db=FLOOR_BAND_DB,
        speech_percentile=SPEECH_PERCENTILE,
        speech_guard_sec=SPEECH_GUARD_SEC,
    )
    if classified is None:
        return DigitalSilence(path)
    return LiveFloor(TrackFloor(path, *classified[:3]), classified[3])

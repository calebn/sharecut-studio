"""The track's recorded room-tone bed: whether its registered source renders."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.room_tone_floor import (
    FLOOR_PERCENTILE,
    FRAME_SEC,
    SAMPLE_RATE,
    SPEECH_GUARD_SEC,
    Sample,
    Span,
    TrackFloor,
    _speech_prob,
    _voice_detector_missing,
    rejection,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, rms_db
from podcast_mcp.util.project_state import FileRevision, file_revision

log = logging.getLogger("podcast_mcp.engines.room_tone")

# A bed is checked in windows this long, hopping by half: a burst of speech in a long
# bed must not be averaged away by the steady room around it. A usable run shorter than
# ``BED_MIN_USABLE_SEC`` would be tiled into a stutter.
BED_WINDOW_SEC = 0.5
BED_MIN_USABLE_SEC = 3.0
MAX_BED_VERDICTS = 16


@dataclass(frozen=True)
class RecordedBedSample:
    start: float
    end: float
    source_id: str
    path: Path
    revision: FileRevision = field(default=(0, 0, 0, 0), compare=False, kw_only=True)


@dataclass(frozen=True)
class BedUnavailable:
    cause: str
    rejected_checks: tuple[str, ...] = ()


def room_tone_source_id(track_id: str) -> str:
    """Stable ``sources[]`` id for a track's recorded room-tone bed."""
    return f"room-tone-{track_id}"


def room_tone_bed_digest(project: EpisodeProject, track_id: str | None = None) -> str:
    """Which registered beds render (``track_id``'s only, when given), and why not: part of a
    preview's cache key."""
    parts: list[list[object]] = []
    for track in project.tracks:
        if track.room_tone is None or (track_id is not None and track.id != track_id):
            continue
        bed = room_tone_bed(project, track.id)
        if isinstance(bed, BedUnavailable):
            parts.append([track.id, bed.cause, list(bed.rejected_checks)])
        else:
            parts.append([track.id, bed.source_id, bed.start, bed.end, list(bed.revision)])
    return json.dumps(parts) if parts else ""


def room_tone_bed(project: EpisodeProject, track_id: str) -> RecordedBedSample | BedUnavailable:
    """Read the registered source that a bed clip actually renders."""
    track = project.track_by_id(track_id)
    if track is None or track.room_tone is None:
        return BedUnavailable("missing_bed")
    bed_sec = float(track.room_tone.duration_sec or 0.0)
    source_id = room_tone_source_id(track_id)
    source = project.source_by_id(source_id)
    if bed_sec <= 0 or source is None:
        return BedUnavailable("unregistered_bed")
    from podcast_mcp.util.workspace_paths import resolve_under_workspace

    try:
        path = resolve_under_workspace(project, source.path)
        revision = file_revision(path)
        audio = load_mono_window(path, start_sec=0.0, duration_sec=bed_sec, sample_rate=SAMPLE_RATE)
        if file_revision(path) != revision:
            return BedUnavailable("unreadable_file")
    except FileNotFoundError:
        return BedUnavailable("missing_file")
    except Exception as exc:
        log.warning("room tone bed %s unreadable: %s", source_id, exc)
        return BedUnavailable("unreadable_file")
    if audio.size == 0 or not np.all(np.isfinite(audio)):
        return BedUnavailable("unreadable_file")
    if rms_db(audio, floor_db=DIGITAL_SILENCE_DB) <= DIGITAL_SILENCE_DB:
        return BedUnavailable("digital_silence")
    try:
        verdict = _bed_verdict(path, revision, audio)
    except Exception as exc:
        log.warning("room tone bed %s could not be measured: %s", source_id, exc)
        return BedUnavailable("unreadable_file")
    if isinstance(verdict, BedUsable):
        return RecordedBedSample(verdict.start, verdict.end, source_id, path, revision=revision)
    return BedUnavailable("contaminated_bed", verdict)


@dataclass(frozen=True)
class BedUsable:
    start: float
    end: float


BedVerdict = BedUsable | tuple[str, ...]
"""The usable stretch of a bed, or why none is: the ``CHECKS`` row its loudest window
failed, or ``no_usable_run`` when that window passes but no run is long enough."""
_BED_VERDICTS: dict[tuple[Path, FileRevision, int, bool], BedVerdict] = {}


def _bed_verdict(path: Path, revision: FileRevision, audio: np.ndarray) -> BedVerdict:
    """The bed's usable stretch, measured once per file revision.

    The bed has no transcript and its own gain, so it is held to its own floor and speech
    level, window by window; the usable stretch is the longest run of windows that pass
    every row. The detector is in the key because ``voiced`` passes without one.
    """
    key = (path, revision, audio.size, not _voice_detector_missing())
    verdict = _BED_VERDICTS.get(key)
    if verdict is None:
        verdict = _measure_bed(path, audio)
        if len(_BED_VERDICTS) >= MAX_BED_VERDICTS:
            _BED_VERDICTS.clear()
        _BED_VERDICTS[key] = verdict
    return verdict


def _measure_bed(path: Path, audio: np.ndarray) -> BedVerdict:
    window = max(1, round(SAMPLE_RATE * BED_WINDOW_SEC))
    hop = max(1, window // 2)
    starts = [*range(0, max(audio.size - window, 0) + 1, hop)]
    if starts[-1] + window < audio.size:
        starts.append(audio.size - window)
    levels_all = np.array(
        [rms_db(audio[i : i + window], floor_db=DIGITAL_SILENCE_DB) for i in starts]
    )
    # A gated bed is live room noise between stretches of digital silence; those windows
    # would pull the floor below the room itself.
    frame = round(SAMPLE_RATE * FRAME_SEC)
    silent = np.array(
        [
            rms_db(audio[i : i + frame], floor_db=DIGITAL_SILENCE_DB) <= DIGITAL_SILENCE_DB
            for i in range(0, audio.size, frame)
        ]
    )
    live = np.array([not silent[i // frame : -(-(i + window) // frame)].any() for i in starts])
    if not live.any():
        live = np.ones(len(starts), dtype=bool)
    levels = levels_all[live]
    floor_db = float(np.percentile(levels, FLOOR_PERCENTILE))
    track = TrackFloor(path=path, floor_db=floor_db, speech_db=None, runs=())
    samples = [
        Sample(
            i / SAMPLE_RATE,
            min(i + window, audio.size) / SAMPLE_RATE,
            float(level),
            _speech_prob(audio[i : i + window]),
        )
        for i, level, is_live in zip(starts, levels_all, live, strict=True)
        if is_live
    ]
    usable = _longest_passing_run(
        samples, track, minimum_sec=min(BED_MIN_USABLE_SEC, _longest_live_stretch_sec(samples))
    )
    if usable is not None:
        return BedUsable(*usable)
    loudest = Sample(0.0, audio.size / SAMPLE_RATE, float(levels.max()), _speech_prob(audio))
    failed = rejection(loudest, track) or "no_usable_run"
    log.warning(
        "room tone bed %s rejected as contaminated by %s (loudest window %.1f dB, "
        "floor %.1f dB); using track audio",
        path.name,
        failed,
        loudest.rms_db,
        floor_db,
    )
    return (failed,)


def _longest_live_stretch_sec(samples: Sequence[Sample]) -> float:
    """Seconds in the longest chain of overlapping windows, which no run can exceed."""
    longest = 0.0
    start = reached = None
    for sample in samples:
        if start is None or reached is None or sample.start >= reached:
            start = sample.start
        reached = sample.end
        longest = max(longest, reached - start)
    return longest


def _longest_passing_run(
    samples: Sequence[Sample], track: TrackFloor, *, minimum_sec: float
) -> Span | None:
    """The longest stretch of overlapping windows that all pass, at least ``minimum_sec``.

    A run stops ``SPEECH_GUARD_SEC`` short of every failed window that overlaps its ends:
    a word's attack or tail, or a cough's, sits at the floor's level while it is not
    room tone.
    """
    passed = [rejection(sample, track) is None for sample in samples]
    failed = [sample for sample, ok in zip(samples, passed, strict=True) if not ok]
    best: Span | None = None
    first = 0
    for index, sample in enumerate(samples):
        if not passed[index]:
            continue
        if not (index > 0 and passed[index - 1] and sample.start < samples[index - 1].end):
            first = index
        if index + 1 < len(samples) and passed[index + 1] and samples[index + 1].start < sample.end:
            continue
        start, end = samples[first].start, sample.end
        for bad in failed:
            if bad.start <= start < bad.end:
                start = bad.end + SPEECH_GUARD_SEC
            if bad.start < end <= bad.end:
                end = bad.start - SPEECH_GUARD_SEC
        if end - start >= minimum_sec - 1e-9 and (best is None or end - start > best[1] - best[0]):
            best = (start, end)
    return best

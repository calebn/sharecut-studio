"""Picking one room-tone sample from a track's quiet runs.

A request ranks the quiet runs by distance from the cut (all of them sit at the floor,
so the nearest matches the room at the cut best), takes the window of its length nearest
the cut from each, and returns the first window that passes every row of ``CHECKS`` and
leaves every other speaker at their floor; with no such window among the first few that
pass, the one under the quietest other speaker.

A pick, the pool's included, also rejects a window whose level envelope follows another
track's voice: that voice reaches this microphone as bleed under the level checks.
"""

from __future__ import annotations

import contextlib
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.align import (
    AudioWindowUnavailableError,
    MonoWindowReader,
    load_mono_window,
)
from podcast_mcp.engines.alignment_key import (
    ingest_alignment_entry,
    speaker_key_unique,
    speaker_label,
)
from podcast_mcp.engines.room_tone_bleed import envelope_db, follows
from podcast_mcp.engines.room_tone_causes import SampleAbsentCause
from podcast_mcp.engines.room_tone_floor import (
    FLOOR_BAND_DB,
    FRAME_SEC,
    MIN_SAMPLE_SEC,
    SAMPLE_RATE,
    LiveFloor,
    Sample,
    Span,
    TrackFloor,
    _speech_prob,
    rejection,
    track_floor,
)
from podcast_mcp.engines.snr_adaptive import has_voiced_speech_periodicity
from podcast_mcp.models import Clip, EpisodeProject, Track, TrackRole
from podcast_mcp.util.batch_scope import frozen_reader, scoped_by_file
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, rms_db
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.tracks import track_audio_path

log = logging.getLogger("podcast_mcp.engines.room_tone")

MAX_CANDIDATES = 16
# A candidate whose every peer sits within this of its own floor carries no one's voice: the
# nearest such candidate is taken at once. Otherwise the candidates are ranked by how far the
# loudest peer rises above its floor, quietest first.
PEER_QUIET_DB = 3.0
# Each ranked run keeps its best window. Ranking stops after this many runs have a passing
# window: each window read costs every peer's file, so a run measured above PEER_QUIET_DB may
# cost up to four reads (see ``_window_offsets``) before the next run is tried.
MAX_RANKED = 4


@dataclass(frozen=True)
class OwnQuietSample:
    sample: Sample
    bed_failure: str | None = None
    bed_rejected_checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class SampleAbsent:
    cause: SampleAbsentCause
    rejected_checks: tuple[str, ...] = ()
    unreadable_windows: int = 0
    bed_failure: str | None = None
    bed_rejected_checks: tuple[str, ...] = ()


_SHIFT_EPS_SEC = 1e-3


def _peer_tracks(project: EpisodeProject, track_id: str) -> list[Track]:
    return [
        other
        for other in project.tracks
        if other.id != track_id and other.media is not None and other.role == TrackRole.DIALOGUE
    ]


def _ingest_shift(project: EpisodeProject, track_id: str) -> float:
    """Timeline minus source seconds that ingest placed the track's primary recording at.

    The entries relate the files to each other, so where the clips sit now is not compared.
    """
    track = project.track_by_id(track_id)
    entries = project.meta.ingest_alignment
    if track is None or not entries:
        return 0.0
    on_primary: dict[str | None, bool] = {}
    primary: list[Clip] = []
    for clip in project.clips:
        if clip.track_id != track_id:
            continue
        if clip.source_id not in on_primary:
            on_primary[clip.source_id] = None in project.equivalent_source_ids(
                track_id, clip.source_id
            )
        if on_primary[clip.source_id]:
            primary.append(clip)
    if not primary:
        return 0.0
    first = min(primary, key=lambda c: c.timeline_start)
    entry = ingest_alignment_entry(project, track, first)
    if entry is not None:
        shifts = [entry.source_to_timeline_shift_sec]
    else:
        # A split mints new clip ids, so the entries written for the original clips remain.
        shifts = [
            e.source_to_timeline_shift_sec
            for key, e in entries.items()
            if key.startswith(f"{track_id}:")
        ]
        if speaker_key_unique(project, track) and speaker_label(track) in entries:
            shifts.append(entries[speaker_label(track)].source_to_timeline_shift_sec)
    if not shifts or max(shifts) - min(shifts) > _SHIFT_EPS_SEC:
        return 0.0
    return shifts[0]


def _no_foreign_voice(project: EpisodeProject, track_id: str) -> Callable[[Span], float | None]:
    """Another track's voice reaches this microphone as bleed near the room's floor, under any
    level check: a pad tiling it repeats the word. A peer's window is read from its file,
    shifted by the difference of the two tracks' ingest alignments (each its own clock).

    None for a window a peer's voice follows, else how many dB the loudest covering peer rises
    over its floor there (0 with no peers; infinite when no peer's file covers it, no evidence
    either way, so it ranks last). A peer whose file ends first is left out of the maximum.
    """
    own_path = track_audio_path(project, track_id)
    own_shift = _ingest_shift(project, track_id)
    others: list[tuple[Path, float, float]] = []
    for other in _peer_tracks(project, track_id):
        read = track_floor(track_audio_path(project, other.id))
        if isinstance(read, LiveFloor):
            # A gated peer's live frames are all speech: any live frame is its voice.
            floor_db = DIGITAL_SILENCE_DB if read.gated else read.floor.floor_db
            others.append((read.floor.path, floor_db, own_shift - _ingest_shift(project, other.id)))

    def envelope(path: Path, span: Span) -> np.ndarray:
        return _cached_envelope(path, span)

    def clear(span: Span) -> float | None:
        try:
            own = envelope(own_path, span)
        except Exception as exc:
            log.warning("room tone window %.2f-%.2f unreadable: %s", span[0], span[1], exc)
            return None
        covered: list[float] = []
        for path, floor_db, offset in others:
            if span[0] + offset < 0:
                continue
            try:
                theirs = envelope(path, (span[0] + offset, span[1] + offset))
            except AudioWindowUnavailableError as exc:
                # A recording that ends before the window has no voice there to bleed in.
                log.debug("room tone window %.2f-%.2f not on %s: %s", span[0], span[1], path, exc)
                continue
            except Exception as exc:
                # A peer the window cannot be read from may be speaking in it: the window is
                # not shown clear, so it is not room tone.
                log.warning(
                    "room tone window %.2f-%.2f unreadable on %s: %s", span[0], span[1], path, exc
                )
                return None
            if not theirs.size:
                continue
            peak = float(np.max(theirs)) - floor_db
            if peak > FLOOR_BAND_DB and follows(own, theirs):
                return None
            covered.append(peak)
        if others and not covered:
            return math.inf
        return max(covered, default=0.0)

    return clear


def _pick_sample(
    track: TrackFloor,
    *,
    near_sec: float,
    duration_sec: float,
    avoid: Sequence[Span] = (),
    min_sec: float = MIN_SAMPLE_SEC,
    clear: Callable[[Span], float | None] | None = None,
) -> OwnQuietSample | SampleAbsent:
    """The room-tone sample least likely to carry another voice, nearest ``near_sec`` among equals.

    Quiet runs are tried nearest first. The first passing sample whose peers all sit at their
    floor (``PEER_QUIET_DB``) is taken at once; with none, the passing sample under the quietest
    peer wins, the nearer run breaking ties. A run long enough to hold more than one window is
    tried at its start, middle and end too while its nearest window sits above the peers' floor,
    because a faint bleed burst can lie in one part of a long run and not the rest.
    """
    need = min(duration_sec, min_sec)
    if not track.runs:
        return SampleAbsent("no_quiet_run")
    eligible = [run for run in track.runs if run[1] - run[0] >= need - 1e-9]
    if not eligible:
        return SampleAbsent("too_short")
    runs = [r for r in subtract_intervals(eligible, avoid) if r[1] - r[0] >= need - 1e-9]
    runs.sort(key=lambda r: max(r[0] - near_sec, near_sec - r[1], 0.0))
    if not runs:
        return SampleAbsent("excluded")
    rejected: list[str] = []
    unreadable = 0
    passed: list[tuple[float, int, Sample]] = []
    for order, run in enumerate(runs[:MAX_CANDIDATES]):
        best: tuple[float, Sample] | None = None
        for index, window in enumerate(_window_offsets(run, near_sec, duration_sec)):
            if index and (best is None or not PEER_QUIET_DB < best[0] < math.inf):
                break
            sample = _measure(track, window)
            if sample is None:
                unreadable += 1
                continue
            failed = rejection(sample, track)
            excess = 0.0
            if failed is None and clear is not None:
                heard = clear((sample.start, sample.end))
                if heard is None:
                    failed = "other_voice"
                else:
                    excess = heard
            if failed is None:
                if excess <= PEER_QUIET_DB:
                    return OwnQuietSample(sample)
                if best is None or excess < best[0]:
                    best = (excess, sample)
            elif failed not in rejected:
                rejected.append(failed)
        if best is not None:
            passed.append((best[0], order, best[1]))
        if len(passed) >= MAX_RANKED:
            break
    if passed:
        return OwnQuietSample(min(passed, key=lambda x: x[:2])[2])
    if len(runs) > MAX_CANDIDATES:
        return SampleAbsent("candidate_limit", tuple(rejected), unreadable)
    if rejected:
        return SampleAbsent("rejected", tuple(rejected), unreadable)
    return SampleAbsent("window_unreadable", unreadable_windows=unreadable)


def _window_offsets(run: Span, near_sec: float, duration_sec: float) -> list[Span]:
    """The window nearest ``near_sec``, then the run's start, middle and end windows, each
    kept only if it sits at least half a window from every window already listed."""
    first = _window_nearest(run, near_sec, duration_sec)
    length = first[1] - first[0]
    windows = [first]
    for centre in (run[0] + length / 2.0, (run[0] + run[1]) / 2.0, run[1] - length / 2.0):
        window = _window_nearest(run, centre, duration_sec)
        if all(abs(window[0] - kept[0]) >= length / 2.0 for kept in windows):
            windows.append(window)
    return windows


def _window_nearest(run: Span, near_sec: float, duration_sec: float) -> Span:
    length = min(duration_sec, run[1] - run[0])
    start = min(max(near_sec - length / 2.0, run[0]), run[1] - length)
    return start, start + length


def _window_reader(path: Path) -> MonoWindowReader | None:
    return frozen_reader(("room_tone_wav_reader", str(path)), lambda: MonoWindowReader(path))


def _read_envelope(path: Path, span: Span) -> np.ndarray:
    audio = load_mono_window(
        path,
        start_sec=span[0],
        duration_sec=span[1] - span[0],
        sample_rate=SAMPLE_RATE,
        reader=_window_reader(path),
    )
    return envelope_db(audio, int(FRAME_SEC * SAMPLE_RATE))


def _cached_envelope(path: Path, span: Span) -> np.ndarray:
    try:
        return scoped_by_file(
            "room_tone_envelope",
            path,
            (span[0], span[1], SAMPLE_RATE, FRAME_SEC),
            lambda: _read_envelope(path, span),
        )
    except OSError:
        return _read_envelope(path, span)


def _measure_uncached(track: TrackFloor, span: Span) -> Sample | None:
    start, end = span
    try:
        audio = load_mono_window(
            track.path,
            start_sec=start,
            duration_sec=end - start,
            sample_rate=SAMPLE_RATE,
            reader=_window_reader(track.path),
        )
        if audio.size == 0 or not np.all(np.isfinite(audio)):
            return None
        speech_prob = _speech_prob(audio)
    except Exception as exc:
        log.warning("room tone window %.2f-%.2f unmeasurable: %s", start, end, exc)
        return None
    periodic = has_voiced_speech_periodicity(audio, SAMPLE_RATE)
    with contextlib.suppress(OSError):
        scoped_by_file(
            "room_tone_envelope",
            track.path,
            (start, end, SAMPLE_RATE, FRAME_SEC),
            lambda: envelope_db(audio, int(FRAME_SEC * SAMPLE_RATE)),
        )
    return Sample(start, end, rms_db(audio, floor_db=DIGITAL_SILENCE_DB), speech_prob, periodic)


def _measure(track: TrackFloor, span: Span) -> Sample | None:
    try:
        return scoped_by_file(
            "room_tone_measure",
            track.path,
            (span[0], span[1], SAMPLE_RATE),
            lambda: _measure_uncached(track, span),
        )
    except OSError:
        return _measure_uncached(track, span)

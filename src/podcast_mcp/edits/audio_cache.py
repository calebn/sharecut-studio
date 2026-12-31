from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cached_property, partial
from pathlib import Path

import numpy as np

from podcast_mcp.edits.sibilant import SibilantProfile, calibrate_sibilant_profile
from podcast_mcp.engines.gate_fill import current_gate_fill_path
from podcast_mcp.engines.level_profile import (
    LEVEL_FRAME_SEC,
    PROFILE_SAMPLE_RATE,
    LevelProfile,
    file_level_profile,
    track_profile,
)
from podcast_mcp.engines.level_profile_multi import file_level_profiles
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.batch_scope import scoped, scoped_by_file
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    LOW_BAND,
    SPEECH_BAND,
    BandShape,
    frame_bands_filtered_db,
    rms_db,
)
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.parallel import run_parallel, spare_core_workers
from podcast_mcp.util.process import CalledProcessError, SpawnUnavailableError
from podcast_mcp.util.tracks import dialogue_track_ids, recording_audio_path, track_audio_path

log = logging.getLogger(__name__)

# Matches measure_window_rms_db's default (engines/audio_audit.py) -- used for
# RMS-based join-jump measurement (edits/cut_quality.py).
JUMP_SAMPLE_RATE = 8000
# Matches the existing boundary-snap/breath-detection resolution (edits/inaudible_cuts.py,
# edits/breath_detect.py) -- kept distinct from JUMP_SAMPLE_RATE so results are
# numerically identical to today's per-window ffmpeg reads, not just "close enough".
WAVEFORM_SAMPLE_RATE = PROFILE_SAMPLE_RATE


class _SharedBandStore:
    """Block-level cache for one or more bands over one reader, sharing read + RMS + FFT."""

    def __init__(
        self,
        read: Callable[[float, float], np.ndarray],
        sample_rate: int,
        bands: tuple[BandShape, ...],
        *,
        block_frames: int,
        margin_frames: int,
        total_samples: int | None = None,
    ) -> None:
        self._read = read
        self._rate = sample_rate
        self._bands = bands
        self._frame = max(1, round(sample_rate * LEVEL_FRAME_SEC))
        self._block = block_frames
        self._margin = margin_frames
        self._total_samples = total_samples
        self._blocks: dict[int, tuple[np.ndarray, ...] | None] = {}
        self._lock = threading.Lock()
        self._prefetch_lock = threading.Lock()

    def _make_block(self, index: int) -> tuple[np.ndarray, ...] | None:
        first = index * self._block
        lead = min(first, self._margin)
        start = (first - lead) * LEVEL_FRAME_SEC
        duration = (self._block + lead + self._margin) * LEVEL_FRAME_SEC
        try:
            samples = self._read(start, duration)
        except (OSError, ValueError, CalledProcessError):
            return None
        if not np.all(np.isfinite(samples)):
            return None
        if not samples.size:
            empty = np.empty(0, dtype=np.float32)
            return tuple(empty for _ in self._bands)
        band_levels = frame_bands_filtered_db(
            samples, self._rate, self._frame, self._bands, floor_db=DIGITAL_SILENCE_DB
        )
        return tuple(levels[lead : lead + self._block].astype(np.float32) for levels in band_levels)

    def get_band_block(self, index: int, band_index: int) -> np.ndarray | None:
        if index not in self._blocks:
            with self._lock:
                if index not in self._blocks:
                    self._blocks[index] = self._make_block(index)
        block = self._blocks[index]
        return None if block is None else block[band_index]

    def prefetch_all(self) -> None:
        if self._total_samples is None:
            return
        total_frames = self._total_samples // self._frame
        n_blocks = (total_frames + self._block - 1) // self._block
        if n_blocks <= 1:
            return
        with self._prefetch_lock:
            with self._lock:
                missing = [idx for idx in range(n_blocks) if idx not in self._blocks]
            if len(missing) <= 1:
                return
            computed = run_parallel(missing, self._make_block)
            with self._lock:
                for idx, block in zip(missing, computed, strict=True):
                    self._blocks.setdefault(idx, block)


class BandLevels:
    """A recording's 10 ms levels through one :class:`~podcast_mcp.util.dsp.BandShape`, filtered once.

    Pause trims read the levels of every dialogue recording, and the filter is an FFT over
    the audio, so reading each window afresh costs more than the decision it feeds. The
    levels are made a block of ``_BLOCK_SEC`` at a time, from audio read with
    ``_MARGIN_SEC`` either side so the filter's ringing at a block's edge is trimmed away,
    and kept. ``read(start, duration)`` returns the recording's mono samples at
    ``sample_rate``. Blocks are made under a lock, so concurrent candidates share them.
    """

    _BLOCK_SEC = 30.0
    _MARGIN_SEC = 1.0

    def __init__(
        self,
        read: Callable[[float, float], np.ndarray],
        sample_rate: int,
        band: BandShape = SPEECH_BAND,
        *,
        _store: _SharedBandStore | None = None,
        _band_index: int = 0,
    ) -> None:
        self.band = band
        self._block = round(self._BLOCK_SEC / LEVEL_FRAME_SEC)
        margin = round(self._MARGIN_SEC / LEVEL_FRAME_SEC)
        if _store is None:
            self._store = _SharedBandStore(
                read,
                sample_rate,
                (band,),
                block_frames=self._block,
                margin_frames=margin,
            )
            self._band_index = 0
        else:
            self._store = _store
            self._band_index = _band_index

    def _get(self, index: int) -> np.ndarray | None:
        return self._store.get_band_block(index, self._band_index)

    def all_levels(self) -> np.ndarray | None:
        """The levels of every frame of the recording, to where its audio ends.

        The length comes from the audio itself, never from a duration the media record
        may lack or get wrong. ``None`` when a block cannot be read or the recording is
        empty.
        """
        self._store.prefetch_all()
        parts: list[np.ndarray] = []
        index = 0
        while True:
            block = self._get(index)
            if block is None:
                return None
            parts.append(block)
            if block.size < self._block:
                break
            index += 1
        levels = np.concatenate(parts).astype(np.float64)
        return levels if levels.size else None


@dataclass(frozen=True)
class TrackAudioCache:
    """One dialogue track's raw source audio, decoded once at each resolution
    tighten/cut-quality analysis actually needs, instead of spawning a fresh
    ffmpeg subprocess (~70ms) per tiny window read. See docs/pipeline.md#performance.

    Two separate decodes (not one shared rate) so behavior stays numerically
    identical to the uncached path: jump/RMS measurement and waveform-boundary
    scoring historically ran at different sample rates.
    """

    jump: TrackRmsCache  # JUMP_SAMPLE_RATE -- feeds measure_join_jump_db
    waveform: TrackRmsCache  # WAVEFORM_SAMPLE_RATE -- feeds boundary snap + breath detection
    sibilant_words: tuple[tuple[str, float, float], ...] = ()

    def window(self, t_start: float, t_end: float) -> np.ndarray:
        """Raw samples at WAVEFORM_SAMPLE_RATE for [t_start, t_end)."""
        return self.waveform.window(t_start, t_end)

    @cached_property
    def _shared_bands(self) -> _SharedBandStore:
        total_samples = (
            int(self.waveform.samples.size) if self.waveform.timeline_offset_sec == 0.0 else None
        )
        return _SharedBandStore(
            lambda start, duration: self.window(start, start + duration),
            int(self.waveform.sample_rate),
            (SPEECH_BAND, LOW_BAND),
            block_frames=round(BandLevels._BLOCK_SEC / LEVEL_FRAME_SEC),
            margin_frames=round(BandLevels._MARGIN_SEC / LEVEL_FRAME_SEC),
            total_samples=total_samples,
        )

    def _band_levels(self, band: BandShape, band_index: int) -> BandLevels:
        return BandLevels(
            lambda start, duration: self.window(start, start + duration),
            int(self.waveform.sample_rate),
            band,
            _store=self._shared_bands,
            _band_index=band_index,
        )

    @cached_property
    def band_levels(self) -> BandLevels:
        """The track's speech-band levels, filtered once and shared by every candidate."""
        return self._band_levels(SPEECH_BAND, 0)

    @cached_property
    def low_band_levels(self) -> BandLevels:
        """The track's low-band levels (80 to 160 Hz), filtered once and shared likewise."""
        return self._band_levels(LOW_BAND, 1)

    @property
    def profile(self) -> LevelProfile:
        """The track's :class:`~podcast_mcp.engines.level_profile.LevelProfile`."""
        return self.waveform.profile

    @cached_property
    def sibilant_profile(self) -> SibilantProfile:
        """Track-calibrated sibilant vs breath spectral thresholds."""
        return calibrate_sibilant_profile(
            self.waveform.samples,
            int(self.waveform.sample_rate),
            self.sibilant_words,
        )

    @cached_property
    def _join_baseline_store(
        self,
    ) -> tuple[threading.Lock, dict[object, float | None]]:
        return threading.Lock(), {}

    def cached_join_baseline(
        self,
        key: object,
        compute: Callable[[], float | None],
    ) -> float | None:
        """Compute and cache a track-local join continuity baseline once per config key."""
        lock, store = self._join_baseline_store
        if key in store:
            return store[key]
        with lock:
            if key not in store:
                store[key] = compute()
            return store[key]


def _track_gate_fill_path(project: EpisodeProject, track_id: str) -> Path | None:
    track = project.track_by_id(track_id)
    if track is None:
        return None
    return current_gate_fill_path(project, track)


def source_gate_fill_path(
    project: EpisodeProject, track_id: str, source_id: str | None = None
) -> Path | None:
    """Active gate-fill path when ``source_id`` selects ``track_id``'s primary recording."""
    if source_id is not None and source_id not in project.equivalent_source_ids(track_id, None):
        return None
    return _track_gate_fill_path(project, track_id)


def gate_fill_path_for_recording(
    project: EpisodeProject,
    recording: Path,
    track_id: str | None = None,
) -> Path | None:
    """Active gate-fill path for ``recording`` when it is a track's primary recording."""
    if track_id is not None:
        track = project.track_by_id(track_id)
        if track is None or track.media is None or track.gate_fill is None:
            return None
        try:
            if same_recording(recording, track_audio_path(project, track.id)):
                return current_gate_fill_path(project, track)
        except (OSError, ValueError):
            return None
        return None
    for track in project.tracks:
        if track.media is None or track.gate_fill is None:
            continue
        try:
            if same_recording(recording, track_audio_path(project, track.id)):
                fill = current_gate_fill_path(project, track)
                if fill is not None:
                    return fill
        except (OSError, ValueError):
            continue
    return None


def primary_gate_fill_cache(
    project: EpisodeProject, track_id: str, path: Path
) -> TrackAudioCache | None:
    """Composited :class:`TrackAudioCache` when ``track_id`` has an active gate fill."""
    fill_path = _track_gate_fill_path(project, track_id)
    return None if fill_path is None else recording_audio_cache(path, fill_path=fill_path)


def is_primary_source(project: EpisodeProject, track_id: str, source_id: str | None) -> bool:
    """True when ``source_id`` refers to ``track_id``'s primary recording (or an alias)."""
    return source_id is None or source_id in project.equivalent_source_ids(track_id, None)


def select_source_audio_cache(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    src: Path,
    audio_cache: TrackAudioCache | None = None,
) -> TrackAudioCache | None:
    """Audio cache for ``source_id``, compositing active primary gate fill when uncached."""
    if not is_primary_source(project, track_id, source_id):
        return None
    return (
        audio_cache if audio_cache is not None else primary_gate_fill_cache(project, track_id, src)
    )


def load_hires_splice_pair(
    path: Path,
    points: tuple[float, float],
    *,
    side_sec: float,
    sample_rate: int,
    fill_path: Path | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Load the left and right high-rate splice windows around ``points``, compositing ``fill_path``."""
    left = load_composited_window(
        path,
        fill_path,
        start_sec=max(0.0, points[0] - side_sec),
        duration_sec=side_sec,
        sample_rate=sample_rate,
    )
    right = load_composited_window(
        path,
        fill_path,
        start_sec=max(0.0, points[1]),
        duration_sec=side_sec,
        sample_rate=sample_rate,
    )
    return left, right


def composited_window_rms_db(
    path: Path,
    fill_path: Path,
    start_sec: float,
    end_sec: float,
    *,
    sample_rate: int = JUMP_SAMPLE_RATE,
    floor_db: float = DIGITAL_SILENCE_DB,
) -> float | None:
    """Window RMS in dBFS over ``path`` summed with ``fill_path`` on the source clock."""
    dur = end_sec - start_sec
    if dur <= 0.005:
        return None
    try:
        window = load_composited_window(
            path,
            fill_path,
            start_sec=start_sec,
            duration_sec=dur,
            sample_rate=sample_rate,
            antialias=True,
        )
    except (ValueError, CalledProcessError, SpawnUnavailableError):
        return None
    if window.size == 0:
        return None
    return rms_db(window, floor_db=floor_db)


def track_window_reader(
    project: EpisodeProject,
    track_id: str,
    sample_rate: int,
    audio_cache: TrackAudioCache | None,
    *,
    antialias: bool = False,
    read: Callable[..., np.ndarray] | None = None,
) -> Callable[[float, float], np.ndarray] | None:
    """Return a ``(start, duration)`` reader for ``track_id``, compositing active gate fill."""
    if audio_cache is not None and audio_cache.waveform.sample_rate == sample_rate:
        return lambda start, duration: audio_cache.window(start, start + duration)
    try:
        path = track_audio_path(project, track_id)
    except ValueError:
        return None
    fill_path = _track_gate_fill_path(project, track_id)
    return composited_window_reader(
        path,
        sample_rate,
        fill_path,
        antialias=antialias or (fill_path is not None),
        read=read,
    )


def _gate_fill_cache_key(fill_path: Path | None) -> tuple[str, str, tuple[int, int]] | None:
    if fill_path is None:
        return None
    return ("gate_fill", str(fill_path), file_stamp(fill_path).content)


def composite_rms_cache(
    path: Path,
    fill_path: Path | None,
    *,
    sample_rate: int,
    cancel_check: Callable[[], bool] | None = None,
) -> TrackRmsCache:
    """Decode ``path`` at ``sample_rate``, summing ``fill_path`` on the source clock when set."""
    raw = (
        TrackRmsCache.from_recording(path, sample_rate=sample_rate)
        if cancel_check is None
        else TrackRmsCache.from_recording(path, sample_rate=sample_rate, cancel_check=cancel_check)
    )
    if fill_path is None:
        return raw
    fill = (
        TrackRmsCache.from_recording(fill_path, sample_rate=sample_rate)
        if cancel_check is None
        else TrackRmsCache.from_recording(
            fill_path, sample_rate=sample_rate, cancel_check=cancel_check
        )
    )
    composited = np.array(raw.samples, copy=True)
    n = min(composited.size, fill.samples.size)
    if n:
        composited[:n] += fill.samples[:n]
    composited.flags.writeable = False
    profile = track_profile(composited, sample_rate)
    return TrackRmsCache(samples=composited, sample_rate=sample_rate, recording_profile=profile)


def load_composited_window(
    path: Path,
    fill_path: Path | None,
    *,
    start_sec: float,
    duration_sec: float,
    sample_rate: int,
    antialias: bool = False,
    read: Callable[..., np.ndarray] | None = None,
) -> np.ndarray:
    """Read a mono window from ``path`` and sum the aligned ``fill_path`` window when present."""
    if read is None:
        from podcast_mcp.engines.align import load_mono_window

        read = load_mono_window

    raw = read(
        path,
        start_sec=start_sec,
        duration_sec=duration_sec,
        sample_rate=sample_rate,
        antialias=antialias,
    )
    if fill_path is None or not raw.size:
        return raw
    fill = read(
        fill_path,
        start_sec=start_sec,
        duration_sec=duration_sec,
        sample_rate=sample_rate,
        antialias=antialias,
    )
    if not fill.size:
        return raw
    out = np.array(raw, copy=True)
    n = min(out.size, fill.size)
    out[:n] += fill[:n]
    return out


def composited_window_reader(
    path: Path,
    sample_rate: int,
    fill_path: Path | None = None,
    *,
    antialias: bool = True,
    read: Callable[..., np.ndarray] | None = None,
) -> Callable[[float, float], np.ndarray]:
    """Return a ``(start, duration)`` mono reader that composites ``fill_path`` when set."""
    return lambda start, duration: load_composited_window(
        path,
        fill_path,
        start_sec=start,
        duration_sec=duration,
        sample_rate=sample_rate,
        antialias=antialias,
        read=read,
    )


def primary_track_recording(
    project: EpisodeProject,
    track_id: str,
) -> tuple[Path, Path | None]:
    """Resolve a track's baseline ``(path, fill_path)`` from its media or first sourced clip."""
    track = project.track_by_id(track_id)
    source_id: str | None = None
    if track is not None and track.media is None:
        sourced = sorted(
            (c for c in project.clips if c.track_id == track_id and c.source_id is not None),
            key=lambda c: c.timeline_start,
        )
        if sourced:
            source_id = sourced[0].source_id
            path = recording_audio_path(project, track_id, source_id, from_project=True)
            return path, source_gate_fill_path(project, track_id, source_id)
    return track_audio_path(project, track_id), _track_gate_fill_path(project, track_id)


def track_level_profile(
    project: EpisodeProject,
    track_id: str,
    audio_cache: TrackAudioCache | None = None,
    *,
    sample_rate: int = WAVEFORM_SAMPLE_RATE,
    record: bool = False,
    cancel_check: Callable[[], bool] | None = None,
) -> LevelProfile:
    """The track's profile: ``audio_cache``'s, else its recording's, measured once per file.

    ``sample_rate`` is the rate of the levels it is compared with (a floor is read at the
    rate of the frames it is compared with): ``JUMP_SAMPLE_RATE`` for window RMS reads.
    Callers with no decode of the track (a cut re-optimized at approval, a natural-language
    edit) read the same levels the proposals did. ``record=True`` also records the measurement
    under the project's ``artifacts`` for a later process; planning paths never write (the
    pipeline does, via :func:`record_track_level_profiles`).
    """
    if audio_cache is not None:
        return audio_cache.jump.profile if sample_rate == JUMP_SAMPLE_RATE else audio_cache.profile
    path, fill_path = primary_track_recording(project, track_id)
    if fill_path is not None:
        return scoped_by_file(
            "track_level_profile",
            path,
            (sample_rate, _gate_fill_cache_key(fill_path)),
            lambda: (
                composite_rms_cache(
                    path, fill_path, sample_rate=sample_rate, cancel_check=cancel_check
                ).profile
            ),
        )
    return file_level_profile(
        path,
        sample_rate=sample_rate,
        decode=lambda: (
            TrackRmsCache.from_recording(path, sample_rate=sample_rate).samples
            if cancel_check is None
            else TrackRmsCache.from_recording(
                path, sample_rate=sample_rate, cancel_check=cancel_check
            ).samples
        ),
        record_dir=project.artifacts_dir() / "level_profiles",
        write_record=record,
    )


_ORIG_TRACK_LEVEL_PROFILE = track_level_profile


def record_track_level_profiles(project: EpisodeProject) -> None:
    """Record dialogue tracks' profiles at edit sample rates in one pass per raw track."""
    rates = (WAVEFORM_SAMPLE_RATE, JUMP_SAMPLE_RATE)
    track_ids = [
        tid
        for tid in dialogue_track_ids(project)
        if (t := project.track_by_id(tid)) is not None and t.media is not None
    ]
    if not track_ids:
        return
    patched = track_level_profile is not _ORIG_TRACK_LEVEL_PROFILE
    record_dir = project.artifacts_dir() / "level_profiles"
    seen: set[Path] = set()
    work: list[tuple[Callable[[], object], object]] = []
    for tid in track_ids:
        try:
            path, fill = (None, None) if patched else primary_track_recording(project, tid)
        except Exception:
            log.debug("level profile not recorded for %s", tid, exc_info=True)
            continue
        if patched or fill is not None:
            work.extend(
                (partial(track_level_profile, project, tid, sample_rate=r, record=True), tid)
                for r in rates
            )
        elif path is not None and path not in seen:
            seen.add(path)
            fn = partial(file_level_profiles, path, rates, record_dir=record_dir, write_record=True)
            work.append((fn, path))

    def _run(item: tuple[Callable[[], object], object]) -> None:
        try:
            item[0]()
        except Exception:
            log.debug("level profile not recorded for %s", item[1], exc_info=True)

    if work:
        run_parallel(work, _run, max_workers=spare_core_workers(4, item_count=len(work)))


def decode_track(
    path: Path,
    *,
    max_workers: int | None = None,
    fill_path: Path | None = None,
) -> TrackAudioCache:
    """Both rates of a recording (composited with ``fill_path`` when set), decoded once per process."""
    jump, waveform = run_parallel(
        [JUMP_SAMPLE_RATE, WAVEFORM_SAMPLE_RATE],
        lambda rate: composite_rms_cache(path, fill_path, sample_rate=rate),
        max_workers=max_workers,
    )
    return TrackAudioCache(jump=jump, waveform=waveform)


def source_audio_cache(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> TrackAudioCache:
    from podcast_mcp.util.tracks import recording_audio_path

    path = recording_audio_path(project, track_id, source_id)
    fill_path = source_gate_fill_path(project, track_id, source_id)
    return recording_audio_cache(path, fill_path=fill_path)


def recording_audio_cache(path: Path, *, fill_path: Path | None = None) -> TrackAudioCache:
    loader = (
        partial(decode_track, path)
        if fill_path is None
        else partial(decode_track, path, fill_path=fill_path)
    )
    return scoped_by_file(
        "track_audio_cache",
        path,
        _gate_fill_cache_key(fill_path),
        loader,
    )


def _track_recordings(
    project: EpisodeProject, track_ids: Iterable[str]
) -> dict[str, tuple[Path, Path | None]]:
    found: dict[str, tuple[Path, Path | None]] = {}
    for tid in dict.fromkeys(track_ids):
        try:
            path = track_audio_path(project, tid)
            is_file = path.is_file()
        except Exception as exc:
            log.debug("audio cache skipped for track %s: %s", tid, exc)
            continue
        if not is_file:
            log.debug("audio cache skipped for track %s: %s not found", tid, path)
            continue
        found[tid] = (path, _track_gate_fill_path(project, tid))
    return found


def source_jump_caches(
    project: EpisodeProject, track_ids: Iterable[str]
) -> dict[str, TrackRmsCache]:
    """Each track's ``jump`` cache alone, for a reader that needs no ``waveform`` decode.

    The same audio as ``build_track_audio_caches(...)[track_id].jump``, gate fill included;
    a track that cannot be found or decoded is left out, as there.
    """
    recordings = _track_recordings(project, track_ids)

    def load(pair: tuple[Path, Path | None]) -> TrackRmsCache | None:
        path, fill_path = pair
        try:
            return scoped_by_file(
                "track_jump_cache",
                path,
                _gate_fill_cache_key(fill_path),
                partial(composite_rms_cache, path, fill_path, sample_rate=JUMP_SAMPLE_RATE),
            )
        except Exception:
            log.debug("audio cache decode failed for %s", path, exc_info=True)
            return None

    pairs = list(dict.fromkeys(recordings.values()))
    loaded = dict(zip(pairs, run_parallel(pairs, load), strict=True))
    return {tid: cache for tid, key in recordings.items() if (cache := loaded[key]) is not None}


def _sibilant_words(project: EpisodeProject, track_id: str) -> tuple[tuple[str, float, float], ...]:
    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words:
        return ()
    words_list = tr.words
    return scoped(
        (
            "sibilant_words",
            track_id,
            id(words_list),
            len(words_list),
            tr.vocabulary_revision,
        ),
        lambda: (
            words_list,
            tuple(
                (w.text, float(w.start), float(w.end))
                for w in words_list
                if not w.suppressed and not w.suspect_hallucination
            ),
        ),
    )[1]


def build_track_audio_caches(
    project: EpisodeProject,
    track_ids: Iterable[str],
    *,
    max_workers: int | None = None,
) -> dict[str, TrackAudioCache]:
    """Decode each track's raw source audio once, for reuse across many
    per-candidate window reads. Build this once up front (e.g. before a
    parallel gather phase) and share it read-only across candidates/threads --
    numpy arrays are safe for concurrent reads with no locking needed.

    Tracks whose media can't be resolved OR whose audio fails to decode (missing
    file, unreadable format, ffmpeg not on PATH, etc.) are silently skipped --
    callers that look up a missing track_id in the returned dict get None and
    fall back to the uncached (subprocess-per-call) path, exactly as if no cache
    were built. This mirrors the existing fault-tolerance of the per-window
    functions (measure_join_jump_db, _snap_boundary_to_waveform) it replaces,
    so a fixture/test with a nonexistent media path degrades gracefully instead
    of raising during cache construction.
    """
    recordings = _track_recordings(project, track_ids)
    if not recordings:
        return {}

    def _decode_or_none(pair: tuple[Path, Path | None]) -> TrackAudioCache | None:
        path, fill_path = pair
        try:
            loader = (
                partial(decode_track, path, max_workers=max_workers)
                if fill_path is None
                else partial(decode_track, path, max_workers=max_workers, fill_path=fill_path)
            )
            return scoped_by_file(
                "track_audio_cache",
                path,
                _gate_fill_cache_key(fill_path),
                loader,
            )
        except Exception:
            log.debug("audio cache decode failed for %s", path, exc_info=True)
            return None

    pairs = list(dict.fromkeys(recordings.values()))
    decoded = dict(
        zip(pairs, run_parallel(pairs, _decode_or_none, max_workers=max_workers), strict=True)
    )
    caches: dict[str, TrackAudioCache] = {}
    for tid, key in recordings.items():
        cache = decoded[key]
        if cache is not None:
            words = _sibilant_words(project, tid)
            caches[tid] = (
                TrackAudioCache(jump=cache.jump, waveform=cache.waveform, sibilant_words=words)
                if words
                else cache
            )
    return caches

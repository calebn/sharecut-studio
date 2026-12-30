"""Acoustic signal auditing, RMS caches, timeline level probes, and cleanup facade."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Collection, Hashable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import audibility_reuse
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.audio_audit_audibility import (
    _FLAGGED_STATUSES,
    _MIN_WORD_RMS_DUR_SEC,
    _SHORT_WORD_AUDIBILITY_MAX_SEC,
    _SHORT_WORD_FRAME_SEC,
    _classify_word_audibility,
    _inaudibility_floors,
    _measure_word_audibility,
    _speech_voice_offsets,
    _track_has_gate,
    _track_levels,
    _voice_floors,
    _voice_offsets,
    compute_word_audibility_map,
    list_bleed_words,
    list_flagged_words,
    list_low_audibility_words,
)
from podcast_mcp.engines.audio_audit_cleanup import (
    _noise_gate_overreach,
    _summarize_report,
    analyze_cleanup,
    analyze_gate_overreach,
    fade_ms_for_level_jump,
    recommend_boundary_fades,
)
from podcast_mcp.engines.health_diagnostics import mains_hum_stream
from podcast_mcp.engines.level_profile import (
    LevelProfile,
    file_level_profile,
    recorded_file_profile,
)
from podcast_mcp.engines.main_play import source_span_timeline_bounds
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.pcm_cache import (
    RMS_SAMPLE_RATE,
    TrackRmsCache,
    TrackRmsCacheSet,
    recording_samples,
)
from podcast_mcp.engines.session_timeline import SessionTimeline, TimelineClipSpan
from podcast_mcp.engines.sparse_voice_offsets import (
    elevate_sparse_voice_offsets as _elevate_sparse_voice_offsets,
)
from podcast_mcp.engines.timemap import lane_to_source
from podcast_mcp.engines.ungated_audio import held_mono_full, mono_chunks, raw_tracks_on_timeline
from podcast_mcp.engines.windowed_raw_rms import windowed_raw_track_cache, windowed_wav_cache
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    SPEECH_BAND,
    band_filter,
    frame_rms_db,
    rms_db,
)
from podcast_mcp.util.hardware import cpu_budget
from podcast_mcp.util.parallel import run_parallel, spare_core_workers
from podcast_mcp.util.pcm_stream import NoAudioDecodedError
from podcast_mcp.util.process import CalledProcessError, SpawnUnavailableError
from podcast_mcp.util.tracks import dialogue_track_ids, existing_stem_path, track_audio_path
from podcast_mcp.util.workspace_paths import raise_if_released

_LOG = logging.getLogger(__name__)

if TYPE_CHECKING:
    from podcast_mcp.engines.track_evidence import WindowPlan
    from podcast_mcp.engines.windowed_rms import TimelineWindow, WindowedTrackRmsCache

__all__ = [
    "CLIPPING_MIN_PEAK_DB",
    "CLIPPING_PEAK_LEVEL_DB",
    "analyze_cleanup",
    "analyze_gate_overreach",
    "audio_identity",
    "build_reconciliation_caches",
    "build_track_rms_caches",
    "clipping_indicated",
    "compute_word_audibility_map",
    "detect_mains_hum",
    "fade_ms_for_level_jump",
    "file_level_profile",
    "has_active_chain",
    "list_bleed_words",
    "list_flagged_words",
    "list_low_audibility_words",
    "measure_timeline_rms_db",
    "measure_window_rms_db",
    "recommend_boundary_fades",
    "timeline_frame_levels_db",
    "timeline_window_samples",
]

# Silence vulture on legacy private re-exports kept for callers/tests.
_REEXPORTS = (
    _FLAGGED_STATUSES,
    _MIN_WORD_RMS_DUR_SEC,
    _SHORT_WORD_AUDIBILITY_MAX_SEC,
    _SHORT_WORD_FRAME_SEC,
    _classify_word_audibility,
    _inaudibility_floors,
    _measure_word_audibility,
    _noise_gate_overreach,
    _speech_voice_offsets,
    _summarize_report,
    _track_has_gate,
    _track_levels,
    _voice_floors,
    _voice_offsets,
    _elevate_sparse_voice_offsets,
    lane_to_source,
)

# Peak at/above this dBFS, or a positive flat_factor, counts as clipping.
# ``peak_count`` is occasions at the file's own peak, not digital max — do not
# treat a positive count as clipping by itself.
CLIPPING_PEAK_LEVEL_DB = -0.3
# Below this peak nothing can be clipped: flat_factor also counts repeated sample
# values in dithered near-silence (a gated Zoom track peaked at -68.7 dBFS with
# flat_factor 6.0, #775), so the flat-factor test needs a level floor.
CLIPPING_MIN_PEAK_DB = -20.0


def clipping_indicated(astats: dict[str, Any] | None) -> bool:
    """True when astats show pinned crests or near-full-scale peaks.

    A missing ``peak_level_db`` is treated as loud enough, so an astats row that
    only carries ``flat_factor`` still counts.
    """
    if not astats:
        return False
    peak = astats.get("peak_level_db")
    if isinstance(peak, (int, float)):
        if peak >= CLIPPING_PEAK_LEVEL_DB:
            return True
        if peak < CLIPPING_MIN_PEAK_DB:
            return False
    flat = astats.get("flat_factor")
    return isinstance(flat, (int, float)) and flat > 0


def detect_mains_hum(
    path: Path,
    *,
    sample_rate: int = 8000,
    hum_freqs: tuple[float, ...] = (50.0, 60.0),
    harmonics: int = 4,
    bandwidth_hz: float = 2.0,
    threshold_ratio: float = 0.05,
) -> dict[str, Any]:
    """Flag mains hum (50/60Hz + harmonics) via quiet-frame Welch PSD tonal prominence."""
    return mains_hum_stream(
        lambda: mono_chunks(path, sample_rate=sample_rate),
        sample_rate=sample_rate,
        hum_freqs=hum_freqs,
        harmonics=harmonics,
        bandwidth_hz=bandwidth_hz,
        threshold_ratio=threshold_ratio,
    )


def audio_identity(
    project: EpisodeProject, *, unprocessed: bool, defaults: EffectiveConfig
) -> Hashable | None:
    """What decoded dialogue audio of a cache set was read from, or ``None`` if unshareable.

    ``None`` outside a run scope and for a project with a transcript-gated dialogue track,
    whose evidence is rendered from the suppressed words and not named by the audio state.
    ``unprocessed`` only changes the audio of a track with an active effects chain, so
    without one the two build modes share an identity.
    """
    if not audibility_reuse.scope_active():
        return None
    from podcast_mcp.engines.reconciliation_state import audio_state_fingerprint
    from podcast_mcp.util.project_state import file_revision

    track_ids = sorted(dialogue_track_ids(project))
    stems = []
    for tid in track_ids:
        stem = _fresh_stem_path(project, tid, defaults=defaults)
        stems.append((tid, file_revision(stem) if stem is not None else None))
    chained = unprocessed and any(has_active_chain(project, tid) for tid in track_ids)
    return (chained, audio_state_fingerprint(project, defaults=defaults), tuple(stems))


def build_reconciliation_caches(
    project: EpisodeProject, *, private_copy: bool = False, defaults: EffectiveConfig
) -> TrackRmsCacheSet:
    """The decodes reconcile and tighten read to tell whose voice a stretch of audio is.

    ``private_copy`` says ``project`` is a copy only the caller holds (``snapshot_project``),
    so the build takes no project lock: a pool worker inside a mutation, whose thread
    does not own the lock, can run it, for a chained track (#2214).
    """
    return build_track_rms_caches(
        project,
        private_copy=private_copy,
        unprocessed=True,
        defaults=defaults,
    )


def _stem_rms_cache(
    tid: str,
    proc: Path,
    *,
    window: TimelineWindow | None,
    unprocessed: bool,
    reuse_published: bool,
    record_dir: Path | None,
) -> TrackRmsCache:
    if (
        window is not None
        and unprocessed
        and tid in window.profiles
        and (
            wcache := windowed_wav_cache(
                proc, window.start_sec, window.end_sec, window.profiles[tid]
            )
        )
        is not None
    ):
        return wcache
    return TrackRmsCache.from_timeline_stem(
        proc, reuse_published=reuse_published, record_dir=record_dir
    )


def _track_raw_paths(
    project: EpisodeProject, timeline: SessionTimeline, tid: str
) -> tuple[Sequence[TimelineClipSpan], list[Path]] | None:
    from podcast_mcp.engines.clip_sources import resolve_clip_audio_path

    track = project.track_by_id(tid)
    if track is None:
        return None
    try:
        spans = timeline.lane_clip_spans(tid)
        paths = (
            [resolve_clip_audio_path(project, track, span.clip) for span in spans]
            if spans
            else [track_audio_path(project, tid).resolve()]
        )
    except (OSError, ValueError) as exc:
        raise_if_released(exc)
        return None
    return spans, paths


def _prefetch_raw_profiles(paths: Sequence[Path], record_dir: Path) -> None:
    if not paths:
        return
    workers = spare_core_workers(4, item_count=len(paths))
    run_parallel(
        list(paths),
        lambda path: recorded_file_profile(path, RMS_SAMPLE_RATE, record_dir=record_dir, hold=True),
        max_workers=workers,
    )


def _untouched_raw_recording_profile(
    tid: str,
    spans: Sequence[TimelineClipSpan],
    paths: list[Path],
    sample_count: int,
    *,
    source_lengths: dict[Path, int],
    ignored_words: IgnoredWordRegions,
    record_dir: Path,
) -> LevelProfile | None:
    if not paths:
        return None
    path = paths[0]
    if any(p != path for p in paths[1:]):
        return None
    expected_len = source_lengths.get(path)
    if expected_len is None:
        held = held_mono_full(path, sample_rate=RMS_SAMPLE_RATE)
        expected_len = held.shape[0] if held is not None else None
    if expected_len is None or sample_count != expected_len:
        return None
    if not spans:
        source_id = None
    else:
        ordered = sorted(spans, key=lambda span: float(span.timeline_start))
        source_id = ordered[0].clip.source_id
        prev_end = 0.0
        for span in ordered:
            clip = span.clip
            if (
                clip.source_id != source_id
                or clip.time_scale != 1.0
                or clip.fade_in_ms != 0
                or clip.fade_out_ms != 0
                or clip.mute_regions
                or float(span.timeline_start) != float(span.source_start)
                or float(span.timeline_end) != float(span.source_end)
                or abs(float(span.source_start) - prev_end) > 1e-6
            ):
                return None
            prev_end = float(span.source_end)
        if round(prev_end * RMS_SAMPLE_RATE) != sample_count:
            return None
    if ignored_words.raw_for_source(tid, source_id):
        return None
    return recorded_file_profile(path, RMS_SAMPLE_RATE, record_dir=record_dir)


def build_track_rms_caches(
    project: EpisodeProject,
    *,
    track_ids: Collection[str] | None = None,
    private_copy: bool = False,
    unprocessed: bool = False,
    window: TimelineWindow | None = None,
    share_recording_reads: bool = False,
    defaults: EffectiveConfig,
) -> TrackRmsCacheSet:
    """One decoded cache per dialogue track, from its fresh stem, else its raw clips.

    ``unprocessed`` reads a track that has an effects chain from its clips with the chain
    left out, never from the stem: a compressor's threshold is an absolute dBFS level, so
    the processed audio does not move with the recording's gain (#1495).

    With ``window`` (and ``unprocessed``), such a track whose tree the evaluator takes is
    built over that stretch only, as a ``WindowedTrackRmsCache`` that reports the profile
    ``window`` names for it (#2357). A track the window cannot serve is built whole.

    ``share_recording_reads`` reads the raw tracks' recordings with :func:`recording_samples`.
    """
    from podcast_mcp.engines import track_evidence

    identity = None
    if track_ids is None and window is None:
        with contextlib.suppress(OSError, CalledProcessError, ValueError):
            identity = audio_identity(project, unprocessed=unprocessed, defaults=defaults)
    degraded = False
    caches: dict[str, TrackRmsCache] = {}
    sources: dict[Path, np.ndarray] = {}
    raw_tracks: dict[str, tuple[Sequence[TimelineClipSpan], list[Path]]] = {}
    timeline = SessionTimeline(project)
    wanted = list(dict.fromkeys(dialogue_track_ids(project) if track_ids is None else track_ids))
    chained = [tid for tid in wanted if unprocessed and has_active_chain(project, tid)]
    windowed = (
        _windowed_caches(project, chained, window, defaults, private_copy)
        if window is not None
        else {}
    )
    readers = (
        track_evidence.rms_readers(
            project,
            [tid for tid in chained if tid not in windowed],
            defaults,
            private=private_copy,
        )
        if unprocessed
        else {}
    )
    record_dir = project.artifacts_dir() / "level_profiles"
    for tid in wanted:
        track = project.track_by_id(tid)
        if tid in windowed:
            caches[tid] = windowed[tid]
            continue
        if tid in readers and track is not None:
            try:
                caches[tid] = readers[tid]()
                continue
            except (OSError, CalledProcessError, NoAudioDecodedError, ValueError) as exc:
                raise_if_released(exc)
                # No unprocessed render: the track's evidence stays as before, processed.
                degraded = True
                _LOG.warning(
                    "reconcile evidence for track %s keeps its effects chain: %s", tid, exc
                )
        if (proc := _fresh_stem_path(project, tid, defaults=defaults)) is not None:
            caches[tid] = _stem_rms_cache(
                tid,
                proc,
                window=window,
                unprocessed=unprocessed and tid not in chained,
                reuse_published=identity is not None and not private_copy and tid not in chained,
                record_dir=record_dir if unprocessed and tid not in chained else None,
            )
            continue
        if (raw := _track_raw_paths(project, timeline, tid)) is None:
            continue
        spans, paths = raw
        if (
            window is not None
            and unprocessed
            and tid in window.profiles
            and (wcache := windowed_raw_track_cache(spans, paths, window, window.profiles[tid]))
            is not None
        ):
            caches[tid] = wcache
            continue
        raw_tracks[tid] = spans, paths

    if share_recording_reads:
        raw_paths = list(dict.fromkeys(p for _, paths in raw_tracks.values() for p in paths))
        if unprocessed:
            _prefetch_raw_profiles(raw_paths, record_dir)
        sources.update(recording_samples(raw_paths))
    source_lengths = {path: arr.shape[0] for path, arr in sources.items()}
    ignored_words = IgnoredWordRegions(project) if unprocessed and raw_tracks else None
    for tid, samples in raw_tracks_on_timeline(raw_tracks, sources=sources):
        profile = (
            _untouched_raw_recording_profile(
                tid,
                *raw_tracks[tid],
                samples.shape[0],
                source_lengths=source_lengths,
                ignored_words=ignored_words,
                record_dir=record_dir,
            )
            if ignored_words is not None
            else None
        )
        caches[tid] = TrackRmsCache(samples=samples, recording_profile=profile)
    if degraded or any(tid not in caches for tid in wanted):
        identity = None
    return TrackRmsCacheSet(caches=caches, audio_identity=identity)


# A track whose window cannot be read is skipped (the whole-track path serves it), so it must not
# fail the rebuild.
_WINDOW_SKIPS = (OSError, CalledProcessError, NoAudioDecodedError, ValueError)


def _windowed_caches(
    project: EpisodeProject,
    track_ids: Collection[str],
    window: TimelineWindow,
    defaults: EffectiveConfig,
    private_copy: bool,
) -> dict[str, TrackRmsCache]:
    """The windowed cache of each track in ``track_ids`` that a window can serve."""
    from podcast_mcp.engines import track_evidence

    # Every track is planned before any is built and verified after all are built, so among
    # non-skip errors a plan error comes first, then build and verify errors in track order.
    planned: list[tuple[str, WindowPlan]] = []
    for tid in track_ids:
        if tid not in window.profiles:
            continue
        try:
            plan = track_evidence.plan_window(project, tid, defaults, private=private_copy)
        except _WINDOW_SKIPS as exc:
            _LOG.info("no window for track %s: %s", tid, exc)
            continue
        if plan is not None:
            planned.append((tid, plan))

    # build() returns its exception as a value: a skipped track must not fail the rebuild, and a
    # non-skip error is re-raised below in track order, not completion order.
    def build(item: tuple[str, WindowPlan]) -> WindowedTrackRmsCache | Exception | None:
        tid, plan = item
        try:
            return track_evidence.build_window(
                plan, window.start_sec, window.end_sec, profile=window.profiles[tid]
            )
        except Exception as exc:
            return exc

    built = run_parallel(planned, build, max_workers=min(len(planned), cpu_budget()))
    found: dict[str, TrackRmsCache] = {}
    for (tid, plan), cache in zip(planned, built, strict=True):
        if isinstance(cache, Exception):
            if not isinstance(cache, _WINDOW_SKIPS):
                raise cache
            # The whole-track path raises or falls back for this track as it always has.
            _LOG.info("no window for track %s: %s", tid, cache)
            continue
        if cache is not None:
            try:
                plan.verify(cache)
            except _WINDOW_SKIPS as exc:
                _LOG.info("no window for track %s: %s", tid, exc)
                continue
            found[tid] = cache
    return found


def has_active_chain(project: EpisodeProject, track_id: str) -> bool:
    """Whether the track has a processing chain with an effect that is not bypassed."""
    return any(
        not fx.bypass
        for chain in project.processing_chains
        if chain.track_id == track_id
        for fx in chain.effects
    )


def _file_window_rms_db(
    path: Path,
    start_sec: float,
    end_sec: float,
    sample_rate: int,
    floor_db: float,
    *,
    speech_only: bool = False,
) -> float | None:
    dur = end_sec - start_sec
    if dur <= 0.005:
        return None
    try:
        window = load_mono_window(
            path, start_sec=start_sec, duration_sec=dur, sample_rate=sample_rate, antialias=True
        )
    except (ValueError, CalledProcessError):
        return None
    except SpawnUnavailableError:
        _LOG.warning("Window level not measured: media tools are unavailable", exc_info=True)
        return None
    if window.size == 0:
        return None
    if speech_only:
        window = band_filter(window, sample_rate, SPEECH_BAND)
    return rms_db(window, floor_db=floor_db)


def measure_window_rms_db(
    path: Path,
    start_sec: float,
    end_sec: float,
    *,
    sample_rate: int = RMS_SAMPLE_RATE,
    cache: TrackRmsCache | None = None,
    floor_db: float = DIGITAL_SILENCE_DB,
) -> float | None:
    if cache is not None:
        return cache.rms_db(start_sec, end_sec, floor_db=floor_db)
    return _file_window_rms_db(path, start_sec, end_sec, sample_rate, floor_db)


def _speech_rms_from_file(
    path: Path,
    start_sec: float,
    end_sec: float,
    *,
    sample_rate: int = RMS_SAMPLE_RATE,
    floor_db: float = DIGITAL_SILENCE_DB,
) -> float | None:
    return _file_window_rms_db(path, start_sec, end_sec, sample_rate, floor_db, speech_only=True)


def _processed_track_path(project: EpisodeProject, track_id: str) -> Path | None:
    return existing_stem_path(project, track_id)


def _fresh_stem_path(
    project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig
) -> Path | None:
    """The rendered stem when audio may be read from it: it exists and is fresh.

    A stem is the timeline as it was rendered. After an edit moves the timeline it holds
    other audio at the same seconds, so every read of a stem's audio asks here.
    """
    from podcast_mcp.engines.play_audit import stem_is_fresh

    stem = _processed_track_path(project, track_id)
    return (
        stem if stem is not None and stem_is_fresh(project, track_id, defaults=defaults) else None
    )


def _effective_rms_db(rms: float | None, gain_db: float) -> float | None:
    return None if rms is None else rms + gain_db


def _word_timeline_span(
    st: SessionTimeline,
    track_id: str,
    src_start: float,
    src_end: float,
) -> tuple[float, float] | None:
    """Map a source-clock word span to a timeline window for stem RMS."""
    start, end = source_span_timeline_bounds(st, track_id, src_start, src_end)
    return (start, end) if start is not None and end is not None else None


def timeline_window_samples(
    project: EpisodeProject,
    track_id: str,
    t_start: float,
    t_end: float,
    *,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> tuple[np.ndarray, int] | None:
    """One track's mono samples over timeline ``[t_start, t_end)`` and their rate."""
    cache = caches.get(track_id) if caches else None
    if cache is not None:
        return cache.window(t_start, t_end), cache.sample_rate

    def _read_played() -> tuple[np.ndarray, int] | None:
        try:
            return _played_window(
                project, track_id, t_start, t_end, defaults=defaults
            ), RMS_SAMPLE_RATE
        except Exception:
            _LOG.debug("Played window decode failed for %s", track_id, exc_info=True)
            return None

    stem = _fresh_stem_path(project, track_id, defaults=defaults)
    key: Hashable = (
        (
            "timeline_window_samples",
            id(project),
            track_id,
            str(stem),
            float(t_start),
            float(t_end),
        )
        if stem is not None
        else (
            "timeline_window_samples",
            id(project),
            track_id,
            None,
            round(t_start * RMS_SAMPLE_RATE),
            round((t_end - t_start) * RMS_SAMPLE_RATE),
        )
    )
    return frozen(key, _read_played, keep=project)


def _played_window(
    project: EpisodeProject,
    track_id: str,
    t_start: float,
    t_end: float,
    *,
    defaults: EffectiveConfig,
) -> np.ndarray:
    """What plays on ``track_id`` over timeline ``[t_start, t_end)`` now.

    A rendered stem is the timeline as it was when it was rendered, so it is read only while
    it is fresh. After an edit moves the timeline it holds other audio at these seconds, and
    the lane's own recordings are read through its clips instead (the mapping a pause trim's
    air is read through, ``engines/lane_window.lane_window``).
    """
    from podcast_mcp.engines.lane_window import lane_window

    stem = _fresh_stem_path(project, track_id, defaults=defaults)
    if stem is not None:
        return load_mono_window(
            stem,
            start_sec=t_start,
            duration_sec=t_end - t_start,
            sample_rate=RMS_SAMPLE_RATE,
            antialias=True,
        )
    track = project.track_by_id(track_id)
    if track is None:
        raise KeyError(track_id)
    return lane_window(project, track, t_start, t_end, RMS_SAMPLE_RATE)


def _recorded_gain_db(project: EpisodeProject, track_id: str) -> float:
    # The recording's level, not the mix: volume and mute are listening choices.
    track = project.track_by_id(track_id)
    return track.gain_db if track else 0.0


def _rms_for_track_at_timeline(
    project: EpisodeProject,
    track_id: str,
    t_start: float,
    t_end: float,
    *,
    caches: TrackRmsCacheSet | None = None,
    floor_db: float = DIGITAL_SILENCE_DB,
    recorded_gain: bool = True,
    defaults: EffectiveConfig,
) -> float | None:
    cache = caches.get(track_id) if caches else None
    if cache is not None:
        rms = cache.rms_db(t_start, t_end, floor_db=floor_db)
    elif t_end - t_start <= 0.005:
        return None
    else:
        read = timeline_window_samples(project, track_id, t_start, t_end, defaults=defaults)
        if read is None or read[0].size == 0:
            return None
        rms = rms_db(read[0], floor_db=floor_db)
    return _effective_rms_db(rms, _recorded_gain_db(project, track_id) if recorded_gain else 0.0)


def _speech_rms_for_track_at_timeline(
    project: EpisodeProject,
    track_id: str,
    t_start: float,
    t_end: float,
    *,
    caches: TrackRmsCacheSet | None = None,
    floor_db: float = DIGITAL_SILENCE_DB,
    recorded_gain: bool = True,
    defaults: EffectiveConfig,
) -> float | None:
    cache = caches.get(track_id) if caches else None
    if cache is not None:
        rms = cache.speech_rms_db(t_start, t_end, floor_db=floor_db)
    elif t_end - t_start <= 0.005:
        return None
    else:
        read = timeline_window_samples(project, track_id, t_start, t_end, defaults=defaults)
        if read is None or read[0].size == 0:
            return None
        filtered = band_filter(read[0], read[1], SPEECH_BAND)
        rms = rms_db(filtered, floor_db=floor_db)
    return _effective_rms_db(rms, _recorded_gain_db(project, track_id) if recorded_gain else 0.0)


def timeline_frame_levels_db(
    project: EpisodeProject,
    track_id: str,
    t_start: float,
    t_end: float,
    *,
    frame_sec: float,
    hop_sec: float,
    caches: TrackRmsCacheSet | None = None,
    recorded_gain: bool = True,
    defaults: EffectiveConfig,
) -> np.ndarray | None:
    """Recorded level (dB) of each ``frame_sec`` frame every ``hop_sec`` from ``t_start``.

    Only frames wholly inside timeline ``[t_start, t_end)`` count. ``None`` when the
    track cannot be read there or no frame fits.
    """
    read = timeline_window_samples(
        project, track_id, t_start, t_end, caches=caches, defaults=defaults
    )
    if read is None:
        return None
    samples, rate = read
    levels = frame_rms_db(samples, max(1, round(rate * frame_sec)), max(1, round(rate * hop_sec)))
    if levels.size == 0:
        return None
    return levels + (_recorded_gain_db(project, track_id) if recorded_gain else 0.0)


def measure_timeline_rms_db(
    project: EpisodeProject,
    track_id: str,
    t_start: float,
    t_end: float,
    *,
    caches: TrackRmsCacheSet | None = None,
    floor_db: float = DIGITAL_SILENCE_DB,
    defaults: EffectiveConfig,
) -> float | None:
    """Public RMS (dB) for a timeline window on one dialogue track.

    A digitally silent window reads ``floor_db``. A caller that compares the level with a
    track's own floor passes ``DIGITAL_SILENCE_DB``: the default sits above the voice floor
    of a recording quiet enough to put its speech near -80 dBFS.
    """
    return _rms_for_track_at_timeline(
        project, track_id, t_start, t_end, caches=caches, floor_db=floor_db, defaults=defaults
    )

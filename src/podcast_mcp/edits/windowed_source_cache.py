"""Bounded per-window recording caches for held-source acoustic checks (#4461)."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import numpy as np

from podcast_mcp.edits.audio_cache import (
    JUMP_SAMPLE_RATE,
    WAVEFORM_SAMPLE_RATE,
    TrackAudioCache,
    gate_fill_path_for_recording,
    source_gate_fill_path,
)
from podcast_mcp.edits.audio_cache import (
    track_level_profile as _default_track_level_profile,
)
from podcast_mcp.edits.breath_detect import _LEVEL_CONTEXT_SEC
from podcast_mcp.edits.cut_effects import CutAudioEffect
from podcast_mcp.edits.cut_policy import CutJoin
from podcast_mcp.engines.level_profile import (
    SILENT,
    LevelProfile,
    file_level_profile,
    held_file_profile,
)
from podcast_mcp.engines.pcm_cache import RMS_SAMPLE_RATE, TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.split_lanes import SPLIT_FADE_MS, given_spans
from podcast_mcp.engines.ungated_audio import held_mono_full
from podcast_mcp.engines.windowed_rms import (
    WindowedTrackRmsCache,
    WindowMiss,
    windowed_recording_rms_cache,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.batch_scope import scoped_by_file, scoped_by_file_if_held
from podcast_mcp.util.parallel import (
    long_recording_decode_bytes,
    run_parallel,
    spare_core_workers,
)
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.tracks import track_audio_path

# Covers protect_cut_breaths (_LEVEL_CONTEXT_SEC=5.0) + assess_voiced_edges reach (~0.58 s)
# + frame-grid slack. Any wider read raises WindowMiss and falls back to full decode.
HELD_WINDOW_MARGIN_SEC = _LEVEL_CONTEXT_SEC + 0.75
MIN_WINDOWED_RECORDING_SEC = 60.0
MAX_WINDOWED_RECORDING_FRACTION = 0.5
MAX_WINDOWED_EFFECTS_PER_RECORDING = 8
MAX_MERGED_EFFECT_SPAN_SEC = 60.0
# Peer profiles prefetched at once on the 4-core floor machine; each decodes a whole recording,
# so a machine with more cores and free RAM runs more (#4461).
PROFILE_PREFETCH_FLOOR_WORKERS = 4

_H = TypeVar("_H")


@dataclass(frozen=True)
class HeldSourceOptions:
    """Assessment options for :func:`podcast_mcp.edits.cut_safety.assess_held_source`."""

    source_id: str | None = None
    join: CutJoin = CutJoin.SPLICE
    pause: bool = False
    fade_out_ms: float = 0
    fade_in_ms: float = 0
    retained_envelope: bool = False
    end_in_valley: bool = False


def windowed_recording_audio_cache(
    project: EpisodeProject,
    recording: Path,
    start_sec: float,
    end_sec: float,
    *,
    min_duration_sec: float = MIN_WINDOWED_RECORDING_SEC,
    max_window_fraction: float = MAX_WINDOWED_RECORDING_FRACTION,
    fill_path: Path | None = None,
) -> TrackAudioCache | None:
    """Return a bounded 16 kHz :class:`TrackAudioCache` for ``recording`` over ``[start_sec, end_sec]``.

    Returns ``None`` when ``recording`` has an active gate fill (callers fall back to the
    composited cache), when the full recording is already held in the current batch, when
    ``recording`` is shorter than ``min_duration_sec`` or the window covers at least
    ``max_window_fraction`` of it, or when ``recording`` is not a locally readable PCM WAV.
    """
    resolved_fill = (
        fill_path if fill_path is not None else gate_fill_path_for_recording(project, recording)
    )
    if resolved_fill is not None:
        return None
    if scoped_by_file_if_held("track_audio_cache", recording, None) is not None:
        return None
    if held_mono_full(recording, sample_rate=WAVEFORM_SAMPLE_RATE) is not None:
        return None
    win_lo = max(0.0, float(start_sec) - HELD_WINDOW_MARGIN_SEC)
    win_hi = max(win_lo, float(end_sec) + HELD_WINDOW_MARGIN_SEC)
    record_dir = project.artifacts_dir() / "level_profiles"

    def build() -> TrackAudioCache | None:
        waveform = windowed_recording_rms_cache(
            recording,
            win_lo,
            win_hi,
            sample_rate=WAVEFORM_SAMPLE_RATE,
            profile=lambda: file_level_profile(
                recording, sample_rate=WAVEFORM_SAMPLE_RATE, record_dir=record_dir
            ),
            min_duration_sec=min_duration_sec,
            max_window_fraction=max_window_fraction,
        )
        if waveform is None:
            return None
        jump = WindowedTrackRmsCache(
            np.empty(0, dtype=np.float32),
            first_index=0,
            total_size=max(1, waveform.total_size),
            sample_rate=JUMP_SAMPLE_RATE,
            profile=SILENT,
        )
        return TrackAudioCache(jump=jump, waveform=waveform)

    key = (round(win_lo * 100), round(win_hi * 100), min_duration_sec, max_window_fraction)
    return scoped_by_file("windowed_held_audio_cache", recording, key, build)


def effect_window_bounds(
    effects: Sequence[CutAudioEffect],
    *,
    excluded_ids: frozenset[str],
    join_gate: bool,
) -> dict[Path, tuple[float, float] | None]:
    """Per-recording window bounds eligible for windowed reads in ``complete_effect_acoustics``.

    Maps each eligible recording to ``(lo, hi)`` when nearby effects on that recording can
    share one bounded read, or ``None`` when each effect should read its own window.
    Recordings absent from the dict should use a full decode.
    """
    if join_gate:
        return {}
    spans: dict[Path, list[tuple[float, float]]] = {}
    for effect in effects:
        if effect.contributors - excluded_ids:
            spans.setdefault(effect.recording, []).append((effect.start, effect.end))
    eligible: dict[Path, tuple[float, float] | None] = {}
    for recording, items in spans.items():
        if len(items) > MAX_WINDOWED_EFFECTS_PER_RECORDING:
            continue
        lo = min(start for start, _ in items)
        hi = max(end for _, end in items)
        eligible[recording] = (lo, hi) if hi - lo <= MAX_MERGED_EFFECT_SPAN_SEC else None
    return eligible


def cached_recording(
    project: EpisodeProject,
    recording: Path,
    source_caches: dict[Path, TrackAudioCache],
    loader: Callable[..., TrackAudioCache],
) -> TrackAudioCache:
    """Look up or load ``recording`` into ``source_caches``, compositing active gate fill."""
    cache = source_caches.get(recording)
    if cache is None:
        fill_path = gate_fill_path_for_recording(project, recording)
        cache = source_caches[recording] = (
            loader(recording) if fill_path is None else loader(recording, fill_path=fill_path)
        )
    return cache


def effect_source_cache(
    project: EpisodeProject,
    effect: CutAudioEffect,
    *,
    window_bounds: dict[Path, tuple[float, float] | None],
    source_caches: dict[Path, TrackAudioCache],
    full: Callable[[Path], TrackAudioCache],
) -> TrackAudioCache:
    """Return a bounded window cache when eligible, else the full recording cache."""
    if effect.recording in window_bounds and effect.recording not in source_caches:
        span = window_bounds[effect.recording] or (effect.start, effect.end)
        windowed = windowed_recording_audio_cache(project, effect.recording, *span)
        if windowed is not None:
            return windowed
    return full(effect.recording)


def carried_cache(
    project: EpisodeProject, track_id: str, start: float, end: float, recording: TrackAudioCache
) -> TrackAudioCache:
    """``track_id``'s ``recording`` around source ``[start, end)``, silent where a speaker split
    gave it to another lane: what the lane carries, without rendering the whole lane for it.

    ``recording`` itself for a track that gave nothing away near it.
    """
    lo, hi = start - HELD_WINDOW_MARGIN_SEC, end + HELD_WINDOW_MARGIN_SEC
    half = SPLIT_FADE_MS / 2000.0
    given = [
        span
        for span in given_spans(project, track_id)
        if lo < span[1] + half and span[0] - half < hi
    ]
    if not given:
        return recording

    def carried(whole: TrackRmsCache) -> WindowedTrackRmsCache:
        rate = int(whole.sample_rate)
        first = max(0, math.floor(lo * rate))
        samples = whole.samples[first : max(first, math.ceil(hi * rate))].copy()
        at = (first + np.arange(samples.size)) / rate
        for start, end in given:
            edges = (start - half, start + half, end - half, end + half)
            samples *= np.interp(at, edges, (1.0, 0.0, 0.0, 1.0)).astype(samples.dtype)
        return WindowedTrackRmsCache(
            samples,
            first_index=first,
            total_size=int(whole.samples.size),
            sample_rate=rate,
            profile=whole.profile,
        )

    return TrackAudioCache(carried(recording.jump), carried(recording.waveform))


def assess_effect_with_fallback(
    project: EpisodeProject,
    effect: CutAudioEffect,
    ids: frozenset[str],
    *,
    cache: TrackAudioCache,
    effect_join: CutJoin,
    defaults: dict[str, Any],
    share: dict[tuple[Any, ...], tuple[_H, tuple[object, ...]]] | None,
    fallback_cache: Callable[[Path], TrackAudioCache],
    ends_in_valley: Callable[
        [EpisodeProject, frozenset[str], CutAudioEffect, TrackAudioCache], bool
    ],
    assess: Callable[..., _H],
) -> tuple[_H, TrackAudioCache]:
    """Run held-source assessment on ``cache``, falling back to full decode on :class:`WindowMiss`."""

    def evaluate(active_cache: TrackAudioCache) -> _H:
        valley = ends_in_valley(project, ids, effect, active_cache)
        key = (
            id(project),
            id(defaults),
            id(active_cache),
            effect.track_id,
            effect.source_id,
            effect.start,
            effect.end,
            effect_join,
            effect.retained,
            valley,
        )
        entry = share.get(key) if share is not None else None
        if entry is not None:
            return entry[0]
        held = assess(
            project,
            effect.track_id,
            effect.start,
            effect.end,
            defaults=defaults,
            audio_cache=active_cache,
            options=HeldSourceOptions(
                source_id=effect.source_id,
                join=effect_join,
                pause=effect.retained,
                retained_envelope=effect.retained,
                end_in_valley=valley,
            ),
        )
        if share is not None:
            share[key] = (held, (project, defaults, active_cache))
        return held

    try:
        return evaluate(cache), cache
    except WindowMiss:
        full = fallback_cache(effect.recording)
        return evaluate(full), full


def run_with_windowed_source(
    project: EpisodeProject,
    recording: Path,
    lo: float,
    hi: float,
    *,
    run: Callable[[TrackAudioCache], _H],
    full: Callable[[], TrackAudioCache],
) -> _H:
    """Run ``run`` on a bounded window cache of ``recording``, falling back to ``full()``."""
    windowed = windowed_recording_audio_cache(project, recording, lo, hi)
    if windowed is not None:
        try:
            return run(windowed)
        except WindowMiss:
            pass
    return run(full())


def peer_level_profile(
    project: EpisodeProject,
    track_id: str,
    caches: TrackRmsCacheSet | None,
    *,
    fallback: Callable[..., LevelProfile],
) -> LevelProfile:
    """8 kHz level profile for peer-speech checks without a full-file decode."""
    cache = caches.get(track_id) if caches else None
    if cache is not None:
        return cache.profile
    if (
        fallback is not _default_track_level_profile
        or source_gate_fill_path(project, track_id) is not None
    ):
        return fallback(project, track_id, sample_rate=RMS_SAMPLE_RATE)
    return file_level_profile(
        track_audio_path(project, track_id),
        sample_rate=RMS_SAMPLE_RATE,
        record_dir=project.artifacts_dir() / "level_profiles",
    )


def prefetch_peer_profiles(
    project: EpisodeProject,
    track_ids: Sequence[str],
    caches: TrackRmsCacheSet | None,
    *,
    fallback: Callable[..., LevelProfile],
    max_workers: int | None = None,
) -> None:
    """Compute missing 8 kHz peer profiles in parallel across tracks."""
    if caches is not None or fallback is not _default_track_level_profile:
        return
    if max_workers == 1:
        return
    missing: list[Path] = []
    for tid in dict.fromkeys(track_ids):
        track = project.track_by_id(tid)
        if track is None or track.media is None:
            continue
        if source_gate_fill_path(project, tid) is not None:
            continue
        try:
            path = track_audio_path(project, tid)
            if held_file_profile(path, RMS_SAMPLE_RATE):
                continue
            missing.append(path)
        except (OSError, ValueError):
            continue
    if len(missing) <= 1:
        return
    record_dir = project.artifacts_dir() / "level_profiles"

    def warm(path: Path) -> None:
        try:
            file_level_profile(path, sample_rate=RMS_SAMPLE_RATE, record_dir=record_dir)
        except (OSError, ValueError, SubprocessError):
            return

    run_parallel(missing, warm, max_workers=peer_profile_workers(len(missing), max_workers))


def peer_profile_workers(missing: int, max_workers: int | None = None) -> int:
    """Profiles decoded at once: the caller's count, else the floor's 4 scaled by cores and RAM."""
    if max_workers and max_workers > 1:
        return min(missing, max_workers)
    return spare_core_workers(
        PROFILE_PREFETCH_FLOOR_WORKERS,
        item_count=missing,
        bytes_per_worker=long_recording_decode_bytes(RMS_SAMPLE_RATE),
    )

"""Directed bleed profiles over rendered timeline-clock lane windows (#5604).

Used by ``audition_context(..., fresh=True)`` when dialogue stems are stale or missing
so a single fresh audition call still detects ``echo_risk`` across the rendered lanes.

Voice-level calibration uses each track's whole-track :class:`LevelProfile` (adjusted by
static track/chain gain) rather than measuring ``file_level_profile`` on the ephemeral
short window WAV, preventing both (a) short-window level inflation when one speaker is
silent during the window and (b) temp-path cache pollution in ``_FILE_PROFILES``.
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import permutations
from pathlib import Path

import numpy as np

from podcast_mcp.engines.bleed_echo import (
    EchoConfig,
    EchoPairProfile,
    echo_open_fallback,
    echo_pair_profile,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import (
    SILENT,
    frame_levels_db,
    profile_from_levels,
    recording_profile,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import db_to_amplitude, frame_rms_db


def _static_gain_db(project: EpisodeProject, track_id: str) -> float:
    track = project.track_by_id(track_id)
    gain = float(getattr(track, "gain_db", 0.0) or 0.0) if track is not None else 0.0
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    if chain is not None:
        for fx in chain.effects:
            if fx.bypass or fx.effect not in ("gain", "volume"):
                continue
            val = fx.params.get("gain_db")
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                gain += float(val)
    return gain


def _window_voice_reference(
    project: EpisodeProject | None,
    track_id: str,
    mono: np.ndarray,
    sample_rate: int,
) -> tuple[float, float]:
    """Return ``(linear_gain, reference_db)`` without caching ephemeral window paths."""
    if project is not None:
        try:
            whole = recording_profile(project, track_id)
        except (OSError, CodedValueError, ValueError):
            whole = SILENT
        if whole.live:
            ref_db = whole.live_reference_db + _static_gain_db(project, track_id)
            return db_to_amplitude(-ref_db), ref_db
    local = profile_from_levels(frame_levels_db(mono, sample_rate), whole_track=True) or SILENT
    return local.live_gain, local.live_reference_db


def _prune_open_reverse_profiles(
    profiles: list[EchoPairProfile],
    audio: Mapping[str, np.ndarray],
    cfg: EchoConfig,
) -> list[EchoPairProfile]:
    """Drop an open-fallback reverse pair when its forward direction is a dominated risk."""
    frame = max(1, round(cfg.frame_sec * cfg.sample_rate))
    levels = {tid: frame_rms_db(samples, frame, frame) for tid, samples in audio.items()}
    flagged = {(p.source_track_id, p.bleed_track_id) for p in profiles if p.echo_risk(cfg)}
    uses_open: dict[tuple[str, str], bool] = {}
    for p in profiles:
        src_db = levels[p.source_track_id]
        bld_db = levels[p.bleed_track_id]
        n = min(src_db.size, bld_db.size)
        uses_open[(p.source_track_id, p.bleed_track_id)] = echo_open_fallback(
            src_db[:n], bld_db[:n], np.arange(n), cfg=cfg
        )
    return [
        p
        for p in profiles
        if not (
            uses_open[(p.source_track_id, p.bleed_track_id)]
            and (p.bleed_track_id, p.source_track_id) in flagged
            and not uses_open.get((p.bleed_track_id, p.source_track_id), False)
        )
    ]


def echo_profiles_from_windows(
    windows: Mapping[str, tuple[Path, float, float]],
    *,
    project: EpisodeProject | None = None,
    config: EchoConfig | None = None,
) -> list[EchoPairProfile]:
    """Directed bleed profiles over already-rendered timeline-clock lane windows.

    Each entry maps ``track_id -> (wav_path, window_start_sec, window_end_sec)`` where
    ``wav_path`` begins at timeline ``window_start_sec``. Only the shared timeline
    intersection across valid windows is decoded and correlated; ephemeral window paths
    are never entered into any in-process cache.
    """
    cfg = config or EchoConfig()
    valid = {
        tid: (path, float(start), float(end))
        for tid, (path, start, end) in windows.items()
        if end > start and path.is_file()
    }
    if len(valid) < 2:
        return []
    common_start = max(start for _, start, _ in valid.values())
    common_end = min(end for _, _, end in valid.values())
    frames = max(0, round((common_end - common_start) * cfg.sample_rate))
    if common_end <= common_start or frames == 0:
        return []
    eng = FFmpegEngine()
    audio: dict[str, np.ndarray] = {}
    voices: dict[str, float] = {}
    for tid, (wav_path, w_start, _w_end) in valid.items():
        offset_frames = max(0, round((common_start - w_start) * cfg.sample_rate))
        block = eng.decode_window_f32(wav_path, offset_frames, frames, cfg.sample_rate, 1)
        mono = block[:, 0] if block.ndim == 2 else block.reshape(-1)
        if mono.size == 0:
            continue
        gain, ref_db = _window_voice_reference(project, tid, mono, cfg.sample_rate)
        audio[tid] = mono * np.float32(gain)
        voices[tid] = ref_db
    if len(audio) < 2:
        return []
    profiles = [
        echo_pair_profile(
            audio[source_id],
            audio[bleed_id],
            sample_rate=cfg.sample_rate,
            t0=common_start,
            source_track_id=source_id,
            bleed_track_id=bleed_id,
            gap_db=voices[bleed_id] - voices[source_id],
            config=cfg,
        )
        for source_id, bleed_id in permutations(audio, 2)
    ]
    return _prune_open_reverse_profiles(profiles, audio, cfg)

"""Directed bleed profiles over rendered timeline-clock lane windows (#5604).

Used by ``audition_context(..., fresh=True)`` when dialogue stems are stale or missing
so a single fresh audition call still detects ``echo_risk`` across the rendered lanes.
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import permutations
from pathlib import Path

import numpy as np

from podcast_mcp.engines.bleed_echo import EchoConfig, EchoPairProfile, echo_pair_profile
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import file_level_profile


def echo_profiles_from_windows(
    windows: Mapping[str, tuple[Path, float, float]],
    *,
    config: EchoConfig | None = None,
) -> list[EchoPairProfile]:
    """Directed bleed profiles over already-rendered timeline-clock lane windows.

    Each entry maps ``track_id -> (wav_path, window_start_sec, window_end_sec)`` where
    ``wav_path`` begins at timeline ``window_start_sec``. Only the shared timeline
    intersection across valid windows is decoded and correlated; no in-process cache is
    kept because window renders live in ephemeral scratch directories.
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
        profile = file_level_profile(wav_path)
        audio[tid] = mono * np.float32(profile.live_gain)
        voices[tid] = profile.live_reference_db
    if len(audio) < 2:
        return []
    return [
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

"""Pre-compression multitrack acoustic de-bleed pipeline engine (#5631).

Runs the shipped phase-invariant two-stage hybrid de-bleed engine
(``debleed_hybrid.apply_hybrid_debleed``) across aligned dialogue tracks after
``align_tracks`` and before ``extract_room_tone_beds`` / ``fill_gate_holes`` /
``clean_audio`` / ``compress_tracks`` / ``balance_tracks``:

- Places each dialogue track's raw audio onto the shared conversation clock
  (honoring ``align_tracks`` clip placement), processes all tracks together without
  transcripts, maps each de-bled track back to its source-media clock, and writes
  ``artifacts/debleed/<track_id>.wav`` atomically.
- Extracts contiguous attenuated source-clock spans (``depth_db >= 6 dB``) so the GUI
  inspector / overlay and ``restore_clip_bleed`` can inspect and selectively bypass
  de-bleed on any passage cleanly.
- Keeps strict J1 gain invariance and deterministic caching via ``source_sha256`` +
  ``config_hash`` + peer digests.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np

from podcast_mcp.engines.bleed_restore import active_restore_regions
from podcast_mcp.engines.debleed_expander import LagExpanderConfig
from podcast_mcp.engines.debleed_hybrid import HybridDebleedConfig, apply_hybrid_debleed
from podcast_mcp.engines.debleed_spectral import SpectralDebleedConfig
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import Clip, DebleedSpan, EpisodeProject, Track, TrackDebleed, TrackRole
from podcast_mcp.models.episode import same_recording
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.wav import open_wav, pcm_wav_header
from podcast_mcp.util.workspace_paths import resolve_under_workspace

DEBLEED_ENGINE_REV = 2
_DEFAULT_SAMPLE_RATE = 48000
_SPAN_FRAME_SEC = 0.02
_SPAN_MIN_DEPTH_DB = 6.0
_SPAN_MERGE_GAP_SEC = 0.16
_SPAN_MIN_DURATION_SEC = 0.10
_RESTORE_FADE_SEC = 0.02
_NUM_GUARD = 1e-12


@dataclass(frozen=True)
class DebleedTrackOutcome:
    """Result for one dialogue track from ``run_project_debleed``."""

    track_id: str
    status: Literal["applied", "cached", "skipped", "unchanged"]
    reason: str | None = None
    debleed: TrackDebleed | None = None


def debleed_config_from_defaults(defaults: Mapping[str, Any] | None) -> HybridDebleedConfig:
    """Build ``HybridDebleedConfig`` from ``defaults['debleed']`` (winning r3_hybrid_deep)."""
    section = (defaults or {}).get("debleed")
    cfg_map = section if isinstance(section, Mapping) else {}
    max_att = float(cfg_map.get("max_attenuation_db", 42.0))
    power_att = float(cfg_map.get("power_max_attenuation_db", 32.0))
    peer_hold = float(cfg_map.get("peer_hold_ms", 150.0))
    own_margin = float(cfg_map.get("own_protect_margin_db", 6.5))
    preserve_floor = bool(cfg_map.get("preserve_room_floor", True))
    block_sec = float(cfg_map.get("block_sec", 24.0))
    return HybridDebleedConfig(
        spectral=SpectralDebleedConfig(
            num_taps=7,
            pre_taps=1,
            ridge_ratio=0.012,
            nlms_step_size=0.08,
            min_verified_reduction_db=2.5,
            block_sec=0.0,
            use_postfilter=True,
            postfilter_peer_only=True,
            postfilter_beta=0.85,
            postfilter_dd_alpha=0.86,
            postfilter_freq_smooth=True,
            postfilter_max_attenuation_db=16.0,
            preserve_room_floor=preserve_floor,
            power_max_attenuation_db=power_att,
        ),
        residual_expander=LagExpanderConfig(
            attack_ms=8.0,
            release_ms=200.0,
            open_lookahead_ms=15.0,
            peer_hold_ms=peer_hold,
            max_attenuation_db=max_att,
            own_protect_margin_db=own_margin,
            soft_knee_db=4.5,
            preserve_room_floor=preserve_floor,
            block_sec=0.0,
        ),
        remote_expander=LagExpanderConfig(
            attack_ms=8.0,
            release_ms=200.0,
            open_lookahead_ms=15.0,
            peer_hold_ms=peer_hold + 10.0,
            max_attenuation_db=max_att,
            own_protect_margin_db=own_margin,
            soft_knee_db=4.5,
            preserve_room_floor=preserve_floor,
            block_sec=0.0,
        ),
        block_sec=block_sec,
    )


def _track_raw_path(project: EpisodeProject, track: Track) -> Path | None:
    if track.media is None or not track.media.path:
        return None
    raw = Path(track.media.path)
    resolved = raw if raw.is_absolute() else project.workspace_path() / raw
    return resolved if resolved.is_file() else None


def current_debleed_path(project: EpisodeProject, track: Track) -> Path | None:
    """Return the validated pre-compression de-bleed WAV for ``track``, or ``None``."""
    if track.debleed_disabled or track.debleed is None:
        return None
    raw_path = _track_raw_path(project, track)
    if raw_path is None:
        return None
    debleed_path = resolve_under_workspace(project, track.debleed.path)
    if debleed_path is None or not debleed_path.is_file():
        return None
    if sha256_file(raw_path) != track.debleed.source_sha256:
        return None
    return debleed_path


def debleed_payload(project: EpisodeProject, track: Track) -> dict[str, Any]:
    """Stable render/cache fingerprint payload for ``track.debleed``."""
    path = current_debleed_path(project, track)
    if path is None or track.debleed is None:
        return {"active": False, "disabled": track.debleed_disabled}
    stamp = file_stamp(path)
    return {
        "active": True,
        "rev": DEBLEED_ENGINE_REV,
        "path": track.debleed.path,
        "config_hash": track.debleed.config_hash,
        "source_sha256": track.debleed.source_sha256,
        "size": stamp.size if stamp else None,
        "mtime_ns": stamp.mtime_ns if stamp else None,
    }


def extract_attenuated_spans(
    raw: np.ndarray,
    processed: np.ndarray,
    sample_rate: int,
    *,
    min_depth_db: float = _SPAN_MIN_DEPTH_DB,
    merge_gap_sec: float = _SPAN_MERGE_GAP_SEC,
    min_duration_sec: float = _SPAN_MIN_DURATION_SEC,
) -> tuple[list[DebleedSpan], float]:
    """Detect source-clock spans attenuated by at least ``min_depth_db`` and median depth."""
    n = min(raw.size, processed.size)
    hop = max(1, round(sample_rate * _SPAN_FRAME_SEC))
    if n < hop or sample_rate <= 0:
        return [], 0.0
    n_frames = n // hop
    raw_f = raw[: n_frames * hop].astype(np.float64).reshape(n_frames, hop)
    proc_f = processed[: n_frames * hop].astype(np.float64).reshape(n_frames, hop)
    raw_rms = np.sqrt(np.mean(raw_f * raw_f, axis=1))
    proc_rms = np.sqrt(np.mean(proc_f * proc_f, axis=1))
    peak_rms = float(np.percentile(raw_rms, 95.0)) if raw_rms.size else 0.0
    if peak_rms <= _NUM_GUARD:
        return [], 0.0
    # Ignore pure silence frames far below active audio.
    audible = raw_rms >= peak_rms * 0.005
    drop_db = np.zeros(n_frames, dtype=np.float64)
    drop_db[audible] = 20.0 * np.log10(
        np.maximum(raw_rms[audible], _NUM_GUARD) / np.maximum(proc_rms[audible], _NUM_GUARD)
    )
    active = audible & (drop_db >= min_depth_db)
    if not np.any(active):
        return [], 0.0

    raw_runs: list[tuple[int, int]] = []
    in_run = False
    start_idx = 0
    for idx, flag in enumerate(active):
        if flag and not in_run:
            start_idx = idx
            in_run = True
        elif not flag and in_run:
            raw_runs.append((start_idx, idx))
            in_run = False
    if in_run:
        raw_runs.append((start_idx, n_frames))

    gap_frames = max(0, round(merge_gap_sec / _SPAN_FRAME_SEC))
    merged: list[tuple[int, int]] = []
    for a, b in raw_runs:
        if merged and a - merged[-1][1] <= gap_frames:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))

    spans: list[DebleedSpan] = []
    depths: list[float] = []
    for a, b in merged:
        start_s = round(a * _SPAN_FRAME_SEC, 4)
        end_s = round(min(b * _SPAN_FRAME_SEC, n / sample_rate), 4)
        if end_s - start_s < min_duration_sec:
            continue
        depth = float(np.median(drop_db[a:b]))
        if depth >= min_depth_db:
            spans.append(DebleedSpan(start_s=start_s, end_s=end_s, depth_db=round(depth, 2)))
            depths.append(depth)
    median_depth = round(float(np.median(depths)), 2) if depths else 0.0
    return spans, median_depth


def _write_pcm16_wav(
    path: Path, samples: np.ndarray, sample_rate: int, *, channels: int = 1
) -> None:
    arr = np.asarray(samples)
    if arr.dtype == np.int16:
        pcm = arr.astype("<i2", copy=False).tobytes()
    else:
        clipped = np.clip(np.asarray(arr, dtype=np.float64), -1.0, 1.0)
        pcm = np.round(clipped * 32767.0).astype("<i2").tobytes()
    header = pcm_wav_header(len(pcm), sample_rate=sample_rate, channels=channels)

    def _write(handle: Any) -> None:
        handle.write(header)
        handle.write(pcm)

    atomic_write(path, _write)


def _write_pcm16_mono_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    _write_pcm16_wav(
        path, np.asarray(samples, dtype=np.float64).reshape(-1), sample_rate, channels=1
    )


def _try_read_pcm16_wav(path: Path) -> tuple[int, int, np.ndarray] | None:
    import wave

    try:
        with open_wav(path) as handle:
            if handle.getsampwidth() != 2 or handle.getcomptype() != "NONE":
                return None
            sr = handle.getframerate()
            ch = handle.getnchannels()
            raw = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
            return sr, ch, raw.reshape(-1, ch)
    except (OSError, wave.Error, EOFError, ValueError):
        return None


def _restore_mask(
    n: int,
    sample_rate: int,
    restore_regions: Sequence[tuple[float, float]],
    fade_sec: float,
) -> np.ndarray:
    mask = np.zeros(n, dtype=np.float64)
    fade_n = max(0, round(fade_sec * sample_rate))
    for start_s, end_s in restore_regions:
        lo = max(0, min(n, round(start_s * sample_rate)))
        hi = max(lo, min(n, round(end_s * sample_rate)))
        if hi <= lo:
            continue
        w = min(fade_n, (hi - lo) // 2)
        region_w = np.ones(hi - lo, dtype=np.float64)
        if w > 0:
            ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, w))
            region_w[:w] = ramp
            region_w[-w:] = ramp[::-1]
        mask[lo:hi] = np.maximum(mask[lo:hi], region_w)
    return mask


def write_restored_debleed_wav(
    debleed_path: Path,
    raw_path: Path,
    restore_regions: Sequence[tuple[float, float]],
    out_path: Path,
    *,
    fade_sec: float = _RESTORE_FADE_SEC,
) -> Path:
    """Blend raw source audio back over ``restore_regions`` on top of ``debleed_path``."""
    wav_debleed = _try_read_pcm16_wav(debleed_path)
    wav_raw = _try_read_pcm16_wav(raw_path)
    if (
        wav_debleed is not None
        and wav_raw is not None
        and wav_debleed[0] == wav_raw[0]
        and wav_debleed[1] == wav_raw[1]
    ):
        sr, ch, deb_i16 = wav_debleed
        _, _, raw_i16 = wav_raw
        n = min(deb_i16.shape[0], raw_i16.shape[0])
        if n == 0:
            _write_pcm16_wav(out_path, deb_i16, sr, channels=ch)
            return out_path
        mask = _restore_mask(n, sr, restore_regions, fade_sec)
        blended_i16 = deb_i16[:n].copy()
        nz = mask > 0.0
        if np.any(nz):
            m = mask[nz, None]
            mixed = deb_i16[:n][nz].astype(np.float64) * (1.0 - m) + (
                raw_i16[:n][nz].astype(np.float64) * m
            )
            blended_i16[nz] = np.clip(np.rint(mixed), -32768, 32767).astype("<i2")
        _write_pcm16_wav(out_path, blended_i16, sr, channels=ch)
        return out_path

    info = probe_media(debleed_path)
    sr = info.sample_rate if info is not None and info.sample_rate else _DEFAULT_SAMPLE_RATE
    debleed_arr = load_mono_full(debleed_path, sample_rate=sr)
    raw_arr = load_mono_full(raw_path, sample_rate=sr)
    n = min(debleed_arr.size, raw_arr.size)
    if n == 0:
        _write_pcm16_mono_wav(out_path, debleed_arr, sr)
        return out_path
    out = debleed_arr[:n].astype(np.float64).copy()
    raw_f = raw_arr[:n].astype(np.float64)
    mask = _restore_mask(n, sr, restore_regions, fade_sec)
    blended = out * (1.0 - mask) + raw_f * mask
    _write_pcm16_mono_wav(out_path, blended, sr)
    return out_path


def is_primary_track_clip(project: EpisodeProject, track_id: str, clip: Clip) -> bool:
    """Whether ``clip`` reads ``track_id``'s primary recording (``source_id`` None or equivalent)."""
    return None in project.equivalent_source_ids(track_id, clip.source_id)


def track_has_active_restore(project: EpisodeProject, track: Track) -> bool:
    """Whether ``track`` has active pre-compression de-bleed and a primary clip with restore regions."""
    return current_debleed_path(project, track) is not None and any(
        c.track_id == track.id
        and c.bleed_restore
        and c.bleed_restore.regions
        and is_primary_track_clip(project, track.id, c)
        for c in project.clips
    )


def is_primary_or_debleed_path(project: EpisodeProject, track: Track, path: Path) -> bool:
    """Whether ``path`` is ``track``'s primary recording, its active de-bleed WAV, or a restored derivative."""
    primary_raw = _track_raw_path(project, track)
    if primary_raw is not None and same_recording(path, primary_raw):
        return True
    debleed_path = current_debleed_path(project, track)
    if debleed_path is not None and same_recording(path, debleed_path):
        return True
    restored_dir = (project.artifacts_dir() / "debleed" / "restored").resolve()
    resolved = path.resolve()
    return resolved.parent == restored_dir and resolved.name.startswith(f"{track.id}_")


def resolve_effective_source_path(
    project: EpisodeProject,
    track: Track,
    clip: Clip | None,
    raw_path: Path,
) -> Path:
    """Return pre-compression de-bleed WAV (with any clip ``bleed_restore`` blended), else raw."""
    debleed_path = current_debleed_path(project, track)
    if debleed_path is None:
        return raw_path
    if clip is not None and not is_primary_track_clip(project, track.id, clip):
        return raw_path
    primary_raw = _track_raw_path(project, track)
    if primary_raw is None or not same_recording(raw_path, primary_raw):
        return raw_path
    regions = active_restore_regions(clip, raw_path) if clip is not None else ()
    if not regions:
        return debleed_path
    stamp = file_stamp(debleed_path)
    key_payload = {
        "rev": DEBLEED_ENGINE_REV,
        "debleed": str(debleed_path),
        "size": stamp.size if stamp else None,
        "mtime_ns": stamp.mtime_ns if stamp else None,
        "raw_sha": track.debleed.source_sha256 if track.debleed else "",
        "regions": [(round(a, 4), round(b, 4)) for a, b in regions],
    }
    digest = hashlib.sha256(json.dumps(key_payload, sort_keys=True).encode()).hexdigest()[:16]
    cached = project.artifacts_dir() / "debleed" / "restored" / f"{track.id}_{digest}.wav"
    if not cached.is_file():
        write_restored_debleed_wav(debleed_path, raw_path, regions, cached)
    return cached


def placement_source_path(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    paths: dict[Any, Any],
    resolve_raw: Callable[[], Path],
) -> Path:
    """Resolve effective pre-compression source once per `(source_id)` unless clip carries restore."""
    has_restore = bool(clip.bleed_restore and clip.bleed_restore.regions)
    eff_key = ("eff", clip.source_id)
    if not has_restore and eff_key in paths:
        return paths[eff_key]
    if (raw := paths.get(clip.source_id)) is None:
        raw = paths[clip.source_id] = resolve_raw()
    resolved = resolve_effective_source_path(project, track, clip, raw)
    if not has_restore:
        paths[eff_key] = resolved
    return resolved


def _track_timeline_offset_sec(project: EpisodeProject, track: Track) -> float:
    """Return primary placement offset ``timeline_start - source_start`` for ``track``."""
    clips = [
        c
        for c in project.clips
        if c.track_id == track.id and is_primary_track_clip(project, track.id, c)
    ]
    if clips:
        first = min(clips, key=lambda c: c.timeline_start)
        return float(first.timeline_start - first.source_start)
    mapped = SessionTimeline(project).source_to_timeline(track.id, SourceSec(0.0))
    return float(mapped) if mapped is not None else 0.0


def _config_digest(
    cfg: HybridDebleedConfig,
    shas: Mapping[str, str],
    offsets: Mapping[str, float],
    sample_rate: int,
) -> str:
    payload = {
        "rev": DEBLEED_ENGINE_REV,
        "sr": sample_rate,
        "block_sec": cfg.block_sec,
        "max_att": cfg.residual_expander.max_attenuation_db,
        "power_att": cfg.spectral.power_max_attenuation_db,
        "peer_hold": cfg.residual_expander.peer_hold_ms,
        "own_margin": cfg.residual_expander.own_protect_margin_db,
        "preserve_floor": cfg.residual_expander.preserve_room_floor,
        "sources": dict(sorted(shas.items())),
        "offsets": {k: round(v, 4) for k, v in sorted(offsets.items())},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def run_project_debleed(
    project: EpisodeProject,
    defaults: Mapping[str, Any] | None = None,
    *,
    force: bool = False,
) -> list[DebleedTrackOutcome]:
    """Run pre-compression acoustic de-bleed across all aligned dialogue tracks."""
    section = (defaults or {}).get("debleed")
    enabled = True if not isinstance(section, Mapping) else bool(section.get("enabled", True))
    dialogue = [t for t in project.tracks if t.role == TrackRole.DIALOGUE]
    if not enabled:
        return [DebleedTrackOutcome(t.id, "skipped", "disabled in config") for t in dialogue]

    live_tracks: list[tuple[Track, Path]] = []
    outcomes: list[DebleedTrackOutcome] = []
    for track in dialogue:
        if track.debleed_disabled:
            outcomes.append(DebleedTrackOutcome(track.id, "skipped", "track bypass enabled"))
            continue
        raw_path = _track_raw_path(project, track)
        if raw_path is None:
            outcomes.append(DebleedTrackOutcome(track.id, "skipped", "no media"))
            continue
        live_tracks.append((track, raw_path))

    if len(live_tracks) < 2:
        for track, _ in live_tracks:
            outcomes.append(DebleedTrackOutcome(track.id, "skipped", "single dialogue track"))
        return outcomes

    cfg = debleed_config_from_defaults(defaults)
    sample_rates = [
        (
            info.sample_rate
            if (info := probe_media(p)) is not None and info.sample_rate
            else _DEFAULT_SAMPLE_RATE
        )
        for _, p in live_tracks
    ]
    sr = max(sample_rates) if sample_rates else _DEFAULT_SAMPLE_RATE
    shas = {t.id: sha256_file(p) for t, p in live_tracks}
    offsets = {t.id: _track_timeline_offset_sec(project, t) for t, _ in live_tracks}
    cfg_hash = _config_digest(cfg, shas, offsets, sr)

    if (
        not force
        and any(t.debleed is not None and t.debleed.config_hash == cfg_hash for t, _ in live_tracks)
        and all(
            t.debleed is None
            or (t.debleed.config_hash == cfg_hash and current_debleed_path(project, t) is not None)
            for t, _ in live_tracks
        )
    ):
        for track, _ in live_tracks:
            if track.debleed is not None:
                outcomes.append(DebleedTrackOutcome(track.id, "cached", None, track.debleed))
            else:
                outcomes.append(DebleedTrackOutcome(track.id, "unchanged", "clean track untouched"))
        return outcomes

    raw_arrays: dict[str, np.ndarray] = {}
    for track, raw_path in live_tracks:
        raw_arrays[track.id] = load_mono_full(raw_path, sample_rate=sr)

    # Place tracks onto a common nonnegative conversation-clock grid.
    min_offset = min(offsets.values())
    starts_samples = {tid: max(0, round((offsets[tid] - min_offset) * sr)) for tid in raw_arrays}
    total_samples = max(starts_samples[tid] + raw_arrays[tid].size for tid in raw_arrays)
    aligned_bufs: dict[str, np.ndarray] = {}
    for tid, arr in raw_arrays.items():
        buf = np.zeros(total_samples, dtype=np.float32)
        s0 = starts_samples[tid]
        buf[s0 : s0 + arr.size] = arr
        aligned_bufs[tid] = buf

    result = apply_hybrid_debleed(aligned_bufs, sr, config=cfg)

    out_dir = project.artifacts_dir() / "debleed"
    out_dir.mkdir(parents=True, exist_ok=True)
    ws_root = project.workspace_path().resolve()
    for track, _ in live_tracks:
        tid = track.id
        s0 = starts_samples[tid]
        raw_arr = raw_arrays[tid]
        proc_arr = result.tracks[tid][s0 : s0 + raw_arr.size]
        max_change = float(np.max(np.abs(proc_arr.astype(np.float64) - raw_arr.astype(np.float64))))
        if max_change <= 1e-6:
            track.debleed = None
            outcomes.append(DebleedTrackOutcome(tid, "unchanged", "clean track untouched"))
            continue
        out_path = out_dir / f"{tid}.wav"
        _write_pcm16_mono_wav(out_path, proc_arr, sr)
        spans, reduction_db = extract_attenuated_spans(raw_arr, proc_arr, sr)
        rel_path = str(out_path.resolve().relative_to(ws_root))
        meta = TrackDebleed(
            path=rel_path,
            source_sha256=shas[tid],
            config_hash=cfg_hash,
            regime=result.stage2_regime,
            reduction_db=reduction_db,
            spans=spans,
        )
        track.debleed = meta
        outcomes.append(DebleedTrackOutcome(tid, "applied", None, meta))

    return outcomes

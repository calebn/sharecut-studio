"""Pre-compression multitrack acoustic de-bleed pipeline engine (#5631, #5695).

Runs the shipped phase-invariant two-stage hybrid waveform engine
(``debleed_hybrid.apply_hybrid_debleed``) across aligned dialogue tracks after
``require_align_accept``, and layers post-ASR off-speaker room-tone replacement
(``debleed_roomtone.apply_off_speaker_room_tone_replacement``) once reconciled
transcripts exist (pass 2 before ``clean_audio`` / ``assemble_timeline`` or on direct
``debleed_tracks`` invocation):

- Places each dialogue track's raw audio onto the shared conversation clock
  (honoring ``align_tracks`` clip placement), maps each de-bled track back to its
  source-media clock, and writes ``artifacts/debleed/<track_id>_<hash>.wav`` atomically.
- Extracts contiguous attenuated source-clock spans (``depth_db >= 6 dB``) so the GUI
  inspector / overlay and ``restore_clip_bleed`` can inspect and selectively bypass
  de-bleed on any passage cleanly.
- Keeps strict J1 gain invariance and deterministic caching via ``source_sha256`` +
  ``config_hash`` + peer/transcript/room-tone digests.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np

from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.bleed_restore import active_restore_regions
from podcast_mcp.engines.debleed_audio_io import (
    extract_attenuated_spans as extract_attenuated_spans,
)
from podcast_mcp.engines.debleed_audio_io import (
    write_pcm16_mono_wav,
)
from podcast_mcp.engines.debleed_audio_io import (
    write_restored_debleed_wav as write_restored_debleed_wav,
)
from podcast_mcp.engines.debleed_envelope import resolve_profiles
from podcast_mcp.engines.debleed_expander import LagExpanderConfig
from podcast_mcp.engines.debleed_hybrid import HybridDebleedConfig, apply_hybrid_debleed
from podcast_mcp.engines.debleed_roomtone import (
    WordTiming,
    apply_off_speaker_room_tone_replacement,
)
from podcast_mcp.engines.debleed_spectral import SpectralDebleedConfig
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.room_tone import BedUnavailable, RecordedBedSample, room_tone_bed
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    Track,
    TrackDebleed,
    TrackRole,
    Transcript,
)
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, rms_db
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.workspace_paths import resolve_under_workspace

DEBLEED_ENGINE_REV = 3
_DEFAULT_SAMPLE_RATE = 48000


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


def is_primary_track_clip(project: EpisodeProject, track_id: str, clip: Clip) -> bool:
    """Whether ``clip`` reads ``track_id``'s primary recording (``source_id`` None or equivalent)."""
    return None in project.equivalent_source_ids(track_id, clip.source_id)


def track_has_active_restore(project: EpisodeProject, track: Track) -> bool:
    """Whether ``track`` has active pre-compression de-bleed and a primary clip with restore regions."""
    return current_debleed_path(project, track) is not None and any(
        c.track_id == track.id
        and c.auto_reduction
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
    if clip is not None and not clip.auto_reduction:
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
    """Resolve effective pre-compression source once per `(source_id)` unless clip bypasses/restores."""
    bypass_shared = not clip.auto_reduction or bool(
        clip.bleed_restore and clip.bleed_restore.regions
    )
    eff_key = ("eff", clip.source_id)
    if not bypass_shared and eff_key in paths:
        return paths[eff_key]
    if (raw := paths.get(clip.source_id)) is None:
        raw = paths[clip.source_id] = resolve_raw()
    resolved = resolve_effective_source_path(project, track, clip, raw)
    if not bypass_shared:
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


def _resolve_track_offsets(
    project: EpisodeProject, live_tracks: Sequence[tuple[Track, Path]]
) -> dict[str, float]:
    """Resolve raw-recording conversation-clock offsets across tracks cleanly.

    Ripple/trim edits shift subsequent clips uniformly on all tracks, so the true raw
    inter-recording offset ``offset_b - offset_a`` equals ``(tl_b - src_b) - (tl_a - src_a)``
    over overlapping timeline intervals of primary clips even when ``min(clips)`` sits on
    opposite sides of an earlier edit. Falls back to per-track first primary clip offset
    for tracks with no timeline overlap.
    """
    primary_clips = {
        t.id: [
            c
            for c in project.clips
            if c.track_id == t.id and is_primary_track_clip(project, t.id, c)
        ]
        for t, _ in live_tracks
    }
    base_offsets = {t.id: _track_timeline_offset_sec(project, t) for t, _ in live_tracks}
    track_ids = [t.id for t, _ in live_tracks]
    if len(track_ids) < 2:
        return base_offsets

    # Accumulate overlap-weighted pairwise relative shifts delta(u -> v) = true_v - true_u.
    adj: dict[str, dict[str, tuple[float, float]]] = {tid: {} for tid in track_ids}
    for i, tid_a in enumerate(track_ids):
        for tid_b in track_ids[i + 1 :]:
            weight_sum = 0.0
            weighted_delta = 0.0
            for ca in primary_clips[tid_a]:
                shift_a = float(ca.timeline_start - ca.source_start)
                a_end = float(ca.timeline_end)
                for cb in primary_clips[tid_b]:
                    ov = min(a_end, float(cb.timeline_end)) - max(
                        float(ca.timeline_start), float(cb.timeline_start)
                    )
                    if ov <= 0.05:
                        continue
                    shift_b = float(cb.timeline_start - cb.source_start)
                    weight_sum += ov
                    weighted_delta += ov * (shift_b - shift_a)
            if weight_sum > 0.0:
                delta = weighted_delta / weight_sum
                adj[tid_a][tid_b] = (weight_sum, delta)
                adj[tid_b][tid_a] = (weight_sum, -delta)

    resolved: dict[str, float] = {track_ids[0]: base_offsets[track_ids[0]]}
    frontier = [track_ids[0]]
    while frontier:
        cur = frontier.pop(0)
        for nxt, (_, delta) in sorted(adj[cur].items(), key=lambda kv: kv[1][0], reverse=True):
            if nxt in resolved:
                continue
            resolved[nxt] = resolved[cur] + delta
            frontier.append(nxt)
    for tid in track_ids:
        resolved.setdefault(tid, base_offsets[tid])
    return resolved


def _primary_transcript(project: EpisodeProject, track_id: str) -> Transcript | None:
    """Return the primary recording transcript for ``track_id`` if present."""
    for clip in project.clips:
        if clip.track_id == track_id and is_primary_track_clip(project, track_id, clip):
            tr = project.transcript_for_source(track_id, clip.source_id)
            if tr is not None:
                return tr
    return project.transcript_for_source(track_id, None)


def _reconciled_transcripts(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    shas: Mapping[str, str],
) -> dict[str, Transcript] | None:
    """Return primary transcripts when reconciliation has settled on current media."""
    if len(live_tracks) < 2 or not project.transcripts or project.last_reconciliation_hash is None:
        return None
    by_tid: dict[str, Transcript] = {}
    for track, _ in live_tracks:
        tr = _primary_transcript(project, track.id)
        if tr is None:
            continue
        if tr.audio_sha256 is not None and tr.audio_sha256 != shas.get(track.id):
            continue
        by_tid[track.id] = tr
    return by_tid if len(by_tid) >= 2 else None


def _v2_state_digest(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    reconciled_trs: Mapping[str, Transcript] | None,
) -> dict[str, Any] | None:
    """Compact deterministic digest of reconciled word timing/suppression and room beds."""
    if reconciled_trs is None:
        return None
    word_sig: dict[str, list[tuple[float, float, bool]]] = {}
    for tid, tr in sorted(reconciled_trs.items()):
        word_sig[tid] = [
            (
                round(float(w.start), 4),
                round(float(w.end), 4),
                bool(w.suppressed or w.suspect_hallucination or w.ignored),
            )
            for w in tr.words
            if float(w.end) > float(w.start)
        ]
    bed_sig: dict[str, tuple[str, str | None]] = {}
    for track, _ in live_tracks:
        if track.room_tone is None or not track.room_tone.path:
            continue
        try:
            bed_path = resolve_under_workspace(project, track.room_tone.path)
            bed_sha = sha256_file(bed_path) if bed_path.is_file() else None
        except (OSError, ValueError):
            bed_sha = None
        bed_sig[track.id] = (track.room_tone.path, bed_sha)
    words_sha = hashlib.sha256(json.dumps(word_sig, sort_keys=True).encode()).hexdigest()
    return {"words": words_sha, "beds": dict(sorted(bed_sig.items()))}


def _load_track_room_tone_beds(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    sample_rate: int,
) -> dict[str, np.ndarray]:
    """Load verified room-tone beds for live dialogue tracks."""
    beds: dict[str, np.ndarray] = {}
    for track, _ in live_tracks:
        if track.room_tone is None:
            continue
        bed_res = room_tone_bed(project, track.id)
        if isinstance(bed_res, RecordedBedSample):
            dur = max(0.0, bed_res.end - bed_res.start)
            if dur > 0.0:
                arr = load_mono_window(
                    bed_res.path,
                    start_sec=bed_res.start,
                    duration_sec=dur,
                    sample_rate=sample_rate,
                )
                if arr.size > 0:
                    beds[track.id] = arr
            continue
        if isinstance(bed_res, BedUnavailable) and bed_res.cause in {
            "contaminated_bed",
            "digital_silence",
            "unreadable_file",
            "missing_file",
        }:
            continue
        try:
            bed_path = resolve_under_workspace(project, track.room_tone.path)
        except (OSError, ValueError):
            bed_path = None
        if bed_path is not None and bed_path.is_file():
            arr = load_mono_full(bed_path, sample_rate=sample_rate)
            if arr.size > 0 and rms_db(arr, floor_db=DIGITAL_SILENCE_DB) > DIGITAL_SILENCE_DB + 1.0:
                beds[track.id] = arr
    return beds


def _aligned_words_by_track(
    reconciled_trs: Mapping[str, Transcript],
    starts_samples: Mapping[str, int],
    sample_rate: int,
) -> dict[str, list[WordTiming]]:
    """Map source-clock transcript words onto the shared conversation-clock buffer."""
    out: dict[str, list[WordTiming]] = {}
    for tid, tr in reconciled_trs.items():
        shift_sec = starts_samples.get(tid, 0) / sample_rate
        out[tid] = [
            WordTiming(
                start=float(w.start) + shift_sec,
                end=float(w.end) + shift_sec,
                suppressed=bool(w.suppressed or w.suspect_hallucination or w.ignored),
            )
            for w in tr.words
            if float(w.end) > float(w.start)
        ]
    return out


def _config_digest(
    cfg: HybridDebleedConfig,
    shas: Mapping[str, str],
    offsets: Mapping[str, float],
    sample_rate: int,
    *,
    v2_digest: Mapping[str, Any] | None = None,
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
        "v2": v2_digest,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _write_debleed_outputs(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    raw_arrays: Mapping[str, np.ndarray],
    final_aligned: Mapping[str, np.ndarray],
    starts_samples: Mapping[str, int],
    shas: Mapping[str, str],
    cfg_hash: str,
    regime: str,
    sample_rate: int,
    outcomes: list[DebleedTrackOutcome],
) -> None:
    """Persist attenuated source-clock WAVs and ``TrackDebleed`` metadata per track."""
    out_dir = project.artifacts_dir() / "debleed"
    out_dir.mkdir(parents=True, exist_ok=True)
    ws_root = project.workspace_path().resolve()
    for track, _ in live_tracks:
        tid = track.id
        s0 = starts_samples[tid]
        raw_arr = raw_arrays[tid]
        proc_arr = final_aligned[tid][s0 : s0 + raw_arr.size]
        max_change = float(np.max(np.abs(proc_arr.astype(np.float64) - raw_arr.astype(np.float64))))
        if max_change <= 1e-6:
            track.debleed = None
            outcomes.append(DebleedTrackOutcome(tid, "unchanged", "clean track untouched"))
            continue
        out_path = out_dir / f"{tid}_{cfg_hash[:16]}.wav"
        write_pcm16_mono_wav(out_path, proc_arr, sample_rate)
        spans, reduction_db = extract_attenuated_spans(raw_arr, proc_arr, sample_rate)
        rel_path = str(out_path.resolve().relative_to(ws_root))
        meta = TrackDebleed(
            path=rel_path,
            source_sha256=shas[tid],
            config_hash=cfg_hash,
            regime=regime,
            reduction_db=reduction_db,
            spans=spans,
        )
        track.debleed = meta
        outcomes.append(DebleedTrackOutcome(tid, "applied", None, meta))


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
    offsets = _resolve_track_offsets(project, live_tracks)
    reconciled_trs = _reconciled_transcripts(project, live_tracks, shas)
    v2_digest = _v2_state_digest(project, live_tracks, reconciled_trs)
    cfg_hash = _config_digest(cfg, shas, offsets, sr, v2_digest=v2_digest)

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
    raw_profiles = resolve_profiles(raw_arrays, sr)

    # Place tracks onto a common nonnegative conversation-clock grid.
    min_offset = min(offsets.values())
    starts_samples = {tid: max(0, round((offsets[tid] - min_offset) * sr)) for tid in raw_arrays}
    active_ranges = {
        tid: (starts_samples[tid], starts_samples[tid] + raw_arrays[tid].size) for tid in raw_arrays
    }
    total_samples = max(end for _, end in active_ranges.values())
    aligned_bufs: dict[str, np.ndarray] = {}
    for tid, arr in raw_arrays.items():
        buf = np.zeros(total_samples, dtype=np.float32)
        s0 = starts_samples[tid]
        buf[s0 : s0 + arr.size] = arr
        aligned_bufs[tid] = buf

    result = apply_hybrid_debleed(aligned_bufs, sr, profiles=raw_profiles, config=cfg)
    final_aligned = result.tracks
    if reconciled_trs is not None:
        beds = _load_track_room_tone_beds(project, live_tracks, sr)
        words_by_track = _aligned_words_by_track(reconciled_trs, starts_samples, sr)
        v2_res = apply_off_speaker_room_tone_replacement(
            final_aligned,
            words_by_track,
            sr,
            raw_tracks=aligned_bufs,
            profiles=raw_profiles,
            room_tone_beds=beds or None,
            couplings=result.couplings,
            active_ranges_samples=active_ranges,
        )
        final_aligned = v2_res.tracks

    _write_debleed_outputs(
        project,
        live_tracks,
        raw_arrays,
        final_aligned,
        starts_samples,
        shas,
        cfg_hash,
        result.stage2_regime,
        sr,
        outcomes,
    )
    return outcomes

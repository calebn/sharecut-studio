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
- Keeps strict J1 gain invariance and deterministic caching by ``config_hash``, over the
  recordings, their offsets, the settings and the transcript and room-tone digests.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
from collections.abc import Callable, Iterator, Mapping, Sequence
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
    max_abs_change,
    write_pcm16_mono_wav,
)
from podcast_mcp.engines.debleed_audio_io import (
    write_restored_debleed_wav as write_restored_debleed_wav,
)
from podcast_mcp.engines.debleed_envelope import (
    Block,
    LevelProfile,
    coupling_factor,
    resolve_profiles,
)
from podcast_mcp.engines.debleed_expander import LagExpanderConfig
from podcast_mcp.engines.debleed_hybrid import (
    BlockRunner,
    HybridBlockContext,
    HybridDebleedConfig,
    HybridDebleedResult,
    apply_hybrid_debleed,
    hybrid_block_count,
)
from podcast_mcp.engines.debleed_roomtone import (
    WordTiming,
    apply_off_speaker_room_tone_replacement,
)
from podcast_mcp.engines.debleed_samples import MutableSamples, Samples, SampleScratch, SampleView
from podcast_mcp.engines.debleed_spectral import SpectralDebleedConfig
from podcast_mcp.engines.debleed_stage import (
    STAGE_NAME,
    HybridStage,
    drop_stage,
    load_stage,
    release_stage_tracks,
    save_stage,
    stage_key,
)
from podcast_mcp.engines.debleed_workers import block_runner, debleed_worker_count
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.room_tone import (
    BedUnavailable,
    RecordedBedSample,
    room_tone_bed,
    room_tone_source_id,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    Track,
    TrackDebleed,
    Transcript,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, rms_db
from podcast_mcp.util.fingerprint import file_stamp, stamped_sha256
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.workspace_paths import resolve_under_workspace, workspace_relpath
from podcast_mcp.util.write_failure import DiskSpaceShortError

DEBLEED_ENGINE_REV = 3
_DEFAULT_SAMPLE_RATE = 48000
_GB = 1e9
_FILE_ROUNDING_BYTES = 1 << 18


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
    debleed_path = resolve_under_workspace(project, track.debleed.path.replace("\\", "/"))
    if debleed_path is None or not debleed_path.is_file():
        return None
    if stamped_sha256(raw_path) != track.debleed.source_sha256:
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


def _matched_transcripts(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    shas: Mapping[str, str],
) -> dict[str, Transcript] | None:
    """Return primary transcripts of current media, when at least two tracks have one."""
    if len(live_tracks) < 2 or not project.transcripts:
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


def _reconciled_transcripts(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    shas: Mapping[str, str],
) -> dict[str, Transcript] | None:
    """Return the matched transcripts when reconciliation has settled."""
    if project.last_reconciliation_hash is None:
        return None
    return _matched_transcripts(project, live_tracks, shas)


def room_tone_ahead(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    shas: Mapping[str, str],
) -> bool:
    """Whether a later run will add room tone: transcripts match but are not yet reconciled."""
    return (
        project.last_reconciliation_hash is None
        and _matched_transcripts(project, live_tracks, shas) is not None
    )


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
    bed_sig: dict[str, tuple[Any, ...]] = {}
    for track, _ in live_tracks:
        if track.room_tone is None or not track.room_tone.path:
            continue
        source = project.source_by_id(room_tone_source_id(track.id))
        bed_sig[track.id] = (
            track.room_tone.duration_sec,
            *_bed_file_signature(project, track.room_tone.path),
            *_bed_file_signature(project, source.path if source else None),
        )
    words_sha = hashlib.sha256(json.dumps(word_sig, sort_keys=True).encode()).hexdigest()
    return {"words": words_sha, "beds": dict(sorted(bed_sig.items()))}


def _bed_file_signature(project: EpisodeProject, rel: str | None) -> tuple[str | None, str | None]:
    sha = None
    if rel is not None:
        try:
            path = resolve_under_workspace(project, rel)
            sha = stamped_sha256(path) if path is not None and path.is_file() else None
        except (OSError, ValueError):
            pass
    return rel, sha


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


def debleed_wav_path(project: EpisodeProject, tid: str, cfg_hash: str) -> Path:
    return project.artifacts_dir() / "debleed" / f"{tid}_{cfg_hash[:16]}.wav"


def _require_scratch_space(
    directory: Path,
    durations_sec: Sequence[float | None],
    offsets: Sequence[float],
    sample_rate: int,
    *,
    reusing_stage: bool = False,
    already_bytes: int = 0,
) -> None:
    """Refuse when free disk cannot hold scratch files, accounting for reused stages or decoded raw."""
    if not durations_sec or any(d is None or not math.isfinite(d) or d <= 0 for d in durations_sec):
        return
    lengths = [math.ceil((d or 0.0) * sample_rate) for d in durations_sec]
    start = min(offsets)
    timeline = max(
        math.ceil((o - start) * sample_rate) + n for o, n in zip(offsets, lengths, strict=True)
    )
    if reusing_stage:
        needed = sum(4 * n + 4 * timeline + _FILE_ROUNDING_BYTES for n in lengths) + 2 * max(
            lengths
        )
    else:
        coupled = timeline // coupling_factor(sample_rate)
        needed = sum(6 * n + 4 * (timeline + coupled) + _FILE_ROUNDING_BYTES for n in lengths)
    free = shutil.disk_usage(directory).free + max(0, already_bytes)
    if needed > free:
        raise DiskSpaceShortError(
            f"De-bleed needs about {math.ceil(needed / _GB * 10) / 10:.1f} GB of free disk space; "
            f"{math.floor(free / _GB * 10) / 10:.1f} GB is free. Free some space, then try again."
        )


def _write_debleed_outputs(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    raw: Mapping[str, Samples],
    final_aligned: Mapping[str, Samples],
    starts_samples: Mapping[str, int],
    shas: Mapping[str, str],
    cfg_hash: str,
    regime: str,
    sample_rate: int,
    *,
    on_track_done: Callable[[str], None] | None = None,
) -> dict[str, TrackDebleed | None]:
    """Write attenuated source-clock WAVs; return each track's ``TrackDebleed`` or ``None``."""
    written: dict[str, TrackDebleed | None] = {}
    for track, _ in live_tracks:
        tid = track.id
        s0 = starts_samples[tid]
        raw_arr = raw[tid]
        proc_arr = SampleView(final_aligned[tid], s0, raw_arr.size)
        if max_abs_change(raw_arr, proc_arr) <= 1e-6:
            written[tid] = None
            if on_track_done is not None:
                on_track_done(tid)
            continue
        out_path = debleed_wav_path(project, tid, cfg_hash)
        write_pcm16_mono_wav(out_path, proc_arr, sample_rate)
        spans, reduction_db = extract_attenuated_spans(raw_arr, proc_arr, sample_rate)
        written[tid] = TrackDebleed(
            path=workspace_relpath(project, out_path),
            source_sha256=shas[tid],
            config_hash=cfg_hash,
            regime=regime,
            reduction_db=reduction_db,
            spans=spans,
        )
        if on_track_done is not None:
            on_track_done(tid)
    return written


@dataclass(frozen=True)
class DebleedHooks:
    """What a de-bleed run tells its caller and asks it while it works."""

    step: Callable[[str], None] = lambda _message: None
    note: Callable[[str], None] = lambda _message: None
    poll: Callable[[], None] = lambda: None


def _noted_blocks(
    run_blocks: BlockRunner, n_blocks: int, note: Callable[[str], None]
) -> BlockRunner:
    def run(ctx: HybridBlockContext, blocks: Iterator[Block]) -> Iterator[HybridDebleedResult]:
        for done, result in enumerate(run_blocks(ctx, blocks), 1):
            note(f"Removing bleed, block {done} of {n_blocks}")
            yield result

    return run


def _run_stages(
    aligned: Mapping[str, Samples],
    sample_rate: int,
    profiles: Mapping[str, LevelProfile],
    cfg: HybridDebleedConfig,
    total_samples: int,
    scratch: SampleScratch,
    hooks: DebleedHooks,
) -> HybridStage:
    n_blocks = hybrid_block_count(total_samples, sample_rate, cfg)
    workers = debleed_worker_count(n_blocks, round(cfg.block_sec * sample_rate), len(aligned))
    with block_runner(workers, hooks.poll) as run_blocks:
        result = apply_hybrid_debleed(
            aligned,
            sample_rate,
            profiles=profiles,
            config=cfg,
            allocate=scratch.allocate,
            run_blocks=_noted_blocks(run_blocks, n_blocks, hooks.note),
        )
    return HybridStage(result.tracks, result.couplings, result.stage2_regime)


def run_debleed_dsp(
    project: EpisodeProject,
    live_tracks: Sequence[tuple[Track, Path]],
    shas: Mapping[str, str],
    offsets: Mapping[str, float],
    reconciled_trs: Mapping[str, Transcript] | None,
    cfg: HybridDebleedConfig,
    cfg_hash: str,
    sr: int,
    hooks: DebleedHooks | None = None,
    reuse: bool = True,
) -> tuple[str, dict[str, TrackDebleed | None]]:
    """Run the de-bleed DSP and write its WAVs; return the regime and each track's result.

    A run that room tone will follow stores what Stages 1 and 2 produced. With ``reuse``, the
    run that adds room tone starts from that instead of repeating them.
    """
    hooks = hooks or DebleedHooks()
    out_dir = project.artifacts_dir() / "debleed"
    out_dir.mkdir(parents=True, exist_ok=True)
    infos = [probe_media(p) for _, p in live_tracks]
    durations = [None if info is None else info.duration_sec for info in infos]
    track_offsets = [offsets[t.id] for t, _ in live_tracks]
    has_stage = reuse and reconciled_trs is not None and (out_dir / STAGE_NAME).is_file()
    try:
        _require_scratch_space(out_dir, durations, track_offsets, sr, reusing_stage=has_stage)
    except DiskSpaceShortError:
        drop_stage(out_dir)
        _require_scratch_space(out_dir, durations, track_offsets, sr)
    with SampleScratch(out_dir) as scratch:
        raw: dict[str, MutableSamples] = {}
        for track, raw_path in live_tracks:
            hooks.step("Loading audio")
            raw[track.id] = scratch.decode(raw_path, sr)
        raw_profiles = resolve_profiles(raw, sr)

        min_offset = min(offsets.values())
        starts_samples = {tid: max(0, round((offsets[tid] - min_offset) * sr)) for tid in raw}
        active_ranges = {
            tid: (starts_samples[tid], starts_samples[tid] + raw[tid].size) for tid in raw
        }
        total_samples = max(end for _, end in active_ranges.values())
        aligned = {tid: SampleView(raw[tid], -starts_samples[tid], total_samples) for tid in raw}

        hooks.step("Removing bleed")
        key = stage_key(
            cfg,
            sr,
            [(tid, shas[tid], starts_samples[tid]) for tid in raw],
            engine_rev=DEBLEED_ENGINE_REV,
        )
        stage = None
        if reuse and reconciled_trs is not None:
            if key is not None:
                stage = load_stage(
                    out_dir, key, list(raw), total_samples, scratch.allocate, hooks.poll
                )
            if stage is None:
                drop_stage(out_dir)
                if has_stage:
                    raw_bytes = sum(4 * arr.size for arr in raw.values())
                    _require_scratch_space(
                        out_dir, durations, track_offsets, sr, already_bytes=raw_bytes
                    )
        if stage is None:
            stage = _run_stages(aligned, sr, raw_profiles, cfg, total_samples, scratch, hooks)
        if reconciled_trs is not None:
            hooks.step("Replacing room tone")
            beds = _load_track_room_tone_beds(project, live_tracks, sr)
            words_by_track = _aligned_words_by_track(reconciled_trs, starts_samples, sr)
            apply_off_speaker_room_tone_replacement(
                stage.tracks,
                words_by_track,
                sr,
                raw_tracks=aligned,
                profiles=raw_profiles,
                room_tone_beds=beds or None,
                couplings=stage.couplings,
                active_ranges_samples=active_ranges,
            )

        now = {t.id: stamped_sha256(p) for t, p in live_tracks}
        v2_now = _v2_state_digest(project, live_tracks, reconciled_trs)
        if _config_digest(cfg, now, offsets, sr, v2_digest=v2_now) != cfg_hash:
            raise CodedValueError(
                "A recording changed while bleed was being removed; approve or run it again",
                code="debleed_stale",
            )
        hooks.step("Writing audio")
        keep_stage = key is not None and room_tone_ahead(project, live_tracks, shas)

        def _release_done_track(tid: str) -> None:
            scratch.release(raw[tid])
            if not keep_stage:
                scratch.release(stage.tracks[tid])

        written = _write_debleed_outputs(
            project,
            live_tracks,
            raw,
            stage.tracks,
            starts_samples,
            shas,
            cfg_hash,
            stage.stage2_regime,
            sr,
            on_track_done=_release_done_track,
        )
        if keep_stage and key is not None:
            with release_stage_tracks(scratch.release):
                save_stage(out_dir, key, stage, hooks.poll)
    return stage.stage2_regime, written


def run_project_debleed(
    project: EpisodeProject,
    defaults: Mapping[str, Any] | None = None,
    *,
    force: bool = False,
) -> list[DebleedTrackOutcome]:
    """Run pre-compression acoustic de-bleed across all aligned dialogue tracks."""
    from podcast_mcp.engines.debleed_plan import apply_prepared_debleed, prepare_project_debleed

    prepare_project_debleed(project, defaults, force=force)
    return apply_prepared_debleed(project, defaults, force=force)

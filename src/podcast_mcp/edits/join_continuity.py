"""Perceptual join-continuity scoring for dialogue splices (FOSS, fail-closed).

Literature grounding (not PEAQ/POLQA parity):

- Unit-selection TTS join cost: spectral / MFCC / LSF / MCA distance across a
  concat (Vepa & King) - see ``join_cost_spectral``.
- Forensic multi-detector fusion (click, spectral flux, noise floor, F0, MFCC,
  bicoherence proxy, late-energy / RIR proxy).

Fail-closed: when unsure, verdict drifts toward review/fail. Not a human-ear
guarantee - disclaimer on every report.
"""

from __future__ import annotations

import logging
import tempfile
import wave
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audio_cache import (
    WAVEFORM_SAMPLE_RATE as WAVEFORM_SAMPLE_RATE,
)
from podcast_mcp.edits.audio_cache import (
    TrackAudioCache,
    build_track_audio_caches,
    composite_rms_cache,
    primary_track_recording,
    track_level_profile,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _CALIBRATE_MARGIN as _CALIBRATE_MARGIN,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _CALIBRATE_N as _CALIBRATE_N,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _DEFAULT_EDGE_TOLERANCE_MS as _DEFAULT_EDGE_TOLERANCE_MS,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _DEFAULT_SIDE_SEC as _DEFAULT_SIDE_SEC,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _DISCLAIMER,
    JoinBaseline,
    JoinContinuityConfig,
    JoinContinuityReport,
    JoinTarget,
    SplicePoints,
    Verdict,
    _clamp01,
    _edge_shifts,
    _inaudible_splice,
    _Placement,
    _sides,
    _verdict,
    score_splice_samples,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _ONSET_RAMP_DB as _ONSET_RAMP_DB,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _ONSET_RAMP_START_DB as _ONSET_RAMP_START_DB,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _ONSET_UNDER_VOICE_DB as _ONSET_UNDER_VOICE_DB,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _SHAPE_DETECTORS as _SHAPE_DETECTORS,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _click_hit as _click_hit,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _onset_hit as _onset_hit,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _rms as _rms,
)
from podcast_mcp.edits.join_continuity_scoring import (
    _spectral_audibility as _spectral_audibility,
)
from podcast_mcp.edits.join_cost_spectral import (
    SpliceSideFeatures,
    measure_splice_side_features,
)
from podcast_mcp.edits.join_detectors import DetectorHit
from podcast_mcp.edits.join_speech import find_speech_crossings
from podcast_mcp.edits.join_splice_dsp import (
    JoinBlendSpec,
    ResolvedJoin,
    abutting_splice_joins,
    apply_baseline_calibration,
    build_track_resolved_joins,
    compute_natural_baseline_p95,
    hires_pair_kwargs,
    load_hires_pair_for_paths,
    resolve_join_at,
    resolve_join_buffers,
    score_hires_pair,
    score_open_wav_pair,
)
from podcast_mcp.edits.recording_slices import (
    Samples,
    join_samples,
    once_per_recording,
    seed_join_window,
)
from podcast_mcp.engines.align import read_open_wav_mono_window
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.media_probe import audio_start_sec
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.process import DEVNULL, run
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.wav import open_wav

_CLICK_BATCH_SIZE = 16
_CLICK_RATE = 48000
_LOG = logging.getLogger(__name__)

_HighrateItem = tuple[SplicePoints, JoinBlendSpec | None, tuple[Path, Path]]
_NO_BASELINE = JoinBaseline()


@dataclass(frozen=True)
class ExistingJoinContext:
    """Shared per-track batch state for evaluating existing joins without redundant I/O."""

    samples: Samples | None = None
    baseline: JoinBaseline = _NO_BASELINE
    timeline: SessionTimeline | None = None
    resolved: ResolvedJoin | None = None
    click_score: Callable[..., float | None] | None = None


def _apply_calibration(
    risk: float,
    reasons: list[str],
    samples: Samples,
    cfg: JoinContinuityConfig,
    *,
    natural_p95: float | None = None,
    baseline_ready: bool = False,
) -> tuple[float, bool, float | None]:
    return apply_baseline_calibration(
        risk, reasons, samples, cfg, natural_p95, baseline_ready, _natural_baseline_p95
    )


def _natural_baseline_p95(samples: Samples, sr: int, config: JoinContinuityConfig) -> float | None:
    def score_mid(s: Samples, r: int, mid: int, c: JoinContinuityConfig) -> float:
        return _worst_placement(s, r, mid, mid, c, inaudible=False).risk

    return once_per_recording(
        samples, config, lambda: compute_natural_baseline_p95(samples, sr, config, score_mid)
    )


def _worst_placement(
    samples: Samples,
    sr: int,
    left_i: int,
    right_i: int,
    cfg: JoinContinuityConfig,
    *,
    inaudible: bool = True,
    blend: JoinBlendSpec | None = None,
    right_samples: Samples | None = None,
) -> _Placement:
    rs = samples if right_samples is None else right_samples
    side = max(8, int(cfg.side_sec * sr))
    left0, right0 = _sides(samples, left_i, right_i, side, right_samples=rs)
    quiet = _inaudible_splice(left0, right0, cfg) if inaudible else None
    if quiet is not None:
        return _Placement(0.0, [quiet], True, 0, 0)
    valid_base = left0.size >= 8 and right0.size >= 8
    shifts = _edge_shifts(cfg, sr)
    worst: _Placement | None = None
    left_sides: dict[int, SpliceSideFeatures] = {}
    right_sides: dict[int, SpliceSideFeatures] = {}
    is_pad = blend is not None and blend.is_pad_transition
    for dl in shifts:
        for dr in shifts:
            left, right = _sides(samples, left_i + dl, right_i + dr, side, right_samples=rs)
            if valid_base and (dl or dr) and (left.size < 8 or right.size < 8):
                continue
            side_pair = None
            if not is_pad and len(shifts) > 1 and left.size >= 8 and right.size >= 8:
                if dl not in left_sides:
                    left_sides[dl] = measure_splice_side_features(
                        left, sample_rate=sr, from_end=True
                    )
                if dr not in right_sides:
                    right_sides[dr] = measure_splice_side_features(
                        right, sample_rate=sr, from_end=False
                    )
                side_pair = (left_sides[dl], right_sides[dr])
            kwargs: dict[str, Any] = {"_splice_sides": side_pair}
            if blend is not None and blend.active:
                kwargs["_blend"] = blend
            risk, hits = score_splice_samples(left, right, sample_rate=sr, config=cfg, **kwargs)
            if worst is None or risk > worst.risk:
                worst = _Placement(risk, hits, False, dl, dr)
    assert worst is not None
    return worst


def _resolve_source_samples(
    project: EpisodeProject,
    track_id: str,
    sr: int,
    audio_caches: dict[str, TrackAudioCache] | None = None,
) -> np.ndarray:
    if audio_caches is None:
        # Both rates only where that keeps the summed recording for the batch.
        filled = primary_track_recording(project, track_id)[1] is not None
        audio_caches = build_track_audio_caches(project, [track_id]) if filled else {}
    cache = audio_caches.get(track_id)
    if cache is not None and cache.waveform.sample_rate == sr:
        return cache.waveform.samples
    path, fill_path = primary_track_recording(project, track_id)
    return composite_rms_cache(path, fill_path, sample_rate=sr).samples


def _splice_indices(points: SplicePoints, sr: int) -> tuple[int, int]:
    return int(max(0.0, points[0]) * sr), int(max(0.0, points[1]) * sr)


def _click_check_hires(
    project: EpisodeProject,
    track_id: str,
    points: SplicePoints,
    *,
    side_sec: float = 0.02,
    blend: JoinBlendSpec | None = None,
    paths: tuple[Path, Path] | None = None,
) -> float | None:
    primary, primary_fill = primary_track_recording(project, track_id)
    left_path, right_path = paths if paths is not None else (primary, primary)
    kw = hires_pair_kwargs(primary, primary_fill, left_path, right_path)
    return _score_single_highrate_window(left_path, points, side_sec=side_sec, blend=blend, **kw)


def _score_single_highrate_window(
    path: Path,
    points: SplicePoints,
    *,
    side_sec: float,
    blend: JoinBlendSpec | None = None,
    right_path: Path | None = None,
    fill_path: Path | None = None,
    right_fill_path: Any = ...,
) -> float | None:
    kw: dict[str, Any] = {"right_path": right_path, "fill_path": fill_path}
    if right_fill_path is not ...:
        kw["right_fill_path"] = right_fill_path
    try:
        left, right = load_hires_pair_for_paths(
            path, points, side_sec=side_sec, sample_rate=_CLICK_RATE, **kw
        )
    except Exception:  # pragma: no cover - decode failures
        _LOG.debug("High-rate click window decode failed for %s", path, exc_info=True)
        return None
    return score_hires_pair(left, right, side_sec=side_sec, sample_rate=_CLICK_RATE, blend=blend)


@contextmanager
def _highrate_click_scorer(
    path: Path,
    *,
    source_joins: Sequence[SplicePoints] = (),
    side_sec: float = 0.02,
    blends: dict[SplicePoints, JoinBlendSpec] | None = None,
    join_blends: Sequence[JoinBlendSpec] | None = None,
    fill_path: Path | None = None,
    join_paths: Sequence[tuple[Path, Path] | None] | None = None,
) -> Iterator[Callable[..., float | None]]:
    """Keep bounded WAV readers per source path and batch seeked windows for non-WAV joins."""
    blend_map = blends or {}
    if fill_path is not None:

        def score_filled(
            points: SplicePoints,
            blend: JoinBlendSpec | None = None,
            paths: tuple[Path, Path] | None = None,
        ) -> float | None:
            if paths is None and join_paths is not None:
                return None
            lpath, rpath = paths if paths is not None else (path, path)
            kw = hires_pair_kwargs(path, fill_path, lpath, rpath)
            return _score_single_highrate_window(
                lpath,
                points,
                side_sec=side_sec,
                blend=blend if blend is not None else blend_map.get(points),
                **kw,
            )

        yield score_filled
        return
    path_pairs: list[tuple[Path, Path] | None] = (
        list(join_paths) if join_paths is not None else [(path, path)] * len(source_joins)
    )
    unique_paths = list(
        dict.fromkeys([p for pair in path_pairs if pair is not None for p in pair] or [path])
    )
    with ExitStack() as stack:
        wav_readers: dict[Path, Any] = {}
        for p in unique_paths:
            try:
                reader = stack.enter_context(open_wav(p))
                probe, _ = read_open_wav_mono_window(
                    reader, start_sec=0.0, duration_sec=0.001, out_rate=_CLICK_RATE
                )
                if probe.size:
                    wav_readers[p] = reader
            except (OSError, wave.Error):
                continue

        resolved_blends = (
            list(join_blends)
            if join_blends is not None
            else [blend_map.get(p) for p in source_joins]
        )
        pending: list[_HighrateItem] = [
            (pts, bld, pair)
            for pts, bld, pair in zip(source_joins, resolved_blends, path_pairs, strict=True)
            if pair is not None and (pair[0] not in wav_readers or pair[1] not in wav_readers)
        ]
        batch_scores = _score_highrate_batch_items(pending, side_sec=side_sec) if pending else {}
        legacy_scores = (
            {pts: val for (pts, _, _), val in batch_scores.items()} if join_blends is None else {}
        )

        def score_join(
            points: SplicePoints,
            blend: JoinBlendSpec | None = None,
            paths: tuple[Path, Path] | None = None,
        ) -> float | None:
            if paths is None and join_paths is not None:
                return None
            lpath, rpath = paths if paths is not None else (path, path)
            resolved = blend if blend is not None else blend_map.get(points)
            if lpath in wav_readers and rpath in wav_readers:
                return score_open_wav_pair(
                    wav_readers[lpath],
                    wav_readers[rpath],
                    points,
                    side_sec=side_sec,
                    sample_rate=_CLICK_RATE,
                    blend=resolved,
                )
            key = (points, resolved, (lpath, rpath))
            if key in batch_scores:
                return batch_scores[key]
            if paths is None and points in legacy_scores:
                return legacy_scores[points]
            kw: dict[str, Any] = {}
            if resolved is not None and resolved.active:
                kw["blend"] = resolved
            if rpath != lpath:
                kw["right_path"] = rpath
            return _score_single_highrate_window(lpath, points, side_sec=side_sec, **kw)

        yield score_join


def _score_highrate_batch_items(
    items: Sequence[_HighrateItem],
    *,
    side_sec: float,
) -> dict[_HighrateItem, float | None]:
    """One ffmpeg run per batch of ``(points, blend, (left_path, right_path))`` joins."""
    scores: dict[_HighrateItem, float | None] = {}
    lead_cache: dict[Path, float] = {}
    for offset in range(0, len(items), _CLICK_BATCH_SIZE):
        batch = items[offset : offset + _CLICK_BATCH_SIZE]
        try:
            with tempfile.TemporaryDirectory(prefix="join-click-") as temp:
                outputs = [
                    (Path(temp) / f"{i}_left.f32le", Path(temp) / f"{i}_right.f32le")
                    for i in range(len(batch))
                ]
                command = [resolve_ffmpeg(), "-v", "error", "-y"]
                seeks: list[MediaSeek] = []
                for (left_end, right_start), _, (lpath, rpath) in batch:
                    for p, start in ((lpath, left_end - side_sec), (rpath, right_start)):
                        if p not in lead_cache:
                            lead_cache[p] = audio_start_sec(p)
                        seek = MediaSeek.at(max(0.0, start), lead_sec=lead_cache[p])
                        seeks.append(seek)
                        command.extend([*seek.input_args(), "-i", str(p)])
                for i, (left_out, right_out) in enumerate(outputs):
                    for k, output in ((2 * i, left_out), (2 * i + 1, right_out)):
                        command.extend(
                            [
                                "-map",
                                f"{k}:a:0",
                                *seeks[k].output_args(max(0.1, side_sec)),
                                "-ac",
                                "1",
                                "-ar",
                                str(_CLICK_RATE),
                                "-f",
                                "f32le",
                                str(output),
                            ]
                        )
                run(command, stderr=DEVNULL, check=True)
                for key, (left_out, right_out) in zip(batch, outputs, strict=True):
                    left = np.fromfile(left_out, dtype=np.float32)
                    right = np.fromfile(right_out, dtype=np.float32)
                    scores[key] = score_hires_pair(
                        left, right, side_sec=side_sec, sample_rate=_CLICK_RATE, blend=key[1]
                    )
        except Exception as exc:
            _LOG.debug("high-rate click batch failed at offset %d: %s", offset, exc)
            for key in batch:
                join, blend, (lpath, rpath) = key
                kw: dict[str, Any] = {}
                if blend is not None and blend.active:
                    kw["blend"] = blend
                if rpath != lpath:
                    kw["right_path"] = rpath
                scores[key] = _score_single_highrate_window(lpath, join, side_sec=side_sec, **kw)
    return scores


def _score_highrate_batches(
    path: Path,
    source_joins: Sequence[SplicePoints],
    *,
    side_sec: float,
    blends: dict[SplicePoints, JoinBlendSpec] | None = None,
) -> dict[SplicePoints, float | None]:
    """One ffmpeg run per batch of joins, two seeked side windows per join."""
    blend_map = blends or {}
    items: list[_HighrateItem] = [(pts, blend_map.get(pts), (path, path)) for pts in source_joins]
    return {
        pts: val
        for (pts, _, _), val in _score_highrate_batch_items(items, side_sec=side_sec).items()
    }


def _maybe_ranker(
    report: JoinContinuityReport, *, artifacts_dir: Path | None = None
) -> JoinContinuityReport:
    try:
        from pathlib import Path as _Path

        from podcast_mcp.edits.join_ranker import apply_ranker_to_report, default_ranker_path

        path = default_ranker_path(artifacts_dir) if artifacts_dir else None
        if path is None or not _Path(path).is_file():
            return report
        return apply_ranker_to_report(report, model_path=_Path(path))
    except Exception:  # pragma: no cover
        _LOG.debug("Join ranker failed; keeping heuristic score", exc_info=True)
        return report


def _finalize(
    target: JoinTarget,
    *,
    risk: float,
    hits: list[DetectorHit],
    samples: Samples,
    cfg: JoinContinuityConfig,
    extra_reasons: list[str] | None = None,
    artifacts_dir: Path | None = None,
    baseline: JoinBaseline = _NO_BASELINE,
) -> JoinContinuityReport:
    reasons: list[str] = list(extra_reasons or [])
    risk, calibrated, natural = _apply_calibration(
        risk,
        reasons,
        samples,
        cfg,
        natural_p95=baseline.natural_p95,
        baseline_ready=baseline.ready,
    )
    verdict, vreasons, risk = _verdict(risk, cfg, hits)
    reasons.extend(vreasons)
    for h in hits:
        if h.score >= 0.65:
            reasons.append(f"{h.name}={h.score:.2f}")
    report = JoinContinuityReport(
        track_id=target.track_id,
        mode=target.mode,
        join_sec=float(target.join_sec),
        timebase=target.timebase,
        risk=risk,
        invisibility=_clamp01(1.0 - risk),
        verdict=verdict,
        reasons=reasons,
        detectors=hits,
        calibrated=calibrated,
        natural_p95=natural,
        side_sec=cfg.side_sec,
        disclaimer=_DISCLAIMER,
    )
    return _maybe_ranker(report, artifacts_dir=artifacts_dir)


def assess_existing_join(
    project: EpisodeProject,
    track_id: str,
    join_sec: float,
    *,
    timebase: Literal["source", "timeline"] = "timeline",
    config: JoinContinuityConfig | None = None,
    defaults: EffectiveConfig,
) -> JoinContinuityReport:
    return _assess_existing_join(
        project, track_id, join_sec, timebase=timebase, config=config, defaults=defaults
    )


def _assess_existing_join(
    project: EpisodeProject,
    track_id: str,
    join_sec: float,
    *,
    timebase: Literal["source", "timeline"],
    config: JoinContinuityConfig | None,
    defaults: EffectiveConfig,
    context: ExistingJoinContext | None = None,
) -> JoinContinuityReport:
    ctx = context or ExistingJoinContext()
    cfg = config or JoinContinuityConfig.from_defaults(defaults)
    samples = ctx.samples
    info = ctx.resolved
    if samples is None:
        # First: an unmeasured profile decodes the recording, which join_samples then reuses.
        cfg = cfg.at_levels(track_level_profile(project, track_id))
        seed: tuple[float, float] | None = None
        if info is None:
            try:
                info = resolve_join_at(
                    project, track_id, join_sec, timebase=timebase, timeline=ctx.timeline
                )
            except (ValueError, KeyError):
                info = None
        if info is not None and info.points:
            lo_pt, hi_pt = min(info.points), max(info.points)
            margin = cfg.side_sec + 0.15
            seed = (
                (lo_pt - margin, hi_pt + margin)
                if hi_pt - lo_pt <= 15.0
                else (info.points[0] - margin, info.points[0] + margin)
            )
        with seed_join_window(seed):
            samples = join_samples(project, track_id, cfg.sample_rate, _resolve_source_samples)
    if info is None:
        info = resolve_join_at(
            project, track_id, join_sec, timebase=timebase, timeline=ctx.timeline
        )
    points, blend = info.points, info.blend
    left_samples, right_samples, paths = resolve_join_buffers(
        project, track_id, info, samples, cfg.sample_rate
    )
    left_i, right_i = _splice_indices(points, cfg.sample_rate)
    wp_kw: dict[str, Any] = {"blend": blend}
    if right_samples is not left_samples:
        wp_kw["right_samples"] = right_samples
    worst = _worst_placement(left_samples, cfg.sample_rate, left_i, right_i, cfg, **wp_kw)
    reasons = worst.reasons(cfg, cfg.sample_rate)
    risk, hits = worst.risk, worst.hits
    eval_cfg = replace(cfg, calibrate=False) if blend.is_pad_transition else cfg
    missing_source = paths is None and (info.left_source_id or info.right_source_id) is not None
    if not worst.inaudible and not missing_source:
        spike = (
            ctx.click_score(points, blend, paths)
            if ctx.click_score is not None
            else _click_check_hires(project, track_id, points, blend=blend, paths=paths)
            if paths is not None
            else _click_check_hires(project, track_id, points, blend=blend)
        )
        if spike is not None and spike > 12.0:  # pragma: no branch
            hits.append(
                DetectorHit(
                    "click_hires",
                    _clamp01(spike / 24.0),
                    cfg.weight_click,
                    {"spike_over_rms": round(spike, 4)},
                )
            )
            wsum = sum(h.weight for h in hits) or 1.0
            risk = sum(h.score * h.weight for h in hits) / wsum
    return _finalize(
        JoinTarget(
            track_id=track_id,
            mode="existing_join",
            join_sec=float(join_sec),
            timebase=timebase,
        ),
        risk=risk,
        hits=hits,
        samples=samples,
        cfg=eval_cfg,
        extra_reasons=reasons,
        artifacts_dir=project.artifacts_dir(),
        baseline=ctx.baseline,
    )


def assess_project_joins(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    config: JoinContinuityConfig | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    cfg = config or JoinContinuityConfig.from_defaults(defaults)
    tids = [track_id] if track_id else dialogue_track_ids(project)
    reports: list[dict[str, Any]] = []
    worst: dict[str, Any] | None = None
    timeline = SessionTimeline(project)
    for tid in tids:
        joins = abutting_splice_joins(clips_for_track(project, tid))
        if not joins:
            continue
        samples = _resolve_source_samples(project, tid, cfg.sample_rate)
        track_cfg = cfg.at_levels(track_level_profile(project, tid))
        natural_p95 = (
            _natural_baseline_p95(samples, cfg.sample_rate, track_cfg) if cfg.calibrate else None
        )
        resolved_joins = build_track_resolved_joins(project, tid, joins, samples, cfg.sample_rate)
        crossings = find_speech_crossings(
            project,
            tid,
            joins,
            samples=samples,
            sample_rate=cfg.sample_rate,
            voice_floor_db=track_cfg.voice_floor_db,
        )
        audio_path, primary_fill = primary_track_recording(project, tid)
        with _highrate_click_scorer(
            audio_path,
            source_joins=[r.points for r in resolved_joins],
            join_blends=[r.blend for r in resolved_joins],
            join_paths=[r.paths for r in resolved_joins],
            fill_path=primary_fill,
        ) as click_score:
            for (prev, cur), info in zip(joins, resolved_joins, strict=True):
                join_t = float(cur.timeline_start)
                rep = _assess_existing_join(
                    project,
                    tid,
                    join_t,
                    timebase="timeline",
                    config=track_cfg,
                    defaults=defaults,
                    context=ExistingJoinContext(
                        samples=samples,
                        baseline=JoinBaseline(natural_p95=natural_p95, ready=True),
                        timeline=timeline,
                        resolved=info,
                        click_score=click_score,
                    ),
                )
                d = rep.to_dict()
                d["source_gap_sec"] = (
                    round(abs(info.points[1] - info.points[0]), 4)
                    if prev.source_id == cur.source_id
                    else None
                )
                d["speech"] = [
                    c.to_dict() for c in crossings if abs(c.join_timeline_sec - join_t) <= 1e-6
                ]
                # Continuity detectors score the splice's texture; a cut through the
                # track's own voice is a defect whatever they say, so such a row never passes.
                if d["speech"] and d["verdict"] == "pass":
                    d["verdict"] = "review"
                    d["reasons"] = [
                        *d["reasons"],
                        "voiced speech cut through this join (see speech); never a pass",
                    ]
                reports.append(d)
                if worst is None or d["risk"] > worst["risk"]:
                    worst = d
    fails = [r for r in reports if r["verdict"] == "fail"]
    reviews = [r for r in reports if r["verdict"] == "review"]
    return {
        "join_count": len(reports),
        "fail_count": len(fails),
        "review_count": len(reviews),
        "pass_count": len(reports) - len(fails) - len(reviews),
        "speech_cross_count": sum(len(r["speech"]) for r in reports),
        "worst": worst,
        "joins": reports,
        "disclaimer": _DISCLAIMER,
    }


__all__ = [
    "ExistingJoinContext",
    "JoinBaseline",
    "JoinContinuityConfig",
    "JoinContinuityReport",
    "JoinTarget",
    "SplicePoints",
    "Verdict",
    "assess_existing_join",
    "assess_project_joins",
    "score_splice_samples",
]

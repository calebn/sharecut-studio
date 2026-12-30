"""Compact per-track acoustics, LevelProfile calibration, energy contour, and window join QA."""

from __future__ import annotations

import logging
import math
import wave
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audio_cache import (
    WAVEFORM_SAMPLE_RATE,
    primary_track_recording,
    source_gate_fill_path,
    track_level_profile,
)
from podcast_mcp.edits.audition_timeline import word_boundary_pieces
from podcast_mcp.edits.join_continuity import (
    ExistingJoinContext,
    JoinBaseline,
    JoinContinuityConfig,
    _assess_existing_join,
    _highrate_click_scorer,
    _natural_baseline_p95,
    _resolve_source_samples,
)
from podcast_mcp.edits.join_splice_dsp import abutting_splice_joins, build_track_resolved_joins
from podcast_mcp.engines.align import read_open_wav_mono_window
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.session_timeline import SessionTimeline, clip_source_to_timeline_shift
from podcast_mcp.engines.stem_activity import SpeechActivity
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db, rms_db
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.tracks import recording_audio_path
from podcast_mcp.util.wav import open_wav

log = logging.getLogger(__name__)

CONTOUR_FRAME_STRIDE = 3
CONTOUR_FALLBACK_STEP_SEC = 0.1
MAX_CONTOUR_BUCKETS = 600
MAX_ACOUSTICS_WINDOW_SEC = 60.0
_JOIN_GAP_SKIP_PREFIX = "timeline window is not a single source span"
_SPEECH_CROSSING_REASON = "voiced speech cut through this join (see speech); never a pass"

_AUDIO_READ_ERRORS = (
    OSError,
    CodedKeyError,
    CodedValueError,
    ValueError,
    wave.Error,
    EOFError,
    SubprocessError,
)


def _finite_round(value: Any, digits: int = 2) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return round(fval, digits) if math.isfinite(fval) else None


def _safe_level_profile(project: EpisodeProject, track_id: str) -> LevelProfile | None:
    try:
        return track_level_profile(project, track_id)
    except _AUDIO_READ_ERRORS:
        log.debug("LevelProfile unavailable for audition track %s", track_id, exc_info=True)
        return None


def _level_profile_summary(
    profile: LevelProfile, rms_level_db: float | None
) -> dict[str, float | None]:
    speech_db = _finite_round(profile.speech_db, 2)
    room_db = _finite_round(profile.room_db, 2)
    floor_db = _finite_round(profile.audibility_floor_db, 2)
    margin_db: float | None = None
    if rms_level_db is not None and floor_db is not None:
        margin_db = round(rms_level_db - floor_db, 2)
    return {
        "speech_db": speech_db,
        "room_db": room_db,
        "audibility_floor_db": floor_db,
        "floor_margin_db": margin_db,
    }


def _quantize_db_series(values: Sequence[float], *, stride: int = 1) -> list[int | None]:
    out: list[int | None] = []
    for i in range(0, len(values), stride):
        if len(out) >= MAX_CONTOUR_BUCKETS:
            break
        chunk = [float(v) for v in values[i : i + stride] if math.isfinite(float(v))]
        out.append(round(sum(chunk) / len(chunk)) if chunk else None)
    return out


def _contour_from_activity(activity: SpeechActivity | None) -> dict[str, Any] | None:
    if not activity or activity.get("status") != "measured":
        return None
    rms_dbfs = activity.get("rms_dbfs")
    frame_sec = activity.get("frame_sec")
    start_sec = activity.get("start_sec")
    if (
        not isinstance(rms_dbfs, list)
        or not rms_dbfs
        or not isinstance(frame_sec, (int, float))
        or not isinstance(start_sec, (int, float))
    ):
        return None
    return {
        "step_sec": round(float(frame_sec) * CONTOUR_FRAME_STRIDE, 4),
        "start_sec": round(float(start_sec), 4),
        "levels_db": _quantize_db_series(rms_dbfs, stride=CONTOUR_FRAME_STRIDE),
    }


def _read_placed_source_window(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_id: str,
    timeline_start: float,
    timeline_end: float,
) -> tuple[np.ndarray, int] | None:
    """Project all overlapping placed clip pieces onto one zero-filled timeline-clock buffer."""
    span = timeline_end - timeline_start
    if span <= 0.0 or span > MAX_ACOUSTICS_WINDOW_SEC:
        return None
    sr = WAVEFORM_SAMPLE_RATE
    total_frames = max(1, round(span * sr))
    buf = np.zeros(total_frames, dtype=np.float64)
    any_audio = False
    for source_id, piece in word_boundary_pieces(project, timeline, track_id):
        tl_a = max(timeline_start, float(piece.timeline_start))
        tl_b = min(timeline_end, float(piece.timeline_end))
        dur = tl_b - tl_a
        if dur <= SPAN_EPS_S:
            continue
        try:
            audio_path = recording_audio_path(project, track_id, source_id, from_project=True)
        except _AUDIO_READ_ERRORS:
            continue
        if not audio_path.exists() or audio_path.suffix.lower() != ".wav":
            continue
        shift = clip_source_to_timeline_shift(piece)
        src_start = max(0.0, tl_a - shift)
        try:
            with open_wav(audio_path) as wf:
                if wf.getframerate() <= 0:
                    continue
                seg, _ = read_open_wav_mono_window(
                    wf, start_sec=src_start, duration_sec=dur, out_rate=sr
                )
        except _AUDIO_READ_ERRORS:
            log.debug(
                "Source window read failed for track %s (%s)", track_id, source_id, exc_info=True
            )
            continue
        if seg.size == 0:
            continue
        dst_start = max(0, round((tl_a - timeline_start) * sr))
        dst_end = min(total_frames, dst_start + seg.size)
        if dst_end > dst_start:
            buf[dst_start:dst_end] = seg[: dst_end - dst_start]
            any_audio = True
    return (buf, sr) if any_audio else None


def _contour_from_samples(
    samples: np.ndarray, sample_rate: int, timeline_start: float
) -> dict[str, Any] | None:
    frame_len = max(1, round(sample_rate * CONTOUR_FALLBACK_STEP_SEC))
    levels = frame_rms_db(samples, frame_len, frame_len, floor_db=DIGITAL_SILENCE_DB)
    if levels.size == 0:
        return None
    return {
        "step_sec": CONTOUR_FALLBACK_STEP_SEC,
        "start_sec": round(float(timeline_start), 4),
        "levels_db": _quantize_db_series(levels.tolist(), stride=1),
    }


def _fallback_acoustics_from_source(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_id: str,
    *,
    activity: SpeechActivity | None,
    timeline_start: float,
    timeline_end: float,
    include_contour: bool,
) -> dict[str, Any] | None:
    loaded = _read_placed_source_window(project, timeline, track_id, timeline_start, timeline_end)
    if loaded is None:
        return None
    samples, sr = loaded
    level_rms = _finite_round(rms_db(samples), 2)
    peak_amp = float(np.max(np.abs(samples))) if samples.size else 0.0
    level_peak = _finite_round(20.0 * math.log10(peak_amp), 2) if peak_amp > 0.0 else None
    crest = (
        round(level_peak - level_rms, 2)
        if level_peak is not None and level_rms is not None
        else None
    )
    acoustics: dict[str, Any] = {
        "rms_level_db": level_rms,
        "peak_level_db": level_peak,
        "crest_factor": crest,
        "dynamic_range_db": None,
        "hum_detected": False,
    }
    profile = _safe_level_profile(project, track_id)
    if profile is not None:
        acoustics["level_profile"] = _level_profile_summary(profile, level_rms)
    if include_contour:
        contour = _contour_from_activity(activity) or _contour_from_samples(
            samples, sr, timeline_start
        )
        if contour is not None:
            acoustics["energy_contour"] = contour
    return acoustics


def _compact_track_acoustics(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_id: str,
    dsp_row: Mapping[str, Any],
    *,
    activity: SpeechActivity | None,
    timeline_start: float,
    timeline_end: float,
    include_contour: bool,
) -> dict[str, Any]:
    astats = dsp_row.get("astats") or {}
    hum = dsp_row.get("hum") or {}
    level_rms = _finite_round(astats.get("rms_level_db"), 2)
    acoustics: dict[str, Any] = {
        "rms_level_db": level_rms,
        "peak_level_db": _finite_round(astats.get("peak_level_db"), 2),
        "crest_factor": _finite_round(astats.get("crest_factor"), 2),
        "dynamic_range_db": _finite_round(astats.get("dynamic_range_db"), 2),
        "hum_detected": bool(hum.get("hum_detected", False)),
    }
    if "hum_db" in hum:
        acoustics["hum_db"] = _finite_round(hum.get("hum_db"), 2)
        acoustics["hum_prominence_db"] = _finite_round(hum.get("prominence_db"), 2)
    profile = _safe_level_profile(project, track_id)
    if profile is not None:
        acoustics["level_profile"] = _level_profile_summary(profile, level_rms)
    if include_contour:
        contour = _contour_from_activity(activity)
        if contour is None:
            loaded = _read_placed_source_window(
                project, timeline, track_id, timeline_start, timeline_end
            )
            if loaded is not None:
                contour = _contour_from_samples(loaded[0], loaded[1], timeline_start)
        if contour is not None:
            acoustics["energy_contour"] = contour
    return acoustics


def _speech_crossing_joins(hypotheses: Sequence[Mapping[str, Any]]) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for hyp in hypotheses:
        if hyp.get("code") != "speech_crosses_cut":
            continue
        ev = hyp.get("evidence") or {}
        tid = ev.get("track_id")
        jsec = ev.get("join_timeline_sec")
        if isinstance(tid, str) and isinstance(jsec, (int, float)):
            out.append((tid, float(jsec)))
    return out


def _window_join_continuity(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_ids: Sequence[str],
    timeline_start: float,
    timeline_end: float,
    *,
    speech_joins: Sequence[tuple[str, float]],
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    cfg = JoinContinuityConfig.from_defaults(defaults)
    rows: list[tuple[float, int, dict[str, Any]]] = []
    for track_rank, tid in enumerate(track_ids):
        joins = abutting_splice_joins(clips_for_track(project, tid))
        in_window = [
            (prev, cur)
            for prev, cur in joins
            if timeline_start - SPAN_EPS_S <= float(cur.timeline_start) <= timeline_end + SPAN_EPS_S
        ]
        if not in_window:
            continue
        try:
            samples = _resolve_source_samples(project, tid, cfg.sample_rate)
            track_cfg = cfg.at_levels(track_level_profile(project, tid))
            natural_p95 = (
                _natural_baseline_p95(samples, cfg.sample_rate, track_cfg)
                if cfg.calibrate
                else None
            )
            resolved_joins = build_track_resolved_joins(
                project, tid, in_window, samples, cfg.sample_rate
            )
            audio_path, primary_fill = primary_track_recording(project, tid)
            with _highrate_click_scorer(
                audio_path,
                source_joins=[r.points for r in resolved_joins],
                join_blends=[r.blend for r in resolved_joins],
                join_paths=[r.paths for r in resolved_joins],
                fill_path=primary_fill,
            ) as click_score:
                for (_prev, cur), info in zip(in_window, resolved_joins, strict=True):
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
                    verdict = rep.verdict
                    reasons = list(rep.reasons)
                    has_speech_crossing = any(
                        s_tid == tid and abs(s_sec - join_t) <= 1e-6
                        for s_tid, s_sec in speech_joins
                    )
                    if has_speech_crossing and verdict == "pass":
                        verdict = "review"
                        reasons.append(_SPEECH_CROSSING_REASON)
                    gate_fill_active = (
                        source_gate_fill_path(project, tid, info.left_source_id) is not None
                        or source_gate_fill_path(project, tid, info.right_source_id) is not None
                    )
                    row: dict[str, Any] = {
                        "track_id": tid,
                        "join_sec": round(join_t, 4),
                        "verdict": verdict,
                        "risk": round(rep.risk, 4),
                        "invisibility": round(rep.invisibility, 4),
                        "reasons": reasons,
                        "join_in_mode": info.blend.join_in_mode,
                        "fade_out_ms": round(info.blend.fade_out_ms, 2),
                        "fade_in_ms": round(info.blend.fade_in_ms, 2),
                        "gate_fill_active": gate_fill_active,
                    }
                    by_name = {hit.name: hit for hit in rep.detectors}
                    click_hit = by_name.get("click")
                    if click_hit and "spike_over_rms" in click_hit.detail:
                        row["click_spike_over_rms"] = round(
                            float(click_hit.detail["spike_over_rms"]), 4
                        )
                    hires_hit = by_name.get("click_hires")
                    if hires_hit and "spike_over_rms" in hires_hit.detail:
                        row["click_hires_spike_over_rms"] = round(
                            float(hires_hit.detail["spike_over_rms"]), 4
                        )
                    level_hit = by_name.get("level_jump")
                    if level_hit and "jump_db" in level_hit.detail:
                        row["level_jump_db"] = round(float(level_hit.detail["jump_db"]), 3)
                    if rep.noise_floor_db is not None and math.isfinite(rep.noise_floor_db):
                        row["noise_floor_db"] = round(rep.noise_floor_db, 2)
                    nf_hit = by_name.get("noise_floor")
                    if nf_hit and "floor_delta_db" in nf_hit.detail:
                        row["floor_delta_db"] = round(float(nf_hit.detail["floor_delta_db"]), 3)
                    rows.append((join_t, track_rank, row))
        except _AUDIO_READ_ERRORS:
            log.debug("Join continuity unavailable for audition track %s", tid, exc_info=True)
            continue
    rows.sort(key=lambda item: (item[0], item[1]))
    return [row for _, _, row in rows]


def attach_audition_acoustics(
    out: dict[str, Any],
    project: EpisodeProject,
    timeline: SessionTimeline,
    dsp: Sequence[Mapping[str, Any]],
    activity: Mapping[str, SpeechActivity],
    *,
    include_dsp: bool,
    defaults: EffectiveConfig,
) -> None:
    """Attach compact per-track acoustics (and full/visual energy contour + join QA) to ``out``."""
    if not include_dsp:
        return
    tracks_out: Sequence[dict[str, Any]] = out["tracks"]
    timeline_start = float(out["timeline_start"])
    timeline_end = float(out["timeline_end"])
    detail = str(out["detail"])
    dsp_by_track = {str(row["track_id"]): row for row in dsp if "track_id" in row}
    include_contour = detail != "summary"
    for track_row in tracks_out:
        tid = str(track_row["track_id"])
        dsp_row = dsp_by_track.get(tid)
        if dsp_row is None:
            continue
        if dsp_row.get("dsp_unavailable"):
            reason = str(dsp_row.get("reason") or "")
            if reason.startswith(_JOIN_GAP_SKIP_PREFIX):
                fallback = _fallback_acoustics_from_source(
                    project,
                    timeline,
                    tid,
                    activity=activity.get(tid),
                    timeline_start=timeline_start,
                    timeline_end=timeline_end,
                    include_contour=include_contour,
                )
                if fallback is not None:
                    track_row["acoustics"] = fallback
            continue
        track_row["acoustics"] = _compact_track_acoustics(
            project,
            timeline,
            tid,
            dsp_row,
            activity=activity.get(tid),
            timeline_start=timeline_start,
            timeline_end=timeline_end,
            include_contour=include_contour,
        )
    if detail != "summary":
        track_ids = [str(row["track_id"]) for row in tracks_out]
        out["join_continuity"] = _window_join_continuity(
            project,
            timeline,
            track_ids,
            timeline_start,
            timeline_end,
            speech_joins=_speech_crossing_joins(out.get("hypotheses") or ()),
            defaults=defaults,
        )


__all__ = [
    "CONTOUR_FALLBACK_STEP_SEC",
    "CONTOUR_FRAME_STRIDE",
    "MAX_CONTOUR_BUCKETS",
    "WAVEFORM_SAMPLE_RATE",
    "attach_audition_acoustics",
]

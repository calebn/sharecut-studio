"""Heuristic Analyze tuning suggestions and track acoustic evidence extraction."""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.effects.presets import resolve_presets
from podcast_mcp.engines.asr_options import AsrOptions
from podcast_mcp.engines.asr_silence import DIGITAL_SILENCE_LSB, PEAK_BLOCK_SEC
from podcast_mcp.engines.audio_audit import CLIPPING_PEAK_LEVEL_DB, clipping_indicated
from podcast_mcp.engines.health_diagnostics import (
    DIGITAL_SILENCE_VAD_RATIO,
    NOISE_FLOOR_UNDER_VOICE_DB,
)
from podcast_mcp.pipeline.meta import PARAM_FIELDS, set_by_path
from podcast_mcp.services.pipeline.config_results import PipelineTuning, Reason, TrackRow
from podcast_mcp.util.dicts import get_by_path
from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task

ANALYZE_CANCELLED = "Analyze cancelled"


def _reason(
    code: str,
    message: str,
    evidence: dict[str, Any],
    *,
    track_id: str | None = None,
    suggested_skip_steps: list[str] | None = None,
) -> Reason:
    """One Analyze reason: what was found, why (``evidence``: measured values + thresholds)."""
    out: Reason = {"code": code, "message": message, "evidence": evidence}
    if track_id is not None:
        out["track_id"] = track_id
    if suggested_skip_steps is not None:
        out["suggested_skip_steps"] = suggested_skip_steps
    return out


def _track_evidence(row: dict[str, Any]) -> TrackRow:
    """Per-track numbers from one ``analyze_cleanup`` row (kept even when no reason fires)."""
    health = row.get("health") or {}
    hum_val = health.get("hum")
    hum: dict[str, Any] = hum_val if isinstance(hum_val, dict) else {}
    gate = row.get("gate_analysis") or {}
    return {
        "track_id": row.get("track_id", "?"),
        "noise_floor_db": health.get("noise_floor_db"),
        "peak_level_db": health.get("peak_level_db"),
        "rms_level_db": health.get("rms_level_db"),
        "flat_factor": health.get("flat_factor"),
        "dynamic_range_db": health.get("dynamic_range_db"),
        "hum_detected": bool(hum.get("hum_detected")),
        "gate_risk": gate.get("risk"),
        "gate_issue_count": len(gate.get("issues") or []),
        "bleed_ratio": row.get("bleed_ratio"),
    }


def _track_silence_fraction(project: Any, track_id: str) -> tuple[Path, float] | str:
    """Digital-silence fraction for one dialogue track's source audio.

    Returns ``(path, fraction)``, or a skip reason (``missing_audio`` /
    ``decode_failed``) so callers can report it.
    """
    from podcast_mcp.engines.asr_silence import digital_silence_fraction
    from podcast_mcp.util.tracks import track_audio_path

    try:
        path = track_audio_path(project, track_id)
    except ValueError:
        return "missing_audio"
    if not path.is_file():
        return "missing_audio"
    frac = digital_silence_fraction(path)
    if frac is None:
        return "decode_failed"
    return path, frac


def _dialogue_silence_fractions(
    project: Any, *, cancel_check: Callable[[], bool] | None = None
) -> tuple[dict[str, tuple[Path, float]], dict[str, str]]:
    """Digital-silence fraction of each dialogue track's source audio.

    Returns ``(measured, skipped)``: ``skipped`` maps a track id to why it was not
    measured (``missing_audio`` or ``decode_failed``) so callers can report it.
    ``cancel_check`` is polled before each track (``CancelledProgress``).
    """
    from podcast_mcp.util.tracks import dialogue_track_ids

    measured: dict[str, tuple[Path, float]] = {}
    skipped: dict[str, str] = {}
    ids = dialogue_track_ids(project)
    with resolve_progress_task(
        "analyze_silence", "Scanning dialogue for digital silence", total=len(ids) or None
    ) as task:
        for done, tid in enumerate(ids, start=1):
            raise_if_cancel_requested(cancel_check, ANALYZE_CANCELLED)
            outcome = _track_silence_fraction(project, tid)
            if isinstance(outcome, str):
                skipped[tid] = outcome
            else:
                measured[tid] = outcome
            task.advance(1, message=f"Scanned {tid} ({done}/{len(ids)})")
    return measured, skipped


def _measure_analyze_inputs(
    project: Any,
    *,
    policy: Any,
    defaults: EffectiveConfig,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[dict[str, Any], dict[str, tuple[Path, float]], dict[str, str]]:
    """Run health analysis then digital-silence scanning as named Analyze phases."""
    from podcast_mcp.engines.audio_audit import analyze_cleanup
    from podcast_mcp.services.pipeline import config as config_mod

    with resolve_progress_task("pipeline_analyze", "Analyzing audio", prefer_parent=True) as task:
        task.set_phase("health", "Measuring track health…")
        with task.child("analyze_health", "Measuring track health"):
            report = analyze_cleanup(
                project, policy=policy, defaults=defaults, cancel_check=cancel_check
            )
        task.set_phase("digital_silence", "Scanning dialogue for digital silence…")
        silence, skipped = config_mod._dialogue_silence_fractions(
            project, cancel_check=cancel_check
        )
    return report, silence, skipped


def _apply_hum_and_noise_floor(
    tid: str,
    health: dict[str, Any],
    presets: dict[str, Any],
    effects: dict[str, Any],
    reasons: list[Reason],
) -> None:
    hum_val = health.get("hum")
    hum: dict[str, Any] = hum_val if isinstance(hum_val, dict) else {}
    if hum.get("hum_detected"):
        reasons.append(
            _reason(
                "hum",
                (
                    f"{tid}: mains hum detected - prefer noise_reduction / higher HPF; "
                    f"{hum.get('recommendation') or ''}"
                ).strip(),
                {
                    "dominant_frequency": hum.get("dominant_frequency"),
                    "energy_ratios": hum.get("energy_ratios"),
                    "threshold_ratio": hum.get("threshold_ratio"),
                },
                track_id=tid,
            )
        )
        if "noise_reduction" not in effects:
            effects["noise_reduction"] = copy.deepcopy(presets["noise_reduction"])

    noise_floor = health.get("noise_floor_db")
    voice = health.get("voice_db")
    if (
        isinstance(noise_floor, (int, float))
        and isinstance(voice, (int, float))
        and noise_floor > voice - NOISE_FLOOR_UNDER_VOICE_DB
    ):
        reasons.append(
            _reason(
                "noise_floor",
                (
                    f"{tid}: elevated noise floor ({noise_floor} dB) - "
                    "consider noise_reduction or rnnoise preset"
                ),
                {
                    "noise_floor_db": noise_floor,
                    "voice_db": voice,
                    "under_voice_db": NOISE_FLOOR_UNDER_VOICE_DB,
                },
                track_id=tid,
            )
        )


def _apply_gate_bleed_and_clipping(
    tid: str,
    row: dict[str, Any],
    health: dict[str, Any],
    policy: Any,
    proposed: dict[str, Any],
    reasons: list[Reason],
) -> bool:
    gate_overreach = False
    gate_report = row.get("gate_analysis") or {}
    for gate in gate_report.get("components") or [gate_report]:
        gate_issues = gate.get("issues") or []
        if gate_issues or gate.get("risk") in ("high", "medium"):
            reasons.append(
                _reason(
                    "gate_overreach",
                    f"{tid}: gate overreach findings - proposed a milder gate threshold (-6 dB)",
                    {
                        "risk": gate.get("risk"),
                        "issue_count": len(gate_issues),
                        "issues_sample": gate_issues[:3],
                    },
                    track_id=tid,
                )
            )
            gate_overreach = True

    if row.get("high_bleed_warning"):
        reasons.append(
            _reason(
                "bleed",
                row["high_bleed_warning"],
                {
                    "bleed_ratio": row.get("bleed_ratio"),
                    "bleed_count": row.get("bleed_count"),
                    "warn_ratio": policy.bleed_ratio_warn_threshold,
                },
                track_id=tid,
            )
        )

    if clipping_indicated(health):
        reasons.append(
            _reason(
                "clipping",
                (
                    f"{tid}: clipping indicators - keep compression.makeup_db at 0 "
                    "(balance_tracks stages level after compression)"
                ),
                {
                    "peak_level_db": health.get("peak_level_db"),
                    "flat_factor": health.get("flat_factor"),
                    "peak_limit_db": CLIPPING_PEAK_LEVEL_DB,
                },
                track_id=tid,
            )
        )
        set_by_path(proposed, "compression.makeup_db", 0.0)
    return gate_overreach


def _apply_pre_aligned_rule(project: Any, reasons: list[Reason]) -> None:
    from podcast_mcp.edits.align_clips import DURATION_EPS_SEC
    from podcast_mcp.edits.split_align import equal_duration_dialogue

    if (pre := equal_duration_dialogue(project)) is None:
        return
    ids, dur = pre
    reasons.append(
        _reason(
            "pre_aligned",
            f"Dialogue tracks {', '.join(ids)} all run {dur:.2f}s - likely pre-aligned "
            "(e.g. Zoom per-person stems); uncheck Align tracks (align_tracks holds them "
            "at identity if it runs).",
            {
                "track_ids": ids,
                "duration_sec": round(dur, 3),
                "tolerance_sec": DURATION_EPS_SEC,
            },
            suggested_skip_steps=["align_tracks"],
        )
    )


def _apply_silence_rules(
    silence: dict[str, tuple[Path, float]],
    silence_skipped: dict[str, str],
    asr: AsrOptions,
    track_rows: dict[str, TrackRow],
    proposed: dict[str, Any],
    reasons: list[Reason],
) -> None:
    for tid, why in silence_skipped.items():
        row = track_rows.setdefault(tid, {"track_id": tid})
        row["digital_silence_fraction"] = None
        row["digital_silence_skipped"] = why
    for tid, (path, frac) in silence.items():
        track_rows.setdefault(tid, {"track_id": tid})["digital_silence_fraction"] = round(frac, 3)
        if frac >= DIGITAL_SILENCE_VAD_RATIO:
            reasons.append(
                _reason(
                    "digital_silence",
                    f"{tid}: {frac:.0%} of the source audio is digital silence (peak within "
                    f"{DIGITAL_SILENCE_LSB} steps of zero; a gated stem) - "
                    + (
                        "VAD at transcribe is on - keep it"
                        if asr.vad_enabled
                        else "proposed transcribe.vad.enabled=true so Whisper skips it"
                    ),
                    {
                        "silent_fraction": round(frac, 3),
                        "threshold_fraction": DIGITAL_SILENCE_VAD_RATIO,
                        "max_peak_lsb": DIGITAL_SILENCE_LSB,
                        "block_sec": PEAK_BLOCK_SEC,
                        "audio": path.name,
                        "vad_enabled": asr.vad_enabled,
                    },
                    track_id=tid,
                )
            )
            if not asr.vad_enabled:
                set_by_path(proposed, "transcribe.vad.enabled", True)


def _apply_global_gate_back_off(effects: dict[str, Any], presets: dict[str, Any]) -> None:
    # effects.gate is one global chain: lower it by 6 dB once per Analyze call,
    # not once per offending track.
    gate_fx = copy.deepcopy(effects.get("gate") or presets["gate"])
    for node in gate_fx:
        params = node.get("params") or {}
        thr = params.get("threshold_db")
        if isinstance(thr, (int, float)):
            params["threshold_db"] = thr - 6.0
            node["params"] = params
    effects["gate"] = gate_fx


def _apply_param_patches(
    base: dict[str, Any],
    proposed: dict[str, Any],
    base_effects: dict[str, Any],
    effects: dict[str, Any],
    patches: dict[str, Any],
) -> None:
    for pf in PARAM_FIELDS:
        before = get_by_path(base, pf.path)
        after = get_by_path(proposed, pf.path)
        if before != after:
            set_by_path(patches, pf.path, after)
    if effects != base_effects:
        patches["effects"] = effects


def suggest_pipeline_tuning(
    project: Any,
    *,
    base_config: dict[str, Any] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> PipelineTuning:
    """Heuristic Analyze: propose config patches from cleanup/health signals.

    ``cancel_check`` stops the scan between dialogue tracks (``CancelledProgress``).
    """
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy
    from podcast_mcp.services.pipeline import config as config_mod

    defaults = config_mod.load_defaults()
    base = copy.deepcopy(base_config) if base_config is not None else copy.deepcopy(defaults)
    policy = AnalysisPolicy.from_defaults(defaults)
    # asr describes the *base* config: it is not re-read after silence rules set
    # transcribe.vad.enabled on `proposed`.
    asr = AsrOptions.from_defaults(base)
    report, silence, silence_skipped = config_mod._measure_analyze_inputs(
        project, policy=policy, defaults=base, cancel_check=cancel_check
    )
    proposed = copy.deepcopy(base)
    reasons: list[Reason] = []
    effects = dict(proposed.get("effects") or {})
    base_effects = dict(base.get("effects") or {})
    presets = resolve_presets(defaults)
    gate_overreach = False
    track_rows: dict[str, TrackRow] = {}

    for row in report.get("tracks") or []:
        tid = row.get("track_id", "?")
        track_rows[tid] = _track_evidence(row)
        health = row.get("health") or {}
        _apply_hum_and_noise_floor(tid, health, presets, effects, reasons)
        if _apply_gate_bleed_and_clipping(tid, row, health, policy, proposed, reasons):
            gate_overreach = True

    _apply_pre_aligned_rule(project, reasons)
    _apply_silence_rules(silence, silence_skipped, asr, track_rows, proposed, reasons)
    if gate_overreach:
        _apply_global_gate_back_off(effects, presets)

    proposed["effects"] = effects
    patches: dict[str, Any] = {}
    _apply_param_patches(base, proposed, base_effects, effects, patches)

    return {
        "proposed_config": dict(config_mod.merge_pipeline_config(patches, base=base)),
        "patches": patches,
        "reasons": reasons,
        "report_summary": {
            "track_count": len(report.get("tracks") or []),
            "reason_count": len(reasons),
            "tracks": list(track_rows.values()),
        },
    }

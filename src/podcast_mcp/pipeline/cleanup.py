"""Orchestrate default cleanup, retaining the established behavior for explicit FX."""

from __future__ import annotations

import logging
from typing import Any

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.edits.audio_cache import track_level_profile
from podcast_mcp.edits.prosody_profile import track_f0_p10_hz
from podcast_mcp.engines.cleanup_detection import cleanup_evidence
from podcast_mcp.engines.dynamics_calibration import (
    calibrated_compressor_params,
    calibrated_denoise_params,
    calibrated_gate_params,
    calibrated_highpass_hz,
)
from podcast_mcp.engines.gate_fill import current_gate_fill_path
from podcast_mcp.engines.level_profile import LevelProfile, recording_profile
from podcast_mcp.models import EpisodeProject, ProcessingEffect, Track, TrackRole
from podcast_mcp.pipeline.helpers import replace_effect, set_or_replace_chain
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)


# Keep the old fallback for callers supplying a partial config or no bundled file.
_COMPRESSOR_DEFAULTS = {
    "threshold_db": -18,
    "ratio": 3,
    "attack_ms": 15,
    "release_ms": 150,
    "makeup_db": 0,
}
_DEFAULT_GATE_THRESHOLD_DB = -30.0
_DEFAULT_DENOISE_NF_DB = -25.0


def _compression_params(defaults: dict[str, Any]) -> dict[str, Any]:
    comp = defaults.get("compression", {})
    return {key: comp.get(key, value) for key, value in _COMPRESSOR_DEFAULTS.items()}


def _has_explicit_compressor_threshold(defaults: dict[str, Any]) -> bool:
    comp = defaults.get("compression")
    if not isinstance(comp, dict) or comp.get("threshold_db") is None:
        return False
    default_thresh = float(_compression_params(bundled_defaults())["threshold_db"])
    return float(comp["threshold_db"]) != default_thresh


def _track_level_profile(project: EpisodeProject, track: Track) -> LevelProfile | None:
    if track.media is None:
        return None
    try:
        profile = (
            track_level_profile(project, track.id)
            if current_gate_fill_path(project, track) is not None
            else recording_profile(project, track.id)
        )
    except (OSError, ValueError, RuntimeError, SubprocessError):
        log.debug("level profile unavailable for track %s", track.id, exc_info=True)
        return None
    return profile if profile.live else None


def _calibrate_existing_cleanup_effects(
    effects: list[ProcessingEffect],
    profile: LevelProfile | None,
) -> list[ProcessingEffect]:
    """Calibrate default-parameter gate/NR effects to ``profile``; keep custom/bypassed ones."""
    if profile is None:
        return list(effects)
    out: list[ProcessingEffect] = []
    for fx in effects:
        if fx.bypass:
            out.append(fx)
            continue
        if (
            fx.effect == "agate"
            and float(fx.params.get("threshold_db", _DEFAULT_GATE_THRESHOLD_DB))
            == _DEFAULT_GATE_THRESHOLD_DB
        ):
            calibrated = calibrated_gate_params(profile, fx.params)
            if calibrated is None:
                continue
            out.append(fx.model_copy(update={"params": calibrated}))
            continue
        if (
            fx.effect == "afftdn"
            and float(fx.params.get("nf", _DEFAULT_DENOISE_NF_DB)) == _DEFAULT_DENOISE_NF_DB
        ):
            calibrated = calibrated_denoise_params(profile, fx.params)
            if calibrated is None:
                continue
            out.append(fx.model_copy(update={"params": calibrated}))
            continue
        out.append(fx)
    return out


def _needs_cleanup(project: EpisodeProject, track: Track, defaults: dict[str, Any]) -> bool:
    if any(c.track_id == track.id and c.effects for c in project.processing_chains):
        return True
    if track.media is None or track.transcript_gate:
        return True
    fill = track.gate_fill
    if (
        fill is not None
        and fill.holes > 0
        and fill.filled_sec > 0
        and current_gate_fill_path(project, track) is not None
    ):
        return True
    if _compression_params(defaults) != _compression_params(bundled_defaults()):
        return True
    equivalent = project.equivalent_source_ids(track.id, None)
    if not equivalent or any(
        c.track_id == track.id and c.source_id not in equivalent for c in project.clips
    ):
        return True
    try:
        path = resolve_under_workspace(project, track.media.path)
    except (ValueError, OSError):
        return True
    evidence = cleanup_evidence(path)
    log.debug("automatic cleanup %s: %s", track.id, evidence)
    return not evidence.clean


def _cleanup_targets(
    project: EpisodeProject, defaults: dict[str, Any], step: str
) -> tuple[list[Track], list[str]]:
    tracks = [track for track in project.tracks if track.role == TrackRole.DIALOGUE]
    targets: list[Track] = []
    kept: list[str] = []
    with resolve_progress_task(
        step, "Checking dialogue source quality", total=max(1, len(tracks)), prefer_parent=True
    ) as prog:
        prog.set_phase("measure", f"Checking {len(tracks)} dialogue sources…")
        for track in tracks:
            raise_if_cancel_requested(current_cancel_check())
            prog.set_phase("measure", f"Checking {track.id} source quality…")
            if _needs_cleanup(project, track, defaults):
                targets.append(track)
            else:
                kept.append(track.id)
            prog.advance(1, message=f"Checked {track.id}")
    raise_if_cancel_requested(current_cancel_check())
    return targets, kept


def _kept_note(kept: list[str]) -> str:
    return f"; clean source left unchanged: {', '.join(kept)}" if kept else ""


def clean_audio(project: EpisodeProject, defaults: dict[str, Any]) -> str:
    touched = 0
    targets, kept = _cleanup_targets(project, defaults, "clean_audio")
    for track in targets:
        profile = _track_level_profile(project, track)
        f0_p10_hz = track_f0_p10_hz(project, track.id, profile=profile) if track.media else None
        highpass = ProcessingEffect(
            effect="highpass",
            params={"frequency": calibrated_highpass_hz(f0_p10_hz)},
        )
        existing = next(
            (c for c in project.processing_chains if c.track_id == track.id),
            None,
        )
        if existing and existing.effects:
            effects = _calibrate_existing_cleanup_effects(existing.effects, profile)
            if not any(e.effect == "highpass" for e in effects):
                effects.insert(0, highpass)
            set_or_replace_chain(project, track.id, effects)
        else:
            set_or_replace_chain(project, track.id, [highpass])
        touched += 1
    return f"highpass on {touched} dialogue tracks" + _kept_note(kept)


def compress_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> str:
    """Own the single acompressor on each dialogue chain, set from ``compression.*``.

    Any existing acompressor (from an earlier run, a preset such as ``podcast_standard``,
    or ``add_effect``) is overwritten in place, keeping its position and ``bypass``;
    extra acompressors are removed. Overwrites and removals are logged and counted in
    the summary. When ``compression.threshold_db`` is left at its shipped default, the
    threshold is calibrated to each track's :class:`LevelProfile` so speech peaks receive
    consistent gain reduction regardless of input gain; an explicit override is honored
    as given. Skipping the step (CLI ``--skip compress_tracks``, MCP ``skip_steps``, or
    the Pipeline pane checkbox) keeps a hand-tuned compressor.
    """
    touched = overwritten = removed = 0
    explicit_threshold = _has_explicit_compressor_threshold(defaults)
    base_params = _compression_params(defaults)
    targets, kept = _cleanup_targets(project, defaults, "compress_tracks")
    for track in targets:
        existing = next(
            (c for c in project.processing_chains if c.track_id == track.id),
            None,
        )
        profile = None if explicit_threshold else _track_level_profile(project, track)
        params = (
            calibrated_compressor_params(profile, base_params)
            if profile is not None
            else dict(base_params)
        )
        compressor = ProcessingEffect(
            effect="acompressor",
            params=params,
        )
        effects = list(existing.effects) if existing else []
        result = replace_effect(effects, compressor)
        if result.replaced is not None and result.replaced.params != compressor.params:
            overwritten += 1
            log.warning(
                "compress_tracks: overwriting acompressor params on track %s: %s -> %s",
                track.id,
                result.replaced.params,
                compressor.params,
            )
        if result.dropped:
            removed += result.dropped
            log.warning(
                "compress_tracks: removed %d extra acompressor(s) on track %s",
                result.dropped,
                track.id,
            )
        set_or_replace_chain(project, track.id, result.effects)
        touched += 1
    summary = f"compressor on {touched} dialogue tracks"
    if overwritten or removed:
        summary += f" (overwrote params on {overwritten}, removed {removed} extra)"
    return summary + _kept_note(kept)

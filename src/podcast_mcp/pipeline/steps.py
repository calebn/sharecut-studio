from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import propose_tighten_edits
from podcast_mcp.edits.pad_binder import bind_pending_pad_picks
from podcast_mcp.engines import TranscriptionEngine
from podcast_mcp.engines.mastering import (
    MasterQcLimits,
    MasterResult,
    MasterTarget,
    master_qc_issues,
)
from podcast_mcp.engines.room_tone_pool import ensure_room_tone_pools
from podcast_mcp.engines.waveform_media import ensure_project_waveforms, schedule_stem_waveforms
from podcast_mcp.models import EpisodeProject
from podcast_mcp.pipeline.cleanup import clean_audio as clean_audio
from podcast_mcp.pipeline.cleanup import compress_tracks as compress_tracks
from podcast_mcp.pipeline.helpers import artifact, ffmpeg
from podcast_mcp.pipeline.mix_stems import (
    refresh_non_dialogue_stems as _refresh_segment_lane_stems,
)
from podcast_mcp.pipeline.results import StepOutcome
from podcast_mcp.pipeline.room_tone_step import extract_room_tone_beds as extract_room_tone_beds
from podcast_mcp.pipeline.steps_audio import (
    STEM_RENDER_STEPS as STEM_RENDER_STEPS,
)
from podcast_mcp.pipeline.steps_audio import (
    StemInputsChangedError as StemInputsChangedError,
)
from podcast_mcp.pipeline.steps_audio import (
    _media_seconds_reporter,
    run_balance_tracks,
    run_mix_with_music,
    run_render_track_stems,
)
from podcast_mcp.pipeline.steps_audio import (
    _music_tracks as _music_tracks,
)
from podcast_mcp.pipeline.steps_audio import (
    _reusable_premix_summary as _reusable_premix_summary,
)
from podcast_mcp.pipeline.steps_audio import (
    _saved_stem_inputs_changed as _saved_stem_inputs_changed,
)
from podcast_mcp.pipeline.steps_audio import (
    _stem_inputs_changed as _stem_inputs_changed,
)
from podcast_mcp.pipeline.steps_audio import (
    _stem_render_summary as _stem_render_summary,
)
from podcast_mcp.pipeline.steps_audio import (
    debleed_tracks as debleed_tracks,
)
from podcast_mcp.pipeline.steps_audio import (
    fill_gate_holes as fill_gate_holes,
)
from podcast_mcp.pipeline.steps_audio import (
    stem_render_was_noop as stem_render_was_noop,
)
from podcast_mcp.pipeline.steps_transcript import (
    StepSummary,
    _record_level_profiles,
    run_analyze_fillers_pauses,
    run_apply_sound_actions,
    run_ingest_tracks,
    run_transcribe_tracks,
)
from podcast_mcp.pipeline.steps_transcript import (
    _defaults_without_word_probe as _defaults_without_word_probe,
)
from podcast_mcp.pipeline.steps_transcript import (
    _dropped_loops_summary as _dropped_loops_summary,
)
from podcast_mcp.pipeline.steps_transcript import (
    _tighten_analysis_ran_this_run as _tighten_analysis_ran_this_run,
)
from podcast_mcp.pipeline.steps_transcript import (
    align_tracks as align_tracks,
)
from podcast_mcp.pipeline.steps_transcript import (
    analyze_focus_cuts as analyze_focus_cuts,
)
from podcast_mcp.pipeline.steps_transcript import (
    analyze_prosody as analyze_prosody,
)
from podcast_mcp.pipeline.steps_transcript import (
    focus_from_transcript as focus_from_transcript,
)
from podcast_mcp.pipeline.steps_transcript import (
    merge_transcript as merge_transcript,
)
from podcast_mcp.pipeline.steps_transcript import (
    precorrect_transcript as precorrect_transcript,
)
from podcast_mcp.pipeline.steps_transcript import (
    reconcile_transcript as reconcile_transcript,
)
from podcast_mcp.pipeline.steps_transcript import (
    require_align_accept as require_align_accept,
)
from podcast_mcp.pipeline.steps_transcript import (
    require_transcript_refine as require_transcript_refine,
)
from podcast_mcp.pipeline.steps_transcript import (
    tighten_from_transcript as tighten_from_transcript,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task
from podcast_mcp.util.project_state import current_cancel_check, with_render_lock
from podcast_mcp.util.text import signed_number
from podcast_mcp.util.tracks import cleaned_file_warnings

log = logging.getLogger(__name__)


def _write_transcript_timing(project: EpisodeProject, payload: dict[str, Any]) -> None:
    write_json_atomic(artifact(project, "transcript_timing.json"), payload)


def _write_track_outputs(project: EpisodeProject, rendered: dict[str, Path]) -> None:
    write_json_atomic(
        artifact(project, "track_outputs.json"), {k: str(v) for k, v in rendered.items()}
    )


def ingest_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    return run_ingest_tracks(
        project,
        defaults,
        ffmpeg_fn=ffmpeg,
        ensure_waveforms_fn=ensure_project_waveforms,
        ensure_pools_fn=ensure_room_tone_pools,
    )


def transcribe_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepOutcome:
    return run_transcribe_tracks(
        project,
        defaults,
        engine_cls=TranscriptionEngine,
        write_timing_json=_write_transcript_timing,
    )


def analyze_fillers_pauses(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    return run_analyze_fillers_pauses(
        project,
        defaults,
        propose_fn=propose_tighten_edits,
        record_profiles_fn=_record_level_profiles,
        bind_pads_fn=bind_pending_pad_picks,
    )


def apply_sound_actions(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Propose and apply each non-speech sound's suggested action, in this one step (#1434).

    Runs on ``tighten.apply_non_speech``, not ``tighten.enabled``: filler, pause, repetition
    and restart proposals stay pending (or apply through the tighten steps when those are
    on).  Cuts the speech guard would hold apply as the session ripple and the summary
    counts them, so a pipeline run and Studio's Apply suggested actions agree.
    """
    return run_apply_sound_actions(
        project,
        defaults,
        propose_fn=propose_tighten_edits,
        record_profiles_fn=_record_level_profiles,
    )


def balance_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Stage each dialogue track's ``gain_db`` so its post-FX own-speech loudness hits the target.

    Measures the media through the track's processing chain (what the stem renders),
    gated to the track's non-suppressed transcript words that its clips keep, so bleed,
    silence and cut material don't count. The takes and pickups of the speaker count together,
    since one gain plays them all. A track whose clips keep none of its words
    keeps its ``gain_db``.
    """
    return run_balance_tracks(project, defaults, ffmpeg_fn=ffmpeg)


@with_render_lock
def _render_track_stems(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    waveforms: bool = True,
) -> StepSummary:
    """Render fresh per-track stems, publishing each and queuing its waveform pyramid.

    ``waveforms=False`` queues no stem pyramids (pass 1: those stems are superseded by
    ``assemble_timeline``).
    """
    return run_render_track_stems(
        project,
        defaults,
        out_dir=project.artifacts_dir() / "tracks",
        waveforms=waveforms,
        ffmpeg_fn=ffmpeg,
        schedule_waveforms_fn=schedule_stem_waveforms,
        write_outputs_fn=_write_track_outputs,
    )


def render_dialogue_stems(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Render per-track stems before FX/edits for pass-1 audibility reconciliation.

    Queues no waveform pyramids: ``assemble_timeline`` renders the final stems and queues
    theirs (#530).
    """
    return _render_track_stems(project, defaults, waveforms=False)


def assemble_timeline(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Render final per-track stems after edits and FX."""
    return _render_track_stems(project, defaults)


def _rendered_stems(project: EpisodeProject) -> dict[str, str]:
    """The stems of the last assemble, in the folder that the episode is in now."""
    from podcast_mcp.util.tracks import stem_path

    names = json.loads(artifact(project, "track_outputs.json").read_text(encoding="utf-8"))
    return {track_id: str(stem_path(project, track_id)) for track_id in names}


@with_render_lock
def mix_with_music(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    return run_mix_with_music(
        project,
        defaults,
        ffmpeg_fn=ffmpeg,
        assemble_fn=assemble_timeline,
        has_outputs_fn=lambda proj: artifact(proj, "track_outputs.json").is_file(),
        read_rendered_fn=_rendered_stems,
        refresh_lanes_fn=_refresh_segment_lane_stems,
    )


@with_render_lock
def ensure_current_premix(project: EpisodeProject, defaults: dict[str, Any]) -> bool:
    """Re-render stems and re-mix when ``premix.wav`` is missing or behind the project.

    Warns when the rebuilt premix still reads stale (a stem that never goes fresh,
    such as a duration mismatch), since every export would otherwise redo it silently.

    This inline assemble (and ``mix_with_music``'s, when ``track_outputs.json`` is
    missing) does not mark reconciliation stale the way the runner does after
    ``assemble_timeline``: it re-renders the dialogue state ``audio_state_fingerprint()``
    already hashes, so a dialogue change since the last reconcile is caught by the
    fingerprint check in ``reconciliation_is_stale``. Marking it unconditionally would
    false-stale a music-only remix, such as a bed fader change (#621).
    """
    from podcast_mcp.engines.play_audit import (
        mix_gains,
        premix_is_stale,
        premix_path,
        stem_is_fresh,
    )
    from podcast_mcp.util.tracks import stem_path

    if premix_path(project).is_file() and not premix_is_stale(project, defaults):
        return False
    assemble_timeline(project, defaults)
    raise_if_cancel_requested(current_cancel_check())
    mix_with_music(project, defaults)
    if premix_is_stale(project, defaults):
        stuck = [
            tid
            for tid in mix_gains(project)
            if stem_path(project, tid).is_file()
            and not stem_is_fresh(project, tid, defaults=defaults)
        ]
        log.warning(
            "premix.wav is still out of date after a rebuild; stems that stay stale: %s "
            "(check render_status for a duration mismatch)",
            ", ".join(stuck) or "none",
        )
    return True


def master_is_current(project: EpisodeProject, defaults: dict[str, Any]) -> bool:
    """Whether ``mastered.wav`` came from the current, fresh premix."""
    from podcast_mcp.engines.play_audit import mastered_is_fresh, premix_is_stale

    return (
        read_master_qc(project) is not None
        and mastered_is_fresh(project, MasterTarget.from_defaults(defaults))
        and not premix_is_stale(project, defaults)
    )


@with_render_lock
def ensure_current_master(project: EpisodeProject, defaults: dict[str, Any]) -> Path:
    """Master again unless ``mastered.wav`` came from the current, fresh premix."""
    from podcast_mcp.engines.play_audit import mastered_path

    if master_is_current(project, defaults):
        _rejudge_master_qc(project, defaults)
    else:
        master_loudness(project, defaults)
    return mastered_path(project)


def read_master_qc(project: EpisodeProject) -> dict[str, Any] | None:
    """Master QC with a measurement object or None, or no report when invalid."""
    try:
        qc = json.loads(artifact(project, "master_qc.json").read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(qc, dict) or "measured" not in qc:
        return None
    measured = qc["measured"]
    if measured is None:
        return qc
    if not isinstance(measured, dict) or not all(
        v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))
        for v in measured.values()
    ):
        return None
    return qc


def _rejudge_master_qc(project: EpisodeProject, defaults: dict[str, Any]) -> None:
    """Re-derive the verdict of a cached master from its stored measurement.

    The QC tolerances judge the master without changing its audio, so a change to them
    does not re-master. The stored report would still carry the old verdict.
    """
    qc = read_master_qc(project)
    if not qc or not qc.get("measured"):
        return
    issues = master_qc_issues(
        qc["measured"],
        MasterTarget.from_defaults(defaults),
        MasterQcLimits.from_defaults(defaults),
        qc.get("limiter"),
        normalization_type=qc.get("normalization_type"),
        plan=qc.get("plan"),
    )
    if qc.get("issues") != issues:
        qc.update(issues=issues, within_tolerance=not issues)
        write_json_atomic(artifact(project, "master_qc.json"), qc)


def _reuse_current_master(
    project: EpisodeProject, defaults: dict[str, Any], target: MasterTarget
) -> str | None:
    from podcast_mcp.engines.play_audit import mastered_is_fresh

    if read_master_qc(project) is None or not mastered_is_fresh(project, target):
        return None
    _rejudge_master_qc(project, defaults)
    qc = read_master_qc(project) or {}
    measured = qc.get("measured")
    if not measured or measured.get("integrated_lufs") is None:
        return "reused mastered.wav (loudness unmeasured)"
    lufs = signed_number(measured["integrated_lufs"])
    if qc.get("within_tolerance"):
        return f"reused mastered.wav: {lufs} LUFS (within tolerance)"
    return f"reused mastered.wav: {lufs} LUFS ({len(qc.get('issues') or [])} QC issues)"


@with_render_lock
def master_loudness(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.engines.play_audit import (
        clear_mastered_hash,
        master_fingerprint,
        mastered_path,
        premix_path,
        write_mastered_hash,
    )

    target = MasterTarget.from_defaults(defaults)
    limits = MasterQcLimits.from_defaults(defaults)
    rebuilt = ensure_current_premix(project, defaults)
    raise_if_cancel_requested(current_cancel_check())
    if not rebuilt:
        reused = _reuse_current_master(project, defaults, target)
        if reused is not None:
            return reused
    premix = premix_path(project)
    # Fingerprint the premix and target before mastering: a Refresh that swaps the
    # premix while loudnorm runs must leave this master stale, not vouch for it.
    fingerprint = master_fingerprint(project, target)
    eng = ffmpeg()
    mastered = mastered_path(project)
    qc_path = artifact(project, "master_qc.json")
    # A failed or cancelled master must not leave a hash or QC report vouching for it.
    clear_mastered_hash(project)
    qc_path.unlink(missing_ok=True)

    def _qc(measured: dict[str, float | None] | None, result: MasterResult) -> dict[str, Any]:
        limiter = asdict(result.limiter) if result.limiter else None
        qc: dict[str, Any] = {
            "target_integrated_lufs": target.integrated_lufs,
            "target_true_peak_db": target.true_peak_db,
            "measured": measured,
            "within_tolerance": None,
            "issues": [],
        }
        if measured:
            qc["issues"] = master_qc_issues(
                measured,
                target,
                limits,
                limiter,
                normalization_type=result.normalization_type,
                plan=result.plan.kind,
            )
            qc["within_tolerance"] = not qc["issues"]
        qc["premix_input"] = result.input_stats
        qc["plan"] = result.plan.kind
        qc["normalization_type"] = result.normalization_type
        qc["limiter"] = limiter
        return qc

    measured: dict[str, float | None] | None = None
    qc: dict[str, Any] = {}
    result: MasterResult | None = None
    with resolve_progress_task(
        "master_loudness",
        "Mastering loudness",
        prefer_parent=True,
    ) as prog:

        def _master_into(tmp: Path) -> None:
            nonlocal measured, qc, result
            prog.set_phase("loudnorm", "Measuring premix, then normalizing loudness…")
            with prog.child("master_loudnorm", "Measuring and normalizing loudness") as sub:
                result = eng.master_loudness(
                    premix,
                    tmp,
                    integrated_lufs=target.integrated_lufs,
                    true_peak_db=target.true_peak_db,
                    lra=target.lra,
                    on_measure_progress=_media_seconds_reporter(
                        sub, verb="Measuring loudness", pass_index=0, passes=2
                    ),
                    on_progress=_media_seconds_reporter(
                        sub, verb="Normalizing loudness", pass_index=1, passes=2
                    ),
                )
                if sub.total:
                    # Both passes finished; -progress stops short of the last second.
                    sub.advance_to(sub.total)
            prog.set_phase("measure", "Checking master loudness…")
            with prog.child("master_qc_measure", "Checking master loudness") as sub:
                measured = eng.measure_loudness_full(
                    tmp, on_progress=_media_seconds_reporter(sub, verb="Checking master loudness")
                )
                if sub.total:
                    sub.advance_to(sub.total)
            qc = _qc(measured, result)

        # Master beside it and swap in whole; its hash was already dropped above.
        render_atomic(mastered, _master_into, reap_partials=True)
        prog.set_phase("qc", "Writing master QC…")
        write_json_atomic(qc_path, qc)
        write_mastered_hash(project, target, fingerprint)

    measured_lufs = measured.get("integrated_lufs") if measured else None
    if measured_lufs is not None:
        lufs = signed_number(measured_lufs)
        if result is not None and result.limiter is not None:
            kind = "gain + limiter"
        else:
            kind = f"{(result.normalization_type if result else None) or 'unknown'} loudnorm"
        if qc["within_tolerance"]:
            return f"mastered to {lufs} LUFS ({kind}, within tolerance)"
        return f"mastered to {lufs} LUFS ({kind}, {len(qc['issues'])} QC issues)"
    return "mastered (loudness unmeasured)"


@with_render_lock
def export_deliverables(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.export.chapters import chapters_in_show
    from podcast_mcp.export.episode import export_episode_deliverables, refuse_when_all_is_cut

    refuse_when_all_is_cut(project)
    mastered = ensure_current_master(project, defaults)
    eng = ffmpeg()
    with resolve_progress_task(
        "export_deliverables",
        "Exporting deliverables",
        prefer_parent=True,
    ) as prog:
        prog.set_phase("audio", "Writing audio formats…")
        written = export_episode_deliverables(
            project,
            eng,
            mastered,
            defaults,
            cancel_check=current_cancel_check(),
            persist_project=defaults.get("_pipeline_persist"),
        )
        extras: list[str] = []
        if any(path.name.endswith(".chapters.json") for path in written):
            extras.append(f"{len(chapters_in_show(project))} chapters")

        if any(path.suffix == ".srt" for path in written):
            extras.append("SRT+MD")

        prog.set_phase("qc", "Writing export QC…")
        qc = write_export_qc(project, defaults=defaults)
    parts = [f"{sum(path.suffix not in {'.srt', '.md', '.json'} for path in written)} audio files"]
    parts.extend(extras)
    if qc.get("ok"):
        parts.append("QC ok")
    else:
        parts.append(f"{len(qc.get('issues') or [])} QC issues")
    return ", ".join(parts)


def export_qc_path(project: EpisodeProject) -> Path:
    """Return the path of the export_qc.json sidecar for ``project``."""
    return artifact(project, "export_qc.json")


def read_export_qc(project: EpisodeProject) -> dict[str, Any] | None:
    """Read export_qc.json for ``project``, or None if it is missing.

    Raises ``ValueError`` if the file is present but unreadable or corrupt.
    """
    from podcast_mcp.util.atomic_json import load_json_object

    return load_json_object(export_qc_path(project))


def write_export_qc(project: EpisodeProject, *, defaults: EffectiveConfig) -> dict[str, Any]:
    """Roll up pre-ship QC (reconciliation, mastering, alignment drift) into export_qc.json.

    Non-blocking by design (matches master_loudness's QC pattern): always writes the
    report so an agent/user can check `ok`/`issues` before treating the export as
    final, rather than raising and aborting an otherwise-successful export.
    """
    from podcast_mcp.edits.align_accept_status import alignment_drift_report
    from podcast_mcp.engines.reconciliation_state import reconciliation_status
    from podcast_mcp.engines.timebase_qc import timebase_qc_report

    recon = reconciliation_status(project, defaults=defaults)
    timebase = timebase_qc_report(project)
    issues: list[str] = []
    if recon["stale"]:
        issues.append(
            "Transcript reconciliation is stale as of export -- dialogue audibility/bleed "
            "suppression may not reflect the final rendered/mixed audio. Re-run "
            "reconcile_transcript (or render_preview with reconciliation enabled) and "
            "re-export before shipping."
        )

    master_qc = read_master_qc(project)
    if master_qc and master_qc.get("issues"):
        issues.extend(master_qc["issues"])

    issues.extend(timebase["issues"])
    alignment = alignment_drift_report(project, defaults=defaults)
    issues.extend(alignment["issues"])
    warnings = list(timebase.get("warnings") or [])
    warnings.extend(alignment["warnings"])
    warnings.extend(cleaned_file_warnings(project))

    qc: dict[str, Any] = {
        "reconciliation": recon,
        "timebase": timebase,
        "alignment": alignment,
        "master_qc": master_qc,
        "warnings": warnings,
        "issues": issues,
        "ok": not issues,
    }
    from podcast_mcp.util.atomic_json import write_json_atomic as _write_export_qc_atomic

    _write_export_qc_atomic(export_qc_path(project), qc)
    return qc

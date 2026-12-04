from __future__ import annotations

import functools
import json
import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, mix_peak_ceiling_db
from podcast_mcp.edits import apply_tighten_decisions, propose_tighten_edits
from podcast_mcp.edits.cut_application import apply_suggested_to_project
from podcast_mcp.edits.pad_binder import bind_pending_pad_picks
from podcast_mcp.engines import TranscriptionEngine
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.engines.envelope_fades import merge_fades
from podcast_mcp.engines.ffmpeg import logged_headroom_trim_db
from podcast_mcp.engines.mastering import (
    MasterQcLimits,
    MasterResult,
    MasterTarget,
    master_qc_issues,
)
from podcast_mcp.engines.models.whisper import DEFAULT_WHISPER_MODEL
from podcast_mcp.engines.room_tone import ensure_room_tone_pools
from podcast_mcp.engines.waveform_media import ensure_project_waveforms, schedule_stem_waveforms
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    EpisodeProject,
    ProcessingEffect,
    Track,
    TrackRole,
)
from podcast_mcp.pipeline.helpers import (
    artifact,
    ensure_dialogue_clips,
    ffmpeg,
    replace_effect,
    set_or_replace_chain,
)
from podcast_mcp.pipeline.results import StepOutcome, StepReuse
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.batch_scope import batch_scope, frozen_state
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.progress import ProgressTask, resolve_progress_task
from podcast_mcp.util.project_state import current_cancel_check, with_render_lock
from podcast_mcp.util.tracks import track_has_audio, tracks_with_audio

log = logging.getLogger(__name__)

StepSummary = str | None


def align_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits import align_reuse
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE
    from podcast_mcp.edits.clipped_onsets import flag_clipped_word_starts
    from podcast_mcp.edits.conversation_align import run_conversation_align

    clips = [clip.model_copy(deep=True) for clip in project.clips]
    try:
        before = ALIGN_GATE.load(project)
    except ValueError:
        before = None
    was_reviewed = (
        (before or {}).get("status") in ("done", "waived")
        and (before or {}).get("source") not in ("align", "unattended")
        and not (defaults.get("align") or {}).get("realign")
        and ALIGN_GATE.data_is_clear(project, before)
    )
    key_before = align_reuse.align_input_key(project, defaults)
    # Inputs equal to a run that changed nothing: that run's plans, applied, are this run's.
    stored = align_reuse.reusable_run(project, key_before)
    if stored is None:
        align_reuse.forget_run(project)
    try:
        if stored is not None:
            skipped_reason = stored.skipped_reason
            summary = f"{align_reuse.REUSE_SUMMARY}; {stored.summary}"
        else:
            result = run_conversation_align(project, defaults=defaults)
            skipped_reason = result.skipped_reason
            summary = result.skipped_reason or result.summary()
        if skipped_reason:
            ALIGN_GATE.mark_done(
                project,
                source="align",
                notes=f"skipped: {skipped_reason}",
            )
        elif not (was_reviewed and ALIGN_GATE.data_is_clear(project, before)):
            ALIGN_GATE.mark_pending(project, notes="after align_tracks")
        # Judges everything before it changes words or comments, so a failure here
        # leaves them as they were and only the clips need restoring.
        onsets = flag_clipped_word_starts(project, defaults)
    except Exception:
        project.clips = clips
        raise
    if stored is None:
        align_reuse.record_run(
            project,
            key_before=key_before,
            key_after=align_reuse.align_input_key(project, defaults),
            skipped_reason=skipped_reason,
            summary=summary,
        )
    note = onsets.note()
    return f"{summary}; {note}" if note else summary


def require_align_accept(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    return ALIGN_GATE.require_or_waive_unattended(project, defaults=defaults)


def ingest_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    project.ensure_dirs()
    eng = ffmpeg()
    admitted = []
    for track in project.tracks:
        if not track.media:
            continue
        path = Path(track.media.path)
        if not path.is_absolute():
            path = project.workspace_path() / path
        if not path.is_file():
            raise FileNotFoundError(path)
        probe = eng.probe(path)
        admitted.append((track.media, probe, probe.require_duration_sec()))
    for media, probe, duration in admitted:
        media.duration_sec = duration
        media.sample_rate = probe.sample_rate
        media.channels = probe.channels
    ensure_dialogue_clips(project)
    # After clips exist, so each track's clip sources get their pyramids too.
    waveforms = ensure_project_waveforms(project, defaults=defaults)
    ensure_room_tone_pools(project, [t.id for t in project.tracks if t.role == TrackRole.DIALOGUE])
    dialogue = sum(1 for t in project.tracks if t.role == TrackRole.DIALOGUE)
    return f"{len(admitted)} tracks probed, {waveforms} waveforms, {dialogue} dialogue"


def _dropped_loops_summary(entries: list[dict[str, Any]]) -> str:
    def span(entry: dict[str, Any]) -> str:
        return f"at {entry['start']:.2f}-{entry['end']:.2f}s on {entry['track_id']}"

    if len(entries) > 3:
        total = sum(entry["dropped"] for entry in entries)
        return f"dropped {total} looped word(s) on {len(entries)} tracks, first {span(entries[0])}"
    return ", ".join(
        f"dropped {entry['dropped']} looped word(s) {span(entry)}" for entry in entries
    )


def transcribe_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepOutcome:
    from podcast_mcp.edits.pipeline_unattended import is_unattended
    from podcast_mcp.edits.transcript_reuse import (
        needs_retime,
        plan_retime,
        plan_transcription,
        refresh_reused_silence_flags,
        repair_reused_loops,
        run_transcribe_plan,
    )
    from podcast_mcp.edits.word_spans import trim_project_word_spans
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy
    from podcast_mcp.engines.asr_options import AsrOptions
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.engines.transcribe import (
        collect_anomalous_asr_duration_flags,
        collect_punctuation_outlier_flags,
        dialogue_transcribe_jobs,
        forced_alignment_succeeded,
    )

    cfg = defaults.get("transcribe", {})
    pol = AnalysisPolicy.from_defaults(defaults)
    overwrite = bool(cfg.get("overwrite", False))
    options = AsrOptions.from_defaults(defaults)
    # Explicitly on without the model fails here, before any transcript changes (ModelMissing);
    # an unset flag resolved to off is reported, not raised.
    options.forced_alignment.require()
    jobs = dialogue_transcribe_jobs(project)
    plan = plan_transcription(
        project,
        jobs,
        overwrite=overwrite,
        unattended=is_unattended(defaults=defaults),
        allow_edited=bool(cfg.get("overwrite_edited", False)),
        language=options.language,
    )
    engines: list[TranscriptionEngine] = []

    def make_engine() -> TranscriptionEngine:
        # One engine per step, built only when ASR or re-timing runs (model validation stays
        # lazy); kept for the skip count and the forced-alignment report.
        if not engines:
            engines.append(
                TranscriptionEngine(
                    model_size=cfg.get("model", DEFAULT_WHISPER_MODEL),
                    options=options,
                    defaults=defaults,
                )
            )
        return engines[0]

    language = options.language
    # Run-only (Studio Re-time words, CLI --retime-words, MCP retime_words); never in yaml.
    retime = options.forced_alignment_enabled and bool(cfg.get("retime_words", False))
    if retime:
        engine = make_engine()
        plan_retime(
            project,
            plan,
            engine,
            language=language,
            allow_edited=bool(cfg.get("overwrite_edited", False)),
        )
    if options.forced_alignment.requested is True and plan.run:
        # Explicitly on: a model that cannot load (missing, corrupt, an override dir without
        # one) fails the run before any transcript changes instead of keeping Whisper's times
        # per job; a re-time would otherwise only replace stored transcripts with Whisper's
        # cached words. Nothing to run skips the load and its ~360 MB pin hash.
        make_engine().load_word_aligner()

    transcripts = run_transcribe_plan(
        project,
        plan,
        make_engine,
        use_cache=not overwrite,
        language=language,
        max_word_sec=pol.max_word_audibility_sec,
    )
    repaired_loops = repair_reused_loops(project, plan)
    # Word times are final here; trim before the reused-transcript silence flags read spans.
    span_trims = trim_project_word_spans(project, defaults)
    reflag_skipped = refresh_reused_silence_flags(project, plan, options)
    job_keys = {j.key for j in jobs}
    words = sum(len(t.words) for t in project.transcripts if t.key in job_keys)
    timing_flags = collect_anomalous_asr_duration_flags(
        project,
        max_word_sec=pol.max_word_audibility_sec,
    )
    # Guarded so mocked engines in tests (and the flag-off path) contribute nothing.
    align_jobs = (
        [entry for e in engines for entry in e.forced_alignment_jobs]
        if options.forced_alignment_enabled
        else []
    )
    asr_loops = [entry for e in engines for entry in e.asr_loop_drops] + repaired_loops
    forced_alignment: dict[str, Any] = {**options.forced_alignment.report(), "jobs": align_jobs}
    retime_ok = {j["label"] for j in align_jobs if forced_alignment_succeeded(j)}
    retimed = [j.label for j in plan.retime if j.label in retime_ok]
    retime_failed = [j.label for j in plan.retime if j.label not in retime_ok]
    if retime:
        forced_alignment["retime"] = {
            "retimed": retimed,
            "failed": retime_failed,
            "skipped_edited": plan.retime_skipped_edited,
            "skipped_no_asr_cache": plan.retime_skipped_no_cache,
        }
    punctuation_flags = collect_punctuation_outlier_flags(project)
    timing_path = artifact(project, "transcript_timing.json")
    timing_path.write_text(
        json.dumps(
            {
                "max_word_sec": pol.max_word_audibility_sec,
                "flag_count": len(timing_flags),
                "flags": timing_flags,
                "forced_alignment": forced_alignment,
                "asr_loops": asr_loops,
                "punctuation_flags": punctuation_flags,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    summary = (
        f"{len(transcripts) - len(plan.retime)} processed, {len(plan.reused)} reused, {words} words"
    )
    if plan.overwrite_edited:
        summary += f", {len(plan.overwrite_edited)} edited overwritten"
    if plan.language_kept_edited:
        summary += (
            f", {len(plan.language_kept_edited)} edited track(s) kept in their earlier language "
            "(confirm replacing their edits to re-transcribe)"
        )
    if trimmed := sum(c.trimmed for c in span_trims.values()):
        summary += f", {trimmed} implausible word span(s) trimmed"
    if timing_flags:
        summary += f", {len(timing_flags)} timing flags"
    if dropped_loops := [entry for entry in asr_loops if entry["dropped"]]:
        summary += f", {_dropped_loops_summary(dropped_loops)}"
    if punctuation_flags:
        low = ", ".join(f["track_id"] for f in punctuation_flags)
        summary += f", low punctuation rate on {low}"
    suspect = sum(
        1
        for t in project.transcripts
        if t.key in job_keys
        for w in t.words
        if w.suspect_hallucination
    )
    if suspect:
        summary += f", {suspect} suspect hallucinations"
    skipped = sum(len(e.silence_filter_skipped) for e in engines) + len(reflag_skipped)
    if skipped:
        summary += f", silence filter skipped on {skipped} track(s)"
    if options.forced_alignment_enabled:
        summary += f", {sum(j.get('aligned_words', 0) for j in align_jobs)} words re-timed"
        no_evidence = sum(j.get("no_evidence_words", 0) for j in align_jobs)
        if no_evidence:
            summary += f", {no_evidence} aligned word(s) with no acoustic evidence"
        if retime:
            if retimed:
                summary += f", {len(retimed)} reused track(s) re-timed from the ASR cache"
            if retime_failed:
                summary += f", {len(retime_failed)} track(s) not re-timed (forced alignment failed)"
            if plan.retime_skipped_edited:
                summary += (
                    f", {len(plan.retime_skipped_edited)} edited track(s) not re-timed "
                    "(confirm replacing their edits to re-time)"
                )
            if plan.retime_skipped_no_cache:
                summary += (
                    f", {len(plan.retime_skipped_no_cache)} track(s) with no ASR cache not "
                    "re-timed (Re-transcribe to re-time)"
                )
        else:
            reused_keys = {j.key for j in plan.reused}
            # Only transcripts the aligner could place: no words or an unsupported language never re-time.
            aligner_model = word_aligner_model()
            not_retimed = sum(
                1
                for t in project.transcripts
                if t.key in reused_keys and needs_retime(t, aligner_model)
            )
            if not_retimed:
                summary += (
                    f", {not_retimed} reused track(s) not re-timed (Re-time words to re-time)"
                )
        kept = sum(1 for j in align_jobs if not forced_alignment_succeeded(j))
        if kept:
            summary += f", forced alignment kept Whisper timestamps on {kept} track(s)"
    else:
        summary += f", forced alignment {options.forced_alignment.reason}"
    reuse: StepReuse | None = None
    if not retime and (plan.reused or transcripts):
        reuse = {"reused": len(plan.reused), "recomputed": len(transcripts)}
    return StepOutcome(summary=summary, reuse=reuse)


def precorrect_transcript(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.transcript_precorrect import run_precorrect_transcript
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy

    pol = AnalysisPolicy.from_defaults(defaults)
    result = run_precorrect_transcript(project, dry_run=False, policy=pol, defaults=defaults)
    parts = [
        f"{result.glossary_applied} glossary",
        f"{result.cross_track_applied} cross-track",
    ]
    if result.speaker_ran:
        speaker = result.report.get("speaker_attribution") or {}
        changed = speaker.get("attributions_changed")
        if changed is not None:
            parts.append(f"{changed} speaker attrs")
        else:
            parts.append("speaker ran")
    elif result.speaker_skipped_reason:
        parts.append(f"speaker skipped ({result.speaker_skipped_reason})")
    deferred = len(result.report.get("deferred_queue") or [])
    if deferred:
        parts.append(f"{deferred} deferred")
    return ", ".join(parts)


def require_transcript_refine(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE

    return REFINE_GATE.require_or_waive_unattended(project, defaults=defaults)


def reconcile_transcript(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.reconcile_reuse import forget_reconcile_reuse, reconcile_with_reuse
    from podcast_mcp.edits.transcript_reuse import refresh_settled_silence_flags
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy
    from podcast_mcp.engines.asr_options import AsrOptions

    pol = AnalysisPolicy.from_defaults(defaults)
    if pol.transcript_mode == "off":
        forget_reconcile_reuse(project)
        return "skipped (transcript_mode=off)"
    # Placement is settled here (after align_tracks), so the aligner evidence gate's bleed
    # half can read the other tracks; a changed placement re-flags (#780).
    evidence_skipped, reflagged = refresh_settled_silence_flags(
        project, AsrOptions.from_defaults(defaults)
    )
    result = reconcile_with_reuse(
        project, policy=pol, defaults=defaults, allow_record=not evidence_skipped
    )
    summary = (
        f"{result.get('suppress_count', 0)} suppressed, "
        f"{result.get('unsuppress_count', 0)} unsuppressed, "
        f"{result.get('reattribute_count', 0)} reattributed, "
        f"{result.get('status_updates', 0)} status updates"
    )
    if result.get("reused"):
        summary = f"reused reconciliation: {summary}"
    if reflagged:
        summary += f", aligner evidence re-flagged on {reflagged} track(s)"
    if evidence_skipped:
        summary += f", evidence re-flag skipped on {len(evidence_skipped)} track(s)"
    return summary


def merge_transcript(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    engine = TranscriptionEngine(defaults=defaults)
    project.combined_transcript = engine.merge_transcripts(project)
    out = project.transcripts_dir() / "combined.json"
    out.write_text(
        project.combined_transcript.model_dump_json(indent=2),
        encoding="utf-8",
    )
    utts = project.combined_transcript.utterances or []
    return f"{len(utts)} utterances"


def analyze_prosody(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.prosody_profile import run_prosody_analysis
    from podcast_mcp.pipeline.meta import step_noop_reason

    if reason := step_noop_reason("analyze_prosody", defaults):
        return f"skipped ({reason})"
    return run_prosody_analysis(project, defaults).summary()


def analyze_focus_cuts(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.focus import propose_focus_cuts, write_focus_outline
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
    from podcast_mcp.pipeline.meta import step_noop_reason

    REFINE_GATE.assert_clear(project, defaults=defaults)
    if reason := step_noop_reason("analyze_focus_cuts", defaults):
        return f"skipped ({reason})"
    with resolve_progress_task(
        "analyze_focus_cuts",
        "Analyzing focus cuts",
        prefer_parent=True,
    ) as prog:
        prog.set_phase("outline", "Writing focus outline…")
        write_focus_outline(project, defaults)
        prog.set_phase("propose", "Proposing focus cuts…")
        skip_counts: dict[str, int] = {}
        decisions = propose_focus_cuts(
            project, defaults, replace_existing=True, skip_counts=skip_counts
        )
    summary = f"{len(decisions)} focus cuts proposed"
    if skip_counts:
        summary += "; held " + ", ".join(
            f"{count} {reason}" for reason, count in sorted(skip_counts.items())
        )
    return summary


def focus_from_transcript(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.focus import apply_focus_decisions
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
    from podcast_mcp.pipeline.meta import step_noop_reason

    REFINE_GATE.assert_clear(project, defaults=defaults)
    if reason := step_noop_reason("focus_from_transcript", defaults):
        return f"skipped ({reason})"
    with resolve_progress_task(
        "focus_from_transcript",
        "Applying focus cuts",
        prefer_parent=True,
    ) as prog:
        prog.set_phase("apply", "Applying focus cuts…")
        applied = apply_focus_decisions(project, defaults=defaults)
    return f"{applied} focus cuts applied"


def analyze_fillers_pauses(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
    from podcast_mcp.pipeline.meta import step_noop_reason

    REFINE_GATE.assert_clear(project, defaults=defaults)
    if reason := step_noop_reason("analyze_fillers_pauses", defaults):
        return f"skipped ({reason})"
    with resolve_progress_task(
        "analyze_fillers_pauses",
        "Analyzing fillers and pauses",
        prefer_parent=True,
    ) as prog:
        prog.set_phase("propose", "Proposing tighten edits…")
        proposed = propose_tighten_edits(project, defaults, replace_existing=True)
        _record_level_profiles(project)
        bind_pending_pad_picks(project, defaults=defaults)
    return proposed.summary()


def tighten_from_transcript(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
    from podcast_mcp.pipeline.meta import step_noop_reason

    REFINE_GATE.assert_clear(project, defaults=defaults)
    if reason := step_noop_reason("tighten_from_transcript", defaults):
        return f"skipped ({reason})"
    with resolve_progress_task(
        "tighten_from_transcript",
        "Applying tighten cuts",
        prefer_parent=True,
    ) as prog:
        prog.set_phase("apply", "Applying tighten cuts…")
        applied = apply_tighten_decisions(project, defaults)
    return f"{applied} tighten cuts applied"


def _record_level_profiles(project: EpisodeProject) -> None:
    """Keep the profiles the analysis just measured, so a later process reads them (#2359)."""
    from podcast_mcp.edits.audio_cache import record_track_level_profiles

    record_track_level_profiles(project)


def _defaults_without_word_probe(defaults: dict[str, Any]) -> dict[str, Any]:
    tighten = dict(defaults.get("tighten") or {})
    gap = dict(tighten.get("acoustic_gap_filler") or {})
    gap["word_probe"] = False
    tighten["acoustic_gap_filler"] = gap
    return {**defaults, "tighten": tighten}


def _tighten_analysis_ran_this_run(project: EpisodeProject) -> bool:
    """True when ``analyze_fillers_pauses`` completed earlier in the run that is running now.

    The step's own log is the one guard: a disabled or skipped analysis logs "skipped ...", and
    ``--from apply_sound_actions`` has no log in this run, so the proposals an earlier run left
    on the project are stale either way.
    """
    if not project.pipeline_runs:
        return False
    return any(
        log.step == "analyze_fillers_pauses"
        and log.status == "ok"
        and not (log.message or "").startswith("skipped")
        for log in project.pipeline_runs[-1].steps
    )


def apply_sound_actions(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Propose and apply each non-speech sound's suggested action, in this one step (#1434).

    Runs on ``tighten.apply_non_speech``, not ``tighten.enabled``: filler, pause, repetition
    and restart proposals stay pending (or apply through the tighten steps when those are
    on).  Cuts the speech guard would hold apply as the session ripple and the summary
    counts them, so a pipeline run and Studio's Apply suggested actions agree.
    """
    from podcast_mcp.edits.cut_policy import decision_policy, is_non_speech_sound
    from podcast_mcp.edits.suggested_actions import (
        SuggestedActionsResult,
        drop_decided_sounds,
    )
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
    from podcast_mcp.pipeline.meta import step_noop_reason

    REFINE_GATE.assert_clear(project, defaults=defaults)
    if reason := step_noop_reason("apply_sound_actions", defaults):
        return f"skipped ({reason})"
    with resolve_progress_task(
        "apply_sound_actions",
        "Applying sound actions",
        prefer_parent=True,
    ) as prog:
        if not _tighten_analysis_ran_this_run(project):
            # The proposals on the project are from an earlier run (or none), so look for
            # sounds here and keep only those.
            prog.set_phase("propose", "Looking for non-speech sounds…")
            scratch = project.model_copy(deep=True)
            # Proving each sound reads the same stems and paths again and again; the scan only
            # reads the scratch copy, so those reads are shared across it (and its workers).
            with batch_scope(), frozen_state():
                proposal = propose_tighten_edits(
                    scratch, _defaults_without_word_probe(defaults), replace_existing=True
                )
            _record_level_profiles(project)
            found = [d for d in proposal.decisions if is_non_speech_sound(d.reason)]
            project.edit_decisions = [
                e for e in project.edit_decisions if e.applied or not is_non_speech_sound(e.reason)
            ] + found
        drop_decided_sounds(project)
        prog.set_phase("apply", "Applying sound actions…")
        actions: dict[str, str] = {
            e.id: policy.action
            for e in project.edit_decisions
            if not e.applied
            and is_non_speech_sound(e.reason)
            and (policy := decision_policy(e)) is not None
        }
        if not actions:
            return "no non-speech sounds to act on"
        result = SuggestedActionsResult()
        apply_suggested_to_project(project, actions, result, defaults=defaults)
    return result.summary()


def extract_room_tone_beds(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Cut a room-tone bed for each bedless dialogue track (``room_tone.extract_bed``)."""
    from podcast_mcp.edits.extracted_bed import bedless_reason, register_extracted_bed
    from podcast_mcp.engines.room_tone import SampleAbsent
    from podcast_mcp.engines.room_tone_extract import plan_extracted_bed
    from podcast_mcp.pipeline.meta import step_noop_reason
    from podcast_mcp.util.progress import raise_if_cancel_requested
    from podcast_mcp.util.project_state import live_project

    if reason := step_noop_reason("extract_room_tone_beds", defaults):
        return f"skipped ({reason})"
    tracks = [t for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media]
    live = live_project(project)
    cut: list[str] = []
    kept: list[str] = []
    absent: list[str] = []
    with resolve_progress_task(
        "extract_room_tone_beds",
        "Extracting room tone",
        total=max(1, len(tracks)),
        prefer_parent=True,
    ) as prog:
        for done, track in enumerate(tracks, start=1):
            raise_if_cancel_requested(current_cancel_check())
            prog.set_phase("extract", f"Extracting room tone from {track.id}…")
            skip = bedless_reason(project, track.id)
            if skip is None:
                plan = plan_extracted_bed(project, track.id)
                if isinstance(plan, SampleAbsent):
                    absent.append(f"{track.id}: {plan.cause}")
                elif (skip := bedless_reason(live, track.id)) is None:
                    reply = register_extracted_bed(project, track.id, plan)
                    if reply["extracted"]:
                        cut.append(f"{track.id} {plan.duration_sec:.1f} s")
                    else:
                        absent.append(f"{track.id}: {reply['reason']}")
            if skip is not None:
                kept.append(f"{track.id}: {skip}")
            prog.advance(1, message=f"Done {track.id} ({done}/{len(tracks)})")
    return (
        f"{len(cut)} beds extracted ({', '.join(cut) or 'none'}); "
        f"{len(kept)} kept ({', '.join(kept) or 'none'}); "
        f"{len(absent)} none ({', '.join(absent) or 'none'})"
    )


def fill_gate_holes(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.gate_fill_reuse import fill_gate_holes_with_reuse

    return fill_gate_holes_with_reuse(project, defaults)


def clean_audio(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    highpass = ProcessingEffect(effect="highpass", params={"frequency": 80})
    touched = 0
    for track in project.tracks:
        if track.role != TrackRole.DIALOGUE:
            continue
        existing = next(
            (c for c in project.processing_chains if c.track_id == track.id),
            None,
        )
        if existing and existing.effects:
            effects = list(existing.effects)
            if not any(e.effect == "highpass" for e in effects):
                effects.insert(0, highpass)
            set_or_replace_chain(project, track.id, effects)
        else:
            set_or_replace_chain(project, track.id, [highpass])
        touched += 1
    return f"highpass on {touched} dialogue tracks"


def _track_media_path(project: EpisodeProject, track: Track) -> Path:
    assert track.media is not None
    path = Path(track.media.path)
    return path if path.is_absolute() else project.workspace_path() / path


def balance_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Stage each dialogue track's ``gain_db`` so its post-FX own-speech loudness hits the target.

    Measures the media through the track's processing chain (what the stem renders),
    gated to the track's non-suppressed transcript words that its clips keep, so bleed,
    silence and cut material don't count. A track whose clips keep none of its words
    keeps its ``gain_db``.
    """
    from podcast_mcp.engines.balance import balance_basis_digest, kept_speech_intervals
    from podcast_mcp.models.episode import BalanceBasis
    from podcast_mcp.util.loudness import speech_gated_lufs

    eng = ffmpeg()
    target = float(defaults.get("balance", {}).get("dialogue_lufs", -20.0))
    jobs = [
        (t, _track_media_path(project, t))
        for t in project.tracks
        if t.role == TrackRole.DIALOGUE and t.media
    ]
    staged: list[tuple[Track, float, float, bool, str]] = []
    skipped: list[str] = []
    skip_details: list[str] = []
    with resolve_progress_task(
        "balance_tracks", "Balancing track levels", total=max(1, len(jobs)), prefer_parent=True
    ) as prog:
        prog.set_phase("measure", f"Measuring {len(jobs)} tracks after FX…")
        for done, (track, path) in enumerate(jobs, start=1):
            basis_digest = balance_basis_digest(project, track.id)
            if basis_digest is None:
                skip_details.append(f"{track.id}: media revision unavailable")
                prog.advance(
                    1,
                    message=f"Skipped {track.id}: media revision unavailable ({done}/{len(jobs)})",
                )
                continue
            speech = kept_speech_intervals(project, track.id)
            if speech is None:  # every word it spoke was cut: nothing on the timeline to stage
                skipped.append(track.id)
                prog.advance(1, message=f"Skipped {track.id}: no kept speech ({done}/{len(jobs)})")
                continue
            basis = track.balance_basis
            if (
                basis is not None
                and basis.digest == basis_digest
                and math.isfinite(basis.measured_lufs)
            ):
                # Same digest, same measurement: only the target (not in the digest) can differ.
                prog.advance(1, message=f"Reused {track.id} measurement ({done}/{len(jobs)})")
                staged.append(
                    (
                        track,
                        round(target - basis.measured_lufs, 2),
                        basis.measured_lufs,
                        basis.speech_gated,
                        basis_digest,
                    )
                )
                continue
            chain = next((c for c in project.processing_chains if c.track_id == track.id), None)
            # Envelope left out: its times are stem-clock mix automation, not level.
            blocks = eng.measure_loudness_blocks(path, eng.build_track_filter(chain, None))
            measured = speech_gated_lufs(blocks, speech)
            if measured.lufs is None:
                skipped.append(track.id)
                prog.advance(
                    1,
                    message=f"Skipped {track.id}: no loudness measured ({done}/{len(jobs)})",
                )
                continue
            if balance_basis_digest(project, track.id) != basis_digest:
                skip_details.append(f"{track.id}: measurement inputs changed during measurement")
                prog.advance(
                    1,
                    message=f"Skipped {track.id}: measurement inputs changed ({done}/{len(jobs)})",
                )
                continue
            prog.advance(1, message=f"Measured {track.id} ({done}/{len(jobs)})")
            staged.append(
                (
                    track,
                    round(target - measured.lufs, 2),
                    measured.lufs,
                    measured.speech_gated,
                    basis_digest,
                )
            )
    # Apply only once every track is measured: a cancel or error mid-loop changes no gain.
    for track, gain, lufs, gated, digest in staged:
        track.gain_db = gain
        track.balance_basis = BalanceBasis(digest=digest, measured_lufs=lufs, speech_gated=gated)
    if skipped:
        log.warning(
            "balance_tracks: no loudness measured for %s; gain_db left unchanged",
            ", ".join(skipped),
        )
    skip_note = f"; not measured, gain kept: {', '.join(skipped)}" if skipped else ""
    skip_detail = f"; skipped: {', '.join(skip_details)}" if skip_details else ""
    if not staged:
        reason = "no loudness measured" if not skip_details else "measurement unavailable"
        return f"0 tracks gain-staged ({reason}; target {target:g} LUFS){skip_note}{skip_detail}"
    reports = [
        f"{track.id} {round(lufs + gain, 1):g} LUFS ({gain:+.1f} dB{'' if gated else ', ungated'})"
        for track, gain, lufs, gated, _digest in staged
    ]
    how = "post-FX, speech-gated" if all(g for *_x, g, _d in staged) else "post-FX"
    return (
        f"{len(staged)} tracks gain-staged to {target:g} LUFS ({how}): "
        + ", ".join(reports)
        + skip_note
        + skip_detail
    )


def compress_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Own the single acompressor on each dialogue chain, set from ``compression.*``.

    Any existing acompressor (from an earlier run, a preset such as ``podcast_standard``,
    or ``add_effect``) is overwritten in place, keeping its position and ``bypass``;
    extra acompressors are removed. Overwrites and removals are logged and counted in
    the summary. Skipping the step (CLI ``--skip compress_tracks``, MCP
    ``skip_steps``, or the Pipeline pane checkbox) keeps a hand-tuned compressor.
    """
    comp = defaults.get("compression", {})
    touched = overwritten = removed = 0
    for track in project.tracks:
        if track.role != TrackRole.DIALOGUE:
            continue
        existing = next(
            (c for c in project.processing_chains if c.track_id == track.id),
            None,
        )
        compressor = ProcessingEffect(
            effect="acompressor",
            params={
                "threshold_db": comp.get("threshold_db", -18),
                "ratio": comp.get("ratio", 3),
                "attack_ms": comp.get("attack_ms", 15),
                "release_ms": comp.get("release_ms", 150),
                "makeup_db": comp.get("makeup_db", 0),
            },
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
    return summary


def _stem_inputs_changed(
    project: EpisodeProject,
    expected: Mapping[str, str],
    render_roles: set[TrackRole],
    defaults: EffectiveConfig,
) -> bool:
    """Whether ``project`` would render other stems than ``expected`` describes.

    ``expected`` maps each published stem's track id to the ``track_render_hash`` it was
    rendered at (or found fresh at). ``track_render_hash`` leaves out the mix-only
    volume and mute, so saving those mid-render doesn't void the stems.
    """
    from podcast_mcp.engines.play_audit import track_render_hash

    audible = tracks_with_audio(project)
    live = {t.id for t in project.tracks if t.role in render_roles and t.id in audible}
    return live != expected.keys() or any(
        track_render_hash(project, tid, defaults=defaults) != h for tid, h in expected.items()
    )


def _saved_stem_inputs_changed(
    project: EpisodeProject,
    expected: Mapping[str, str],
    render_roles: set[TrackRole],
    defaults: EffectiveConfig,
) -> bool:
    """``_stem_inputs_changed`` against the project another writer saved meanwhile."""
    from podcast_mcp.project.io import open_project

    try:
        saved = open_project(project.workspace_path())[1]
    except (OSError, ValueError) as exc:
        # Gone, unreadable or half-written (pydantic and JSON errors are ValueErrors).
        log.warning("saved project unreadable after stem render; treating stems as stale: %s", exc)
        return True
    return _stem_inputs_changed(saved, expected, render_roles, defaults)


STEM_RENDER_STEPS = frozenset({"render_dialogue_stems", "assemble_timeline"})
_NOOP_STEM_SUMMARY = re.compile(r"0 rendered, \d+ cached \(\d+ total\)")


def _stem_render_summary(rendered: int, cached: int, total: int) -> str:
    return f"{rendered} rendered, {cached} cached ({total} total)"


def stem_render_was_noop(step: str, summary: StepSummary) -> bool:
    """True when a stem step rendered nothing; relies on stem_matches equalling stem_is_fresh (#2359)."""
    return (
        step in STEM_RENDER_STEPS
        and isinstance(summary, str)
        and _NOOP_STEM_SUMMARY.fullmatch(summary) is not None
    )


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
    from podcast_mcp.engines.play_audit import (
        clear_invalidations_if_current,
        publish_stem,
        stem_fingerprint,
        stem_matches,
        track_render_hash,
    )
    from podcast_mcp.util.project_state import (
        live_project,
        project_file_revision,
        project_state_lock,
        snapshot_project,
    )

    # A pipeline step renders its private copy; concurrent edits land on the live project (#357).
    live = live_project(project)
    render_roles = {
        TrackRole.DIALOGUE,
        TrackRole.MUSIC,
        TrackRole.INTRO,
        TrackRole.OUTRO,
        TrackRole.SFX,
    }
    eng = ffmpeg()
    out_dir = project.artifacts_dir() / "tracks"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Freshness comes from per-track fingerprints read under the state lock with no copy;
    # the project is deep-copied only when a stem must render (#358).
    # stem_fingerprint re-enters project_state_lock (an RLock) inside this hold.
    with project_state_lock(project):
        initial_revision = project_file_revision(project)
        audible = tracks_with_audio(project)
        fingerprints = {
            t.id: stem_fingerprint(project, t.id, defaults=defaults)
            for t in project.tracks
            if t.role in render_roles and t.id in audible
        }
    rendered: dict[str, Path] = {}
    expected: dict[str, str] = {}  # track id -> render hash its published stem matches
    stale: set[str] = set()
    # stem_matches reads the stem, its sidecar and its cached duration outside the state
    # lock, and a track counted fresh here is never re-rendered. The final
    # _stem_inputs_changed / _saved_stem_inputs_changed gate below is what rejects an edit
    # that lands after this check (test_stem_rejects_edit_to_a_cached_stem_during_render);
    # do not weaken that gate.
    for track_id, fingerprint in fingerprints.items():
        if stem_matches(project, track_id, fingerprint):
            rendered[track_id] = out_dir / f"{track_id}.wav"
            expected[track_id] = fingerprint.render_hash
        else:
            stale.add(track_id)
    render_project = snapshot_project(project) if stale else project
    to_render = [t for t in render_project.tracks if t.id in stale and t.role in render_roles]
    for track in to_render:
        expected[track.id] = track_render_hash(render_project, track.id, defaults=defaults)

    def render_one(track: Track) -> tuple[str, Path]:
        # Runs on a run_parallel worker: never call anything that takes render_lock here (the
        # file lock is thread-local, so it would wait on this step's own hold).
        # Publish WAV + hash from the snapshot; clear invalidations serially below.
        out = publish_stem(
            render_project,
            track.id,
            lambda tmp: eng.render_dialogue_track(render_project, track, tmp, defaults),
            clear_invalidations=False,
            defaults=defaults,
        )
        return track.id, out

    max_workers = defaults.get("performance", {}).get("max_workers")

    with resolve_progress_task(
        "render_stems",
        "Rendering track stems",
        total=max(1, len(to_render)) if to_render else None,
        prefer_parent=True,
    ) as prog:
        if to_render:
            prog.set_phase("render", f"Rendering {len(to_render)} stems…")
        else:
            prog.set_phase("cache", "All stems cached")
        for done, (track_id, out) in enumerate(
            run_parallel(to_render, render_one, max_workers=max_workers),
            start=1,
        ):
            rendered[track_id] = out
            # A mutation during rendering must keep its new cause journal.
            with project_state_lock(project):
                clear_invalidations_if_current(
                    project, render_project, track_id, current=live, defaults=defaults
                )
            if to_render:
                prog.advance(1, message=f"Stem {track_id} ({done}/{len(to_render)})")

    # This gate also covers the stems counted fresh without the lock above; keep it.
    with project_state_lock(project):
        if _stem_inputs_changed(live, expected, render_roles, defaults) or (
            project_file_revision(project) != initial_revision
            and _saved_stem_inputs_changed(project, expected, render_roles, defaults)
        ):
            raise RuntimeError("project changed during stem rendering; retry the render")
        meta = artifact(project, "track_outputs.json")
        meta.write_text(
            json.dumps({k: str(v) for k, v in rendered.items()}, indent=2),
            encoding="utf-8",
        )
    if waveforms:
        schedule_stem_waveforms(project, list(rendered), defaults=defaults)
    cached = len(rendered) - len(to_render)
    return _stem_render_summary(len(to_render), cached, len(rendered))


def render_dialogue_stems(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Render per-track stems before FX/edits for pass-1 audibility reconciliation.

    Queues no waveform pyramids: ``assemble_timeline`` renders the final stems and queues
    theirs (#530).
    """
    return _render_track_stems(project, defaults, waveforms=False)


def assemble_timeline(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Render final per-track stems after edits and FX."""
    return _render_track_stems(project, defaults)


def _music_tracks(project: EpisodeProject, rendered: Mapping[str, Any]) -> list[Track]:
    return [
        track
        for track in project.tracks
        if track.role in (TrackRole.MUSIC, TrackRole.INTRO, TrackRole.OUTRO)
        and track.media
        and track.id in rendered
    ]


def _reusable_premix_summary(
    project: EpisodeProject,
    defaults: dict[str, Any],
    rendered: Mapping[str, Any],
    *,
    fades_merged: bool = False,
) -> str | None:
    from podcast_mcp.engines.play_audit import (
        mix_gains,
        premix_is_stale,
        premix_path,
        read_premix_hash,
        read_premix_trim_db,
        stem_blocks_premix_reuse,
    )

    if (not fades_merged and _music_tracks(project, rendered)) or not premix_path(
        project
    ).is_file():
        return None
    if read_premix_hash(project) is None or read_premix_trim_db(project) is None:
        return None
    if any(stem_blocks_premix_reuse(project, tid) for tid in mix_gains(project)):
        return None
    if premix_is_stale(project, defaults):
        return None
    return "reused premix.wav"


def _refresh_segment_lane_stems(
    project: EpisodeProject,
    defaults: dict[str, Any],
    rendered: dict[str, Any],
    eng: Any,
) -> int:
    from podcast_mcp.engines.play_audit import publish_stem, stem_fingerprint, stem_matches

    refreshed = 0
    for track in project.tracks:
        if (
            track.media is not None
            or track.role == TrackRole.DIALOGUE
            or track.muted
            or track.id not in rendered
            or not track_has_audio(project, track)
        ):
            continue
        fingerprint = stem_fingerprint(project, track.id, defaults=defaults)
        if stem_matches(project, track.id, fingerprint):
            continue
        out = publish_stem(
            project,
            track.id,
            functools.partial(eng.render_dialogue_track, project, track, defaults=defaults),
            clear_invalidations=False,
            defaults=defaults,
        )
        rendered[track.id] = str(out)
        refreshed += 1
    return refreshed


@with_render_lock
def mix_with_music(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.engines.play_audit import (
        clear_premix_hash,
        mix_gains,
        premix_path,
        publish_stem,
        stem_fingerprint,
        stem_matches,
        write_premix_hash,
    )
    from podcast_mcp.util.tracks import stem_path

    mix_cfg = defaults.get("mix", {})
    meta_path = artifact(project, "track_outputs.json")
    if not meta_path.is_file():
        # No reconciliation stale mark: see ensure_current_premix (#621).
        assemble_timeline(project, defaults)
    rendered = json.loads(meta_path.read_text(encoding="utf-8"))
    if any(tid not in rendered for tid in mix_gains(project)):
        assemble_timeline(project, defaults)
        rendered = json.loads(meta_path.read_text(encoding="utf-8"))
        missing = sorted(tid for tid in mix_gains(project) if tid not in rendered)
        if missing:
            raise CodedValueError(
                f"track {missing[0]!r} has no rendered stem, so it cannot be mixed. "
                "Run assemble_timeline first.",
                code="stem_missing",
            )
    reused = _reusable_premix_summary(project, defaults, rendered)
    if reused is not None:
        return reused
    eng = ffmpeg()

    with resolve_progress_task(
        "mix_with_music",
        "Mixing with music",
        prefer_parent=True,
    ) as prog:
        lane_refreshed = _refresh_segment_lane_stems(project, defaults, rendered, eng)
        prog.set_phase("envelopes", "Building music envelopes…")
        music_envelopes = 0
        duck_stale = 0
        legacy_replaced = 0
        stems_rendered = 0
        for track in _music_tracks(project, rendered):
            fade_in = float(mix_cfg.get("fade_in_sec", 2.0))
            fade_out = float(mix_cfg.get("fade_out_sec", 3.0))
            path = Path(rendered[track.id])
            probe = eng.probe(path)
            dur = probe.duration_sec
            current = project.volume_envelope_for(track.id)
            merged = merge_fades(
                [EnvPoint(pt.id, pt.time, pt.value) for pt in current.points] if current else [],
                dur,
                fade_in,
                fade_out,
            )
            duck_stale += merged.replaced_under_duck
            legacy_replaced += merged.replaced_legacy
            points = [AutomationPoint(id=m.id, time=m.time, value=m.value) for m in merged.points]
            if current is None:
                if points:
                    project.automation_envelopes.append(
                        AutomationEnvelope(track_id=track.id, points=points)
                    )
            elif points != current.points:
                index = next(i for i, e in enumerate(project.automation_envelopes) if e is current)
                project.automation_envelopes[index] = AutomationEnvelope(
                    track_id=track.id, parameter=current.parameter, points=points
                )
            fingerprint = stem_fingerprint(project, track.id, defaults=defaults)
            if stem_matches(project, track.id, fingerprint):
                out = stem_path(project, track.id)
            else:
                out = publish_stem(
                    project,
                    track.id,
                    functools.partial(eng.render_dialogue_track, project, track, defaults=defaults),
                    clear_invalidations=False,
                    defaults=defaults,
                )
                stems_rendered += 1
            rendered[track.id] = str(out)
            music_envelopes += 1

        if not stems_rendered and not lane_refreshed:
            reused = _reusable_premix_summary(project, defaults, rendered, fades_merged=True)
            if reused is not None:
                return reused

        # The same set the staleness check compares against, less anything
        # this run has no stem for.
        mixed = {tid: gain for tid, gain in mix_gains(project).items() if tid in rendered}
        if not mixed:
            if any(track.id in rendered for track in project.tracks):
                raise ValueError("every track is muted in the mix; unmute one to mix")
            raise ValueError("no tracks to mix")

        prog.set_phase("mix", f"Mixing {len(mixed)} tracks…")
        inputs = [(Path(rendered[tid]), gain) for tid, gain in mixed.items()]
        # Mix beside it and swap in whole with the old hash dropped first (#356): a failed or
        # cancelled mix keeps the old premix and hash, and no reader pairs old hash, new bytes.
        ceiling = mix_peak_ceiling_db(defaults)
        peak = eng.mix_peak_db(inputs, ceiling)
        trim = logged_headroom_trim_db(peak, ceiling)
        render_atomic(
            premix_path(project),
            lambda tmp: eng.mix_tracks(inputs, tmp, trim_db=trim),
            before_replace=functools.partial(clear_premix_hash, project),
            reap_partials=True,
        )
        # An unmeasured peak mixed untrimmed: record no trim, so the premix is not reused.
        write_premix_hash(
            project,
            mixed,
            trim_db=None if peak is None else trim,
            peak_ceiling_db=ceiling,
            defaults=defaults,
        )
        prog.message(f"{len(mixed)} tracks mixed")
    summary = f"{len(mixed)} tracks mixed, {music_envelopes} music envelopes"
    if lane_refreshed:
        noun = "stem" if lane_refreshed == 1 else "stems"
        summary += f", {lane_refreshed} segment lane {noun} refreshed"
    if duck_stale:
        summary += f", {duck_stale} fade points moved under ducking, re-run ducking"
    if legacy_replaced:
        summary += f", replaced {legacy_replaced} older fade points"
    return summary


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


@with_render_lock
def ensure_current_master(project: EpisodeProject, defaults: dict[str, Any]) -> Path:
    """Master again unless ``mastered.wav`` came from the current, fresh premix."""
    from podcast_mcp.engines.play_audit import mastered_is_fresh, mastered_path, premix_is_stale

    if (
        read_master_qc(project) is None
        or not mastered_is_fresh(project, MasterTarget.from_defaults(defaults))
        or premix_is_stale(project, defaults)
    ):
        master_loudness(project, defaults)
    else:
        _rejudge_master_qc(project, defaults)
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
    )
    if qc.get("issues") != issues:
        qc.update(issues=issues, within_tolerance=not issues)
        artifact(project, "master_qc.json").write_text(json.dumps(qc, indent=2), encoding="utf-8")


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
    lufs = measured["integrated_lufs"]
    if qc.get("within_tolerance"):
        return f"reused mastered.wav: {lufs} LUFS (within tolerance)"
    return f"reused mastered.wav: {lufs} LUFS ({len(qc.get('issues') or [])} QC issues)"


def _media_seconds_reporter(
    task: ProgressTask, *, verb: str, pass_index: int = 0, passes: int = 1
) -> Callable[[float, float], None]:
    """ffmpeg ``-progress`` (done_sec, total_sec) -> whole media seconds on ``task``.

    ``passes`` full decodes of one input share a bar: pass ``pass_index`` (0-based)
    fills ``[i*T, (i+1)*T]`` of ``passes*T`` so the bar stays monotonic.
    """
    last = -1

    def report(done_sec: float, total_sec: float) -> None:
        nonlocal last
        whole = int(done_sec)
        if whole == last:
            return
        last = whole
        per_pass = max(1, math.ceil(total_sec))
        whole = min(whole, per_pass)
        task.advance_to(
            pass_index * per_pass + whole,
            total=passes * per_pass,
            message=f"{verb} {whole} of {per_pass} s",
        )

    return report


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
            qc["issues"] = master_qc_issues(measured, target, limits, limiter)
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
                        sub, verb="Measuring", pass_index=0, passes=2
                    ),
                    on_progress=_media_seconds_reporter(
                        sub, verb="Normalizing", pass_index=1, passes=2
                    ),
                )
                if sub.total:
                    # Both passes finished; -progress stops short of the last second.
                    sub.advance_to(sub.total)
            prog.set_phase("measure", "Measuring loudness…")
            with prog.child("master_qc_measure", "Measuring mastered loudness") as sub:
                measured = eng.measure_loudness_full(
                    tmp, on_progress=_media_seconds_reporter(sub, verb="Measured")
                )
                if sub.total:
                    sub.advance_to(sub.total)
            qc = _qc(measured, result)

        # Master beside it and swap in whole; its hash was already dropped above.
        render_atomic(mastered, _master_into, reap_partials=True)
        prog.set_phase("qc", "Writing master QC…")
        qc_path.write_text(json.dumps(qc, indent=2), encoding="utf-8")
        write_mastered_hash(project, target, fingerprint)

    if measured and measured.get("integrated_lufs") is not None:
        lufs = measured["integrated_lufs"]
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
    mastered = ensure_current_master(project, defaults)
    eng = ffmpeg()
    from podcast_mcp.export.episode import export_episode_deliverables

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
            extras.append(f"{len(project.chapters)} chapters")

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
    from podcast_mcp.engines.session_timeline import timebase_qc_report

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

    qc: dict[str, Any] = {
        "reconciliation": recon,
        "timebase": timebase,
        "alignment": alignment,
        "master_qc": master_qc,
        "warnings": warnings,
        "issues": issues,
        "ok": not issues,
    }
    from podcast_mcp.util.atomic_json import write_json_atomic

    write_json_atomic(export_qc_path(project), qc)
    return qc

"""Ingest, alignment, transcription, reconciliation, and editorial pipeline step implementations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.edits import apply_tighten_decisions
from podcast_mcp.edits.cut_suggested import apply_suggested_to_project
from podcast_mcp.engines import TranscriptionEngine
from podcast_mcp.engines.models.whisper import DEFAULT_WHISPER_MODEL
from podcast_mcp.engines.room_tone_pool import ensure_room_tone_pools
from podcast_mcp.engines.waveform_media import ensure_project_waveforms
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.pipeline.helpers import ensure_dialogue_clips
from podcast_mcp.pipeline.results import StepOutcome, StepReuse
from podcast_mcp.util.batch_scope import batch_scope, frozen_state
from podcast_mcp.util.progress import resolve_progress_task

StepSummary = str | None


def align_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits import align_reuse
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE
    from podcast_mcp.edits.clipped_onsets import flag_clipped_word_starts
    from podcast_mcp.edits.conversation_align import run_conversation_align
    from podcast_mcp.edits.late_recording import join_earlier_cuts
    from podcast_mcp.models.words_revision import set_words

    joined = join_earlier_cuts(project, defaults=defaults)
    clips = [clip.model_copy(deep=True) for clip in project.clips]
    words = [(tr, tr.words, tr.archived_words) for tr in project.transcripts]
    setup = project.setup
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
        # leaves them as they were. Aligning may have brought words back, though.
        onsets = flag_clipped_word_starts(project, defaults)
    except Exception:
        project.clips = clips
        project.setup = setup
        for transcript, active, archived in words:
            if transcript.archived_words is not archived:
                set_words(transcript, active)
                transcript.archived_words = archived
        raise
    if stored is None:
        align_reuse.record_run(
            project,
            key_before=key_before,
            key_after=align_reuse.align_input_key(project, defaults),
            skipped_reason=skipped_reason,
            summary=summary,
        )
    notes = [summary]
    if joined:
        notes.append(f"{', '.join(joined)} cut where the episode already was")
    if note := onsets.note():
        notes.append(note)
    return "; ".join(notes)


def require_align_accept(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    return ALIGN_GATE.require_or_waive_unattended(project, defaults=defaults)


def run_ingest_tracks(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    ffmpeg_fn: Callable[[], Any],
    ensure_waveforms_fn: Callable[..., int] = ensure_project_waveforms,
    ensure_pools_fn: Callable[..., Any] = ensure_room_tone_pools,
) -> StepSummary:
    project.ensure_dirs()
    eng = ffmpeg_fn()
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
    waveforms = ensure_waveforms_fn(project, defaults=defaults)
    ensure_pools_fn(project, [t.id for t in project.tracks if t.role == TrackRole.DIALOGUE])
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


@dataclass(frozen=True)
class _TranscribeTimingData:
    payload: dict[str, Any]
    timing_flags: list[dict[str, Any]]
    align_jobs: list[dict[str, Any]]
    asr_loops: list[dict[str, Any]]
    punctuation_flags: list[dict[str, Any]]
    retimed: list[str]
    retime_failed: list[str]


@dataclass(frozen=True)
class _TranscribeSummaryData:
    plan: Any
    transcripts: list[Any]
    job_keys: set[Any]
    span_trims: dict[Any, Any]
    timing: _TranscribeTimingData
    skipped_silence_filter: int
    options: Any
    retime: bool


def _collect_transcribe_timing(
    project: EpisodeProject,
    *,
    max_word_sec: float,
    plan: Any,
    engines: list[TranscriptionEngine],
    repaired_loops: list[dict[str, Any]],
    options: Any,
    retime: bool,
) -> _TranscribeTimingData:
    from podcast_mcp.edits.transcript_reuse import retimed_labels
    from podcast_mcp.engines.transcribe import (
        collect_anomalous_asr_duration_flags,
        collect_punctuation_outlier_flags,
    )

    timing_flags = collect_anomalous_asr_duration_flags(project, max_word_sec=max_word_sec)
    # Guarded so mocked engines in tests (and the flag-off path) contribute nothing.
    align_jobs = (
        [entry for e in engines for entry in e.forced_alignment_jobs]
        if options.forced_alignment_enabled
        else []
    )
    asr_loops = [entry for e in engines for entry in e.asr_loop_drops] + repaired_loops
    forced_alignment: dict[str, Any] = {**options.forced_alignment.report(), "jobs": align_jobs}
    retimed, retime_failed = retimed_labels(project, plan, align_jobs)
    if retime:
        forced_alignment["retime"] = {
            "retimed": retimed,
            "failed": retime_failed,
            "skipped_edited": plan.retime_skipped_edited,
            "skipped_no_asr_cache": plan.retime_skipped_no_cache,
        }
    punctuation_flags = collect_punctuation_outlier_flags(project)
    payload = {
        "max_word_sec": max_word_sec,
        "flag_count": len(timing_flags),
        "flags": timing_flags,
        "forced_alignment": forced_alignment,
        "asr_loops": asr_loops,
        "punctuation_flags": punctuation_flags,
    }
    return _TranscribeTimingData(
        payload=payload,
        timing_flags=timing_flags,
        align_jobs=align_jobs,
        asr_loops=asr_loops,
        punctuation_flags=punctuation_flags,
        retimed=retimed,
        retime_failed=retime_failed,
    )


def _forced_alignment_summary_suffix(project: EpisodeProject, data: _TranscribeSummaryData) -> str:
    from podcast_mcp.edits.transcript_reuse import needs_retime
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.engines.transcribe import forced_alignment_succeeded

    options = data.options
    if not options.forced_alignment_enabled:
        return f", forced alignment {options.forced_alignment.reason}"
    plan = data.plan
    align_jobs = data.timing.align_jobs
    parts = [f", {sum(j.get('aligned_words', 0) for j in align_jobs)} words re-timed"]
    no_evidence = sum(j.get("no_evidence_words", 0) for j in align_jobs)
    if no_evidence:
        parts.append(f", {no_evidence} aligned word(s) with no acoustic evidence")
    if data.retime:
        if data.timing.retimed:
            parts.append(
                f", {len(data.timing.retimed)} reused track(s) re-timed from the ASR cache"
            )
        if data.timing.retime_failed:
            parts.append(
                f", {len(data.timing.retime_failed)} track(s) not re-timed "
                "(forced alignment failed)"
            )
        if plan.retime_skipped_edited:
            parts.append(
                f", {len(plan.retime_skipped_edited)} edited track(s) not re-timed "
                "(confirm replacing their edits to re-time)"
            )
        if plan.retime_skipped_no_cache:
            parts.append(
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
            parts.append(f", {not_retimed} reused track(s) not re-timed (Re-time words to re-time)")
    kept = sum(1 for j in align_jobs if not forced_alignment_succeeded(j))
    if kept:
        parts.append(f", forced alignment kept Whisper timestamps on {kept} track(s)")
    return "".join(parts)


def _format_transcribe_summary(project: EpisodeProject, data: _TranscribeSummaryData) -> str:
    plan = data.plan
    words = sum(len(t.words) for t in project.transcripts if t.key in data.job_keys)
    summary = (
        f"{len(data.transcripts) - len(plan.retime)} processed, "
        f"{len(plan.reused)} reused, {words} words"
    )
    if plan.overwrite_edited:
        summary += f", {len(plan.overwrite_edited)} edited overwritten"
    if plan.language_kept_edited:
        summary += (
            f", {len(plan.language_kept_edited)} edited track(s) kept in their earlier language "
            "(confirm replacing their edits to re-transcribe)"
        )
    if trimmed := sum(c.trimmed for c in data.span_trims.values()):
        summary += f", {trimmed} implausible word span(s) trimmed"
    if data.timing.timing_flags:
        summary += f", {len(data.timing.timing_flags)} timing flags"
    if dropped_loops := [entry for entry in data.timing.asr_loops if entry["dropped"]]:
        summary += f", {_dropped_loops_summary(dropped_loops)}"
    if data.timing.punctuation_flags:
        low = ", ".join(f["track_id"] for f in data.timing.punctuation_flags)
        summary += f", low punctuation rate on {low}"
    suspect = sum(
        1
        for t in project.transcripts
        if t.key in data.job_keys
        for w in t.words
        if w.suspect_hallucination
    )
    if suspect:
        summary += f", {suspect} suspect hallucinations"
    if data.skipped_silence_filter:
        summary += f", silence filter skipped on {data.skipped_silence_filter} track(s)"
    return summary + _forced_alignment_summary_suffix(project, data)


def run_transcribe_tracks(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    engine_cls: Callable[..., TranscriptionEngine],
    write_timing_json: Callable[[EpisodeProject, dict[str, Any]], None],
) -> StepOutcome:
    from podcast_mcp.edits.pipeline_unattended import is_unattended
    from podcast_mcp.edits.reworded_cuts import dropping_reworded_cuts
    from podcast_mcp.edits.transcript_reuse import (
        plan_retime,
        plan_transcription,
        refresh_reused_silence_flags,
        repair_reused_loops,
        requested_jobs,
        run_transcribe_plan,
    )
    from podcast_mcp.edits.word_spans import settle_new_words
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy
    from podcast_mcp.engines.asr_options import AsrOptions

    cfg = defaults.get("transcribe", {})
    pol = AnalysisPolicy.from_defaults(defaults)
    overwrite = bool(cfg.get("overwrite", False))
    options = AsrOptions.from_defaults(defaults)
    # Explicitly on without the model fails here, before any transcript changes (ModelMissing);
    # an unset flag resolved to off is reported, not raised.
    options.forced_alignment.require()
    jobs = requested_jobs(project, cfg.get("track_ids"))
    plan = plan_transcription(
        project,
        jobs,
        overwrite=overwrite,
        unattended=is_unattended(defaults=defaults) or bool(cfg.get("protect_edited")),
        allow_edited=bool(cfg.get("overwrite_edited", False)),
        language=options.language,
    )
    engines: list[TranscriptionEngine] = []

    def make_engine() -> TranscriptionEngine:
        # One engine per step, built only when ASR or re-timing runs (model validation stays
        # lazy); kept for the skip count and the forced-alignment report.
        if not engines:
            engines.append(
                engine_cls(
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
        plan_retime(
            project,
            plan,
            make_engine(),
            language=language,
            allow_edited=bool(cfg.get("overwrite_edited", False)),
        )
    if options.forced_alignment.requested is True and plan.run:
        # Explicitly on: a model that cannot load (missing, corrupt, an override dir without
        # one) fails the run before any transcript changes instead of keeping Whisper's times
        # per job; a re-time would otherwise only replace stored transcripts with Whisper's
        # cached words. Nothing to run skips the load and its ~360 MB pin hash.
        make_engine().load_word_aligner(job_count=len(plan.run))

    with dropping_reworded_cuts(project):
        transcripts = run_transcribe_plan(
            project,
            plan,
            make_engine,
            use_cache=bool(cfg.get("reuse_asr_cache", not overwrite)),
            language=language,
            max_word_sec=pol.max_word_audibility_sec,
        )
        repaired_loops = repair_reused_loops(project, plan)
        # Word times are final here; trim before the reused-transcript silence flags read spans.
        span_trims = settle_new_words(project, transcripts, defaults)
    reflag_skipped = refresh_reused_silence_flags(project, plan, options)
    timing = _collect_transcribe_timing(
        project,
        max_word_sec=pol.max_word_audibility_sec,
        plan=plan,
        engines=engines,
        repaired_loops=repaired_loops,
        options=options,
        retime=retime,
    )
    write_timing_json(project, timing.payload)
    skipped = sum(len(e.silence_filter_skipped) for e in engines) + len(reflag_skipped)
    summary = _format_transcribe_summary(
        project,
        _TranscribeSummaryData(
            plan=plan,
            transcripts=transcripts,
            job_keys={j.key for j in jobs},
            span_trims=span_trims,
            timing=timing,
            skipped_silence_filter=skipped,
            options=options,
            retime=retime,
        ),
    )
    reuse: StepReuse | None = None
    if not retime and (plan.reused or transcripts):
        reuse = {"reused": len(plan.reused), "recomputed": len(transcripts)}
    return StepOutcome(summary=summary, reuse=reuse)


def precorrect_transcript(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.precorrect_reuse import precorrect_with_reuse
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy

    pol = AnalysisPolicy.from_defaults(defaults)
    return precorrect_with_reuse(project, policy=pol, defaults=defaults)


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
    if project.transcripts or project.combined_transcript is None:
        from podcast_mcp.engines.transcript_sync import rebuild_combined

        rebuild_combined(project, defaults=defaults)
    assert project.combined_transcript is not None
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


def run_analyze_fillers_pauses(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    propose_fn: Callable[..., Any],
    record_profiles_fn: Callable[[EpisodeProject], None],
    bind_pads_fn: Callable[..., Any],
) -> StepSummary:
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
        proposed = propose_fn(project, defaults, replace_existing=True)
        record_profiles_fn(project)
        bind_pads_fn(project, defaults=defaults)
    return str(proposed.summary())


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


def run_apply_sound_actions(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    propose_fn: Callable[..., Any],
    record_profiles_fn: Callable[[EpisodeProject], None],
) -> StepSummary:
    """Propose and apply each non-speech sound's suggested action, in this one step (#1434)."""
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
                proposal = propose_fn(
                    scratch, _defaults_without_word_probe(defaults), replace_existing=True
                )
            record_profiles_fn(project)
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

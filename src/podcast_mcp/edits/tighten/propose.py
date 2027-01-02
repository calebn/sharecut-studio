from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import transcript_cuts
from podcast_mcp.edits.acoustic_gap import AcousticGapConfig
from podcast_mcp.edits.acoustic_word import (
    WHISPER_SAMPLE_RATE,
    flag_possible_words,
    whisper_span_transcriber,
)
from podcast_mcp.edits.audio_cache import TrackAudioCache, build_track_audio_caches
from podcast_mcp.edits.cut_policy import decision_policy, review_fields
from podcast_mcp.edits.cut_prefix import apply_auto_edits
from podcast_mcp.edits.cut_proof import shared_timeline_rms_caches
from podcast_mcp.edits.pause_floor import peer_speech_indexes
from podcast_mcp.edits.peer_copy_lag import PeerCopyLags
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.tighten.acoustic_scan import (
    AcousticGapPairs,
    _add_acoustic_candidates,
    _eligible_acoustic_gaps,
)
from podcast_mcp.edits.tighten.apply import (
    _apply_analyzed_cut,
    _resolve_analyzed_cuts,
)
from podcast_mcp.edits.tighten.candidate import (
    _CutCandidate,
    _speaker_cut_context,
    _word_indexes,
    normalize_edit_mode,
)
from podcast_mcp.edits.tighten.collect import (
    _collect_candidates,
)
from podcast_mcp.edits.tighten.pause_trim import pause_stretches
from podcast_mcp.edits.tighten.prepare import (
    analyze_candidates,
)
from podcast_mcp.edits.tighten_intensity import with_tighten_intensity
from podcast_mcp.edits.tighten_reasons import (
    REPETITION_REASON_PREFIX,
    RESTART_REASON_PREFIX,
    is_acoustic_filler_reason,
    is_filler_reason,
    is_likely_laugh_reason,
    is_pause_reason,
    is_possible_word_reason,
)
from podcast_mcp.engines.asr_options import normalize_language
from podcast_mcp.engines.lane_window import pin_ignored_word_regions
from podcast_mcp.engines.models.whisper import ENGLISH_ONLY_PROBE_SKIP, WhisperWeightsMissingError
from podcast_mcp.engines.mute_regions import muted_source_spans
from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditDecision, EpisodeProject, Transcript
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.hardware import cpu_budget
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.tracks import dialogue_track_ids, wordless_tracks


def format_tighten_propose_summary(
    decisions: list[EditDecision],
    skip_counts: dict[str, int] | None = None,
) -> str:
    """Human summary for pipeline/CLI/MCP propose output (includes discourse, backchannel, and word-probe skips)."""
    acoustic = sum(1 for d in decisions if is_acoustic_filler_reason(d.reason))
    laughs = sum(1 for d in decisions if is_likely_laugh_reason(d.reason))
    words = sum(1 for d in decisions if is_possible_word_reason(d.reason))
    fillers = sum(1 for d in decisions if is_filler_reason(d.reason)) - acoustic
    pauses = sum(1 for d in decisions if is_pause_reason(d.reason))
    repetitions = sum(
        1
        for d in decisions
        if (d.reason or "").startswith((REPETITION_REASON_PREFIX, RESTART_REASON_PREFIX))
    )
    skips = skip_counts or {}
    discourse = sum(n for key, n in skips.items() if key.startswith("discourse:"))
    backchannels = sum(n for key, n in skips.items() if key.startswith("backchannel:"))
    acoustic_skipped = sum(n for key, n in skips.items() if key.startswith("acoustic:"))
    extra = f", {discourse} discourse kept" if discourse else ""
    extra += f", {backchannels} backchannel kept" if backchannels else ""
    repeat_text = f", {repetitions} repetition/restart" if repetitions else ""
    laugh_text = f", {laughs} likely laugh" if laughs else ""
    word_text = f", {words} possible missed word" if words else ""
    acoustic_text = f", {acoustic} acoustic (review{laugh_text}{word_text})" if acoustic else ""
    acoustic_skip_text = f", {acoustic_skipped} acoustic skipped" if acoustic_skipped else ""
    unavailable = skips.get("word_probe:unavailable", 0)
    failed = skips.get("word_probe:failed", 0)
    probe_text = f", {unavailable} word probe unavailable" if unavailable else ""
    probe_text += f", {failed} word probe failed" if failed else ""
    refused = skips.get("word_probe:language_unsupported", 0)
    if refused:
        probe_text += f", word probe skipped on {refused} track(s): {ENGLISH_ONLY_PROBE_SKIP}"
    return (
        f"{len(decisions)} proposed ({fillers} filler, {pauses} pause"
        f"{repeat_text}{acoustic_text}{extra}{acoustic_skip_text}{probe_text})"
    )


def keep_on_reproposal(decision: EditDecision) -> bool:
    """Whether ``replace_existing`` re-proposal keeps an existing decision.

    Re-proposal replaces every pending decision the generator owns, so Find hits
    on an unchanged project returns the same hits on every run.  A generated
    review flag (``voiced_edge``, ``risky``, ``other_speaking``) is analysis
    output, not ownership; a kept pending copy would absorb its fresh duplicate
    in coalescing and drop out of the proposal.  Applied review-only
    proposals (acoustic, repetition, restart) and applied review-flagged
    ``filler:`` / ``pause:`` cuts are kept; applied ordinary ones regenerate.
    Everything else (manual / NL / focus edits) is kept.
    """
    reason = decision.reason or ""
    policy = decision_policy(decision)
    if policy is not None and policy.proposal_review:
        return decision.applied
    if is_filler_reason(reason) or is_pause_reason(reason):
        return decision.applied and decision.review_required
    return True


def propose_tighten_replaces(project: EpisodeProject) -> bool:
    """True when a ``replace_existing`` re-proposal would drop any existing decision."""
    return any(not keep_on_reproposal(e) for e in project.edit_decisions)


def _edit_payload(
    decision: EditDecision, audio_check: dict[str, str] | None = None
) -> dict[str, Any]:
    """One proposal row: the decision, its plain-words label, suggested action and review kind, its audio check."""
    row = decision.model_dump(exclude={"bound_pad"})
    row.update(review_fields(decision.reason))
    if audio_check is not None:
        row["audio_check"] = audio_check
    return row


def held_summary_suffix(count: int) -> str:
    return (
        f"; {count} of them the audio checks would hold "
        "(`podcast edit held` lists each with its reason)"
    )


def audio_check_of(edit_id: str, held: Mapping[str, str | None]) -> dict[str, str] | None:
    """The ``audio_check`` of one row; ``None`` when the check claims nothing about it."""
    if edit_id not in held:
        return {"status": "clean"}
    reason = held[edit_id]
    return None if reason is None else {"status": "held", "reason": reason}


def _held_suffix(held: Mapping[str, str | None]) -> str:
    count = sum(reason is not None for reason in held.values())
    return held_summary_suffix(count) if count else ""


def with_audio_check(
    payload: dict[str, Any], held: dict[str, str | None], checked: bool
) -> dict[str, Any]:
    """The proposal payload with each row's audio check and the hold suffix, as ``TightenProposal`` builds it."""
    if not checked:
        return payload
    edits = [
        {**row, "audio_check": check}
        if (check := audio_check_of(row["id"], held)) is not None
        else row
        for row in payload["edits"]
    ]
    return {**payload, "edits": edits, "summary": payload["summary"] + _held_suffix(held)}


@dataclass(frozen=True)
class TightenProposal:
    """Pending filler/pause decisions plus counted discourse and backchannel skips."""

    decisions: list[EditDecision]
    skip_counts: dict[str, int]
    # Edit id -> why Approve all would hold it, from running the approval on a scratch copy.
    # ``checked`` is False when that run could not read the audio: no row then claims "clean".
    held: dict[str, str | None] = field(default_factory=dict)
    checked: bool = False

    def audio_check(self, decision: EditDecision) -> dict[str, str] | None:
        return audio_check_of(decision.id, self.held) if self.checked else None

    def summary(self) -> str:
        text = format_tighten_propose_summary(self.decisions, self.skip_counts)
        return text + _held_suffix(self.held)

    def to_payload(self) -> dict[str, Any]:
        """JSON-ready payload matching the ``propose_edits`` MCP tool's shape."""
        return {
            "operation": "propose_edits",
            "edits": [_edit_payload(e, self.audio_check(e)) for e in self.decisions],
            "skip_counts": self.skip_counts,
            "summary": self.summary(),
        }


def _working_edit_decisions_copy(
    project: EpisodeProject, edit_decisions: list[EditDecision]
) -> EpisodeProject:
    """Shallow-copy ``project`` and ``editorial`` with freshly copied ``edit_decisions``."""
    editorial = project.editorial.model_copy()
    editorial.__dict__["edit_decisions"] = [e.model_copy(deep=True) for e in edit_decisions]
    working = project.model_copy()
    working.__dict__["editorial"] = editorial
    return working


def _apply_and_coalesce_cuts(
    project: EpisodeProject,
    resolved: list[Any],
    *,
    retained: list[EditDecision] | None,
    defaults: dict[str, Any],
    cfg: dict[str, Any],
    timeline_caches: Any,
    audio_caches: Mapping[str, TrackAudioCache],
    skip_counts: dict[str, int],
    session_air: SessionAir | None = None,
) -> tuple[list[EditDecision], list[EditDecision]]:
    """Apply resolved cuts on a working copy, coalesce per track, and flag possible words."""
    timeline = session_air.timeline if session_air is not None else None
    initial = retained if retained is not None else project.edit_decisions
    working = _working_edit_decisions_copy(project, initial)
    pin_ignored_word_regions(working)
    # Apply serially, in the same order the candidates were gathered, so decision
    # ordering/coalescing behavior is identical to the fully-serial path.
    proposed: list[EditDecision] = [
        _apply_analyzed_cut(
            working, result, defaults=defaults, timeline_caches=timeline_caches, timeline=timeline
        )
        for result in resolved
    ]
    proposed_ids = {decision.id for decision in proposed}
    verified_ids = {
        d.id
        for d, result in zip(proposed, resolved, strict=True)
        if not is_pause_reason(d.reason) or result.pause_verified_for_coalesce
    }
    # Transcript order, not a set: coalescing moves each track's decisions to the
    # end, so the proposal's order must not depend on string hashing.
    for track_id in dict.fromkeys(t.track_id for t in project.transcripts):
        transcript_cuts.coalesce_edits(
            working,
            track_id=track_id,
            defaults=cfg,
            skip_counts=skip_counts,
            merge_ids=proposed_ids,
            verified_ids=verified_ids,
            timeline=timeline,
            session_air=session_air,
        )
    this_run = [e for e in working.edit_decisions if e.id in proposed_ids]
    _flag_possible_words(project, cfg, this_run, audio_caches, skip_counts)
    return working.edit_decisions, this_run


def _speaker_workers(speaker_context: Any) -> int:
    return min(8, cpu_budget()) if speaker_context is not None and speaker_context.profiles else 1


def _voices(project: EpisodeProject) -> list[Transcript]:
    """What the voices say. Another track's words, such as a song's, are no fillers of theirs."""
    wordless = wordless_tracks(project)
    return [t for t in heard_transcripts(project) if t.track_id not in wordless]


@dataclass(frozen=True)
class _TightenWorkspace:
    timeline: SessionTimeline
    peer_indexes: Any
    track_ids: set[str]
    configured_workers: int


@dataclass(frozen=True)
class _TightenGatherResult:
    candidates: list[_CutCandidate]
    skip_counts: dict[str, int]
    audio_caches: dict[str, TrackAudioCache]
    has_acoustic_gaps: bool


def _gather_tighten_candidates(
    project: EpisodeProject,
    cfg: dict[str, Any],
    ws: _TightenWorkspace,
) -> _TightenGatherResult:
    acoustic_cfg = AcousticGapConfig.from_tighten(cfg.get("tighten"))
    # The iterator only reads transcript words. Each gather owns its iterator
    # after this first peek, including the first gap it found.
    scans = [(t, _eligible_acoustic_gaps(t, acoustic_cfg)) for t in _voices(project)]
    has_acoustic_gaps = any(gaps is not None for _, gaps in scans)
    audio_cache_workers = ws.configured_workers or None
    # Acoustic gathering and candidate analysis may need the dialogue peers.
    # Decode their raw audio once on the caller's thread, when first needed.
    audio_caches = (
        build_track_audio_caches(project, ws.track_ids, max_workers=audio_cache_workers)
        if has_acoustic_gaps
        else {}
    )
    copy_lags = (
        PeerCopyLags(project)
        if any(gaps is not None and t.track_id in audio_caches for t, gaps in scans)
        else None
    )
    # Serial unless the user sets N >= 2 or enrolled speaker profiles are loaded: on the
    # 4-CPU synthetic benchmark threads lost at 150 to 2400 words because the analysis is
    # GIL-bound Python (#2364), but the speaker-embedding model releases the GIL.
    max_workers = ws.configured_workers or 1

    def _gather(
        scan: tuple[Transcript, AcousticGapPairs | None],
    ) -> tuple[list[_CutCandidate], dict[str, int]]:
        transcript, gaps = scan
        # Per-track skip counts: each worker fills its own dict, merged below.
        counts: dict[str, int] = {}
        found = _collect_candidates(
            transcript,
            cfg,
            project=project,
            skip_counts=counts,
            peer_indexes=ws.peer_indexes,
            timeline=ws.timeline,
        )
        if gaps is not None:
            found = _add_acoustic_candidates(
                found,
                transcript,
                cfg,
                gaps=gaps,
                project=project,
                audio_cache=audio_caches.get(transcript.track_id),
                audio_caches=audio_caches,
                copy_lags=copy_lags,
                skip_counts=counts,
            )
        return found, counts

    # Gather candidates per transcript (serial unless N >= 2; the acoustic gap scan is
    # per-gap DSP), keeping transcript order -- the same order
    # analyze_fillers_and_pauses visits them in -- so one analysis pass
    # covers all tracks instead of one track at a time.
    skip_counts: dict[str, int] = {}
    candidates: list[_CutCandidate] = []
    for found, counts in run_parallel(scans, _gather, max_workers=max_workers):
        candidates.extend(found)
        for key, n in counts.items():
            skip_counts[key] = skip_counts.get(key, 0) + n
    return _TightenGatherResult(
        candidates=candidates,
        skip_counts=skip_counts,
        audio_caches=audio_caches,
        has_acoustic_gaps=has_acoustic_gaps,
    )


def _analyze_and_apply_cuts(
    project: EpisodeProject,
    cfg: dict[str, Any],
    defaults: dict[str, Any],
    ws: _TightenWorkspace,
    gather: _TightenGatherResult,
    *,
    retained: list[EditDecision] | None,
    cleanup: ExitStack,
) -> tuple[list[EditDecision], list[EditDecision]]:
    audio_caches = (
        gather.audio_caches
        if gather.has_acoustic_gaps
        else build_track_audio_caches(
            project, ws.track_ids, max_workers=ws.configured_workers or None
        )
    )
    speaker_context = _speaker_cut_context(project)
    # The automatic count is cpu_budget, not the pool default of cpu_budget + 2: the
    # extra threads only oversubscribe the ONNX session's own intra-op threads, and on a
    # 1-2 core machine they buy nothing.
    analysis_workers = ws.configured_workers or _speaker_workers(speaker_context)
    word_indexes = _word_indexes(project, gather.candidates)
    session_air = SessionAir(
        project, audio_caches=audio_caches, word_indexes=word_indexes, timeline=ws.timeline
    )
    cleanup.callback(session_air.release)
    candidates = pause_stretches(project, gather.candidates, cfg, session_air, ws.peer_indexes)
    # Built here on the caller's thread (a pool worker would wait on the project lock
    # that ``mutate`` holds, #1471) and shared with the apply below, whose
    # cut-speech assessment would otherwise re-read each window from disk (#2364).
    timeline_caches = shared_timeline_rms_caches(project, defaults=cfg)
    results = analyze_candidates(
        project,
        candidates,
        cfg,
        audio_caches=audio_caches,
        speaker_context=speaker_context,
        peer_indexes=ws.peer_indexes,
        word_indexes=word_indexes,
        timeline_caches=timeline_caches,
        session_air=session_air,
        max_workers=analysis_workers,
    )
    resolved = _resolve_analyzed_cuts(
        candidates,
        results,
        existing=retained if retained is not None else list(project.edit_decisions),
        muted=muted_source_spans(project),
        skip_counts=gather.skip_counts,
        project=project,
        timeline=ws.timeline,
    )
    return _apply_and_coalesce_cuts(
        project,
        resolved,
        retained=retained,
        defaults=defaults,
        cfg=cfg,
        timeline_caches=timeline_caches,
        audio_caches=audio_caches,
        skip_counts=gather.skip_counts,
        session_air=session_air,
    )


def propose_tighten_edits(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    replace_existing: bool = True,
    edit_mode: str | None = None,
    intensity: str | None = None,
) -> TightenProposal:
    """Propose tighten decisions (never applies).

    ``intensity`` (light/medium/aggressive) overrides ``tighten.intensity``; see
    :mod:`podcast_mcp.edits.tighten_intensity`.
    """
    cfg = with_tighten_intensity(defaults, intensity)
    if edit_mode is not None:
        cfg["tighten"]["edit_mode"] = normalize_edit_mode(edit_mode)
    # Decide what re-proposal keeps now, but only mutate the project after the
    # DSP gather/analysis below succeeds (the pipeline step path has no
    # ProjectWorkspace.mutate rollback).
    retained = (
        [e for e in project.edit_decisions if keep_on_reproposal(e)] if replace_existing else None
    )

    # Share path resolutions, recording stats, and file decodes across gather, analysis,
    # and the working-copy apply/coalesce (only working.edit_decisions mutates; #2364).
    with batch_scope(), ExitStack() as cleanup:
        pin_ignored_word_regions(project)
        ws = _TightenWorkspace(
            timeline=SessionTimeline(project, frozen=True),
            peer_indexes=peer_speech_indexes(project),
            track_ids={*dialogue_track_ids(project), *(t.track_id for t in project.transcripts)},
            configured_workers=cfg.get("performance", {}).get("max_workers") or 0,
        )
        gather = _gather_tighten_candidates(project, cfg, ws)
        if not gather.candidates:
            # Commit the same replacement policy after gathering succeeds.
            # Keeping all rows uses the copied list the ordinary path would publish.
            project.edit_decisions = (
                retained if retained is not None else deepcopy(project.edit_decisions)
            )
            return TightenProposal(decisions=[], skip_counts=dict(gather.skip_counts))
        edit_decisions, this_run = _analyze_and_apply_cuts(
            project,
            cfg,
            defaults,
            ws,
            gather,
            retained=retained,
            cleanup=cleanup,
        )
    project.edit_decisions = edit_decisions
    return TightenProposal(decisions=this_run, skip_counts=dict(gather.skip_counts))


def _flag_possible_words(
    project: EpisodeProject,
    cfg: dict[str, Any],
    decisions: list[EditDecision],
    audio_caches: Mapping[str, TrackAudioCache],
    skip_counts: dict[str, int],
) -> None:
    """Mark acoustic proposals the project's Whisper hears as a word (``:possible_word``)."""
    if not AcousticGapConfig.from_tighten(cfg.get("tighten")).word_probe:
        return
    acoustic = sum(1 for d in decisions if is_acoustic_filler_reason(d.reason))
    if not acoustic:
        return

    def window(track_id: str, start: float, end: float) -> np.ndarray | None:
        cache = audio_caches.get(track_id)
        if cache is None or int(cache.waveform.sample_rate) != WHISPER_SAMPLE_RATE:
            return None
        return cache.window(start, end)

    try:
        flag_possible_words(
            decisions,
            window,
            whisper_span_transcriber(cfg),
            {
                t.track_id: normalize_language(t.asr_language) or normalize_language(t.language)
                for t in project.transcripts
            },
            skip_counts,
        )
    except (WhisperWeightsMissingError, ModelMissing):
        skip_counts["word_probe:unavailable"] = acoustic


def apply_tighten_decisions(project: EpisodeProject, defaults: EffectiveConfig) -> int:

    return apply_auto_edits(project, defaults)

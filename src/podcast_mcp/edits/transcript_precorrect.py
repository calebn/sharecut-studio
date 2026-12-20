from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.glossary_match import (
    TokenIndex,
    build_token_index,
    find_glossary_phrase_matches,
    find_glossary_word_matches,
    normalised_preserve,
)
from podcast_mcp.edits.transcript_correct import (
    apply_corrections_to_transcript,
    apply_transcript_corrections,
)
from podcast_mcp.edits.transcript_reconcile import overlap_duplicate_report
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.asr_timing import word_duration_is_anomalous
from podcast_mcp.engines.audio_audit import (
    build_reconciliation_caches,
    compute_word_audibility_map,
)
from podcast_mcp.engines.bleed_text_match import pair_word, pair_word_key
from podcast_mcp.engines.transcribe import collect_anomalous_asr_duration_flags
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.project.transcript_context import (
    CrossTrackConfig,
    ReplacementRule,
    TranscriptContext,
    load_transcript_context,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import ProgressReporter, resolve_progress_task
from podcast_mcp.util.wer import normalize_token


class PrecorrectOutcome(TypedDict):
    applied: bool
    glossary_applied: int
    cross_track_applied: int
    speaker_ran: bool
    speaker_skipped_reason: str | None
    report_path: str | None
    report: Mapping[str, Any]


@dataclass
class PrecorrectResult:
    applied: bool = False
    glossary_applied: int = 0
    cross_track_applied: int = 0
    speaker_ran: bool = False
    speaker_skipped_reason: str | None = None
    report_path: str | None = None
    report: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> PrecorrectOutcome:
        return {
            "applied": self.applied,
            "glossary_applied": self.glossary_applied,
            "cross_track_applied": self.cross_track_applied,
            "speaker_ran": self.speaker_ran,
            "speaker_skipped_reason": self.speaker_skipped_reason,
            "report_path": self.report_path,
            "report": self.report,
        }


def _in_skip_span(start: float, ctx: TranscriptContext) -> bool:
    return any(span.start_sec <= start < span.end_sec for span in ctx.skip_spans)


def _is_filler(text: str, ctx: TranscriptContext) -> bool:
    tok = normalize_token(text)
    return tok in ctx.filler_tokens


def _text_similarity(
    a: str,
    b: str,
    *,
    min_substring_len_ratio: float = 0.6,
) -> float:
    na, nb = normalize_token(a), normalize_token(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if shorter in longer and len(shorter) / len(longer) >= min_substring_len_ratio:
        return max(0.55, ratio)
    return ratio


def _duration_mismatch(
    pair: dict[str, Any],
    cfg: CrossTrackConfig,
) -> bool:
    """True when ASR stretch makes a cross-track rewrite unsafe."""
    dur_a = max(0.0, float(pair.get("end_a", 0)) - float(pair.get("start_a", 0)))
    dur_b = max(0.0, float(pair.get("end_b", 0)) - float(pair.get("start_b", 0)))
    if dur_a <= 0 or dur_b <= 0:
        return True
    overlap = float(pair.get("overlap_sec", 0))
    both_well_covered = (
        overlap / dur_a >= cfg.min_overlap_of_both_frac
        and overlap / dur_b >= cfg.min_overlap_of_both_frac
    )
    return not both_well_covered and (
        max(dur_a, dur_b) / min(dur_a, dur_b) > cfg.max_duration_ratio
        or max(dur_a, dur_b) > cfg.max_word_duration_sec
    )


def _has_stretched_word(pair: dict[str, Any], max_word_sec: float) -> bool:
    """Either word is a stretched ASR token, which the queue already carries once as
    ``anomalous_word_duration``; its overlap pairs add nothing to review."""
    return any(
        word_duration_is_anomalous(
            float(pair.get(f"end_{side}", 0)) - float(pair.get(f"start_{side}", 0)),
            max_word_sec,
        )
        for side in ("a", "b")
    )


def _word_confidence(w: TranscriptWord) -> float:
    return w.confidence if w.confidence is not None else 1.0


def _audibility_score(status: str | None) -> int:
    if status == "audible":
        return 3
    if status == "deferred":
        return 2
    if status == "bleed":
        return 1
    if status == "inaudible":
        return 0
    return 1


def _is_person_fix(word: TranscriptWord) -> bool:
    return word.confidence == 1.0 and word.alignment_score is None


@dataclass(frozen=True)
class GlossaryHit:
    start: int
    end: int
    replacement: str


def _rule_candidates(
    tr_words: list[TranscriptWord],
    rule: ReplacementRule,
    preserve: set[str],
    index: TokenIndex,
    ctx: TranscriptContext,
) -> list[GlossaryHit]:
    if rule.match_type == "word":
        found = find_glossary_word_matches(tr_words, rule, preserve, index)
    else:
        found = find_glossary_phrase_matches(tr_words, rule, preserve, index)
    return [
        GlossaryHit(start, end, repl)
        for start, end, repl in found
        if not _in_skip_span(tr_words[start].start, ctx)
        and not any(w.ignored for w in tr_words[start : end + 1])
    ]


def _is_held_back(tr_words: list[TranscriptWord], rule: ReplacementRule, hit: GlossaryHit) -> bool:
    return rule.learned and any(_is_person_fix(w) for w in tr_words[hit.start : hit.end + 1])


def _rule_hits(
    tr_words: list[TranscriptWord],
    rule: ReplacementRule,
    preserve: set[str],
    index: TokenIndex,
    ctx: TranscriptContext,
) -> list[GlossaryHit]:
    return [
        hit
        for hit in _rule_candidates(tr_words, rule, preserve, index, ctx)
        if not _is_held_back(tr_words, rule, hit)
    ]


def count_glossary_hits(
    project: EpisodeProject, ctx: TranscriptContext, rule: ReplacementRule
) -> int:
    preserve = normalised_preserve(ctx.preserve_tokens)
    return sum(
        len(_rule_hits(tr.words, rule, preserve, build_token_index(tr.words), ctx))
        for tr in project.transcripts
    )


@dataclass
class TranscriptFixes:
    transcript: Transcript
    words: list[dict[str, Any]] = field(default_factory=list)
    phrases: list[dict[str, Any]] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.words) + len(self.phrases)

    def rows(self) -> list[dict[str, Any]]:
        tr = self.transcript
        ident = {"track_id": tr.track_id, "source_id": tr.source_id}
        return [
            *({**ident, "kind": "word", **item} for item in self.words),
            *({**ident, "kind": "phrase", **item} for item in self.phrases),
        ]


def _bounds(item: Mapping[str, Any]) -> tuple[int, int]:
    if "word_index" in item:
        return int(item["word_index"]), int(item["word_index"])
    return int(item["start_word_index"]), int(item["end_word_index"])


@dataclass
class GlossaryPlan:
    transcripts: list[TranscriptFixes] = field(default_factory=list)
    held_back: int = 0
    learned_ids: tuple[str, ...] = ()
    token: str = ""

    @property
    def count(self) -> int:
        return sum(fixes.count for fixes in self.transcripts)

    def rows(self) -> list[dict[str, Any]]:
        return [row for fixes in self.transcripts for row in fixes.rows()]


def _plan_token(plan: GlossaryPlan) -> str:
    entries = []
    for fixes in plan.transcripts:
        tr = fixes.transcript
        for item in (*fixes.words, *fixes.phrases):
            first, last = _bounds(item)
            before = " ".join(w.text for w in tr.words[first : last + 1])
            entries.append([tr.track_id, tr.source_id or "", first, last, before, item["text"]])
    entries.sort()
    body = json.dumps([entries, sorted(plan.learned_ids)], ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def _plan_transcript(
    tr: Transcript,
    rules: list[ReplacementRule],
    preserve: set[str],
    ctx: TranscriptContext,
    *,
    only_learned: bool,
) -> tuple[TranscriptFixes, int]:
    fixes = TranscriptFixes(tr)
    held = 0
    token_index = build_token_index(tr.words)
    claimed: set[int] = set()
    for rule in rules:
        learned_mark: dict[str, Any] = {"learned": True} if rule.learned else {}
        for hit in _rule_candidates(tr.words, rule, preserve, token_index, ctx):
            span = range(hit.start, hit.end + 1)
            if any(i in claimed for i in span):
                continue
            if _is_held_back(tr.words, rule, hit):
                held += 1
                continue
            claimed.update(span)
            if only_learned and not rule.learned:
                continue
            if rule.match_type == "word":
                fixes.words.append(
                    {
                        "word_index": hit.start,
                        "text": hit.replacement,
                        "match": rule.match,
                        **learned_mark,
                    }
                )
            else:
                fixes.phrases.append(
                    {
                        "start_word_index": hit.start,
                        "end_word_index": hit.end,
                        "text": hit.replacement,
                        "match": rule.match,
                        **learned_mark,
                    }
                )
    return fixes, held


def _learned_ids(ctx: TranscriptContext) -> tuple[str, ...]:
    return tuple(row.id for row in ctx.learned_replacements if ctx.learned_is_active(row))


def plan_glossary_fixes(
    project: EpisodeProject, ctx: TranscriptContext, *, only_learned: bool = False
) -> GlossaryPlan:
    preserve = normalised_preserve(ctx.preserve_tokens)
    rules = ctx.glossary_rules()
    plan = GlossaryPlan(learned_ids=_learned_ids(ctx))
    for tr in project.transcripts:
        fixes, held = _plan_transcript(tr, rules, preserve, ctx, only_learned=only_learned)
        plan.held_back += held
        if fixes.count:
            plan.transcripts.append(fixes)
    plan.token = _plan_token(plan)
    return plan


def apply_glossary_plan(plan: GlossaryPlan) -> None:
    for fixes in plan.transcripts:
        apply_corrections_to_transcript(
            fixes.transcript, words=fixes.words, phrases=fixes.phrases, keep_evidence=True
        )


def run_glossary_pass(
    project: EpisodeProject,
    ctx: TranscriptContext,
    *,
    dry_run: bool = True,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    preserve = normalised_preserve(ctx.preserve_tokens)
    rules = ctx.glossary_rules()
    plan = GlossaryPlan(learned_ids=_learned_ids(ctx))
    total_words = sum(len(tr.words) for tr in project.transcripts)

    with resolve_progress_task(
        "precorrect-glossary",
        "Glossary pass",
        total=max(total_words, 1),
        prefer_parent=False,
        progress=progress,
    ) as task:
        scanned = 0
        for tr in project.transcripts:
            fixes, held = _plan_transcript(tr, rules, preserve, ctx, only_learned=False)
            plan.held_back += held
            if fixes.count:
                plan.transcripts.append(fixes)
            scanned += len(tr.words)
            if scanned % 50 == 0 or scanned == total_words:
                task.advance_to(scanned, total=total_words)

    if not dry_run:
        apply_glossary_plan(plan)
    rows = plan.rows()
    return {"count": len(rows), "fixes": rows}


def _pick_winner(
    pair: dict[str, Any],
    margin: float,
) -> str | None:
    score_a = _audibility_score(pair.get("status_a"))
    score_b = _audibility_score(pair.get("status_b"))
    conf_a = pair.get("confidence_a", 1.0)
    conf_b = pair.get("confidence_b", 1.0)
    total_a = score_a + conf_a
    total_b = score_b + conf_b
    if abs(total_a - total_b) < margin:
        return None
    return pair["track_a"] if total_a > total_b else pair["track_b"]


def _populate_pair_metadata(project: EpisodeProject, pair: dict[str, Any]) -> None:
    for side in ("a", "b"):
        w = pair_word(project, pair_word_key(pair, side))
        if w is not None:
            pair[f"confidence_{side}"] = _word_confidence(w)
            pair.setdefault(f"end_{side}", w.end)
            pair.setdefault(f"start_{side}", w.start)


def run_cross_track_sync(
    project: EpisodeProject,
    ctx: TranscriptContext,
    *,
    dry_run: bool = True,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Rewrite a garbled word on one mic from its clearer copy on the other.

    Two mics carry one utterance only on a pair with a measured bleed path
    (``TrackRmsCacheSet.echo_pairs``), so only those pairs are candidates: a text mismatch
    on any other pair is two people talking, neither fixed nor deferred (#774).
    """
    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    caches = build_reconciliation_caches(project, defaults=defaults)
    rows = compute_word_audibility_map(
        project, policy=pol, progress=progress, caches=caches, defaults=defaults
    )
    report = overlap_duplicate_report(
        project,
        policy=pol,
        audibility=rows,
        include_suppressed_bleed=True,
        defaults=defaults,
    )
    bleed_pairs = {frozenset((p.source_track_id, p.bleed_track_id)) for p in caches.echo_pairs()}
    cfg = ctx.cross_track

    candidates = [
        p
        for p in report.get("pairs", [])
        if not p.get("text_match")
        and float(p.get("overlap_sec", 0)) >= cfg.min_overlap_sec
        and frozenset((p["track_a"], p["track_b"])) in bleed_pairs
    ]

    applied: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []

    with resolve_progress_task(
        "precorrect-cross-track",
        "Cross-track sync",
        total=max(len(candidates), 1),
        prefer_parent=False,
        progress=progress,
    ) as task:
        for idx, pair in enumerate(candidates):
            _populate_pair_metadata(project, pair)

            sim = _text_similarity(
                pair["text_a"],
                pair["text_b"],
                min_substring_len_ratio=cfg.min_substring_len_ratio,
            )
            if _duration_mismatch(pair, cfg):
                if not _has_stretched_word(pair, pol.max_word_audibility_sec):
                    deferred.append({**pair, "reason": "duration_mismatch", "similarity": sim})
                if (idx + 1) % 50 == 0:
                    task.advance_to(idx + 1)
                continue
            if sim < cfg.min_similarity:
                if pair.get("status_a") == "bleed" or pair.get("status_b") == "bleed":
                    deferred.append({**pair, "reason": "low_similarity", "similarity": sim})
                if (idx + 1) % 50 == 0:
                    task.advance_to(idx + 1)
                continue

            winner = _pick_winner(pair, cfg.confidence_margin)
            if winner is None:
                deferred.append({**pair, "reason": "ambiguous_audibility", "similarity": sim})
                if (idx + 1) % 50 == 0:
                    task.advance_to(idx + 1)
                continue

            if winner == pair["track_a"]:
                loser = pair_word_key(pair, "b")
                source_text = pair["text_a"]
                loser_start = pair["start_b"]
            else:
                loser = pair_word_key(pair, "a")
                source_text = pair["text_b"]
                loser_start = pair["start_a"]
            loser_track, loser_source, loser_idx = loser

            tr = project.transcript_for_track(loser_track)
            # Corrections address a lane's first transcript; a later take's word waits.
            if not tr or tr.key != (loser_track, loser_source) or loser_idx >= len(tr.words):
                continue
            loser_word = tr.words[loser_idx]
            if _in_skip_span(loser_start, ctx) or _is_filler(loser_word.text, ctx):
                continue
            if normalize_token(loser_word.text) == normalize_token(source_text):
                continue

            fix = {
                "track_id": loser_track,
                "word_index": loser_idx,
                "old_text": loser_word.text,
                "new_text": source_text,
                "winner_track": winner,
                "similarity": round(sim, 3),
            }
            applied.append(fix)
            if not dry_run:
                apply_transcript_corrections(
                    project,
                    loser_track,
                    words=[{"word_index": loser_idx, "text": source_text}],
                    keep_evidence=True,
                    source_id=tr.source_id,
                )

            if (idx + 1) % 50 == 0:
                task.advance_to(idx + 1)

        if candidates:
            task.advance_to(len(candidates))
        else:
            task.advance(0)

    return {
        "count": len(applied),
        "fixes": applied,
        "deferred_low_similarity": deferred,
    }


def _bleed_stats(project: EpisodeProject) -> tuple[int, float]:
    bleed = 0
    total = 0
    for tr in project.transcripts:
        for w in tr.words:
            if w.ignored:
                continue
            if w.audibility_status == "bleed":
                bleed += 1
                total += 1
                continue
            if w.suppressed:
                continue
            total += 1
    ratio = bleed / total if total else 0.0
    return bleed, ratio


def _should_run_speaker(
    project: EpisodeProject,
    ctx: TranscriptContext,
    deferred: list[dict[str, Any]],
) -> tuple[bool, str]:
    cfg = ctx.speaker_id
    if cfg.mode == "never":
        return False, "speaker_id.mode is never"
    if cfg.mode == "always":
        return True, ""
    bleed_count, bleed_ratio = _bleed_stats(project)
    if bleed_count >= cfg.bleed_word_threshold:
        return True, ""
    if bleed_ratio >= cfg.bleed_ratio_threshold:
        return True, ""
    low_sim = [d for d in deferred if d.get("reason") == "low_similarity"]
    if low_sim:
        return True, ""
    return False, (f"bleed below thresholds ({bleed_count} words, {bleed_ratio:.3f} ratio)")


def _scan_garble_hits(project: EpisodeProject, patterns: list[str]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for pattern in patterns:
        if not pattern:
            continue
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error:
            continue
        for tr in project.transcripts:
            for i, w in enumerate(tr.words):
                if w.suppressed:
                    continue
                if rx.search(w.text):
                    hits.append(
                        {
                            "track_id": tr.track_id,
                            "word_index": i,
                            "text": w.text,
                            "start": w.start,
                            "pattern": pattern,
                        }
                    )
    return hits


def run_precorrect_transcript(
    project: EpisodeProject,
    *,
    dry_run: bool = True,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    context: TranscriptContext | None = None,
    defaults: EffectiveConfig,
) -> PrecorrectResult:
    ctx = context or load_transcript_context(project.workspace_path(), defaults=defaults)
    result = PrecorrectResult()

    with resolve_progress_task(
        "precorrect",
        "Precorrecting transcript",
        total=3,
        prefer_parent=True,
        progress=progress,
    ) as task:
        glossary_report = run_glossary_pass(project, ctx, dry_run=dry_run, progress=None)
        task.advance(1, message="Glossary done")

        cross_report = run_cross_track_sync(
            project,
            ctx,
            dry_run=dry_run,
            policy=policy,
            progress=None,
            defaults=defaults,
        )
        task.advance(1, message="Cross-track done")

        deferred_sync = cross_report.get("deferred_low_similarity", [])
        speaker_report: dict[str, Any] = {"ran": False, "skipped_reason": None}
        run_speaker, skip_reason = _should_run_speaker(project, ctx, deferred_sync)
        if run_speaker:
            try:
                from podcast_mcp.engines.speaker_id import run_speaker_attribution

                speaker_report = run_speaker_attribution(
                    project, ctx, dry_run=dry_run, policy=policy, progress=None
                )
                result.speaker_ran = True
            except ImportError as exc:
                skip_reason = (
                    "speaker model not downloaded"
                    if isinstance(exc, ModelMissing)
                    else "speaker recognition unavailable"
                )
                task.message(skip_reason)
                speaker_report = {"ran": False, "skipped_reason": skip_reason}
        else:
            task.message(f"Speaker pass skipped: {skip_reason}")
            speaker_report = {"ran": False, "skipped_reason": skip_reason}
        result.speaker_skipped_reason = speaker_report.get("skipped_reason") or skip_reason
        task.advance(1, message="Speaker pass done")

        deferred: list[dict[str, Any]] = []
        for item in deferred_sync:
            deferred.append(
                {
                    "kind": item.get("reason") or "low_similarity",
                    "track_a": item.get("track_a"),
                    "track_b": item.get("track_b"),
                    "text_a": item.get("text_a"),
                    "text_b": item.get("text_b"),
                    "start_a": item.get("start_a"),
                    "similarity": item.get("similarity"),
                }
            )
        pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
        for flag in collect_anomalous_asr_duration_flags(
            project,
            max_word_sec=pol.max_word_audibility_sec,
            mutate=not dry_run,
        ):
            deferred.append(
                {
                    "kind": "anomalous_word_duration",
                    "track_id": flag.get("track_id"),
                    "word_index": flag.get("word_index"),
                    "text": flag.get("text"),
                    "start": flag.get("start"),
                    "end": flag.get("end"),
                    "duration_sec": flag.get("duration_sec"),
                }
            )
        garble_hits = _scan_garble_hits(project, ctx.garble_patterns)

        report = {
            "glossary": glossary_report,
            "speaker_attribution": speaker_report,
            "cross_track": cross_report,
            "deferred_queue": deferred,
            "garble_hits": garble_hits,
            "dry_run": dry_run,
        }
        result.report = report
        result.glossary_applied = glossary_report.get("count", 0)
        result.cross_track_applied = cross_report.get("count", 0)
        result.applied = not dry_run and (
            result.glossary_applied > 0
            or result.cross_track_applied > 0
            or speaker_report.get("attributions_changed", 0) > 0
            or speaker_report.get("attributions_would_change", 0) > 0
        )

        out = project.artifacts_dir() / "transcript_precorrect_report.json"
        write_json_atomic(out, report)
        result.report_path = str(out)

        if not dry_run:
            from podcast_mcp.edits.transcript_refine_status import REFINE_GATE

            REFINE_GATE.mark_pending(project)

        task.message("Report written")

    return result

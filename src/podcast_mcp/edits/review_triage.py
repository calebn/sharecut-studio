"""Unified single-call review triage bundle builder (edits, deferred queue, low-confidence words)."""

from __future__ import annotations

import bisect
import hashlib
import json
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, unsure_word_confidence
from podcast_mcp.edits.pause_prosody import load_pause_prosody_context
from podcast_mcp.edits.prosody_profile import load_track_profile
from podcast_mcp.edits.review_triage_rules import (
    BUCKET_RANK,
    TRIAGE_BUCKETS,
    TriageBucket,
    classify_edit_item,
    classify_word_item,
    edit_needs_triage,
    has_speech_cross_risk,
    word_review_flags,
)
from podcast_mcp.edits.source_removals import cut_label
from podcast_mcp.edits.tighten_reasons import reason_flags
from podcast_mcp.edits.unsure_words import unsure_words_by_edit
from podcast_mcp.engines.audio_audit import build_track_rms_caches, compute_word_audibility_map
from podcast_mcp.engines.level_profile import LevelProfile, recording_profile
from podcast_mcp.engines.off_record import heard_project
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import collapse_whitespace
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.word_spacing import spaced

log = logging.getLogger(__name__)

CAPTION_WINDOW_SEC = 3.5


@dataclass(frozen=True, slots=True)
class _TimedWord:
    tl_start: float
    tl_end: float
    word_index: int
    source_id: str | None
    word: TranscriptWord


@dataclass(frozen=True, slots=True)
class EditChecks:
    """What the slow audio checks found for the edits that they ran on."""

    held_reasons: Mapping[str, str] = field(default_factory=dict)
    unvouched: Mapping[str, str] = field(default_factory=dict)
    join_qa: Mapping[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(slots=True)
class _TriageContext:
    project: EpisodeProject
    defaults: EffectiveConfig
    timeline: SessionTimeline
    dialogue_ids: list[str]
    unsure_threshold: float
    audibility_by_key: dict[tuple[str, str | None, int], dict[str, Any]]
    profiles: dict[str, LevelProfile | None]
    rms_caches: TrackRmsCacheSet | None
    fresh_prosody_tracks: set[str]
    timed_words: dict[str, list[_TimedWord]]
    timed_starts: dict[str, list[float]]
    checks: EditChecks = field(default_factory=lambda: EditChecks())


@dataclass(frozen=True, slots=True)
class _ItemSpec:
    item_id: str
    item_kind: str
    bucket: TriageBucket
    track_id: str | None
    source_id: str | None
    start_sec: float
    end_sec: float
    tl_start: float
    tl_end: float
    text: str
    flags: list[str]
    recommendation: str
    acoustic: dict[str, Any]
    model: dict[str, Any]
    edit: dict[str, Any] | None = None
    word_ref: dict[str, Any] | None = None
    item_ref: str | None = None
    join_qa: dict[str, Any] | None = None
    timebase: str = "source"


def _opt_round(value: float | None, digits: int = 4) -> float | None:
    return round(float(value), digits) if value is not None else None


def _track_speaker(project: EpisodeProject, track_id: str) -> str:
    track = project.track_by_id(track_id)
    return (track.speaker or track.label or track_id) if track is not None else track_id


def _profile_floor_db(profile: LevelProfile | None) -> float | None:
    if profile is None or not profile.live:
        return None
    for candidate in (profile.audibility_floor_db, profile.voice_floor_db):
        if math.isfinite(candidate):
            return round(float(candidate), 2)
    return None


def _source_to_timeline_span(
    st: SessionTimeline,
    track_id: str,
    source_id: str | None,
    start: float,
    end: float,
) -> tuple[float, float]:
    s0 = SourceSec(float(start))
    s1 = SourceSec(float(end) if end > start else float(start) + 1e-3)
    mapped = (
        st.map_selected_source_span(track_id, source_id, s0, s1)
        if source_id is not None
        else st.map_source_span(track_id, s0, s1)
    )
    if mapped:
        tl_s = float(mapped[0][0])
        tl_e = float(mapped[-1][1]) if end > start else tl_s
        return tl_s, max(tl_s, tl_e)
    tl_start = st.source_to_timeline(track_id, SourceSec(start))
    tl_end = st.source_to_timeline(track_id, SourceSec(end))
    if tl_start is not None and tl_end is not None and tl_end >= tl_start:
        return float(tl_start), float(tl_end)
    if tl_start is not None:
        return float(tl_start), float(tl_start) + max(0.0, float(end) - float(start))
    return float(start), float(end)


def _build_context(
    project: EpisodeProject,
    defaults: EffectiveConfig,
) -> _TriageContext:
    st = SessionTimeline(project, frozen=True)
    dialogue_ids = dialogue_track_ids(project)
    rms_caches: TrackRmsCacheSet | None = None
    audibility_by_key: dict[tuple[str, str | None, int], dict[str, Any]] = {}
    try:
        rms_caches = build_track_rms_caches(project, defaults=defaults)
        for row in compute_word_audibility_map(project, caches=rms_caches, defaults=defaults):
            audibility_by_key[
                (str(row["track_id"]), row.get("source_id"), int(row["word_index"]))
            ] = row
    except Exception:
        log.debug("Track RMS cache/audibility map skipped during triage", exc_info=True)
        rms_caches = None

    profiles: dict[str, LevelProfile | None] = {}
    fresh_prosody_tracks: set[str] = set()
    for tid in dialogue_ids:
        try:
            profiles[tid] = recording_profile(project, tid)
        except Exception:
            log.debug(
                "Recording level profile skipped for track %s during triage", tid, exc_info=True
            )
            profiles[tid] = None
        try:
            lookup = load_track_profile(project, tid)
            if lookup.status == "fresh" and lookup.profile is not None and lookup.profile.segments:
                fresh_prosody_tracks.add(tid)
        except Exception:
            log.debug(
                "Prosody profile lookup skipped for track %s during triage", tid, exc_info=True
            )

    timed_words: dict[str, list[_TimedWord]] = {}
    timed_starts: dict[str, list[float]] = {}
    for tid in dialogue_ids:
        entries = [
            _TimedWord(
                *_source_to_timeline_span(st, tid, tr.source_id, w.start, w.end),
                idx,
                tr.source_id,
                w,
            )
            for tr in project.transcripts
            if tr.track_id == tid
            for idx, w in enumerate(tr.words)
        ]
        entries.sort(key=lambda item: (item.tl_start, item.tl_end, item.word_index))
        timed_words[tid] = entries
        timed_starts[tid] = [item.tl_start for item in entries]

    return _TriageContext(
        project=project,
        defaults=defaults,
        timeline=st,
        dialogue_ids=dialogue_ids,
        unsure_threshold=unsure_word_confidence(defaults),
        audibility_by_key=audibility_by_key,
        profiles=profiles,
        rms_caches=rms_caches,
        fresh_prosody_tracks=fresh_prosody_tracks,
        timed_words=timed_words,
        timed_starts=timed_starts,
    )


def _cross_track_captions(
    ctx: _TriageContext, tl_start: float, tl_end: float
) -> dict[str, dict[str, Any]]:
    win_start = max(0.0, tl_start - CAPTION_WINDOW_SEC)
    win_end = tl_end + CAPTION_WINDOW_SEC
    captions: dict[str, dict[str, Any]] = {}
    for tid in ctx.dialogue_ids:
        entries = ctx.timed_words.get(tid) or []
        starts = ctx.timed_starts.get(tid) or []
        lo = max(0, bisect.bisect_left(starts, win_start) - 8)
        hi = bisect.bisect_right(starts, win_end)
        audible: list[str] = []
        suppressed: list[str] = []
        suppressed_words: list[dict[str, Any]] = []
        for item in entries[lo:hi]:
            if item.tl_end < win_start or item.tl_start > win_end or item.word.ignored:
                continue
            w = item.word
            if w.suppressed:
                row = ctx.audibility_by_key.get((tid, item.source_id, item.word_index)) or {}
                suppressed.append(w.text)
                suppressed_words.append(
                    {
                        "text": w.text,
                        "start": round(float(w.start), 3),
                        "end": round(float(w.end), 3),
                        "timeline_start": round(item.tl_start, 3),
                        "timeline_end": round(item.tl_end, 3),
                        "dominant_track": w.dominant_track or row.get("dominant_track"),
                        "reason": row.get("reason") or w.audibility_status or "suppressed",
                    }
                )
            else:
                audible.append(w.text)
        captions[tid] = {
            "speaker": _track_speaker(ctx.project, tid),
            "audible_text": spaced(audible),
            "suppressed_text": spaced(suppressed),
            "suppressed_words": suppressed_words,
        }
    return captions


def _window_track_rms(ctx: _TriageContext, tl_start: float, tl_end: float) -> dict[str, float]:
    if ctx.rms_caches is None or tl_end <= tl_start:
        return {}
    levels: dict[str, float] = {}
    for tid in ctx.dialogue_ids:
        cache = ctx.rms_caches.get(tid)
        if cache is None:
            continue
        rms = cache.rms_db(tl_start, tl_end)
        if rms is not None and math.isfinite(rms):
            levels[tid] = round(float(rms), 2)
    return levels


def _acoustic_evidence(
    ctx: _TriageContext,
    track_id: str | None,
    tl_start: float,
    tl_end: float,
    *,
    word: TranscriptWord | None = None,
    aud_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row = aud_row or {}
    raw_rms = row.get("track_rms_db")
    track_rms = (
        {str(k): round(float(v), 2) for k, v in raw_rms.items()}
        if isinstance(raw_rms, Mapping) and raw_rms
        else _window_track_rms(ctx, tl_start, tl_end)
    )
    own_rms = (
        round(float(row["own_rms_db"]), 2)
        if row.get("own_rms_db") is not None
        else (track_rms.get(track_id) if track_id else None)
    )
    dominant = row.get("dominant_track") or (word.dominant_track if word else None)
    if dominant is None and track_rms:
        dominant = max(track_rms, key=track_rms.__getitem__)
    floor_db = _profile_floor_db(ctx.profiles.get(track_id) if track_id else None)
    floor_margin_db = (
        round(own_rms - floor_db, 2) if own_rms is not None and floor_db is not None else None
    )
    aud_status = row.get("audibility_status") or (word.audibility_status if word else None)
    aud_reason = row.get("reason")
    if aud_reason is None and aud_status == "bleed":
        aud_reason = "cross_track_bleed"
    elif aud_reason is None and aud_status == "inaudible":
        aud_reason = "below_audibility_threshold"
    copy_lag_ms = row.get("copy_lag_ms")
    return {
        "own_rms_db": own_rms,
        "track_rms_db": track_rms,
        "dominant_track": dominant,
        "copy_lag_ms": dict(copy_lag_ms) if isinstance(copy_lag_ms, Mapping) else {},
        "audibility_status": aud_status,
        "audibility_reason": aud_reason,
        "floor_db": floor_db,
        "floor_margin_db": floor_margin_db,
    }


def _model_evidence(word: TranscriptWord | None) -> dict[str, Any]:
    if word is None:
        return {
            "confidence": None,
            "segment_avg_logprob": None,
            "segment_no_speech_prob": None,
            "segment_compression_ratio": None,
            "alignment_score": None,
            "suspect_hallucination": False,
            "speaker_match_track": None,
            "speaker_match_score": None,
        }
    return {
        "confidence": _opt_round(word.confidence),
        "segment_avg_logprob": _opt_round(word.segment_avg_logprob),
        "segment_no_speech_prob": _opt_round(word.segment_no_speech_prob),
        "segment_compression_ratio": _opt_round(word.segment_compression_ratio),
        "alignment_score": _opt_round(word.alignment_score),
        "suspect_hallucination": bool(word.suspect_hallucination),
        "speaker_match_track": word.speaker_match_track,
        "speaker_match_score": _opt_round(word.speaker_match_score),
    }


def _prosody_evidence(
    ctx: _TriageContext, track_id: str | None, source_sec: float, *, timebase: str = "source"
) -> dict[str, float | None]:
    if timebase != "source" or not track_id or track_id not in ctx.fresh_prosody_tracks:
        return {"boundary_strength": None, "articulation_rate": None}
    rate, boundary = load_pause_prosody_context(ctx.project, track_id, source_sec)
    return {"boundary_strength": _opt_round(boundary), "articulation_rate": _opt_round(rate)}


def _make_item_row(ctx: _TriageContext, spec: _ItemSpec) -> dict[str, Any]:
    return {
        "item_id": spec.item_id,
        "item_kind": spec.item_kind,
        "bucket": spec.bucket,
        "priority_rank": BUCKET_RANK[spec.bucket],
        "track_id": spec.track_id,
        "source_id": spec.source_id,
        "start_sec": round(spec.start_sec, 4),
        "end_sec": round(spec.end_sec, 4),
        "timeline_start_sec": round(spec.tl_start, 4),
        "timeline_end_sec": round(spec.tl_end, 4),
        "text": spec.text,
        "flags": spec.flags,
        "edit": spec.edit,
        "word_ref": spec.word_ref,
        "item_ref": spec.item_ref,
        "cross_track_captions": _cross_track_captions(ctx, spec.tl_start, spec.tl_end),
        "acoustic": spec.acoustic,
        "model": spec.model,
        "prosody": _prosody_evidence(ctx, spec.track_id, spec.start_sec, timebase=spec.timebase),
        "join_qa": spec.join_qa,
        "recommendation": spec.recommendation,
    }


def _best_overlapping_word(
    ctx: _TriageContext, track_id: str | None, source_id: str | None, start: float, end: float
) -> tuple[Transcript, int, TranscriptWord] | None:
    if not track_id or (tr := ctx.project.transcript_for_source(track_id, source_id)) is None:
        return None
    best: tuple[float, int, TranscriptWord] | None = None
    for idx, word in enumerate(tr.words):
        if word.end <= start or word.start >= end:
            continue
        overlap = min(end, word.end) - max(start, word.start)
        if best is None or overlap > best[0]:
            best = (overlap, idx, word)
    return (tr, best[1], best[2]) if best is not None else None


def _collect_edit_items(
    ctx: _TriageContext,
) -> tuple[list[dict[str, Any]], set[tuple[str, str | None, int]]]:
    pending = [e for e in ctx.project.edit_decisions if not e.applied]
    unsure_by_edit = unsure_words_by_edit(ctx.project, pending, ctx.unsure_threshold)
    items: list[dict[str, Any]] = []
    covered: set[tuple[str, str | None, int]] = set()
    for edit in pending:
        unsure = unsure_by_edit.get(edit.id) or []
        held_reason = ctx.checks.held_reasons.get(edit.id)
        if not edit_needs_triage(edit, unsure, held_reason):
            continue
        tid = edit.track_id or (edit.track_ids[0] if edit.track_ids else None)
        tl_start, tl_end = (
            (float(edit.start), float(edit.end))
            if edit.timebase == "timeline" or tid is None
            else _source_to_timeline_span(ctx.timeline, tid, edit.source_id, edit.start, edit.end)
        )
        word_hit = (
            _best_overlapping_word(ctx, tid, edit.source_id, edit.start, edit.end)
            if edit.timebase == "source"
            else None
        )
        word, aud_row, word_ref = None, None, None
        if word_hit is not None:
            tr, widx, word = word_hit
            aud_row = ctx.audibility_by_key.get((tr.track_id, tr.source_id, widx))
            word_ref = {"track_id": tr.track_id, "source_id": tr.source_id, "word_index": widx}
            covered.add((tr.track_id, tr.source_id, widx))
        for uw in unsure:
            covered.add((str(uw["track_id"]), uw.get("source_id"), int(uw["word_index"])))
        acoustic = _acoustic_evidence(ctx, tid, tl_start, tl_end, word=word, aud_row=aud_row)
        model = _model_evidence(word)
        bucket, rec = classify_edit_item(
            edit,
            unsure_words=unsure,
            held_reason=held_reason,
            unvouched=ctx.checks.unvouched.get(edit.id),
            acoustic=acoustic,
            model=model,
        )
        speech_cross = has_speech_cross_risk(edit, held_reason)
        flags = sorted(reason_flags(edit.reason))
        for tag, active in (
            ("unsure_word", bool(unsure)),
            ("speech_crosses_cut", speech_cross),
            ("review_required", edit.review_required),
        ):
            if active and tag not in flags:
                flags.append(tag)
        items.append(
            _make_item_row(
                ctx,
                _ItemSpec(
                    item_id=f"edit:{edit.id}",
                    item_kind="edit_decision",
                    bucket=bucket,
                    track_id=tid,
                    source_id=edit.source_id,
                    start_sec=float(edit.start),
                    end_sec=float(edit.end),
                    tl_start=tl_start,
                    tl_end=tl_end,
                    text=cut_label(ctx.project, edit),
                    flags=flags,
                    recommendation=rec,
                    acoustic=acoustic,
                    model=model,
                    edit={
                        "id": edit.id,
                        "type": str(edit.type),
                        "reason": edit.reason,
                        "review_required": edit.review_required,
                        "held_reason": held_reason,
                        "speech_crosses_cut": speech_cross,
                        "unsure_words": list(unsure),
                        "triage_source": edit.triage_source,
                        "triage_rationale": edit.triage_rationale,
                    },
                    word_ref=word_ref,
                    join_qa=ctx.checks.join_qa.get(edit.id),
                    timebase=edit.timebase,
                ),
            )
        )
    return items, covered


def _load_deferred_queue(project: EpisodeProject) -> list[dict[str, Any]]:
    report_path = project.artifacts_dir() / "transcript_precorrect_report.json"
    if not report_path.is_file():
        return []
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    queue = data.get("deferred_queue") if isinstance(data, dict) else None
    return [row for row in queue if isinstance(row, dict)] if isinstance(queue, list) else []


def word_fingerprint(word: TranscriptWord) -> str:
    start = float(word.start)
    millis = round(start * 1000) if math.isfinite(start) else "nonfinite"
    key = f"{millis}|{collapse_whitespace(word.text)}"
    return hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]


def _word_item_id(track_id: str, source_id: str | None, word_index: int) -> str:
    return (
        f"word:{track_id}:{source_id}:{word_index}"
        if source_id
        else f"word:{track_id}:{word_index}"
    )


def _build_word_item(
    ctx: _TriageContext,
    tr: Transcript,
    word_index: int,
    *,
    item_kind: str,
    flags: list[str],
    extra_kind: str | None = None,
) -> dict[str, Any]:
    word = tr.words[word_index]
    tid = tr.track_id
    tl_start, tl_end = _source_to_timeline_span(
        ctx.timeline, tid, tr.source_id, word.start, word.end
    )
    aud_row = ctx.audibility_by_key.get((tid, tr.source_id, word_index))
    acoustic = _acoustic_evidence(ctx, tid, tl_start, tl_end, word=word, aud_row=aud_row)
    model = _model_evidence(word)
    bucket, rec = classify_word_item(
        tid, word, acoustic=acoustic, model=model, extra_kind=extra_kind
    )
    item_id = _word_item_id(tid, tr.source_id, word_index)
    fingerprint = word_fingerprint(word)
    return _make_item_row(
        ctx,
        _ItemSpec(
            item_id=item_id,
            item_kind=item_kind,
            bucket=bucket,
            track_id=tid,
            source_id=tr.source_id,
            start_sec=float(word.start),
            end_sec=float(word.end),
            tl_start=tl_start,
            tl_end=tl_end,
            text=word.text,
            flags=flags,
            recommendation=rec,
            acoustic=acoustic,
            model=model,
            word_ref={
                "track_id": tid,
                "source_id": tr.source_id,
                "word_index": word_index,
                "fingerprint": fingerprint,
            },
            item_ref=f"{item_id}#{fingerprint}",
        ),
    )


def _collect_deferred_items(
    ctx: _TriageContext, seen_words: set[tuple[str, str | None, int]]
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, entry in enumerate(_load_deferred_queue(ctx.project)):
        kind = str(entry.get("kind") or "deferred")
        tid = entry.get("track_id") or entry.get("track_a")
        widx = entry.get("word_index")
        if isinstance(tid, str) and isinstance(widx, int):
            raw_source_id = entry.get("source_id")
            entry_source_id = raw_source_id if isinstance(raw_source_id, str) else None
            tr = ctx.project.transcript_for_source(tid, entry_source_id)
            if tr is None and entry_source_id is None:
                tr = ctx.project.transcript_for_track(tid)
            if tr is not None and 0 <= widx < len(tr.words):
                key = (tr.track_id, tr.source_id, widx)
                if key not in seen_words:
                    seen_words.add(key)
                    items.append(
                        _build_word_item(
                            ctx, tr, widx, item_kind="deferred_word", flags=["deferred", kind]
                        )
                    )
                continue
        start_a = entry.get("start_a")
        if isinstance(tid, str) and isinstance(start_a, int | float):
            start_f, end_f = float(start_a), float(start_a) + 0.5
            tl_start, tl_end = _source_to_timeline_span(ctx.timeline, tid, None, start_f, end_f)
            acoustic = _acoustic_evidence(ctx, tid, tl_start, tl_end)
            model = _model_evidence(None)
            bucket, rec = classify_word_item(
                tid, None, acoustic=acoustic, model=model, extra_kind=kind
            )
            items.append(
                _make_item_row(
                    ctx,
                    _ItemSpec(
                        item_id=f"deferred:{idx}",
                        item_kind="deferred_sync",
                        bucket=bucket,
                        track_id=tid,
                        source_id=None,
                        start_sec=start_f,
                        end_sec=end_f,
                        tl_start=tl_start,
                        tl_end=tl_end,
                        text=str(entry.get("text_a") or ""),
                        flags=["deferred", kind],
                        recommendation=rec,
                        acoustic=acoustic,
                        model=model,
                    ),
                )
            )
    return items


def _collect_word_items(
    ctx: _TriageContext, seen_words: set[tuple[str, str | None, int]]
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for tid in ctx.dialogue_ids:
        for tr in ctx.project.transcripts:
            if tr.track_id != tid:
                continue
            for idx, word in enumerate(tr.words):
                key = (tr.track_id, tr.source_id, idx)
                if word.ignored or word.suppressed or key in seen_words:
                    continue
                flags = word_review_flags(
                    word, ctx.audibility_by_key.get(key), ctx.unsure_threshold
                )
                if not flags:
                    continue
                seen_words.add(key)
                kind = "deferred_word" if "deferred" in flags else "transcript_word"
                items.append(_build_word_item(ctx, tr, idx, item_kind=kind, flags=flags))
    return items


def build_review_triage_bundle(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    limit: int = 50,
    buckets: Sequence[str] | None = None,
    check: Callable[[list[str]], EditChecks] | None = None,
) -> dict[str, Any]:
    """Build the ranked single-call review triage bundle for ``project``.

    The items are ranked first, and ``check`` then runs on at most ``limit`` pending edits: those
    that are returned and, while there is room, the ones that only a check would bring in. When
    it did not run on them all, the counts that need it are null and a note says so.
    """
    project = heard_project(project)
    if limit < 1:
        raise CodedValueError("limit must be >= 1", code="invalid_arguments")
    bucket_filter = set(BUCKET_RANK)
    if buckets is not None:
        invalid = [b for b in buckets if b not in BUCKET_RANK]
        if invalid:
            raise CodedValueError(
                f"Unknown triage bucket(s): {', '.join(invalid)}; expected {', '.join(TRIAGE_BUCKETS)}",
                code="invalid_arguments",
            )
        bucket_filter = set(buckets)

    ctx = _build_context(project, defaults)
    ranked = _ranked_items(ctx)
    pending = [e.id for e in project.edit_decisions if not e.applied]
    checked = set(pending)
    if check is not None and pending:
        first = [row for row in ranked if row["bucket"] in bucket_filter][:limit]
        returned_edits = [row["edit"]["id"] for row in first if row["edit"] is not None]
        others = [i for i in pending if i not in set(returned_edits)][: limit - len(first)]
        ctx.checks = check([*returned_edits, *others])
        checked = {*returned_edits, *others}
        ranked = _ranked_items(ctx)
    filtered = [row for row in ranked if row["bucket"] in bucket_filter]
    # An edit that was not checked can still turn out to be held, so it is not returned as clear.
    returned = [r for r in filtered if r["edit"] is None or r["edit"]["id"] in checked][:limit]
    unchecked = len(pending) - len(checked)
    counts = None if unchecked else _bucket_counts(ranked)
    summary: dict[str, Any] = {
        "total_items": len(ranked),
        "filtered_items": None if unchecked and buckets is not None else len(filtered),
        "returned_items": len(returned),
        "unchecked_edits": unchecked,
        "bucket_counts": counts,
        "dialogue_tracks": ctx.dialogue_ids,
    }
    if unchecked:
        summary["note"] = (
            f"The audio checks ran on {len(checked)} of {len(pending)} pending edits, the returned "
            "ones among them. They can move an edit to another bucket or into the queue, so the "
            "counts per bucket are left out and total_items may rise. Raise limit to check more."
        )
    return {
        "schema_version": "review_triage.v1",
        "summary": summary,
        "bucket_counts": counts,
        "items": returned,
    }


def _ranked_items(ctx: _TriageContext) -> list[dict[str, Any]]:
    edit_items, seen_words = _collect_edit_items(ctx)
    items = [
        *edit_items,
        *_collect_deferred_items(ctx, seen_words),
        *_collect_word_items(ctx, seen_words),
    ]
    return sorted(
        items,
        key=lambda row: (
            int(row["priority_rank"]),
            float(row["timeline_start_sec"]),
            str(row["track_id"] or ""),
            str(row["item_id"]),
        ),
    )


def _bucket_counts(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = dict.fromkeys(TRIAGE_BUCKETS, 0)
    for row in items:
        counts[row["bucket"]] += 1
    return counts

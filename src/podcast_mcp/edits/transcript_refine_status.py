"""Transcript refine gate - hard agent gate after precorrect."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

from podcast_mcp.config.defaults import EffectiveConfig, unsure_word_confidence
from podcast_mcp.edits.review_gate import ReviewGate, ReviewRequiredError
from podcast_mcp.edits.unsure_words import is_unsure_word
from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.packed_words_base import (
    ArchiveSignature,
    PackedWordBase,
    archive_signature,
    contiguous_slots,
    same_archive_signature,
    slots_match_by_identity,
)
from podcast_mcp.models.transcript import TranscriptWords
from podcast_mcp.models.words_revision import word_attr_revision
from podcast_mcp.util.atomic_json import load_json_object
from podcast_mcp.util.hashing import short_digest

GATE_HINT = (
    "Transcript refine is required before focus/tighten/NL edits. "
    "Run podcast-transcript-refine (whole-episode pass), then "
    "`podcast transcript refine-done` / `transcript_refine_done_tool`, "
    "or `podcast transcript refine-waive --reason ...` / `transcript_refine_waive_tool`."
)


class TranscriptRefineRequiredError(ReviewRequiredError):
    """Raised when narrative edits run while refine status is pending/stale."""

    code = "transcript_refine_required"


_REFINE_MEMO_KEY = "transcript_refine.track_entry_json"


@dataclass(frozen=True, slots=True)
class _RefineTrackBase:
    """Cached JSON entry for one transcript across archive-only moves."""

    word_attr_rev: int
    slots: tuple[TranscriptWord, ...] | None
    track_id: str
    source_id: str | None
    entry_json: str


def _track_refine_entry_json(tr: Transcript) -> str:
    words = tr.words
    archive = tr.archived_words
    sig = archive_signature(archive)
    if isinstance(words, TranscriptWords):
        hit, cached = words.peek_memoized(_REFINE_MEMO_KEY)
        if hit:
            c_sig, c_tid, c_sid, c_json = cast(
                tuple[ArchiveSignature, str, str | None, str], cached
            )
            if (
                c_tid == tr.track_id
                and c_sid == tr.source_id
                and same_archive_signature(c_sig, sig)
            ):
                return c_json
    list_rev = words.current_revision() if isinstance(words, TranscriptWords) else None
    attr_rev = word_attr_revision()
    base = tr._refine_texts_base
    if (
        isinstance(base, _RefineTrackBase)
        and base.word_attr_rev == attr_rev
        and base.track_id == tr.track_id
        and base.source_id == tr.source_id
        and base.slots is not None
        and slots_match_by_identity(base.slots, words, archive)
    ):
        if isinstance(words, TranscriptWords) and list_rev is not None:
            words.put_memoized(
                _REFINE_MEMO_KEY,
                (sig, tr.track_id, tr.source_id, base.entry_json),
                revision=list_rev,
            )
        return base.entry_json
    slots: tuple[TranscriptWord, ...] | None
    if not archive:
        slots = tuple(words)
        texts = [w.text for w in words]
    else:
        packed_base = tr._packed_base
        if (
            isinstance(packed_base, PackedWordBase)
            and packed_base.word_attr_rev == attr_rev
            and slots_match_by_identity(packed_base.slots, words, archive)
        ):
            slots = packed_base.slots
            texts = [w.text for w in slots]
        else:
            slots = contiguous_slots(words, archive)
            if slots is not None:
                texts = [w.text for w in slots]
            else:
                ordered = [
                    *tr.active_words_with_ordinals(),
                    *((a.ordinal, a.word) for a in archive),
                ]
                ordered.sort(key=lambda item: item[0])
                texts = [w.text for _, w in ordered]
    entry_json = json.dumps(
        (tr.track_id, tr.source_id, texts), ensure_ascii=False, separators=(",", ":")
    )
    tr._refine_texts_base = _RefineTrackBase(attr_rev, slots, tr.track_id, tr.source_id, entry_json)
    if isinstance(words, TranscriptWords) and list_rev is not None:
        words.put_memoized(
            _REFINE_MEMO_KEY, (sig, tr.track_id, tr.source_id, entry_json), revision=list_rev
        )
    return entry_json


def reviewed_transcript_fingerprint(project: EpisodeProject) -> str:
    """Digest of the transcript text a refine pass reviews.

    Words a cut archived still count, in their original order, and audibility flags do
    not, so the host's own approved cuts and a render's reconcile never stale a refine
    decision. A change to word text (a correction, a re-transcription) does.
    """
    entries = [
        _track_refine_entry_json(tr)
        for tr in sorted(project.transcripts, key=lambda t: (t.track_id, t.source_id or ""))
    ]
    return short_digest(f"[{','.join(entries)}]")


def build_refine_brief(project: EpisodeProject, defaults: EffectiveConfig) -> dict[str, Any]:
    from podcast_mcp.project.transcript_context import load_transcript_context

    report_path = project.artifacts_dir() / "transcript_precorrect_report.json"
    deferred: list[Any] = []
    garble: list[Any] = []
    if report_path.is_file():
        try:
            report = load_json_object(report_path) or {}
            deferred = list(report.get("deferred_queue") or [])
            garble = list(report.get("garble_hits") or [])
        except ValueError:
            pass

    from podcast_mcp.edits.transcript_correct import transcript_word_record

    ctx = load_transcript_context(project.workspace_path())
    low_conf = 0
    unsure_line = unsure_word_confidence(defaults)
    suspect_count = 0
    suspect_sample: list[dict[str, Any]] = []
    for tr in heard_transcripts(project):
        for index, w in enumerate(tr.words or []):
            if w.suppressed:
                continue
            if w.suspect_hallucination:
                suspect_count += 1
                if len(suspect_sample) < 10:
                    suspect_sample.append(
                        {**transcript_word_record(tr, index), "text_source": w.text_source}
                    )
            if is_unsure_word(w, unsure_line):
                low_conf += 1

    return {
        "status": REFINE_GATE.report(project, defaults),
        "show_title": ctx.show_title,
        "guest_names": list(ctx.guest_names),
        "terms": list(ctx.terms)[:50],
        "deferred_queue_count": len(deferred),
        "deferred_queue_sample": deferred[:10],
        "garble_hits_count": len(garble),
        "garble_hits_sample": garble[:10],
        "low_confidence_open_words": low_conf,
        "suspect_hallucination_open_words": suspect_count,
        "suspect_hallucination_sample": suspect_sample,
        "precorrect_report_path": str(report_path) if report_path.is_file() else None,
        "track_ids": [t.track_id for t in project.transcripts],
        "word_counts": {t.track_id: len(t.words or []) for t in project.transcripts},
    }


REFINE_GATE = ReviewGate(
    name="refine",
    filename="transcript_refine_status.json",
    mode_key="analysis.transcript_refine",
    fingerprint_key="transcript_fingerprint",
    fingerprint=reviewed_transcript_fingerprint,
    hint=GATE_HINT,
    error=TranscriptRefineRequiredError,
    pending_source="precorrect",
    pending_notes="reset after precorrect apply",
    brief=build_refine_brief,
)

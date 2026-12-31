"""Pure risk-bucket classification and review flag rules for single-call review triage."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from podcast_mcp.edits.tighten_reasons import (
    is_acoustic_filler_reason,
    is_filler_reason,
    is_pause_reason,
    is_possible_word_reason,
    reason_flags,
)
from podcast_mcp.edits.unsure_words import is_agent_triage_cleared
from podcast_mcp.models import EditDecision, TranscriptWord

TriageBucket = Literal["human_recommended", "agent_triage", "auto_clearable"]
TRIAGE_BUCKETS: tuple[TriageBucket, ...] = (
    "human_recommended",
    "agent_triage",
    "auto_clearable",
)
BUCKET_RANK: dict[str, int] = {name: idx for idx, name in enumerate(TRIAGE_BUCKETS)}

LOW_LOGPROB_PROB_CUTOFF = -1.0
HIGH_NO_SPEECH_PROB_CUTOFF = 0.6
LOW_ALIGNMENT_PROB_CUTOFF = 0.35
CLEAR_FLOOR_MARGIN_DB = 6.0
CLEAR_BLEED_DELTA_DB = 6.0
_SPEECH_CROSS_HOLD_TOKENS = (
    "speech_crosses_cut",
    "cuts_other_speech",
    "peer_speech",
    "voiced_edge",
    "kept_voice",
    "kept_word",
)
_HIGH_RISK_EDIT_FLAGS = frozenset({"risky", "voiced_edge", "other_speaking", "join_review"})
_EDITORIAL_REASON_PREFIXES = ("focus:", "nl:", "range:")


def is_corroborated_bleed(
    track_id: str | None, acoustic: Mapping[str, Any], model: Mapping[str, Any]
) -> bool:
    """True when cross-track bleed is confirmed by foreign dominance plus voice/level delta."""
    dom = acoustic.get("dominant_track")
    if not track_id or not dom or dom == track_id:
        return False
    if (
        acoustic.get("audibility_reason") != "cross_track_bleed"
        and acoustic.get("audibility_status") != "bleed"
    ):
        return False
    if model.get("speaker_match_track") == dom:
        return True
    own = acoustic.get("own_rms_db")
    peer = (acoustic.get("track_rms_db") or {}).get(dom)
    return own is not None and peer is not None and (peer - own) >= CLEAR_BLEED_DELTA_DB


def has_speech_cross_risk(edit: EditDecision, held_reason: str | None) -> bool:
    """True when an edit carries a speech-crossing or peer-speech safety risk."""
    text = (held_reason or "").lower()
    return (
        edit.cut_speech is not None
        or any(token in text for token in _SPEECH_CROSS_HOLD_TOKENS)
        or "voiced_edge" in reason_flags(edit.reason)
    )


def edit_needs_triage(
    edit: EditDecision, unsure_words: Sequence[Mapping[str, Any]], held_reason: str | None
) -> bool:
    """True when a pending edit should appear in the review triage queue."""
    reason = edit.reason or ""
    return not edit.applied and (
        edit.review_required
        or is_possible_word_reason(reason)
        or bool(unsure_words)
        or is_acoustic_filler_reason(reason)
        or reason.startswith(("repetition:", "restart:"))
        or bool(reason_flags(reason))
        or held_reason is not None
        or edit.cut_speech is not None
    )


def classify_edit_item(
    edit: EditDecision,
    *,
    unsure_words: Sequence[Mapping[str, Any]],
    held_reason: str | None,
    acoustic: Mapping[str, Any],
    model: Mapping[str, Any],
    unvouched: str | None = None,
) -> tuple[TriageBucket, str]:
    """Classify a pending edit; ``unvouched`` keeps it out of ``auto_clearable``."""
    bucket, recommendation = _classify_edit(
        edit, unsure_words=unsure_words, held_reason=held_reason, acoustic=acoustic, model=model
    )
    if held_reason is not None and bucket == "auto_clearable":
        bucket = "agent_triage"
        recommendation = f"Agent triage: approval holds this ({held_reason})."
    if unvouched is None:
        return bucket, recommendation
    if bucket == "auto_clearable":
        return "agent_triage", f"Agent triage: {unvouched}."
    return bucket, f"{recommendation} {unvouched}."


def _classify_edit(
    edit: EditDecision,
    *,
    unsure_words: Sequence[Mapping[str, Any]],
    held_reason: str | None,
    acoustic: Mapping[str, Any],
    model: Mapping[str, Any],
) -> tuple[TriageBucket, str]:
    """Classify a pending edit into a risk bucket with a one-line recommendation."""
    reason = edit.reason or ""
    margin = acoustic.get("floor_margin_db")
    own_audible = margin is not None and float(margin) >= CLEAR_FLOOR_MARGIN_DB
    dom = acoustic.get("dominant_track")

    if has_speech_cross_risk(edit, held_reason):
        detail = held_reason or "cuts voiced speech or peer talk"
        return (
            "human_recommended",
            f"Human audition required: speech_crosses_cut risk ({detail}); never auto-clear.",
        )
    if is_possible_word_reason(reason):
        if is_corroborated_bleed(edit.track_id, acoustic, model):
            return (
                "auto_clearable",
                f"Auto-clearable false positive: possible_word is corroborated bleed from {dom}.",
            )
        if own_audible or (dom == edit.track_id and acoustic.get("own_rms_db") is not None):
            note = f" (+{margin:.1f} dB over floor)" if margin is not None else ""
            return (
                "human_recommended",
                f"Human audition recommended: uncorroborated possible_word over audible own voice{note}.",
            )
        return (
            "agent_triage",
            "Agent triage: possible_word with low/ambiguous own energy; inspect captions or clip.",
        )
    if reason.startswith(_EDITORIAL_REASON_PREFIXES) or bool(
        reason_flags(reason) & _HIGH_RISK_EDIT_FLAGS
    ):
        return (
            "human_recommended",
            f"Human audition recommended: high-risk or editorial cut ({reason or edit.type}).",
        )
    if is_agent_triage_cleared(edit):
        return (
            "auto_clearable",
            f"Auto-clearable: already pre-resolved by agent ({edit.triage_rationale}).",
        )
    if unsure_words:
        if is_corroborated_bleed(edit.track_id, acoustic, model):
            return (
                "auto_clearable",
                f"Auto-clearable: unsure_word overlap is corroborated bleed from {dom}.",
            )
        if (
            is_filler_reason(reason)
            and not is_acoustic_filler_reason(reason)
            and own_audible
            and (model.get("alignment_score") is None or float(model["alignment_score"]) >= 0.5)
        ):
            return (
                "auto_clearable",
                f"Auto-clearable: filler cut corroborated over own voice (+{margin:.1f} dB) with zero speech_crosses_cut risk.",
            )
        words_text = ", ".join(w["text"] for w in unsure_words[:3])
        return (
            "agent_triage",
            f"Agent triage: unsure_word overlap ({words_text}); verify context before approving.",
        )
    if is_pause_reason(reason) or (is_filler_reason(reason) and not edit.review_required):
        return (
            "auto_clearable",
            f"Auto-clearable: clean {reason or edit.type} proposal with no safety holds.",
        )
    return "agent_triage", f"Agent triage: pending {reason or edit.type} proposal awaiting review."


def classify_word_item(
    track_id: str | None,
    word: TranscriptWord | None,
    *,
    acoustic: Mapping[str, Any],
    model: Mapping[str, Any],
    extra_kind: str | None = None,
) -> tuple[TriageBucket, str]:
    """Classify a deferred or low-confidence transcript word into a risk bucket."""
    dom = acoustic.get("dominant_track")
    if is_corroborated_bleed(track_id, acoustic, model):
        return (
            "auto_clearable",
            f"Auto-clearable bleed: cross_track_bleed dominated by {dom} (safe to suppress).",
        )
    margin = acoustic.get("floor_margin_db")
    if (
        dom
        and track_id
        and dom != track_id
        and model.get("speaker_match_track") == track_id
        and margin is not None
        and float(margin) >= CLEAR_FLOOR_MARGIN_DB
    ):
        return (
            "human_recommended",
            f"Human audition recommended: multi-speaker overlap conflict (loudest on {dom}, voice matches {track_id}).",
        )
    if extra_kind == "low_similarity":
        return (
            "agent_triage",
            "Agent triage: cross-track text mismatch in deferred_queue; compare captions or audition clip.",
        )
    if (
        word is not None
        and word.suspect_hallucination
        and (
            acoustic.get("audibility_reason") == "below_audibility_threshold"
            or (model.get("segment_no_speech_prob") or 0.0) > HIGH_NO_SPEECH_PROB_CUTOFF
        )
    ):
        return (
            "auto_clearable",
            "Auto-clearable hallucination: suspect_hallucination over inaudible/no-speech window.",
        )
    text = word.text if word is not None else "span"
    conf = model.get("confidence")
    conf_note = f" (conf={conf:.2f})" if conf is not None else ""
    return (
        "agent_triage",
        f"Agent triage: verify low-confidence/deferred word {text!r}{conf_note} against sentence context.",
    )


def word_review_flags(
    word: TranscriptWord, aud_row: Mapping[str, Any] | None, unsure_threshold: float
) -> list[str]:
    """Review flags marking why a transcript word enters the triage bundle."""
    checks = (
        ("deferred", word.audibility_status == "deferred"),
        (
            "low_confidence",
            word.confidence is not None and float(word.confidence) < unsure_threshold,
        ),
        ("suspect_hallucination", bool(word.suspect_hallucination)),
        (
            "low_segment_logprob",
            word.segment_avg_logprob is not None
            and float(word.segment_avg_logprob) < LOW_LOGPROB_PROB_CUTOFF,
        ),
        (
            "high_no_speech_prob",
            word.segment_no_speech_prob is not None
            and float(word.segment_no_speech_prob) > HIGH_NO_SPEECH_PROB_CUTOFF,
        ),
        (
            "low_alignment_score",
            word.alignment_score is not None
            and float(word.alignment_score) < LOW_ALIGNMENT_PROB_CUTOFF,
        ),
        (
            "cross_track_bleed",
            (aud_row or {}).get("reason") == "cross_track_bleed"
            or word.audibility_status == "bleed",
        ),
    )
    return [name for name, hit in checks if hit]

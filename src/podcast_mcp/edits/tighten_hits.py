"""Tighten hits: which pending decisions are tighten proposals, which are harsh, and which
are listened to one at a time.

The rules behind ``pending_edits[].harsh`` and ``pending_edits[].listen_one_by_one``. ``harsh``
means only a real harsh-join risk (reason carries ``:risky`` or ``:join_review``); needing review
is a separate fact (``review_required``) with many causes and does not make a hit harsh. Studio
reads ``listen_one_by_one`` from the server and holds no rule of its own. The Review Queue reads
``harsh`` as its top risk flag, though no filter gates on it any more. Apply suggested actions does
not filter on them: the server applies each sound's own action and names what stays pending.

"""

from __future__ import annotations

import unicodedata
from typing import Any

from podcast_mcp.edits.cut_policy import review_kind, sound_kind
from podcast_mcp.edits.tighten_reasons import (
    RESTART_PARTIAL_REASON_PREFIX,
    RESTART_RETAKE_REASON_PREFIX,
    is_part_of_pause_reason,
    is_pause_reason,
    pause_gap_sec,
    reason_flags,
    repeated_word,
)
from podcast_mcp.models import EditDecision, EditDecisionType
from podcast_mcp.models.actor import is_guest_author


def is_tighten_reason(reason: str | None) -> bool:
    """True for pending tighten proposals."""
    return review_kind(reason) != "other"


def join_risk_from_decision(decision: EditDecision) -> dict[str, Any] | None:
    """View-only join risk from propose-time flags (no audio / no join sweep).

    ``EditService.join_quality`` is available per decision (MCP/CLI). The
    assembler does not score every snapshot — fail verdicts are already
    dropped when ``tighten.join_continuity_gate`` is on; review/risky stay
    on the decision as ``:join_review`` / ``:risky`` / ``review_required``.
    """
    reason = decision.reason or ""
    if not is_tighten_reason(reason):
        return None
    flags = reason_flags(reason)
    if "risky" in flags:
        return {"verdict": "review", "label": "risky", "source": "reason", "risk": None}
    if "join_review" in flags:
        return {
            "verdict": "review",
            "label": "join_review",
            "source": "reason",
            "risk": None,
        }
    return None


def is_harsh_tighten_hit(decision: EditDecision) -> bool:
    """A tighten hit with a real harsh-join risk (``:risky`` / ``:join_review`` reason).

    ``review_required`` alone does not make a hit harsh: review has many causes (unsure words,
    acoustic holds, held pauses). The Review queue reads it as its top risk flag.
    """
    return join_risk_from_decision(decision) is not None


def is_listen_one_by_one_hit(decision: EditDecision) -> bool:
    """A pause trim that stays for review: the editor listens to each and applies it alone.

    One that passed the risk checks is applied like a safe filler. Apply suggested actions
    leaves one whose join still needs review pending and names it.
    """
    return is_pause_reason(decision.reason) and decision.review_required


MAX_QUOTED_CHARS = 24


def _plain(text: str | None) -> str | None:
    cleaned = "".join(ch for ch in text or "" if unicodedata.category(ch)[0] != "C").strip()
    if len(cleaned) > MAX_QUOTED_CHARS:
        cleaned = f"{cleaned[:MAX_QUOTED_CHARS]}…"
    return cleaned or None


def why_line(decision: EditDecision, *, speaker_name: str | None) -> str | None:
    """One short sentence saying why this edit is suggested, or ``None`` for no line."""
    if is_guest_author(decision.author):
        return None
    if decision.type == EditDecisionType.ADD_CHAPTER:
        title = _plain(decision.chapter_proposal.title) if decision.chapter_proposal else None
        return f"Chapter “{title}”" if title else "Add chapter marker"
    if decision.type == EditDecisionType.APPLY_DUCKING:
        proposal = decision.ducking_proposal
        depth = proposal.resolved_depth_db if proposal is not None else None
        if depth is None and proposal is not None:
            depth = proposal.depth_db
        return f"Duck music ({depth:g} dB)" if depth is not None else "Duck music under dialogue"
    if decision.type == EditDecisionType.SET_ENVELOPE:
        name = _plain(speaker_name)
        return f"Set {name} volume envelope" if name else "Set volume envelope"
    kind = sound_kind(decision.reason)
    name = _plain(speaker_name)
    if kind == "filler":
        return "Filler word"
    if kind == "pause":
        gap = pause_gap_sec(decision.reason)
        if gap is None:
            return None
        return f"{'Part of a' if is_part_of_pause_reason(decision.reason) else 'A'} {gap:.1f} s gap"
    if kind == "repetition":
        word = _plain(repeated_word(decision.reason))
        if word is None:
            return None
        return f"{name} says “{word}” twice" if name else f"“{word}” is said twice"
    if kind == "restart":
        reason = decision.reason or ""
        if reason.startswith(RESTART_PARTIAL_REASON_PREFIX):
            return (
                f"{name} cuts off a word and says it again"
                if name
                else "A word is cut off and said again"
            )
        if reason.startswith(RESTART_RETAKE_REASON_PREFIX):
            return f"{name} redid this take" if name else "This take was redone"
        return f"{name} repeats a phrase" if name else "A phrase is repeated"
    if kind == "laugh":
        return "Might be a laugh; listen before cutting"
    if kind == "possible_word":
        return "Might be a word the transcript missed; listen before cutting"
    if kind == "acoustic":
        return "An unclear sound; listen before deciding"
    return None

"""Reason codes stamped on pending edits proposed by guests and agents.

Leaf module (no project imports). The DAW names each code in words
(``gui/web/src/utils/pendingEditLabels.ts``); ``tests/test_edit_reasons.py``
fails when a code here has no label there.
"""

from __future__ import annotations

GUEST_SUGGEST_REASON = "guest:suggest"
AGENT_SUGGEST_REASON = "agent:suggest"
GUEST_SUGGEST_SPLIT_REASON = "guest:suggest_split"
GUEST_SUGGEST_DELETE_REASON = "guest:suggest_delete"
GUEST_SUGGEST_RIPPLE_DELETE_REASON = "guest:suggest_ripple_delete"
NL_RANGE_REASON = "nl:range"
NL_MANUAL_REASON = "nl:manual"
NL_WORDS_REASON = "nl:words"
NL_CHAPTER_REASON = "nl:chapter"
NL_DUCKING_REASON = "nl:ducking"
NL_ENVELOPE_REASON = "nl:envelope"
NL_MATCH_REASON_PREFIX = "nl:match:"
NL_UTTERANCE_REASON_PREFIX = "nl:utterance:"
GUEST_HOST_EDIT_REASON = "Edited by host"
_HOST_INTERNAL_REASON_PREFIXES: tuple[str, ...] = (
    "nl:",
    "agent:",
    "host:",
    "focus:",
    "pipeline:",
)


def guest_edit_reason(reason: str | None) -> str | None:
    """Map host-internal edit reason prefixes to ``GUEST_HOST_EDIT_REASON``.

    Keeps ``None`` and ``""`` unchanged, preserves guest/tighten/auto reasons
    and plain human reasons, and hides host-only internal prefixes (``nl:*``,
    ``agent:*``, ``host:*``, ``focus:*``, ``pipeline:*``).
    """
    if not reason:
        return reason
    if reason.startswith(_HOST_INTERNAL_REASON_PREFIXES):
        return GUEST_HOST_EDIT_REASON
    return reason


LABELLED_REASON_CODES: tuple[str, ...] = (
    GUEST_SUGGEST_REASON,
    AGENT_SUGGEST_REASON,
    GUEST_SUGGEST_SPLIT_REASON,
    GUEST_SUGGEST_DELETE_REASON,
    GUEST_SUGGEST_RIPPLE_DELETE_REASON,
    NL_RANGE_REASON,
    NL_MANUAL_REASON,
    NL_WORDS_REASON,
    NL_CHAPTER_REASON,
    NL_DUCKING_REASON,
    NL_ENVELOPE_REASON,
)
LABELLED_REASON_PREFIXES: tuple[str, ...] = (NL_MATCH_REASON_PREFIX, NL_UTTERANCE_REASON_PREFIX)

"""Reason-string vocabulary for generated tighten proposals.

Sound disposition and review policy live in ``cut_policy``. This leaf module
contains only reason parsing and detector vocabulary.
"""

from __future__ import annotations

import math
import re

ACOUSTIC_FILLER_REASON = "filler:acoustic"
# Suffixes on an acoustic proposal that say what the run may be: held for the editor like
# any other review flag (``:risky``, ``:other_speaking``), never dropped.
LIKELY_LAUGH_FLAG = "likely_laugh"
POSSIBLE_WORD_FLAG = "possible_word"
ACOUSTIC_KIND_FLAGS: tuple[str, ...] = (LIKELY_LAUGH_FLAG, POSSIBLE_WORD_FLAG)
REPETITION_REASON_PREFIX = "repetition:"
RESTART_REASON_PREFIX = "restart:"
RESTART_PARTIAL_REASON_PREFIX = f"{RESTART_REASON_PREFIX}partial:"
RESTART_PHRASE_REASON_PREFIX = f"{RESTART_REASON_PREFIX}phrase:"
RESTART_RETAKE_REASON_PREFIX = f"{RESTART_REASON_PREFIX}retake:"
PAUSE_REASON_PREFIX = "pause:"
FILLER_REASON_PREFIX = "filler:"
REPEATED_WORD_REASON_PREFIX = f"{REPETITION_REASON_PREFIX}word:"
# One of several trims of the same pause: a sound in it splits its quiet.
PART_OF_PAUSE_FLAG = "part"
# Suffixes the proposer appends after a reason's own fields; the repeated word ends where one begins.
_REASON_FLAGS = frozenset(
    {
        "risky",
        "join_review",
        "voiced_edge",
        "air_edges",
        "other_speaking",
        "acoustic_review",
        LIKELY_LAUGH_FLAG,
        POSSIBLE_WORD_FLAG,
    }
)
_PAUSE_GAP = re.compile(r"^pause:(\d+(?:\.\d+)?)s(?::|$)")
_MAX_PAUSE_GAP_SEC = 3600.0


def is_pause_reason(reason: str | None) -> bool:
    """True for a pause proposal or a pause-trim edit reason."""
    return (reason or "").startswith(PAUSE_REASON_PREFIX)


def is_filler_reason(reason: str | None) -> bool:
    """True for every filler proposal, acoustic runs included."""
    return (reason or "").startswith(FILLER_REASON_PREFIX)


def is_part_of_pause_reason(reason: str | None) -> bool:
    """True for one of several trims of the same pause."""
    return is_pause_reason(reason) and PART_OF_PAUSE_FLAG in (reason or "").split(":")[2:]


def pause_gap_sec(reason: str | None) -> float | None:
    """The timeline-measured gap a ``pause:2.90s[:solo]`` reason records; None if unreadable."""
    match = _PAUSE_GAP.match(reason or "")
    if match is None:
        return None
    gap = float(match.group(1))
    return gap if math.isfinite(gap) and gap < _MAX_PAUSE_GAP_SEC else None


def repeated_word(reason: str | None) -> str | None:
    """The word of a ``repetition:word:<word>[:flags]`` reason; None if unreadable."""
    text = reason or ""
    if not text.startswith(REPEATED_WORD_REASON_PREFIX):
        return None
    parts: list[str] = []
    for index, part in enumerate(text[len(REPEATED_WORD_REASON_PREFIX) :].split(":")):
        if index and part in _REASON_FLAGS:
            break
        parts.append(part)
    return ":".join(parts) or None


def reason_flags(reason: str | None) -> frozenset[str]:
    """The review flags (``risky``, ``join_review``, ...) a tighten reason carries as suffixes.

    Only segments after the reason's own fields count, so a spoken word that equals a flag name
    (``filler:risky``, ``restart:partial:risky``, ``repetition:word:risky``) is not a flag.
    """
    text = reason or ""
    parts = text.split(":")
    if text.startswith(REPEATED_WORD_REASON_PREFIX):
        word = repeated_word(text)
        start = len(parts) if word is None else 2 + word.count(":") + 1
    elif text.startswith(
        (RESTART_PARTIAL_REASON_PREFIX, RESTART_PHRASE_REASON_PREFIX, RESTART_RETAKE_REASON_PREFIX)
    ):
        start = 3
    else:
        start = 2
    return frozenset(part for part in parts[start:] if part in _REASON_FLAGS)


def is_acoustic_filler_reason(reason: str | None) -> bool:
    """True for ``filler:acoustic`` proposals, including guard suffixes (``:risky``)."""
    return (reason or "").startswith(ACOUSTIC_FILLER_REASON)


def has_acoustic_kind_flag(reason: str | None, flag: str) -> bool:
    """True for an acoustic proposal whose reason carries the ``flag`` suffix."""
    return is_acoustic_filler_reason(reason) and flag in (reason or "").split(":")[2:]


def is_likely_laugh_reason(reason: str | None) -> bool:
    """True for an acoustic proposal flagged as a likely laugh."""
    return has_acoustic_kind_flag(reason, LIKELY_LAUGH_FLAG)


def is_possible_word_reason(reason: str | None) -> bool:
    """True for an acoustic proposal flagged as a possible missed word."""
    return has_acoustic_kind_flag(reason, POSSIBLE_WORD_FLAG)

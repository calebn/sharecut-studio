"""Unsure words: the one rule, and which of them sit inside a pending cut.

A transcript word is *unsure* when its ASR confidence is below
``analysis.unsure_word_confidence`` (``config.defaults.unsure_word_confidence``) and it is
neither suppressed nor muted: nobody hears or reads such a word. A word with no confidence is not unsure, and a word the transcript review
confirmed (``confidence = 1.0``) stops being one. Every surface reads :func:`is_unsure_word`:
the mapped word's ``unsure`` flag, ``list_low_confidence``, the refine brief, a pending cut's
``unsure_words`` and the ``skip_unsure`` bulk-approve guard.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.edits.decisions import UNSURE_WORD_REASON, HeldEdit
from podcast_mcp.edits.source_removals import cut_label
from podcast_mcp.engines.session_timeline import word_source_span
from podcast_mcp.models import EditDecision, EditDecisionType, EpisodeProject, TranscriptWord
from podcast_mcp.util.intervals import HalfOpenIntervalIndex


class UnsureWord(TypedDict):
    track_id: str
    source_id: str | None
    word_index: int
    text: str
    confidence: float


def is_unsure_word(word: TranscriptWord, threshold: float) -> bool:
    """Whether ``word`` is below the unsure line (suppressed and muted words never count)."""
    return (
        not (word.suppressed or word.ignored)
        and word.confidence is not None
        and float(word.confidence) < threshold
    )


@lru_cache(maxsize=16)
def unsure_predicate(threshold: float) -> Callable[[TranscriptWord], bool]:
    """``is_unsure_word`` bound to one threshold, for code that maps many words.

    One threshold gives one predicate, so it can key a cache.
    """
    return lambda word: is_unsure_word(word, threshold)


def _word_span(word: TranscriptWord) -> tuple[float, float]:
    start, end = word_source_span(word.start, word.end)
    return float(start), float(end)


def unsure_words_by_edit(
    project: EpisodeProject, edits: Iterable[EditDecision], threshold: float
) -> dict[str, list[UnsureWord]]:
    """For each source-clock cut, the unsure words whose span overlaps it, in word order.

    One index per transcript holds only its unsure words, so the work is linear in the words
    plus a logarithmic lookup per cut. Cuts on the timeline clock (blades, exact ranges)
    name no transcript words and get ``[]``. Each entry is
    ``{track_id, source_id, word_index, text, confidence}``.
    """
    indexes: dict[
        tuple[str, str | None],
        tuple[Any, list[int], HalfOpenIntervalIndex] | None,
    ] = {}

    def index_for(
        track_id: str, source_id: str | None
    ) -> tuple[Any, list[int], HalfOpenIntervalIndex] | None:
        key = (track_id, source_id)
        if key not in indexes:
            transcript = project.transcript_for_source(track_id, source_id)
            if transcript is None:
                indexes[key] = None
            else:
                unsure = [i for i, w in enumerate(transcript.words) if is_unsure_word(w, threshold)]
                spans = HalfOpenIntervalIndex.build(_word_span(transcript.words[i]) for i in unsure)
                indexes[key] = (transcript, unsure, spans)
        return indexes[key]

    found: dict[str, list[UnsureWord]] = {}
    for edit in edits:
        found[edit.id] = []
        if (
            edit.exact_range is not None
            or edit.timebase != "source"
            or edit.type == EditDecisionType.SPLIT
            or edit.track_id is None
        ):
            continue
        entry = index_for(edit.track_id, edit.source_id)
        if entry is None:
            continue
        transcript, unsure, spans = entry
        if not unsure:
            continue
        start, end = float(edit.start), float(edit.end)
        for ordinal in sorted(spans.overlapping_ordinals(start, end)):
            word_index = unsure[ordinal]
            word = transcript.words[word_index]
            found[edit.id].append(
                {
                    "track_id": transcript.track_id,
                    "source_id": transcript.source_id,
                    "word_index": word_index,
                    "text": word.text,
                    "confidence": float(word.confidence),
                }
            )
    return found


class NothingLeftToApply(Exception):
    """Raised inside a mutation when a re-check held every cut: roll back, save and step nothing."""


def hold_unsure_actions(
    project: EpisodeProject, actions: dict[str, str], threshold: float
) -> list[str]:
    """Drop the cut and shorten actions over an unsure word from ``actions``; return their ids.

    Same rule and same saved-words reading as :func:`hold_unsure_cuts`. Lower and leave never
    cut a word, so they stay in ``actions``.
    """
    held: list[HeldEdit] = []
    hold_unsure_cuts(
        project,
        [i for i, action in actions.items() if action in ("cut", "shorten")],
        threshold,
        held,
    )
    for item in held:
        del actions[item.edit_id]
    return [item.edit_id for item in held]


def is_agent_triage_cleared(edit: EditDecision) -> bool:
    """True when an agent pre-resolved an unsure-word hold with an auditable rationale."""
    return edit.triage_source == "agent" and bool((edit.triage_rationale or "").strip())


def hold_unsure_cuts(
    project: EpisodeProject, ids: list[str], threshold: float, held: list[HeldEdit]
) -> list[str]:
    """``ids`` without the pending cuts that cover an unsure word; those are added to ``held``.

    Decided on ``project`` as it is now, never from a client's list: a stale client that
    thinks a cut is clean still has it held. Pending cuts pre-resolved by an agent with an
    auditable ``triage_rationale`` and ``triage_source == "agent"`` clear this hold;
    ``speech_crosses_cut`` and other acoustic safety gates still apply unchanged. Held cuts
    keep their order in ``ids``.
    """
    wanted = set(ids)
    pending = [e for e in project.edit_decisions if e.id in wanted and not e.applied]
    found = unsure_words_by_edit(project, pending, threshold)
    unsure = {e.id: e for e in pending if found[e.id] and not is_agent_triage_cleared(e)}
    held.extend(
        HeldEdit(i, cut_label(project, unsure[i]), UNSURE_WORD_REASON)
        for i in dict.fromkeys(ids)
        if i in unsure
    )
    return [i for i in ids if i not in unsure]

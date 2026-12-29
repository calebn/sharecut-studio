"""Waiting Tighten cuts whose words changed: what they were found by is not said there."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Generator
from contextlib import contextmanager
from typing import NamedTuple

from podcast_mcp.edits.tighten_reasons import is_filler_reason, is_pause_reason, repeated_word
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.pending_ops import EditTimebase
from podcast_mcp.util.wer import tokens_from_words


class _Said(NamedTuple):
    """The words in a cut, and those of them that play."""

    words: list[str]
    heard: list[str]


@contextmanager
def dropping_reworded_cuts(project: EpisodeProject) -> Generator[None]:
    """Drop each waiting filler, pause or repeated word cut that says something else afterwards.

    A new case or comma changes nothing, and neither does a word that is muted, or was muted and
    has yet to be again. A restart keeps its cut: the take was redone, whatever a word in it
    reads now.
    """
    before = _said_in_cuts(project)
    yield
    if not before:
        return
    after = _said_in_cuts(project)
    changed = {
        cut_id
        for cut_id, said in before.items()
        if (now := after.get(cut_id, said)).words != said.words and now.heard != said.heard
    }
    if changed:
        project.edit_decisions = [e for e in project.edit_decisions if e.id not in changed]


def _said_in_cuts(project: EpisodeProject) -> dict[str, _Said]:
    waiting = [
        edit
        for edit in project.edit_decisions
        if not edit.applied and edit.timebase == EditTimebase.SOURCE and _goes_by_its_words(edit)
    ]
    # A word goes by its middle, so one at an edge that new timing moves a little stays there.
    middles: dict[int, list[tuple[float, int]]] = {}
    said: dict[str, _Said] = {}
    for edit in waiting:
        transcript = project.transcript_for_source(edit.track_id or "", edit.source_id)
        if transcript is None:
            said[edit.id] = _Said([], [])
            continue
        at = middles.get(id(transcript))
        if at is None:
            at = sorted(((w.start + w.end) / 2, i) for i, w in enumerate(transcript.words))
            middles[id(transcript)] = at
        inside = at[bisect_left(at, (edit.start, -1)) : bisect_left(at, (edit.end, -1))]
        words = [transcript.words[i] for _, i in inside]
        said[edit.id] = _Said(
            tokens_from_words(words), tokens_from_words([w for w in words if not w.suppressed])
        )
    return said


def _goes_by_its_words(edit: EditDecision) -> bool:
    reason = edit.reason
    return is_filler_reason(reason) or is_pause_reason(reason) or repeated_word(reason) is not None

"""The words of a held command, found again in the transcript as it is when it is approved.

An assistant names words by their place in a transcript, or by what is said. A correction of a
phrase and a cut both change which word stands where, also for the commands approved after them
in the same click. The time of a word in its recording stays, so its words are found by that.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from podcast_mcp.edits.timeline_moves import TimelineMove, span_after
from podcast_mcp.edits.transcript_correct import correction_places
from podcast_mcp.edits.transcript_search import TranscriptMatch, phrase_matches, phrase_place
from podcast_mcp.engines.lane_words import lane_transcript
from podcast_mcp.engines.off_record import heard_transcript, is_off_record
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import placement_ids
from podcast_mcp.models import EpisodeProject, Transcript
from podcast_mcp.util.coded_error import CodedValueError

#: The word lists of a command, beside the words that it names itself.
_LISTS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "ApplyTranscriptCleanup": ("words", "phrases"),
        "CorrectTranscriptPhrase": (),
        "CorrectTranscriptWord": (),
        "SetTranscriptWordAutomatic": (),
        "SetTranscriptWordSuppressed": (),
        "SetTranscriptWordsIgnored": (),
        "SuppressBleed": ("words", "exclude_words"),
        "SuppressLowAudibility": ("words",),
        "VerifyTranscript": ("corrections",),
    }
)
#: These write other text, so a word that was corrected since is no longer the one they are for.
_WRITE_TEXT = frozenset(
    {
        "ApplyTranscriptCleanup",
        "CorrectTranscriptPhrase",
        "CorrectTranscriptWord",
        "VerifyTranscript",
    }
)
WORD_KINDS = frozenset(_LISTS)
#: The phrases that a command looks for, with the field for the second of the show each is at.
PHRASES: Mapping[str, tuple[tuple[str, str], ...]] = MappingProxyType(
    {
        "MoveByText": (("source_query", "source_at"), ("destination_query", "destination_at")),
        "RippleDeleteText": (("query", "at"),),
    }
)
_INDEXES = frozenset({"word_index", "start_word_index", "end_word_index"})
#: A correction keeps the time of its first and last word to the bit.
_SAME = 0.001
#: Lining up words again moves them by less than this.
_RETIMED = 0.1
#: A phrase starts this near to where it was, in the recording and in the show.
_NEAR = 0.3


HELD_CHANGED = "held_times_changed"


def held_changed() -> CodedValueError:
    return CodedValueError(
        "That part of the show has changed since this was suggested. Reject it and ask again.",
        code=HELD_CHANGED,
    )


def newer_here() -> CodedValueError:
    return CodedValueError(
        "This was changed after the suggestion was made, and approving it would lose the "
        "newer version. Reject it, or ask again.",
        code=HELD_CHANGED,
    )


def names_words(kind: str, payload: Mapping[str, Any]) -> bool:
    """Whether *payload* names words; without them it means all that a rule finds then."""
    return without_word_places(payload) != payload or any(payload.get(n) for n in _LISTS[kind])


def without_word_places(payload: Mapping[str, Any]) -> dict[str, Any]:
    """*payload* without the indexes of its words, also in its lists."""
    return {
        name: [without_word_places(row) if isinstance(row, Mapping) else row for row in value]
        if isinstance(value, list)
        else value
        for name, value in payload.items()
        if name not in _INDEXES
    }


def with_words_quoted(
    project: EpisodeProject, kind: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """*payload* with what its lists of fixes replace, for the host to see on the card.

    A row with a word from off the record goes without: whoever asked reads the card too.
    """
    if kind not in _WRITE_TEXT:
        return dict(payload)

    def quoted(row: Mapping[str, Any], place: tuple[int, int, str | None]) -> dict[str, Any]:
        first, last, source_id = place
        there = lane_transcript(project, str(payload["track_id"]), source_id)
        known = there is not None and 0 <= first <= last < len(there.words)
        if there is None or not known or row.get("expected_text") is not None:
            return dict(row)
        words = heard_transcript(project, there).words[first : last + 1]
        if any(map(is_off_record, words)):
            return dict(row)
        return {**row, "expected_text": " ".join(word.text for word in words)}

    lists = {
        name: list(map(quoted, payload[name], correction_places(payload[name])))
        for name in _LISTS[kind]
        if payload.get(name)
    }
    return {**payload, **lists}


def _found(then: Transcript, now: Transcript, first: int, last: int, *, same: bool) -> range:
    """Where the words *first* to *last* of *then* stand in *now*."""
    if not 0 <= first <= last < len(then.words):
        raise held_changed()
    was = then.words[first : last + 1]
    text = [w.text for w in was]

    def off(run: range) -> tuple[float, int]:
        moved = abs(now.words[run.start].start - was[0].start)
        return max(moved, abs(now.words[run.stop - 1].end - was[-1].end)), abs(run.start - first)

    def says_it(run: range) -> bool:
        return [now.words[i].text for i in run] == text

    starts = [i for i, w in enumerate(now.words) if abs(w.start - was[0].start) < _SAME]
    ends = [i for i, w in enumerate(now.words) if abs(w.end - was[-1].end) < _SAME]
    there = [range(i, j + 1) for i in starts for j in ends if j >= i]
    if not there:
        # Lined up again, every word moved. One that stands still is another word: a stutter.
        others = {(w.start, w.end) for w in [*then.words[:first], *then.words[last + 1 :]]}
        retimed = (range(i, i + len(was)) for i in range(len(now.words) - len(was) + 1))
        near = [
            run
            for run in retimed
            if says_it(run)
            and off(run)[0] < _RETIMED
            and not any((now.words[i].start, now.words[i].end) in others for i in run)
        ]
        if not near:
            raise held_changed()
        return min(near, key=off)
    said = [run for run in there if says_it(run)]
    if not said and (same or (first == last and len(there[0]) > 1)):
        raise held_changed()
    return min(said or there, key=off)


def words_now(
    then: EpisodeProject, project: EpisodeProject, kind: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """*payload* with the places that its words have in *project*, as it named them in *then*."""

    def placed(item: Mapping[str, Any]) -> dict[str, Any]:
        track_id = str(item.get("track_id", payload.get("track_id")))
        one = "word_index" in item
        names = ("word_index", "word_index") if one else ("start_word_index", "end_word_index")
        old = lane_transcript(then, track_id, item.get("source_id"))
        new = lane_transcript(project, track_id, item.get("source_id"))
        if old is None or new is None:
            raise held_changed()
        if old.words == new.words:
            return dict(item)
        first, last = (int(item[name]) for name in names)
        run = _found(old, new, first, last, same=kind in _WRITE_TEXT)
        return {**item, names[0]: run.start} if one else {**item, **_ends(names, run)}

    lists = {name: [placed(i) for i in payload[name]] for name in _LISTS[kind] if payload.get(name)}
    named = not _INDEXES.isdisjoint(payload)
    return {**(placed(payload) if named else payload), **lists}


def _ends(names: tuple[str, str], run: range) -> dict[str, int]:
    return {names[0]: run.start, names[1]: run.stop - 1}


def phrase_now(
    then: EpisodeProject,
    project: EpisodeProject,
    query: str,
    at: float | None,
    moves: Sequence[TimelineMove] | None,
) -> tuple[TranscriptMatch, TranscriptMatch]:
    """Where the show said *query* then, and where it says those same words now, after *moves*."""
    was = phrase_place(then, query, at)
    if was is None or was.timeline_start is None:
        raise held_changed()

    def copies(show: EpisodeProject) -> list[TranscriptMatch]:
        """Each place of *show* that plays the words of ``was``."""
        return [
            m
            for m in phrase_matches(show, query, copies=True)
            if m.timeline_start is not None
            and m.track_id == was.track_id
            and was.source_id in show.equivalent_source_ids(m.track_id, m.source_id) | {m.source_id}
            and abs(m.start - was.start) < _NEAR
        ]

    here = copies(project)
    span = (was.timeline_start, was.timeline_end or was.timeline_start)
    placed = None if moves is None else span_after(*span, moves)
    if not here or placed is None:
        raise held_changed()
    # A part of the show can play twice: it's the copy that the edits took it to.
    found = min(here, key=lambda m: abs((m.timeline_start or 0.0) - placed[0]))
    if abs((found.timeline_start or 0.0) - placed[0]) <= _NEAR:
        return was, found
    if len(here) == 1 and len(copies(then)) == 1 and _plays_only_at(project, found):
        return was, found  # someone dragged its clip
    raise held_changed()


def _plays_only_at(project: EpisodeProject, match: TranscriptMatch) -> bool:
    """Whether no other place of the show plays a part of *match*."""
    if match.timeline_start is None or match.timeline_end is None:
        return False
    timeline = SessionTimeline(project, frozen=True)
    ids = placement_ids(timeline, match.track_id, match.source_id)
    return all(
        match.timeline_start < piece.timeline_end and piece.timeline_start < match.timeline_end
        for piece in timeline.source_pieces(match.track_id, match.start, match.end, source_ids=ids)
    )


def with_phrases_placed(
    project: EpisodeProject, kind: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """*payload* with the second of the show at which each phrase that it looks for is said."""
    placed = {
        at: round(match.timeline_start, 3)
        for query, at in PHRASES.get(kind, ())
        if (match := phrase_place(project, payload[query], payload.get(at)))
        and match.timeline_start is not None
    }
    return {**payload, **placed}

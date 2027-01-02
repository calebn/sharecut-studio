"""Transcript words sent once, as facts per recording, and seated on the timeline by the reader.

A position in a recording's ``facts`` is its ``word_index``. A word that no run names is a
hole (None): off-record words and all that a guest's link does not allow. Trailing holes are
dropped. ``rev`` hashes the facts sent, holes included, so it names exactly what a reader holds.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, cast

from typing_extensions import TypedDict

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Transcript, TranscriptWord
from podcast_mcp.models.stored_transcripts import pack_transcript
from podcast_mcp.services.collaboration.share_capabilities import GuestWords
from podcast_mcp.services.document import LaneRecording, is_off_record
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.redact import looks_like_abs_fs_path

# Bits of a full fact's ``flags``.
UNSURE = 1
SUPPRESSED = 2
IGNORED = 4
SUSPECT_HALLUCINATION = 8
AUDIBILITY_LOCKED = 16
_ALL_FLAGS = UNSURE | SUPPRESSED | IGNORED | SUSPECT_HALLUCINATION | AUDIBILITY_LOCKED

# ``[text, start, end, confidence, flags]`` in full, ``[text, start, end]`` for reading.
Fact = list[Any]
# ``[timeline_start, source_start, source_end, scale]``
Span = Sequence[float]
# ``[recording, first word_index, count]``
Run = list[int]


class Clock(TypedDict):
    """How a recording's source seconds reach the timeline.

    ``clips``: ``played`` None is identity and ``[]`` plays nothing; ``main`` None means no
    separate main line. ``fixed``: each word's ``[start, end]``, None where it does not play.
    """

    kind: Literal["clips", "fixed"]
    played: NotRequired[Sequence[Span] | None]
    main: NotRequired[Sequence[Span] | None]
    times: NotRequired[list[list[float] | None]]


class Recording(TypedDict):
    track_id: str
    source_id: str | None
    rev: str
    clock: Clock
    facts: list[Fact | None]


class TranscriptWords(TypedDict):
    detail: Literal["full", "reading"]
    recordings: list[Recording]
    runs: list[list[Run]]  # runs[i] belongs to utterances[i]
    unheard: NotRequired[list[list[int]]]


class Splice(TypedDict):
    index: int  # in the predecessor's facts
    delete: int
    insert: list[Fact | None]


class RecordingDelta(TypedDict):
    track_id: str
    source_id: str | None
    rev: str
    clock: Clock
    facts: NotRequired[list[Fact | None]]
    base_rev: NotRequired[str]
    splices: NotRequired[list[Splice]]


class WordsOp(TypedDict):
    type: Literal["words"]
    section: Literal["words"]
    parent: None
    detail: Literal["full", "reading"]
    runs: list[list[Run]]
    recordings: list[RecordingDelta]


def facts_rev(facts: Sequence[Fact | None]) -> str:
    encoded = json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8", "surrogatepass")).hexdigest()


_HELD_REVS = 16
_RECORDING_CACHE_SIZE = 64


def word_runs(refs: Sequence[tuple[int, int]]) -> list[Run]:
    """``(recording, word_index)`` pairs in row order, as runs."""
    runs: list[Run] = []
    for recording, index in refs:
        if runs and runs[-1][0] == recording and runs[-1][1] + runs[-1][2] == index:
            runs[-1][2] += 1
        else:
            runs.append([recording, index, 1])
    return runs


def sent_recording(
    track_id: str,
    source_id: str | None,
    facts: dict[int, Fact],
    clock: Clock,
    times: dict[int, list[float] | None] | None = None,
    rev: Callable[[list[Fact | None]], str] = facts_rev,
) -> Recording:
    """One recording holding *facts* by word index, holes elsewhere."""
    length = max(facts, default=-1) + 1
    dense = [facts.get(i) for i in range(length)]
    if times is not None:
        clock = {"kind": "fixed", "times": [times.get(i) for i in range(length)]}
    return {
        "track_id": track_id,
        "source_id": source_id,
        "rev": rev(dense),
        "clock": clock,
        "facts": dense,
    }


def _word_fact(word: TranscriptWord, is_unsure: Callable[[Any], bool] | None) -> Fact | None:
    if is_off_record(word):
        return None
    flags = (
        (UNSURE if is_unsure and is_unsure(word) else 0)
        | (SUPPRESSED if word.suppressed else 0)
        | (IGNORED if word.ignored else 0)
        | (SUSPECT_HALLUCINATION if word.suspect_hallucination else 0)
        | (AUDIBILITY_LOCKED if word.audibility_locked else 0)
    )
    return [word.text, float(word.start), float(word.end), word.confidence, flags]


@dataclass(slots=True)
class _FactsEntry:
    facts: list[Fact | None]
    non_none_count: int
    trimmed_facts: list[Fact | None]
    trimmed_rev: str | None = None


_EMPTY_FACTS_ENTRY = _FactsEntry([], 0, [], None)


@dataclass(frozen=True, slots=True)
class _RecordingWordsEntry:
    has_facts: bool
    row_runs: tuple[tuple[tuple[int, int], ...], ...]
    trimmed_facts: list[Fact | None]
    rev: str


_facts_held: BoundedCache[tuple[Any, ...], _FactsEntry] = BoundedCache(maxsize=_HELD_REVS)
_RECORDING_WORDS_CACHE: BoundedCache[tuple[Any, ...], _RecordingWordsEntry] = BoundedCache(
    maxsize=_RECORDING_CACHE_SIZE
)


def _can_hash(value: object) -> bool:
    if value is None:
        return True
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _make_facts_entry(
    words: Sequence[TranscriptWord], is_unsure: Callable[[Any], bool] | None
) -> _FactsEntry:
    facts: list[Fact | None] = []
    non_none_count = 0
    last_non_none = -1
    for i, word in enumerate(words):
        fact = _word_fact(word, is_unsure)
        facts.append(fact)
        if fact is not None:
            non_none_count += 1
            last_non_none = i
    trimmed = facts if last_non_none == len(facts) - 1 else facts[: last_non_none + 1]
    return _FactsEntry(facts, non_none_count, trimmed)


def _transcript_facts_entry(
    transcript: Transcript | None, is_unsure: Callable[[Any], bool] | None
) -> _FactsEntry:
    """Every word's fact, None where off the record, plus trimmed facts and cached rev."""
    if transcript is None:
        return _EMPTY_FACTS_ENTRY
    if not _can_hash(is_unsure):
        return _make_facts_entry(transcript.words, is_unsure)
    packed = pack_transcript(transcript)
    key = (packed.ref.sha256, packed.archived, is_unsure)
    held = _facts_held.get(key)
    if held is None:
        held = _make_facts_entry(transcript.words, is_unsure)
        _facts_held.put(key, held)
    return held


def _facts_entry_rev(entry: _FactsEntry) -> str:
    rev = entry.trimmed_rev
    if rev is not None:
        return rev
    with _facts_held.lock:
        rev = entry.trimmed_rev
        if rev is None:
            rev = facts_rev(entry.trimmed_facts)
            entry.trimmed_rev = rev
        return rev


def _transcript_facts(
    transcript: Transcript | None, is_unsure: Callable[[Any], bool] | None
) -> list[Fact | None]:
    """Every word's fact, None where off the record. Kept by content, so an edit on one
    lane builds that lane's facts only. Never mutated.
    """
    return _transcript_facts_entry(transcript, is_unsure).facts


def _build_recording_words_entry(
    recording: LaneRecording,
    non_empty_ordinals: Sequence[Sequence[int]],
    is_unsure: Callable[[Any], bool] | None,
) -> _RecordingWordsEntry:
    facts_entry = _transcript_facts_entry(recording.transcript, is_unsure)
    known = facts_entry.facts
    slot_facts: list[Fact | None] = [None] * len(known)
    seen_unique = 0
    last_idx = -1
    rec_runs: list[tuple[tuple[int, int], ...]] = []
    for ordinals in non_empty_ordinals:
        row_runs: list[tuple[int, int]] = []
        cur_start = -1
        cur_count = 0
        for index in ordinals:
            fact = known[index]
            if fact is None:
                continue
            if slot_facts[index] is None:
                slot_facts[index] = fact
                seen_unique += 1
                if index > last_idx:
                    last_idx = index
            if cur_count and cur_start + cur_count == index:
                cur_count += 1
            else:
                if cur_count:
                    row_runs.append((cur_start, cur_count))
                cur_start = index
                cur_count = 1
        if cur_count:
            row_runs.append((cur_start, cur_count))
        rec_runs.append(tuple(row_runs))
    runs_tuple = tuple(rec_runs)
    if last_idx < 0:
        return _RecordingWordsEntry(False, runs_tuple, [], "")
    if seen_unique == facts_entry.non_none_count:
        return _RecordingWordsEntry(
            True, runs_tuple, facts_entry.trimmed_facts, _facts_entry_rev(facts_entry)
        )
    trimmed = slot_facts[: last_idx + 1]
    return _RecordingWordsEntry(True, runs_tuple, trimmed, facts_rev(trimmed))


def word_recordings(
    rows: Sequence[Mapping[str, Any]],
    row_recordings: Sequence[LaneRecording],
    row_ordinals: Sequence[Sequence[int]],
    row_unheard: Sequence[Sequence[int]],
    timeline: SessionTimeline,
    is_unsure: Callable[[Any], bool] | None = None,
) -> TranscriptWords:
    """The words of mapped *rows*, in their final order.

    ``row_recordings[i]`` is the recording row ``i`` reads, ``row_ordinals[i]`` the word
    indices it lists and ``row_unheard[i]`` those of them the timeline does not play.
    Off-record words are left out here.
    """
    groups: dict[
        tuple[str, str | None, bool],
        tuple[LaneRecording, list[int], list[Sequence[int]]],
    ] = {}
    for pos, (_row, recording, ordinals) in enumerate(
        zip(rows, row_recordings, row_ordinals, strict=True)
    ):
        if not ordinals:
            continue
        rec_key = recording.key
        group = groups.get(rec_key)
        if group is None:
            groups[rec_key] = (recording, [pos], [ordinals])
        else:
            group[1].append(pos)
            group[2].append(ordinals)

    runs: list[list[Run]] = [[] for _ in rows]
    active: list[tuple[int, LaneRecording, list[int], _RecordingWordsEntry]] = []
    unsure_hashable = _can_hash(is_unsure)
    for recording, positions, rec_ordinals in groups.values():
        transcript = recording.transcript
        if transcript is not None and unsure_hashable:
            packed = pack_transcript(transcript)
            ords_key = tuple(o if type(o) is tuple else tuple(o) for o in rec_ordinals)
            cache_key = (recording.key, packed.ref.sha256, packed.archived, is_unsure, ords_key)
            rec_entry = _RECORDING_WORDS_CACHE.get(cache_key)
            if rec_entry is None:
                rec_entry = _build_recording_words_entry(recording, rec_ordinals, is_unsure)
                _RECORDING_WORDS_CACHE.put(cache_key, rec_entry)
        else:
            rec_entry = _build_recording_words_entry(recording, rec_ordinals, is_unsure)
        if not rec_entry.has_facts:
            continue
        first_pos = next(
            pos for pos, row_runs in zip(positions, rec_entry.row_runs, strict=True) if row_runs
        )
        active.append((first_pos, recording, positions, rec_entry))

    if len(active) > 1:
        active.sort(key=lambda item: item[0])

    recordings: list[Recording] = []
    for slot, (first_pos, recording, positions, rec_entry) in enumerate(active):
        track_id = str(rows[first_pos]["track_id"])
        played, main = recording.clock_spans(timeline)
        recordings.append(
            {
                "track_id": track_id,
                "source_id": recording.source_id,
                "rev": rec_entry.rev,
                "clock": {"kind": "clips", "played": played, "main": main},
                "facts": list(rec_entry.trimmed_facts),
            }
        )
        for pos, row_runs in zip(positions, rec_entry.row_runs, strict=True):
            if row_runs:
                runs[pos] = [[slot, s, c] for s, c in row_runs]

    return {
        "detail": "full",
        "recordings": recordings,
        "runs": runs,
        "unheard": [list(indices) for indices in row_unheard],
    }


class _Invalid(Exception):
    pass


def _expect(ok: bool) -> None:
    if not ok:
        raise _Invalid


def _is_number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(cast(float, value))


def _is_index(value: object) -> bool:
    return type(value) is int and value >= 0


def _check_tuples(value: object, size: int) -> None:
    _expect(isinstance(value, list | tuple))
    for item in cast(Sequence[Any], value):
        _expect(isinstance(item, list | tuple) and len(item) == size)
        _expect(all(map(_is_number, item)))


def _check_recording(recording: object, full: bool) -> None:
    _expect(isinstance(recording, Mapping))
    held = cast(Mapping[str, Any], recording)
    _expect(isinstance(held.get("track_id"), str))
    _expect("source_id" in held and isinstance(held["source_id"], str | None))
    _expect(isinstance(held.get("rev"), str))
    facts = held.get("facts")
    _expect(isinstance(facts, list))
    for fact in cast(list[Any], facts):
        if fact is None:
            continue
        _expect(isinstance(fact, list) and len(fact) == (5 if full else 3))
        _expect(isinstance(fact[0], str | None))
        _expect(_is_number(fact[1]) and _is_number(fact[2]))
        if full:
            _expect((fact[3] is None or _is_number(fact[3])) and _is_index(fact[4]))
            _expect(fact[4] <= _ALL_FLAGS)
    clock = held.get("clock")
    _expect(isinstance(clock, Mapping))
    clock = cast(Mapping[str, Any], clock)
    if clock.get("kind") == "clips":
        for key in ("played", "main"):
            if clock.get(key) is not None:
                _check_tuples(clock[key], 4)
        return
    _expect(clock.get("kind") == "fixed")
    times = clock.get("times")
    _expect(isinstance(times, list) and len(times) == len(cast(list[Any], facts)))
    _check_tuples([t for t in cast(list[Any], times) if t is not None], 2)


def parse_transcript_words(value: object, rows: int) -> TranscriptWords | None:
    """*value* as the words of a transcript with *rows* rows, or None where it is not."""
    try:
        _expect(isinstance(value, Mapping))
        words = cast(Mapping[str, Any], value)
        detail = words.get("detail")
        _expect(detail in ("full", "reading"))
        recordings, runs = words.get("recordings"), words.get("runs")
        _expect(isinstance(recordings, list) and isinstance(runs, list))
        recordings, runs = cast(list[Any], recordings), cast(list[Any], runs)
        for recording in recordings:
            _check_recording(recording, detail == "full")
        _expect(len(runs) == rows)
        for row in runs:
            _expect(isinstance(row, list))
            for run in row:
                _expect(isinstance(run, list) and len(run) == 3 and all(map(_is_index, run)))
                source, first, count = run
                _expect(source < len(recordings))
                facts = recordings[source]["facts"]
                _expect(first + count <= len(facts))
                _expect(all(facts[i] is not None for i in range(first, first + count)))
    except (_Invalid, OverflowError):
        return None
    return cast(TranscriptWords, words)


def _unheard_by_row(words: TranscriptWords) -> list[list[int]] | None:
    listed = words.get("unheard")
    if not isinstance(listed, list) or len(listed) != len(words["runs"]):
        return None
    if not all(isinstance(row, list) and all(map(_is_index, row)) for row in listed):
        return None
    return listed


def guest_words_view(
    words: TranscriptWords,
    kept_rows: Sequence[int],
    grant: GuestWords,
    *,
    cut_words: bool,
) -> TranscriptWords | None:
    """*words* cut to the rows a guest keeps and to what their link may read.

    ``cut_words`` says the link reads cut words. Any other link gets no word the ``unheard``
    list names, and no words at all when that list is missing or does not have one entry per
    row. Those words, suppressed words and struck words become holes and ``rev`` is recomputed, since the host's hash would
    confirm hidden words. A word that is itself a host path loses its text first. Recordings
    and clocks are rebuilt key by key, so no other key crosses. ``NONE`` gives no words.
    Words already cut for reading stay that way.
    """
    grant = GuestWords.of(grant)
    if grant is GuestWords.NONE:
        return None
    unheard = None if cut_words else _unheard_by_row(words)
    if not cut_words and unheard is None:
        return None
    reading = grant is GuestWords.READING or words["detail"] == "reading"
    slots: dict[int, int] = {}
    facts: list[dict[int, Fact]] = []
    runs: list[list[Run]] = []
    for position in kept_rows:
        refs: list[tuple[int, int]] = []
        cut = () if unheard is None else unheard[position]
        for source, first, count in words["runs"][position]:
            for index in range(first, first + count):
                fact = words["recordings"][source]["facts"][index]
                if (
                    fact is None
                    or index in cut
                    or (len(fact) > 3 and fact[4] & (SUPPRESSED | IGNORED))
                ):
                    continue
                slot = slots.get(source)
                if slot is None:
                    slot = slots[source] = len(facts)
                    facts.append({})
                text = fact[0]
                if isinstance(text, str) and looks_like_abs_fs_path(text):
                    text = None
                facts[slot][index] = [text, *fact[1 : 3 if reading else 5]]
                refs.append((slot, index))
        runs.append(word_runs(refs))
    recordings: list[Recording] = []
    for source, slot in slots.items():
        held = words["recordings"][source]
        clock = held["clock"]
        times = {i: clock["times"][i] for i in facts[slot]} if clock["kind"] == "fixed" else None
        sent: Clock = (
            {"kind": "fixed"}
            if times is not None
            else {"kind": "clips", "played": clock.get("played"), "main": clock.get("main")}
        )
        recordings.append(
            sent_recording(held["track_id"], held["source_id"], facts[slot], sent, times)
        )
    return {
        "detail": "reading" if reading else "full",
        "recordings": recordings,
        "runs": runs,
    }


def fixed_clock(words: TranscriptWords) -> TranscriptWords:
    """*words* with every clips clock resolved to each word's times, for a stored copy."""
    recordings: list[Recording] = []
    for recording in words["recordings"]:
        clock = recording["clock"]
        if clock["kind"] == "clips":
            spoken = [(i, (f[1], f[2])) for i, f in enumerate(recording["facts"]) if f is not None]
            pairs = [pair for _, pair in spoken]
            mapped = SessionTimeline.map_words_over_spans(clock["played"], pairs)
            if clock["main"] is not None:
                on_main = SessionTimeline.map_words_over_spans(clock["main"], pairs)
                mapped = [main or spans for main, spans in zip(on_main, mapped, strict=True)]
            times: list[list[float] | None] = [None] * len(recording["facts"])
            for (index, _), spans in zip(spoken, mapped, strict=True):
                if spans:
                    times[index] = [float(spans[0][0]), float(spans[-1][1])]
            recording = {**recording, "clock": {"kind": "fixed", "times": times}}
        recordings.append(recording)
    return {**words, "recordings": recordings}


def _splices(before: Sequence[Fact | None], after: Sequence[Fact | None]) -> list[Splice]:
    out: list[Splice] = []
    i = j = 0

    def edit(delete: int, insert: Sequence[Fact | None]) -> None:
        if out and out[-1]["index"] + out[-1]["delete"] == i:
            out[-1]["delete"] += delete
            out[-1]["insert"].extend(insert)
        else:
            out.append({"index": i, "delete": delete, "insert": list(insert)})

    while i < len(before) and j < len(after):
        old, new = before[i], after[j]
        if old == new:
            i, j = i + 1, j + 1
        elif old is None or (new is not None and old[1] < new[1]):
            edit(1, [])
            i += 1
        elif new is None or old[1] > new[1]:
            edit(0, [new])
            j += 1
        else:
            edit(1, [new])
            i, j = i + 1, j + 1
    if i < len(before) or j < len(after):
        edit(len(before) - i, after[j:])
    return out


def words_op(before: TranscriptWords | None, after: TranscriptWords) -> WordsOp:
    """The delta from *before* to *after*: every recording in order, facts as splices.

    ``runs`` and each ``clock`` go whole, so a reader cannot pair new words with old rows.
    Facts of another ``detail`` have another shape, so they are never spliced.
    """
    base_words = before if before and before["detail"] == after["detail"] else None
    held = {
        (r["track_id"], r["source_id"]): r for r in (base_words["recordings"] if base_words else [])
    }
    recordings: list[RecordingDelta] = []
    for recording in after["recordings"]:
        delta: RecordingDelta = {
            "track_id": recording["track_id"],
            "source_id": recording["source_id"],
            "rev": recording["rev"],
            "clock": recording["clock"],
        }
        base = held.get((recording["track_id"], recording["source_id"]))
        if base is None:
            delta["facts"] = recording["facts"]
        else:
            delta["base_rev"] = base["rev"]
            unchanged = base["rev"] == recording["rev"]
            delta["splices"] = [] if unchanged else _splices(base["facts"], recording["facts"])
        recordings.append(delta)
    return {
        "type": "words",
        "section": "words",
        "parent": None,
        "detail": after["detail"],
        "runs": after["runs"],
        "recordings": recordings,
    }

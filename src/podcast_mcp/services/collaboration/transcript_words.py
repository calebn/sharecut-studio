"""Transcript words sent once, as facts per recording, and seated on the timeline by the reader.

A position in a recording's ``facts`` is its ``word_index``. A word that no run names is a
hole (None): off-record words and all that a guest's link does not allow. Trailing holes are
dropped. ``rev`` hashes the facts sent, holes included, so it names exactly what a reader holds.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.services.collaboration.share_capabilities import GuestWords
from podcast_mcp.services.document import LaneRecording, is_off_record

# Bits of a full fact's ``flags``.
UNSURE = 1
SUPPRESSED = 2
IGNORED = 4
SUSPECT_HALLUCINATION = 8
AUDIBILITY_LOCKED = 16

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
    runs: list[list[Run]]
    recordings: list[RecordingDelta]


def facts_rev(facts: Sequence[Fact | None]) -> str:
    encoded = json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8", "surrogatepass")).hexdigest()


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
) -> Recording:
    """One recording holding *facts* by word index, holes elsewhere."""
    length = max(facts, default=-1) + 1
    dense = [facts.get(i) for i in range(length)]
    if times is not None:
        clock = {"kind": "fixed", "times": [times.get(i) for i in range(length)]}
    return {
        "track_id": track_id,
        "source_id": source_id,
        "rev": facts_rev(dense),
        "clock": clock,
        "facts": dense,
    }


def word_recordings(
    rows: Sequence[dict[str, Any]],
    row_recordings: Sequence[LaneRecording],
    row_ordinals: Sequence[Sequence[int]],
    timeline: SessionTimeline,
    is_unsure: Callable[[Any], bool] | None = None,
) -> TranscriptWords:
    """The words of mapped *rows*, in their final order.

    ``row_recordings[i]`` is the recording row ``i`` reads and ``row_ordinals[i]`` the word
    indices it lists. Off-record words are left out here.
    """
    slots: dict[tuple[str, str | None, bool], int] = {}
    used: list[tuple[str, LaneRecording]] = []
    facts: list[dict[int, Fact]] = []
    runs: list[list[Run]] = []
    for row, recording, ordinals in zip(rows, row_recordings, row_ordinals, strict=True):
        transcript = recording.transcript
        words = transcript.words if transcript is not None else []
        refs: list[tuple[int, int]] = []
        for index in ordinals:
            word = words[index]
            if is_off_record(word):
                continue
            slot = slots.get(recording.key)
            if slot is None:
                slot = slots[recording.key] = len(used)
                used.append((str(row["track_id"]), recording))
                facts.append({})
            flags = (
                (UNSURE if is_unsure and is_unsure(word) else 0)
                | (SUPPRESSED if word.suppressed else 0)
                | (IGNORED if word.ignored else 0)
                | (SUSPECT_HALLUCINATION if word.suspect_hallucination else 0)
                | (AUDIBILITY_LOCKED if word.audibility_locked else 0)
            )
            facts[slot][index] = [
                word.text,
                float(word.start),
                float(word.end),
                word.confidence,
                flags,
            ]
            refs.append((slot, index))
        runs.append(word_runs(refs))
    recordings: list[Recording] = []
    for (track_id, recording), named in zip(used, facts, strict=True):
        played, main = recording.clock_spans(timeline)
        recordings.append(
            sent_recording(
                track_id,
                recording.source_id,
                named,
                {"kind": "clips", "played": played, "main": main},
            )
        )
    return {"detail": "full", "recordings": recordings, "runs": runs}


def guest_words_view(
    words: TranscriptWords,
    kept_rows: Sequence[int],
    grant: GuestWords,
    *,
    hidden: Mapping[int, Collection[int]],
) -> TranscriptWords | None:
    """*words* cut to the rows a guest keeps and to what their link may read.

    ``hidden[i]`` names the word indices of row ``i`` that the link may not hear (the mapper's
    ``unheard``; empty for a link that reads cut words). They, suppressed words and struck
    words become holes and ``rev`` is recomputed, since the host's hash would confirm hidden
    words. ``NONE`` gives no words.
    """
    grant = GuestWords.of(grant)
    if grant is GuestWords.NONE:
        return None
    reading = grant is GuestWords.READING
    slots: dict[int, int] = {}
    facts: list[dict[int, Fact]] = []
    runs: list[list[Run]] = []
    for position in kept_rows:
        refs: list[tuple[int, int]] = []
        unheard = hidden.get(position, ())
        for source, first, count in words["runs"][position]:
            for index in range(first, first + count):
                fact = words["recordings"][source]["facts"][index]
                if fact is None or fact[4] & (SUPPRESSED | IGNORED) or index in unheard:
                    continue
                slot = slots.get(source)
                if slot is None:
                    slot = slots[source] = len(facts)
                    facts.append({})
                facts[slot][index] = fact[:3] if reading else fact
                refs.append((slot, index))
        runs.append(word_runs(refs))
    recordings: list[Recording] = []
    for source, slot in slots.items():
        held = words["recordings"][source]
        clock = held["clock"]
        times = {i: clock["times"][i] for i in facts[slot]} if clock["kind"] == "fixed" else None
        recordings.append(
            sent_recording(held["track_id"], held["source_id"], facts[slot], clock, times)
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
        elif old is not None and new is not None and old[1] < new[1]:
            edit(1, [])
            i += 1
        elif old is not None and new is not None and old[1] > new[1]:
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
    """
    held = {(r["track_id"], r["source_id"]): r for r in (before["recordings"] if before else [])}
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
            delta["splices"] = _splices(base["facts"], recording["facts"])
        recordings.append(delta)
    return {
        "type": "words",
        "section": "words",
        "parent": None,
        "runs": after["runs"],
        "recordings": recordings,
    }

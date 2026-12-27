"""Upgrade a stored ``timeline.json`` in memory. The file itself is never rewritten.

Format 1 stored seated words on each transcript row. Format 2 stores them once per
recording with a ``fixed`` clock: the stored times, copied.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from podcast_mcp.services.collaboration.review_versions import TimelineSnapshot

UPGRADED_TIMELINE_FORMAT = 2
# No episode has this many words; a bigger index would size a list from a damaged file.
_MAX_WORD_INDEX = 2_000_000


class _Malformed(Exception):
    pass


def _expect(ok: bool) -> None:
    if not ok:
        raise _Malformed


def _number(value: object) -> float:
    _expect(type(value) in (int, float) and math.isfinite(cast(float, value)))
    return cast(float, value)


def _index(value: object) -> int:
    _expect(type(value) is int and value >= 0)
    return cast(int, value)


def _stored_word(word: object) -> tuple[tuple[str, str | None], int, list[Any], list[float] | None]:
    """``(recording, word_index, fact, times)`` of one format 1 word view."""
    from podcast_mcp.gui import transcript_words as tw

    _expect(isinstance(word, Mapping))
    view = cast(Mapping[str, Any], word)
    target = view.get("timing_target")
    _expect(isinstance(target, Mapping))
    target = cast(Mapping[str, Any], target)
    track_id, source_id = target.get("track_id"), target.get("source_id")
    _expect(isinstance(track_id, str) and isinstance(source_id, str | None))
    index = _index(view.get("word_index"))
    _expect(index < _MAX_WORD_INDEX)
    _expect(_index(target.get("word_index")) == index)
    text = view.get("text")
    _expect(isinstance(text, str))
    confidence = view.get("confidence")
    if confidence is not None:
        _number(confidence)
    flags = 0
    for key, bit in (
        ("unsure", tw.UNSURE),
        ("suppressed", tw.SUPPRESSED),
        ("ignored", tw.IGNORED),
        ("suspect_hallucination", tw.SUSPECT_HALLUCINATION),
        ("audibility_locked", tw.AUDIBILITY_LOCKED),
    ):
        value = view.get(key, False)
        _expect(isinstance(value, bool))
        flags |= bit if value else 0
    start, end = view.get("timeline_start"), view.get("timeline_end")
    times = None if start is None and end is None else [_number(start), _number(end)]
    fact = [text, _number(view.get("start")), _number(view.get("end")), confidence, flags]
    return (cast(str, track_id), cast("str | None", source_id)), index, fact, times


def _words_from_rows(utterances: list[Any]) -> tuple[list[dict[str, Any]], Mapping[str, Any]]:
    from podcast_mcp.gui import transcript_words as tw

    keys: list[tuple[str, str | None]] = []
    held: list[dict[int, tuple[list[Any], list[float] | None]]] = []
    rows: list[dict[str, Any]] = []
    runs: list[list[list[int]]] = []
    for utterance in utterances:
        _expect(isinstance(utterance, dict))
        words = utterance.get("words", [])
        _expect(isinstance(words, list))
        refs: list[tuple[int, int]] = []
        for word in words:
            key, index, fact, times = _stored_word(word)
            value = (fact, times)
            # One index with two different values opens another recording of the same key.
            slot = next(
                (i for i, k in enumerate(keys) if k == key and held[i].get(index, value) == value),
                len(keys),
            )
            if slot == len(keys):
                keys.append(key)
                held.append({})
            held[slot][index] = value
            refs.append((slot, index))
        runs.append(tw.word_runs(refs))
        rows.append({k: v for k, v in utterance.items() if k != "words"})
    recordings = [
        tw.sent_recording(
            track_id,
            source_id,
            {i: fact for i, (fact, _) in named.items()},
            {"kind": "fixed"},
            {i: times for i, (_, times) in named.items()},
        )
        for (track_id, source_id), named in zip(keys, held, strict=True)
    ]
    return rows, {"detail": "full", "recordings": recordings, "runs": runs}


def _seated_words_to_recordings(raw: Mapping[str, Any]) -> dict[str, Any]:
    view = raw.get("view")
    _expect(isinstance(view, Mapping))
    view = dict(cast(Mapping[str, Any], view))
    transcript = view.get("transcript")
    if transcript is not None:
        _expect(isinstance(transcript, Mapping))
        utterances = cast(Mapping[str, Any], transcript).get("utterances")
        _expect(isinstance(utterances, list))
        rows, words = _words_from_rows(cast(list[Any], utterances))
        view["transcript"] = {
            **cast(Mapping[str, Any], transcript),
            "utterances": rows,
            "words": words,
        }
    return {**raw, "format": 2, "view": view}


# Each step takes a snapshot of its key's format to the next one.
STEPS: Mapping[int, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    1: _seated_words_to_recordings,
}


def upgrade_timeline_snapshot(raw: object) -> TimelineSnapshot | None:
    """*raw* at the current format, or None for an unknown format or a malformed word."""
    if not isinstance(raw, Mapping):
        return None
    snapshot = dict(raw)
    try:
        while type(snapshot.get("format")) is int and snapshot["format"] in STEPS:
            snapshot = STEPS[snapshot["format"]](snapshot)
    except _Malformed:
        return None
    if snapshot.get("format") != UPGRADED_TIMELINE_FORMAT:
        return None
    return cast("TimelineSnapshot", snapshot)

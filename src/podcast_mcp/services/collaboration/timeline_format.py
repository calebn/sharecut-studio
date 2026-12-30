"""Upgrade a stored ``timeline.json`` in memory. The file itself is never rewritten.

Format 2 stored seated words on each transcript row, only those a Viewer may hear. Format 3
stores them once per recording with a ``fixed`` clock: the stored times, copied.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.services.collaboration import transcript_words as tw

if TYPE_CHECKING:
    from podcast_mcp.services.collaboration.review_versions import TimelineSnapshot

TIMELINE_SNAPSHOT_FORMAT = 3
_MAX_WORD_INDEX = 2_000_000


class _Malformed(Exception):
    pass


def _expect(ok: bool) -> None:
    if not ok:
        raise _Malformed


def _number(value: object) -> float:
    _expect(type(value) in (int, float))
    try:
        _expect(math.isfinite(cast(float, value)))
    except OverflowError:
        raise _Malformed from None
    return cast(float, value)


def _index(value: object) -> int:
    _expect(type(value) is int and value >= 0)
    return cast(int, value)


def _stored_word(word: object) -> tuple[tuple[str, str | None], int, list[Any], list[float] | None]:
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
    _expect(isinstance(text, str | None))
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


def _seated_words_to_recordings(raw: Mapping[str, Any]) -> Mapping[str, Any]:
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
    return {**raw, "format": TIMELINE_SNAPSHOT_FORMAT, "view": view}


# Each step takes a snapshot of its key's format to a later one.
# Format 1 has no step: it holds words its timeline does not play, so no link may read it (#6868).
STEPS: Mapping[int, Callable[[Mapping[str, Any]], Mapping[str, Any]]] = {
    2: _seated_words_to_recordings,
}


def _check_words(snapshot: Mapping[str, Any]) -> None:
    """Refuse a current snapshot whose transcript words do not fit its rows."""
    view = snapshot.get("view")
    transcript = view.get("transcript") if isinstance(view, Mapping) else None
    if transcript is None:
        return
    _expect(isinstance(transcript, Mapping))
    rows = transcript.get("utterances")
    _expect(isinstance(rows, list))
    _expect(all(isinstance(row, Mapping) and "words" not in row for row in rows))
    words = tw.parse_transcript_words(transcript.get("words"), len(rows))
    _expect(words is not None and all(r["clock"]["kind"] == "fixed" for r in words["recordings"]))


def _state_no_unheard(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    view = snapshot["view"]
    transcript = view.get("transcript")
    if transcript is None:
        return snapshot
    words = transcript["words"]
    stated = {**words, "unheard": [[] for _ in words["runs"]]}
    return {**snapshot, "view": {**view, "transcript": {**transcript, "words": stated}}}


def upgrade_timeline_snapshot(raw: object) -> TimelineSnapshot | None:
    """*raw* at the current format, or None for an unknown format or malformed words."""
    if not isinstance(raw, Mapping):
        return None
    snapshot: Mapping[str, Any] = dict(raw)
    try:
        while type(snapshot.get("format")) is int and snapshot["format"] in STEPS:
            snapshot = STEPS[snapshot["format"]](snapshot)
        if (
            type(snapshot.get("format")) is not int
            or snapshot["format"] != TIMELINE_SNAPSHOT_FORMAT
        ):
            return None
        _check_words(snapshot)
    except _Malformed:
        return None
    if isinstance(snapshot.get("view"), Mapping):
        snapshot = _state_no_unheard(snapshot)
    return cast("TimelineSnapshot", snapshot)

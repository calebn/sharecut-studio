"""Seat the wire's words on their rows, as the client does, for assertions on a view."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.collaboration import transcript_words as tw
from podcast_mcp.services.collaboration.timeline_format import upgrade_timeline_snapshot
from podcast_mcp.services.document_sync.projection_mapper import (
    map_transcript_utterances_to_timeline,
)


def seated(transcript: Mapping[str, Any]) -> dict[str, Any]:
    """*transcript* with each row's ``words`` and no ``words`` key of its own."""
    if "words" not in transcript:
        return dict(transcript)
    assert all("words" not in row for row in transcript["utterances"])
    words = tw.fixed_clock(transcript["words"])
    rows = []
    for row, runs in zip(transcript["utterances"], words["runs"], strict=True):
        listed: list[dict[str, Any]] = []
        for slot, first, count in runs:
            held = words["recordings"][slot]
            for index in range(first, first + count):
                fact = held["facts"][index]
                times = held["clock"]["times"][index]
                word = {
                    "text": fact[0],
                    "start": fact[1],
                    "end": fact[2],
                    "timeline_start": times[0] if times else None,
                    "timeline_end": times[1] if times else None,
                    "mappable": times is not None,
                    "word_index": index,
                }
                if words["detail"] == "reading":
                    listed.append({**word, "ignored": False})
                    continue
                flags = fact[4]
                target = {
                    "track_id": held["track_id"],
                    "source_id": held["source_id"],
                    "word_index": index,
                }
                listed.append(
                    {
                        **word,
                        "timing_target": target,
                        "confidence": fact[3],
                        "unsure": bool(flags & tw.UNSURE),
                        "suppressed": bool(flags & tw.SUPPRESSED),
                        "ignored": bool(flags & tw.IGNORED),
                        "suspect_hallucination": bool(flags & tw.SUSPECT_HALLUCINATION),
                        "audibility_locked": bool(flags & tw.AUDIBILITY_LOCKED),
                    }
                )
        rows.append({**row, "words": listed})
    return {**{k: v for k, v in transcript.items() if k != "words"}, "utterances": rows}


def map_seated(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
    """The host's mapped transcript, its words seated."""
    out = map_transcript_utterances_to_timeline(*args, **kwargs)
    return seated(out) if out and isinstance(out.get("utterances"), list) else out


def wired(transcript: Mapping[str, Any]) -> dict[str, Any]:
    """Rows written with their ``words``, as the wire sends them; a word may give only some keys."""

    def whole(word: Mapping[str, Any]) -> dict[str, Any]:
        index = word.get("word_index", 0)
        target = {"track_id": "a", "source_id": None, "word_index": index}
        base = {"start": 0.0, "end": 0.0, "word_index": index, "timing_target": target}
        return {**base, **word}

    rows = [
        {**row, "words": [whole(w) for w in row["words"]]} if "words" in row else row
        for row in transcript["utterances"]
    ]
    stored = {"format": 2, "view": {"transcript": {**transcript, "utterances": rows}}}
    upgraded = upgrade_timeline_snapshot(stored)
    assert upgraded is not None
    return upgraded["view"]["transcript"]

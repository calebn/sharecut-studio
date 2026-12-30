"""The transcript as lines that an assistant reads before it edits, whole or a part at a time."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import recording_span_mapper
from podcast_mcp.models import CombinedUtterance, EpisodeProject, TranscriptKey, TranscriptWord
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.paging import rows_that_fit
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.tracks import unknown_track

_SHOWN_SEC = 0.005
# Pieces of a turn that a cut brought together are one.
_JOIN_SEC = 0.05
_LEAST_CHARS = 1_000

Plays = list[tuple[float, float]]
TurnLine = Callable[[int, CombinedUtterance, Plays], str]


@dataclass(frozen=True)
class TranscriptPart:
    """Which part of the transcript a reader asked for, and how much of it at a time."""

    track_id: str | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    max_chars: int = 40_000

    def check(self, project: EpisodeProject) -> None:
        if self.track_id is not None and project.track_by_id(self.track_id) is None:
            raise unknown_track(self.track_id, project)
        if self.max_chars < _LEAST_CHARS:
            raise CodedValueError(
                f"max_chars must be {_LEAST_CHARS} or more, got {self.max_chars}.",
                code="out_of_range",
            )
        for name, value in (("start_sec", self.start_sec), ("end_sec", self.end_sec)):
            if value is not None and not (math.isfinite(value) and value >= 0):
                raise CodedValueError(
                    f"{name} must be 0 or more seconds, got {value}.", code="out_of_range"
                )
        if self.end_sec is not None and self.end_sec <= self.since:
            raise CodedValueError(
                "end_sec must be after start_sec. Pick a later end_sec.",
                code="range_end_before_start",
            )

    @property
    def since(self) -> float:
        return self.start_sec or 0.0

    @property
    def until(self) -> float:
        return math.inf if self.end_sec is None else self.end_sec

    def holds(self, start: float, end: float) -> bool:
        """Whether something that lasts from ``start`` to ``end`` is in the part."""
        return start < self.until and (end > self.since or start >= self.since)


def format_transcript_timestamps(project: EpisodeProject, *, defaults: EffectiveConfig) -> str:
    """One line per turn, in the order that the episode plays them.

    A line starts with when the turn plays. The time in its own recording follows where that is
    another one, for the tools that cut by it. The number is the turn's index in the combined
    transcript, which ``cut_utterance_tool`` takes.
    """
    utterances = derive_combined_transcript(project, defaults=defaults).utterances
    return "\n".join(turn_lines(project, utterances, range(len(utterances))))


def turn_lines(
    project: EpisodeProject, utterances: Sequence[CombinedUtterance], turns: Iterable[int]
) -> list[str]:
    """The lines of :func:`format_transcript_timestamps` for these ``turns`` only."""
    chosen = list(turns)
    plays = dict(zip(chosen, _plays(project, [utterances[i] for i in chosen]), strict=True))
    order = sorted(chosen, key=lambda i: plays[i][0][0] if plays[i] else math.inf)
    return [timed_line(i, utterances[i], plays[i]) for i in order]


def timed_line(index: int, turn: CombinedUtterance, plays: Plays) -> str:
    return f"[{index}] {_when(turn, plays)} {turn.speaker} ({turn.track_id}): {turn.text}"


def plain_line(_index: int, turn: CombinedUtterance, plays: Plays) -> str:
    return f"{turn.speaker}: {turn.text}" if plays else f"(cut) {turn.speaker}: {turn.text}"


def transcript_lines_part(
    project: EpisodeProject, part: TranscriptPart, line: TurnLine, *, defaults: EffectiveConfig
) -> str:
    """The turns that play in ``part``, a ``line`` each, and a last line that says what is left.

    Turns that the episode doesn't play follow the last one that it does. They have no second to
    go on from, so those that don't fit are only counted.
    """
    turns = [
        (i, turn)
        for i, turn in enumerate(derive_combined_transcript(project, defaults=defaults).utterances)
        if part.track_id in (None, turn.track_id)
    ]
    placed: list[tuple[float, str]] = []
    cut: list[str] = []
    for (i, turn), plays in zip(turns, _plays(project, [turn for _, turn in turns]), strict=True):
        there = [start for start, end in plays if part.holds(start, end)]
        if there:
            placed.append((there[0], line(i, turn, plays)))
        elif not plays:
            cut.append(line(i, turn, plays))
    placed.sort(key=lambda row: row[0])
    count, go_on = rows_that_fit(
        ((at, len(text) + 1) for at, text in placed), since=part.since, budget=part.max_chars
    )
    shown = [text for _, text in placed[:count]]
    if go_on is not None:
        return "\n".join(
            [
                *shown,
                f"[More follows: this is {count} of {len(turns)} turns. "
                f"Call again with start_sec set to next_start_sec={go_on}]",
            ]
        )
    if part.end_sec is None:
        room = part.max_chars - sum(len(text) + 1 for text in shown)
        sizes = accumulate(len(text) + 1 for text in cut)
        fits = sum(1 for used in sizes if used <= room)
        shown += cut[:fits]
        if fits < len(cut):
            shown.append(
                f'[{len(cut) - fits} more turns are cut from the episode. format="json" with '
                "combined=true has them, by the time in their recording.]"
            )
    return "\n".join(shown) or f"[None of the {len(turns)} turns of the transcript is here.]"


def transcript_json_part(
    project: EpisodeProject, part: TranscriptPart, *, combined: bool, defaults: EffectiveConfig
) -> dict[str, Any]:
    """The turns (``combined``) or each track's words in ``part``, by the time in their recording.

    ``index`` is what the tools that take a turn or a word call it. A field that is not there has
    its usual value: a word is not suppressed, say.
    """
    if combined:
        turns = derive_combined_transcript(project, defaults=defaults).utterances
        rows = [
            (turn.start, i, turn)
            for i, turn in enumerate(turns)
            if part.track_id in (None, turn.track_id)
        ]
        shown, page = _json_rows(rows, part)
        return {**page, "utterances": [row for _, row in shown]}
    heard = [t for t in heard_transcripts(project) if part.track_id in (None, t.track_id)]
    words = [(word.start, i, word) for t in heard for i, word in enumerate(t.words)]
    owners = [t for t in heard for _ in t.words]
    shown, page = _json_rows(words, part)
    tracks: dict[TranscriptKey, dict[str, Any]] = {}
    for n, row in shown:
        t = owners[n]
        there = {"track_id": t.track_id, "source_id": t.source_id, "language": t.language}
        tracks.setdefault(t.key, {**there, "words": []})["words"].append(row)
    return {**page, "tracks": list(tracks.values())}


def _json_rows(
    rows: Sequence[tuple[float, int, CombinedUtterance | TranscriptWord]], part: TranscriptPart
) -> tuple[list[tuple[int, dict[str, Any]]], dict[str, Any]]:
    """The ``rows`` (start, index, item) that fit in ``part``, each with its place in ``rows``."""
    inside = sorted(
        (n for n, (start, _, item) in enumerate(rows) if part.holds(start, item.end)),
        key=lambda n: rows[n][0],
    )
    shown: list[tuple[int, dict[str, Any]]] = []

    def sizes() -> Iterator[tuple[float, int]]:
        for n in inside:
            start, index, item = rows[n]
            row = {"index": index, **item.model_dump(mode="json", exclude_defaults=True)}
            shown.append((n, row))
            yield start, len(json.dumps(row)) + 2

    fits, go_on = rows_that_fit(sizes(), since=part.since, budget=part.max_chars)
    page = {"total": len(rows), "truncated": go_on is not None, "next_start_sec": go_on}
    return shown[:fits], page


def _plays(project: EpisodeProject, utterances: Sequence[CombinedUtterance]) -> list[Plays]:
    timeline = SessionTimeline(project, frozen=True)
    mappers = {
        key: recording_span_mapper(timeline, *key)
        for key in {(u.track_id, u.source_id) for u in utterances}
    }
    return [
        merge_intervals(
            [
                (float(start), float(end))
                for start, end in mappers[u.track_id, u.source_id](
                    SourceSec(u.start), SourceSec(u.end)
                )
            ],
            gap=_JOIN_SEC,
        )
        for u in utterances
    ]


def _when(utterance: CombinedUtterance, plays: Plays) -> str:
    recorded = f"{utterance.start:.2f}-{utterance.end:.2f}s"
    if not plays:
        return f"not in the episode (recording {recorded})"
    episode = " and ".join(f"{start:.2f}-{end:.2f}s" for start, end in plays)
    [(start, end), *more] = plays
    same = abs(start - utterance.start) < _SHOWN_SEC and abs(end - utterance.end) < _SHOWN_SEC
    return episode if same and not more else f"{episode} (recording {recorded})"

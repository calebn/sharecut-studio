"""What each person says without a long pause, as the episode plays it: what a social clip can be."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.engines.main_play import main_play
from podcast_mcp.engines.mix_silences import HeardWord
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import (
    UTTERANCE_GAP_SEC,
    TranscriptWordRun,
    placement_ids,
    utterance_runs,
)
from podcast_mcp.export.caption_neighbours import split_at_pauses
from podcast_mcp.export.heard_runs import heard_word_runs
from podcast_mcp.models import EpisodeProject, Transcript
from podcast_mcp.util.word_spacing import spaced


class Recorded(NamedTuple):
    """A part of one of a track's recordings, on that recording's clock."""

    source_id: str | None
    start: float
    end: float


@dataclass(frozen=True)
class Answer:
    track_id: str
    speaker: str
    text: str
    start: float
    end: float
    recorded: tuple[Recorded, ...]
    """What it plays, in that order."""


@dataclass(frozen=True, slots=True)
class _Said:
    run: TranscriptWordRun
    heard: HeardWord
    turn: int
    """Which of the recording's turns it is from."""
    start: float
    end: float
    """When it is heard, as ``heard`` has it."""


def answers(project: EpisodeProject, *, defaults: EffectiveConfig) -> Iterator[Answer]:
    """Every answer on the episode's clock.

    Two answers stay two when the pause between them is shortened, and a cut inside one keeps it
    whole, as does a take put into it. An ad put into one, or a mute that leaves a pause, ends it.
    A project that has turns but no words gives the turns.
    """
    if not project.transcripts:
        yield from _turns(project, defaults=defaults)
        return
    begun = {(spoken.track_id, spoken.source_id): _begun(spoken) for spoken in project.transcripts}
    lanes: dict[str, list[_Said]] = defaultdict(list)
    for run, words in heard_word_runs(project):
        starts = begun[run.track_id, run.source_id]
        lanes[run.track_id].extend(
            _Said(run, heard, bisect_right(starts, heard.word.start), heard.start, heard.end)
            for heard in words
            if not _torn(heard)
        )
    for track_id, lane in lanes.items():
        lane.sort(key=lambda said: said.start)
        for part in split_at_pauses(lane, UTTERANCE_GAP_SEC):
            for answer in _split_at_turns(part):
                yield Answer(
                    track_id=track_id,
                    speaker=answer[0].run.speaker,
                    text=spaced([said.heard.word.text for said in answer]).strip(),
                    start=answer[0].start,
                    end=max(said.end for said in answer),
                    recorded=tuple(_recorded(answer)),
                )


def _split_at_turns(words: list[_Said]) -> Iterator[list[_Said]]:
    """*words*, split where a recording goes on with another turn than it had last."""
    answer: list[_Said] = []
    turns: dict[str | None, int] = {}
    for said in words:
        if turns.get(said.run.source_id, said.turn) != said.turn:
            yield answer
            answer, turns = [], {}
        answer.append(said)
        turns[said.run.source_id] = said.turn
    yield answer


def _begun(spoken: Transcript) -> list[float]:
    """When each answer begins in the recording, with the words that were cut out since."""
    said = [*spoken.words, *(cut.word for cut in spoken.archived_words)]
    words = sorted((word for word in said if not word.suppressed), key=lambda word: word.start)
    return [words[run.start].start for run in utterance_runs(words)]


def _torn(heard: HeardWord) -> bool:
    """Whether something was put into the middle of the word, as an ad can be."""
    spoken = heard.word.end - heard.word.start
    return heard.end - heard.start > spoken + UTTERANCE_GAP_SEC


def _recorded(answer: list[_Said]) -> Iterator[Recorded]:
    """The parts of the recordings that the words of *answer* are, split where one jumps."""
    part: Recorded | None = None
    for said in answer:
        source, word = said.run.source_id, said.heard.word
        if (
            part is not None
            and source == part.source_id
            and word.start - part.start >= 0
            and word.start - part.end <= UTTERANCE_GAP_SEC
        ):
            part = part._replace(end=max(part.end, word.end))
            continue
        if part is not None:
            yield part
        part = Recorded(source, word.start, word.end)
    if part is not None:
        yield part


def _turns(project: EpisodeProject, *, defaults: EffectiveConfig) -> Iterator[Answer]:
    timeline = SessionTimeline(project, frozen=True)
    for turn in derive_combined_transcript(project, defaults=defaults).utterances:
        play = main_play(
            timeline,
            turn.track_id,
            turn.start,
            turn.end,
            source_ids=placement_ids(timeline, turn.track_id, turn.source_id),
        )
        if play is not None:
            yield Answer(
                turn.track_id,
                turn.speaker,
                turn.text,
                *play,
                recorded=(Recorded(turn.source_id, turn.start, turn.end),),
            )

"""The transcript as lines that an assistant reads before it edits."""

from __future__ import annotations

import math

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import recording_span_mapper
from podcast_mcp.models import CombinedUtterance, EpisodeProject
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.timebase import SourceSec

_SHOWN_SEC = 0.005
# Pieces of a turn that a cut brought together are one.
_JOIN_SEC = 0.05


def format_transcript_timestamps(project: EpisodeProject, *, defaults: EffectiveConfig) -> str:
    """One line per turn, in the order that the episode plays them.

    A line starts with when the turn plays. The time in its own recording follows where that is
    another one, for the tools that cut by it. The number is the turn's index in the combined
    transcript, which ``cut_utterance_tool`` takes.
    """
    utterances = derive_combined_transcript(project, defaults=defaults).utterances
    plays = _plays(project, utterances)
    order = sorted(range(len(utterances)), key=lambda i: plays[i][0][0] if plays[i] else math.inf)
    return "\n".join(
        f"[{i}] {_when(utterances[i], plays[i])} {utterances[i].speaker} "
        f"({utterances[i].track_id}): {utterances[i].text}"
        for i in order
    )


def _plays(
    project: EpisodeProject, utterances: list[CombinedUtterance]
) -> list[list[tuple[float, float]]]:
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


def _when(utterance: CombinedUtterance, plays: list[tuple[float, float]]) -> str:
    recorded = f"{utterance.start:.2f}-{utterance.end:.2f}s"
    if not plays:
        return f"not in the episode (recording {recorded})"
    episode = " and ".join(f"{start:.2f}-{end:.2f}s" for start, end in plays)
    [(start, end), *more] = plays
    same = abs(start - utterance.start) < _SHOWN_SEC and abs(end - utterance.end) < _SHOWN_SEC
    return episode if same and not more else f"{episode} (recording {recorded})"

"""The words that a speaker split moved to the other lanes of one recording."""

from __future__ import annotations

from podcast_mcp.edits.inaudible_cuts import CutWordIndex
from podcast_mcp.edits.session_corridor import archived_spans
from podcast_mcp.engines.split_lanes import split_siblings
from podcast_mcp.models import EpisodeProject


def split_word_spans(
    project: EpisodeProject, track_id: str, source_id: str | None, *, cut: bool = False
) -> list[tuple[float, float]]:
    """Where the split siblings' words sound in ``track_id``'s own recording.

    A lane's transcript holds only its speaker's words, but the file has everybody's.
    ``cut`` adds those that a cut took. Empty for another recording on the lane, and
    for a track that is no split lane.
    """
    spans: list[tuple[float, float]] = []
    for lane in sorted(split_siblings(project, track_id)) if source_id is None else ():
        transcript = project.transcript_for_source(lane, None)
        spans += CutWordIndex.from_transcript(transcript, lane).live_spans
        spans += archived_spans(transcript) if cut else []
    return spans

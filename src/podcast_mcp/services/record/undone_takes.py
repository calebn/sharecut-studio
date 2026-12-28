"""Recordings that landed and left the project since, by Undo or an older version."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.landing_math import (
    duration_s,
    on_record_spans,
    record_source_id,
)
from podcast_mcp.services.record.state import TakeState
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.wav import WAV_HEADER_BYTES

_SLACK_S = 0.05
"""How far two recordings of one moment may start or end apart."""


def _in_project(project: EpisodeProject, session_id: str, row: Mapping[str, Any]) -> bool:
    source_id = record_source_id(
        session_id, int(row["take_index"]), str(row["participant_id"]), int(row["segment_index"])
    )
    # A copy placed beside partial audio has the id with a suffix.
    return any(
        source.id == source_id or source.id.startswith(f"{source_id}-")
        for source in project.sources
    )


def landed_source_missing(
    project: EpisodeProject, session_id: str, row: Mapping[str, Any], roles: Mapping[str, str]
) -> bool:
    """Whether a landed keeper's source has left the project.

    That leaves the upload row landed; landing again registers the source again. Segment rows
    never carry the room-tone take index (``status`` filters it out), so the source id is always
    a take's.
    """
    return roles.get(str(row["participant_id"])) != "producer" and not _in_project(
        project, session_id, row
    )


def undone_segments(
    project: EpisodeProject,
    session_id: str,
    rows: Sequence[Mapping[str, Any]],
    roles: Mapping[str, str],
    takes: Sequence[TakeState],
) -> set[tuple[str, int, int]]:
    """``(participant, take, segment)`` of each landed keeper that somebody took out again.

    Not one that a fuller recording of the same moment replaced, whether that one is in the
    project or was taken out too: the two would play on top of each other.
    """
    landed = [row for row in rows if row.get("landed")]
    by_index = {take.take_index: take for take in takes}
    return {
        (str(row["participant_id"]), int(row["take_index"]), int(row["segment_index"]))
        for row in landed
        if landed_source_missing(project, session_id, row, roles)
        and not any(_holds(other, row, by_index) for other in landed)
    }


def _holds(
    fuller: Mapping[str, Any], row: Mapping[str, Any], takes: Mapping[int, TakeState]
) -> bool:
    """Whether ``fuller`` recorded all that ``row`` did, and more of the take or later."""
    if (row["participant_id"], row["take_index"]) != (
        fuller["participant_id"],
        fuller["take_index"],
    ):
        return False
    take = takes.get(int(row["take_index"]))
    has, wants = _recorded_s(fuller, take), _recorded_s(row, take)
    left = subtract_intervals(wants, [(lo - _SLACK_S, hi + _SLACK_S) for lo, hi in has])
    return not left and (_length(has), int(fuller["segment_index"])) > (
        _length(wants),
        int(row["segment_index"]),
    )


def _recorded_s(row: Mapping[str, Any], take: TakeState | None) -> list[tuple[float, float]]:
    """The seconds of its take that a segment holds, less pauses: 48 kHz mono PCM16."""
    pcm_bytes = max(0, int(row.get("byte_length") or 0) - WAV_HEADER_BYTES)
    spans = on_record_spans(take, int(row.get("join_offset_ms") or 0), duration_s(pcm_bytes // 2))
    return [
        (
            span.recording_ms / 1000,
            span.recording_ms / 1000 + span.source_end_s - span.source_start_s,
        )
        for span in spans
    ]


def _length(spans: Sequence[tuple[float, float]]) -> float:
    return sum(end - start for start, end in spans)

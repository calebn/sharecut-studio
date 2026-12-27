"""The sync rows of a recorded camera file, one for each audio file it was recorded beside (#6041).

A person's microphone begins a new file every 20 minutes, at each resume and with another
microphone, and their camera at other moments. All files of a take have a place in seconds since
Start, so one measurement of a camera file against one audio file gives its rows for the others.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import chain, count

from podcast_mcp.engines.camera_frame import on_other_lead, row_lead_sec
from podcast_mcp.models import CameraMedia, CameraSync, EpisodeProject

#: An audio file this close to the camera's also has a row. It tells how the two audio files
#: follow each other where the camera begins a new file at the same moment.
_BESIDE_SEC = 1.0


@dataclass(frozen=True)
class LeadFile:
    """An audio file of a person, from *start_sec* since Start with the pauses in it."""

    source_id: str
    start_sec: float
    length_sec: float

    def is_beside(self, start_sec: float, end_sec: float) -> bool:
        return (
            self.start_sec < end_sec + _BESIDE_SEC
            and start_sec < self.start_sec + self.length_sec + _BESIDE_SEC
        )


def rows_beside(
    media: CameraMedia,
    pts: tuple[float, float],
    clock: CameraSync,
    leads: Sequence[LeadFile],
    there: Collection[str],
) -> list[CameraSync]:
    """The rows of *media*, with one for each of *leads* that it was recorded beside.

    The rows it has stay as they are. The one for the earliest lead gives the new ones: where a
    lead starts is told by those before it, and one of them can come late. *clock* is where the
    take's clock has the file, for a lead that begins at Start, and serves a file without a row.
    The picture is at *pts*, and only a lead that is *there* gets a row.
    """
    starts = {lead.source_id: lead.start_sec for lead in leads}
    placed = [row for row in media.sync if row.usable and row.lead_source_id in starts]
    row = min(placed, key=lambda row: starts[row.lead_source_id], default=clock)
    start = starts.get(row.lead_source_id, 0.0)
    begin, end = (start + row_lead_sec(row, at) for at in pts)
    rows = list(media.sync)
    have = {row.lead_source_id for row in rows}
    for lead in leads:
        if lead.source_id in have or lead.source_id not in there or not lead.is_beside(begin, end):
            continue
        taken = {row.id for row in rows}
        ids = chain([media.landed_row_id], (f"{media.landed_row_id}_{n}" for n in count(1)))
        row_id = next(row_id for row_id in ids if row_id not in taken)
        rows.append(on_other_lead(row, lead.source_id, start - lead.start_sec, row_id))
    return rows


def rows_moved(media: CameraMedia, moved: CameraSync, end_pts_sec: float) -> list[CameraSync]:
    """The rows of *media* once the one with the id of *moved* became it.

    Those that landing made say one thing, so they go with it. A row for another track that the
    camera followed stays. *end_pts_sec* is the file's end, which comes after every step.
    """
    was = next(row for row in media.sync if row.id == moved.id)
    landed = media.landed_sync

    def after(row: CameraSync) -> CameraSync:
        if row is was:
            return moved
        if was not in landed or row not in landed:
            return row
        later = row_lead_sec(row, end_pts_sec) - row_lead_sec(was, end_pts_sec)
        return on_other_lead(moved, row.lead_source_id, later, row.id)

    return [after(row) for row in media.sync]


def drop_lost_leads(project: EpisodeProject) -> set[str]:
    """Take the rows for recordings that left the project off every camera file, and say which
    files had one. Where landing's own row goes, one that it made from that takes its place."""
    there = {source.id for source in project.sources}
    changed: set[str] = set()
    for media in (media for camera in project.timeline.cameras for media in camera.media):
        kept = [row for row in media.sync if row.lead_source_id in there]
        if len(kept) == len(media.sync):
            continue
        changed.add(media.id)
        media.sync = kept
        landed = media.landed_sync
        if landed and all(row.id != media.landed_row_id for row in landed):
            media.sync = [
                row.model_copy(update={"id": media.landed_row_id}) if row is landed[0] else row
                for row in kept
            ]
    return changed


__all__ = ["LeadFile", "drop_lost_leads", "rows_beside", "rows_moved"]

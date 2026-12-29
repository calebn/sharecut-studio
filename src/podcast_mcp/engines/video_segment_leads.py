"""The sync rows of a recorded camera file, one for each audio file it was recorded beside (#6041).

A person's microphone begins a new file every 20 minutes, at each resume and with another
microphone, and their camera at other moments. All files of a take have a place in seconds since
Start, so one measurement of a camera file against one audio file gives its rows for the others.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from podcast_mcp.engines.camera_frame import on_other_lead, row_lead_sec
from podcast_mcp.engines.off_record import RECORD_SOURCE_ID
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
    clock: CameraSync | None,
    leads: Sequence[LeadFile],
    there: Collection[str],
) -> list[CameraSync]:
    """The rows of *media*, with one for each of *leads* that it was recorded beside.

    The rows it has stay as they are. The one for the earliest lead gives the new ones: where a
    lead starts is told by those before it, and one of them can come late. *clock* is where the
    take's clock has the file, for a lead that begins at Start, and serves a file without a row.
    A place found by sound or by a person, whose recording left the project, goes before it. The
    picture is at *pts*, and only a lead that is *there* gets a row.
    """
    starts = {lead.source_id: lead.start_sec for lead in leads}
    rows = list(media.sync)
    placed = [row for row in rows if row.usable and row.lead_source_id in starts]
    left = [row for row in media.left_sync if row.lead_source_id in starts]
    if left and not any(row.found for row in placed):
        rows = [row for row in rows if row.found or row.lead_source_id not in starts]
        placed = left
    row = min(placed, key=lambda row: starts[row.lead_source_id], default=clock)
    if row is None:
        return rows
    start = starts.get(row.lead_source_id, 0.0)
    begin, end = (start + row_lead_sec(row, at) for at in pts)
    have = {row.lead_source_id for row in rows}
    new = [
        lead
        for lead in leads
        if lead.source_id not in have and lead.source_id in there and lead.is_beside(begin, end)
    ]
    # A row that is held for one of them gives way to the one it gets.
    back = have | {lead.source_id for lead in new}
    held = [row for row in media.left_sync if row.lead_source_id not in back]
    taken = {row.id for row in (*rows, *held)}
    for lead in new:
        row_id = media.id_beside(row, taken)
        taken.add(row_id)
        rows.append(on_other_lead(row, lead.source_id, start - lead.start_sec, row_id))
    return rows


def move_rows(media: CameraMedia, moved: CameraSync, end_pts_sec: float) -> None:
    """Let the row of *media* with the id of *moved* become it.

    Those made from the same measurement say one thing, so they go with it, also one that is held
    for a recording that left. A row for another track that the camera followed stays.
    *end_pts_sec* is the file's end, which comes after every step.
    """
    was = next(row for row in media.sync if row.id == moved.id)

    def after(row: CameraSync) -> CameraSync:
        if row is was:
            return moved
        if not media.same_place(was, row):
            return row
        later = row_lead_sec(row, end_pts_sec) - row_lead_sec(was, end_pts_sec)
        return on_other_lead(moved, row.lead_source_id, later, row.id)

    media.sync, media.left_sync = (
        [after(row) for row in rows] for rows in (media.sync, media.left_sync)
    )


def drop_lost_leads(project: EpisodeProject, *, may_return: bool) -> set[str]:
    """Take the rows for recordings that left the project off every camera file, and say which files had one.

    With *may_return* a file keeps the place that a person or its sound gave it, for when the
    recording lands again."""
    there = {source.id for source in project.sources}
    changed: set[str] = set()
    for media in (media for camera in project.timeline.cameras for media in camera.media):
        kept = [row for row in media.sync if row.lead_source_id in there]
        if len(kept) == len(media.sync):
            continue
        changed.add(media.id)
        if may_return:
            leave_places(media, [row for row in media.sync if row not in kept])
        take_off_rows(media, {row.lead_source_id for row in media.sync} - there)
    return changed


def take_off_rows(media: CameraMedia, leads: Collection[str]) -> None:
    """Take the rows for *leads* off *media*. Where landing's own goes, one made from it takes its
    place."""
    media.sync = [row for row in media.sync if row.lead_source_id not in leads]
    landed = media.landed_sync
    if landed and all(row.id != media.landed_row_id for row in landed):
        media.sync = [
            row.model_copy(update={"id": media.landed_row_id}) if row is landed[0] else row
            for row in media.sync
        ]


def leave_places(media: CameraMedia, rows: Sequence[CameraSync]) -> None:
    """Hold *rows* until the recordings they are for are back, in place of older ones for them.

    Only a recording of a room comes back with its id, and its clock tells the other places."""
    rows = [row for row in rows if row.found and RECORD_SOURCE_ID.match(row.lead_source_id)]
    leads = {row.lead_source_id for row in rows}
    media.left_sync = [row for row in media.left_sync if row.lead_source_id not in leads]
    stay = [row for row in (*media.sync, *media.left_sync) if row.lead_source_id not in leads]
    # Landing's own id is for a row that counts.
    taken = {media.landed_row_id, *(row.id for row in stay)}
    for row in rows:
        row_id = media.id_beside(row, taken)
        taken.add(row_id)
        media.left_sync.append(row.model_copy(update={"id": row_id}))


__all__ = [
    "LeadFile",
    "drop_lost_leads",
    "leave_places",
    "rows_beside",
    "take_off_rows",
]

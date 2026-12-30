from __future__ import annotations

from collections.abc import Sequence
from time import monotonic

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import landed_segment_paths
from podcast_mcp.services.record.landing_video import video_take_id
from podcast_mcp.services.record.video_landing_authority import take_live
from podcast_mcp.services.record.video_segment_rows import stamp_text
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentKey,
    VideoSegmentRow,
    VideoSegmentState,
)
from podcast_mcp.util.fingerprint import file_stamp, stamped_sha256

HASH_BUDGET_S = 5.0
_HELD_STATES = frozenset(
    {VideoSegmentState.STAGED, VideoSegmentState.LANDED, VideoSegmentState.LAND_FAILED}
)


def held_segments(ws: ProjectWorkspace, rows: Sequence[VideoSegmentRow]) -> set[VideoSegmentKey]:
    """Rows whose saved file is still the one read back against the uploaded SHA-256.

    Cheap enough to answer during a take: the file is stat'd, not hashed again.
    """
    held: set[VideoSegmentKey] = set()
    for row in rows:
        if row.state not in _HELD_STATES or row.relpath is None or row.file_stamp is None:
            continue
        try:
            stamp = file_stamp(ws.path.parent / row.relpath)
        except (OSError, ValueError):
            continue
        if stamp.size == row.declared_bytes and stamp_text(stamp) == row.file_stamp:
            held.add(row.key)
    return held


def kept_segments(ws: ProjectWorkspace, rows: Sequence[VideoSegmentRow]) -> set[VideoSegmentKey]:
    """Landed rows whose file the project holds now with the uploaded bytes."""
    landed = [row for row in rows if row.state is VideoSegmentState.LANDED]
    if not landed or take_live(ws.project):
        return set()
    paths = landed_segment_paths(ws.project, ws.path.parent)
    kept: dict[VideoSegmentKey, tuple[str, int, str]] = {}
    spent = 0.0
    for row in landed:
        if spent >= HASH_BUDGET_S:
            break
        digest = row.sha256.lower()
        take_id = video_take_id(row.session_id, row.take_index, row.participant_id)
        held = (take_id, row.segment_index, digest)
        path = paths.get(held)
        if path is None:
            continue
        try:
            if path.stat().st_size != row.declared_bytes:
                continue
            started = monotonic()
            found = stamped_sha256(path)
            spent += monotonic() - started
        except (OSError, ValueError):
            continue
        if found == digest:
            kept[row.key] = held
    if not kept:
        return set()
    project = ws.reload()
    if take_live(project):
        return set()
    now = landed_segment_paths(project, ws.path.parent)
    return {key for key, held in kept.items() if held in now and now[held] == paths[held]}

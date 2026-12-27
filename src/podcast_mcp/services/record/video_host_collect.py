"""From the files the host's page wrote to rows of the segment ledger (#6042).

The landing worker calls this while no take runs. A segment that nobody finished, because the
page, the app or the computer stopped, is cut after its last whole fragment first, which is all
that a fragmented MP4 needs to play. Whether it is video is for the staging to find out, as with a
guest's: what can't be landed stays as a failed row that the status counts.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadService
from podcast_mcp.services.record.upload_direct import (
    video_segment_object_key,
    video_segment_relpath,
)
from podcast_mcp.services.record.video_host_files import HostVideoFiles, HostVideoSegment
from podcast_mcp.services.record.video_host_fragments import (
    Fragment,
    fitting,
    length_sec,
    whole_fragments,
)
from podcast_mcp.services.record.video_segment_store import VideoSegmentKey, VideoSegmentState
from podcast_mcp.services.record.video_upload_multipart import install_staged
from podcast_mcp.util.hashing import sha256_file

if TYPE_CHECKING:
    from podcast_mcp.services.record.video_landing_cycle import VideoLandingCycle

log = logging.getLogger(__name__)

_S = VideoSegmentState


def remove_discarded_host_video(cycle: VideoLandingCycle) -> None:
    files = HostVideoFiles(cycle.root)
    takes = files.takes()
    if not takes:
        return
    uploads = RecordUploadService(cycle.workspace().project)
    for session_id, take in takes:
        if take in uploads.tombstoned_takes(session_id):
            files.remove_take(session_id, take)


def _shorten(
    cycle: VideoLandingCycle, files: HostVideoFiles, segment: HostVideoSegment
) -> list[Fragment]:
    """What the segment holds, once what is too long for one is cut off into the next.

    A computer that slept in the take leaves a jump in the times, which can make five minutes of
    video an hour long. The part before the jump and the part after it both fit.
    """
    fragments = whole_fragments(segment.path)
    count = fitting(fragments) if fragments else 0
    if count < len(fragments):
        first, rest = fragments[0], fragments[count]
        start_sec = segment.start_session_sec + max(rest.start_sec - first.start_sec, 0.0)
        files.cut(segment, first.offset, rest, start_sec)
    rows = cycle.store().rows_for_participant(segment.session_id, HOST_PARTICIPANT_ID)
    taken = [row.segment_index for row in rows if row.take_index == segment.take_index]
    files.number_rest(segment, max(taken, default=-1))
    return fragments[:count]


def _uploaded(cycle: VideoLandingCycle, key: VideoSegmentKey, digest: str) -> bool:
    store = cycle.store()
    store.transition(key, digest, _S.OPEN, _S.COMPLETING)
    return store.transition(key, digest, _S.COMPLETING, _S.UPLOADED).applied


def _collect(cycle: VideoLandingCycle, files: HostVideoFiles, found: HostVideoSegment) -> bool:
    segment = files.close_broken_off(found, cycle.is_quiet)
    if segment is None:
        return False
    fragments = _shorten(cycle, files, segment)
    digest = sha256_file(segment.path)
    slot = (HOST_PARTICIPANT_ID, segment.take_index, segment.segment_index, digest)
    key = VideoSegmentKey(
        segment.session_id, segment.take_index, HOST_PARTICIPANT_ID, segment.segment_index
    )
    cycle.store().reserve(
        key,
        sha256=digest,
        declared_bytes=segment.path.stat().st_size,
        object_key=video_segment_object_key(segment.session_id, *slot, peer=True),
        start_session_sec=segment.start_session_sec,
        duration_sec=length_sec(fragments),
        rung_id=segment.rung_id,
    )
    # In its place before the ledger says so: the staging that follows finds it there and copies
    # nothing. A crash before this makes it run again; one after it leaves the file in its place
    # and the row open, which ``_moved_before`` puts right, also when a disk without hard links
    # has the file only there.
    final = cycle.root / video_segment_relpath(segment.session_id, *slot)
    install_staged(segment.path, final, digest)
    _uploaded(cycle, key, digest)
    files.remove(segment)
    return True


def _moved_before(cycle: VideoLandingCycle) -> bool:
    """Go on with a segment that was in its place when a crash came before the ledger said so."""
    moved = False
    for row in cycle.store().non_terminal_rows():
        if row.participant_id != HOST_PARTICIPANT_ID or row.state not in {_S.OPEN, _S.COMPLETING}:
            continue
        final = cycle.root / video_segment_relpath(
            row.session_id, row.participant_id, row.take_index, row.segment_index, row.sha256
        )
        if final.is_file() and final.stat().st_size == row.declared_bytes:
            moved = _uploaded(cycle, row.key, row.sha256) or moved
    return moved


def collect_host_video(cycle: VideoLandingCycle) -> bool:
    """Move one segment into the ledger; False when none can go now."""
    if _moved_before(cycle):
        return True
    files = HostVideoFiles(cycle.root)
    for segment in files.segments():
        try:
            if _collect(cycle, files, segment):
                return True
        except (RecordUploadError, OSError) as exc:
            # A full quota, for one, empties as the segments before this one are staged.
            log.warning("host video segment is waiting (%s)", type(exc).__name__)
    return False


__all__ = ["collect_host_video", "remove_discarded_host_video"]

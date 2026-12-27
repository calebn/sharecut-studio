"""From the files the host's page wrote to rows of the segment ledger (#6042).

The landing worker calls this while no take runs. A segment that the page finished moves on as it
is. One that nobody finished, because the page, the app or the computer stopped, is cut after its
last whole fragment first, which is all that a fragmented MP4 needs to play.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.services.media import DownloadCancelled
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadService
from podcast_mcp.services.record.upload_direct import (
    video_segment_object_key,
    video_segment_relpath,
)
from podcast_mcp.services.record.video_host_files import HostVideoFiles, HostVideoSegment
from podcast_mcp.services.record.video_segment_probe import (
    NotVideoError,
    ProbeToolMissingError,
    ProbeUnavailableError,
)
from podcast_mcp.services.record.video_segment_store import VideoSegmentKey, VideoSegmentState
from podcast_mcp.services.record.video_upload_multipart import install_staged
from podcast_mcp.util.hashing import sha256_file

if TYPE_CHECKING:
    from podcast_mcp.services.record.video_landing_cycle import VideoLandingCycle

log = logging.getLogger(__name__)

_S = VideoSegmentState


def whole_fragments_end(path: Path) -> int:
    """Where the last whole fragment (moof and mdat) of a file ends; 0 when it has none."""
    size = path.stat().st_size
    end = at = 0
    after_moof = False
    with path.open("rb") as handle:
        while at + 8 <= size:
            handle.seek(at)
            header = handle.read(16)
            length = int.from_bytes(header[:4], "big")
            if length == 1:
                length = int.from_bytes(header[8:16], "big")
            if length < 8 or at + length > size:
                break
            at += length
            kind = header[4:8]
            if kind == b"mdat" and after_moof:
                end = at
            after_moof = kind == b"moof"
    return end


def remove_discarded_host_video(cycle: VideoLandingCycle) -> None:
    files = HostVideoFiles(cycle.root)
    takes = files.takes()
    if not takes:
        return
    uploads = RecordUploadService(cycle.workspace().project)
    for session_id, take in takes:
        if take in uploads.tombstoned_takes(session_id):
            files.remove_take(session_id, take)


def _finish_broken_off(
    cycle: VideoLandingCycle, files: HostVideoFiles, segment: HostVideoSegment
) -> HostVideoSegment | None:
    """Finish what the page left open, or None when it can't be yet or nothing of it plays."""
    if not cycle.is_quiet(segment.path):
        return None
    end = whole_fragments_end(segment.path)
    try:
        if end == 0:
            raise NotVideoError
        os.truncate(segment.path, end)
        facts = cycle.probe(segment.path)
    except NotVideoError:
        log.info("host video segment without a whole fragment removed")
        files.remove(segment)
        return None
    except (ProbeToolMissingError, ProbeUnavailableError, DownloadCancelled) as exc:
        log.warning("host video segment not finished yet (%s)", type(exc).__name__)
        return None
    return files.finish(
        segment.session_id,
        segment.take_index,
        segment.segment_index,
        byte_length=end,
        duration_sec=facts.duration_sec,
    )


def _collect(cycle: VideoLandingCycle, files: HostVideoFiles, found: HostVideoSegment) -> bool:
    segment = _finish_broken_off(cycle, files, found) if found.duration_sec is None else found
    if segment is None or segment.duration_sec is None:
        return False
    digest = sha256_file(segment.path)
    slot = (HOST_PARTICIPANT_ID, segment.take_index, segment.segment_index, digest)
    key = VideoSegmentKey(
        segment.session_id, segment.take_index, HOST_PARTICIPANT_ID, segment.segment_index
    )
    store = cycle.store()
    store.reserve(
        key,
        sha256=digest,
        declared_bytes=segment.path.stat().st_size,
        object_key=video_segment_object_key(segment.session_id, *slot, peer=True),
        start_session_sec=segment.start_session_sec,
        duration_sec=segment.duration_sec,
        rung_id=segment.rung_id,
    )
    # In its place before the ledger says so: the staging that follows finds it there and copies
    # nothing. Until the file here is removed, a crash only makes this run again.
    final = cycle.root / video_segment_relpath(segment.session_id, *slot)
    install_staged(segment.path, final, digest)
    store.transition(key, digest, _S.OPEN, _S.COMPLETING)
    store.transition(key, digest, _S.COMPLETING, _S.UPLOADED)
    files.remove(segment)
    return True


def collect_host_video(cycle: VideoLandingCycle) -> bool:
    """Move one segment into the ledger; False when none can go now."""
    files = HostVideoFiles(cycle.root)
    for segment in files.segments():
        try:
            if _collect(cycle, files, segment):
                return True
        except (RecordUploadError, OSError) as exc:
            # A full quota, for one, empties as the segments before this one are staged.
            log.warning("host video segment is waiting (%s)", type(exc).__name__)
    return False


__all__ = ["collect_host_video", "remove_discarded_host_video", "whole_fragments_end"]

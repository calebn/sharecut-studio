"""One part of a guest's video on its way from the host's page into the project (#6041).

The host's page got the part over its data channel to the guest, with the guest's ticket. The
part is written beside its place, checked against the ticket and then moved there, so what the
store lists is always whole. Sending a part again puts the same bytes in the same place.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import tempfile
from pathlib import Path
from types import TracebackType

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import DISK_RESERVE_BYTES, free_disk_bytes
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadService
from podcast_mcp.services.record.video_part_ticket import PartTicket, read_part_ticket
from podcast_mcp.services.record.video_peer_store import PeerVideoStore, peer_segment_key
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentRow,
    VideoSegmentState,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_upload_caps import (
    VideoDiskFullError,
    VideoStoreUnavailableError,
    VideoTicketInvalidError,
    VideoUploadGoneError,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.workspace_admission import operation, project_ref
from podcast_mcp.util.write_failure import is_disk_full


def video_write_error(exc: OSError) -> RecordUploadError:
    if is_disk_full(exc):
        return VideoDiskFullError("The disk is full. Free some space, then the video goes on.")
    if isinstance(exc, FileNotFoundError):
        return VideoUploadGoneError("This video upload is no longer open.")
    return VideoStoreUnavailableError("The part could not be written. Try again in a moment.")


class PeerPartWrite:
    """Takes the part's bytes in order; leaving the ``with`` block drops what is unfinished."""

    def __init__(self, ws: ProjectWorkspace, ticket: PartTicket) -> None:
        self._ws = ws
        self._ticket = ticket
        self._digest = hashlib.sha256()
        self._size = 0
        with operation(project_ref(ws.project)):
            row = self._require_open()
            self._path = PeerVideoStore(ws.project.workspace_path()).part_path(
                ticket.object_key, ticket.upload_id, ticket.part_number
            )
            try:
                # A finished segment is copied once more as it lands: keep that room free.
                needed = ticket.byte_length + row.declared_bytes + DISK_RESERVE_BYTES
                if free_disk_bytes(self._path.parent) < needed:
                    raise VideoDiskFullError(
                        "There is not enough free disk space for guest video. "
                        "Free some space, then the video goes on."
                    )
                with contextlib.ExitStack() as opening:
                    self._handle = opening.enter_context(
                        tempfile.NamedTemporaryFile(
                            dir=self._path.parent, prefix="", suffix=".partial", delete=False
                        )
                    )
                    self._open = opening.pop_all()
            except OSError as exc:
                raise video_write_error(exc) from exc

    def __enter__(self) -> PeerPartWrite:
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        with contextlib.suppress(OSError):
            self._open.close()
        with contextlib.suppress(OSError):
            Path(self._handle.name).unlink(missing_ok=True)

    def _require_open(self) -> VideoSegmentRow:
        """The upload the ticket was made for must still be the segment's open one."""
        project = self._ws.project
        key = peer_segment_key(self._ticket.object_key)
        if key.take_index in RecordUploadService(project).tombstoned_takes(key.session_id):
            raise RecordUploadError("the take was discarded", code="take_discarded")
        row = cached_video_segment_store(
            sync_db_path(project), workspace_ref=project_ref(project)
        ).get(key)
        if (
            row is None
            or row.state is not VideoSegmentState.OPEN
            or row.object_key != self._ticket.object_key
            or row.upload_id != self._ticket.upload_id
        ):
            raise VideoUploadGoneError("This video upload is no longer open.")
        return row

    def write(self, chunk: bytes) -> None:
        self._size += len(chunk)
        if self._size > self._ticket.byte_length:
            raise VideoTicketInvalidError("The part is longer than its ticket says.")
        self._digest.update(chunk)
        try:
            self._handle.write(chunk)
        except OSError as exc:
            raise video_write_error(exc) from exc

    def finish(self) -> None:
        digest = base64.b64encode(self._digest.digest()).decode("ascii")
        if (self._size, digest) != (self._ticket.byte_length, self._ticket.digest_b64):
            raise VideoTicketInvalidError("The part is not the one its ticket was made for.")
        with operation(project_ref(self._ws.project)):
            self._require_open()
            try:
                self._handle.close()
                publish_completed_file(Path(self._handle.name), self._path)
            except OSError as exc:
                raise video_write_error(exc) from exc


def open_peer_part(ws: ProjectWorkspace, ticket: str, *, body_bytes: int | None) -> PeerPartWrite:
    """Check the ticket, the upload and the disk before any of the body is read."""
    part = read_part_ticket(ws.project.workspace_path(), ticket)
    if body_bytes is not None and body_bytes != part.byte_length:
        raise VideoTicketInvalidError("The part is not as long as its ticket says.")
    return PeerPartWrite(ws, part)


__all__ = ["PeerPartWrite", "open_peer_part", "video_write_error"]

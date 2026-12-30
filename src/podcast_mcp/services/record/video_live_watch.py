"""Whether a take runs, as the landing worker reads it, and how a fetch of guest video goes by
it (#6521)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.models import EpisodeProject, record_artifacts_dir
from podcast_mcp.services.media import DownloadCancelled, DownloadPaused, Ranges, free_disk_bytes
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_direct import is_peer_video_key
from podcast_mcp.services.record.video_call_health import call_governor
from podcast_mcp.services.record.video_landing_authority import running_take
from podcast_mcp.services.record.video_live_floor import disk_reserve_bytes
from podcast_mcp.services.record.video_live_pace import (
    LIVE_RANGE_BYTES,
    LOCAL_RATE,
    Pacer,
    watching,
)
from podcast_mcp.services.record.video_segment_store import VideoSegmentRow
from podcast_mcp.services.record.video_upload_multipart import STAGING_DIR_NAME

log = logging.getLogger(__name__)

#: How old the answer to "does a take run" may be while a file is read.
LIVE_CHECK_S = 5.0


@dataclass(frozen=True)
class Fetch:
    """How one file is read."""

    #: Called after each read with its size. Raises ``DownloadCancelled`` for an outdated plan,
    #: and for a worker that stops while it waits for the rate.
    pace: Callable[[int], None]
    #: The worker stops, the take was discarded, or a take started or stopped under a plan
    #: that was made for the other.
    stopped: Callable[[], bool]
    #: None is the download's own.
    ranges: Ranges | None


class TakeWatch:
    def __init__(
        self, root: Path, project: Callable[[], EpisodeProject], cancel: Callable[[], bool]
    ) -> None:
        self._root = root
        self._project = project
        self._cancel = cancel
        self._checked_at = 0.0
        #: The take that ran when last read, None for none.
        self.take: tuple[str, int] | None = None

    @property
    def live(self) -> bool:
        return self.take is not None

    def read(self, project: EpisodeProject | None = None) -> bool:
        self._checked_at = time.monotonic()
        self.take = running_take(project or self._project())
        return self.live

    def now(self) -> bool:
        """``read``, at most every few seconds: a download asks after each read."""
        if time.monotonic() - self._checked_at >= LIVE_CHECK_S:
            return self.read()
        return self.live

    def local_pace(self, cancel: Callable[[], bool] | None = None) -> Pacer:
        return Pacer(lambda: LOCAL_RATE if self.now() else None, cancel=cancel or self._cancel)

    def _discarded(self, row: VideoSegmentRow) -> bool:
        try:
            takes = RecordUploadService(self._project()).tombstoned_takes(row.session_id)
        except Exception as exc:
            log.warning("tombstones unreadable (%s)", type(exc).__name__)
            return False
        return row.take_index in takes

    def fetch(self, row: VideoSegmentRow) -> Fetch:
        """The plan for reading this row's file, made for the take as last read."""
        # From the host's page the parts are on this computer: no line to keep clear.
        peer = is_peer_video_key(row.object_key)
        planned = self.live
        looked_at = time.monotonic()
        stale = False

        def outdated() -> bool:
            nonlocal stale, looked_at
            if not stale and not peer:
                stale = self.now() != planned
            if not stale and time.monotonic() - looked_at >= LIVE_CHECK_S:
                looked_at = time.monotonic()
                stale = self._discarded(row)
            return stale

        def stopped() -> bool:
            return outdated() or self._cancel()

        if peer:
            pace = self.local_pace(stopped)
        else:
            governor = call_governor(self._root)
            pace = Pacer(
                lambda: governor.rate() if self.now() else None,
                cancel=stopped,
                took=governor.took,
            )
        paced = watching(pace, self._check_room)

        def read(count: int) -> None:
            paced(count)
            # Not for a worker that stops: a read that need not wait then ends as it would.
            if outdated():
                raise DownloadCancelled("The download was cancelled.")

        ranges = Ranges(LIVE_RANGE_BYTES, 1) if planned and not peer else None
        return Fetch(read, stopped, ranges)

    def _check_room(self) -> None:
        """Stop a fetch that the take's own writing has left too little room for."""
        if not self.now():
            return
        free = free_disk_bytes(record_artifacts_dir(self._root) / STAGING_DIR_NAME)
        need = disk_reserve_bytes(self._project())
        if free < need:
            raise DownloadPaused(
                "The live recording needs the free space.", need_bytes=need, free_bytes=free
            )


__all__ = ["LIVE_CHECK_S", "Fetch", "TakeWatch"]

"""The host's own camera video while it is recorded, straight in the project (#6042).

The host's page and this server run on one computer, so the page appends each fragment here as it
is recorded and keeps none of it:

    artifacts/record/video_host/{session}/{take}/
        0003_312.04_1080p30.mp4          still growing, or broken off
        0003_312.04_1080p30_300.02.mp4   finished: its length in seconds comes last

A name says all that the ledger needs to know, so a crash or a restart leaves nothing to mend.
Once no take runs, the landing worker moves the segments on (``video_host_collect.py``).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from filelock import Timeout

from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.media import DISK_RESERVE_BYTES, free_disk_bytes
from podcast_mcp.services.record.upload import parse_session_id
from podcast_mcp.services.record.video_peer_part import video_write_error
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_SEGMENT_MAX_BYTES,
    VideoDiskFullError,
    VideoGapError,
    VideoSegmentTooLargeError,
    VideoStoreUnavailableError,
    VideoUploadGoneError,
    parse_video_index,
)
from podcast_mcp.util.atomic_file import fsync_directory, grow_file, retry_windows_sharing
from podcast_mcp.util.file_locks import hold_shared_file_lock

STORE_DIR_NAME = "video_host"
LOCK_NAME = "video-host.lock"
LOCK_TIMEOUT_S = 10.0
#: The file is synced each time it grows past another of these: about every 13 s at 1080p.
SYNC_BYTES = 16 * 1024**2
_NAME = re.compile(
    r"(?P<segment>\d{4})_(?P<start>[0-9.e-]+)_(?P<rung>[A-Za-z0-9]+)"
    r"(?:_(?P<duration>[0-9.e-]+))?\.mp4"
)


@dataclass(frozen=True)
class HostVideoSegment:
    session_id: str
    take_index: int
    segment_index: int
    start_session_sec: float
    rung_id: str
    #: None until the segment is finished.
    duration_sec: float | None
    path: Path

    @property
    def name(self) -> str:
        end = "" if self.duration_sec is None else f"_{self.duration_sec!r}"
        return f"{self.segment_index:04d}_{self.start_session_sec!r}_{self.rung_id}{end}.mp4"


def _segments(folder: Path, session_id: str, take_index: int) -> list[HostVideoSegment]:
    try:
        entries = sorted(folder.iterdir())
    except FileNotFoundError:
        return []
    return [
        HostVideoSegment(
            session_id,
            take_index,
            int(match["segment"]),
            float(match["start"]),
            match["rung"],
            None if match["duration"] is None else float(match["duration"]),
            entry,
        )
        for entry in entries
        if (match := _NAME.fullmatch(entry.name)) is not None
    ]


class HostVideoFiles:
    def __init__(self, workspace: Path) -> None:
        self._record = record_artifacts_dir(workspace)
        self._root = self._record / STORE_DIR_NAME

    @contextmanager
    def _writing(self) -> Iterator[None]:
        try:
            with hold_shared_file_lock(self._record / LOCK_NAME, timeout=LOCK_TIMEOUT_S):
                yield
        except Timeout as exc:
            raise VideoStoreUnavailableError("The camera video is busy. Try again.") from exc
        except OSError as exc:
            raise video_write_error(exc) from exc

    def _folder(self, session_id: str, take_index: int) -> Path:
        take = parse_video_index(take_index, name="take_index")
        return self._root / parse_session_id(session_id) / str(take)

    def takes(self) -> list[tuple[str, int]]:
        """The session and index of every take that has video here."""
        return sorted(
            (folder.parent.name, int(folder.name))
            for folder in self._root.glob("*/*")
            if folder.name.isdecimal()
        )

    def segments(self, session_id: str | None = None) -> list[HostVideoSegment]:
        return [
            segment
            for sid, take in self.takes()
            if session_id is None or sid == session_id
            for segment in _segments(self._folder(sid, take), sid, take)
        ]

    def _find(self, session_id: str, take_index: int, segment_index: int) -> HostVideoSegment:
        for segment in _segments(self._folder(session_id, take_index), session_id, take_index):
            if segment.segment_index == segment_index:
                return segment
        raise VideoUploadGoneError("This camera video is no longer being recorded.")

    def _need_room(self, folder: Path, added: int) -> None:
        if free_disk_bytes(folder) < added + DISK_RESERVE_BYTES:
            raise VideoDiskFullError(
                "There is not enough free disk space for camera video. Free some space."
            )

    def open(
        self, session_id: str, take_index: int, *, start_sec: float, rung_id: str, after: int
    ) -> HostVideoSegment:
        """Start a segment, numbered after *after* and after all that are here."""
        folder = self._folder(session_id, take_index)
        with self._writing():
            folder.mkdir(parents=True, exist_ok=True)
            self._need_room(folder, 0)
            held = [s.segment_index for s in _segments(folder, session_id, take_index)]
            index = parse_video_index(max([after, *held]) + 1, name="segment_index")
            made = HostVideoSegment(session_id, take_index, index, start_sec, rung_id, None, folder)
            made = replace(made, path=folder / made.name)
            made.path.touch(exist_ok=False)
            fsync_directory(folder)
        return made

    def append(
        self, session_id: str, take_index: int, segment_index: int, *, offset: int, data: bytes
    ) -> int:
        """Put *data* at *offset* and give the size. What is there already may come again."""
        with self._writing():
            found = self._find(session_id, take_index, segment_index)
            size = found.path.stat().st_size
            end = offset + len(data)
            if end <= size:
                return size
            if found.duration_sec is not None:
                raise VideoUploadGoneError("This camera video is finished.")
            if offset > size:
                raise VideoGapError(f"The camera video here is {size} bytes long, not {offset}.")
            if end > VIDEO_SEGMENT_MAX_BYTES:
                raise VideoSegmentTooLargeError("video segment too large")
            self._need_room(found.path.parent, end - size)
            sync = size // SYNC_BYTES != end // SYNC_BYTES
            grow_file(found.path, offset, data, sync=sync)
        return end

    def finish(
        self,
        session_id: str,
        take_index: int,
        segment_index: int,
        *,
        byte_length: int,
        duration_sec: float,
    ) -> HostVideoSegment:
        """Close a segment that is *byte_length* long; doing it again changes nothing."""
        with self._writing():
            found = self._find(session_id, take_index, segment_index)
            if found.duration_sec is not None:
                return found
            size = found.path.stat().st_size
            if size != byte_length:
                raise VideoGapError(f"The camera video here is {size} bytes long.")
            grow_file(found.path, size, b"", sync=True)
            done = replace(found, duration_sec=duration_sec)
            done = replace(done, path=found.path.with_name(done.name))
            retry_windows_sharing(lambda: os.rename(found.path, done.path))
            fsync_directory(done.path.parent)
        return done

    def remove(self, segment: HostVideoSegment) -> None:
        with self._writing():
            segment.path.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                segment.path.parent.rmdir()
                segment.path.parent.parent.rmdir()

    def remove_take(self, session_id: str, take_index: int) -> None:
        with self._writing():
            shutil.rmtree(self._folder(session_id, take_index), ignore_errors=True)


__all__ = ["HostVideoFiles", "HostVideoSegment"]

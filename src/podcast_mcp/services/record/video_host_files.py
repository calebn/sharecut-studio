"""The host's own camera video while it is recorded, straight in the project (#6042).

The host's page and this server run on one computer, so the page appends each fragment here as it
is recorded and keeps none of it:

    artifacts/record/video_host/{session}/{take}/
        0024_312.04_1080p30.mp4          still growing, or broken off
        0024_312.04_1080p30_closed.mp4   nothing is added to it any more
        0024_rest_3912.5_1080p30.mp4     cut off segment 24, not numbered yet

A name says all that the file itself doesn't, so a crash or a restart leaves nothing to mend.
Once no take runs, the landing worker moves the segments on (``video_host_collect.py``).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from itertools import count
from pathlib import Path
from typing import IO

from filelock import Timeout

from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.media import DISK_RESERVE_BYTES, free_disk_bytes
from podcast_mcp.services.record.upload import parse_session_id
from podcast_mcp.services.record.video_host_fragments import Fragment, whole_fragments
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
from podcast_mcp.util.atomic_file import (
    atomic_write,
    fsync_directory,
    grow_file,
    retry_windows_sharing,
)
from podcast_mcp.util.file_locks import hold_shared_file_lock

log = logging.getLogger(__name__)

STORE_DIR_NAME = "video_host"
LOCK_NAME = "video-host.lock"
LOCK_TIMEOUT_S = 10.0
#: The file is synced each time it grows past another of these: about every 13 s at 1080p.
SYNC_BYTES = 16 * 1024**2
#: Numbers from one opened segment to the next, so that what is cut off one lands before the next.
NUMBER_STEP = 8
_NAME = re.compile(
    r"(?P<segment>\d{4})_(?P<start>[0-9.e-]+)_(?P<rung>[A-Za-z0-9]+)"
    r"(?P<closed>_closed)?\.mp4"
)
_COPY_BYTES = 4 * 1024**2


@dataclass(frozen=True)
class HostVideoSegment:
    session_id: str
    take_index: int
    segment_index: int
    start_session_sec: float
    rung_id: str
    #: Nothing is added to it any more.
    closed: bool
    path: Path

    @property
    def name(self) -> str:
        end = "_closed" if self.closed else ""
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
            match["closed"] is not None,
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
        """The session and index of every take that has a segment here."""
        return sorted(
            {
                (path.parent.parent.name, int(path.parent.name))
                for path in self._root.glob("*/*/*.mp4")
                if path.parent.name.isdecimal() and _NAME.fullmatch(path.name)
            }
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

    def _need_room(self, added: int) -> None:
        if free_disk_bytes(self._record) < added + DISK_RESERVE_BYTES:
            raise VideoDiskFullError(
                "There is not enough free disk space for camera video. Free some space."
            )

    def _held(self, session_id: str, take_index: int) -> set[int]:
        folder = self._folder(session_id, take_index)
        return {s.segment_index for s in _segments(folder, session_id, take_index)}

    def open(
        self,
        session_id: str,
        take_index: int,
        *,
        start_sec: float,
        rung_id: str,
        taken: Collection[int],
    ) -> HostVideoSegment:
        """Start a segment, numbered after all that are here and all in *taken*."""
        folder = self._folder(session_id, take_index)
        with self._writing():
            self._need_room(0)
            last = max([*taken, *self._held(session_id, take_index)], default=-NUMBER_STEP)
            number = (last // NUMBER_STEP + 1) * NUMBER_STEP
            index = parse_video_index(number, name="segment_index")
            made = HostVideoSegment(
                session_id, take_index, index, start_sec, rung_id, False, folder
            )
            made = replace(made, path=folder / made.name)
            folder.mkdir(parents=True, exist_ok=True)
            try:
                made.path.touch(exist_ok=False)
            except OSError:
                self._remove(made.path)
                raise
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
            if found.closed:
                raise VideoUploadGoneError("This camera video is closed.")
            if offset > size:
                raise VideoGapError(f"The camera video here is {size} bytes long, not {offset}.")
            if end > VIDEO_SEGMENT_MAX_BYTES:
                raise VideoSegmentTooLargeError("video segment too large")
            self._need_room(end - size)
            sync = size // SYNC_BYTES != end // SYNC_BYTES
            grow_file(found.path, offset, data, sync=sync)
        return end

    def finish(
        self, session_id: str, take_index: int, segment_index: int, *, byte_length: int
    ) -> None:
        """Close a segment at *byte_length*; doing it again changes nothing.

        It can hold more: the page takes back what it sent before it heard of a pause or Stop.
        """
        with self._writing():
            found = self._find(session_id, take_index, segment_index)
            if found.closed:
                return
            size = found.path.stat().st_size
            if size < byte_length:
                raise VideoGapError(f"The camera video here is {size} bytes long.")
            if byte_length == 0:
                self._remove(found.path)
                return
            os.truncate(found.path, byte_length)
            self._close(found, byte_length)

    def _close(self, segment: HostVideoSegment, size: int) -> HostVideoSegment:
        grow_file(segment.path, size, b"", sync=True)
        done = replace(segment, closed=True)
        done = replace(done, path=segment.path.with_name(done.name))
        retry_windows_sharing(lambda: os.rename(segment.path, done.path))
        fsync_directory(done.path.parent)
        return done

    def close_broken_off(
        self, segment: HostVideoSegment, is_quiet: Callable[[Path], bool]
    ) -> HostVideoSegment | None:
        """Close what the page left open after its last whole fragment.

        None while the page may still add to it, and when it held no whole fragment and is gone.
        All of it happens under the lock, so an append comes before it or finds it closed.
        """
        with self._writing():
            found = self._find(segment.session_id, segment.take_index, segment.segment_index)
            if found.closed:
                return found
            if not is_quiet(found.path):
                return None
            fragments = whole_fragments(found.path)
            if not fragments:
                log.info("host video segment without a whole fragment removed")
                self._remove(found.path)
                return None
            os.truncate(found.path, fragments[-1].end)
            return self._close(found, fragments[-1].end)

    def cut(self, segment: HostVideoSegment, header: int, rest: Fragment, start_sec: float) -> None:
        """Take *rest* and all after it out of a closed segment, into a file of its own.

        That file starts with the *header* bytes that every segment starts with. It is whole
        before the segment gets shorter; ``number_rest`` gives it its number.
        """
        kept = f"{segment.segment_index:04d}_rest_{start_sec!r}_{segment.rung_id}.mp4"
        with self._writing():
            self._need_room(segment.path.stat().st_size - rest.offset)

        def write(target: IO[bytes]) -> None:
            with segment.path.open("rb") as source:
                target.write(source.read(header))
                source.seek(rest.offset)
                shutil.copyfileobj(source, target, _COPY_BYTES)

        try:
            atomic_write(segment.path.with_name(kept), write)
            os.truncate(segment.path, rest.offset)
            grow_file(segment.path, rest.offset, b"", sync=True)
        except OSError as exc:
            raise video_write_error(exc) from exc

    def number_rest(self, segment: HostVideoSegment, taken: Collection[int]) -> None:
        """Make what was cut off *segment* a closed segment, with the next free number after it."""
        folder = segment.path.parent
        with self._writing():
            for path in sorted(folder.glob(f"{segment.segment_index:04d}_rest_*.mp4")):
                used = {*taken, *self._held(segment.session_id, segment.take_index)}
                index = next(n for n in count(segment.segment_index + 1) if n not in used)
                start = float(path.name.split("_")[2])
                made = replace(segment, segment_index=index, start_session_sec=start)
                retry_windows_sharing(partial(os.rename, path, folder / made.name))
                fsync_directory(folder)

    def _remove(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        folder = path.parent
        if not any(_NAME.fullmatch(entry.name) for entry in folder.iterdir()):
            shutil.rmtree(folder, ignore_errors=True)
            with contextlib.suppress(OSError):
                folder.parent.rmdir()

    def remove(self, segment: HostVideoSegment) -> None:
        with self._writing():
            self._remove(segment.path)

    def remove_take(self, session_id: str, take_index: int) -> None:
        with self._writing():
            shutil.rmtree(self._folder(session_id, take_index), ignore_errors=True)


__all__ = ["HostVideoFiles", "HostVideoSegment"]

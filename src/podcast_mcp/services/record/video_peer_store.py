"""The host's own store for guest video that comes straight from the guest's page (#6041).

It looks like the bucket to the upload services and the landing worker (``PartStore``), over a
folder of the project next to the keeper staging. Each segment has a folder of its own, named by
a hash of its object key, which keeps the paths short enough for Windows:

    artifacts/record/video_peer_uploads/{hash}/
        upload-{id}/00001.part ...    parts still coming in
        object-{id}/00001.part ...    a completed upload, read across its parts
        trash-{id}/                   on its way out

Completing, aborting and deleting each start with one rename of a folder, so a crash or
another process never sees half of one. A part arrives through ``video_peer_part.py``.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import shutil
from collections.abc import Callable, Collection
from pathlib import Path

from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.services.record.video_part_ticket import mint_part_ticket
from podcast_mcp.services.record.video_segment_store import VideoSegmentKey
from podcast_mcp.services.record.video_upload_multipart import make_parents
from podcast_mcp.util.atomic_file import fsync_directory, retry_windows_sharing
from podcast_mcp.util.object_store import (
    MultipartPart,
    MultipartPartSizeError,
    MultipartUploadGoneError,
    MultipartUploadRef,
    ObjectChangedError,
    ObjectHead,
    ObjectRange,
    PartChecksumMode,
    RangeReadError,
    validated_parts,
)

STORE_DIR_NAME = "video_peer_uploads"
_KEY = re.compile(
    r"peer-uploads/(?P<sid>[A-Za-z0-9._-]+)/video/(?P<pid>p_[A-Za-z0-9]+)"
    r"/(?P<take>\d+)/(?P<segment>\d+)-(?P<sha>[0-9a-f]{16}|open)\.mp4"
)
_PART = re.compile(r"(\d{5})\.part")
_UPLOAD, _OBJECT, _TRASH = "upload-", "object-", "trash-"


def _key_match(object_key: str) -> re.Match[str]:
    match = _KEY.fullmatch(object_key)
    if match is None:
        raise RecordUploadError("invalid video segment object key")
    return match


def peer_segment_key(object_key: str) -> VideoSegmentKey:
    """The ledger slot an object key of this store belongs to."""
    match = _key_match(object_key)
    return VideoSegmentKey(match["sid"], int(match["take"]), match["pid"], int(match["segment"]))


def _folder_name(object_key: str) -> str:
    _key_match(object_key)
    return hashlib.sha256(object_key.encode()).hexdigest()[:20]


def _parts(folder: Path) -> list[MultipartPart]:
    found = []
    for path in sorted(folder.iterdir()):
        match = _PART.fullmatch(path.name)
        if match is not None:
            found.append(MultipartPart(int(match[1]), path.stat().st_size, ""))
    return found


#: The piece a range is read in.
_PIECE = 1024**2


class PeerVideoStore:
    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace
        self._root = record_artifacts_dir(workspace) / STORE_DIR_NAME

    def _folder(self, object_key: str) -> Path:
        return self._root / _folder_name(object_key)

    def _children(self, object_key: str, prefix: str) -> list[Path]:
        try:
            entries = sorted(self._folder(object_key).iterdir())
        except FileNotFoundError:
            return []
        return [entry for entry in entries if entry.name.startswith(prefix)]

    def probe_part_checksum_mode(self) -> PartChecksumMode:
        return "sha256"

    def create_multipart(
        self,
        object_key: str,
        *,
        content_type: str = "",
        checksum: PartChecksumMode = "sha256",
    ) -> str:
        upload_id = secrets.token_hex(8)
        make_parents(self._folder(object_key) / f"{_UPLOAD}{upload_id}")
        return upload_id

    def list_multipart_uploads(self, prefix: str) -> list[MultipartUploadRef]:
        """The open uploads of one object: *prefix* is its whole key."""
        return [
            MultipartUploadRef(prefix, entry.name.removeprefix(_UPLOAD))
            for entry in self._children(prefix, _UPLOAD)
        ]

    def presign_upload_part(
        self,
        object_key: str,
        upload_id: str,
        part_number: int,
        *,
        expires_in: int,
        content_length: int,
        checksum_sha256_b64: str | None = None,
        content_md5_b64: str | None = None,
    ) -> str:
        """A ticket for the part, where a bucket gives a URL."""
        if checksum_sha256_b64 is None:
            raise RecordUploadError("a part here is checked by its sha256")
        return mint_part_ticket(
            self._workspace,
            object_key=object_key,
            upload_id=upload_id,
            part_number=part_number,
            digest_b64=checksum_sha256_b64,
            byte_length=content_length,
            expires_in=expires_in,
        )

    def part_path(self, object_key: str, upload_id: str, part_number: int) -> Path:
        return self._folder(object_key) / f"{_UPLOAD}{upload_id}" / f"{part_number:05d}.part"

    def list_parts(self, object_key: str, upload_id: str) -> list[MultipartPart]:
        try:
            return _parts(self._folder(object_key) / f"{_UPLOAD}{upload_id}")
        except FileNotFoundError as exc:
            raise MultipartUploadGoneError(object_key) from exc

    def complete(
        self,
        object_key: str,
        upload_id: str,
        parts: list[MultipartPart],
        *,
        expected_size: int | None = None,
    ) -> str:
        validated_parts(parts, expected_size)
        folder = self._folder(object_key)
        upload_dir = folder / f"{_UPLOAD}{upload_id}"
        try:
            entries = list(upload_dir.iterdir())
        except FileNotFoundError as exc:
            raise MultipartUploadGoneError(object_key) from exc
        keep_numbers = {part.part_number for part in parts}
        for entry in entries:
            match = _PART.fullmatch(entry.name)
            if match is not None and int(match[1]) not in keep_numbers:
                with contextlib.suppress(FileNotFoundError):
                    entry.unlink()
        done = folder / f"{_OBJECT}{upload_id}"
        for older in self._children(object_key, _OBJECT):
            if older != done:
                self._take_away(older)
        try:
            retry_windows_sharing(lambda: os.rename(upload_dir, done))
        except FileNotFoundError as exc:
            raise MultipartUploadGoneError(object_key) from exc
        fsync_directory(folder)
        head = self.head_object(object_key)
        if expected_size is not None and (head is None or head.size != expected_size):
            raise MultipartPartSizeError("completed object size differs from the declared size")
        return upload_id

    def head_object(self, object_key: str) -> ObjectHead | None:
        for entry in self._children(object_key, _OBJECT):
            with contextlib.suppress(FileNotFoundError):
                size = sum(part.size for part in _parts(entry))
                return ObjectHead(size, entry.name.removeprefix(_OBJECT))
        return None

    def get_range(
        self,
        object_key: str,
        start: int,
        end: int,
        *,
        if_match: str,
        into: memoryview,
        on_read: Callable[[int], None] | None = None,
    ) -> ObjectRange:
        want = end - start + 1
        if start < 0 or want <= 0 or want > len(into):
            raise RecordUploadError("range does not fit the buffer")
        head = self.head_object(object_key)
        if head is None:
            raise FileNotFoundError(f"object not found: {object_key}")
        if head.etag != if_match:
            raise ObjectChangedError(object_key)
        folder = self._folder(object_key) / f"{_OBJECT}{head.etag}"
        got = 0
        part_start = 0
        try:
            for part in _parts(folder):
                position = start + got - part_start
                if got < want and position < part.size:
                    with (folder / f"{part.part_number:05d}.part").open("rb") as handle:
                        handle.seek(position)
                        # A part's share of the range, in pieces so that it can be paced.
                        stop = min(want, got + part.size - position)
                        while got < stop:
                            read = handle.readinto(into[got : min(stop, got + _PIECE)])
                            if not read:
                                break
                            got += read
                            if on_read is not None:
                                on_read(read)
                part_start += part.size
        except OSError as exc:
            raise RangeReadError(type(exc).__name__) from exc
        if got != want:
            raise RangeReadError(f"short read: {got} of {want} bytes")
        return ObjectRange(got, head.etag, head.size)

    def abort(self, object_key: str, upload_id: str) -> None:
        self._remove(object_key, [self._folder(object_key) / f"{_UPLOAD}{upload_id}"])

    def delete_object(self, object_key: str) -> None:
        self._remove(object_key, self._children(object_key, _OBJECT))

    def _remove(self, object_key: str, entries: list[Path]) -> None:
        for entry in [*entries, *self._children(object_key, _TRASH)]:
            self._take_away(entry)
        with contextlib.suppress(OSError):
            self._folder(object_key).rmdir()

    def _take_away(self, entry: Path) -> None:
        trash = entry.with_name(f"{_TRASH}{secrets.token_hex(8)}")
        with contextlib.suppress(FileNotFoundError):
            retry_windows_sharing(lambda: os.rename(entry, trash))
            shutil.rmtree(trash)

    def sweep(self, held_keys: Callable[[], Collection[str]]) -> None:
        """Remove what no ledger row holds any more, left by a crash or a failed delete.

        The folders are listed before *held_keys* is asked: a row is written before its folder
        is made, so a new upload is never taken for a leftover.
        """
        try:
            folders = list(self._root.iterdir())
        except OSError:
            return
        held = {_folder_name(key) for key in held_keys()}
        for folder in folders:
            if folder.name not in held:
                shutil.rmtree(folder, ignore_errors=True)


__all__ = ["STORE_DIR_NAME", "PeerVideoStore", "peer_segment_key"]

"""Multipart video upload presign, streamed complete-and-land, and abort services (#6446)."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import logging
import os
import shutil
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.media import (
    DISK_RESERVE_BYTES,
    DownloadBusy,
    DownloadObjectRejected,
    DownloadResult,
    ExpectedObject,
    download_object_to_file,
    partial_files,
)
from podcast_mcp.services.record.upload import (
    RecordUploadError,
    parse_participant_id,
    parse_session_id,
)
from podcast_mcp.services.record.upload_direct import (
    verify_video_segment_key,
    video_segment_relpath,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_PART_BYTES,
    VIDEO_PRESIGN_TTL_S,
    VIDEO_SEGMENT_MAX_BYTES,
    VideoObjectRejectedError,
    VideoPartsMissingError,
    VideoSegmentConflictError,
    VideoUploadGoneError,
    check_video_declared,
    parse_video_index,
    video_part_count,
)
from podcast_mcp.util.atomic_file import retry_windows_sharing, sync_to_disk
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.object_store import (
    MultipartIncompleteError,
    MultipartPart,
    MultipartPartSizeError,
    MultipartUploadGoneError,
    PartChecksumMode,
    PartStore,
    StoredObjects,
)
from podcast_mcp.util.write_failure import is_disk_full

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoMultipartSegmentTarget:
    """Identity and declared size for one multipart-uploaded video segment."""

    session_id: str
    participant_id: str
    take_index: int
    segment_index: int
    sha256: str | None
    declared_bytes: int


@dataclass(frozen=True)
class StagedVideoSegment:
    relpath: str
    sha256: str
    size: int
    reused: bool
    #: Of the file as it was when it was read back and matched.
    stamp: FileStamp


class VideoReadBackError(Exception):
    """The file just written does not read back as what was received."""


class VideoUploadReadiness(StrEnum):
    READY = "ready"
    MISSING = "missing"
    GONE = "gone"


STAGING_DIR_NAME = "video_direct_staging"
MISMATCH_SUFFIX = ".mismatch"


@dataclass(frozen=True)
class PresignedVideoPart:
    """Presigned single-part PUT descriptor returned by ``presign_video_multipart_parts``."""

    part_number: int
    url: str
    content_length: int
    checksum: PartChecksumMode


@dataclass(frozen=True)
class PresignedVideoPartsResult:
    """Presigned part URLs plus existing uploaded parts for crash-safe resume."""

    object_key: str
    upload_id: str
    expires_in: int
    checksum: PartChecksumMode
    presigned_parts: tuple[PresignedVideoPart, ...]
    uploaded_parts: tuple[MultipartPart, ...]


def _verify_target_and_key(
    target: VideoMultipartSegmentTarget,
    object_key: str,
    *,
    require_sha: bool = False,
) -> tuple[str, str, int, int, str, int]:
    sid = parse_session_id(target.session_id)
    pid = parse_participant_id(target.participant_id)
    take_idx = parse_video_index(target.take_index, name="take_index")
    seg_idx = parse_video_index(target.segment_index, name="segment_index")
    declared = check_video_declared(target.declared_bytes)
    if target.sha256 is None:
        digest = ""
    elif isinstance(target.sha256, str):
        digest = target.sha256.strip().lower()
    else:
        raise RecordUploadError("invalid sha256")
    if require_sha and not digest:
        raise RecordUploadError("invalid sha256")
    if not verify_video_segment_key(
        object_key,
        session_id=sid,
        participant_id=pid,
        take_index=take_idx,
        segment_index=seg_idx,
        sha256=digest,
        allow_open=True,
    ):
        raise RecordUploadError("invalid video segment object key")
    return sid, pid, take_idx, seg_idx, digest, declared


def _clean_upload_id(upload_id: str) -> str:
    if not isinstance(upload_id, str) or not upload_id.strip():
        raise RecordUploadError("invalid upload_id")
    return upload_id.strip()


def _validated_part_numbers(part_numbers: Sequence[int], *, total_parts: int) -> list[int]:
    if not isinstance(part_numbers, Sequence) or isinstance(part_numbers, str | bytes):
        raise RecordUploadError("part_numbers must be a sequence")
    seen: set[int] = set()
    ordered: list[int] = []
    for raw in part_numbers:
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise RecordUploadError("part_number must be an integer")
        if raw < 1 or raw > total_parts:
            raise RecordUploadError(f"part_number {raw} outside 1..{total_parts}")
        if raw in seen:
            raise RecordUploadError(f"duplicate part_number {raw}")
        seen.add(raw)
        ordered.append(raw)
    if not ordered:
        raise RecordUploadError("part_numbers must not be empty")
    return ordered


def _part_content_length(part_number: int, *, declared_bytes: int, total_parts: int) -> int:
    if part_number < total_parts:
        return VIDEO_PART_BYTES
    remainder = declared_bytes - (total_parts - 1) * VIDEO_PART_BYTES
    if not 0 < remainder <= VIDEO_PART_BYTES:
        raise RecordUploadError("invalid final part byte length")
    return remainder


def matching_uploaded_parts(
    parts: Sequence[MultipartPart], *, declared_bytes: int, total_parts: int
) -> tuple[MultipartPart, ...]:
    """Parts whose number fits ``1..total_parts`` and whose size matches the current layout."""
    return tuple(
        part
        for part in parts
        if 1 <= part.part_number <= total_parts
        and part.size
        == _part_content_length(
            part.part_number, declared_bytes=declared_bytes, total_parts=total_parts
        )
    )


def _sha256_file(path: Path, on_read: Callable[[int], None] | None = None) -> str:
    with path.open("rb") as handle:
        if on_read is None:
            return hashlib.file_digest(handle, "sha256").hexdigest().lower()
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024**2), b""):
            digest.update(chunk)
            on_read(len(chunk))
        return digest.hexdigest().lower()


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def video_staging_path(
    root: Path,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str,
) -> Path:
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    take = parse_video_index(take_index, name="take_index")
    seg = parse_video_index(segment_index, name="segment_index")
    digest = sha256.strip().lower()[:16]
    name = f"{sid}-{pid}-t{take}-s{seg}-{digest}.stage"
    return record_artifacts_dir(root) / STAGING_DIR_NAME / name


def make_parents(directory: Path) -> None:
    """Create the folder and what is missing above it, so that a power loss keeps them."""
    missing: list[Path] = []
    cursor = directory
    while not cursor.exists() and cursor != cursor.parent:
        missing.append(cursor)
        cursor = cursor.parent
    directory.mkdir(parents=True, exist_ok=True)
    for created in reversed(missing):
        _fsync_dir(created)
        _fsync_dir(created.parent)


def _cleanup_staging_files(staged_dest: Path) -> None:
    """Remove the staging copy and any partial download of it."""
    for candidate in (staged_dest, *partial_files(staged_dest)):
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


def presign_video_multipart_parts(
    client: PartStore,
    *,
    target: VideoMultipartSegmentTarget,
    object_key: str,
    upload_id: str,
    part_numbers: Sequence[int],
    part_digests_b64: Mapping[int, str] | None = None,
    checksum: PartChecksumMode | None = None,
    expires_in: int = VIDEO_PRESIGN_TTL_S,
    skip_uploaded: bool = True,
) -> PresignedVideoPartsResult:
    """Validate ownership/bounds and presign un-uploaded video multipart parts."""
    _sid, _pid, _take_idx, _seg_idx, _sha, declared = _verify_target_and_key(target, object_key)
    clean_upload_id = _clean_upload_id(upload_id)
    if isinstance(expires_in, bool) or not isinstance(expires_in, int) or expires_in <= 0:
        raise RecordUploadError("expires_in must be a positive integer")
    total_parts = video_part_count(declared)
    requested = _validated_part_numbers(part_numbers, total_parts=total_parts)
    mode = client.probe_part_checksum_mode() if checksum is None else checksum
    if mode not in ("sha256", "md5"):
        raise RecordUploadError(f"unsupported part checksum mode {mode!r}")

    try:
        raw_uploaded = client.list_parts(object_key, clean_upload_id)
    except MultipartUploadGoneError as exc:
        raise VideoUploadGoneError("the upload is gone") from exc
    uploaded_parts = matching_uploaded_parts(
        raw_uploaded, declared_bytes=declared, total_parts=total_parts
    )
    uploaded_numbers = {part.part_number for part in uploaded_parts}
    digests = part_digests_b64 or {}

    presigned: list[PresignedVideoPart] = []
    for part_number in requested:
        if skip_uploaded and part_number in uploaded_numbers:
            continue
        raw_digest = digests.get(part_number)
        if not isinstance(raw_digest, str) or not raw_digest.strip():
            raise RecordUploadError(f"missing {mode} checksum for part {part_number}")
        digest_b64 = raw_digest.strip()
        content_length = _part_content_length(
            part_number, declared_bytes=declared, total_parts=total_parts
        )
        if mode == "sha256":
            url = client.presign_upload_part(
                object_key,
                clean_upload_id,
                part_number,
                expires_in=expires_in,
                content_length=content_length,
                checksum_sha256_b64=digest_b64,
            )
        else:
            url = client.presign_upload_part(
                object_key,
                clean_upload_id,
                part_number,
                expires_in=expires_in,
                content_length=content_length,
                content_md5_b64=digest_b64,
            )
        presigned.append(
            PresignedVideoPart(
                part_number=part_number,
                url=url,
                content_length=content_length,
                checksum=mode,
            )
        )
    return PresignedVideoPartsResult(
        object_key=object_key,
        upload_id=clean_upload_id,
        expires_in=expires_in,
        checksum=mode,
        presigned_parts=tuple(presigned),
        uploaded_parts=uploaded_parts,
    )


def install_staged(staged_path: Path, final_path: Path, expected_sha256: str) -> bool:
    make_parents(final_path.parent)
    try:
        os.link(staged_path, final_path)
    except FileExistsError:
        return _settle_existing(staged_path, final_path, expected_sha256)
    except OSError as exc:
        if is_disk_full(exc):
            raise
        return _install_by_claim(staged_path, final_path, expected_sha256)
    _fsync_dir(final_path.parent)
    return True


def _install_by_claim(staged_path: Path, final_path: Path, expected_sha256: str) -> bool:
    try:
        os.close(os.open(final_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return _settle_existing(staged_path, final_path, expected_sha256)
    try:
        retry_windows_sharing(lambda: os.replace(staged_path, final_path))
    except BaseException:
        with contextlib.suppress(OSError):
            final_path.unlink()
        raise
    _fsync_dir(final_path.parent)
    return True


def _settle_existing(staged_path: Path, final_path: Path, expected_sha256: str) -> bool:
    if final_path.stat().st_size == 0:
        retry_windows_sharing(lambda: os.replace(staged_path, final_path))
        _fsync_dir(final_path.parent)
        return True
    _require_same_bytes(final_path, expected_sha256)
    return False


def _require_same_bytes(final_path: Path, expected_sha256: str) -> None:
    if not hmac.compare_digest(_sha256_file(final_path), expected_sha256):
        raise VideoSegmentConflictError("a staged video segment with other bytes already exists")


def _read_back(
    final_path: Path, expected_sha256: str, on_read: Callable[[int], None] | None
) -> FileStamp | None:
    """Sync the file, then hash it from disk. Its stamp from before that read, if it matched."""
    sync_to_disk(final_path)
    stamp = file_stamp(final_path)
    matches = hmac.compare_digest(_sha256_file(final_path, on_read), expected_sha256)
    return stamp if matches else None


def _delete_object(client: StoredObjects, object_key: str) -> None:
    try:
        client.delete_object(object_key)
    except Exception as exc:
        log.warning("staged object not deleted: %s", type(exc).__name__)


def stage_video_segment(
    root: Path,
    client: StoredObjects,
    *,
    target: VideoMultipartSegmentTarget,
    object_key: str,
    on_staged: Callable[[StagedVideoSegment], None],
    cancel: Callable[[], bool] | None = None,
    reserve_bytes: int = DISK_RESERVE_BYTES,
    range_bytes: int | None = None,
    window: int | None = None,
    on_hash: Callable[[int], None] | None = None,
) -> StagedVideoSegment:
    sid, pid, take_idx, seg_idx, sha_lower, declared = _verify_target_and_key(
        target, object_key, require_sha=True
    )
    seg_rel = video_segment_relpath(sid, pid, take_idx, seg_idx, sha_lower)
    final_path = root / seg_rel
    # ``on_staged`` must raise when the ledger did not take the row: the file and the object
    # are then kept, and a retry stages the file again without a second download.
    if final_path.is_file() and final_path.stat().st_size > 0:
        stamp = _read_back(final_path, sha_lower, on_hash)
        if stamp is None:
            raise VideoSegmentConflictError(
                "a staged video segment with other bytes already exists"
            )
        staged = StagedVideoSegment(seg_rel, sha_lower, stamp.size, True, stamp)
        on_staged(staged)
        _delete_object(client, object_key)
        return staged
    staging_dest = video_staging_path(
        root,
        session_id=sid,
        participant_id=pid,
        take_index=take_idx,
        segment_index=seg_idx,
        sha256=sha_lower,
    )
    staged_out: list[StagedVideoSegment] = []

    def ack(result: DownloadResult) -> None:
        installed = install_staged(result.path, final_path, result.sha256)
        stamp = _read_back(final_path, result.sha256, on_hash)
        if stamp is None:
            # Not held yet, and the store still has it: drop this copy and fetch it again.
            if installed:
                final_path.unlink()
            raise VideoReadBackError("the saved video does not read back")
        staged = StagedVideoSegment(seg_rel, result.sha256, result.size, False, stamp)
        staged_out.append(staged)
        on_staged(staged)

    try:
        download_object_to_file(
            client,
            object_key,
            staging_dest,
            expected=ExpectedObject(declared, sha_lower, VIDEO_SEGMENT_MAX_BYTES),
            ack=ack,
            cancel=cancel,
            resume=True,
            reserve_bytes=reserve_bytes,
            range_bytes=range_bytes,
            window=window,
            on_hash=on_hash,
        )
    except DownloadBusy:
        raise
    except DownloadObjectRejected:
        _cleanup_staging_files(staging_dest)
        raise
    except BaseException:
        # The download keeps or drops its own partial.
        with contextlib.suppress(OSError):
            staging_dest.unlink(missing_ok=True)
        raise
    _cleanup_staging_files(staging_dest)
    return staged_out[0]


def purge_video_segment_files(
    root: Path,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str,
    keep_final: bool = False,
    keep_mismatch: bool = False,
) -> None:
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    take = parse_video_index(take_index, name="take_index")
    seg = parse_video_index(segment_index, name="segment_index")
    digest = sha256.strip().lower()
    final_path = root / video_segment_relpath(sid, pid, take, seg, digest)
    staging = video_staging_path(
        root,
        session_id=sid,
        participant_id=pid,
        take_index=take,
        segment_index=seg,
        sha256=digest,
    )
    _cleanup_staging_files(staging)
    if not keep_mismatch:
        with contextlib.suppress(OSError):
            final_path.with_name(final_path.name + MISMATCH_SUFFIX).unlink(missing_ok=True)
    if not keep_final:
        with contextlib.suppress(OSError):
            final_path.unlink(missing_ok=True)


def sweep_video_staging(root: Path, *, resumable: Collection[Path] = ()) -> int:
    """Remove what a stopped run left, but not the partial downloads to *resumable* copies."""
    keep = {path.name for dest in resumable for path in partial_files(dest)[:2]}
    directory = record_artifacts_dir(root) / STAGING_DIR_NAME
    removed = 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.name in keep and entry.is_file() and not entry.is_symlink():
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def video_upload_ready(
    client: PartStore,
    *,
    target: VideoMultipartSegmentTarget,
    object_key: str,
    upload_id: str,
) -> VideoUploadReadiness:
    _sid, _pid, _take, _seg, _sha, declared = _verify_target_and_key(target, object_key)
    clean_upload_id = _clean_upload_id(upload_id)
    total_parts = video_part_count(declared)
    try:
        parts = client.list_parts(object_key, clean_upload_id)
    except MultipartUploadGoneError:
        head = client.head_object(object_key)
        if head is not None and head.size == declared:
            return VideoUploadReadiness.READY
        return VideoUploadReadiness.GONE
    stored = {
        part.part_number
        for part in matching_uploaded_parts(parts, declared_bytes=declared, total_parts=total_parts)
    }
    if stored.issuperset(range(1, total_parts + 1)):
        return VideoUploadReadiness.READY
    return VideoUploadReadiness.MISSING


def complete_video_multipart(
    client: PartStore,
    *,
    target: VideoMultipartSegmentTarget,
    object_key: str,
    upload_id: str,
    before_complete: Callable[[], None] | None = None,
) -> None:
    _sid, _pid, _take, _seg, _sha, declared = _verify_target_and_key(
        target, object_key, require_sha=True
    )
    clean_upload_id = _clean_upload_id(upload_id)
    total_parts = video_part_count(declared)

    try:
        parts = client.list_parts(object_key, clean_upload_id)
        ordered = sorted(
            (part for part in parts if 1 <= part.part_number <= total_parts),
            key=lambda part: part.part_number,
        )
        stored = {part.part_number for part in ordered}
        if not stored.issuperset(range(1, total_parts + 1)):
            raise VideoPartsMissingError("not every part of the segment is stored yet")
        if before_complete is not None:
            before_complete()
        client.complete(object_key, clean_upload_id, ordered, expected_size=declared)
    except MultipartIncompleteError as exc:
        raise VideoPartsMissingError("not every part of the segment is stored yet") from exc
    except MultipartPartSizeError as exc:
        raise VideoObjectRejectedError("the stored parts do not make the declared object") from exc
    except MultipartUploadGoneError as exc:
        head = client.head_object(object_key)
        if head is None:
            raise VideoUploadGoneError("the upload is gone and no object is stored") from exc
        if head.size != declared:
            raise VideoObjectRejectedError("the stored object has another size") from exc


def discard_rejected_upload(
    client: PartStore,
    *,
    target: VideoMultipartSegmentTarget,
    object_key: str,
    upload_id: str,
) -> None:
    abort_video_multipart(
        client,
        session_id=target.session_id,
        participant_id=target.participant_id,
        take_index=target.take_index,
        segment_index=target.segment_index,
        sha256=target.sha256,
        object_key=object_key,
        upload_id=upload_id,
    )
    client.delete_object(object_key)


def abort_video_multipart(
    client: PartStore,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str | None,
    object_key: str,
    upload_id: str,
) -> None:
    """Verify participant key ownership before aborting an open multipart video upload."""
    if not verify_video_segment_key(
        object_key,
        session_id=session_id,
        participant_id=participant_id,
        take_index=take_index,
        segment_index=segment_index,
        sha256=sha256,
        allow_open=True,
    ):
        raise RecordUploadError("invalid video segment object key")
    client.abort(object_key, _clean_upload_id(upload_id))


__all__ = [
    "PresignedVideoPart",
    "PresignedVideoPartsResult",
    "StagedVideoSegment",
    "VideoMultipartSegmentTarget",
    "VideoReadBackError",
    "VideoUploadReadiness",
    "abort_video_multipart",
    "complete_video_multipart",
    "discard_rejected_upload",
    "install_staged",
    "make_parents",
    "matching_uploaded_parts",
    "presign_video_multipart_parts",
    "purge_video_segment_files",
    "stage_video_segment",
    "sweep_video_staging",
    "video_staging_path",
    "video_upload_ready",
]

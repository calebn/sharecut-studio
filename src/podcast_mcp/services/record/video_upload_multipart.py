"""Multipart video upload presign, streamed complete-and-land, and abort services (#6446)."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    DownloadResult,
    LandVideoSegmentResult,
    VideoSegmentSpec,
    download_object_to_file,
    land_video_segment,
)
from podcast_mcp.services.record.upload import (
    RecordUploadError,
    parse_participant_id,
    parse_session_id,
    parse_upload_index,
)
from podcast_mcp.services.record.upload_direct import verify_video_segment_key
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_PART_BYTES,
    VIDEO_PRESIGN_TTL_S,
    VIDEO_SEGMENT_MAX_BYTES,
    check_video_declared,
    video_part_count,
)
from podcast_mcp.util.object_store import MultipartPart, ObjectStoreClient, PartChecksumMode


@dataclass(frozen=True)
class VideoMultipartSegmentTarget:
    """Identity and declared size for one multipart-uploaded video segment."""

    session_id: str
    participant_id: str
    take_index: int
    segment_index: int
    sha256: str
    declared_bytes: int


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
    target: VideoMultipartSegmentTarget, object_key: str
) -> tuple[str, str, int, int, str, int]:
    sid = parse_session_id(target.session_id)
    pid = parse_participant_id(target.participant_id)
    take_idx = _parse_non_bool_index(target.take_index, name="take_index")
    seg_idx = _parse_non_bool_index(target.segment_index, name="segment_index")
    declared = check_video_declared(target.declared_bytes)
    digest = target.sha256.strip().lower() if isinstance(target.sha256, str) else ""
    if not verify_video_segment_key(
        object_key,
        session_id=sid,
        participant_id=pid,
        take_index=take_idx,
        segment_index=seg_idx,
        sha256=digest,
    ):
        raise RecordUploadError("invalid video segment object key")
    return sid, pid, take_idx, seg_idx, digest, declared


def _parse_non_bool_index(value: int, *, name: str) -> int:
    if isinstance(value, bool):
        raise RecordUploadError(f"invalid {name}")
    return parse_upload_index(value, name=name)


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


def _sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest().lower()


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


def _cleanup_staging_files(staged_dest: Path) -> None:
    for candidate in (
        staged_dest,
        staged_dest.with_name(staged_dest.name + ".partial"),
        staged_dest.with_name(staged_dest.name + ".partial.lock"),
    ):
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


def _segment_suffix(object_key: str) -> str:
    suffix = Path(object_key).suffix.lower()
    if suffix in {".mp4", ".mov"}:
        return suffix
    return ".mp4"


def presign_video_multipart_parts(
    client: ObjectStoreClient,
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

    uploaded_parts = tuple(client.list_parts(object_key, clean_upload_id))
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


def _validate_and_align_segment(
    segment: VideoSegmentSpec,
    *,
    participant_id: str,
    segment_index: int,
    sha256: str,
    declared_bytes: int,
) -> VideoSegmentSpec:
    if not isinstance(segment, VideoSegmentSpec):
        raise RecordUploadError("segment must be a VideoSegmentSpec")
    if segment.participant_id.strip() != participant_id:
        raise RecordUploadError("segment participant_id does not match target")
    if segment.segment_index != segment_index:
        raise RecordUploadError("segment_index does not match target")
    if not isinstance(segment.sha256, str) or segment.sha256.strip().lower() != sha256:
        raise RecordUploadError("segment sha256 does not match target")
    if segment.expected_bytes is not None and segment.expected_bytes != declared_bytes:
        raise RecordUploadError("segment expected_bytes disagrees with declared_bytes")
    return replace(segment, expected_bytes=declared_bytes)


def _move_staged_to_final(staged_path: Path, final_path: Path, expected_sha256: str) -> bool:
    if final_path.is_file() and hmac.compare_digest(_sha256_file(final_path), expected_sha256):
        return False
    final_path.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staged_path, final_path)
    _fsync_dir(final_path.parent)
    return True


def complete_and_land_video_multipart(
    ws: ProjectWorkspace,
    client: ObjectStoreClient,
    *,
    target: VideoMultipartSegmentTarget,
    object_key: str,
    upload_id: str,
    parts: Sequence[MultipartPart],
    segment: VideoSegmentSpec,
    complete_upload: bool = True,
    expected_segment_count: int | None = None,
) -> LandVideoSegmentResult:
    """Complete a multipart video upload, stream-verify to disk, land, and delete staged copy."""
    sid, pid, take_idx, seg_idx, sha_lower, declared = _verify_target_and_key(target, object_key)
    aligned_segment = _validate_and_align_segment(
        segment,
        participant_id=pid,
        segment_index=seg_idx,
        sha256=sha_lower,
        declared_bytes=declared,
    )
    if complete_upload:
        clean_upload_id = _clean_upload_id(upload_id)
        if isinstance(parts, str | bytes) or not isinstance(parts, Sequence) or not parts:
            raise RecordUploadError("parts must be a non-empty sequence")
        if not all(isinstance(part, MultipartPart) for part in parts):
            raise RecordUploadError("parts must contain MultipartPart items")
        ordered_parts = sorted(parts, key=lambda part: part.part_number)
        client.complete(object_key, clean_upload_id, ordered_parts, expected_size=declared)

    seg_rel = f"media/video_segments/{sid}/{pid}/take-{take_idx}-seg-{seg_idx}{_segment_suffix(object_key)}"
    final_path = ws.path.parent / seg_rel
    staging_dest = (
        record_artifacts_dir(ws.project.workspace_dir)
        / "video_direct_staging"
        / f"{uuid.uuid4().hex}.stage"
    )
    landed_out: list[LandVideoSegmentResult] = []

    def ack(result: DownloadResult) -> None:
        moved_new = _move_staged_to_final(result.path, final_path, result.sha256)
        try:
            landed = land_video_segment(
                ws,
                segment=aligned_segment,
                segment_path=seg_rel,
                expected_segment_count=expected_segment_count,
            )
        except BaseException:
            if moved_new:
                with contextlib.suppress(OSError):
                    final_path.unlink(missing_ok=True)
            raise
        landed_out.append(landed)

    try:
        download_object_to_file(
            client,
            object_key,
            staging_dest,
            expected_size=declared,
            expected_sha256=sha_lower,
            max_bytes=VIDEO_SEGMENT_MAX_BYTES,
            ack=ack,
        )
    finally:
        _cleanup_staging_files(staging_dest)
    return landed_out[0]


def abort_video_multipart(
    client: ObjectStoreClient,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str,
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
    ):
        raise RecordUploadError("invalid video segment object key")
    client.abort(object_key, _clean_upload_id(upload_id))


__all__ = [
    "PresignedVideoPart",
    "PresignedVideoPartsResult",
    "VideoMultipartSegmentTarget",
    "abort_video_multipart",
    "complete_and_land_video_multipart",
    "presign_video_multipart_parts",
]

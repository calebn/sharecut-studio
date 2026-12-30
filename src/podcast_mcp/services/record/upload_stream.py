"""File-backed record keeper part ingest without loading whole parts into RAM."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.services.record.segment_index import parse_segment_index
from podcast_mcp.services.record.upload import (
    RECORD_UPLOAD_COPY_CHUNK,
    RECORD_UPLOAD_MAX_PARTS,
    RECORD_UPLOAD_PENDING_QUOTA,
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    UPLOAD_KIND_ROOM_TONE,
    RecordUploadError,
    RecordUploadService,
    parse_clipping_regions,
    parse_join_offset_ms,
    parse_participant_id,
    parse_session_id,
    parse_upload_index,
    parse_upload_kind,
    record_upload_max_part_bytes,
)
from podcast_mcp.services.record.upload_results import UploadPartAck
from podcast_mcp.services.record.upload_sweep import (
    pending_record_upload_bytes,
    sweep_stale_record_uploads,
)
from podcast_mcp.util.atomic_file import atomic_write, publish_completed_file
from podcast_mcp.util.workspace_admission import operation, project_ref


@dataclass(frozen=True)
class StreamedPartSpec:
    """Metadata needed to commit one already-downloaded upload part file."""

    session_id: str
    take_index: int
    participant_id: str
    segment_index: int
    part_seq: int
    digest: str
    file_sha256: str | None = None
    final: bool = False
    expected_parts: int | None = None
    join_offset_ms: int | None = None
    kind: str | None = None
    clipping: str | None = None
    clipping_truncated: bool = False
    input_device: str | None = None


@dataclass(frozen=True)
class _NormalizedPart:
    sid: str
    pid: str
    upload_kind: str
    take: int
    segment: int
    seq: int
    declared_parts: int | None
    offset: int | None
    clip_regions: list[list[int]] | None

    @property
    def key(self) -> tuple[str, int, str, int]:
        return self.sid, self.take, self.pid, self.segment


def _sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _normalize_part(spec: StreamedPartSpec, size: int) -> _NormalizedPart:
    sid = parse_session_id(spec.session_id)
    pid = parse_participant_id(spec.participant_id)
    upload_kind = parse_upload_kind(spec.kind)
    seq = parse_upload_index(spec.part_seq, name="part_seq")
    take = parse_upload_index(spec.take_index, name="take_index")
    segment = parse_segment_index(spec.segment_index)
    if upload_kind == UPLOAD_KIND_ROOM_TONE:
        take = ROOM_TONE_TAKE_INDEX
        segment = ROOM_TONE_SEGMENT_INDEX
        if spec.join_offset_ms is not None:
            raise RecordUploadError("join_offset_ms not allowed for room tone")
        if spec.clipping is not None or spec.clipping_truncated:
            raise RecordUploadError("clipping not allowed for room tone")
        declared_parts: int | None = None
    else:
        declared_parts = (
            parse_upload_index(spec.expected_parts, name="expected_parts")
            if spec.expected_parts is not None
            else None
        )
        if spec.final and declared_parts is None:
            declared_parts = seq + 1
        if declared_parts is not None and seq >= declared_parts:
            raise RecordUploadError("part_seq exceeds expected_parts")
    if spec.clipping is not None and not spec.final:
        raise RecordUploadError("clipping only on the final part")
    if spec.clipping_truncated and spec.clipping is None:
        raise RecordUploadError("clipping_truncated needs clipping")
    clip_regions = parse_clipping_regions(spec.clipping) if spec.clipping is not None else None
    offset = parse_join_offset_ms(spec.join_offset_ms) if spec.join_offset_ms is not None else None
    if seq >= RECORD_UPLOAD_MAX_PARTS:
        raise RecordUploadError("too many parts")
    if upload_kind == UPLOAD_KIND_ROOM_TONE and size > ROOM_TONE_MAX_PCM_BYTES:
        raise RecordUploadError("room tone too large")
    if size > record_upload_max_part_bytes():
        raise RecordUploadError("part too large")
    if spec.final and not spec.file_sha256:
        raise RecordUploadError("file_sha256 required")
    if not size and not spec.final:
        raise RecordUploadError("empty part")
    return _NormalizedPart(
        sid=sid,
        pid=pid,
        upload_kind=upload_kind,
        take=take,
        segment=segment,
        seq=seq,
        declared_parts=declared_parts,
        offset=offset,
        clip_regions=clip_regions,
    )


def _publish_file_part(
    uploader: RecordUploadService,
    norm: _NormalizedPart,
    spec: StreamedPartSpec,
    *,
    part_path: Path,
    size: int,
    consume_staged: bool,
) -> None:
    expected = spec.digest
    store = uploader._store
    dest = uploader._part_path(
        norm.sid, norm.take, norm.pid, norm.segment, norm.seq, kind=norm.upload_kind
    )
    known = store.part_sha256(
        session_id=norm.sid,
        take_index=norm.take,
        participant_id=norm.pid,
        segment_index=norm.segment,
        part_seq=norm.seq,
    )
    if norm.upload_kind == UPLOAD_KIND_ROOM_TONE:
        existing_file = store.file_row(
            session_id=norm.sid,
            take_index=norm.take,
            participant_id=norm.pid,
            segment_index=norm.segment,
        )
        different_part = known is not None and known != expected
        different_file = (
            existing_file is not None
            and spec.file_sha256
            and existing_file["file_sha256"] != spec.file_sha256
        )
        if different_part or different_file:
            uploader._clear_room_tone(norm.sid, norm.pid)
            known = None
        held = sum(
            int(row["byte_length"])
            for row in store.parts(
                session_id=norm.sid,
                take_index=norm.take,
                participant_id=norm.pid,
                segment_index=norm.segment,
            )
            if int(row["part_seq"]) != norm.seq
        )
        if held + size > ROOM_TONE_MAX_PCM_BYTES:
            raise RecordUploadError("room tone too large")

    if known is not None and dest.is_file():
        if consume_staged:
            part_path.unlink(missing_ok=True)
        return

    sweep_stale_record_uploads(uploader._root)
    if pending_record_upload_bytes(uploader._root) + size > RECORD_UPLOAD_PENDING_QUOTA:
        raise RecordUploadError("pending upload quota exceeded")

    def register_part(_temp: Path) -> None:
        store.put_part(
            session_id=norm.sid,
            take_index=norm.take,
            participant_id=norm.pid,
            segment_index=norm.segment,
            part_seq=norm.seq,
            digest=expected,
            byte_length=size,
        )

    dest.parent.mkdir(parents=True, exist_ok=True)
    if consume_staged:
        publish_completed_file(part_path, dest, prepare_temp=register_part)
        return
    with part_path.open("rb") as src:
        atomic_write(
            dest,
            lambda handle: shutil.copyfileobj(src, handle, RECORD_UPLOAD_COPY_CHUNK),
            creation_mode=0o666,
            prepare_temp=register_part,
        )


def ingest_part_from_file(
    uploader: RecordUploadService,
    spec: StreamedPartSpec,
    *,
    part_path: Path | None,
    byte_length: int | None = None,
    consume_staged: bool = False,
    digest_verified: bool = False,
) -> UploadPartAck:
    """Ingest a verified upload part from disk into *uploader* with constant RAM."""
    if part_path is None:
        size = 0 if byte_length is None else byte_length
    else:
        size = part_path.stat().st_size if byte_length is None else byte_length
    norm = _normalize_part(spec, size)
    if size > 0:
        if part_path is None:
            raise RecordUploadError("missing part file")
        if not digest_verified and spec.digest != _sha256_file(part_path):
            raise RecordUploadError("sha256 mismatch")

    store = uploader._store
    with (
        operation(project_ref(uploader._project)),
        uploader.ingest_lock(norm.sid, norm.upload_kind, norm.pid),
    ):
        uploader.refuse_discarded(norm.sid, norm.take)
        uploader.refuse_changed_part(norm.key, norm.seq, size and spec.digest, norm.upload_kind)
        if norm.declared_parts is not None:
            store.set_expected_parts(
                session_id=norm.sid,
                take_index=norm.take,
                participant_id=norm.pid,
                segment_index=norm.segment,
                expected_parts=norm.declared_parts,
            )
        if size > 0 and part_path is not None:
            _publish_file_part(
                uploader,
                norm,
                spec,
                part_path=part_path,
                size=size,
                consume_staged=consume_staged,
            )
        elif consume_staged and part_path is not None:
            part_path.unlink(missing_ok=True)
        if (
            spec.final
            and norm.declared_parts is not None
            and len(
                store.parts(
                    session_id=norm.sid,
                    take_index=norm.take,
                    participant_id=norm.pid,
                    segment_index=norm.segment,
                )
            )
            != norm.declared_parts
        ):
            raise RecordUploadError("expected_parts incomplete")
        if norm.offset is not None:
            store.set_join_offset(
                session_id=norm.sid,
                take_index=norm.take,
                participant_id=norm.pid,
                segment_index=norm.segment,
                join_offset_ms=norm.offset,
            )
        if norm.clip_regions is not None:
            store.set_clipping_regions(
                session_id=norm.sid,
                take_index=norm.take,
                participant_id=norm.pid,
                segment_index=norm.segment,
                regions=norm.clip_regions,
            )
            store.set_clipping_truncated(
                session_id=norm.sid,
                take_index=norm.take,
                participant_id=norm.pid,
                segment_index=norm.segment,
                truncated=spec.clipping_truncated,
            )
        newly_acked = rearmed = False
        if spec.final:
            newly_acked = uploader._assemble(
                session_id=norm.sid,
                take_index=norm.take,
                participant_id=norm.pid,
                segment_index=norm.segment,
                file_sha256=str(spec.file_sha256),
                kind=norm.upload_kind,
                input_device=spec.input_device
                if norm.upload_kind == UPLOAD_KIND_ROOM_TONE
                else None,
            )
            rearmed = not newly_acked and uploader._resend_room_tone(
                norm.sid, norm.pid, norm.upload_kind, spec.file_sha256
            )
        existing = store.file_row(
            session_id=norm.sid,
            take_index=norm.take,
            participant_id=norm.pid,
            segment_index=norm.segment,
        )
    return {
        "acked": True,
        "take_index": norm.take,
        "participant_id": norm.pid,
        "segment_index": norm.segment,
        "part_seq": norm.seq,
        "file_ack": bool(newly_acked or (existing and not existing["held"])),
        "landed": bool(existing and existing.get("landed")),
        "land_failed": bool(existing and existing.get("land_failed")),
        "newly_acked": newly_acked,
        "rearmed": rearmed,
        "kind": norm.upload_kind,
    }

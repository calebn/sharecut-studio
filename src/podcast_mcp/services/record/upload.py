"""Chunk ingest and assembly for record keepers, over the rows in ``upload_store``."""

from __future__ import annotations

import hashlib
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from podcast_mcp.models import EpisodeProject, record_artifacts_dir
from podcast_mcp.services.record.segment_index import parse_segment_index
from podcast_mcp.services.record.state import RecordSnapshot, RemovedCut
from podcast_mcp.services.record.upload_errors import RecordUploadError as RecordUploadError
from podcast_mcp.services.record.upload_land_state import UploadLandState
from podcast_mcp.services.record.upload_lock import ingest_lock
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_HELD_REASON as ROOM_TONE_HELD_REASON,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_KEPT_REASON as ROOM_TONE_KEPT_REASON,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_SEGMENT_INDEX as ROOM_TONE_SEGMENT_INDEX,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_TAKE_INDEX as ROOM_TONE_TAKE_INDEX,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_WAITING_REASONS as ROOM_TONE_WAITING_REASONS,
)
from podcast_mcp.services.record.upload_params import (
    CLIPPING_MAX_REGIONS as CLIPPING_MAX_REGIONS,
)
from podcast_mcp.services.record.upload_params import (
    CLIPPING_PARAM_MAX_CHARS as CLIPPING_PARAM_MAX_CHARS,
)
from podcast_mcp.services.record.upload_params import (
    JOIN_OFFSET_MAX_MS as JOIN_OFFSET_MAX_MS,
)
from podcast_mcp.services.record.upload_params import (
    KEEPER_SAMPLE_RATE,
    RECORD_UPLOAD_MAX_PARTS,
    ROOM_TONE_MAX_PCM_BYTES,
    UPLOAD_KIND_KEEPER,
    UPLOAD_KIND_ROOM_TONE,
    parse_clipping_regions,
    parse_join_offset_ms,
    parse_participant_id,
    parse_session_id,
    parse_upload_index,
    parse_upload_kind,
    sha256_hex,
)
from podcast_mcp.services.record.upload_params import (
    ROOM_TONE_MAX_DURATION_SEC as ROOM_TONE_MAX_DURATION_SEC,
)
from podcast_mcp.services.record.upload_params import (
    parse_input_device as parse_input_device,
)
from podcast_mcp.services.record.upload_results import UploadPartAck, UploadStatus
from podcast_mcp.services.record.upload_store import (
    LandRollbackKey as LandRollbackKey,
)
from podcast_mcp.services.record.upload_store import (
    RecordUploadStore as RecordUploadStore,
)
from podcast_mcp.services.record.upload_store import cached_record_upload_store
from podcast_mcp.services.record.upload_sweep import (
    pending_record_upload_bytes,
    sweep_stale_record_uploads,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.body_limits import record_upload_max_part_bytes
from podcast_mcp.util.progress import progress_task
from podcast_mcp.util.wav import pcm_wav_header
from podcast_mcp.util.workspace_admission import operation, project_ref

RECORD_UPLOAD_MAX_ASSEMBLED = 512 * 1024 * 1024
RECORD_UPLOAD_PENDING_QUOTA = 2 * RECORD_UPLOAD_MAX_ASSEMBLED
RECORD_UPLOAD_COPY_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class UploadPartOptions:
    """Optional upload-part metadata beyond the part identity, bytes, and final flag."""

    expected_parts: int | None = None
    join_offset_ms: int | None = None
    kind: str | None = None
    clipping: str | None = None
    clipping_truncated: bool = False
    input_device: str | None = None
    removed_cut: RemovedCut | None = None


@dataclass(frozen=True)
class _IngestPartRequest:
    sid: str
    pid: str
    take_index: int
    segment_index: int
    seq: int
    data: bytes
    digest: str
    file_sha256: str | None
    final: bool
    upload_kind: str
    options: UploadPartOptions


@dataclass(frozen=True)
class _ValidatedPart:
    sid: str
    pid: str
    take: int
    segment: int
    seq: int
    payload: bytes
    digest: str
    file_sha256: str | None
    final: bool
    upload_kind: str
    declared_parts: int | None
    offset: int | None
    clip_regions: list[list[int]] | None
    clipping_truncated: bool
    input_device: str | None
    removed_cut: RemovedCut | None

    @property
    def key(self) -> tuple[str, int, str, int]:
        return self.sid, self.take, self.pid, self.segment


class RecordUploadService(UploadLandState):
    def __init__(self, project: EpisodeProject, *, release: str | None = None) -> None:
        """``release`` names the guest inbox envelope whose held file this caller may see."""
        self._project = project
        self.release = release
        self._store = cached_record_upload_store(
            sync_db_path(project), workspace_ref=project_ref(project)
        )
        record_dir = record_artifacts_dir(project.workspace_dir)
        self._root = record_dir / "uploads"
        self._acked = record_dir / "acked"

    def ingest_lock(
        self, session_id: str, kind: str, participant_id: str
    ) -> AbstractContextManager[None]:
        return ingest_lock(self._project.workspace_path(), session_id, kind, participant_id)

    def status(self, *, session_id: str, participant_id: str | None = None) -> UploadStatus:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id) if participant_id else None
        segments = [
            row
            for row in self._store.status(session_id=sid, participant_id=pid, release=self.release)
            if int(row["take_index"]) != ROOM_TONE_TAKE_INDEX
        ]
        for row in segments:
            row["acked_parts"] = [
                seq
                for seq in row["acked_parts"]
                if self._part_path(
                    sid,
                    int(row["take_index"]),
                    str(row["participant_id"]),
                    int(row["segment_index"]),
                    seq,
                    kind=UPLOAD_KIND_KEEPER,
                ).is_file()
            ]
        return {
            "session_id": sid,
            "segments": segments,
            "room_tone_status": self.room_tone_status(session_id=sid, participant_id=pid),
        }

    def room_tone_status(
        self, *, session_id: str, participant_id: str | None = None
    ) -> list[dict[str, Any]]:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id) if participant_id else None
        return [
            {**row, "kind": UPLOAD_KIND_ROOM_TONE}
            for row in self._store.status(session_id=sid, participant_id=pid, release=self.release)
            if int(row["take_index"]) == ROOM_TONE_TAKE_INDEX
        ]

    def ingest_part(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        part_seq: int,
        data: bytes,
        digest: str,
        file_sha256: str | None = None,
        final: bool = False,
        options: UploadPartOptions | None = None,
    ) -> UploadPartAck:
        opts = options or UploadPartOptions()
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        upload_kind = parse_upload_kind(opts.kind)
        parse_upload_index(take_index, name="take_index")
        parse_segment_index(segment_index)
        seq = parse_upload_index(part_seq, name="part_seq")
        req = _IngestPartRequest(
            sid=sid,
            pid=pid,
            take_index=take_index,
            segment_index=segment_index,
            seq=seq,
            data=data,
            digest=digest,
            file_sha256=file_sha256,
            final=final,
            upload_kind=upload_kind,
            options=opts,
        )
        with operation(project_ref(self._project)), self.ingest_lock(sid, upload_kind, pid):
            return self._ingest_part_locked(req)

    def _validate_part_request(self, req: _IngestPartRequest) -> _ValidatedPart:
        opts = req.options
        if req.upload_kind == UPLOAD_KIND_ROOM_TONE:
            take = ROOM_TONE_TAKE_INDEX
            segment = ROOM_TONE_SEGMENT_INDEX
            if opts.join_offset_ms is not None:
                raise RecordUploadError("join_offset_ms not allowed for room tone")
            if opts.clipping is not None or opts.clipping_truncated:
                raise RecordUploadError("clipping not allowed for room tone")
        else:
            take = parse_upload_index(req.take_index, name="take_index")
            segment = parse_segment_index(req.segment_index)
        declared_parts = (
            parse_upload_index(opts.expected_parts, name="expected_parts")
            if opts.expected_parts is not None
            else None
        )
        if req.upload_kind == UPLOAD_KIND_ROOM_TONE:
            declared_parts = None
        else:
            if req.final and declared_parts is None:
                # Older recording tabs omit the count. Their final sequence still
                # gives an exact count, while the stored manifest (if present)
                # remains authoritative through set_expected_parts below.
                declared_parts = req.seq + 1
            if declared_parts is not None and req.seq >= declared_parts:
                raise RecordUploadError("part_seq exceeds expected_parts")
        if opts.clipping is not None and not req.final:
            raise RecordUploadError("clipping only on the final part")
        if opts.clipping_truncated and opts.clipping is None:
            raise RecordUploadError("clipping_truncated needs clipping")
        clip_regions = parse_clipping_regions(opts.clipping) if opts.clipping is not None else None
        payload = bytes(req.data or b"")
        offset = (
            parse_join_offset_ms(opts.join_offset_ms) if opts.join_offset_ms is not None else None
        )
        if req.seq >= RECORD_UPLOAD_MAX_PARTS:
            raise RecordUploadError("too many parts")
        if req.upload_kind == UPLOAD_KIND_ROOM_TONE and len(payload) > ROOM_TONE_MAX_PCM_BYTES:
            raise RecordUploadError("room tone too large")
        if len(payload) > record_upload_max_part_bytes():
            raise RecordUploadError("part too large")
        if req.final and not req.file_sha256:
            raise RecordUploadError("file_sha256 required")
        if not payload and not req.final:
            raise RecordUploadError("empty part")
        if payload and req.digest != sha256_hex(payload):
            raise RecordUploadError("sha256 mismatch")
        return _ValidatedPart(
            sid=req.sid,
            pid=req.pid,
            take=take,
            segment=segment,
            seq=req.seq,
            payload=payload,
            digest=req.digest,
            file_sha256=req.file_sha256,
            final=req.final,
            upload_kind=req.upload_kind,
            declared_parts=declared_parts,
            offset=offset,
            clip_regions=clip_regions,
            clipping_truncated=opts.clipping_truncated,
            input_device=opts.input_device,
            removed_cut=opts.removed_cut,
        )

    def _store_part_payload(self, part: _ValidatedPart) -> None:
        expected = part.digest
        path = self._part_path(
            part.sid, part.take, part.pid, part.segment, part.seq, kind=part.upload_kind
        )
        known = self._store.part_sha256(
            session_id=part.sid,
            take_index=part.take,
            participant_id=part.pid,
            segment_index=part.segment,
            part_seq=part.seq,
        )
        if part.upload_kind == UPLOAD_KIND_ROOM_TONE:
            existing_file = self._store.file_row(
                session_id=part.sid,
                take_index=part.take,
                participant_id=part.pid,
                segment_index=part.segment,
            )
            different_part = known is not None and known != expected
            different_file = (
                existing_file is not None
                and part.file_sha256
                and existing_file["file_sha256"] != part.file_sha256
            )
            if different_part or different_file:
                self._clear_room_tone(part.sid, part.pid)
                known = None
            held = sum(
                int(row["byte_length"])
                for row in self._store.parts(
                    session_id=part.sid,
                    take_index=part.take,
                    participant_id=part.pid,
                    segment_index=part.segment,
                )
                if int(row["part_seq"]) != part.seq
            )
            if held + len(part.payload) > ROOM_TONE_MAX_PCM_BYTES:
                raise RecordUploadError("room tone too large")
        if known is not None and path.is_file():
            return
        sweep_stale_record_uploads(self._root)
        pending = pending_record_upload_bytes(self._root)
        if pending + len(part.payload) > RECORD_UPLOAD_PENDING_QUOTA:
            raise RecordUploadError("pending upload quota exceeded")

        def register_part(_temp: Path) -> None:
            self._store.put_part(
                session_id=part.sid,
                take_index=part.take,
                participant_id=part.pid,
                segment_index=part.segment,
                part_seq=part.seq,
                digest=expected,
                byte_length=len(part.payload),
            )

        atomic_write(
            path,
            lambda handle: handle.write(part.payload),
            creation_mode=0o666,
            prepare_temp=register_part,
        )

    def _finalize_part_ingest(self, part: _ValidatedPart) -> UploadPartAck:
        if (
            part.final
            and part.declared_parts is not None
            and len(
                self._store.parts(
                    session_id=part.sid,
                    take_index=part.take,
                    participant_id=part.pid,
                    segment_index=part.segment,
                )
            )
            != part.declared_parts
        ):
            raise RecordUploadError("expected_parts incomplete")
        if part.offset is not None:
            self._store.set_join_offset(
                session_id=part.sid,
                take_index=part.take,
                participant_id=part.pid,
                segment_index=part.segment,
                join_offset_ms=part.offset,
            )
        if part.clip_regions is not None:
            self._store.set_clipping_regions(
                session_id=part.sid,
                take_index=part.take,
                participant_id=part.pid,
                segment_index=part.segment,
                regions=part.clip_regions,
            )
            self._store.set_clipping_truncated(
                session_id=part.sid,
                take_index=part.take,
                participant_id=part.pid,
                segment_index=part.segment,
                truncated=part.clipping_truncated,
            )
        newly_acked = rearmed = False
        if part.final:
            newly_acked = self._assemble(
                session_id=part.sid,
                take_index=part.take,
                participant_id=part.pid,
                segment_index=part.segment,
                file_sha256=str(part.file_sha256),
                kind=part.upload_kind,
                input_device=part.input_device
                if part.upload_kind == UPLOAD_KIND_ROOM_TONE
                else None,
            )
            rearmed = not newly_acked and self._resend_room_tone(
                part.sid, part.pid, part.upload_kind, part.file_sha256
            )
        existing = self._store.file_row(
            session_id=part.sid,
            take_index=part.take,
            participant_id=part.pid,
            segment_index=part.segment,
        )
        return {
            "acked": True,
            "take_index": part.take,
            "participant_id": part.pid,
            "segment_index": part.segment,
            "part_seq": part.seq,
            "file_ack": bool(newly_acked or (existing and not existing["held"])),
            "landed": bool(existing and existing.get("landed")),
            "land_failed": bool(existing and existing.get("land_failed")),
            "newly_acked": newly_acked,
            "rearmed": rearmed,
            "kind": part.upload_kind,
        }

    def _ingest_part_locked(self, req: _IngestPartRequest) -> UploadPartAck:
        part = self._validate_part_request(req)
        self.refuse_discarded(part.sid, part.take)
        if part.removed_cut is not None:
            self._admit_removed(
                part.key,
                part.seq,
                len(part.payload),
                part.offset,
                part.removed_cut,
                part.declared_parts,
            )
        if part.payload:
            # Before anything is written: a refused part must not pin the part count.
            self.refuse_changed_part(part.key, part.seq, part.digest, part.upload_kind)
        if part.declared_parts is not None:
            self._store.set_expected_parts(
                session_id=part.sid,
                take_index=part.take,
                participant_id=part.pid,
                segment_index=part.segment,
                expected_parts=part.declared_parts,
            )
        if part.payload:
            self._store_part_payload(part)
        return self._finalize_part_ingest(part)

    def _admit_removed(
        self,
        key: tuple[str, int, str, int],
        seq: int,
        size: int,
        join_offset_ms: int | None,
        cut: RemovedCut,
        declared_parts: int | None,
    ) -> None:
        if not self._store.refuse_past_removal(key, seq, size, join_offset_ms, cut, declared_parts):
            return
        session_id, take_index, participant_id, segment_index = key
        self._store.delete_segment(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )
        self.drop_part_files(session_id, take_index, participant_id, segment_index)

    def refuse_changed_part(
        self, key: tuple[str, int, str, int], seq: int, digest: str | int, kind: str
    ) -> None:
        """Raise when a keeper part differs from the one already held. Room tone is replaced."""
        if kind == UPLOAD_KIND_ROOM_TONE or not digest:
            return
        session_id, take_index, participant_id, segment_index = key
        known = self._store.part_sha256(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
            part_seq=seq,
        )
        if known is not None and known != digest:
            raise RecordUploadError("part hash mismatch")

    def _resend_room_tone(self, sid: str, pid: str, kind: str, file_sha256: str | None) -> bool:
        if kind != UPLOAD_KIND_ROOM_TONE:
            return False
        self._drop_room_tone_parts(sid, pid)
        return self._store.rearm_room_tone(sid, pid, str(file_sha256))

    def _part_path(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        part_seq: int,
        *,
        kind: str = UPLOAD_KIND_KEEPER,
    ) -> Path:
        if kind == UPLOAD_KIND_ROOM_TONE:
            return self._root / session_id / "room_tone" / participant_id / f"{part_seq}.part"
        return (
            self._root
            / session_id
            / str(take_index)
            / participant_id
            / str(segment_index)
            / f"{part_seq}.part"
        )

    def acked_wav(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> Path:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        take = parse_upload_index(take_index, name="take_index")
        segment = parse_upload_index(segment_index, name="segment_index")
        kind = UPLOAD_KIND_ROOM_TONE if take == ROOM_TONE_TAKE_INDEX else UPLOAD_KIND_KEEPER
        return self._acked_path(sid, take, pid, segment, kind=kind)

    def tombstoned_takes(self, session_id: str) -> set[int]:
        return self._store.tombstoned_takes(parse_session_id(session_id))

    def refuse_discarded(self, session_id: str, take_index: int) -> None:
        if take_index in self.tombstoned_takes(session_id):
            raise RecordUploadError("the take was discarded", code="take_discarded")

    def segment_last_activity_ms(
        self, session_id: str, take_index: int, participant_id: str, segment_index: int
    ) -> int | None:
        """Wall time (ms) of the newest part saved for a segment; None if no part file is left."""
        folder = self._root / parse_session_id(session_id) / str(take_index) / participant_id
        folder = folder / str(segment_index)
        newest: float | None = None
        try:
            paths = list(folder.glob("*.part"))
        except OSError:
            return None
        for path in paths:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue  # a part finished or was cleaned up between the listing and the stat
            newest = mtime if newest is None else max(newest, mtime)
        return None if newest is None else int(newest * 1000)

    def take_manifest_terminal(
        self, session_id: str, take_index: int, snap: RecordSnapshot
    ) -> bool:
        return self._store.take_manifest_terminal(
            parse_session_id(session_id),
            parse_upload_index(take_index, name="take_index"),
            {p.participant_id for p in snap.participants if p.removed},
        )

    def tombstone_take(self, session_id: str, take_index: int, *, restage: bool = False) -> None:
        """Forget the take's files. With ``restage``, the takes that stay are staged again."""
        sid = parse_session_id(session_id)
        take = parse_upload_index(take_index, name="take_index")
        with operation(project_ref(self._project)):
            root = self._acked / sid / str(take)
            if root.is_dir():
                for path in root.rglob("*"):
                    if path.is_file():
                        path.unlink(missing_ok=True)
            parts_root = self._root / sid / str(take)
            if parts_root.is_dir():
                for path in parts_root.rglob("*"):
                    if path.is_file():
                        path.unlink(missing_ok=True)
            self._store.tombstone_take(sid, take, restage=restage)

    def revoke_room_tone(self, session_id: str, participant_id: str) -> None:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        with (
            operation(project_ref(self._project)),
            self.ingest_lock(sid, UPLOAD_KIND_ROOM_TONE, pid),
        ):
            self._clear_room_tone(sid, pid)
            self._store.note_room_tone_revoked(sid, pid)

    def room_tone_revoked(
        self, key: tuple[str, int, str, int], file_sha256: str, completed_ns: int
    ) -> bool:
        """Whether a bed the guest inbox completed at *completed_ns* was revoked here since.

        Never so for bytes the direct route has stored again.
        """
        if key[1] != ROOM_TONE_TAKE_INDEX:
            return False
        revoked_ns = self._store.room_tone_revoked_ns(key[0], key[2])
        if revoked_ns is None or completed_ns > revoked_ns:
            return False
        row = self._store.file_row(
            session_id=key[0],
            take_index=key[1],
            participant_id=key[2],
            segment_index=ROOM_TONE_SEGMENT_INDEX,
        )
        return row is None or row["held"] or row["file_sha256"] != file_sha256

    def claim_hold(self, key: tuple[str, int, str, int], file_sha256: str, envelope: str) -> None:
        self._store.claim_hold(key, file_sha256, envelope)

    def drop_part_files(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        *,
        kind: str = UPLOAD_KIND_KEEPER,
    ) -> None:
        """Delete the part files of a segment whose whole file is stored."""
        first = self._part_path(session_id, take_index, participant_id, segment_index, 0, kind=kind)
        for path in first.parent.glob("*"):
            if path.is_file():
                path.unlink(missing_ok=True)

    def _drop_room_tone_parts(self, session_id: str, participant_id: str) -> None:
        self.drop_part_files(
            session_id,
            ROOM_TONE_TAKE_INDEX,
            participant_id,
            ROOM_TONE_SEGMENT_INDEX,
            kind=UPLOAD_KIND_ROOM_TONE,
        )

    def _clear_room_tone(self, session_id: str, participant_id: str) -> None:
        take = ROOM_TONE_TAKE_INDEX
        segment = ROOM_TONE_SEGMENT_INDEX
        self._drop_room_tone_parts(session_id, participant_id)
        acked = self._acked_path(
            session_id, take, participant_id, segment, kind=UPLOAD_KIND_ROOM_TONE
        )
        acked.unlink(missing_ok=True)
        tmp = acked.with_suffix(".wav.tmp")
        tmp.unlink(missing_ok=True)
        self._store.delete_segment(
            session_id=session_id,
            take_index=take,
            participant_id=participant_id,
            segment_index=segment,
        )

    def _acked_path(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        *,
        kind: str = UPLOAD_KIND_KEEPER,
    ) -> Path:
        if kind == UPLOAD_KIND_ROOM_TONE:
            return self._acked / session_id / "room_tone" / f"{participant_id}.wav"
        return self._acked / session_id / str(take_index) / participant_id / f"{segment_index}.wav"

    def _assemble(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        file_sha256: str,
        kind: str = UPLOAD_KIND_KEEPER,
        input_device: str | None = None,
    ) -> bool:
        existing = self._store.file_row(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )
        dest = self._acked_path(session_id, take_index, participant_id, segment_index, kind=kind)
        if (
            existing
            and existing["file_sha256"] == file_sha256
            and (dest.is_file() or (kind != UPLOAD_KIND_ROOM_TONE and not existing["held"]))
        ):
            released = False
            if dest.is_file() or existing["landed"]:
                released = self._store.release_hold(
                    session_id, take_index, participant_id, segment_index, file_sha256
                )
                self.drop_part_files(
                    session_id, take_index, participant_id, segment_index, kind=kind
                )
            return released
        parts = self._store.parts(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )
        if not parts:
            raise RecordUploadError("missing parts")
        expected_seq = list(range(len(parts)))
        got_seq = [row["part_seq"] for row in parts]
        if got_seq != expected_seq:
            raise RecordUploadError("part gap")
        total_pcm = sum(int(row["byte_length"]) for row in parts)
        if kind == UPLOAD_KIND_ROOM_TONE and total_pcm > ROOM_TONE_MAX_PCM_BYTES:
            raise RecordUploadError("room tone too large")
        if total_pcm + 44 > RECORD_UPLOAD_MAX_ASSEMBLED:
            raise RecordUploadError("assembled file too large")
        header = pcm_wav_header(total_pcm, KEEPER_SAMPLE_RATE)
        digest = ""

        def write_assembled(out: IO[bytes]) -> None:
            nonlocal digest
            hasher = hashlib.sha256()
            with progress_task(
                "record_upload_assemble",
                "Assembling full-quality recording",
                total=len(parts),
            ) as progress:
                out.write(header)
                hasher.update(header)
                for row in parts:
                    part_path = self._part_path(
                        session_id,
                        take_index,
                        participant_id,
                        segment_index,
                        row["part_seq"],
                        kind=kind,
                    )
                    if not part_path.is_file():
                        raise RecordUploadError("missing parts")
                    part_hasher = hashlib.sha256()
                    remaining = int(row["byte_length"])
                    with part_path.open("rb") as src:
                        while True:
                            chunk = src.read(RECORD_UPLOAD_COPY_CHUNK)
                            if not chunk:
                                break
                            remaining -= len(chunk)
                            if remaining < 0:
                                raise RecordUploadError("part corrupt")
                            part_hasher.update(chunk)
                            hasher.update(chunk)
                            out.write(chunk)
                    if remaining != 0 or part_hasher.hexdigest() != row["sha256"]:
                        raise RecordUploadError("part corrupt")
                    progress.advance()
            digest = hasher.hexdigest()
            if digest != file_sha256:
                raise RecordUploadError("file sha256 mismatch")

        atomic_write(dest, write_assembled, creation_mode=0o666)
        self._store.mark_file(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
            file_sha256=digest,
            byte_length=total_pcm + 44,
            input_device=input_device,
        )
        for row in parts:
            self._part_path(
                session_id,
                take_index,
                participant_id,
                segment_index,
                row["part_seq"],
                kind=kind,
            ).unlink(missing_ok=True)
        return True

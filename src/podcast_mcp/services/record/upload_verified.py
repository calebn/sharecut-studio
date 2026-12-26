"""Store a file that was verified whole, without ever replacing stored audio (#5268)."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from typing_extensions import TypedDict

from podcast_mcp.engines.guest_inbox_pickup import SegmentKey, StoredSegment
from podcast_mcp.engines.guest_inbox_wire import WAV_HEADER_LEN, Sha256
from podcast_mcp.services.record.segment_index import parse_segment_index
from podcast_mcp.services.record.state import RemovedCut
from podcast_mcp.services.record.upload import (
    RECORD_UPLOAD_MAX_ASSEMBLED,
    RECORD_UPLOAD_MAX_PARTS,
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    UPLOAD_KIND_KEEPER,
    UPLOAD_KIND_ROOM_TONE,
    RecordUploadError,
    RecordUploadService,
    parse_clipping_regions,
    parse_input_device,
    parse_join_offset_ms,
    parse_participant_id,
    parse_session_id,
    parse_upload_index,
    parse_upload_kind,
)
from podcast_mcp.services.session_sync import store_access
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import operation, project_ref


class _SegmentArgs(TypedDict):
    session_id: str
    take_index: int
    participant_id: str
    segment_index: int


@dataclass(frozen=True)
class VerifiedFileSpec:
    """A whole WAV whose file and part digests the caller has checked."""

    key: SegmentKey
    kind: str
    file_sha256: Sha256
    part_sha256: tuple[Sha256, ...]
    part_lengths: tuple[int, ...]
    envelope: str
    """Holds the rows this store writes until that envelope's pickup lands them."""
    completed_ns: int = 0
    """When the broker had the whole envelope, for a room tone revoked since."""
    join_offset_ms: int | None = None
    clipping: str | None = None
    clipping_truncated: bool = False
    input_device: str | None = None
    cut: RemovedCut | None = None
    """The bound of a removed person's file that the broker had whole after the removal."""


@dataclass(frozen=True)
class Stored:
    pass


@dataclass(frozen=True)
class AlreadyStored:
    pass


@dataclass(frozen=True)
class StoreConflict:
    """Other audio for this segment is here; nothing was changed."""


@dataclass(frozen=True)
class TakeDiscarded:
    pass


@dataclass(frozen=True)
class BedRevoked:
    pass


@dataclass(frozen=True)
class PastRemoval:
    """The file runs past the removal; nothing was changed."""


StoreOutcome = Stored | AlreadyStored | StoreConflict | TakeDiscarded | BedRevoked | PastRemoval


def refused_people(uploader: RecordUploadService, session_id: str) -> set[str]:
    """The removed people of this session the host takes no more audio from."""
    return uploader._store.refused_people(parse_session_id(session_id))


def stored_segment(uploader: RecordUploadService, key: SegmentKey) -> StoredSegment | None:
    """The digests the upload store holds for one segment, or None when it has no rows."""
    store = uploader._store
    session_id, take_index, participant_id, segment_index = key
    parts = store.parts(
        session_id=session_id,
        take_index=take_index,
        participant_id=participant_id,
        segment_index=segment_index,
    )
    row = store.file_row(
        session_id=session_id,
        take_index=take_index,
        participant_id=participant_id,
        segment_index=segment_index,
    )
    if row is None and not parts:
        return None
    # Held rows are written before the WAV, so one without its WAV holds no file yet.
    if row is not None and row["held"]:
        kind = UPLOAD_KIND_ROOM_TONE if take_index == ROOM_TONE_TAKE_INDEX else UPLOAD_KIND_KEEPER
        if not uploader._acked_path(*key, kind=kind).is_file():
            row = None
    return StoredSegment(
        file_sha256=None if row is None else Sha256(bytes.fromhex(row["file_sha256"])),
        part_sha256={
            int(part["part_seq"]): Sha256(bytes.fromhex(part["sha256"])) for part in parts
        },
        landed=bool(row and row["landed"]),
        received=row is not None and not row["held"],
    )


def _checked(spec: VerifiedFileSpec) -> tuple[str, list[list[int]] | None, int]:
    session_id, take_index, participant_id, segment_index = spec.key
    parse_session_id(session_id)
    parse_participant_id(participant_id)
    parse_upload_index(take_index, name="take_index")
    parse_segment_index(segment_index)
    kind = parse_upload_kind(spec.kind)
    room_tone = kind == UPLOAD_KIND_ROOM_TONE
    if room_tone != (take_index == ROOM_TONE_TAKE_INDEX) or (
        room_tone and segment_index != ROOM_TONE_SEGMENT_INDEX
    ):
        raise RecordUploadError("room tone has its own slot")
    if room_tone and (spec.join_offset_ms is not None or spec.clipping is not None):
        raise RecordUploadError("join_offset_ms and clipping not allowed for room tone")
    if not 0 < len(spec.part_sha256) == len(spec.part_lengths) <= RECORD_UPLOAD_MAX_PARTS:
        raise RecordUploadError("invalid parts")
    pcm_bytes = sum(spec.part_lengths)
    if room_tone and pcm_bytes > ROOM_TONE_MAX_PCM_BYTES:
        raise RecordUploadError("room tone too large")
    if pcm_bytes + WAV_HEADER_LEN > RECORD_UPLOAD_MAX_ASSEMBLED:
        raise RecordUploadError("assembled file too large")
    if spec.join_offset_ms is not None:
        parse_join_offset_ms(spec.join_offset_ms)
    regions = None if spec.clipping is None else parse_clipping_regions(spec.clipping)
    return kind, regions, pcm_bytes + WAV_HEADER_LEN


def _declared_parts(uploader: RecordUploadService, key: SegmentKey) -> int | None:
    session_id, take_index, participant_id, segment_index = key
    rows = uploader._store.status(session_id=session_id, participant_id=participant_id)
    return next(
        (
            row.get("expected_parts")
            for row in rows
            if (row["take_index"], row["segment_index"]) == (take_index, segment_index)
        ),
        None,
    )


def _conflicts(
    uploader: RecordUploadService, spec: VerifiedFileSpec, held: StoredSegment | None
) -> bool:
    if _declared_parts(uploader, spec.key) not in (None, len(spec.part_sha256)):
        return True
    if held is None:
        return False
    if held.file_sha256 is not None and held.file_sha256 != spec.file_sha256:
        return True
    return any(
        seq >= len(spec.part_sha256) or spec.part_sha256[seq] != digest
        for seq, digest in held.part_sha256.items()
    )


def _write_rows(
    uploader: RecordUploadService,
    spec: VerifiedFileSpec,
    regions: list[list[int]] | None,
    byte_length: int,
) -> None:
    store = uploader._store
    session_id, take_index, participant_id, segment_index = spec.key
    part_args: _SegmentArgs = {
        "session_id": session_id,
        "take_index": take_index,
        "participant_id": participant_id,
        "segment_index": segment_index,
    }
    with store_access(store._workspace_ref, store._lock), immediate_transaction(store._conn):
        for seq, (digest, length) in enumerate(
            zip(spec.part_sha256, spec.part_lengths, strict=True)
        ):
            store.put_part(**part_args, part_seq=seq, digest=digest.hex(), byte_length=length)
        if spec.kind != UPLOAD_KIND_ROOM_TONE:
            store.set_expected_parts(**part_args, expected_parts=len(spec.part_sha256))
        if spec.join_offset_ms is not None:
            store.set_join_offset(**part_args, join_offset_ms=spec.join_offset_ms)
        if regions is not None:
            store.set_clipping_regions(**part_args, regions=regions)
            store.set_clipping_truncated(**part_args, truncated=spec.clipping_truncated)
        store.mark_file(
            **part_args,
            file_sha256=spec.file_sha256.hex(),
            byte_length=byte_length,
            input_device=parse_input_device(spec.input_device)
            if spec.kind == UPLOAD_KIND_ROOM_TONE
            else None,
            inbox_hold=spec.envelope,
        )


def note_inbox_segment(
    uploader: RecordUploadService, envelope: str, key: SegmentKey, file_sha256: str | None
) -> None:
    """Remember that pickup saw *envelope* for this segment. A digest is never taken back."""
    uploader._store.note_inbox_segment(envelope, key, file_sha256)


def forget_inbox_segment(uploader: RecordUploadService, envelope: str) -> None:
    uploader._store.forget_inbox_segment(envelope)


def discard_held(uploader: RecordUploadService, envelope: str) -> None:
    """Delete what pickup stored for *envelope* and has not landed.

    A file the direct route stored or re-sent is not held, so it is never touched.
    """
    store = uploader._store
    with operation(project_ref(uploader._project)):
        for key in store.held_by(envelope):
            session_id, take_index, participant_id, segment_index = key
            kind = (
                UPLOAD_KIND_ROOM_TONE if take_index == ROOM_TONE_TAKE_INDEX else UPLOAD_KIND_KEEPER
            )
            with uploader.ingest_lock(session_id, kind, participant_id):
                if key not in store.held_by(envelope):
                    continue
                uploader._acked_path(*key, kind=kind).unlink(missing_ok=True)
                gone = [
                    int(part["part_seq"])
                    for part in store.parts(
                        session_id=session_id,
                        take_index=take_index,
                        participant_id=participant_id,
                        segment_index=segment_index,
                    )
                    if not uploader._part_path(*key, int(part["part_seq"]), kind=kind).is_file()
                ]
                store.delete_held(key, gone)


def discard_dead_holds(uploader: RecordUploadService, live: set[str]) -> None:
    """Delete held files whose envelope is not in *live*, from a listing read to its end."""
    for envelope in uploader._store.held_envelopes() - live:
        discard_held(uploader, envelope)


def file_past_removal(
    uploader: RecordUploadService,
    key: SegmentKey,
    pcm_bytes: int,
    join_offset_ms: int | None,
    cut: RemovedCut,
) -> bool:
    """Whether storing this file would be refused, asked before it is downloaded.

    ``store_verified_file`` asks again under the ingest lock, so a direct part that arrived
    meanwhile is counted and that answer decides.
    """
    return uploader._store.file_past_removal(key, pcm_bytes, join_offset_ms, cut)


def _publish(staged: Path, dest: Path) -> None:
    """Rename the 0600 staged file into place with the mode a direct upload's file gets.

    A rename, not a copy: it needs no second copy's free space. A kill leaves *staged*, and
    at most an empty mode probe beside *dest*.
    """
    publish_completed_file(staged, dest, prepare_temp=_give_new_file_mode_of(dest.parent))


def _give_new_file_mode_of(folder: Path) -> Callable[[Path], None]:
    def prepare(staged: Path) -> None:
        probe = folder / f".mode-{uuid4().hex}"
        os.close(os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
        try:
            staged.chmod(stat.S_IMODE(probe.stat().st_mode))
        finally:
            probe.unlink()

    return prepare


def store_verified_file(
    uploader: RecordUploadService, spec: VerifiedFileSpec, staged: Path
) -> StoreOutcome:
    """Publish *staged* as the segment's file and write the rows a finished direct upload leaves.

    ``Stored`` consumes ``staged``, and a publish that raises removes it too. The
    pending-upload quota does not apply.
    """
    _kind, regions, byte_length = _checked(spec)
    session_id, take_index, participant_id, segment_index = spec.key
    with (
        operation(project_ref(uploader._project)),
        uploader.ingest_lock(session_id, spec.kind, participant_id),
    ):
        if take_index in uploader.tombstoned_takes(session_id):
            return TakeDiscarded()
        if uploader.room_tone_revoked(spec.key, spec.file_sha256.hex(), spec.completed_ns):
            return BedRevoked()
        held = stored_segment(uploader, spec.key)
        if _conflicts(uploader, spec, held):
            return StoreConflict()
        dest = uploader._acked_path(
            session_id, take_index, participant_id, segment_index, kind=spec.kind
        )
        have_file = held is not None and held.file_sha256 is not None
        if not have_file and dest.is_file() and sha256_file(dest) != spec.file_sha256.hex():
            return StoreConflict()
        if held is not None and have_file and (held.landed or dest.is_file()):
            outcome: StoreOutcome = AlreadyStored()
            uploader._store.claim_hold(spec.key, spec.file_sha256.hex(), spec.envelope)
        else:
            if staged.stat().st_size != byte_length:
                raise RecordUploadError("staged file has the wrong length")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if spec.cut is not None and file_past_removal(
                uploader, spec.key, byte_length - WAV_HEADER_LEN, spec.join_offset_ms, spec.cut
            ):
                return PastRemoval()
            # Rows first: a withdrawal finds the file by its held row.
            _write_rows(uploader, spec, regions, byte_length)
            _publish(staged, dest)
            outcome = Stored()
        uploader.drop_part_files(
            session_id, take_index, participant_id, segment_index, kind=spec.kind
        )
        return outcome

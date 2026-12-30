"""Storing a verified file never replaces stored audio (#5268)."""

from __future__ import annotations

import random
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.record import upload_lock, upload_verified
from podcast_mcp.services.record.state import RemovedCut
from podcast_mcp.services.record.upload import (
    ROOM_TONE_TAKE_INDEX,
    RecordUploadError,
    RecordUploadService,
    UploadPartOptions,
    sha256_hex,
)
from podcast_mcp.services.record.upload_verified import (
    AlreadyStored,
    PastRemoval,
    StoreConflict,
    Stored,
    TakeDiscarded,
    VerifiedFileSpec,
    store_verified_file,
)
from podcast_mcp.util.wav import pcm_wav_header

PARTS = (b"\x01\x02" * 24_000, b"\x03\x04" * 1_000)
OTHER = b"\x07\x08" * 24_000
KEY = ("room1", 0, "p_aa", 0)
ROOM_KEY = ("room1", ROOM_TONE_TAKE_INDEX, "p_aa", 0)


def wav(parts: tuple[bytes, ...] = PARTS) -> bytes:
    pcm = b"".join(parts)
    return pcm_wav_header(len(pcm), 48_000) + pcm


def spec_for(
    parts: tuple[bytes, ...] = PARTS, *, key=KEY, kind: str = "keeper", **extra
) -> VerifiedFileSpec:
    return VerifiedFileSpec(
        key=key,
        kind=kind,
        file_sha256=bytes.fromhex(sha256_hex(wav(parts))),
        part_sha256=tuple(bytes.fromhex(sha256_hex(part)) for part in parts),
        part_lengths=tuple(len(part) for part in parts),
        envelope="ee" * 16,
        **extra,
    )


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    made = EpisodeProject.create("test_episode", str(tmp_path / "ws"))
    made.ensure_dirs()
    save_project(made)
    return made


@pytest.fixture
def uploader(project: EpisodeProject) -> RecordUploadService:
    return RecordUploadService(project)


def staged_file(tmp_path: Path, parts: tuple[bytes, ...] = PARTS) -> Path:
    path = tmp_path / "staged.wav"
    path.write_bytes(wav(parts))
    return path


def segment(uploader: RecordUploadService) -> dict:
    return uploader.status(session_id="room1")["segments"][0]


def put_part(uploader: RecordUploadService, seq: int, data: bytes, **extra) -> None:
    uploader.ingest_part(
        session_id="room1",
        take_index=0,
        participant_id="p_aa",
        segment_index=0,
        part_seq=seq,
        data=data,
        digest=sha256_hex(data),
        options=UploadPartOptions(**extra) if extra else None,
    )


def test_a_stored_file_reads_like_a_finished_direct_upload(uploader, tmp_path: Path) -> None:
    staged = staged_file(tmp_path)

    outcome = store_verified_file(
        uploader, spec_for(join_offset_ms=250, clipping="1-2", clipping_truncated=True), staged
    )

    assert outcome == Stored()
    assert not staged.exists()
    assert not segment(uploader)["file_ack"]  # held until this envelope's pickup lands it
    held = RecordUploadService(uploader._project, release="ee" * 16)
    row = segment(held)
    assert row["file_ack"] and not row["landed"]
    assert row["file_sha256"] == sha256_hex(wav())
    assert (row["join_offset_ms"], row["expected_parts"]) == (250, 2)
    assert (row["clipping_regions"], row["clipping_truncated"]) == ([[1, 2]], True)
    assert uploader.acked_wav(*KEY).read_bytes() == wav()


def test_the_same_file_again_is_already_stored(uploader, tmp_path: Path) -> None:
    store_verified_file(uploader, spec_for(), staged_file(tmp_path))
    again = staged_file(tmp_path)

    assert store_verified_file(uploader, spec_for(), again) == AlreadyStored()
    assert again.exists()


def test_parts_of_the_same_file_are_completed_and_removed(uploader, tmp_path: Path) -> None:
    put_part(uploader, 0, PARTS[0])

    assert store_verified_file(uploader, spec_for(), staged_file(tmp_path)) == Stored()
    assert list(uploader._root.rglob("*.part")) == []


@pytest.mark.parametrize("data", [OTHER, b"\x09\x09"])
def test_a_different_stored_part_is_a_conflict(uploader, tmp_path: Path, data: bytes) -> None:
    put_part(uploader, 0, data)

    assert store_verified_file(uploader, spec_for(), staged_file(tmp_path)) == StoreConflict()
    assert not uploader.acked_wav(*KEY).exists()


def test_a_stored_part_past_the_end_is_a_conflict(uploader, tmp_path: Path) -> None:
    put_part(uploader, 5, OTHER)

    assert store_verified_file(uploader, spec_for(), staged_file(tmp_path)) == StoreConflict()


def test_a_different_declared_part_count_is_a_conflict(uploader, tmp_path: Path) -> None:
    put_part(uploader, 0, PARTS[0], expected_parts=3)

    assert store_verified_file(uploader, spec_for(), staged_file(tmp_path)) == StoreConflict()


@pytest.mark.parametrize("landed", [False, True])
def test_another_stored_file_is_never_replaced(uploader, tmp_path: Path, landed: bool) -> None:
    store_verified_file(uploader, spec_for((OTHER,)), staged_file(tmp_path, (OTHER,)))
    if landed:
        uploader.mark_landed(
            session_id="room1", take_index=0, participant_id="p_aa", segment_index=0
        )

    assert store_verified_file(uploader, spec_for(), staged_file(tmp_path)) == StoreConflict()
    assert uploader.acked_wav(*KEY).read_bytes() == wav((OTHER,))


@pytest.mark.parametrize("landed", [False, True])
def test_a_missing_file_is_repaired_until_it_has_landed(
    uploader, tmp_path: Path, landed: bool
) -> None:
    store_verified_file(uploader, spec_for(), staged_file(tmp_path))
    if landed:
        uploader.mark_landed(
            session_id="room1", take_index=0, participant_id="p_aa", segment_index=0
        )
    uploader.acked_wav(*KEY).unlink()

    outcome = store_verified_file(uploader, spec_for(), staged_file(tmp_path))

    assert outcome == (AlreadyStored() if landed else Stored())
    assert uploader.acked_wav(*KEY).exists() is not landed
    assert segment(uploader)["landed"] is landed


def test_a_discarded_take_stores_nothing(uploader, tmp_path: Path) -> None:
    uploader.tombstone_take("room1", 0)

    assert store_verified_file(uploader, spec_for(), staged_file(tmp_path)) == TakeDiscarded()
    assert not uploader.acked_wav(*KEY).exists()
    assert uploader.status(session_id="room1")["segments"] == []


def test_a_crash_before_the_rows_stores_again(
    uploader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Killed(BaseException):
        pass

    def die(*_args: object) -> None:
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(upload_verified, "_write_rows", die)
        with pytest.raises(Killed):
            store_verified_file(uploader, spec_for(), staged_file(tmp_path))
    assert uploader.status(session_id="room1")["segments"] == []

    assert store_verified_file(uploader, spec_for(), staged_file(tmp_path)) == Stored()


def test_the_rows_are_written_together(
    uploader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_kwargs: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(uploader._store, "mark_file", fail)

    with pytest.raises(OSError, match="disk"):
        store_verified_file(uploader, spec_for(), staged_file(tmp_path))
    assert uploader.status(session_id="room1")["segments"] == []


def test_a_wrong_length_staged_file_is_refused(uploader, tmp_path: Path) -> None:
    with pytest.raises(RecordUploadError, match="wrong length"):
        store_verified_file(uploader, spec_for(), staged_file(tmp_path, (OTHER,)))


DIRECT_ROOM_TONE = """
import sys
from podcast_mcp.models import load_project
from podcast_mcp.services.record.upload import RecordUploadService, UploadPartOptions, sha256_hex
from podcast_mcp.util.wav import pcm_wav_header
data = bytes([7, 8]) * 24_000
RecordUploadService(load_project(sys.argv[1])).ingest_part(
    session_id="room1", take_index=0, participant_id="p_aa", segment_index=0, part_seq=0,
    data=data, digest=sha256_hex(data), final=True,
    file_sha256=sha256_hex(pcm_wav_header(len(data), 48_000) + data),
    options=UploadPartOptions(kind="room_tone"),
)
"""


def test_a_newer_bed_from_another_process_is_kept(
    project: EpisodeProject, uploader, tmp_path: Path
) -> None:
    saved = save_project(project)
    subprocess.run(
        [sys.executable, "-c", DIRECT_ROOM_TONE, str(saved)],
        check=True,
        timeout=60,
    )

    spec = spec_for(key=ROOM_KEY, kind="room_tone")
    assert store_verified_file(uploader, spec, staged_file(tmp_path)) == StoreConflict()
    assert uploader.acked_wav(*ROOM_KEY).read_bytes() == wav((OTHER,))


HOLDER = """
import sys
from pathlib import Path
from podcast_mcp.services.record.upload_lock import ingest_lock
with ingest_lock(Path(sys.argv[1]), "room1", "keeper", "p_aa"):
    print("held", flush=True)
    sys.stdin.readline()
"""


def test_the_store_step_waits_for_another_processes_upload(
    project: EpisodeProject, uploader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upload_lock, "INGEST_LOCK_TIMEOUT_SEC", 0.2)
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(project.workspace_path())],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "held\n"
        with pytest.raises(RecordUploadError, match="upload in progress"):
            store_verified_file(uploader, spec_for(), staged_file(tmp_path))
    finally:
        holder.kill()
        holder.wait(timeout=30)


def test_a_new_digest_does_not_inherit_the_landed_mark(uploader) -> None:
    args = {"session_id": "room1", "take_index": 0, "participant_id": "p_aa", "segment_index": 0}
    uploader._store.mark_file(**args, file_sha256="aa" * 32, byte_length=100)
    uploader.mark_landed(**args)
    uploader._store.mark_file(**args, file_sha256="aa" * 32, byte_length=100)
    assert segment(uploader)["landed"]

    uploader._store.mark_file(**args, file_sha256="bb" * 32, byte_length=100)

    assert not segment(uploader)["landed"]


def test_a_rejected_part_does_not_pin_the_part_count(uploader) -> None:
    put_part(uploader, 0, PARTS[0])

    with pytest.raises(RecordUploadError, match="part hash mismatch"):
        put_part(uploader, 0, b"\x09" * len(PARTS[0]), expected_parts=5)

    assert segment(uploader)["expected_parts"] is None


def test_a_file_with_no_digest_row_is_not_replaced(uploader, tmp_path: Path) -> None:
    put_part(uploader, 0, PARTS[0])
    dest = uploader.acked_wav(*KEY)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"something else")

    outcome = store_verified_file(uploader, spec_for(), staged_file(tmp_path))

    assert outcome == StoreConflict()
    assert dest.read_bytes() == b"something else"


def test_publish_renames_the_staged_file_with_a_new_file_mode(tmp_path: Path) -> None:
    staged = tmp_path / "staged.wav"
    staged.write_bytes(b"audio")
    staged.chmod(0o600)
    inode = staged.stat().st_ino
    plain = tmp_path / "plain"
    plain.write_bytes(b"")
    dest = tmp_path / "out" / "take.wav"
    dest.parent.mkdir()

    upload_verified._publish(staged, dest)

    assert not staged.exists()
    assert dest.stat().st_ino == inode
    assert stat.S_IMODE(dest.stat().st_mode) == stat.S_IMODE(plain.stat().st_mode)
    assert list(dest.parent.iterdir()) == [dest]


PCM_BYTES = sum(len(part) for part in PARTS)
FILE_MS = PCM_BYTES // 96
"""``PARTS`` are 50 000 bytes, so the file ends inside millisecond ``FILE_MS``."""


@pytest.mark.parametrize(
    ("end_ms", "total_ms", "past"),
    [
        (FILE_MS, FILE_MS + 1, False),
        (FILE_MS - 1, FILE_MS + 1, True),
        (FILE_MS, FILE_MS, True),
    ],
    ids=["fits", "ends_after_the_cut", "more_than_agreed"],
)
def test_a_file_past_the_removal_writes_nothing(
    uploader, tmp_path: Path, end_ms: int, total_ms: int, past: bool
) -> None:
    put_part(uploader, 0, PARTS[0])
    held = list(uploader._root.rglob("*.part"))
    staged = staged_file(tmp_path)

    outcome = store_verified_file(
        uploader, spec_for(cut=RemovedCut(end_ms, total_ms, False)), staged
    )

    assert outcome == (PastRemoval() if past else Stored())
    assert uploader.acked_wav(*KEY).exists() is not past
    assert list(uploader._root.rglob("*.part")) == (held if past else [])
    assert staged.exists() is past


def test_a_direct_segment_stored_meanwhile_counts(uploader, tmp_path: Path) -> None:
    cut = RemovedCut(FILE_MS, FILE_MS + 1, False)
    assert not uploader._store.file_past_removal(KEY, PCM_BYTES, None, cut)
    put_part(uploader, 0, OTHER)
    later = ("room1", 0, "p_aa", 1)

    assert (
        store_verified_file(uploader, spec_for(key=later, cut=cut), staged_file(tmp_path))
        == PastRemoval()
    )


def test_without_an_offset_the_file_sits_at_the_stored_one(uploader) -> None:
    cut = RemovedCut(FILE_MS + 10, 10 * FILE_MS, False)
    put_part(uploader, 0, PARTS[0], join_offset_ms=11)

    assert uploader._store.file_past_removal(KEY, PCM_BYTES, None, cut)
    assert not uploader._store.file_past_removal(KEY, PCM_BYTES, 0, cut)


def _direct_refuses(uploader: RecordUploadService, key, lengths, offset: int, cut) -> bool:
    """Whether the direct route's bound stops the same file sent part by part."""
    session_id, take_index, participant_id, segment_index = key
    for seq, length in enumerate(lengths):
        try:
            uploader._store.refuse_past_removal(key, seq, length, offset, cut)
        except RecordUploadError:
            return True
        uploader._store.put_part(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
            part_seq=seq,
            digest="ab" * 32,
            byte_length=length,
        )
    return False


def test_the_whole_file_bound_agrees_with_the_direct_one(uploader) -> None:
    rnd = random.Random(5268)
    outcomes = set()
    for case in range(300):
        key = (f"room{case}", 0, "p_aa", rnd.randrange(3))
        for other in {0, 1, 2} - {key[3]}:
            if rnd.random() < 0.5:
                uploader._store.put_part(
                    session_id=key[0],
                    take_index=0,
                    participant_id="p_aa",
                    segment_index=other,
                    part_seq=0,
                    digest="cd" * 32,
                    byte_length=rnd.randrange(1, 2_000),
                )
        lengths = [rnd.randrange(1, 1_000) for _ in range(rnd.randrange(1, 4))]
        offset = rnd.randrange(30)
        cut = RemovedCut(rnd.randrange(60), rnd.randrange(60), False)

        whole = uploader._store.file_past_removal(key, sum(lengths), offset, cut)

        assert whole == _direct_refuses(uploader, key, lengths, offset, cut), (key, offset, cut)
        outcomes.add(whole)
    assert outcomes == {True, False}

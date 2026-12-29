"""Long recordings, slow uploads, full disks and killed imports (#1449)."""

from __future__ import annotations

import errno
import os
import struct
import time
import wave
from collections import namedtuple
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models.episode import workspace_artifacts_dir
from podcast_mcp.services.media import media_store
from podcast_mcp.services.media.media_store import (
    claim_raw_path,
    gui_media_max_bytes,
    max_upload_chunks,
    pending_upload_bytes,
    write_upload_chunk,
)
from podcast_mcp.util.coded_error import CodedValueError, guest_message_for_code
from podcast_mcp.util.wav import cut_off_wav
from podcast_mcp.util.write_failure import ProjectWriteFailedError

BATCH = "deadbeef0001"
BROWSER_CHUNK = 3 * 1024 * 1024


def _stage(root: Path, name: str, data: bytes, at: int = 0, total: int = 1, uid: str | None = None):
    return write_upload_chunk(
        root,
        filename=name,
        data=data,
        upload_id=uid,
        chunk_index=at,
        total_chunks=total,
        reserved=(),
        stage_only=True,
        batch_id=BATCH,
    )


def test_two_hours_of_stereo_fit_in_the_chunks_the_browser_sends():
    assert gui_media_max_bytes() == 2 * 1024**3 > 2 * 3600 * 48_000 * 2 * 2
    assert max_upload_chunks() * BROWSER_CHUNK > gui_media_max_bytes()


def test_every_file_of_an_import_counts_toward_one_large_limit(tmp_path, sample_wav, monkeypatch):
    size = sample_wav.stat().st_size
    monkeypatch.setattr(media_store, "_PENDING_UPLOAD_QUOTA", 4 * size)
    data = sample_wav.read_bytes()
    for name in ("a.wav", "b.wav", "c.wav"):
        assert _stage(tmp_path, name, data)["complete"]
    assert pending_upload_bytes(tmp_path) > 3 * size
    with pytest.raises(CodedValueError, match="Import fewer files at once") as refused:
        _stage(tmp_path, "d.wav", data)
    assert refused.value.code == "upload_quota_exceeded"


def test_a_file_over_the_limit_is_refused_at_its_first_chunk(tmp_path, monkeypatch):
    with pytest.raises(CodedValueError, match=r"over the limit of 2\.1 GB\. Save it as FLAC"):
        _stage(tmp_path, "a.wav", b"x", total=max_upload_chunks() + 1)
    monkeypatch.setenv("PODCAST_GUI_MEDIA_MAX_BYTES", "1000")
    with pytest.raises(CodedValueError, match="over the limit"):
        _stage(tmp_path, "a.wav", b"x" * 600, total=3)
    assert not _stage(tmp_path, "a.wav", b"x" * 600, total=2)["complete"]


def test_a_slow_file_keeps_its_batch(tmp_path, sample_wav):
    whole = _stage(tmp_path, "first.wav", sample_wav.read_bytes())
    batch = workspace_artifacts_dir(tmp_path) / ".uploads" / f"import_{BATCH}"
    data = sample_wav.read_bytes()
    third = len(data) // 3 + 1
    for at in range(3):
        long_ago = time.time() - 3000
        os.utime(batch, (long_ago, long_ago))
        part = data[at * third : (at + 1) * third]
        done = _stage(tmp_path, "slow.wav", part, at, 3, "aabbccdd0002")
        assert time.time() - batch.stat().st_mtime < 60
    assert done["complete"]
    assert (batch / whole["stage_id"].split("/")[1] / "first.wav").is_file()


@pytest.mark.parametrize("staged", [True, False])
def test_an_upload_asks_for_all_its_room_at_first_and_takes_it_once(
    tmp_path, sample_wav, monkeypatch, staged
):
    data = sample_wav.read_bytes()
    part = len(data) // 4 + 1
    room = media_store._FREE_SPACE_LEFT + 5 * part + 100  # one part is there twice for a moment
    lowest = room

    def free(_path):
        used = sum(path.stat().st_size for path in tmp_path.rglob("*") if path.is_file())
        return namedtuple("usage", "total used free")(1, 1, room - used)

    copy = media_store.shutil.copyfileobj

    def watched(src, out, length=0):
        nonlocal lowest
        copy(src, out, length)
        out.flush()
        lowest = min(lowest, free(None).free)

    def held_by_a_scanner(path, **_given):
        if path.name == "chunk_00003":
            raise PermissionError(errno.EACCES, "in use")
        unlink(path, **_given)

    unlink = Path.unlink
    monkeypatch.setattr(Path, "unlink", held_by_a_scanner)
    monkeypatch.setattr(media_store.shutil, "disk_usage", free)
    monkeypatch.setattr(media_store.shutil, "copyfileobj", watched)
    given = {
        "filename": "a.wav",
        "total_chunks": 4,
        "reserved": (),
        "stage_only": staged,
        "batch_id": BATCH if staged else None,
    }
    for at in range(4):
        done = write_upload_chunk(
            tmp_path,
            data=data[at * part : (at + 1) * part],
            upload_id="aabbccdd0003",
            chunk_index=at,
            **given,
        )
    assert done["complete"]
    assert lowest >= media_store._FREE_SPACE_LEFT
    room -= 3 * part
    with pytest.raises(ProjectWriteFailedError, match="enough free disk space"):
        write_upload_chunk(
            tmp_path, data=data[:part], upload_id="aabbccdd0004", chunk_index=0, **given
        )
    room = media_store._FREE_SPACE_LEFT
    with pytest.raises(ProjectWriteFailedError, match="enough free disk space"):
        write_upload_chunk(
            tmp_path, data=data, upload_id=None, chunk_index=0, **{**given, "total_chunks": 1}
        )


def test_a_guest_reads_why_an_upload_was_refused():
    assert "Import fewer files" in guest_message_for_code("upload_quota_exceeded")
    assert "too large" in guest_message_for_code("upload_too_large")


def test_a_full_disk_is_named(tmp_path, sample_wav, monkeypatch):
    data = sample_wav.read_bytes()
    usage = namedtuple("usage", "total used free")
    with monkeypatch.context() as patched:
        patched.setattr(media_store.shutil, "disk_usage", lambda _path: usage(1, 1, 1000))
        with pytest.raises(ProjectWriteFailedError, match="enough free disk space") as short:
            _stage(tmp_path, "a.wav", data)
    assert short.value.status == 507

    def full(*_args, **_given):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(media_store, "write_bytes_atomic", full)
    with pytest.raises(ProjectWriteFailedError, match="disk is full"):
        _stage(tmp_path, "a.wav", data, 0, 2)


def test_the_route_names_a_full_disk_too(minimal_project, sample_wav, monkeypatch):
    def full(*_args, **_given):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("podcast_mcp.services.media.import_staging.write_bytes_atomic", full)
    answer = TestClient(create_app(), client=("127.0.0.1", 50000)).post(
        "/api/media/upload",
        params={
            "path": str(minimal_project),
            "filename": "a.wav",
            "stage_only": "true",
            "batch_id": BATCH,
        },
        content=sample_wav.read_bytes(),
    )
    assert answer.status_code == 507
    assert "disk is full" in answer.json()["detail"]


def test_a_half_copied_wav_says_how_long_it_should_be(tmp_path):
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\1\2" * 80_000)
    data = path.read_bytes()
    assert _stage(tmp_path, "whole.wav", data)["cut_off"] is None
    half = _stage(tmp_path, "half.wav", data[: len(data) // 2])
    assert half["duration_sec"] == pytest.approx(5, abs=0.01)
    assert half["cut_off"] == pytest.approx({"sec": 5, "whole_sec": 10}, abs=0.01)


def _wav_head(tag: int, rate: int, said: int) -> bytes:
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, tag, 1, 100, rate, 4, 32)
    return b"RIFF\0\0\0\0WAVE" + fmt + struct.pack("<4sI", b"data", said)


@pytest.mark.parametrize("tag", [1, 2, 3, 0x55])  # ffmpeg gives all but the first the whole length
def test_a_half_copied_wav_of_any_format_is_noticed(tmp_path, tag):
    path = tmp_path / "a.wav"
    path.write_bytes(_wav_head(tag, 100, 400) + b"\1" * 100)
    assert cut_off_wav(path) == {"sec": 1.0, "whole_sec": 4.0}


@pytest.mark.parametrize("said", [100, 150, 0, 0x7FFFF000, 0x7FFFFFDB, 0xFFFFF000, 0xFFFFFFFF])
def test_only_a_length_that_was_written_counts(tmp_path, said):
    path = tmp_path / "a.wav"
    path.write_bytes(_wav_head(1, 100, said) + b"\1" * 100)
    assert cut_off_wav(path) is None
    path.write_bytes(b"not a wav" * 9)
    assert cut_off_wav(path) is None


def test_what_a_killed_import_left_goes_after_a_day(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    left = ["Anna.wav", f".Anna.wav.{'0a' * 8}.tmp", ".consolidate-0a1b2c3d.wav"]
    kept = ["Ben.wav", "taken.wav", ".Anna.wav.tmp", ".gitkeep", "notes.txt"]
    empty = ("Anna.wav", "taken.wav", ".gitkeep", "notes.txt")
    for name in (*left, *kept):
        (raw / name).write_bytes(b"" if name in empty else b"x")
        os.utime(raw / name, (0, 0))  # a copy has its source's age while it is written
    reserved = {"raw/taken.wav"}
    assert claim_raw_path(tmp_path, "Anna.wav", reserved).name == "Anna_2.wav"
    two_days_on = time.time() + 2 * 24 * 3600
    monkeypatch.setattr(media_store.time, "time", lambda: two_days_on)
    (raw / "Anna_2.wav").unlink()
    assert claim_raw_path(tmp_path, "Anna.wav", reserved).name == "Anna.wav"
    assert sorted(path.name for path in raw.iterdir()) == sorted(["Anna.wav", *kept])

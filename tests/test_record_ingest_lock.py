"""The ingest lock holds across processes, and a repeated final part leaves no parts (#5268)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.record import upload_lock
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadService, sha256_hex
from podcast_mcp.util.wav import pcm_wav_header

PCM = b"\x01\x02" * 24_000
SHA = sha256_hex(pcm_wav_header(len(PCM), 48_000) + PCM)
HOLDER = """
import sys
from pathlib import Path
from podcast_mcp.services.record.upload_lock import ingest_lock
with ingest_lock(Path(sys.argv[1]), "room1", "keeper", "p_aa"):
    print("held", flush=True)
    sys.stdin.readline()
"""


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    made = EpisodeProject.create("test_episode", str(tmp_path))
    made.ensure_dirs()
    save_project(made)
    return made


def _final(uploader: RecordUploadService) -> None:
    uploader.ingest_part(
        session_id="room1",
        take_index=0,
        participant_id="p_aa",
        segment_index=0,
        part_seq=0,
        data=PCM,
        digest=sha256_hex(PCM),
        file_sha256=SHA,
        final=True,
    )


def test_another_process_holding_the_lock_refuses_an_ingest(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upload_lock, "INGEST_LOCK_TIMEOUT_SEC", 0.2)
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(project.workspace_path())],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdin is not None
        assert holder.stdout.readline() == "held\n"
        with pytest.raises(RecordUploadError, match="upload in progress"):
            _final(RecordUploadService(project))
        holder.stdin.write("\n")
        holder.stdin.close()
        assert holder.wait(timeout=30) == 0
        _final(RecordUploadService(project))
    finally:
        holder.kill()
        holder.wait(timeout=30)


def test_a_repeated_final_part_leaves_no_part_files(project: EpisodeProject) -> None:
    uploader = RecordUploadService(project)
    _final(uploader)
    _final(uploader)
    uploads = project.workspace_path() / "artifacts" / "record" / "uploads"
    assert list(uploads.rglob("*.part")) == []


def test_a_resent_final_part_is_kept_while_the_stored_wav_is_missing(
    project: EpisodeProject,
) -> None:
    uploader = RecordUploadService(project)
    _final(uploader)
    uploader.acked_wav("room1", 0, "p_aa", 0).unlink()

    _final(uploader)

    uploads = project.workspace_path() / "artifacts" / "record" / "uploads"
    assert [path.read_bytes() for path in uploads.rglob("*.part")] == [PCM]

"""Tests proving services/record/* writes route through submit_system and LEGACY_RECORD_LANDING is gone (#3115)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from podcast_mcp.models import (
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.store import (
    ProjectStore,
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document_sync import SYSTEM_MUTATION, DocumentSyncService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_math import record_source_id
from podcast_mcp.services.record.service import (
    RecordSessionService,
    apply_record_ws_message,
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.track_choice import RecordTrackService
from podcast_mcp.services.record.upload import (
    KEEPER_SAMPLE_RATE,
    RecordUploadService,
    UploadPartOptions,
    sha256_hex,
)
from podcast_mcp.util.wav import pcm_wav_header


def _assert_system_row(row: dict[str, Any], *, label: str) -> None:
    assert row["type"] == SYSTEM_MUTATION
    assert row["client_id"] == "system:record"
    assert row["role"] == "agent"
    assert row["payload"] == {"label": label, "projection": "full"}
    audit = row["audit"]
    assert audit["actor_kind"] == "system"
    assert audit["outcome"] == "applied"
    assert audit["file_before"] != audit["file_after"]


def _seed(
    minimal_project: Path, sample_wav: Path, *, extra_track: bool = False
) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    if extra_track:
        proj.tracks.append(Track(id="cohost", label="Co-Host", role=TrackRole.DIALOGUE))
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _cmd(
    ctype: str, *, pid: str = "p_host", payload: dict[str, Any] | None = None, role: str = "host"
) -> RecordCommand:
    return RecordCommand.parse(
        command_type=ctype,
        payload=payload or {},
        client_id=f"c-{pid}",
        role=cast(Any, role),
        participant_id=pid,
        client_seq=next_record_client_seq(),
    )


def _consent_room(
    ws: ProjectWorkspace, room: dict[str, Any], *, guest_name: str = "Alex"
) -> tuple[RecordSessionService, str]:
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name=guest_name,
        client_id="rec-g1",
        connection_id="c-g1",
        capabilities=["join", "monitor", "comment"],
        client_seq=1,
    )
    guest = echo["participant_id"]
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id="rec-g1",
        role="guest",
        participant_id=guest,
        seq=2,
        capabilities=["join", "monitor", "comment"],
        connection_id="c-g1",
    )
    return svc, guest


def _ack_wav(
    uploader: RecordUploadService,
    *,
    session_id: str,
    take: int,
    pid: str,
    segment: int,
    sample_value: int = 100,
) -> str:
    pcm = int(sample_value).to_bytes(2, "little", signed=True) * (KEEPER_SAMPLE_RATE // 4)
    wav = pcm_wav_header(len(pcm)) + pcm
    file_digest = sha256_hex(wav)
    uploader.ingest_part(
        session_id=session_id,
        take_index=take,
        participant_id=pid,
        segment_index=segment,
        part_seq=0,
        data=pcm,
        digest=sha256_hex(pcm),
        file_sha256=file_digest,
        final=True,
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    return file_digest


def test_legacy_record_landing_grant_is_removed() -> None:
    assert not hasattr(WriteGrantKind, "LEGACY_RECORD_LANDING")
    assert "legacy_record_landing" not in {kind.value for kind in WriteGrantKind}


def test_record_land_and_discard_take_route_through_submit_system(
    minimal_project: Path, sample_wav: Path
) -> None:
    assert write_guard_mode() == "strict"
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack_wav(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
    )

    reset_write_counts_for_tests()
    landed = RecordLandingService(ws).land(align=lambda _p: None)
    assert len(landed["clips"]) == 1
    assert write_counts() == {"dispatcher": 1}

    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 1
    _assert_system_row(rows[0], label="Added Session 1")
    assert ws.project.history.entries[-1].operation == "record_land"

    reset_write_counts_for_tests()
    discarded = RecordLandingService(ws).delete_take(0)
    assert discarded["discarded_take"] == 0
    assert write_counts() == {"dispatcher": 1}

    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 2
    _assert_system_row(rows[1], label="discard take 0")
    assert ws.project.history.entries[-1].operation == "record_discard_take"


def test_record_stale_ack_rollback_and_media_repair_route_through_submit_system(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert write_guard_mode() == "strict"
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    sid = room["session_id"]
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack_wav(uploader, session_id=sid, take=0, pid=guest, segment=0, sample_value=100)

    source_id = record_source_id(sid, 0, guest, 0)
    real_commit = ProjectStore.commit
    raced = {"done": False}

    def commit_with_stale_ack(store: ProjectStore, project: Any) -> Path:
        out = real_commit(store, project)
        if not raced["done"] and any(src.id == source_id for src in project.sources):
            raced["done"] = True
            uploader._store.mark_file(
                session_id=sid,
                take_index=0,
                participant_id=guest,
                segment_index=0,
                file_sha256="f" * 64,
                byte_length=480,
            )
        return out

    monkeypatch.setattr(ProjectStore, "commit", commit_with_stale_ack)
    reset_write_counts_for_tests()
    landed = RecordLandingService(ws).land(align=lambda _p: None)
    assert landed["clips"] == []
    assert write_counts() == {"dispatcher": 2}

    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 2
    _assert_system_row(rows[0], label="Added Session 1")
    _assert_system_row(rows[1], label="record land stale ACK rollback")
    assert ws.project.history.entries[-1].operation == "record_land_rollback"

    # Now fail the rollback commit so _repoint_stale_media runs through submit_system too.
    monkeypatch.setattr(ProjectStore, "commit", real_commit)
    source_id_1 = record_source_id(sid, 0, guest, 1)
    _ack_wav(uploader, session_id=sid, take=0, pid=guest, segment=1, sample_value=200)
    raced_repair = {"done": False}
    fail_rollback = {"done": False}

    def commit_then_fail_rollback(store: ProjectStore, project: Any) -> Path:
        last_op = project.history.entries[-1].operation if project.history.entries else None
        if last_op == "record_land_rollback" and not fail_rollback["done"]:
            fail_rollback["done"] = True
            raise RuntimeError("simulated rollback commit failure")
        out = real_commit(store, project)
        if not raced_repair["done"] and any(src.id == source_id_1 for src in project.sources):
            raced_repair["done"] = True
            uploader._store.mark_file(
                session_id=sid,
                take_index=0,
                participant_id=guest,
                segment_index=1,
                file_sha256="e" * 64,
                byte_length=480,
            )
        return out

    monkeypatch.setattr(ProjectStore, "commit", commit_then_fail_rollback)
    before_seq = rows[-1]["server_seq"]
    reset_write_counts_for_tests()
    landed_repair = RecordLandingService(ws).land(align=lambda _p: None)
    assert landed_repair["clips"] == []
    assert landed_repair["deferred_rollbacks_pending"] == 1
    assert write_counts() == {"dispatcher": 2}

    new_rows = DocumentSyncService.open(minimal_project).store.commands_after(before_seq)
    assert len(new_rows) == 2
    _assert_system_row(new_rows[0], label="Added to Session 1")
    _assert_system_row(new_rows[1], label="record land media repair")
    assert ws.project.history.entries[-1].operation == "record_land_media_repair"


def test_record_track_choice_assign_staged_routes_through_submit_system(
    minimal_project: Path, sample_wav: Path
) -> None:
    assert write_guard_mode() == "strict"
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav, extra_track=True)
    room = ShareService(ws).create_record_room(target={"kind": "insert", "at_sec": 0.0})
    sid = room["session_id"]
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack_wav(
        RecordUploadService(ws.project),
        session_id=sid,
        take=0,
        pid=guest,
        segment=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    before_seq = DocumentSyncService.open(minimal_project).store.commands_after(0)[-1]["server_seq"]

    reset_write_counts_for_tests()
    moved = RecordTrackService(ws, sid).assign(guest, "cohost")
    assert moved["changed"] is True
    assert moved["track_id"] == "cohost"
    assert write_counts() == {"dispatcher": 1}

    new_rows = DocumentSyncService.open(minimal_project).store.commands_after(before_seq)
    assert len(new_rows) == 1
    _assert_system_row(new_rows[0], label="Moved Alex to Co-Host")
    assert ws.project.history.entries[-1].operation == "remap_session_track"


def test_gui_schemas_and_record_modules_import_without_starlette() -> None:
    """Importing gui.schemas and migrated record services must not pull in starlette."""
    probe = """
import sys

class _BlockStarlette:
    def find_spec(self, name, path, target=None):
        if name == "starlette" or name.startswith("starlette."):
            raise ModuleNotFoundError("No module named 'starlette'")
        return None

sys.meta_path.insert(0, _BlockStarlette())
import podcast_mcp.gui.schemas
import podcast_mcp.services.record.landing
import podcast_mcp.services.record.mutation
import podcast_mcp.services.record.track_choice
print("OK without starlette")
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert proc.stdout.strip() == "OK without starlette"

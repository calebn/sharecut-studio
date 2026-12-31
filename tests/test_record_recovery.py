"""Slice 1 of #5267: scoped recovery links, ended-session upload/landing, conflict guard, and authz."""

from __future__ import annotations

import json
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Clip
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_RECOVER,
    RECORD_ROLE_RECOVERY,
    ShareService,
    lookup_share,
    share_record_mint,
)
from podcast_mcp.services.collaboration.review_shares import (
    shares_path,
    sidecar_share,
    usable_share_tokens,
)
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.record import (
    CONFLICT_PARTIAL_ALREADY_PLACED,
    CONFLICT_SUGGESTION_CLOSED,
    HOST_PARTICIPANT_ID,
    RecordAuthzError,
    RecordLandingService,
    RecordSessionService,
    RecordUploadService,
    list_record_sessions,
)
from podcast_mcp.services.record import sessions as record_sessions
from podcast_mcp.services.record.commands import RecordCommand, authorize_record_command
from podcast_mcp.services.record.landing_math import (
    record_source_id,
    record_source_prefix,
    session_landed_before,
)
from podcast_mcp.services.record.service import apply_record_ws_message
from podcast_mcp.services.record.sessions import _summaries_path
from podcast_mcp.services.record.upload import KEEPER_SAMPLE_RATE, UploadPartOptions, sha256_hex
from podcast_mcp.util import host_platform
from podcast_mcp.util.wav import pcm_wav_header
from podcast_mcp.util.workspace_admission import (
    StaleWorkspaceError,
    WorkspaceBusyError,
    exclusive_relocation,
    project_ref,
)
from share_patches import patch_share
from test_record_landing import _ack, _cmd, _consent_room, _isolate, _seed


def _pcm_samples(n_samples: int, value: int = 1000) -> bytes:
    sample = int(value).to_bytes(2, "little", signed=True)
    return sample * n_samples


def _wav_bytes(pcm: bytes) -> bytes:
    return pcm_wav_header(len(pcm)) + pcm


def _setup_stopped_session(
    minimal_project,
    sample_wav,
    monkeypatch,
    *,
    target: str | dict | None = None,
    host_land: bool = True,
    num_takes: int = 1,
):
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room(target=target)
    svc, guest_pid = _consent_room(ws, room)
    for idx in range(num_takes):
        base = idx * 10_000
        svc.submit(_cmd("Start"), now_wall_ms=base)
        svc.submit(_cmd("Stop"), now_wall_ms=base + 3_000)
    if host_land:
        uploader = RecordUploadService(ws.project)
        for idx in range(num_takes):
            _ack(
                uploader,
                session_id=room["session_id"],
                take=idx,
                pid=HOST_PARTICIPANT_ID,
                segment=0,
                join_offset_ms=0,
            )
        RecordLandingService(ws, session_id=room["session_id"]).land(align=lambda _p: None)
    client = TestClient(create_app())
    return ws, room, svc, guest_pid, client


def _relocate_and_replace(ws):
    if not host_platform.current().is_posix:
        pytest.skip("The disposable rename keeps source SQLite handles open on POSIX")
    source = ws.project.workspace_path()
    target = source.with_name("moved-episode")
    replacement = source.with_name("other-episode")
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace.create(replacement, name="Other episode")
    ref = project_ref(ws.project)

    def move(*, timeout=0):
        with exclusive_relocation(ref, target, timeout=timeout):
            source.rename(target)
            replacement.rename(source)

    return move, target


def _competing_move_is_busy(move):
    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            worker.submit(move).result(timeout=15)
        except WorkspaceBusyError:
            return True
    return False


@pytest.mark.parametrize("entry_point", ["http", "direct"])
def test_land_retains_admission_through_origin_persistence_and_result(
    minimal_project, sample_wav, monkeypatch, entry_point
):
    ws, room, _service, _guest, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch, host_land=False
    )
    sid = room["session_id"]
    source = ws.project.workspace_path()
    move, destination = _relocate_and_replace(ws)
    _ack(
        RecordUploadService(ws.project),
        session_id=sid,
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
    )
    service = RecordLandingService(ws, session_id=sid)
    original = record_sessions.record_session_landed_origin_s
    collect_conflicts = RecordLandingService._collect_conflicts
    observations = []

    def persist_origin(project, session_id, origin):
        observations.append(("origin", _competing_move_is_busy(move)))
        original(project, session_id, origin)

    def collect_after_land(service, **filters):
        observations.append(("conflicts", _competing_move_is_busy(move)))
        return collect_conflicts(service, **filters)

    monkeypatch.setattr(record_sessions, "record_session_landed_origin_s", persist_origin)
    monkeypatch.setattr(RecordLandingService, "_collect_conflicts", collect_after_land)
    if entry_point == "http":
        response = client.post(f"/api/record/sessions/{sid}/land", json={"path": str(ws.path)})
        assert response.status_code == 200, response.text
    else:
        assert service.land_session(align=lambda _project: None)["session_id"] == sid
    assert observations == [("origin", True), ("conflicts", True)]
    assert json.loads(_summaries_path(source).read_text())[sid]["landed_origin_s"] == 0.0

    # The waveform job may still hold its own workspace lease after the response.
    move(timeout=15)
    with pytest.raises(StaleWorkspaceError):
        service.land_session()
    assert not _summaries_path(source).exists()
    assert json.loads(_summaries_path(destination).read_text())[sid]["landed_origin_s"] == 0.0


def test_recovery_link_retains_admission_through_publication(
    minimal_project, sample_wav, monkeypatch
):
    ws, room, _service, guest, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid = room["session_id"]
    source = ws.project.workspace_path()
    move, destination = _relocate_and_replace(ws)
    original = share_record_mint.create_share
    attempted = []

    def create_after_admission(project, **kwargs):
        attempted.append(_competing_move_is_busy(move))
        return original(project, **kwargs)

    patch_share(monkeypatch, "create_share", create_after_admission)
    response = client.post(
        f"/api/record/sessions/{sid}/recovery-link",
        json={"path": str(ws.path), "participant_id": guest},
    )
    assert response.status_code == 200, response.text
    link = response.json()["recovery_link"]
    assert attempted == [True]
    assert link["token"] in usable_share_tokens(ws.project)
    original_row = sidecar_share(source, link["id"])
    assert original_row is not None

    move(timeout=15)
    with pytest.raises(StaleWorkspaceError):
        ShareService(ws).revoke_record_recovery_link(session_id=sid, participant_id=guest)
    assert not shares_path(ProjectWorkspace.open(source / ws.path.name).project).exists()
    assert sidecar_share(destination, link["id"]) == original_row


def test_ended_room_recovery_resume_chunks_and_land_exact_audio(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid = room["session_id"]
    pcm_a = _pcm_samples(KEEPER_SAMPLE_RATE // 4, value=900)
    pcm_b = _pcm_samples(KEEPER_SAMPLE_RATE // 4, value=1400)
    full_pcm = pcm_a + pcm_b
    full_wav = _wav_bytes(full_pcm)
    file_hash = sha256_hex(full_wav)

    uploader = RecordUploadService(ws.project)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=0,
        part_seq=0,
        data=pcm_a,
        digest=sha256_hex(pcm_a),
        options=UploadPartOptions(expected_parts=2, join_offset_ms=0),
    )

    ShareService(ws).revoke_room(sid)
    assert RecordSessionService.active_session_id(ws.project) is None

    before_sessions = client.get("/api/record/sessions", params={"path": str(ws.path)})
    assert before_sessions.status_code == 200, before_sessions.text
    [s_row] = before_sessions.json()["sessions"]
    assert s_row["state"] == "ended"
    assert s_row["ended_at"] is not None
    guest_before = next(p for p in s_row["participants"] if p["participant_id"] == guest_pid)
    assert guest_before["recovery_status"] == "sending"
    assert guest_before["missing_takes"] == [0]
    assert guest_before["landed_takes"] == []
    assert guest_before["recovery_link"] is None

    r1 = client.post(
        f"/api/record/sessions/{sid}/recovery-link",
        json={"path": str(ws.path), "participant_id": guest_pid, "ttl_hours": 48},
    )
    assert r1.status_code == 200, r1.text
    link = r1.json()["recovery_link"]
    assert link["role"] == RECORD_ROLE_RECOVERY
    assert link["capabilities"] == [CAP_RECOVER]
    assert link["session_id"] == sid
    assert link["participant_id"] == guest_pid
    assert link["expires_at"] is not None

    r2 = client.post(
        f"/api/record/sessions/{sid}/recovery-link",
        json={"path": str(ws.path), "participant_id": guest_pid},
    )
    assert r2.status_code == 200
    assert r2.json()["recovery_link"]["token"] == link["token"]
    assert r2.json()["recovery_link"]["id"] == link["id"]

    assert RecordSessionService.active_session_id(ws.project) is None
    assert link["token"] in usable_share_tokens(ws.project)
    sidecar_rows = json.loads(shares_path(ws.project).read_text(encoding="utf-8"))
    rec_sidecar = next(row for row in sidecar_rows if row.get("id") == link["id"])
    assert rec_sidecar["participant_id"] == guest_pid
    assert "token" not in rec_sidecar
    assert "project_workspace" not in rec_sidecar

    token = link["token"]
    boot = client.get(f"/api/rec/{token}/bootstrap")
    assert boot.status_code == 200, boot.text
    boot_json = boot.json()
    assert boot_json["mode"] == "record_recovery"
    assert boot_json["kind"] == "record"
    assert boot_json["role"] == "recovery"
    assert boot_json["session_id"] == sid
    assert boot_json["participant_id"] == guest_pid
    assert boot_json["participant_name"] == "Ava"
    assert boot_json["build"] == {"capture": False, "monitor": False, "upload": True}
    assert [t["take_index"] for t in boot_json["takes"]] == [0]
    assert boot_json["uploads"]["segments"][0]["acked_parts"] == [0]
    assert "video_enabled" not in boot_json
    assert str(ws.project.workspace_dir) not in json.dumps(boot_json)
    assert HOST_PARTICIPANT_ID not in json.dumps(boot_json)

    headers = {"X-Record-Participant": guest_pid}
    status_res = client.get(f"/api/rec/{token}/upload", headers=headers)
    assert status_res.status_code == 200, status_res.text
    assert status_res.json()["segments"][0]["acked_parts"] == [0]

    replay0 = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(pcm_a),
            "expected_parts": 2,
        },
        headers=headers,
        content=pcm_a,
    )
    assert replay0.status_code == 200, replay0.text
    assert replay0.json()["acked"] is True
    assert replay0.json()["file_ack"] is False

    final_res = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 1,
            "sha256": sha256_hex(pcm_b),
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 2,
            "join_offset_ms": 0,
        },
        headers=headers,
        content=pcm_b,
    )
    assert final_res.status_code == 200, final_res.text
    final_json = final_res.json()
    assert final_json["file_ack"] is True
    assert final_json["landed"] is True
    assert final_json["land_failed"] is False
    assert len(final_json["clips"]) == 1

    dup_res = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 1,
            "sha256": sha256_hex(pcm_b),
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 2,
            "join_offset_ms": 0,
        },
        headers=headers,
        content=pcm_b,
    )
    assert dup_res.status_code == 200, dup_res.text
    assert dup_res.json()["newly_acked"] is False
    assert dup_res.json()["landed"] is True

    ws.reload()
    guest_src_id = record_source_id(sid, 0, guest_pid, 0)
    guest_clips = [c for c in ws.project.clips if c.source_id == guest_src_id]
    assert len(guest_clips) == 1
    src = ws.project.source_by_id(guest_src_id)
    assert src is not None
    landed_wav = (Path(ws.project.workspace_dir) / src.path).read_bytes()
    assert sha256_hex(landed_wav) == file_hash
    with wave.open(str(Path(ws.project.workspace_dir) / src.path), "rb") as wf:
        assert wf.readframes(wf.getnframes()) == full_pcm

    after_sessions = client.get("/api/record/sessions", params={"path": str(ws.path)}).json()[
        "sessions"
    ]
    guest_after = next(
        p for p in after_sessions[0]["participants"] if p["participant_id"] == guest_pid
    )
    assert guest_after["recovery_status"] == "received"
    assert guest_after["landed_takes"] == [0]
    assert guest_after["missing_takes"] == []
    assert guest_after["recovery_link"]["token"] == token


def test_recovery_succeeds_after_later_session_opens_without_touching_new_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room1, _svc1, guest1_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid1 = room1["session_id"]
    ShareService(ws).revoke_room(sid1)

    room2 = ShareService(ws).create_record_room()
    sid2 = room2["session_id"]
    assert RecordSessionService.active_session_id(ws.project) == sid2

    sessions_before = {s["session_id"]: s for s in list_record_sessions(ws.project)}
    assert sessions_before[sid1]["state"] == "ended"
    assert sessions_before[sid2]["state"] == "open"
    g1_row = next(
        p for p in sessions_before[sid1]["participants"] if p["participant_id"] == guest1_pid
    )
    assert g1_row["recovery_status"] == "incomplete"
    assert g1_row["missing_takes"] == [0]

    link_res = client.post(
        f"/api/record/sessions/{sid1}/recovery-link",
        json={"path": str(ws.path), "participant_id": guest1_pid},
    )
    assert link_res.status_code == 200, link_res.text
    token = link_res.json()["recovery_link"]["token"]

    assert RecordSessionService.active_session_id(ws.project) == sid2

    pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=700)
    wav = _wav_bytes(pcm)
    up = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(pcm),
            "file_sha256": sha256_hex(wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest1_pid},
        content=pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["landed"] is True

    ws.reload()
    assert any(c.source_id == record_source_id(sid1, 0, guest1_pid, 0) for c in ws.project.clips)
    assert RecordSessionService.active_session_id(ws.project) == sid2
    snap2 = RecordSessionService(ws.project, session_id=sid2).snapshot()
    assert snap2["session_id"] == sid2
    assert snap2["takes"] == []


def test_missing_guest_lands_cleanly_while_host_edits_other_tracks(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid = room["session_id"]
    ShareService(ws).revoke_room(sid)

    ws.reload()
    host_src_id = record_source_id(sid, 0, HOST_PARTICIPANT_ID, 0)
    host_clip = next(c for c in ws.project.clips if c.source_id == host_src_id)
    orig_host_id = host_clip.id

    def edit_host_track(project):
        clip = next(c for c in project.clips if c.id == orig_host_id)
        clip.source_start = 0.001
        clip.timeline_start = 5.5

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before host edit", "after host edit", edit_host_track)

    link = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=1200)
    wav = _wav_bytes(pcm)
    up = client.post(
        f"/api/rec/{link['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(pcm),
            "file_sha256": sha256_hex(wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest_pid},
        content=pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["landed"] is True

    ws.reload()
    host_after = next(c for c in ws.project.clips if c.id == orig_host_id)
    assert host_after.source_start == pytest.approx(0.001)
    assert host_after.timeline_start == pytest.approx(5.5)
    guest_clips = [
        c for c in ws.project.clips if c.source_id == record_source_id(sid, 0, guest_pid, 0)
    ]
    assert len(guest_clips) == 1


def test_partial_conflict_skip_then_explicit_add_and_replace_are_undoable(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid = room["session_id"]

    uploader = RecordUploadService(ws.project)
    partial_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 10, value=300)
    partial_wav = _wav_bytes(partial_pcm)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=0,
        part_seq=0,
        data=partial_pcm,
        digest=sha256_hex(partial_pcm),
        file_sha256=sha256_hex(partial_wav),
        final=True,
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    RecordLandingService(ws, session_id=sid).land(align=lambda _p: None)
    ws.reload()
    guest_src_0 = record_source_id(sid, 0, guest_pid, 0)
    partial_clip_id = next(c.id for c in ws.project.clips if c.source_id == guest_src_0)

    def trim_partial(project):
        clip = next(c for c in project.clips if c.id == partial_clip_id)
        clip.source_start = 0.02

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before trim partial", "after trim partial", trim_partial)
    ShareService(ws).revoke_room(sid)

    link = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    full_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=1500)
    full_wav = _wav_bytes(full_pcm)
    clips_before = [
        (c.id, c.track_id, c.source_id, c.source_start, c.source_end) for c in ws.project.clips
    ]

    res = client.post(
        f"/api/rec/{link['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 1,
            "part_seq": 0,
            "sha256": sha256_hex(full_pcm),
            "file_sha256": sha256_hex(full_wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest_pid},
        content=full_pcm,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["file_ack"] is True
    assert body["landed"] is False
    assert body["land_failed"] is True
    assert body["land_conflict_reason"] == CONFLICT_PARTIAL_ALREADY_PLACED

    ws.reload()
    clips_after_skip = [
        (c.id, c.track_id, c.source_id, c.source_start, c.source_end) for c in ws.project.clips
    ]
    assert clips_after_skip == clips_before

    [sess] = client.get("/api/record/sessions", params={"path": str(ws.path)}).json()["sessions"]
    g_info = next(p for p in sess["participants"] if p["participant_id"] == guest_pid)
    assert g_info["recovery_status"] == "needs_attention"
    assert g_info["land_failed_takes"] == [0]
    assert g_info["conflict_reason"] == CONFLICT_PARTIAL_ALREADY_PLACED

    skip_land = client.post(
        f"/api/record/sessions/{sid}/land",
        json={"path": str(ws.path), "conflict_mode": "skip", "participant_id": guest_pid},
    )
    assert skip_land.status_code == 200, skip_land.text
    assert skip_land.json()["clips"] == []
    assert skip_land.json()["conflicts"] == [
        {
            "take_index": 0,
            "participant_id": guest_pid,
            "segment_index": 1,
            "reason": CONFLICT_PARTIAL_ALREADY_PLACED,
        }
    ]

    add_land = client.post(
        f"/api/record/sessions/{sid}/land",
        json={
            "path": str(ws.path),
            "conflict_mode": "add",
            "participant_id": guest_pid,
            "take_index": 0,
        },
    )
    assert add_land.status_code == 200, add_land.text
    add_clips = add_land.json()["clips"]
    assert len(add_clips) == 1
    assert add_land.json()["conflicts"] == []
    ws.reload()
    still_partial = next(c for c in ws.project.clips if c.id == partial_clip_id)
    assert still_partial.source_start == pytest.approx(0.02)
    added_clip = next(c for c in ws.project.clips if c.id == add_clips[0]["clip_id"])
    assert added_clip.track_id != still_partial.track_id

    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    assert not any(c.id == add_clips[0]["clip_id"] for c in ws.project.clips)
    assert any(c.id == partial_clip_id for c in ws.project.clips)
    uploader.mark_land_failed(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=1,
        reason=CONFLICT_PARTIAL_ALREADY_PLACED,
    )

    replace_land = client.post(
        f"/api/record/sessions/{sid}/land",
        json={
            "path": str(ws.path),
            "conflict_mode": "replace",
            "participant_id": guest_pid,
            "take_index": 0,
        },
    )
    assert replace_land.status_code == 200, replace_land.text
    rep_clips = replace_land.json()["clips"]
    assert len(rep_clips) == 1
    ws.reload()
    assert not any(c.id == partial_clip_id for c in ws.project.clips)
    assert any(c.id == rep_clips[0]["clip_id"] for c in ws.project.clips)

    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    restored_partial = next(c for c in ws.project.clips if c.id == partial_clip_id)
    assert restored_partial.source_start == pytest.approx(0.02)
    assert not any(c.id == rep_clips[0]["clip_id"] for c in ws.project.clips)


def test_closed_staged_suggestion_conflict_skip_and_add(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project,
        sample_wav,
        monkeypatch,
        target={"kind": "insert", "at_sec": 0.0},
        host_land=True,
    )
    from podcast_mcp.services.document_sync import submit_host_command_result

    sid = room["session_id"]
    submit_host_command_result(ws.path, "AcceptSessionSuggestion", {"suggestion_id": f"ss-{sid}"})
    ShareService(ws).revoke_room(sid)

    link = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 4, value=800)
    wav = _wav_bytes(pcm)
    res = client.post(
        f"/api/rec/{link['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(pcm),
            "file_sha256": sha256_hex(wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest_pid},
        content=pcm,
    )
    assert res.status_code == 200, res.text
    assert res.json()["file_ack"] is True
    assert res.json()["landed"] is False
    assert res.json()["land_failed"] is True
    assert res.json()["land_conflict_reason"] == CONFLICT_SUGGESTION_CLOSED

    skip_res = client.post(
        f"/api/record/sessions/{sid}/land",
        json={"path": str(ws.path), "conflict_mode": "skip", "participant_id": guest_pid},
    )
    assert skip_res.status_code == 200, skip_res.text
    assert skip_res.json()["clips"] == []
    assert skip_res.json()["conflicts"] == [
        {
            "take_index": 0,
            "participant_id": guest_pid,
            "segment_index": 0,
            "reason": CONFLICT_SUGGESTION_CLOSED,
        }
    ]

    add_res = client.post(
        f"/api/record/sessions/{sid}/land",
        json={"path": str(ws.path), "conflict_mode": "add", "participant_id": guest_pid},
    )
    assert add_res.status_code == 200, add_res.text
    assert len(add_res.json()["clips"]) == 1
    assert add_res.json()["conflicts"] == []


def test_recovery_security_and_isolation_negative_cases(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch, num_takes=1
    )
    sid = room["session_id"]

    unconsented_echo, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="NoConsent",
        client_id="c-nc",
        connection_id="conn-nc",
        capabilities=["join", "monitor"],
    )
    unconsented_pid = unconsented_echo["participant_id"]
    svc.submit(
        RecordCommand.parse(
            command_type="Consent",
            payload={"accepted": False},
            client_id="c-nc",
            role="guest",
            participant_id=unconsented_pid,
            client_seq=2,
        ),
        capabilities=["join", "monitor"],
    )

    prod_echo, _ = svc.join(
        share_id=room["producer"]["id"],
        role="producer",
        display_name="Prod",
        client_id="c-prod",
        connection_id="conn-prod",
        capabilities=["monitor"],
    )
    prod_pid = prod_echo["participant_id"]

    removed_echo, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Kicked",
        client_id="c-kicked",
        connection_id="conn-kicked",
        capabilities=["join", "monitor"],
    )
    removed_pid = removed_echo["participant_id"]
    svc.submit(
        RecordCommand.parse(
            command_type="Consent",
            payload={"accepted": True},
            client_id="c-kicked",
            role="guest",
            participant_id=removed_pid,
            client_seq=2,
        ),
        capabilities=["join", "monitor"],
    )
    svc.submit(_cmd("Start"), now_wall_ms=10_000)
    svc.submit(_cmd("Stop"), now_wall_ms=12_000)
    after_remove = svc.submit(_cmd("RemoveParticipant", payload={"participant_id": removed_pid}))
    assert any(
        p["participant_id"] == removed_pid and p["removed"] for p in after_remove["participants"]
    )

    link_res = client.post(
        f"/api/record/sessions/{sid}/recovery-link",
        json={"path": str(ws.path), "participant_id": guest_pid},
    )
    assert link_res.status_code == 200, link_res.text
    token = link_res.json()["recovery_link"]["token"]

    parked = ShareService(ws).revoke_room(sid, restorable_for=10.0)
    assert token not in parked["revoked"]
    assert lookup_share(token, kind="record")["token"] == token
    restored = ShareService(ws).restore_room(sid)
    assert room["guest"]["token"] in restored["restored"]

    hard = ShareService(ws).revoke_room(sid)
    assert token not in hard["revoked"]
    assert lookup_share(token, kind="record")["token"] == token
    assert RecordSessionService.active_session_id(ws.project) is None

    for bad_pid in ("p_nobody", unconsented_pid, prod_pid, removed_pid):
        denied = client.post(
            f"/api/record/sessions/{sid}/recovery-link",
            json={"path": str(ws.path), "participant_id": bad_pid},
        )
        assert denied.status_code == 403, (bad_pid, denied.text)

    with client.websocket_connect(f"/api/rec/{token}/ws") as ws_conn:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws_conn.receive_text()
        assert exc_info.value.code == 4403

    for cmd_type in ("Join", "Leave", "Heartbeat", "Consent", "Comment", "Start"):
        with pytest.raises(RecordAuthzError):
            authorize_record_command(
                role="guest", capabilities=[CAP_RECOVER], command_type=cmd_type
            )

    pcm = _pcm_samples(120)
    wav = _wav_bytes(pcm)
    wrong_get = client.get(f"/api/rec/{token}/upload", headers={"X-Record-Participant": "p_other"})
    assert wrong_get.status_code == 403
    wrong_post = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(pcm),
            "file_sha256": sha256_hex(wav),
            "final": True,
            "expected_parts": 1,
        },
        headers={"X-Record-Participant": "p_other"},
        content=pcm,
    )
    assert wrong_post.status_code == 403

    bad_take = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 99,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(pcm),
            "file_sha256": sha256_hex(wav),
            "final": True,
            "expected_parts": 1,
        },
        headers={"X-Record-Participant": guest_pid},
        content=pcm,
    )
    assert bad_take.status_code == 403

    del_upload = client.delete(
        f"/api/rec/{token}/upload",
        params={"kind": "room_tone"},
        headers={"X-Record-Participant": guest_pid, "X-Record-Lease": "fake"},
    )
    assert del_upload.status_code == 403

    rev = client.delete(
        f"/api/record/sessions/{sid}/recovery-link/{guest_pid}",
        params={"path": str(ws.path)},
    )
    assert rev.status_code == 200, rev.text
    assert rev.json()["revoked"] == [token]
    assert client.get(f"/api/rec/{token}/bootstrap").status_code == 404
    assert (
        client.get(
            f"/api/rec/{token}/upload", headers={"X-Record-Participant": guest_pid}
        ).status_code
        == 404
    )

    fresh_link = ShareService(ws).create_record_recovery_link(
        session_id=sid, participant_id=guest_pid, ttl_hours=1
    )
    expired_token = fresh_link["token"]
    past = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    reg = get_share_registry()
    active_row = reg.get_active(expired_token)
    assert active_row is not None
    reg.upsert_active_metadata({**active_row, "expires_at": past})
    assert client.get(f"/api/rec/{expired_token}/bootstrap").status_code == 404
    assert (
        client.get(
            f"/api/rec/{expired_token}/upload", headers={"X-Record-Participant": guest_pid}
        ).status_code
        == 404
    )


def test_recovery_links_are_excluded_from_host_shares_list(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid = room["session_id"]
    ShareService(ws).revoke_room(sid)

    minted = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    token = minted["token"]

    presented = ShareService(ws).list_presented()
    assert all(row.get("token") != token for row in presented)
    assert all(row.get("record_role") != RECORD_ROLE_RECOVERY for row in presented)

    res = client.get("/api/shares", params={"path": str(ws.path)})
    assert res.status_code == 200, res.text
    shares = res.json()["shares"]
    assert all(row.get("token") != token for row in shares)
    assert all(row.get("record_role") != RECORD_ROLE_RECOVERY for row in shares)

    sessions = client.get("/api/record/sessions", params={"path": str(ws.path)}).json()["sessions"]
    guest_row = next(p for p in sessions[0]["participants"] if p["participant_id"] == guest_pid)
    assert guest_row["recovery_link"]["token"] == token


def test_non_overlapping_late_segment_lands_without_conflict_and_preserves_trimmed_earlier_segment(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid = room["session_id"]
    uploader = RecordUploadService(ws.project)
    seg0_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=500)
    seg0_wav = _wav_bytes(seg0_pcm)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=0,
        part_seq=0,
        data=seg0_pcm,
        digest=sha256_hex(seg0_pcm),
        final=True,
        file_sha256=sha256_hex(seg0_wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    RecordLandingService(ws, session_id=sid).land(align=lambda _p: None)
    ShareService(ws).revoke_room(sid)

    seg0_src = record_source_id(sid, 0, guest_pid, 0)

    def trim_seg0(project):
        next(c for c in project.clips if c.source_id == seg0_src).source_start = 0.1

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before trim seg0", "after trim seg0", trim_seg0)

    minted = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    seg1_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=1200)
    seg1_wav = _wav_bytes(seg1_pcm)
    up = client.post(
        f"/api/rec/{minted['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 1,
            "part_seq": 0,
            "sha256": sha256_hex(seg1_pcm),
            "file_sha256": sha256_hex(seg1_wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 1_000,
        },
        headers={"X-Record-Participant": guest_pid},
        content=seg1_pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["landed"] is True
    assert up.json()["land_failed"] is False

    ws.reload()
    seg1_src = record_source_id(sid, 0, guest_pid, 1)
    seg0_after = [c for c in ws.project.clips if c.source_id == seg0_src]
    seg1_after = [c for c in ws.project.clips if c.source_id == seg1_src]
    assert len(seg0_after) == 1
    assert seg0_after[0].source_start == pytest.approx(0.1)
    assert len(seg1_after) == 1
    assert seg1_after[0].timeline_start == pytest.approx(
        seg0_after[0].timeline_start + 1.0, abs=0.01
    )


def test_multi_segment_replace_lands_all_pending_segments_and_preserves_non_overlapping_clips(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    sid = room["session_id"]
    uploader = RecordUploadService(ws.project)
    seg0_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=400)
    seg0_wav = _wav_bytes(seg0_pcm)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=0,
        part_seq=0,
        data=seg0_pcm,
        digest=sha256_hex(seg0_pcm),
        final=True,
        file_sha256=sha256_hex(seg0_wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    seg3_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=450)
    seg3_wav = _wav_bytes(seg3_pcm)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=3,
        part_seq=0,
        data=seg3_pcm,
        digest=sha256_hex(seg3_pcm),
        final=True,
        file_sha256=sha256_hex(seg3_wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=2_000),
    )
    RecordLandingService(ws, session_id=sid).land(align=lambda _p: None)
    ShareService(ws).revoke_room(sid)

    seg0_src = record_source_id(sid, 0, guest_pid, 0)
    seg3_src = record_source_id(sid, 0, guest_pid, 3)

    def trim_both(project):
        next(c for c in project.clips if c.source_id == seg0_src).source_start = 0.1
        next(c for c in project.clips if c.source_id == seg3_src).source_start = 0.15

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before trim seg0 and seg3", "after trim seg0 and seg3", trim_both)

    seg1_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=900)
    seg1_wav = _wav_bytes(seg1_pcm)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=1,
        part_seq=0,
        data=seg1_pcm,
        digest=sha256_hex(seg1_pcm),
        final=True,
        file_sha256=sha256_hex(seg1_wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    seg2_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=1100)
    seg2_wav = _wav_bytes(seg2_pcm)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=2,
        part_seq=0,
        data=seg2_pcm,
        digest=sha256_hex(seg2_pcm),
        final=True,
        file_sha256=sha256_hex(seg2_wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )

    rep = client.post(
        f"/api/record/sessions/{sid}/land",
        json={"path": str(ws.path), "conflict_mode": "replace", "participant_id": guest_pid},
    )
    assert rep.status_code == 200, rep.text
    body = rep.json()
    assert body["conflicts"] == []
    assert sorted(c["segment_index"] for c in body["clips"]) == [1, 2]

    ws.reload()
    guest_sources = sorted(
        c.source_id
        for c in ws.project.clips
        if (c.source_id or "").startswith(f"{record_source_prefix(sid)}0-{guest_pid}-")
    )
    assert guest_sources == [
        record_source_id(sid, 0, guest_pid, 1),
        record_source_id(sid, 0, guest_pid, 2),
        seg3_src,
    ]
    seg3_clip = next(c for c in ws.project.clips if c.source_id == seg3_src)
    assert seg3_clip.source_start == pytest.approx(0.15)
    seg_rows = {
        int(r["segment_index"]): r
        for r in uploader.status(session_id=sid)["segments"]
        if r["participant_id"] == guest_pid
    }
    assert seg_rows[1]["landed"] is True
    assert seg_rows[1]["land_failed"] is False
    assert seg_rows[2]["landed"] is True
    assert seg_rows[2]["land_failed"] is False


def test_segment_level_recovery_status_for_paused_resumed_take_and_unrecorded_host(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    sid = room["session_id"]
    svc, guest_pid = _consent_room(ws, room)
    base_ms = (
        max(
            (int(p.get("consented_wall_ms") or 0) for p in svc.snapshot()["participants"]),
            default=0,
        )
        + 1_000
    )
    svc.submit(_cmd("Start"), now_wall_ms=base_ms)
    svc.submit(_cmd("Pause"), now_wall_ms=base_ms + 1_000)
    svc.submit(_cmd("Resume"), now_wall_ms=base_ms + 2_000)
    svc.submit(_cmd("Stop"), now_wall_ms=base_ms + 3_000)

    uploader = RecordUploadService(ws.project)
    seg0_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=600)
    seg0_wav = _wav_bytes(seg0_pcm)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest_pid,
        segment_index=0,
        part_seq=0,
        data=seg0_pcm,
        digest=sha256_hex(seg0_pcm),
        final=True,
        file_sha256=sha256_hex(seg0_wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    RecordLandingService(ws, session_id=sid).land(align=lambda _p: None)
    ShareService(ws).revoke_room(sid)
    ShareService(ws).create_record_room()

    client = TestClient(create_app())
    sessions = {
        s["session_id"]: s
        for s in client.get("/api/record/sessions", params={"path": str(ws.path)}).json()[
            "sessions"
        ]
    }
    people = {p["participant_id"]: p for p in sessions[sid]["participants"]}
    assert people[guest_pid]["recovery_status"] == "incomplete"
    assert people[guest_pid]["missing_takes"] == [0]
    assert people[guest_pid]["landed_takes"] == []
    assert people[HOST_PARTICIPANT_ID]["recovery_status"] == "received"
    assert people[HOST_PARTICIPANT_ID]["missing_takes"] == []

    minted = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    seg1_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=800)
    seg1_wav = _wav_bytes(seg1_pcm)
    up = client.post(
        f"/api/rec/{minted['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 1,
            "part_seq": 0,
            "sha256": sha256_hex(seg1_pcm),
            "file_sha256": sha256_hex(seg1_wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 2_000,
        },
        headers={"X-Record-Participant": guest_pid},
        content=seg1_pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["landed"] is True

    after = {
        s["session_id"]: s
        for s in client.get("/api/record/sessions", params={"path": str(ws.path)}).json()[
            "sessions"
        ]
    }
    guest_after = next(p for p in after[sid]["participants"] if p["participant_id"] == guest_pid)
    assert guest_after["recovery_status"] == "received"
    assert guest_after["landed_takes"] == [0]
    assert guest_after["missing_takes"] == []


def test_a_take_the_guest_reported_no_audio_for_reads_not_recorded_not_received(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """A consented guest whose device opened no segment for a take never reads Received (#5675)."""
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    sid = room["session_id"]
    svc, guest_pid = _consent_room(ws, room)
    base_ms = (
        max(
            (int(p.get("consented_wall_ms") or 0) for p in svc.snapshot()["participants"]),
            default=0,
        )
        + 1_000
    )
    svc.submit(_cmd("Start"), now_wall_ms=base_ms)
    svc.submit(_cmd("Stop"), now_wall_ms=base_ms + 3_000)
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "SegmentReport",
            "payload": {"take_index": 0, "segments": 0, "final": True},
            "client_seq": 9,
        },
        client_id="rec-guest",
        role="guest",
        participant_id=guest_pid,
        seq=9,
        capabilities=["join", "monitor"],
        connection_id="c1",
    )
    ShareService(ws).revoke_room(sid)

    client = TestClient(create_app())
    sessions = {
        s["session_id"]: s
        for s in client.get("/api/record/sessions", params={"path": str(ws.path)}).json()[
            "sessions"
        ]
    }
    guest = next(p for p in sessions[sid]["participants"] if p["participant_id"] == guest_pid)
    assert guest["recovery_status"] == "not_recorded"
    assert guest["not_recorded_takes"] == [0]
    assert guest["missing_takes"] == []
    assert guest["landed_takes"] == []
    host = next(
        p for p in sessions[sid]["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID
    )
    assert host["recovery_status"] == "received"
    assert host["not_recorded_takes"] == []

    # The report may come from a browser that did not record: audio that arrives
    # later, here through the guest's recovery link, still reads received.
    minted = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=700)
    wav = _wav_bytes(pcm)
    up = client.post(
        f"/api/rec/{minted['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(pcm),
            "file_sha256": sha256_hex(wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest_pid},
        content=pcm,
    )
    assert up.status_code == 200, up.text
    after = {
        s["session_id"]: s
        for s in client.get("/api/record/sessions", params={"path": str(ws.path)}).json()[
            "sessions"
        ]
    }
    guest_after = next(p for p in after[sid]["participants"] if p["participant_id"] == guest_pid)
    assert guest_after["recovery_status"] == "received"
    assert guest_after["not_recorded_takes"] == []
    assert guest_after["landed_takes"] == [0]


def _land_host_wav(ws, session_id: str, duration_sec: float, *, take_index: int = 0) -> None:
    pcm = _pcm_samples(int(KEEPER_SAMPLE_RATE * duration_sec), value=300)
    wav = _wav_bytes(pcm)
    RecordUploadService(ws.project).ingest_part(
        session_id=session_id,
        take_index=take_index,
        participant_id=HOST_PARTICIPANT_ID,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=sha256_hex(pcm),
        final=True,
        file_sha256=sha256_hex(wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    RecordLandingService(ws, session_id=session_id).land(align=lambda _p: None)


def _add_outro_clip(ws, *, start_s: float = 9.0, duration_s: float = 3.0) -> None:
    def add_clip(project):
        track = project.tracks[0]
        src = project.sources[0]
        project.clips.append(
            Clip(
                id="outro-clip",
                track_id=track.id,
                source_id=src.id,
                source_start=0.0,
                source_end=duration_s,
                timeline_start=start_s,
            )
        )

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before add outro", "after add outro", add_clip)


def test_end_target_late_recovery_stays_aligned_after_session_2_and_outro_clip(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room1, svc1, guest1_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch, host_land=False
    )
    sid1 = room1["session_id"]
    _land_host_wav(ws, sid1, 3.0)
    svc1.submit(
        _cmd(
            "Comment",
            payload={
                "id": "live-marker-1",
                "take_index": 0,
                "recording_ms": 1_500,
                "pressed_ago_ms": 1_600,
                "body": "Late recovery marker",
            },
        ),
        now_wall_ms=3_100,
    )
    ShareService(ws).revoke_room(sid1)
    _add_outro_clip(ws, start_s=9.0, duration_s=3.0)

    comment_land = client.post(
        f"/api/record/sessions/{sid1}/land",
        json={"path": str(ws.path)},
    )
    assert comment_land.status_code == 200, comment_land.text
    ws.reload()
    marker = next(c for c in ws.project.comments if c.id == "live-marker-1")
    assert marker.timeline_start == pytest.approx(1.5)

    room2 = ShareService(ws).create_record_room()
    sid2 = room2["session_id"]
    svc2, _guest2_pid = _consent_room(ws, room2)
    svc2.submit(_cmd("Start"), now_wall_ms=10_000)
    svc2.submit(_cmd("Stop"), now_wall_ms=12_000)
    _land_host_wav(ws, sid2, 2.0)

    ws.reload()
    s2_clip = next(
        c
        for c in ws.project.clips
        if c.source_id == record_source_id(sid2, 0, HOST_PARTICIPANT_ID, 0)
    )
    assert s2_clip.timeline_start == pytest.approx(14.0)

    minted = ShareService(ws).create_record_recovery_link(
        session_id=sid1, participant_id=guest1_pid
    )
    g1_pcm = _pcm_samples(KEEPER_SAMPLE_RATE, value=900)
    g1_wav = _wav_bytes(g1_pcm)
    up = client.post(
        f"/api/rec/{minted['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(g1_pcm),
            "file_sha256": sha256_hex(g1_wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest1_pid},
        content=g1_pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["landed"] is True

    ws.reload()
    g1_clip = next(
        c for c in ws.project.clips if c.source_id == record_source_id(sid1, 0, guest1_pid, 0)
    )
    assert g1_clip.timeline_start == pytest.approx(0.0)


def test_partial_conflict_guard_still_triggers_after_session_2_lands(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room1, _svc1, guest1_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch, host_land=False
    )
    sid1 = room1["session_id"]
    _land_host_wav(ws, sid1, 3.0)

    uploader = RecordUploadService(ws.project)
    seg0_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=400)
    seg0_wav = _wav_bytes(seg0_pcm)
    uploader.ingest_part(
        session_id=sid1,
        take_index=0,
        participant_id=guest1_pid,
        segment_index=0,
        part_seq=0,
        data=seg0_pcm,
        digest=sha256_hex(seg0_pcm),
        final=True,
        file_sha256=sha256_hex(seg0_wav),
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    RecordLandingService(ws, session_id=sid1).land(align=lambda _p: None)

    seg0_src = record_source_id(sid1, 0, guest1_pid, 0)

    def trim_seg0(project):
        next(c for c in project.clips if c.source_id == seg0_src).source_start = 0.1

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before trim seg0", "after trim seg0", trim_seg0)
    ShareService(ws).revoke_room(sid1)

    room2 = ShareService(ws).create_record_room()
    sid2 = room2["session_id"]
    svc2, _guest2_pid = _consent_room(ws, room2)
    svc2.submit(_cmd("Start"), now_wall_ms=10_000)
    svc2.submit(_cmd("Stop"), now_wall_ms=12_000)
    _land_host_wav(ws, sid2, 2.0)

    minted = ShareService(ws).create_record_recovery_link(
        session_id=sid1, participant_id=guest1_pid
    )
    seg1_pcm = _pcm_samples(KEEPER_SAMPLE_RATE // 2, value=1100)
    seg1_wav = _wav_bytes(seg1_pcm)
    up = client.post(
        f"/api/rec/{minted['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 1,
            "part_seq": 0,
            "sha256": sha256_hex(seg1_pcm),
            "file_sha256": sha256_hex(seg1_wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest1_pid},
        content=seg1_pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["file_ack"] is True
    assert up.json()["landed"] is False
    assert up.json()["land_failed"] is True
    assert up.json()["land_conflict_reason"] == CONFLICT_PARTIAL_ALREADY_PLACED

    rep = client.post(
        f"/api/record/sessions/{sid1}/land",
        json={"path": str(ws.path), "conflict_mode": "replace", "participant_id": guest1_pid},
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["conflicts"] == []

    ws.reload()
    seg1_src = record_source_id(sid1, 0, guest1_pid, 1)
    assert not any(c.source_id == seg0_src for c in ws.project.clips)
    seg1_clip = next(c for c in ws.project.clips if c.source_id == seg1_src)
    assert seg1_clip.timeline_start == pytest.approx(0.0)
    s2_clip = next(
        c
        for c in ws.project.clips
        if c.source_id == record_source_id(sid2, 0, HOST_PARTICIPANT_ID, 0)
    )
    assert s2_clip.timeline_start == pytest.approx(5.0)
    assert s2_clip.timeline_end == pytest.approx(7.0)


def test_legacy_fallback_aligns_end_target_recovery_without_stored_landed_origin(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room1, _svc1, guest1_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch, host_land=False
    )
    sid1 = room1["session_id"]
    _land_host_wav(ws, sid1, 3.0)
    ShareService(ws).revoke_room(sid1)

    room2 = ShareService(ws).create_record_room()
    sid2 = room2["session_id"]
    svc2, _guest2_pid = _consent_room(ws, room2)
    svc2.submit(_cmd("Start"), now_wall_ms=10_000)
    svc2.submit(_cmd("Stop"), now_wall_ms=12_000)
    _land_host_wav(ws, sid2, 2.0)
    _add_outro_clip(ws, start_s=9.0, duration_s=3.0)

    summary_file = _summaries_path(ws.project.workspace_path())
    raw_summaries = json.loads(summary_file.read_text(encoding="utf-8"))
    assert raw_summaries[sid1].pop("landed_origin_s", None) == pytest.approx(0.0)
    summary_file.write_text(json.dumps(raw_summaries), encoding="utf-8")

    minted = ShareService(ws).create_record_recovery_link(
        session_id=sid1, participant_id=guest1_pid
    )
    g1_pcm = _pcm_samples(KEEPER_SAMPLE_RATE, value=850)
    g1_wav = _wav_bytes(g1_pcm)
    up = client.post(
        f"/api/rec/{minted['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(g1_pcm),
            "file_sha256": sha256_hex(g1_wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest1_pid},
        content=g1_pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["landed"] is True

    ws.reload()
    g1_clip = next(
        c for c in ws.project.clips if c.source_id == record_source_id(sid1, 0, guest1_pid, 0)
    )
    assert g1_clip.timeline_start == pytest.approx(0.0)


def test_undo_first_land_recomputes_end_origin_after_session_2(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room1, _svc1, guest1_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch, host_land=False
    )
    sid1 = room1["session_id"]
    _land_host_wav(ws, sid1, 3.0)
    ShareService(ws).revoke_room(sid1)

    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    assert session_landed_before(ws.project, sid1) is False

    room2 = ShareService(ws).create_record_room()
    sid2 = room2["session_id"]
    svc2, _guest2_pid = _consent_room(ws, room2)
    svc2.submit(_cmd("Start"), now_wall_ms=10_000)
    svc2.submit(_cmd("Stop"), now_wall_ms=12_000)
    _land_host_wav(ws, sid2, 2.0)

    ws.reload()
    s2_clip = next(
        c
        for c in ws.project.clips
        if c.source_id == record_source_id(sid2, 0, HOST_PARTICIPANT_ID, 0)
    )
    assert s2_clip.timeline_start == pytest.approx(0.0)
    assert s2_clip.timeline_end == pytest.approx(2.0)

    minted = ShareService(ws).create_record_recovery_link(
        session_id=sid1, participant_id=guest1_pid
    )
    g1_pcm = _pcm_samples(KEEPER_SAMPLE_RATE, value=750)
    g1_wav = _wav_bytes(g1_pcm)
    up = client.post(
        f"/api/rec/{minted['token']}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": sha256_hex(g1_pcm),
            "file_sha256": sha256_hex(g1_wav),
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": guest1_pid},
        content=g1_pcm,
    )
    assert up.status_code == 200, up.text
    assert up.json()["landed"] is True

    ws.reload()
    g1_clip = next(
        c for c in ws.project.clips if c.source_id == record_source_id(sid1, 0, guest1_pid, 0)
    )
    assert g1_clip.timeline_start == pytest.approx(4.0)


def test_recovery_bootstrap_reports_owed_segments_for_paused_take(
    minimal_project, sample_wav, monkeypatch
):
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    sid = room["session_id"]
    svc, guest_pid = _consent_room(ws, room)
    base = int(time.time() * 1000) + 1_000
    svc.submit(_cmd("Start"), now_wall_ms=base)
    svc.submit(_cmd("Pause"), now_wall_ms=base + 1_000)
    svc.submit(_cmd("Resume"), now_wall_ms=base + 2_000)
    svc.submit(_cmd("Stop"), now_wall_ms=base + 4_000)

    ShareService(ws).revoke_room(sid)
    minted = ShareService(ws).create_record_recovery_link(session_id=sid, participant_id=guest_pid)
    client = TestClient(create_app())
    boot = client.get(f"/api/rec/{minted['token']}/bootstrap")
    assert boot.status_code == 200, boot.text
    payload = boot.json()
    assert payload["mode"] == "record_recovery"
    assert len(payload["takes"]) == 1
    assert payload["takes"][0]["take_index"] == 0
    assert payload["takes"][0]["owed_segments"] == 2
    # The guest consented before Start, so the whole take is theirs to hold.
    assert payload["takes"][0]["consent_lead_ms"] == 0
    assert payload["takes"][0]["declined_spans"] == []


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (None, None),
        ("https://Upload.Example.com:443", {"broker_origin": "https://upload.example.com"}),
        ("http://upload.example.com", None),
    ],
)
def test_bootstrap_names_the_upload_service_only_on_recovery_links_when_configured(
    minimal_project, sample_wav, monkeypatch, configured, expected
):
    monkeypatch.delenv("PODCAST_GUEST_INBOX_ORIGIN", raising=False)
    ws, room, _svc, guest_pid, client = _setup_stopped_session(
        minimal_project, sample_wav, monkeypatch
    )
    token = ShareService(ws).create_record_recovery_link(
        session_id=room["session_id"], participant_id=guest_pid
    )["token"]
    without = client.get(f"/api/rec/{token}/bootstrap")
    assert without.status_code == 200
    assert "inbox" not in without.json()

    if configured is not None:
        monkeypatch.setenv("PODCAST_GUEST_INBOX_ORIGIN", configured)
    recovery = client.get(f"/api/rec/{token}/bootstrap")
    assert recovery.status_code == 200
    body = recovery.json()
    assert body.pop("inbox", None) == expected
    assert body == without.json()
    live = client.get(f"/api/rec/{room['guest']['token']}/bootstrap")
    assert "inbox" not in live.json()

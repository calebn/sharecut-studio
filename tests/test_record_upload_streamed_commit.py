"""Streamed download_object_to_file direct-upload commit and file-backed ingest tests."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_record_upload_direct import (
    _consented_take,
    _FakeMemoryStore,
    _pcm_part,
    _seed_premix,
)

import podcast_mcp.gui.routes.record_upload_direct as upload_direct_route
from podcast_mcp.models import load_project, record_artifacts_dir
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.services.media import DownloadBusy, streamed_download
from podcast_mcp.services.record import (
    RecordCommand,
    RecordSessionService,
    RecordUploadError,
    RecordUploadService,
    StreamedPartSpec,
    direct_upload_object_key,
    ingest_part_from_file,
    sha256_hex,
)
from podcast_mcp.services.record.service import (
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.util.object_store import RangeRejectedError
from podcast_mcp.util.wav import pcm_wav_header


def _setup_direct_session(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ProjectWorkspace, Mapping[str, Any], str, str, _FakeMemoryStore, TestClient]:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, lease = _consented_take(ws, room)
    store = _FakeMemoryStore()
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "ok")
    return ws, room, pid, lease, store, TestClient(upload_direct_route_app())


def upload_direct_route_app() -> Any:
    from podcast_mcp.gui.server import create_app

    return create_app()


def test_direct_commit_streams_multi_range_and_deletes_only_after_ack(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, room, pid, lease, store, client = _setup_direct_session(
        minimal_project, sample_wav, monkeypatch
    )
    monkeypatch.setattr(streamed_download, "RANGE_BYTES", 64)
    part, digest = _pcm_part(200)
    full_wav = pcm_wav_header(len(part)) + part
    file_hash = sha256_hex(full_wav)
    key = direct_upload_object_key(room["session_id"], "keeper", pid, 0, 0, 0, digest)
    store.objects[key] = part

    events: list[str] = []
    real_ingest = upload_direct_route.ingest_part_from_file
    real_delete = store.delete_object

    def tracked_ingest(*args: Any, **kwargs: Any) -> Any:
        events.append("ingest_start")
        assert key in store.objects
        res = real_ingest(*args, **kwargs)
        events.append("ingest_done")
        return res

    def tracked_delete(object_key: str) -> None:
        events.append("delete")
        real_delete(object_key)

    monkeypatch.setattr(upload_direct_route, "ingest_part_from_file", tracked_ingest)
    store.delete_object = tracked_delete  # type: ignore[method-assign]

    res = client.post(
        f"/api/rec/{room['guest']['token']}/upload/commit",
        json={
            "object_key": key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["file_ack"] is True
    assert payload["landed"] is True
    assert events == ["ingest_start", "ingest_done", "delete"]
    assert store.download_calls == []
    assert len(store.range_calls) == 4  # 200 bytes across 64-byte ranges -> 4 ranged reads
    assert key not in store.objects
    staging_dir = record_artifacts_dir(ws.project.workspace_dir) / "direct_staging"
    assert not staging_dir.exists() or list(staging_dir.iterdir()) == []


def test_direct_commit_disk_full_returns_507_and_preserves_staged_object_for_resume(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, room, pid, lease, store, client = _setup_direct_session(
        minimal_project, sample_wav, monkeypatch
    )
    part, digest = _pcm_part(128)
    full_wav = pcm_wav_header(len(part)) + part
    file_hash = sha256_hex(full_wav)
    key = direct_upload_object_key(room["session_id"], "keeper", pid, 0, 0, 0, digest)
    store.objects[key] = part
    before_project = load_project(minimal_project).model_dump(mode="json")

    monkeypatch.setattr(streamed_download.shutil, "disk_usage", lambda _p: SimpleNamespace(free=0))
    paused = client.post(
        f"/api/rec/{room['guest']['token']}/upload/commit",
        json={
            "object_key": key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
    )
    assert paused.status_code == 507
    assert paused.headers["x-sharecut-error-code"] == "disk_full"
    assert store.download_calls == []
    assert key in store.objects
    assert store.deleted == []
    assert load_project(minimal_project).model_dump(mode="json") == before_project
    staging_dir = record_artifacts_dir(ws.project.workspace_dir) / "direct_staging"
    assert not staging_dir.exists() or list(staging_dir.iterdir()) == []

    # After space is freed, re-committing the preserved staged object succeeds cleanly.
    monkeypatch.setattr(
        streamed_download.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1 << 40)
    )
    resumed = client.post(
        f"/api/rec/{room['guest']['token']}/upload/commit",
        json={
            "object_key": key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
    )
    assert resumed.status_code == 200
    assert resumed.json()["landed"] is True
    assert key not in store.objects


def test_direct_commit_revoked_consent_mid_download_leaves_project_and_staging_clean(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, room, pid, lease, store, client = _setup_direct_session(
        minimal_project, sample_wav, monkeypatch
    )
    part, digest = _pcm_part(96)
    file_hash = sha256_hex(pcm_wav_header(len(part)) + part)
    key = direct_upload_object_key(room["session_id"], "room_tone", pid, 0, 0, 0, digest)
    store.objects[key] = part
    real_get_range = store.get_range

    def revoke_during_range(*args: Any, **kwargs: Any) -> Any:
        svc = RecordSessionService(ws.project, session_id=room["session_id"])
        svc.submit(
            RecordCommand.parse(
                command_type="Consent",
                payload={"accepted": False, "display_name": "Ava"},
                client_id="Ava",
                role="guest",
                participant_id=pid,
                client_seq=next_record_client_seq(),
            ),
            capabilities=["join", "monitor"],
        )
        return real_get_range(*args, **kwargs)

    store.get_range = revoke_during_range  # type: ignore[method-assign]
    before_project = load_project(minimal_project).model_dump(mode="json")
    refused = client.post(
        f"/api/rec/{room['guest']['token']}/upload/commit",
        json={
            "object_key": key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "kind": "room_tone",
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
    )
    assert refused.status_code == 403
    assert refused.headers["x-sharecut-error-code"] == "record_consent_required"
    assert store.deleted == []
    assert key in store.objects
    assert load_project(minimal_project).model_dump(mode="json") == before_project
    staging_dir = record_artifacts_dir(ws.project.workspace_dir) / "direct_staging"
    assert not staging_dir.exists() or list(staging_dir.iterdir()) == []


def test_direct_commit_range_failed_and_busy_map_cleanly_preserving_staged_object(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ws, room, pid, lease, store, client = _setup_direct_session(
        minimal_project, sample_wav, monkeypatch
    )
    part, digest = _pcm_part(80)
    file_hash = sha256_hex(pcm_wav_header(len(part)) + part)
    key = direct_upload_object_key(room["session_id"], "keeper", pid, 0, 0, 0, digest)
    store.objects[key] = part
    body = {
        "object_key": key,
        "take_index": 0,
        "segment_index": 0,
        "part_seq": 0,
        "sha256": digest,
        "file_sha256": file_hash,
        "final": True,
        "expected_parts": 1,
    }
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}

    def fail_range(*_args: Any, **_kwargs: Any) -> Any:
        raise RangeRejectedError("403 forbidden")

    store.get_range = fail_range  # type: ignore[method-assign]
    r502 = client.post(
        f"/api/rec/{room['guest']['token']}/upload/commit", json=body, headers=headers
    )
    assert r502.status_code == 502
    assert r502.headers["x-sharecut-error-code"] == "download_range_failed"
    assert key in store.objects

    monkeypatch.setattr(
        upload_direct_route,
        "download_object_to_file",
        lambda *_a, **_kw: (_ for _ in ()).throw(DownloadBusy("busy")),
    )
    r409 = client.post(
        f"/api/rec/{room['guest']['token']}/upload/commit", json=body, headers=headers
    )
    assert r409.status_code == 409
    assert r409.headers["x-sharecut-error-code"] == "download_busy"
    assert key in store.objects


def test_ingest_part_from_file_handles_empty_final_and_digest_verification(
    minimal_project: Path, tmp_path: Path
) -> None:
    proj = load_project(minimal_project)
    uploader = RecordUploadService(proj)
    part0 = b"\x01\x02\x03\x04"
    part0_path = tmp_path / "p0.bin"
    part0_path.write_bytes(part0)
    full_hash = sha256_hex(pcm_wav_header(len(part0)) + part0)

    with pytest.raises(RecordUploadError, match="sha256 mismatch"):
        ingest_part_from_file(
            uploader,
            StreamedPartSpec(
                session_id="s-file",
                take_index=0,
                participant_id="p_1",
                segment_index=0,
                part_seq=0,
                digest="0" * 64,
            ),
            part_path=part0_path,
        )

    with pytest.raises(RecordUploadError, match="empty part"):
        ingest_part_from_file(
            uploader,
            StreamedPartSpec(
                session_id="s-file",
                take_index=0,
                participant_id="p_1",
                segment_index=0,
                part_seq=0,
                digest=sha256_hex(b""),
                final=False,
            ),
            part_path=None,
        )

    ack0 = ingest_part_from_file(
        uploader,
        StreamedPartSpec(
            session_id="s-file",
            take_index=0,
            participant_id="p_1",
            segment_index=0,
            part_seq=0,
            digest=sha256_hex(part0),
            kind="room_tone",
        ),
        part_path=part0_path,
    )
    assert ack0["acked"] is True
    assert ack0["file_ack"] is False

    empty_final = tmp_path / "empty.bin"
    empty_final.write_bytes(b"")
    ack1 = ingest_part_from_file(
        uploader,
        StreamedPartSpec(
            session_id="s-file",
            take_index=0,
            participant_id="p_1",
            segment_index=0,
            part_seq=1,
            digest=sha256_hex(b""),
            file_sha256=full_hash,
            final=True,
            kind="room_tone",
        ),
        part_path=empty_final,
        consume_staged=True,
        digest_verified=True,
    )
    assert ack1["file_ack"] is True
    assert ack1["newly_acked"] is True
    assert not empty_final.exists()
    with pytest.raises(RecordUploadError, match="take_index"):
        ingest_part_from_file(
            uploader,
            StreamedPartSpec(
                session_id="s-file",
                take_index=-1,
                participant_id="p_1",
                segment_index=0,
                part_seq=0,
                digest=sha256_hex(part0),
                kind="room_tone",
            ),
            part_path=part0_path,
        )


def test_a_discarded_take_takes_no_more_audio_by_any_way(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws, room, pid, lease, store, client = _setup_direct_session(
        minimal_project, sample_wav, monkeypatch
    )
    part, digest = _pcm_part(200)
    whole = sha256_hex(pcm_wav_header(len(part)) + part)
    names = {"take_index": 0, "segment_index": 0, "part_seq": 0, "sha256": digest}
    final = {**names, "file_sha256": whole, "final": True, "expected_parts": 1}
    key = direct_upload_object_key(room["session_id"], "keeper", pid, 0, 0, 0, digest)
    store.objects[key] = part
    uploader = RecordUploadService(ws.project)
    uploader.tombstone_take(room["session_id"], 0)

    base = f"/api/rec/{room['guest']['token']}/upload"
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}
    answers = [
        client.post(base, params=final, content=part, headers=headers),
        client.post(f"{base}/presign", json={**names, "byte_length": len(part)}, headers=headers),
        client.post(f"{base}/commit", json={**final, "object_key": key}, headers=headers),
    ]
    assert [(r.status_code, r.headers["x-sharecut-error-code"]) for r in answers] == [
        (400, "take_discarded")
    ] * 3
    assert store.presign_calls == [] and key not in store.objects

    # The take can be discarded while the part is on its way from the store.
    staged = tmp_path / "part"
    staged.write_bytes(part)
    spec = StreamedPartSpec(
        session_id=room["session_id"],
        take_index=0,
        participant_id=pid,
        segment_index=0,
        part_seq=0,
        digest=digest,
        file_sha256=whole,
        final=True,
        expected_parts=1,
    )
    with pytest.raises(RecordUploadError) as refused:
        ingest_part_from_file(uploader, spec, part_path=staged)
    assert refused.value.code == "take_discarded"
    assert uploader.status(session_id=room["session_id"])["segments"] == []
    assert not list(uploader._root.rglob("*.part"))

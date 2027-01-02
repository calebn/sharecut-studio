import ast
import asyncio
import contextlib
import io
import json
import tokenize
import typing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Response
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from podcast_mcp.gui.routes import record_host, record_share, record_upload_http
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import RecordLandingError, acked_landing
from podcast_mcp.services.record import upload_results as results
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.upload import (
    RecordUploadService,
    RecordUploadStore,
    UploadPartOptions,
    sha256_hex,
)
from podcast_mcp.services.record.upload_results import UploadFileRow, UploadPartAck, UploadStatus
from podcast_mcp.util.wav import pcm_wav_header

PART_SLOT_KEYS = [
    "take_index",
    "participant_id",
    "segment_index",
    "acked_parts",
    "file_ack",
    "join_offset_ms",
    "landed",
    "land_failed",
    "expected_parts",
    "file_sha256",
    "byte_length",
    "clipping_regions",
    "clipping_truncated",
]
FILE_ONLY_SLOT_KEYS = [
    "take_index",
    "participant_id",
    "segment_index",
    "acked_parts",
    "file_ack",
    "join_offset_ms",
    "landed",
    "file_sha256",
    "byte_length",
    "clipping_regions",
    "clipping_truncated",
    "land_failed",
    "expected_parts",
]
SENT: dict[str, Any] = {"session_id": "s", "segments": [], "room_tone_status": []}
ACK: dict[str, Any] = {
    "acked": True,
    "take_index": 0,
    "participant_id": "p_aa",
    "segment_index": 0,
    "part_seq": 0,
    "file_ack": True,
    "landed": False,
    "land_failed": False,
    "newly_acked": True,
    "rearmed": False,
    "kind": "keeper",
}


def _service(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return RecordUploadService(ProjectWorkspace.open(minimal_project).project)


def _ingest(svc, session_id="room1"):
    pcm = bytes(range(32))
    return svc.ingest_part(
        session_id=session_id,
        take_index=0,
        participant_id="p_aa",
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=sha256_hex(pcm),
        file_sha256=sha256_hex(pcm_wav_header(len(pcm)) + pcm),
        final=True,
        options=UploadPartOptions(expected_parts=1),
    )


def test_module_shape():
    source = Path(results.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert "__future__" not in {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "from typing_extensions import TypedDict" in source
    assert ast.get_docstring(tree) is None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            assert ast.get_docstring(node) is None
    comments = [
        t
        for t in tokenize.generate_tokens(io.StringIO(source).readline)
        if t.type == tokenize.COMMENT
    ]
    assert comments == []


def test_module_defines_only_the_three_types():
    names = {
        name
        for name, value in vars(results).items()
        if not name.startswith("_") and getattr(value, "__module__", None) == results.__name__
    }
    assert names == {"UploadFileRow", "UploadStatus", "UploadPartAck"}


@pytest.mark.parametrize("td", [UploadFileRow, UploadStatus, UploadPartAck])
def test_types_are_closed(td):
    assert td.__required_keys__ == frozenset(td.__annotations__)
    assert td.__optional_keys__ == frozenset()


def test_hints_are_pinned():
    assert typing.get_type_hints(UploadFileRow) == {
        "file_sha256": str,
        "byte_length": int,
        "expected_parts": int | None,
        "acked_ns": int,
        "join_offset_ms": int,
        "clipping_regions": list[list[int]] | None,
        "clipping_truncated": bool,
        "landed": bool,
        "land_failed": bool,
        "held": bool,
    }
    assert typing.get_type_hints(UploadStatus) == {
        "session_id": str,
        "segments": list[dict[str, Any]],
        "room_tone_status": list[dict[str, Any]],
    }
    assert typing.get_type_hints(UploadPartAck) == {
        "acked": bool,
        "take_index": int,
        "participant_id": str,
        "segment_index": int,
        "part_seq": int,
        "file_ack": bool,
        "landed": bool,
        "land_failed": bool,
        "newly_acked": bool,
        "rearmed": bool,
        "kind": str,
    }


def test_return_hints():
    hints = typing.get_type_hints
    assert hints(RecordUploadService.status)["return"] is UploadStatus
    assert hints(RecordUploadService.ingest_part)["return"] is UploadPartAck
    assert hints(RecordUploadService._ingest_part_locked)["return"] is UploadPartAck
    assert hints(RecordUploadStore.file_row)["return"] == UploadFileRow | None
    assert hints(RecordUploadStore.status)["return"] == list[dict[str, Any]]
    assert hints(RecordUploadService.room_tone_status)["return"] == list[dict[str, Any]]


def test_real_producers_match_the_types(minimal_project, sample_wav):
    svc = _service(minimal_project, sample_wav)
    ack = _ingest(svc)
    status = svc.status(session_id="room1")
    row = svc._store.file_row(
        session_id="room1", take_index=0, participant_id="p_aa", segment_index=0
    )
    for value, td in ((ack, UploadPartAck), (status, UploadStatus), (row, UploadFileRow)):
        assert type(value) is dict
        assert list(value) == list(td.__annotations__)
        TypeAdapter(td).validate_python(value, strict=True)
    assert ack["newly_acked"] is True
    assert ack["file_ack"] is True
    assert len(status["segments"]) == 1
    assert (
        svc._store.file_row(
            session_id="room1", take_index=0, participant_id="p_aa", segment_index=9
        )
        is None
    )


def test_status_segment_rows_keep_their_wire_order(minimal_project, sample_wav):
    svc = _service(minimal_project, sample_wav)
    _ingest(svc)
    assert list(svc.status(session_id="room1")["segments"][0]) == PART_SLOT_KEYS
    store = svc._store
    with store._lock:
        store._conn.execute("DELETE FROM record_upload_parts")
    keys = list(svc.status(session_id="room1")["segments"][0])
    assert keys == FILE_ONLY_SLOT_KEYS
    assert keys.index("land_failed") > keys.index("clipping_truncated")


def test_replayed_final_part_ack_is_strict(minimal_project, sample_wav):
    svc = _service(minimal_project, sample_wav)
    _ingest(svc)
    again = _ingest(svc)
    assert again["newly_acked"] is False
    assert again["file_ack"] is True
    assert list(again) == list(UploadPartAck.__annotations__)
    TypeAdapter(UploadPartAck).validate_python(again, strict=True)


def test_file_row_with_clipping_is_strict(minimal_project, sample_wav):
    svc = _service(minimal_project, sample_wav)
    pcm = bytes(range(32))
    svc.ingest_part(
        session_id="room1",
        take_index=0,
        participant_id="p_aa",
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=sha256_hex(pcm),
        file_sha256=sha256_hex(pcm_wav_header(len(pcm)) + pcm),
        final=True,
        options=UploadPartOptions(
            expected_parts=1, join_offset_ms=250, clipping="10-20,30-40", clipping_truncated=True
        ),
    )
    row = svc._store.file_row(
        session_id="room1", take_index=0, participant_id="p_aa", segment_index=0
    )
    TypeAdapter(UploadFileRow).validate_python(row, strict=True)
    assert list(row) == list(UploadFileRow.__annotations__)
    assert row["clipping_regions"] == [[10, 20], [30, 40]]
    assert row["clipping_truncated"] is True
    assert row["join_offset_ms"] == 250


def test_file_only_slot_without_expected_parts_omits_the_key(minimal_project, sample_wav):
    svc = _service(minimal_project, sample_wav)
    _ingest(svc)
    store = svc._store
    with store._lock:
        store._conn.execute("DELETE FROM record_upload_parts")
        store._conn.execute("UPDATE record_upload_files SET expected_parts = NULL")
    segment = svc.status(session_id="room1")["segments"][0]
    assert list(segment) == FILE_ONLY_SLOT_KEYS[:-1]
    assert "expected_parts" not in segment
    row = store.file_row(session_id="room1", take_index=0, participant_id="p_aa", segment_index=0)
    assert row is not None
    assert row["expected_parts"] is None


def test_status_with_a_participant_id_matches_the_type(minimal_project, sample_wav):
    svc = _service(minimal_project, sample_wav)
    _ingest(svc)
    mine = svc.status(session_id="room1", participant_id="p_aa")
    assert type(mine) is dict
    assert list(mine) == list(UploadStatus.__annotations__)
    assert mine["session_id"] == "room1"
    assert list(mine["segments"][0]) == PART_SLOT_KEYS
    TypeAdapter(UploadStatus).validate_python(mine, strict=True)
    other = svc.status(session_id="room1", participant_id="p_zz")
    assert list(other) == list(UploadStatus.__annotations__)
    assert other["segments"] == []


def test_host_route_json_matches_the_service(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    svc = _service(minimal_project, sample_wav)
    ws = ProjectWorkspace.open(minimal_project)
    room = ShareService(ws).create_record_room()
    RecordSessionService(ws.project, session_id=room["session_id"]).join(
        role="host", display_name="Host", client_id="host", connection_id="h1"
    )
    _ingest(svc, room["session_id"])
    expected = json.loads(json.dumps(svc.status(session_id=room["session_id"])))
    res = TestClient(create_app()).get("/api/record/upload", params={"path": str(minimal_project)})
    assert res.status_code == 200, res.text
    body = res.json()
    assert res.headers["cache-control"] == "no-store"
    assert body.pop("server_time_ns") > 0
    assert body == expected
    assert list(body) == list(expected)
    assert [list(seg) for seg in body["segments"]] == [list(seg) for seg in expected["segments"]]


class _StatusUploader:
    def status(self, **kw):
        return SENT


@pytest.mark.parametrize("who", ["host", "guest"])
def test_status_routes_copy(monkeypatch, who):
    fake = _StatusUploader()
    session = SimpleNamespace(upload_clock_ns=lambda _arrival: None)
    response = Response()
    if who == "host":
        monkeypatch.setattr(record_host, "RecordSessionService", lambda *a, **k: session)
        monkeypatch.setattr(
            record_host, "_host_upload", lambda *a, **k: (fake, "s", SimpleNamespace(project=None))
        )
        out = record_host.get_host_record_upload(None, response, 1, path="x")
    else:
        monkeypatch.setattr(record_share, "check_share_token", lambda *a, **k: None)
        monkeypatch.setattr(record_share, "rate_limit_share", lambda *a, **k: None)
        monkeypatch.setattr(
            record_share, "guest_boundary", lambda *a, **k: contextlib.nullcontext()
        )
        monkeypatch.setattr(
            record_share, "_guest_upload_ctx", lambda *a, **k: (fake, session, "s", "sh", object())
        )
        monkeypatch.setattr(
            record_share, "_require_guest_or_removed_sender", lambda *a, **k: ("p_aa", None)
        )
        out = record_share.get_record_upload_status(
            "t", response, 1, x_record_participant="p_aa", x_record_lease="l"
        )
    assert type(out) is dict
    assert out == SENT
    assert list(out) == list(SENT)
    assert out is not SENT


class _IngestUploader:
    def ingest_part(self, **kw):
        return ACK

    def mark_land_failed(self, **kw):
        return None


class _FailingLanding:
    def __init__(self, workspace, *, session_id=None):
        pass

    def land(self):
        raise RecordLandingError("x")


@pytest.mark.parametrize("newly_acked", [False, True])
def test_ingest_route_copies_the_ack(monkeypatch, newly_acked):
    async def body(request, limit):
        return b"x"

    monkeypatch.setattr(record_upload_http, "read_body_capped", body)
    sent = dict(ACK, newly_acked=newly_acked)
    uploader = _IngestUploader()
    uploader.ingest_part = lambda **kw: sent
    workspace = None
    if newly_acked:
        monkeypatch.setattr(acked_landing, "RecordLandingService", _FailingLanding)
        workspace = object()
    keys = list(sent)
    out = asyncio.run(
        record_upload_http.ingest_record_upload_request(
            SimpleNamespace(query_params={}),
            uploader,
            meta=record_upload_http.RecordUploadPartMeta(
                session_id="room1",
                participant_id="p_aa",
                take_index=0,
                segment_index=0,
                part_seq=0,
                sha256="x",
                file_sha256="y",
                final=True,
                workspace=workspace,
            ),
        )
    )
    assert out is not sent
    assert type(out) is dict
    assert list(out) == list(sent)
    if newly_acked:
        assert out["land_failed"] is True
        assert sent["land_failed"] is False
    else:
        assert out == sent
    assert list(sent) == keys

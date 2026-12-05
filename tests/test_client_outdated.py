"""External-change detection (``expected_file`` -> 409 ``client_outdated``) tests (#3115)."""

from __future__ import annotations

import os
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import SavedDocumentCommand, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService, document_db_path
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.expected_file import same_file_stamp
from podcast_mcp.util.fingerprint import file_stamp


def _file_wire(path: Path) -> dict[str, int]:
    stamp = file_stamp(path)
    return {"mtime_ns": stamp.mtime_ns, "size": stamp.size}


def _bump_project_on_disk(path: Path, *, name: str = "External Rename") -> dict[str, int]:
    before = _file_wire(path)
    project = load_project(path)
    project.name = name
    save_project(project)
    after = _file_wire(path)
    if after == before:
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
        after = _file_wire(path)
    assert after != before
    return after


def _journal_row_count(path: Path) -> int:
    project = load_project(path)
    db = document_db_path(project)
    if not db.exists():
        return 0
    with sqlite3.connect(db) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM commands").fetchone()[0])


def _comment_body(
    *,
    command_id: str,
    client_seq: int,
    body: str = "Note",
    expected_file: dict[str, Any] | None = None,
    include_expected_file: bool = True,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "client_id": "viewer-1",
        "client_seq": client_seq,
        "command_id": command_id,
        "role": "viewer",
        "type": "AddComment",
        "payload": {"body": body, "author": "viewer", "timeline_start": 1.0},
    }
    if include_expected_file:
        data["expected_file"] = expected_file
    return data


def test_matching_expected_file_succeeds_and_advances_file(minimal_project: Path) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    state = client.get("/api/document/state", params={"path": str(minimal_project)})
    assert state.status_code == 200
    initial_file = state.json()["file"]
    assert initial_file == _file_wire(minimal_project)

    resp = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-match-1",
            client_seq=1,
            expected_file=initial_file,
        ),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["snapshot"]["file"] == _file_wire(minimal_project)
    assert data["snapshot"]["file_before"] == initial_file
    assert data["snapshot"]["file"] != initial_file
    assert len(load_project(minimal_project).comments) == 1


def test_matching_expected_file_accepts_js_float64_roundtrip_mtime() -> None:
    exact_ns = 1_796_510_155_123_456_789
    js_roundtrip_ns = int(Decimal(repr(float(exact_ns))))
    assert js_roundtrip_ns != exact_ns
    assert same_file_stamp(
        {"mtime_ns": js_roundtrip_ns, "size": 4096},
        {"mtime_ns": exact_ns, "size": 4096},
    )
    assert not same_file_stamp(
        {"mtime_ns": js_roundtrip_ns, "size": 4097},
        {"mtime_ns": exact_ns, "size": 4096},
    )
    assert not same_file_stamp(
        {"mtime_ns": exact_ns + 1_000_000, "size": 4096},
        {"mtime_ns": exact_ns, "size": 4096},
    )
    assert not same_file_stamp(
        {"mtime_ns": 41, "size": 4096},
        {"mtime_ns": 42, "size": 4096},
    )


def test_stale_expected_file_returns_409_without_mutating_or_creating_db(
    minimal_project: Path,
) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    stale_file = _file_wire(minimal_project)
    db_path = document_db_path(load_project(minimal_project))
    assert not db_path.exists()

    external_file = _bump_project_on_disk(minimal_project, name="Changed Externally")
    raw_before = minimal_project.read_bytes()

    resp = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-stale-1",
            client_seq=1,
            expected_file=stale_file,
        ),
    )
    assert resp.status_code == 409
    assert resp.headers["X-Sharecut-Error-Code"] == "client_outdated"
    body = resp.json()
    assert body["detail"]["conflict"] is True
    assert body["detail"]["code"] == "client_outdated"
    assert minimal_project.read_bytes() == raw_before
    assert load_project(minimal_project).name == "Changed Externally"
    assert load_project(minimal_project).comments == []
    assert not db_path.exists()

    retry = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-stale-1",
            client_seq=1,
            expected_file=external_file,
        ),
    )
    assert retry.status_code == 200
    assert len(load_project(minimal_project).comments) == 1


def test_stale_expected_file_detected_after_submit_system_with_existing_service(
    minimal_project: Path,
) -> None:
    svc = DocumentSyncService.open(minimal_project)
    stale_file = _file_wire(minimal_project)

    # Another service instance runs submit_system out-of-band on disk.
    other = DocumentSyncService.open(minimal_project)
    other.submit_system("external_rename", lambda p: setattr(p, "name", "System Rename"))
    rows_before = _journal_row_count(minimal_project)
    assert rows_before == 1

    # Existing in-memory `svc` must still reload under lock and reject stale expected_file.
    with pytest.raises(DocumentConflictError) as exc_info:
        svc.submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": "Should fail", "author": "viewer", "timeline_start": 1.0},
                client_id="viewer-1",
                role="viewer",
                client_seq=1,
                command_id="cmd-after-system",
                expected_file=stale_file,
            )
        )
    assert exc_info.value.code == "client_outdated"
    assert _journal_row_count(minimal_project) == rows_before
    assert load_project(minimal_project).comments == []


def test_omitted_or_null_expected_file_remains_backward_compatible(minimal_project: Path) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    _bump_project_on_disk(minimal_project, name="Changed Before Omitted")

    r_omitted = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(command_id="cmd-omit", client_seq=1, include_expected_file=False),
    )
    assert r_omitted.status_code == 200

    _bump_project_on_disk(minimal_project, name="Changed Before Null")
    r_null = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-null", client_seq=2, expected_file=None, include_expected_file=True
        ),
    )
    assert r_null.status_code == 200
    assert len(load_project(minimal_project).comments) == 2


def test_idempotent_retry_with_stale_expected_file_returns_200_idempotent(
    minimal_project: Path,
) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    initial_file = _file_wire(minimal_project)
    first = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-idem-1",
            client_seq=1,
            expected_file=initial_file,
        ),
    )
    assert first.status_code == 200
    rows_after_first = _journal_row_count(minimal_project)

    # Even after another external write moves the file on disk, retrying the
    # already-applied command_id with its original (now stale) expected_file
    # must return 200 idempotent, never 409 client_outdated.
    _bump_project_on_disk(minimal_project, name="External After First")

    retry = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-idem-1",
            client_seq=1,
            expected_file=initial_file,
        ),
    )
    assert retry.status_code == 200
    assert retry.json()["idempotent"] is True
    assert _journal_row_count(minimal_project) == rows_after_first
    assert len(load_project(minimal_project).comments) == 1


def test_crash_recovery_runs_before_expected_file_check(minimal_project: Path) -> None:
    stale_file = _file_wire(minimal_project)
    project = load_project(minimal_project)
    project.document_sync.last_command = SavedDocumentCommand(
        command_id="cmd-crashed-1",
        client_id="viewer-1",
        client_seq=1,
        role="viewer",
        type="AddComment",
        payload={"body": "Recovered", "author": "viewer", "timeline_start": 1.0},
        causation_id=None,
        base_server_seq=0,
    )
    save_project(project)
    # File on disk now differs from `stale_file`, and `document.db` does not exist yet.
    assert _file_wire(minimal_project) != stale_file

    svc = DocumentSyncService.open(minimal_project)
    reply = svc.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "Recovered", "author": "viewer", "timeline_start": 1.0},
            client_id="viewer-1",
            role="viewer",
            client_seq=1,
            command_id="cmd-crashed-1",
            expected_file=stale_file,
        )
    )
    assert reply["ok"] is True
    assert reply["idempotent"] is True
    assert reply["server_seq"] == 1


@pytest.mark.parametrize(
    "bad_expected_file",
    [
        {"mtime_ns": True, "size": 10},
        {"mtime_ns": 10, "size": False},
        {"mtime_ns": -1, "size": 10},
        {"mtime_ns": 10, "size": -1},
        {"mtime_ns": 10, "size": 10, "extra": 1},
        {"mtime_ns": "10", "size": 10},
        {"mtime_ns": 10.5, "size": 10},
        {"mtime_ns": 10},
    ],
)
def test_invalid_expected_file_fails_with_422(
    minimal_project: Path, bad_expected_file: dict[str, Any]
) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    resp = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-bad",
            client_seq=1,
            expected_file=bad_expected_file,
        ),
    )
    assert resp.status_code == 422


def test_guest_editor_command_supports_expected_file_and_409_client_outdated(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    ws = ProjectWorkspace.open(minimal_project)
    artifacts = minimal_project.parent / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "premix.wav").write_bytes(sample_wav.read_bytes())
    version = ReviewService(ws).publish(label="outdated")
    token = ShareService(ws).create(
        review_version_id=version["id"],
        capabilities=capabilities_for_role(ReviewRole.EDITOR),
    )["token"]
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    stale_file = _file_wire(minimal_project)
    fresh_file = _bump_project_on_disk(minimal_project, name="Host Changed Before Guest")

    def _guest_chapter_body(expected_file: dict[str, int]) -> dict[str, Any]:
        return {
            "client_id": "guest-1",
            "client_seq": 1,
            "command_id": "guest-cmd-1",
            "role": "guest",
            "type": "AddChapter",
            "payload": {"title": "Guest Chapter", "time": 1.0},
            "expected_file": expected_file,
        }

    stale = client.post(
        f"/api/review/{token}/daw/document/command",
        json=_guest_chapter_body(stale_file),
    )
    assert stale.status_code == 409, stale.text
    assert stale.headers["X-Sharecut-Error-Code"] == "client_outdated"
    assert stale.json()["detail"]["conflict"] is True
    assert stale.json()["detail"]["code"] == "client_outdated"
    assert str(minimal_project) not in stale.json()["detail"]["detail"]

    ok = client.post(
        f"/api/review/{token}/daw/document/command",
        json=_guest_chapter_body(fresh_file),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True
    assert any(ch.title == "Guest Chapter" for ch in load_project(minimal_project).chapters)

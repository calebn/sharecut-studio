"""External-change detection (``expected_file`` -> 409 ``client_outdated``) tests (#3115)."""

from __future__ import annotations

import os
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from actors import HOST_PERSON
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    SavedDocumentCommand,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document import play_stems as stems_module
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    document_db_path,
    note_render_metadata_save,
    submit_system_mutation,
)
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.expected_file import (
    check_expected_file,
    clear_render_metadata_saves,
    same_file_stamp,
)
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.project_state import FileRevision, project_file_revision, snapshot_project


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
            ),
            actor=HOST_PERSON,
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
        ),
        actor=HOST_PERSON,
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


@pytest.fixture(autouse=True)
def _reset_render_metadata_saves() -> None:
    clear_render_metadata_saves()


def _rev_wire(rev: FileRevision) -> dict[str, int]:
    _dev, _ino, size, mtime_ns = rev
    return {"mtime_ns": mtime_ns, "size": size}


def _js_roundtrip_wire(rev: FileRevision) -> dict[str, int]:
    wire = _rev_wire(rev)
    return {
        "mtime_ns": int(Decimal(repr(float(wire["mtime_ns"])))),
        "size": wire["size"],
    }


def test_chained_render_metadata_saves_accept_initial_and_js_float64_expected_file(
    minimal_project: Path,
) -> None:
    r0: FileRevision = (1, 1, 58271, 1_796_510_155_123_456_789)
    r1: FileRevision = (1, 2, 57059, 1_796_510_156_234_567_891)
    r2: FileRevision = (1, 3, 56900, 1_796_510_157_345_678_912)
    note_render_metadata_save(minimal_project, r0, r1)
    note_render_metadata_save(minimal_project, r1, r2)

    current_f2 = _rev_wire(r2)
    for expected in (
        _rev_wire(r0),
        _js_roundtrip_wire(r0),
        _rev_wire(r1),
        _js_roundtrip_wire(r1),
        current_f2,
    ):
        check_expected_file(expected, current_f2, project_path=minimal_project)


def test_external_edit_after_render_metadata_save_still_raises_409(
    minimal_project: Path,
) -> None:
    r0: FileRevision = (1, 1, 58271, 1_796_510_155_123_456_789)
    r1: FileRevision = (1, 2, 57059, 1_796_510_156_234_567_891)
    r_ext: FileRevision = (1, 3, 57500, 1_796_510_158_456_789_123)
    note_render_metadata_save(minimal_project, r0, r1)

    current_ext = _rev_wire(r_ext)
    for stale in (_rev_wire(r0), _js_roundtrip_wire(r0), _rev_wire(r1)):
        with pytest.raises(DocumentConflictError) as exc_info:
            check_expected_file(stale, current_ext, project_path=minimal_project)
        assert exc_info.value.code == "client_outdated"


def test_render_metadata_save_after_external_edit_still_rejects_pre_external_client(
    minimal_project: Path,
) -> None:
    r0: FileRevision = (1, 1, 58271, 1_796_510_155_123_456_789)
    r_ext: FileRevision = (1, 2, 59000, 1_796_510_158_456_789_123)
    r_ext_render: FileRevision = (1, 3, 57800, 1_796_510_159_567_891_234)
    note_render_metadata_save(minimal_project, r_ext, r_ext_render)

    current_ext_render = _rev_wire(r_ext_render)
    with pytest.raises(DocumentConflictError) as exc_info:
        check_expected_file(_rev_wire(r0), current_ext_render, project_path=minimal_project)
    assert exc_info.value.code == "client_outdated"

    check_expected_file(_rev_wire(r_ext), current_ext_render, project_path=minimal_project)
    check_expected_file(_js_roundtrip_wire(r_ext), current_ext_render, project_path=minimal_project)


def test_clear_stem_invalidations_allows_pre_clear_expected_file_over_http(
    minimal_project: Path,
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.project.tracks.append(
            Track(
                id="t1",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=0.5),
            )
        )
        ws.project.clips.append(
            Clip(
                id="c1",
                track_id="t1",
                source_start=0.0,
                source_end=0.5,
                timeline_start=0.0,
            )
        )
        ws.project.timeline.duration_sec = 0.5
        record_invalidation(ws.project, track_ids=["t1"])
        ws.save()

    app = create_app(served_project=minimal_project)
    client = TestClient(app)
    state = client.get("/api/document/state", params={"path": str(minimal_project)})
    assert state.status_code == 200
    pre_clear_file = state.json()["file"]

    play_ws = ProjectWorkspace.open(minimal_project)
    snapshot = snapshot_project(play_ws.project)
    with write_grant(WriteGrantKind.DISPATCHER):
        PlayService(play_ws)._clear_stem_invalidations(snapshot, ["t1"])

    assert load_project(minimal_project).render.invalidations == []
    assert _file_wire(minimal_project) != pre_clear_file

    resp = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-after-clear",
            client_seq=1,
            expected_file=pre_clear_file,
        ),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert len(load_project(minimal_project).comments) == 1

    # A subsequent external edit must still cause 409 for the old stamp.
    _bump_project_on_disk(minimal_project, name="External After Render")
    stale_resp = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-after-external",
            client_seq=2,
            expected_file=pre_clear_file,
        ),
    )
    assert stale_resp.status_code == 409
    assert stale_resp.headers["X-Sharecut-Error-Code"] == "client_outdated"


def test_ensure_premix_records_render_save_only_without_concurrent_edits(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    def _fake_rerender(project: Any, *, defaults: Any) -> None:
        del defaults
        out = project.artifacts_dir() / "premix.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(sample_wav.read_bytes())
        project.render.artifacts.premix = "artifacts/premix.wav"
        project.render.reconciliation_stale = False

    monkeypatch.setattr(stems_module, "rerender_preview", _fake_rerender)

    ws_no_conflict = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_no_conflict.project.render.reconciliation_stale = True
        ws_no_conflict.save()
    pre_render_file = _file_wire(minimal_project)

    with write_grant(WriteGrantKind.DISPATCHER):
        PlayService(ws_no_conflict)._ensure_premix(rerender=True)
    assert _file_wire(minimal_project) != pre_render_file

    ok = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-after-premix",
            client_seq=1,
            expected_file=pre_render_file,
        ),
    )
    assert ok.status_code == 200, ok.text

    # When a concurrent editorial edit lands between checkpoint() and save_merged(),
    # the render save merges concurrent edits and MUST NOT record a render-only ancestor.
    ws_conflict = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_conflict.project.render.reconciliation_stale = True
        ws_conflict.save()
    before_concurrent_file = _file_wire(minimal_project)
    bumped_during_render = {"done": False}

    def _rerender_with_concurrent_edit(project: Any, *, defaults: Any) -> None:
        _fake_rerender(project, defaults=defaults)
        if not bumped_during_render["done"]:
            bumped_during_render["done"] = True
            _bump_project_on_disk(minimal_project, name="Concurrent Edit During Premix")

    monkeypatch.setattr(stems_module, "rerender_preview", _rerender_with_concurrent_edit)
    with write_grant(WriteGrantKind.DISPATCHER):
        assert project_file_revision(ws_conflict.project) is not None
        PlayService(ws_conflict)._ensure_premix(rerender=True)

    conflict = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-after-concurrent-premix",
            client_seq=2,
            expected_file=before_concurrent_file,
        ),
    )
    assert conflict.status_code == 409
    assert conflict.headers["X-Sharecut-Error-Code"] == "client_outdated"


def test_cache_metadata_system_mutations_preserve_expected_file_unit_and_http(
    minimal_project: Path,
) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    state = client.get("/api/document/state", params={"path": str(minimal_project)})
    assert state.status_code == 200
    pre_cache_file = state.json()["file"]

    submit_system_mutation(
        ProjectWorkspace.open(minimal_project),
        "save proxy manifest",
        lambda p: setattr(p.render, "reconciliation_stale", True),
        mode="save",
        client_id="system:proxy",
        projection="shell",
    )
    after_proxy = _file_wire(minimal_project)
    assert after_proxy != pre_cache_file
    check_expected_file(pre_cache_file, after_proxy, project_path=minimal_project)

    submit_system_mutation(
        ProjectWorkspace.open(minimal_project),
        "encode review mp3",
        lambda p: setattr(p.render, "reconciliation_stale", False),
        mode="mutate",
        client_id="system:review_media",
        projection="full",
    )
    after_review_media = _file_wire(minimal_project)
    assert after_review_media != after_proxy
    check_expected_file(pre_cache_file, after_review_media, project_path=minimal_project)

    resp = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-after-media-cache",
            client_seq=1,
            expected_file=pre_cache_file,
        ),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert len(load_project(minimal_project).comments) == 1


def test_guest_editor_command_succeeds_after_proxy_manifest_system_save(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    ws = ProjectWorkspace.open(minimal_project)
    artifacts = minimal_project.parent / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "premix.wav").write_bytes(sample_wav.read_bytes())
    version = ReviewService(ws).publish(label="proxy-cache")
    token = ShareService(ws).create(
        review_version_id=version["id"],
        capabilities=capabilities_for_role(ReviewRole.EDITOR),
    )["token"]

    app = create_app(served_project=minimal_project)
    client = TestClient(app)
    pre_proxy_file = _file_wire(minimal_project)

    submit_system_mutation(
        ProjectWorkspace.open(minimal_project),
        "save proxy manifest",
        lambda p: setattr(p.render, "reconciliation_stale", True),
        mode="save",
        client_id="system:proxy",
        projection="shell",
    )
    assert _file_wire(minimal_project) != pre_proxy_file

    ok = client.post(
        f"/api/review/{token}/daw/document/command",
        json={
            "client_id": "guest-1",
            "client_seq": 1,
            "command_id": "guest-cmd-after-proxy",
            "role": "guest",
            "type": "AddChapter",
            "payload": {"title": "After Proxy Cache", "time": 1.0},
            "expected_file": pre_proxy_file,
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True
    assert any(ch.title == "After Proxy Cache" for ch in load_project(minimal_project).chapters)


def test_editorial_system_mutation_still_triggers_409_client_outdated(
    minimal_project: Path,
) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    state = client.get("/api/document/state", params={"path": str(minimal_project)})
    assert state.status_code == 200
    stale_file = state.json()["file"]

    submit_system_mutation(
        ProjectWorkspace.open(minimal_project),
        "editorial system save",
        lambda p: setattr(p, "name", "Editorial System Rename"),
        mode="save",
        client_id="system:episode",
    )
    after_editorial = _file_wire(minimal_project)
    assert after_editorial != stale_file

    with pytest.raises(DocumentConflictError) as exc_info:
        check_expected_file(stale_file, after_editorial, project_path=minimal_project)
    assert exc_info.value.code == "client_outdated"

    conflict = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-after-editorial-system",
            client_seq=1,
            expected_file=stale_file,
        ),
    )
    assert conflict.status_code == 409
    assert conflict.headers["X-Sharecut-Error-Code"] == "client_outdated"

    ok = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-after-editorial-system",
            client_seq=1,
            expected_file=after_editorial,
        ),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True


def test_proxy_system_save_after_external_edit_still_rejects_pre_external_stamp(
    minimal_project: Path,
) -> None:
    app = create_app(served_project=minimal_project)
    client = TestClient(app)

    state = client.get("/api/document/state", params={"path": str(minimal_project)})
    assert state.status_code == 200
    pre_external_file = state.json()["file"]

    post_external_file = _bump_project_on_disk(minimal_project, name="External Before Proxy")

    submit_system_mutation(
        ProjectWorkspace.open(minimal_project),
        "save proxy manifest",
        lambda p: setattr(p.render, "reconciliation_stale", True),
        mode="save",
        client_id="system:proxy",
        projection="shell",
    )
    after_proxy = _file_wire(minimal_project)
    assert after_proxy != post_external_file

    with pytest.raises(DocumentConflictError) as exc_info:
        check_expected_file(pre_external_file, after_proxy, project_path=minimal_project)
    assert exc_info.value.code == "client_outdated"
    check_expected_file(post_external_file, after_proxy, project_path=minimal_project)

    conflict = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-pre-external",
            client_seq=1,
            expected_file=pre_external_file,
        ),
    )
    assert conflict.status_code == 409
    assert conflict.headers["X-Sharecut-Error-Code"] == "client_outdated"

    ok = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json=_comment_body(
            command_id="cmd-post-external",
            client_seq=2,
            expected_file=post_external_file,
        ),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True


def test_consecutive_warm_submits_reuse_ownership_certificate_without_reloading(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = DocumentSyncService.open(minimal_project)
    loads = 0
    real_load = svc.ws._store.load

    def counted_load() -> Any:
        nonlocal loads
        loads += 1
        return real_load()

    monkeypatch.setattr(svc.ws._store, "load", counted_load)

    first_file = _file_wire(minimal_project)
    first = svc.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "First warm write", "author": "viewer", "timeline_start": 1.0},
            client_id="viewer-warm",
            role="viewer",
            client_seq=1,
            command_id="cmd-warm-1",
            expected_file=first_file,
        ),
        actor=HOST_PERSON,
    )
    assert first["ok"] is True
    assert loads == 0

    second_file = first["snapshot"]["file"]
    second = svc.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "Second warm write", "author": "viewer", "timeline_start": 2.0},
            client_id="viewer-warm",
            role="viewer",
            client_seq=2,
            command_id="cmd-warm-2",
            expected_file=second_file,
        ),
        actor=HOST_PERSON,
    )
    assert second["ok"] is True
    assert loads == 0

    # An out-of-band file write still invalidates the certificate, reloads, and raises 409.
    stale_after_second = second["snapshot"]["file"]
    _bump_project_on_disk(minimal_project, name="External Write After Warm")
    with pytest.raises(DocumentConflictError) as exc_info:
        svc.submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": "Stale third write", "author": "viewer", "timeline_start": 3.0},
                client_id="viewer-warm",
                role="viewer",
                client_seq=3,
                command_id="cmd-warm-3",
                expected_file=stale_after_second,
            ),
            actor=HOST_PERSON,
        )
    assert exc_info.value.code == "client_outdated"
    assert loads == 1
    assert load_project(minimal_project).name == "External Write After Warm"
    assert len(load_project(minimal_project).comments) == 2


def test_uncertified_raw_write_during_post_commit_projection_invalidates_certificate(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from podcast_mcp.services.document_sync import service as doc_service

    svc = DocumentSyncService.open(minimal_project)
    svc.document_snapshot()
    real_comments = doc_service.comments_for_view
    rewrote = False

    def rewrite_during_post_commit(*args: Any, **kwargs: Any) -> Any:
        nonlocal rewrote
        result = real_comments(*args, **kwargs)
        if not rewrote and svc.ws.project.comments:
            rewrote = True
            stat = minimal_project.stat()
            original = minimal_project.read_bytes()
            changed = original.replace(b"test_episode", b"next_episode")
            assert changed != original and len(changed) == len(original)
            with minimal_project.open("r+b") as handle:
                handle.write(changed)
            os.utime(minimal_project, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return result

    monkeypatch.setattr(doc_service, "comments_for_view", rewrite_during_post_commit)
    svc.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "Commit then raw write", "author": "viewer", "timeline_start": 1.0},
            client_id="viewer-raw",
            role="viewer",
            client_seq=1,
            command_id="cmd-raw-post-commit",
        ),
        actor=HOST_PERSON,
    )
    assert rewrote is True
    monkeypatch.undo()
    recovered = svc.document_snapshot()
    assert recovered["project"]["meta"]["name"] == "next_episode"

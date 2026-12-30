from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.project.store import (
    UnscopedProjectWriteError,
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import open_share_workspace
from podcast_mcp.services.collaboration.share_comments import (
    share_add_comment,
    share_add_reply,
    share_set_action_done,
)
from podcast_mcp.services.document import CommentContext, CommentService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER

LOOPBACK = ("127.0.0.1", 50000)


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(), client=LOOPBACK)


@pytest.fixture
def seeded(minimal_project: Path) -> tuple[Path, str, str]:
    with write_grant(WriteGrantKind.DISPATCHER):
        comment = CommentService(ProjectWorkspace.open(minimal_project)).add(
            body="seed", author="host", timeline_start=1.0, action_texts=["do"]
        )
    reset_write_counts_for_tests()
    return minimal_project, comment.id, comment.action_items[0].id


def _shared_row(
    project: Path, sample_wav: Path, capabilities: list[str] | None = None
) -> dict[str, object]:
    proj = load_project(project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, project)
    ws = ProjectWorkspace.open(project)
    with write_grant(WriteGrantKind.DISPATCHER):
        version = ReviewService(ws).publish(label="v1")
        row = ShareService(ws).create(review_version_id=version["id"], capabilities=capabilities)
    reset_write_counts_for_tests()
    return row


def _shared(project: Path, sample_wav: Path, capabilities: list[str] | None = None) -> str:
    return str(_shared_row(project, sample_wav, capabilities=capabilities)["token"])


def _seed_on_share(token: str) -> tuple[str, str]:
    row, ws = open_share_workspace(token)
    with write_grant(WriteGrantKind.DISPATCHER):
        comment = CommentService(ws).add(
            body="seed",
            author="host",
            timeline_start=1.0,
            action_texts=["do"],
            context=CommentContext(review_version_id=row["review_version_id"]),
        )
    reset_write_counts_for_tests()
    return comment.id, comment.action_items[0].id


def _journal_seq(project: Path) -> int:
    rows = DocumentSyncService(ProjectWorkspace.open(project)).store.commands_after(0)
    return max((int(r["server_seq"]) for r in rows), default=0)


def _only_dispatcher_and_journaled(
    project: Path,
    command_type: str,
    *,
    client_id: str = "host-gui",
    role: str = "viewer",
    after_seq: int = 0,
) -> None:
    assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}
    rows = DocumentSyncService(ProjectWorkspace.open(project)).store.commands_after(after_seq)
    assert [(r["type"], r["client_id"], r["role"]) for r in rows] == [
        (command_type, client_id, role)
    ]


def test_the_guard_is_strict_here() -> None:
    assert write_guard_mode() == "strict"


def test_host_post_creates_a_comment(client: TestClient, minimal_project: Path) -> None:
    res = client.post(
        "/api/comments",
        json={"path": str(minimal_project), "body": "b", "author": "a", "timeline_start": 1.0},
    )

    assert res.status_code == 200
    _only_dispatcher_and_journaled(minimal_project, "AddComment")


def test_host_patch_resolves(client: TestClient, seeded) -> None:
    project, cid, _ = seeded

    res = client.patch(
        f"/api/comments/{cid}", json={"path": str(project), "resolved": True, "by": "h"}
    )

    assert res.status_code == 200
    _only_dispatcher_and_journaled(project, "ResolveComment")


def test_host_patch_updates_the_body(client: TestClient, seeded) -> None:
    project, cid, _ = seeded

    res = client.patch(f"/api/comments/{cid}", json={"path": str(project), "body": "new"})

    assert res.status_code == 200
    _only_dispatcher_and_journaled(project, "UpdateComment")


def test_host_read_only_patch_writes_nothing(client: TestClient, seeded) -> None:
    project, cid, _ = seeded

    res = client.patch(f"/api/comments/{cid}", json={"path": str(project)})

    assert res.status_code == 200
    assert res.json()["comment"]["id"] == cid
    assert write_counts() == {}
    assert DocumentSyncService(ProjectWorkspace.open(project)).store.commands_after(0) == []


def test_host_unknown_track_and_edit_decision_return_400(
    client: TestClient, minimal_project: Path, seeded
) -> None:
    bad_track = client.post(
        "/api/comments",
        json={
            "path": str(minimal_project),
            "body": "b",
            "author": "a",
            "timeline_start": 1.0,
            "track_ids": ["missing-track"],
        },
    )
    assert bad_track.status_code == 400
    assert bad_track.headers["X-Sharecut-Error-Code"] == "track_not_found"

    project, cid, _ = seeded
    bad_patch_track = client.patch(
        f"/api/comments/{cid}",
        json={"path": str(project), "track_ids": ["missing-track"]},
    )
    assert bad_patch_track.status_code == 400
    assert bad_patch_track.headers["X-Sharecut-Error-Code"] == "track_not_found"

    bad_edit = client.post(
        "/api/comments",
        json={
            "path": str(minimal_project),
            "body": "b",
            "author": "a",
            "timeline_start": 1.0,
            "edit_decision_id": "missing-edit",
        },
    )
    assert bad_edit.status_code == 400
    assert bad_edit.headers["X-Sharecut-Error-Code"] == "edit_not_found"
    assert write_counts() == {}


def test_host_marks_an_action_done(client: TestClient, seeded) -> None:
    project, cid, aid = seeded

    res = client.post(
        f"/api/comments/{cid}/actions/{aid}/done",
        json={"path": str(project), "done": True, "by": "h"},
    )

    assert res.status_code == 200
    _only_dispatcher_and_journaled(project, "SetActionDone")


def test_host_replies(client: TestClient, seeded) -> None:
    project, cid, _ = seeded

    res = client.post(
        f"/api/comments/{cid}/replies",
        json={"path": str(project), "body": "r", "author": "a"},
    )

    assert res.status_code == 200
    _only_dispatcher_and_journaled(project, "AddReply")


def test_host_deletes(client: TestClient, seeded) -> None:
    project, cid, _ = seeded

    res = client.delete(f"/api/comments/{cid}", params={"path": str(project)})

    assert res.status_code == 200
    _only_dispatcher_and_journaled(project, "DeleteComment")


def test_guest_adds_a_comment(minimal_project: Path, sample_wav: Path) -> None:
    row = _shared_row(minimal_project, sample_wav)
    before_seq = _journal_seq(minimal_project)

    result = share_add_comment(str(row["token"]), body="b", author="g", timeline_start=1.0)

    assert result["body"] == "b"
    _only_dispatcher_and_journaled(
        minimal_project,
        "AddComment",
        client_id=f"guest:{row['id']}",
        role="guest",
        after_seq=before_seq,
    )


def test_guest_replies(minimal_project: Path, sample_wav: Path) -> None:
    row = _shared_row(minimal_project, sample_wav)
    cid, _ = _seed_on_share(str(row["token"]))
    before_seq = _journal_seq(minimal_project)

    share_add_reply(str(row["token"]), cid, body="r", author="g")

    _only_dispatcher_and_journaled(
        minimal_project,
        "AddReply",
        client_id=f"guest:{row['id']}",
        role="guest",
        after_seq=before_seq,
    )


def test_guest_marks_an_action_done(minimal_project: Path, sample_wav: Path) -> None:
    row = _shared_row(minimal_project, sample_wav)
    cid, aid = _seed_on_share(str(row["token"]))
    before_seq = _journal_seq(minimal_project)

    share_set_action_done(str(row["token"]), cid, aid, done=True)

    _only_dispatcher_and_journaled(
        minimal_project,
        "SetActionDone",
        client_id=f"guest:{row['id']}",
        role="guest",
        after_seq=before_seq,
    )


def test_legacy_comment_grant_is_removed() -> None:
    assert not hasattr(WriteGrantKind, "LEGACY_COMMENT")


def test_partial_capability_guest_share_comments_through_dispatcher(
    minimal_project: Path, sample_wav: Path
) -> None:
    row = _shared_row(minimal_project, sample_wav, capabilities=["play", "comment"])
    before_seq = _journal_seq(minimal_project)

    result = share_add_comment(str(row["token"]), body="partial", author="g", timeline_start=1.0)

    assert result["body"] == "partial"
    _only_dispatcher_and_journaled(
        minimal_project,
        "AddComment",
        client_id=f"guest:{row['id']}",
        role="guest",
        after_seq=before_seq,
    )


def test_guest_comment_http_errors_keep_400_and_404_status_codes(
    client: TestClient, minimal_project: Path, sample_wav: Path
) -> None:
    token = _shared(minimal_project, sample_wav)
    cid, _ = _seed_on_share(token)
    before_seq = _journal_seq(minimal_project)

    bad_track = client.post(
        f"/api/review/{token}/comments",
        json={"body": "b", "author": "g", "timeline_start": 1.0, "track_ids": ["missing-track"]},
    )
    assert bad_track.status_code == 400
    assert bad_track.headers["X-Sharecut-Error-Code"] == "track_not_found"

    bad_edit = client.post(
        f"/api/review/{token}/comments",
        json={
            "body": "b",
            "author": "g",
            "timeline_start": 1.0,
            "edit_decision_id": "missing-edit",
        },
    )
    assert bad_edit.status_code == 400
    assert bad_edit.headers["X-Sharecut-Error-Code"] == "edit_not_found"

    missing_comment = client.post(
        f"/api/review/{token}/comments/missing-comment/replies",
        json={"body": "r", "author": "g"},
    )
    assert missing_comment.status_code == 404
    assert missing_comment.headers["X-Sharecut-Error-Code"] == "comment_not_found"

    missing_action = client.post(
        f"/api/review/{token}/comments/{cid}/actions/missing-action/done",
        json={"done": True, "by": "g"},
    )
    assert missing_action.status_code == 404
    assert missing_action.headers["X-Sharecut-Error-Code"] == "action_item_not_found"

    assert write_counts() == {}
    assert (
        DocumentSyncService(ProjectWorkspace.open(minimal_project)).store.commands_after(before_seq)
        == []
    )


def test_a_direct_service_mutation_without_a_grant_still_raises(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)

    with pytest.raises(UnscopedProjectWriteError):
        CommentService(ws).add(body="b", author="a", timeline_start=1.0)


def test_the_grant_does_not_open_the_host_gate(minimal_project: Path) -> None:
    relayed = TestClient(create_app(), client=LOOPBACK, headers={RELAYED_REQUEST_HEADER: "1"})

    res = relayed.post(
        "/api/comments",
        json={"path": str(minimal_project), "body": "b", "author": "a", "timeline_start": 1.0},
    )

    assert res.status_code == 403
    assert write_counts() == {}


def test_the_grant_does_not_add_a_guest_capability(minimal_project: Path, sample_wav: Path) -> None:
    token = _shared(minimal_project, sample_wav, capabilities=["play", "view"])

    with pytest.raises(CodedPermissionError):
        share_add_comment(token, body="b", author="g", timeline_start=1.0)

    assert write_counts() == {}

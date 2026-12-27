"""Document sync offline / structural_mode / conflict coverage."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from actors import guest_actor
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.policy import (
    HOST_GATE,
    StructuralMutationMode,
    open_gate,
    structural_mode,
)
from share_patches import patch_share


def test_structural_mode_propose_override():
    editor = guest_actor(capabilities_for_role("editor"))
    commenter = guest_actor(capabilities_for_role("commenter"))
    assert (
        structural_mode(open_gate(editor, "SplitAtTime", "propose"))
        is StructuralMutationMode.PROPOSE
    )
    assert (
        structural_mode(open_gate(commenter, "SplitAtTime", None)) is StructuralMutationMode.PROPOSE
    )
    assert structural_mode(HOST_GATE) is StructuralMutationMode.APPLY


def test_same_seq_idempotent(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = DocumentSyncService(ws)
    cmd = DocumentCommand(
        type="SuggestPendingEdit",
        payload={
            "track_id": "host",
            "start": 0.1,
            "end": 0.2,
            "reason": "x",
        },
        client_id="c",
        role="guest",
        client_seq=1,
        command_id="cmd-1",
    )
    r1 = svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")))
    r2 = svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")))
    assert r1["ok"] is True
    assert r2.get("idempotent") is True
    assert r1["server_seq"] == r2["server_seq"]


def test_structural_mode_propose_from_edit_cap(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    art = ws.project.artifacts_dir()
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    ver = ReviewService(ws).publish(label="Propose")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("editor"),
    )
    client = TestClient(create_app())
    r = client.post(
        f"/api/review/{share['token']}/daw/document/command",
        json={
            "client_id": "g1",
            "client_seq": 1,
            "command_id": "abc123",
            "role": "guest",
            "type": "DeleteClip",
            "payload": {"clip_id": "c1", "mode": "gap"},
            "structural_mode": "propose",
        },
    )
    assert r.status_code == 200
    body = r.json()
    # Guest HTTP responses must not leak host filesystem paths.
    blob = str(body)
    assert "/Users/" not in blob
    assert "workspace_dir" not in blob
    snap_proj = (body.get("snapshot") or {}).get("project") or {}
    assert snap_proj.get("project_path", "") in ("", None) or not str(
        snap_proj.get("project_path", "")
    ).startswith("/")
    # Propose should leave a pending decision, not remove the clip.
    ws2 = ProjectWorkspace.open(minimal_project)
    assert any(c.id == "c1" for c in ws2.project.clips)


def test_missing_target_refusal_becomes_conflict(minimal_project):
    from unittest.mock import patch

    from podcast_mcp.services.document_sync.errors import DocumentConflictError
    from podcast_mcp.util.coded_error import CodedValueError

    ws = ProjectWorkspace.open(minimal_project)
    svc = DocumentSyncService(ws)

    # Decided by the refusal's code (#1182): a bare ValueError("... not found") is not one.
    with (
        patch(
            "podcast_mcp.services.document_sync.service.apply_command",
            side_effect=CodedValueError("unknown clip_id: 'c9'", code="clip_not_found"),
        ),
        pytest.raises(DocumentConflictError, match="unknown clip_id"),
    ):
        svc._apply(
            DocumentCommand(
                type="SuggestPendingEdit",
                payload={"track_id": "host", "start": 0.1, "end": 0.2},
                client_id="c",
                role="guest",
                client_seq=1,
                command_id="x",
            ),
            gate=HOST_GATE,
        )


def test_document_route_conflict_json(minimal_project):
    from uuid import uuid4

    client = TestClient(create_app())
    r = client.post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json={
            "type": "AddReply",
            "payload": {
                "comment_id": "missing",
                "body": "x",
                "author": "a",
            },
            "client_id": "v1",
            "role": "viewer",
            "client_seq": 1,
            "command_id": uuid4().hex,
        },
    )
    assert r.status_code == 409
    assert r.json()["detail"]["conflict"] is True


@pytest.mark.usefixtures("live_review_view")
def test_share_audio_permission_and_redirect_errors(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from pathlib import Path
    from unittest.mock import MagicMock

    from podcast_mcp.services.collaboration import share_access, share_playback

    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="AudioPerm")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]

    real_has = share_access.has_capability

    def _deny_play(caps, cap):
        if cap == share_playback.CAP_PLAY:
            return False
        return real_has(caps, cap)

    patch_share(monkeypatch, "has_capability", _deny_play)
    with pytest.raises(PermissionError):
        share_playback.share_audio_path(token)
    with pytest.raises(PermissionError):
        share_playback.resolve_share_audio_redirect(token)

    patch_share(monkeypatch, "has_capability", real_has)
    with pytest.raises(KeyError, match="track"):
        share_playback.share_daw_audio_path(token, kind="stem", track_id="nope")

    monkeypatch.setattr(
        "podcast_mcp.services.media.upload_review_version_to_object_store",
        MagicMock(side_effect=RuntimeError("upload fail")),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.presigned_review_audio_url",
        lambda *_a, **_k: None,
    )
    assert share_playback.resolve_share_audio_redirect(token) is None


def test_open_share_refuses_a_pruned_pin_until_its_published_version_returns(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog
):
    import json
    import logging
    from pathlib import Path

    from podcast_mcp.services.collaboration import share_access, share_views
    from podcast_mcp.services.collaboration.share_registry import get_share_registry
    from podcast_mcp.util.coded_error import CodedValueError

    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="GoneSoon")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    assert share_views.share_project_view(token)["frozen_review_view"] is True
    version = ws.project.review.versions[-1]

    def _clear(p):
        p.review.versions.clear()
        p.review.active_version_id = None
        return {}

    ws.mutate("before clear versions", "after clear versions", _clear)

    with caplog.at_level(logging.WARNING, logger="podcast_mcp.services.collaboration.share"):
        with pytest.raises(CodedValueError) as refused:
            share_access.open_share_workspace(token)
    assert refused.value.code == "frozen_review_view_unavailable"
    assert any("Refusing share" in r.message for r in caplog.records)
    assert get_share_registry().get_active(token) is not None
    sidecar = [
        row
        for row in json.loads(
            (Path(ws.project.workspace_dir) / "artifacts" / "review" / "shares.json").read_text(
                encoding="utf-8"
            )
        )
        if row.get("id") == share["id"]
    ]
    assert sidecar and sidecar[0].get("revoked") is False
    assert share_access.lookup_share(token)["id"] == share["id"]

    def _restore(p):
        p.review.versions.append(version)
        p.review.active_version_id = version.id
        return {}

    ws.mutate("before restore version", "after restore version", _restore)
    recovered = share_views.share_project_view(token)
    assert recovered["review_version"]["id"] == version.id
    assert recovered["frozen_review_view"] is True

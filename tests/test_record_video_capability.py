"""VID-16 Slice 7: ``video`` record capability and ``with_video`` opt-in on record rooms."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review_shares import list_shares
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.collaboration.share_capabilities import CAP_VIDEO, RECORD_ROLE_PRESETS
from podcast_mcp.services.record import RecordSessionService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.util.coded_error import CodedPermissionError


def _open_workspace(tmp_path: Path) -> ProjectWorkspace:
    workspace = tmp_path / "ep"
    workspace.mkdir(parents=True, exist_ok=True)
    project = EpisodeProject.create("Video Record Cap", str(workspace))
    project.ensure_dirs()
    return ProjectWorkspace.open(save_project(project))


def _close_invite(
    ws: ProjectWorkspace, token: str, session_id: str, role: str, *, client_seq: int = 1
) -> None:
    record = RecordSessionService(ws.project, session_id=session_id)
    share = lookup_share(token, kind="record")
    caps = list(share["capabilities"])
    share_id = str(share["id"])
    removed, _ = record.join(
        share_id=share_id,
        role=role,
        display_name="Removed",
        client_id="c-removed",
        connection_id=f"conn-removed-{role}",
        capabilities=caps,
    )
    survivor_conn = f"conn-survivor-{role}"
    survivor, _ = record.join(
        share_id=share_id,
        role=role,
        display_name="Survivor",
        client_id="c-survivor",
        connection_id=survivor_conn,
        capabilities=caps,
    )
    removal = RecordCommand.parse(
        command_type="RemoveParticipant",
        payload={"participant_id": removed["participant_id"]},
        client_id="host-test",
        role="host",
        participant_id="p_host",
        client_seq=client_seq,
    )
    record.submit(removal, capabilities=["join", "monitor"])
    record.disconnect(survivor["participant_id"], connection_id=survivor_conn)
    record.join(
        share_id=share_id,
        role=role,
        display_name="Survivor",
        participant_id=survivor["participant_id"],
        lease=survivor["lease"],
        client_id="c-survivor-resume",
        connection_id=f"conn-resume-{role}",
        capabilities=caps,
    )


def test_post_record_room_with_video_requires_podcast_video_gate(
    tmp_path: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PODCAST_VIDEO", raising=False)
    ws = _open_workspace(tmp_path)
    client = TestClient(create_app())

    resp = client.post(
        "/api/shares/record",
        json={"path": str(ws.path), "with_video": True},
    )
    assert resp.status_code == 403
    assert resp.headers["x-sharecut-error-code"] == "video_disabled"
    assert list_shares(ws.project) == []

    with pytest.raises(CodedPermissionError) as exc_info:
        ShareService(ws).create_record_room(with_video=True)
    assert exc_info.value.code == "video_disabled"
    assert list_shares(ws.project) == []


def test_post_record_room_with_video_mints_and_preserves_video_capability(
    tmp_path: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _open_workspace(tmp_path)
    client = TestClient(create_app())

    created = client.post(
        "/api/shares/record",
        json={"path": str(ws.path), "with_video": True},
    )
    assert created.status_code == 200, created.text
    room = created.json()["room"]
    assert room["guest"]["capabilities"] == [*RECORD_ROLE_PRESETS["guest"], CAP_VIDEO]
    assert room["producer"]["capabilities"] == [*RECORD_ROLE_PRESETS["producer"], CAP_VIDEO]

    for role_key in ("guest", "producer"):
        tok = room[role_key]["token"]
        boot = client.get(f"/api/rec/{tok}/bootstrap")
        assert boot.status_code == 200, boot.text
        payload = boot.json()
        assert payload["video_enabled"] is True
        assert CAP_VIDEO in payload["capabilities"]

    _close_invite(ws, room["guest"]["token"], room["session_id"], "guest")
    replaced_guest = client.post(
        f"/api/shares/record/{room['guest']['token']}/replace",
        json={"path": str(ws.path)},
    )
    assert replaced_guest.status_code == 200, replaced_guest.text
    assert replaced_guest.json()["share"]["capabilities"] == [
        *RECORD_ROLE_PRESETS["guest"],
        CAP_VIDEO,
    ]

    _close_invite(ws, room["producer"]["token"], room["session_id"], "producer", client_seq=2)
    replaced_producer = client.post(
        f"/api/shares/record/{room['producer']['token']}/replace",
        json={"path": str(ws.path)},
    )
    assert replaced_producer.status_code == 200, replaced_producer.text
    assert replaced_producer.json()["share"]["capabilities"] == [
        *RECORD_ROLE_PRESETS["producer"],
        CAP_VIDEO,
    ]


def test_replace_video_invite_fails_closed_if_video_gate_turns_off(
    tmp_path: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _open_workspace(tmp_path)
    room = ShareService(ws).create_record_room(with_video=True)
    _close_invite(ws, room["guest"]["token"], room["session_id"], "guest")

    monkeypatch.delenv("PODCAST_VIDEO", raising=False)
    client = TestClient(create_app())
    resp = client.post(
        f"/api/shares/record/{room['guest']['token']}/replace",
        json={"path": str(ws.path)},
    )
    assert resp.status_code == 403
    assert resp.headers["x-sharecut-error-code"] == "video_disabled"


@pytest.mark.parametrize("video_flag", ["0", "1"])
def test_default_record_room_omits_video_capability_preserving_audio_only(
    tmp_path: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch, video_flag: str
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", video_flag)
    ws = _open_workspace(tmp_path)
    client = TestClient(create_app())

    resp = client.post("/api/shares/record", json={"path": str(ws.path)})
    assert resp.status_code == 200, resp.text
    room = resp.json()["room"]
    assert room["guest"]["capabilities"] == RECORD_ROLE_PRESETS["guest"]
    assert room["producer"]["capabilities"] == RECORD_ROLE_PRESETS["producer"]
    assert CAP_VIDEO not in room["guest"]["capabilities"]
    assert CAP_VIDEO not in room["producer"]["capabilities"]

    _close_invite(ws, room["guest"]["token"], room["session_id"], "guest")
    replaced = client.post(
        f"/api/shares/record/{room['guest']['token']}/replace",
        json={"path": str(ws.path)},
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["share"]["capabilities"] == RECORD_ROLE_PRESETS["guest"]

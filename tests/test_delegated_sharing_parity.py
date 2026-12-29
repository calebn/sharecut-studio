"""GUI / CLI / MCP permission-parity and anti-drift tests for delegated sharing (#7096)."""

from __future__ import annotations

import ast
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.types import Implementation
from typer.testing import CliRunner

from podcast_mcp.cli import agent_policy
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.engines.play_audit import master_fingerprint, premix_path, write_mastered_hash
from podcast_mcp.export.render_record import cached_file_sha256, write_export_render
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import Clip, Track, TrackRole, load_project, save_project
from podcast_mcp.models.actor import (
    AgentSlug,
    Guest,
    HostAgent,
    HostPerson,
    acting_as,
    without_actor,
)
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import app as app_services
from podcast_mcp.services.app import GuiLaunchResult, ProjectWorkspace
from podcast_mcp.services.collaboration import (
    DelegatedSharingAction,
    ShareService,
    authorize_delegated_sharing,
    capabilities_for_role,
    grant_delegated_sharing_approval,
    launch_scope_key,
    launch_viewer_for_sharing,
    list_delegated_sharing_activity,
    list_delegated_sharing_approvals,
    revoke_delegated_sharing_approval,
    sanitize_guest_document_event,
)
from podcast_mcp.services.collaboration import delegated_sharing as ds_module
from podcast_mcp.services.collaboration.guest_scope import HOST_ONLY_COMMANDS, guest_applied_row
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService, HeldForHost
from podcast_mcp.services.pipeline import read_export_settings
from podcast_mcp.util.coded_error import CodedPermissionError

CLAUDE = Implementation(name="claude-code", version="1")
CLI_RUNNER = CliRunner()
LAN_HOST = "192.168.1.42"
LAN_PORT = 8765
OTHER_LAN_HOST = "10.0.0.99"

ALL_DELEGATED_ACTIONS: tuple[DelegatedSharingAction, ...] = (
    "create_review_share",
    "pause_review_share",
    "revoke_share",
    "restore_share",
    "create_record_room",
    "replace_record_invite",
    "revoke_record_room",
    "launch_network_viewer",
)


def _set_review(path: Path, mode: AgentReview) -> None:
    project = load_project(path)
    project.meta.agent_review = mode
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


async def _mcp_call(path: Path, tool: str, **arguments: Any) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(path), **arguments})


def _seed_dialogue(ws: ProjectWorkspace, wav_path: Path) -> None:
    if not ws.project.tracks:
        ws.project.tracks = [Track(id="t1", label="Host", role=TrackRole.DIALOGUE)]
    tid = ws.project.tracks[0].id
    if not ws.project.clips:
        ws.project.clips = [
            Clip(id="c1", track_id=tid, source_start=0.0, source_end=2.0, timeline_start=0.0)
        ]
    ws.project.artifacts_dir().mkdir(parents=True, exist_ok=True)
    premix_path(ws.project).write_bytes(wav_path.read_bytes())
    save_project(ws.project, ws.path)
    ws.reload()


def _record_current_export(ws: ProjectWorkspace, wav_path: Path) -> None:
    payload = wav_path.read_bytes()
    mastered = ws.project.artifacts_dir() / "mastered.wav"
    mastered.write_bytes(payload)
    mt = MasterTarget.from_defaults(ws.effective_config())
    write_mastered_hash(ws.project, mt, master_fingerprint(ws.project, mt))
    ep_wav = ws.project.export_dir() / "episode.wav"
    ep_wav.parent.mkdir(parents=True, exist_ok=True)
    ep_wav.write_bytes(payload)
    settings_res = read_export_settings(ws.path)
    applied = settings_res.get("settings")
    write_export_render(
        ws.project,
        ws.project.history.head_id(),
        [ep_wav],
        export_id="exp-1",
        finished_at="2026-12-29T00:00:00Z",
        applied_settings=applied if isinstance(applied, dict) else None,
        mastered_sha256=cached_file_sha256(mastered),
    )


@pytest.fixture
def project(minimal_project: Path, sample_wav: Path) -> Path:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    _record_current_export(ws, sample_wav)
    return minimal_project


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int, bool]]:
    calls: list[tuple[str, int, bool]] = []

    def fake_ensure_viewer(
        project_path: str | Path,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        open_browser: bool = True,
        **_kwargs: Any,
    ) -> GuiLaunchResult:
        calls.append((host, port, open_browser))
        return GuiLaunchResult(
            ok=True,
            url=f"http://{host}:{port}/?project={project_path}",
            host=host,
            port=port,
            project_path=str(project_path),
            already_running=False,
            opened_browser=open_browser,
        )

    monkeypatch.setattr(app_services, "ensure_viewer", fake_ensure_viewer)
    monkeypatch.setattr(ds_module, "ensure_viewer", fake_ensure_viewer)
    return calls


@pytest.mark.asyncio
async def test_gui_cli_mcp_network_launch_parity_at_required_and_off(
    project: Path,
    launched: list[tuple[str, int, bool]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GUI, CLI, and MCP obey the exact same authorization decision at required and off."""
    _set_review(project, "required")
    client = TestClient(create_app())

    # 1) GUI agent HTTP call waits for host approval.
    gui_res = client.post(
        "/api/shares/network-viewer",
        headers={"X-Sharecut-Agent": "claude-code"},
        json={"path": str(project), "host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
    )
    assert gui_res.status_code == 202, gui_res.text
    gui_body = gui_res.json()
    assert gui_body["status"] == "pending_host_approval"
    (proposal_id,) = gui_body["proposal_ids"]
    assert launched == []

    # 2) MCP twin queues/deduplicates the exact same held proposal.
    mcp_res = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert not mcp_res.is_error, mcp_res.content[0].text
    mcp_body = json.loads(mcp_res.content[0].text)
    assert mcp_body["status"] == "pending_host_approval"
    assert mcp_body["duplicate_of"] == proposal_id
    assert launched == []

    # 3) CLI foreground AND --background twins deduplicate the exact same held proposal.
    monkeypatch.setenv("CLAUDECODE", "1")
    for extra in ([], ["--background"]):
        cli_res = CLI_RUNNER.invoke(
            cli_app,
            [
                "gui",
                "--project",
                str(project),
                "--host",
                LAN_HOST,
                "--port",
                str(LAN_PORT),
                "--no-open",
                *extra,
            ],
        )
        assert cli_res.exit_code == 0, cli_res.output
        assert cli_res.stdout.startswith("Held for host review: ")
        assert proposal_id in cli_res.stdout
    assert launched == []

    # Pending proposal carries actual agent author in project state.
    (held_item,) = [e for e in load_project(project).edit_decisions if e.id == proposal_id]
    assert held_item.author == "agent:claude-code"
    assert held_item.command_proposal is not None
    assert held_item.command_proposal.command_type == "OpenNetworkViewer"

    # 4) Switching agent_review to "off" changes nothing: all three still wait.
    _set_review(project, "off")
    gui_off = client.post(
        "/api/shares/network-viewer",
        headers={"X-Sharecut-Agent": "claude-code"},
        json={"path": str(project), "host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
    )
    assert gui_off.status_code == 202, gui_off.text
    assert gui_off.json()["duplicate_of"] == proposal_id

    mcp_off = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert not mcp_off.is_error, mcp_off.content[0].text
    assert json.loads(mcp_off.content[0].text)["duplicate_of"] == proposal_id

    for extra in ([], ["--background"]):
        cli_off = CLI_RUNNER.invoke(
            cli_app,
            [
                "gui",
                "--project",
                str(project),
                "--host",
                LAN_HOST,
                "--port",
                str(LAN_PORT),
                "--no-open",
                *extra,
            ],
        )
        assert cli_off.exit_code == 0, cli_off.output
        assert cli_off.stdout.startswith("Held for host review: ")
        assert proposal_id in cli_off.stdout
    assert launched == []

    # Loopback still runs at once for the assistant.
    loopback = await _mcp_call(project, "open_gui_tool", port=LAN_PORT, open_browser=False)
    assert not loopback.is_error, loopback.content[0].text
    assert launched == [("127.0.0.1", LAN_PORT, False)]


@pytest.mark.asyncio
async def test_a_scoped_approval_lets_every_surface_launch_at_off(
    project: Path,
    launched: list[tuple[str, int, bool]],
) -> None:
    _set_review(project, "off")
    grant_delegated_sharing_approval(
        project,
        action="launch_network_viewer",
        scope_key=launch_scope_key(LAN_HOST, LAN_PORT),
        actor_slug="claude-code",
    )
    gui_res = TestClient(create_app()).post(
        "/api/shares/network-viewer",
        headers={"X-Sharecut-Agent": "claude-code"},
        json={"path": str(project), "host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
    )
    assert gui_res.status_code == 200, gui_res.text
    mcp_res = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert not mcp_res.is_error, mcp_res.content[0].text
    assert json.loads(mcp_res.content[0].text)["ok"] is True
    cli_res = CLI_RUNNER.invoke(
        cli_app,
        [
            "gui",
            "--project",
            str(project),
            "--host",
            LAN_HOST,
            "--port",
            str(LAN_PORT),
            "--no-open",
            "--background",
        ],
        env={"CLAUDECODE": "1"},
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert json.loads(cli_res.stdout)["ok"] is True
    assert launched == [(LAN_HOST, LAN_PORT, False)] * 3

    # Command journal preserves the actual agent actor.
    rows = DocumentSyncService.open(project).store.commands_after(0)
    applied = [r for r in rows if r["type"] == "OpenNetworkViewer"]
    assert len(applied) == 3
    assert all(r["audit"]["actor_kind"] == "host_agent" for r in applied)
    assert all(r["audit"]["actor_author"] == "agent:claude-code" for r in applied)


@pytest.mark.asyncio
async def test_studio_approve_resumes_without_rerunning_and_honors_scoped_approval(
    project: Path,
    launched: list[tuple[str, int, bool]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Approving in Studio launches immediately without rerunning and mints a scoped approval."""
    _set_review(project, "required")

    # Agent asks via MCP -> held in Studio Review Queue.
    held = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert not held.is_error, held.content[0].text
    (proposal_id,) = json.loads(held.content[0].text)["proposal_ids"]
    assert launched == []
    history_before_approve = len(load_project(project).history.entries)

    # Host approves the specific held action in Studio via ApproveEdits.
    client = TestClient(create_app())
    approve_res = client.post(
        "/api/document/command",
        params={"path": str(project)},
        json={
            "type": "ApproveEdits",
            "payload": {"ids": [proposal_id]},
            "client_id": "studio-host",
            "role": "viewer",
        },
    )
    assert approve_res.status_code == 200, approve_res.text
    approve_result = approve_res.json()["command"]["payload"]["result"]
    assert approve_result["approved_ids"] == [proposal_id]
    assert approve_result["held"] == []

    # Resumed immediately inside Studio without rerunning any command or adding a History step.
    assert launched == [(LAN_HOST, LAN_PORT, False)]
    assert len(load_project(project).history.entries) == history_before_approve
    assert not [e for e in load_project(project).edit_decisions if e.id == proposal_id]

    # Scoped host approval is now active and honored across GUI, CLI, and MCP at required.
    grants = list_delegated_sharing_approvals(project, action="launch_network_viewer")
    assert len(grants) == 1
    assert grants[0]["scope_key"] == launch_scope_key(LAN_HOST, LAN_PORT)
    assert grants[0]["actor_slug"] == "claude-code"
    assert grants[0]["active"] is True

    # Subsequent MCP, CLI, and GUI calls for the approved scope run directly without holding.
    mcp_again = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert not mcp_again.is_error
    assert json.loads(mcp_again.content[0].text)["ok"] is True

    monkeypatch.setenv("CLAUDECODE", "1")
    cli_again = CLI_RUNNER.invoke(
        cli_app,
        [
            "gui",
            "--project",
            str(project),
            "--host",
            LAN_HOST,
            "--port",
            str(LAN_PORT),
            "--no-open",
            "--background",
        ],
    )
    assert cli_again.exit_code == 0, cli_again.output
    assert json.loads(cli_again.stdout)["ok"] is True

    gui_again = client.post(
        "/api/shares/network-viewer",
        headers={"X-Sharecut-Agent": "claude-code"},
        json={"path": str(project), "host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
    )
    assert gui_again.status_code == 200, gui_again.text
    assert gui_again.json()["ok"] is True

    # POST /api/document/command with role=agent + X-Sharecut-Agent also honors the slug-scoped approval.
    doc_again = client.post(
        "/api/document/command",
        params={"path": str(project)},
        headers={"X-Sharecut-Agent": "claude-code"},
        json={
            "type": "OpenNetworkViewer",
            "payload": {"host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
            "client_id": "http-agent",
            "role": "agent",
        },
    )
    assert doc_again.status_code == 200, doc_again.text
    assert doc_again.json()["command"]["payload"]["result"]["ok"] is True
    assert len(launched) == 5

    # Scope isolation: a different LAN host or different agent slug still waits for review.
    other_host = await _mcp_call(
        project, "open_gui_tool", host=OTHER_LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert json.loads(other_host.content[0].text)["status"] == "pending_host_approval"
    other_agent = client.post(
        "/api/shares/network-viewer",
        headers={"X-Sharecut-Agent": "codex"},
        json={"path": str(project), "host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
    )
    assert other_agent.status_code == 202
    assert other_agent.json()["status"] == "pending_host_approval"

    # Activity preserves actual actor (agent:claude-code) on the resumed and scoped launches.
    activity = client.get("/api/shares/activity", params={"path": str(project)}).json()["activity"]
    launch_events = [row for row in activity if row["action"] == "launch_network_viewer"]
    assert len(launch_events) >= 4
    assert all(row["actor_kind"] == "host_agent" for row in launch_events)
    assert all(row["actor_author"] == "agent:claude-code" for row in launch_events)
    assert all(row["grant_id"] == grants[0]["grant_id"] for row in launch_events)


@pytest.mark.asyncio
async def test_denied_request_launches_nothing_and_grants_nothing(
    project: Path,
    launched: list[tuple[str, int, bool]],
) -> None:
    """Rejecting a held request leaves nothing launched and grants no scoped approval."""
    _set_review(project, "required")
    held = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    (proposal_id,) = json.loads(held.content[0].text)["proposal_ids"]

    client = TestClient(create_app())
    reject_res = client.post(
        "/api/document/command",
        params={"path": str(project)},
        json={
            "type": "RejectEdits",
            "payload": {"ids": [proposal_id]},
            "client_id": "studio-host",
            "role": "viewer",
        },
    )
    assert reject_res.status_code == 200, reject_res.text
    assert launched == []
    assert list_delegated_sharing_approvals(project, include_inactive=True) == []

    # Re-requesting after rejection still requires host review.
    again = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert json.loads(again.content[0].text)["status"] == "pending_host_approval"


@pytest.mark.asyncio
async def test_scoped_approval_expiry_and_revocation_re_gate_all_surfaces(
    project: Path,
    launched: list[tuple[str, int, bool]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expired or revoked scoped approvals immediately stop authorizing GUI, CLI, and MCP."""
    _set_review(project, "required")
    client = TestClient(create_app())
    now = datetime.now(UTC)
    soon = (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    past = (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")

    # 1) Expired grant is never honored.
    expired_grant = grant_delegated_sharing_approval(
        project,
        action="launch_network_viewer",
        scope_key=launch_scope_key(LAN_HOST, LAN_PORT),
        actor_slug="claude-code",
        expires_at=past,
        now=now - timedelta(hours=1),
    )
    assert expired_grant["active"] is True
    listed_at_now = list_delegated_sharing_approvals(
        project, action="launch_network_viewer", include_inactive=True, now=now
    )
    assert listed_at_now[0]["grant_id"] == expired_grant["grant_id"]
    assert listed_at_now[0]["active"] is False
    decision_expired = authorize_delegated_sharing(
        project,
        "launch_network_viewer",
        actor=HostAgent(AgentSlug("claude-code"), "mcp"),
        host=LAN_HOST,
        port=LAN_PORT,
        now=now,
    )
    assert decision_expired.verdict == "hold"
    assert decision_expired.prior_grant_state == "expired"

    # 2) Active grant via Studio HTTP works across GUI, CLI, and MCP.
    created = client.post(
        "/api/shares/approvals",
        json={
            "path": str(project),
            "action": "launch_network_viewer",
            "scope_key": launch_scope_key(LAN_HOST, LAN_PORT),
            "actor_slug": "claude-code",
            "expires_at": (datetime.now(UTC) + timedelta(hours=1))
            .isoformat()
            .replace("+00:00", "Z"),
        },
    )
    assert created.status_code == 200, created.text
    grant_id = created.json()["approval"]["grant_id"]
    assert created.json()["approval"]["active"] is True

    # Assistant cannot self-grant or revoke host approvals.
    for method_path, payload in (
        (
            "/api/shares/approvals",
            {
                "path": str(project),
                "action": "launch_network_viewer",
                "scope_key": launch_scope_key(LAN_HOST, LAN_PORT),
                "expires_at": soon,
            },
        ),
        (f"/api/shares/approvals/{grant_id}/revoke", {"path": str(project)}),
    ):
        denied = client.post(
            method_path,
            headers={"X-Sharecut-Agent": "claude-code"},
            json=payload,
        )
        assert denied.status_code == 403, denied.text
        assert denied.headers.get("X-Sharecut-Error-Code") == "actor_not_permitted"

    # While active, MCP launches immediately.
    mcp_ok = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert json.loads(mcp_ok.content[0].text)["ok"] is True
    assert len(launched) == 1

    # 3) Host revokes the approval -> GUI, CLI, and MCP immediately return to hold.
    revoked = client.post(
        f"/api/shares/approvals/{grant_id}/revoke",
        json={"path": str(project)},
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["approval"]["active"] is False
    assert revoked.json()["approval"]["revoked_at"] is not None

    decision_revoked = authorize_delegated_sharing(
        project,
        "launch_network_viewer",
        actor=HostAgent(AgentSlug("claude-code"), "mcp"),
        host=LAN_HOST,
        port=LAN_PORT,
    )
    assert decision_revoked.verdict == "hold"
    assert decision_revoked.prior_grant_state == "revoked"

    gui_held = client.post(
        "/api/shares/network-viewer",
        headers={"X-Sharecut-Agent": "claude-code"},
        json={"path": str(project), "host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
    )
    assert gui_held.status_code == 202
    assert gui_held.json()["status"] == "pending_host_approval"

    mcp_held = await _mcp_call(
        project, "open_gui_tool", host=LAN_HOST, port=LAN_PORT, open_browser=False
    )
    assert json.loads(mcp_held.content[0].text)["status"] == "pending_host_approval"

    monkeypatch.setenv("CLAUDECODE", "1")
    cli_held = CLI_RUNNER.invoke(
        cli_app,
        [
            "gui",
            "--project",
            str(project),
            "--host",
            LAN_HOST,
            "--port",
            str(LAN_PORT),
            "--no-open",
            "--background",
        ],
    )
    assert cli_held.exit_code == 0
    assert cli_held.stdout.startswith("Held for host review: ")
    assert len(launched) == 1


@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
@pytest.mark.parametrize("review", ["required", "off"])
def test_guest_boundaries_remain_strictly_closed(
    project: Path,
    role: str,
    review: AgentReview,
) -> None:
    """Guests never obtain host delegated-sharing authority, even at off or with host grants."""
    _set_review(project, review)
    grant = grant_delegated_sharing_approval(
        project,
        action="launch_network_viewer",
        scope_key=launch_scope_key(LAN_HOST, LAN_PORT),
        actor_slug=None,
    )
    guest = Guest("sh_guest", f"guest:{role}", frozenset(capabilities_for_role(role)), "Dana")

    for action in ALL_DELEGATED_ACTIONS:
        decision = authorize_delegated_sharing(
            project,
            action,
            actor=guest,
            host=LAN_HOST if action == "launch_network_viewer" else None,
            port=LAN_PORT if action == "launch_network_viewer" else None,
        )
        assert decision.verdict == "refuse"
        assert decision.code == "actor_not_permitted"

    with acting_as(guest):
        with pytest.raises(CodedPermissionError) as launch_exc:
            launch_viewer_for_sharing(project, host=LAN_HOST, port=LAN_PORT, open_browser=False)
        assert launch_exc.value.code == "actor_not_permitted"

        with pytest.raises(CodedPermissionError) as share_exc:
            ShareService(ProjectWorkspace.open(project)).create_for_host(role="editor")
        assert share_exc.value.code == "actor_not_permitted"

        with pytest.raises(CodedPermissionError) as room_exc:
            ShareService(ProjectWorkspace.open(project)).create_record_room()
        assert room_exc.value.code == "actor_not_permitted"

        with pytest.raises(CodedPermissionError) as grant_exc:
            grant_delegated_sharing_approval(
                project,
                action="launch_network_viewer",
                scope_key=launch_scope_key(LAN_HOST, LAN_PORT),
            )
        assert grant_exc.value.code == "actor_not_permitted"

        with pytest.raises(CodedPermissionError) as revoke_exc:
            revoke_delegated_sharing_approval(project, grant["grant_id"])
        assert revoke_exc.value.code == "actor_not_permitted"

        with pytest.raises(CodedPermissionError):
            list_delegated_sharing_approvals(project)
        with pytest.raises(CodedPermissionError):
            list_delegated_sharing_activity(project)

    # Guest cannot submit OpenNetworkViewer through DocumentSyncService either.
    svc = DocumentSyncService.open(project)
    with pytest.raises(CodedPermissionError) as doc_exc:
        svc.submit(
            DocumentCommand(
                type="OpenNetworkViewer",
                payload={"host": LAN_HOST, "port": LAN_PORT, "open_browser": False},
                client_id=guest.client_id,
                role="guest",
                client_seq=None,
            ),
            actor=guest,
        )
    assert doc_exc.value.code == "share_capability_required"

    # Relayed guest-like HTTP requests are refused on host sharing endpoints.
    client = TestClient(create_app())
    for endpoint, payload in (
        (
            "/api/shares/approvals",
            {
                "path": str(project),
                "action": "launch_network_viewer",
                "scope_key": "host:192.168.1.42:8765",
            },
        ),
        ("/api/shares/network-viewer", {"path": str(project), "host": LAN_HOST, "port": LAN_PORT}),
    ):
        relayed = client.post(endpoint, headers={"x-sharecut-relayed": "1"}, json=payload)
        assert relayed.status_code == 403, relayed.text

    # OpenNetworkViewer is masked from guest views and events.
    assert "OpenNetworkViewer" in HOST_ONLY_COMMANDS
    masked = sanitize_guest_document_event(
        {
            "type": "document.applied",
            "command": {
                "type": "OpenNetworkViewer",
                "role": "agent",
                "payload": {"host": LAN_HOST, "port": LAN_PORT},
            },
        }
    )
    assert masked["command"]["type"] == "ExternalMutate"
    applied_masked = guest_applied_row(
        {
            "id": "e1",
            "reason": f"Open Studio on {LAN_HOST}:{LAN_PORT}",
            "params": {"command_type": "OpenNetworkViewer", "host": LAN_HOST},
        }
    )
    assert LAN_HOST not in str(applied_masked["reason"])
    assert applied_masked["params"] == {}

    # Held proposal is hidden from guest project view.
    _set_review(project, "required")
    revoke_delegated_sharing_approval(
        project, grant["grant_id"], actor=HostPerson("studio", "host-gui")
    )
    with acting_as(HostAgent(AgentSlug("claude-code"), "mcp")):
        with pytest.raises(HeldForHost):
            launch_viewer_for_sharing(project, host=LAN_HOST, port=LAN_PORT, open_browser=False)
    view = sanitize_guest_project_view(
        {"pending_edits": [e.model_dump(mode="json") for e in load_project(project).edit_decisions]}
    )
    assert view["pending_edits"] == []


@pytest.mark.asyncio
async def test_share_and_room_activity_preserves_actual_actor_without_leaking_secrets(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Share/room ops work identically across GUI, CLI, and MCP and record actor without tokens."""
    _set_review(project, "required")
    client = TestClient(create_app())

    # GUI (host person) creates editor share.
    gui_share = client.post(
        "/api/shares",
        json={"path": str(project), "role": "editor"},
    )
    assert gui_share.status_code == 200, gui_share.text
    gui_token = gui_share.json()["share"]["token"]

    # MCP (host agent) creates editor share and record room.
    mcp_share = await _mcp_call(project, "create_review_share_tool", role="editor")
    assert not mcp_share.is_error, mcp_share.content[0].text
    mcp_token = json.loads(mcp_share.content[0].text)["token"]

    mcp_room = await _mcp_call(project, "create_record_room_tool")
    assert not mcp_room.is_error, mcp_room.content[0].text
    room_payload = json.loads(mcp_room.content[0].text)
    guest_token = room_payload["guest"]["token"]
    producer_token = room_payload["producer"]["token"]

    # CLI (host agent) creates editor share.
    monkeypatch.setenv("CLAUDECODE", "1")
    cli_share = CLI_RUNNER.invoke(
        cli_app,
        ["review", "share", "--project", str(project), "--role", "editor"],
    )
    assert cli_share.exit_code == 0, cli_share.output

    activity = list_delegated_sharing_activity(project)
    serialized = json.dumps(activity)
    # Tokens and raw invite URLs must NEVER appear in Activity.
    for secret in (gui_token, mcp_token, guest_token, producer_token, "/r/", "/rec/"):
        assert secret not in serialized

    actors = {(row["action"], row["actor_kind"], row["actor_author"]) for row in activity}
    assert ("create_review_share", "host_person", None) in actors
    assert ("create_review_share", "host_agent", "agent:claude-code") in actors
    assert ("create_record_room", "host_agent", "agent:claude-code") in actors
    room_rows = [row for row in activity if row["action"] == "create_record_room"]
    assert len(room_rows) == 1


@pytest.mark.asyncio
async def test_unrelated_review_gates_and_host_only_privileges_stay_intact(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delegated sharing grants never weaken SetAgentReview or unrelated host-only gates."""
    _set_review(project, "required")
    grant_delegated_sharing_approval(
        project,
        action="launch_network_viewer",
        scope_key=launch_scope_key(LAN_HOST, LAN_PORT),
        actor_slug="claude-code",
    )

    # SetAgentReview stays host-only.
    monkeypatch.setenv("CLAUDECODE", "1")
    flip = CLI_RUNNER.invoke(
        cli_app, ["episode", "set-agent-review", "--project", str(project), "--mode", "off"]
    )
    assert flip.exit_code != 0
    assert load_project(project).meta.agent_review == "required"

    # Unrelated host-only / gated tools stay refused at required.
    room = await _mcp_call(project, "create_record_room_tool")
    assert not room.is_error
    notes_on = await _mcp_call(project, "record_guests_see_notes_tool", enabled=True)
    assert notes_on.is_error
    assert notes_on.structured_content["error_code"] == "actor_not_permitted"

    listen_token = ShareService(ProjectWorkspace.open(project)).create_for_host(listen=True)[
        "token"
    ]
    repin = await _mcp_call(project, "update_listen_link_tool", token=listen_token)
    assert repin.is_error
    assert repin.structured_content["error_code"] == "actor_not_permitted"

    # GUI HTTP Listen-link repin / undo with X-Sharecut-Agent must also return 403 at required.
    client = TestClient(create_app())
    for endpoint in (
        f"/api/shares/{listen_token}/listen-update",
        f"/api/shares/{listen_token}/listen-undo",
    ):
        gui_repin = client.post(
            endpoint,
            headers={"X-Sharecut-Agent": "claude-code"},
            json={"path": str(project)},
        )
        assert gui_repin.status_code == 403, gui_repin.text
        assert gui_repin.headers.get("X-Sharecut-Error-Code") == "actor_not_permitted"

    # Non-loopback CLI without --project stays refused for an assistant.
    no_proj = CLI_RUNNER.invoke(cli_app, ["gui", "--host", LAN_HOST, "--no-open"])
    assert no_proj.exit_code != 0


def test_adapters_do_not_reintroduce_split_delegated_sharing_refusals() -> None:
    """Anti-drift guard: GUI, CLI, and MCP must share the service decision, not fork refusals."""
    root = Path(__file__).resolve().parents[1]

    # 1) MCP gui tool must not call refuse_host_agent or ensure_viewer directly.
    mcp_gui_src = (root / "src/podcast_mcp/mcp/tools/gui.py").read_text(encoding="utf-8")
    mcp_tree = ast.parse(mcp_gui_src)
    mcp_names = {node.id for node in ast.walk(mcp_tree) if isinstance(node, ast.Name)} | {
        alias.name
        for node in ast.walk(mcp_tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert "refuse_host_agent" not in mcp_names
    assert "ensure_viewer" not in mcp_names
    assert "launch_viewer_for_sharing" in mcp_names

    # 2) CLI agent_policy must classify "gui" in SUBMITS_WHEN_HELD, never WAITS.
    assert "gui" in agent_policy.SUBMITS_WHEN_HELD
    assert "gui" not in agent_policy.WAITS

    # 3) CLI gui and GUI shares router must delegate to the shared service authority.
    cli_gui_src = (root / "src/podcast_mcp/cli/gui.py").read_text(encoding="utf-8")
    assert "launch_viewer_for_sharing" in cli_gui_src
    assert "authorize_delegated_sharing" in cli_gui_src
    assert "ensure_viewer" not in cli_gui_src

    gui_shares_src = (root / "src/podcast_mcp/gui/routes/shares.py").read_text(encoding="utf-8")
    assert "launch_viewer_for_sharing" in gui_shares_src
    assert "ensure_viewer" not in gui_shares_src


def test_scoped_sharing_gate_rejects_malformed_ports_and_guest_recovery_links(
    project: Path,
) -> None:
    """Slice 1 Judge polish: malformed port bounds, Guest recovery link refusal, room revoke Activity."""
    from podcast_mcp.services.document_sync.policy import (
        Verdict,
        apply_scoped_sharing_gate,
        open_gate,
    )

    ws = ProjectWorkspace.open(project)
    _set_review(project, "required")
    ws.reload()
    grant_delegated_sharing_approval(
        project,
        action="launch_network_viewer",
        scope_key=launch_scope_key(LAN_HOST, 1),
        actor_slug="claude-code",
    )
    agent = HostAgent(slug=AgentSlug("claude-code"), client_id="mcp:claude-code")
    hold_gate = open_gate(agent, "OpenNetworkViewer", None, project=ws.project)
    assert hold_gate.verdict is Verdict.HOLD
    for bad_port in (True, False, 0, -1, 65536, "8765"):
        updated = apply_scoped_sharing_gate(
            hold_gate,
            "OpenNetworkViewer",
            {"host": LAN_HOST, "port": bad_port},
            agent,
            project,
        )
        assert updated.verdict is Verdict.HOLD, (
            f"malformed port {bad_port!r} must never match grant"
        )

    # Direct Guest refusal on record recovery link helpers.
    service = ShareService(ws)
    guest = Guest("sh_g", "guest:editor", frozenset(capabilities_for_role("editor")), "Guest")
    with acting_as(guest):
        with pytest.raises(CodedPermissionError) as create_exc:
            service.create_record_recovery_link(session_id="s1", participant_id="p1")
        assert create_exc.value.code == "actor_not_permitted"
        with pytest.raises(CodedPermissionError) as revoke_exc:
            service.revoke_record_recovery_link(session_id="s1", participant_id="p1")
        assert revoke_exc.value.code == "actor_not_permitted"

    # Non-restorable room revoke logs one top-level revoke_record_room row (no duplicate revoke_share).
    room = service.create_record_room()
    before_len = len(list_delegated_sharing_activity(project))
    service.revoke_room(room["session_id"])
    added = list_delegated_sharing_activity(project)
    new_actions = [row["action"] for row in added[: len(added) - before_len]]
    assert new_actions == ["revoke_record_room"]

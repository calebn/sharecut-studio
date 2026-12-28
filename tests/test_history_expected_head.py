"""History moves guarded by the head entry the caller saw (#1031 toast Undo)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from actors import HOST_PERSON
from podcast_mcp.cli.main import app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import EditDecision, EditDecisionType, HistoryEntry
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.history import HISTORY_ROOT_ID, ProjectHistory
from podcast_mcp.project.history.manager import StaleHistoryError
from podcast_mcp.project.store import HISTORY_ENTRY_LIMIT, history_index_path, history_snapshot_path
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_sanitize import (
    sanitize_guest_document_event,
    sanitize_guest_project_view,
)
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document.history_results import HistoryStatusResult
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.errors import DocumentConflictError

pytestmark = pytest.mark.usefixtures("mcp_acts_as_host")

runner = CliRunner()


def _decision(decision_id: str, start: float) -> EditDecision:
    return EditDecision(
        id=decision_id,
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=start,
        end=start + 0.5,
        reason="noise",
        applied=False,
    )


def _seed(project_path: Path) -> None:
    ws = ProjectWorkspace.open(project_path)
    ws.project.edit_decisions = [_decision("host-hit", 1.0)]
    ws.save()
    ws.record_snapshot("initial", force=True)


def _pad_history_to_cap(project_path: Path) -> None:
    """Fill history up to HISTORY_ENTRY_LIMIT with real snapshot files of the current state."""
    ws = ProjectWorkspace.open(project_path)
    with ws.transaction() as project:
        history = project.history
        index = history_index_path(project)
        current = history.entries[history.cursor]
        body = (project.workspace_path() / current.snapshot_file).read_bytes()
        pad = []
        for i in range(HISTORY_ENTRY_LIMIT - len(history.entries)):
            entry_id = f"{i:012x}"
            path = history_snapshot_path(index, entry_id)
            path.write_bytes(body)
            rel = path.relative_to(project.workspace_path()).as_posix()
            pad.append(HistoryEntry(id=entry_id, label=f"pad {i}", snapshot_file=rel))
        project.history = ProjectHistory(
            cursor=history.cursor + len(pad), entries=[*pad, *history.entries]
        )
        ws.save()


def _agent_edit(project_path: Path, decision_id: str = "agent-cut") -> None:
    ProjectWorkspace.open(project_path).mutate(
        "before agent cut",
        "after agent cut",
        lambda project: project.edit_decisions.append(_decision(decision_id, 4.0)),
    )


def _host_reject(svc: DocumentSyncService) -> dict:
    return svc.submit(
        DocumentCommand(
            type="RejectEdits",
            payload={"ids": ["host-hit"]},
            client_id="tab",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )


def _undo(svc: DocumentSyncService, expected_head_id: str | None, seq: int = 2) -> dict:
    return svc.submit(
        DocumentCommand(
            type="UndoHistory",
            payload={"expected_head_id": expected_head_id},
            client_id="tab",
            role="viewer",
            client_seq=seq,
        ),
        actor=HOST_PERSON,
    )


def _status(project_path: Path) -> HistoryStatusResult:
    return HistoryService(ProjectWorkspace.open(project_path)).status()


def _decision_ids(project_path: Path) -> set[str]:
    return {e.id for e in ProjectWorkspace.open(project_path).project.edit_decisions}


def test_a_host_command_reply_names_the_history_entry_it_recorded(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)

    reply = _host_reject(svc)

    head = _status(minimal_project).head_id
    assert reply["history_head_id"] == head
    assert svc.document_snapshot(projection="shell")["history"]["head_id"] == head


def test_toast_undo_at_the_history_cap_refuses_once_an_agent_edit_lands(minimal_project):
    _seed(minimal_project)
    _pad_history_to_cap(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    toast_entry = _host_reject(svc)["history_head_id"]
    cursor_after_host = _status(minimal_project).cursor

    _agent_edit(minimal_project)

    after_agent = _status(minimal_project)
    assert cursor_after_host == after_agent.cursor == HISTORY_ENTRY_LIMIT - 1
    assert after_agent.head_id != toast_entry
    with pytest.raises(DocumentConflictError) as refused:
        _undo(svc, toast_entry)
    assert refused.value.code == "history_stale"
    assert "agent-cut" in _decision_ids(minimal_project)
    assert _status(minimal_project).head_id == after_agent.head_id


def test_toast_undo_refuses_when_an_agent_edit_lands_before_the_click(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    toast_entry = _host_reject(svc)["history_head_id"]
    journal_head = svc.document_snapshot(projection="comments")["server_seq"]

    _agent_edit(minimal_project)

    with pytest.raises(DocumentConflictError) as refused:
        _undo(svc, toast_entry)
    assert refused.value.code == "history_stale"
    assert "agent-cut" in _decision_ids(minimal_project)
    assert svc.document_snapshot(projection="comments")["server_seq"] == journal_head


def test_toast_undo_reverts_its_own_change_while_it_is_still_the_head(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    toast_entry = _host_reject(svc)["history_head_id"]
    assert _decision_ids(minimal_project) == set()

    reply = _undo(svc, toast_entry)

    assert reply["ok"] is True
    assert _decision_ids(minimal_project) == {"host-hit"}


def test_toolbar_undo_skips_preview_render_at_tip(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    _host_reject(svc)
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate(
        "before render preview",
        "after render preview",
        lambda p: p.edit_decisions.append(_decision("render-side-effect", 3.0)),
        operation="render_preview",
    )
    preview_head = _status(minimal_project).head_id

    reply = _undo(svc, preview_head)

    assert reply["ok"] is True
    assert _decision_ids(minimal_project) == {"host-hit"}


def _preview_render(project_path: Path, decision_id: str) -> None:
    ProjectWorkspace.open(project_path).mutate(
        "before render preview",
        "after render preview",
        lambda p: p.edit_decisions.append(_decision(decision_id, 3.0)),
        operation="render_preview",
    )


def test_document_snapshot_separates_the_edit_from_its_preview(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    edit_head = _host_reject(svc)["history_head_id"]
    _preview_render(minimal_project, "render-1")
    preview_head = _status(minimal_project).head_id
    assert preview_head != edit_head

    for projection in ("shell", "detail", "full", "comments"):
        history = svc.document_snapshot(projection=projection)["history"]
        assert history["head_id"] == preview_head
        assert history["edit_head_id"] == edit_head


def test_a_second_undo_after_two_approvals_each_followed_by_a_preview_reverts_the_first(
    minimal_project,
):
    """Two edits, each with its own auto preview, undo one at a time (#1675).

    The first Undo lands on the first edit's preview. The next one must revert that edit,
    not step onto the edit entry itself, which shows the same edits and looks like a no-op."""
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    _host_reject(svc)
    _preview_render(minimal_project, "render-1")
    _agent_edit(minimal_project)
    _preview_render(minimal_project, "render-2")

    _undo(svc, _status(minimal_project).head_id, seq=2)
    assert _decision_ids(minimal_project) == {"render-1"}

    _undo(svc, _status(minimal_project).head_id, seq=3)

    assert _decision_ids(minimal_project) == {"host-hit"}


def test_toast_undo_still_reverts_its_change_after_a_preview_render_landed(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    toast_entry = _host_reject(svc)["history_head_id"]
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate(
        "before render preview",
        "after render preview",
        lambda p: p.edit_decisions.append(_decision("render-side-effect", 3.0)),
        operation="render_preview",
    )
    assert _status(minimal_project).head_id != toast_entry

    reply = _undo(svc, toast_entry)

    assert reply["ok"] is True
    assert _decision_ids(minimal_project) == {"host-hit"}


def test_undo_naming_a_preview_head_reverts_the_edit_under_the_previews(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    _host_reject(svc)
    _preview_render(minimal_project, "render-1")
    seen = _status(minimal_project).head_id
    _preview_render(minimal_project, "render-2")

    reply = _undo(svc, seen)

    assert reply["ok"] is True
    assert _decision_ids(minimal_project) == {"host-hit"}


def test_toast_undo_refuses_when_an_edit_landed_after_the_preview_render(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    toast_entry = _host_reject(svc)["history_head_id"]
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate(
        "before render preview",
        "after render preview",
        lambda p: p.edit_decisions.append(_decision("render-side-effect", 3.0)),
        operation="render_preview",
    )
    _agent_edit(minimal_project)

    with pytest.raises(DocumentConflictError):
        _undo(svc, toast_entry)


def test_a_stale_cmd_z_refuses_and_a_fresh_one_undoes_the_latest_change(minimal_project):
    _seed(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    _host_reject(svc)
    seen_by_tab = _status(minimal_project).head_id

    _agent_edit(minimal_project)

    with pytest.raises(DocumentConflictError) as refused:
        _undo(svc, seen_by_tab)
    assert refused.value.code == "history_stale"
    assert "agent-cut" in _decision_ids(minimal_project)

    _undo(svc, _status(minimal_project).head_id, seq=3)
    assert "agent-cut" not in _decision_ids(minimal_project)


def test_a_stale_undo_over_http_is_a_coded_409(minimal_project):
    _seed(minimal_project)
    stale = _status(minimal_project).head_id
    _agent_edit(minimal_project)

    response = TestClient(create_app()).post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json={
            "type": "UndoHistory",
            "payload": {"expected_head_id": stale},
            "client_id": "tab",
            "role": "viewer",
            "client_seq": 1,
        },
    )

    assert response.status_code == 409
    assert response.headers["X-Sharecut-Error-Code"] == "history_stale"
    assert response.json()["detail"]["conflict"] is True
    assert "agent-cut" in _decision_ids(minimal_project)


def test_redo_refuses_a_stale_expected_head(minimal_project):
    _seed(minimal_project)
    _agent_edit(minimal_project)
    _agent_edit(minimal_project, "second-agent-cut")
    HistoryService(ProjectWorkspace.open(minimal_project)).undo()
    seen = _status(minimal_project).head_id
    HistoryService(ProjectWorkspace.open(minimal_project)).undo()

    with pytest.raises(StaleHistoryError):
        HistoryService(ProjectWorkspace.open(minimal_project)).redo(expected_head_id=seen)
    assert _status(minimal_project).head_id != seen


def test_mcp_undo_refuses_a_stale_expected_head_and_undoes_a_current_one(minimal_project):
    _seed(minimal_project)
    stale = _status(minimal_project).head_id
    _agent_edit(minimal_project)

    with pytest.raises(StaleHistoryError):
        mcp_server.history_undo(str(minimal_project), expected_head_id=stale)
    assert "agent-cut" in _decision_ids(minimal_project)

    mcp_server.history_undo(str(minimal_project), expected_head_id=_status(minimal_project).head_id)
    assert "agent-cut" not in _decision_ids(minimal_project)


@pytest.mark.asyncio
async def test_mcp_undo_tool_call_reports_history_stale(minimal_project):
    pytest.importorskip("mcp.client")
    from mcp.client import Client

    _seed(minimal_project)
    stale = _status(minimal_project).head_id
    _agent_edit(minimal_project)

    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            "history_undo",
            {"project_path": str(minimal_project), "expected_head_id": stale},
        )

    assert result.is_error is True
    assert result.structured_content["error_code"] == "history_stale"
    assert "agent-cut" in _decision_ids(minimal_project)


def test_cli_undo_refuses_a_stale_expected_head_and_undoes_a_current_one(minimal_project):
    _seed(minimal_project)
    stale = _status(minimal_project).head_id
    _agent_edit(minimal_project)

    refused = runner.invoke(
        app, ["undo", "--project", str(minimal_project), "--expected-head", stale]
    )
    assert refused.exit_code == 1
    assert "(code history_stale)" in refused.stderr
    assert "agent-cut" in _decision_ids(minimal_project)

    current = _status(minimal_project).head_id
    undone = runner.invoke(
        app, ["undo", "--project", str(minimal_project), "--expected-head", current]
    )
    assert undone.exit_code == 0, undone.output
    assert "agent-cut" not in _decision_ids(minimal_project)


def test_mcp_and_cli_without_an_expected_head_undo_whatever_is_latest(minimal_project):
    """Agents and scripts may undo "the latest change" on purpose; only the GUI and
    guest document plane must name the head they saw."""
    _seed(minimal_project)
    _agent_edit(minimal_project)
    mcp_server.history_undo(str(minimal_project))
    assert "agent-cut" not in _decision_ids(minimal_project)

    _agent_edit(minimal_project, "second-agent-cut")
    undone = runner.invoke(app, ["undo", "--project", str(minimal_project)])
    assert undone.exit_code == 0, undone.output
    assert "second-agent-cut" not in _decision_ids(minimal_project)


# --- An empty history is a head too -------------------------------------------------


def test_a_project_before_any_history_holds_the_root_head(minimal_project):
    assert ProjectHistory().head_id() == HISTORY_ROOT_ID
    assert _status(minimal_project).head_id == HISTORY_ROOT_ID
    shell = DocumentSyncService.open(minimal_project).document_snapshot(projection="shell")
    assert shell["history"]["head_id"] == HISTORY_ROOT_ID
    assert shell["project"]["history"]["head_id"] == HISTORY_ROOT_ID


def test_an_undo_that_saw_an_empty_history_refuses_once_an_agent_edit_lands(minimal_project):
    svc = DocumentSyncService.open(minimal_project)
    seen = svc.document_snapshot(projection="shell")["history"]["head_id"]

    _agent_edit(minimal_project)

    with pytest.raises(DocumentConflictError) as refused:
        _undo(svc, seen)
    assert refused.value.code == "history_stale"
    assert "agent-cut" in _decision_ids(minimal_project)


# --- The document plane always names the head it saw ---------------------------------


@pytest.mark.parametrize("command_type", ["UndoHistory", "RedoHistory"])
@pytest.mark.parametrize(
    "payload",
    [{}, {"expected_head_id": None}, {"expected_head_id": ""}],
    ids=["missing", "null", "empty"],
)
def test_a_document_history_move_without_the_head_it_saw_is_refused(
    minimal_project, command_type, payload
):
    _seed(minimal_project)
    _agent_edit(minimal_project)
    if command_type == "RedoHistory":
        HistoryService(ProjectWorkspace.open(minimal_project)).undo()
    before = _status(minimal_project)

    response = TestClient(create_app()).post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json={
            "type": command_type,
            "payload": payload,
            "client_id": "tab",
            "role": "viewer",
            "client_seq": 1,
        },
    )

    assert response.status_code in (400, 422), response.text
    assert _status(minimal_project).head_id == before.head_id


# --- Guests see the real head and are held to it -------------------------------------


def _editor_share(published_share) -> str:
    # The host's link: one made as the assistant (``mcp_acts_as_host``) is limited.
    with acting_as(HOST_PERSON):
        return published_share(capabilities=capabilities_for_role("editor"))[2]["token"]


def _guest_undo(client: TestClient, token: str, payload: dict, seq: int = 1):
    return client.post(
        f"/api/review/{token}/daw/document/command",
        json={
            "type": "UndoHistory",
            "payload": payload,
            "client_id": "guest-tab",
            "client_seq": seq,
            "role": "guest",
        },
    )


def test_a_guest_view_carries_the_opaque_head_and_no_history_labels(
    minimal_project, published_share
):
    _seed(minimal_project)
    _agent_edit(minimal_project)
    token = _editor_share(published_share)
    edit_head = _status(minimal_project).head_id
    _preview_render(minimal_project, "render-1")
    preview_head = _status(minimal_project).head_id
    assert preview_head != edit_head

    state = TestClient(create_app()).get(f"/api/review/{token}/daw/document/state").json()

    assert state["project"]["history"]["head_id"] == preview_head
    assert state["project"]["history"]["edit_head_id"] == edit_head
    assert state["project"]["history"]["groups"] == []
    assert state["history"]["head_id"] == preview_head
    assert state["history"]["edit_head_id"] == edit_head
    assert "agent cut" not in str(state)


def test_guest_history_sanitizers_keep_opaque_heads_only():
    host_history = {
        "cursor": 3,
        "head_id": "a1b2c3d4e5f6",
        "edit_head_id": "b1c2d3e4f5a6",
        "can_undo": True,
        "can_redo": False,
        "groups": [{"kind": "mutation", "title": "cut /Users/host/secret.wav"}],
    }
    view = sanitize_guest_project_view({"history": host_history})
    event = sanitize_guest_document_event(
        {"type": "Applied", "snapshot": {"server_seq": 4, "history": host_history}}
    )

    for history in (view["history"], event["snapshot"]["history"]):
        assert history["head_id"] == "a1b2c3d4e5f6"
        assert history["edit_head_id"] == "b1c2d3e4f5a6"
        assert history["groups"] == [] and history["entries"] == []
        assert "secret" not in str(history)

    host_history["edit_head_id"] = "/Users/host/secret.wav"
    assert "edit_head_id" not in sanitize_guest_project_view({"history": host_history})["history"]


def test_a_guest_undo_refuses_an_agent_edit_the_guest_never_saw(minimal_project, published_share):
    _seed(minimal_project)
    token = _editor_share(published_share)
    client = TestClient(create_app())
    seen = client.get(f"/api/review/{token}/daw/document/state").json()["project"]["history"][
        "head_id"
    ]

    _agent_edit(minimal_project)

    stale = _guest_undo(client, token, {"expected_head_id": seen})
    assert stale.status_code == 409, stale.text
    assert stale.headers["X-Sharecut-Error-Code"] == "history_stale"
    blind = _guest_undo(client, token, {"expected_head_id": None}, seq=2)
    assert blind.status_code in (400, 422), blind.text
    assert "agent-cut" in _decision_ids(minimal_project)

    current = _status(minimal_project).head_id
    refused = _guest_undo(client, token, {"expected_head_id": current}, seq=3)
    assert refused.status_code == 400, refused.text
    assert refused.headers["X-Sharecut-Error-Code"] == "nothing_of_yours_to_undo"
    assert refused.json() == {
        "detail": "There is nothing of yours to undo. The latest change is someone else's."
    }
    assert "agent-cut" in _decision_ids(minimal_project)
    assert _status(minimal_project).head_id == current


def test_undo_is_unavailable_when_only_previews_sit_under_the_cursor(minimal_project):
    """The GUI's Undo button reads this status, so it must say so or the press fails (#2168)."""
    _preview_render(minimal_project, "render-1")

    status = _status(minimal_project)

    assert status.can_undo is False
    with pytest.raises(ValueError, match="Nothing to undo"):
        HistoryService(ProjectWorkspace.open(minimal_project)).undo()


def test_undo_stays_available_when_an_edit_sits_under_the_preview(minimal_project):
    _seed(minimal_project)
    _agent_edit(minimal_project)
    _preview_render(minimal_project, "render-1")

    assert _status(minimal_project).can_undo is True


# --- Nothing to undo and nothing to redo are coded refusals --------------------------


def test_undo_and_redo_with_nothing_to_move_to_carry_codes(minimal_project):
    _seed(minimal_project)
    svc = HistoryService(ProjectWorkspace.open(minimal_project))

    with pytest.raises(ValueError, match="Nothing to undo") as undo:
        svc.undo()
    with pytest.raises(ValueError, match="Nothing to redo") as redo:
        svc.redo()

    assert undo.value.code == "nothing_to_undo"
    assert redo.value.code == "nothing_to_redo"


@pytest.mark.parametrize(
    ("command_type", "code"),
    [("UndoHistory", "nothing_to_undo"), ("RedoHistory", "nothing_to_redo")],
)
def test_the_host_route_answers_a_refused_move_with_its_code(minimal_project, command_type, code):
    _seed(minimal_project)
    _preview_render(minimal_project, "render-1")

    response = TestClient(create_app()).post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json={
            "type": command_type,
            "payload": {"expected_head_id": _status(minimal_project).head_id},
            "client_id": "tab",
            "role": "viewer",
            "client_seq": 1,
        },
    )

    assert response.status_code == 400, response.text
    assert response.headers["X-Sharecut-Error-Code"] == code


def test_a_guest_redo_with_nothing_to_redo_is_a_400_with_a_sentence(
    minimal_project, published_share, caplog
):
    _seed(minimal_project)
    token = _editor_share(published_share)
    client = TestClient(create_app())
    head = _status(minimal_project).head_id

    response = client.post(
        f"/api/review/{token}/daw/document/command",
        json={
            "type": "RedoHistory",
            "payload": {"expected_head_id": head},
            "client_id": "guest-tab",
            "client_seq": 1,
            "role": "guest",
        },
    )

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "There is nothing to redo."}
    assert response.headers["X-Sharecut-Error-Code"] == "nothing_to_redo"
    assert not [r for r in caplog.records if r.exc_info]
    assert _status(minimal_project).head_id == head


def test_mcp_redo_with_nothing_to_redo_reports_its_code(minimal_project):
    _seed(minimal_project)

    with pytest.raises(ValueError, match="Nothing to redo") as refused:
        mcp_server.history_redo(str(minimal_project))

    assert refused.value.code == "nothing_to_redo"


@pytest.mark.asyncio
async def test_mcp_redo_tool_call_reports_nothing_to_redo(minimal_project):
    pytest.importorskip("mcp.client")
    from mcp.client import Client

    _seed(minimal_project)

    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool("history_redo", {"project_path": str(minimal_project)})

    assert result.is_error is True
    assert (result.structured_content or {}).get("error_code") == "nothing_to_redo"
    assert "Nothing to redo" in result.structured_content["error"]

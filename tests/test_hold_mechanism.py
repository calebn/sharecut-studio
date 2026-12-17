from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON, guest_actor
from fixtures.command_samples import SAMPLES, build_fixture_project
from podcast_mcp.models import EditDecisionType, load_project
from podcast_mcp.services.collaboration.share import sanitize_guest_project_view
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync import policy as gate_policy
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.util.coded_error import CodedValueError

HELD_ID = "held-1"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("hold") / "template")


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    target = tmp_path / "cell"
    shutil.copytree(template.parent, target)
    return DocumentSyncService.open(target / template.name)


def _command(
    svc: DocumentSyncService, command_type: str, command_id: str | None = None, **override: Any
) -> DocumentCommand:
    payload = {**SAMPLES[command_type](svc.ws.project), **override}
    extra = {"command_id": command_id} if command_id else {}
    return DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=dict(validate_payload(command_type, payload)),
        client_id="agent",
        client_seq=None,
        role="agent",
        **extra,
    )


def _hold(svc: DocumentSyncService, **override: Any) -> str:
    svc.hold_for_test(_command(svc, "SetEnvelope", HELD_ID, **override), HOST_AGENT)
    return _held_items(svc)[-1].id


def _held_items(svc: DocumentSyncService) -> list[Any]:
    return [e for e in svc.ws.project.edit_decisions if e.type == EditDecisionType.COMMAND]


def _host(svc: DocumentSyncService, command_type: str, **payload: Any) -> dict[str, Any]:
    command = DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=dict(validate_payload(command_type, payload)),
        client_id="host",
        client_seq=None,
        role="editor",
    )
    reply = svc.submit(command, actor=HOST_PERSON, intent="apply")
    return dict(reply["command"]["payload"]["result"])


def _envelope_points(svc: DocumentSyncService) -> list[Any]:
    return [
        p for env in svc.ws.project.automation_envelopes if env.track_id == "a" for p in env.points
    ]


def test_holding_adds_one_agent_item_and_nothing_else(svc: DocumentSyncService) -> None:
    before_points = _envelope_points(svc)
    before_clips = svc.ws.project.model_dump_json(include={"clips", "tracks"})
    item_id = _hold(svc)
    (item,) = _held_items(svc)
    assert item.id == item_id
    assert item.author == "agent:agent"
    assert item.review_required is True and item.applied is False
    assert item.command_proposal is not None
    assert item.command_proposal.command_type == "SetEnvelope"
    assert item.command_proposal.proposed_command_id == HELD_ID
    assert _envelope_points(svc) == before_points
    assert svc.ws.project.model_dump_json(include={"clips", "tracks"}) == before_clips


def test_the_hold_is_one_history_step_authored_by_the_agent(svc: DocumentSyncService) -> None:
    steps = len(svc.ws.project.history.entries)
    _hold(svc)
    added = svc.ws.project.history.entries[steps:]
    assert [e.operation for e in added if e.operation] == ["propose_command"]
    assert {e.author for e in added if e.operation} == {"agent:agent"}


def test_retrying_the_same_command_id_does_not_add_a_second_item(svc: DocumentSyncService) -> None:
    _hold(svc)
    steps = len(svc.ws.project.history.entries)
    _hold(svc)
    assert len(_held_items(svc)) == 1
    assert len(svc.ws.project.history.entries) == steps


def test_the_hold_is_dormant_without_the_test_helper(svc: DocumentSyncService) -> None:
    assert gate_policy.HOST_AGENT_GATE_ROW == "host_person"
    svc.submit(_command(svc, "SetEnvelope"), actor=HOST_AGENT)
    assert _held_items(svc) == []
    assert _envelope_points(svc)


def test_the_test_helper_refuses_commands_the_agent_is_not_held_on(
    svc: DocumentSyncService,
) -> None:
    with pytest.raises(CodedValueError) as raised:
        svc.hold_for_test(_command(svc, "StageTimeRangeCut"), HOST_AGENT)
    assert raised.value.code == "command_not_held"


def test_a_host_cannot_propose_a_command_directly(svc: DocumentSyncService) -> None:
    with pytest.raises(PermissionError) as raised:
        svc.submit(
            DocumentCommand(
                type="ProposeCommand",
                payload={
                    "command_type": "SetEnvelope",
                    "proposed_command_id": "x",
                    "payload": {},
                    "summary": "x",
                },
                client_id="host",
                client_seq=None,
                role="editor",
            ),
            actor=HOST_PERSON,
            intent="apply",
        )
    assert raised.value.code == "actor_not_permitted"


def test_approving_replays_the_command_once_credited_to_the_agent(
    svc: DocumentSyncService,
) -> None:
    item_id = _hold(svc)
    result = _host(svc, "ApproveEdits", ids=[item_id])
    assert result["count"] == 1
    assert result["held"] == []
    assert _held_items(svc) == []
    assert [p.id for p in _envelope_points(svc)] == ["p1"]
    steps = [e for e in svc.ws.project.history.entries if e.operation]
    assert steps[-1].author == "agent:agent"
    assert any(r.id == item_id for r in svc.ws.project.editorial.edit_log) or any(
        item_id in r.decision_ids for r in svc.ws.project.editorial.edit_log
    )


def test_the_audit_row_of_an_approval_names_the_host(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    _host(svc, "ApproveEdits", ids=[item_id])
    rows = svc.store.commands_after(0)
    approved = [r for r in rows if r["type"] == "SetEnvelope"]
    assert approved
    assert all(r["audit"]["actor_kind"] == "host_person" for r in approved)
    assert any(r["audit"]["outcome"] == "held" for r in rows if r["type"] == "ProposeCommand")


def test_a_retried_approval_is_idempotent(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    command = DocumentCommand(
        type="ApproveEdits",
        payload={"ids": [item_id]},
        client_id="host",
        client_seq=None,
        role="editor",
        command_id="approve-1",
    )
    svc.submit(command, actor=HOST_PERSON, intent="apply")
    steps = len(svc.ws.project.history.entries)
    points = _envelope_points(svc)
    svc.submit(command, actor=HOST_PERSON, intent="apply")
    assert len(svc.ws.project.history.entries) == steps
    assert _envelope_points(svc) == points


def test_a_replay_that_conflicts_stays_pending_and_is_reported(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    _host(
        svc,
        "SetEnvelope",
        track_id="a",
        points=[{"id": "p9", "time": 2.0, "value": 0.3}],
        expected_points=[{"id": "p1", "time": 1.0, "value": 1.0}],
    )
    result = _host(svc, "ApproveEdits", ids=[item_id])
    assert result["count"] == 0
    assert [h["id"] for h in result["held"]] == [item_id]
    assert result["held"][0]["code"]
    assert [e.id for e in _held_items(svc)] == [item_id]


def test_rejecting_removes_the_item_and_changes_nothing_else(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    before = _envelope_points(svc)
    result = _host(svc, "RejectEdits", ids=[item_id])
    assert result["count"] == 1
    assert _held_items(svc) == []
    assert _envelope_points(svc) == before


def test_undoing_the_hold_step_makes_the_item_absent(svc: DocumentSyncService) -> None:
    _hold(svc)
    _host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert _held_items(svc) == []


def test_a_held_item_survives_retiring_unplayed_pending_edits(svc: DocumentSyncService) -> None:
    from podcast_mcp.edits.decisions import retire_unplayed_pending

    item_id = _hold(svc)
    retire_unplayed_pending(svc.ws.project)
    assert [e.id for e in _held_items(svc)] == [item_id]


def test_a_held_command_cannot_be_edited(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    with pytest.raises(CodedValueError) as raised:
        _host(svc, "UpdatePendingEdit", id=item_id, start=1.0, end=2.0)
    assert raised.value.code == "held_command_not_editable"


def test_the_row_carries_its_summary_and_changes_since(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline

    item_id = _hold(svc)
    _host(svc, "RenameProject", name="Later")
    rows = map_pending_edits_to_timeline(svc.ws.project, _held_items(svc))
    (row,) = rows
    assert row["id"] == item_id
    assert row["type"] == "command"
    assert row["kind"] == "proposal"
    assert row["command_type"] == "SetEnvelope"
    assert row["label"]
    assert row["changes_since"] >= 1


@pytest.mark.parametrize("command_type", ["ApproveEdits", "RejectEdits"])
@pytest.mark.parametrize("role", ["editor", "commenter"])
def test_a_guest_cannot_decide_an_agent_item(
    svc: DocumentSyncService, command_type: str, role: str
) -> None:
    item_id = _hold(svc)
    actor = guest_actor(capabilities_for_role(role))
    with pytest.raises(PermissionError) as raised:
        svc.submit(
            DocumentCommand(
                type=command_type,  # type: ignore[arg-type]
                payload={"ids": [item_id]},
                client_id="guest",
                client_seq=None,
                role=role,  # type: ignore[arg-type]
            ),
            actor=actor,
        )
    assert getattr(raised.value, "code", None) in {
        "host_decides_agent_proposals",
        "share_capability_required",
    }
    assert [e.id for e in _held_items(svc)] == [item_id]


def test_a_guest_editor_gets_the_named_code_for_an_agent_item(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    actor = guest_actor(capabilities_for_role("editor"))
    for command_type in ("ApproveEdits", "RejectEdits"):
        with pytest.raises(PermissionError) as raised:
            svc.submit(
                DocumentCommand(
                    type=command_type,  # type: ignore[arg-type]
                    payload={"ids": [item_id]},
                    client_id="guest",
                    client_seq=None,
                    role="editor",
                ),
                actor=actor,
            )
        assert raised.value.code == "host_decides_agent_proposals"


def test_apply_suggested_actions_by_a_guest_editor_skips_agent_items(
    svc: DocumentSyncService,
) -> None:
    item_id = _hold(svc)
    actor = guest_actor(capabilities_for_role("editor"))
    svc.submit(
        DocumentCommand(
            type="ApplySuggestedActions",
            payload={},
            client_id="guest",
            client_seq=None,
            role="editor",
        ),
        actor=actor,
    )
    assert [e.id for e in _held_items(svc)] == [item_id]


def test_guests_never_see_agent_items(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline

    _hold(svc)
    rows = map_pending_edits_to_timeline(svc.ws.project, svc.ws.project.edit_decisions)
    assert any(r["type"] == "command" for r in rows)
    view = sanitize_guest_project_view({"pending_edits": rows}, words=None)
    assert [r for r in view["pending_edits"] if str(r.get("author")).startswith("agent:")] == []
    assert not any(r["type"] == "command" for r in view["pending_edits"])


def test_a_saved_project_without_held_commands_has_no_new_keys(svc: DocumentSyncService) -> None:
    text = Path(svc.ws.path).read_text()
    assert "command_proposal" not in text


def test_a_held_project_round_trips(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    reloaded = load_project(Path(svc.ws.path))
    (item,) = [e for e in reloaded.edit_decisions if e.id == item_id]
    assert item.command_proposal is not None
    assert item.command_proposal.payload["track_id"] == "a"

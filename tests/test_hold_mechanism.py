from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from actors import HOST_AGENT, HOST_PERSON, guest_actor
from fixtures.command_samples import build_fixture_project
from hold_support import (
    HELD_ID,
    agent_command,
    envelope_points,
    held_items,
    hold,
    host,
    journal,
    open_cell,
)
from pending_baseline import pending_baseline
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

pytestmark = pytest.mark.agent_review_required


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("hold") / "template")


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    return open_cell(template, tmp_path)


def _hold(svc: DocumentSyncService, **override: Any) -> str:
    return hold(svc, "SetEnvelope", HELD_ID, **override)


def _without_pending(svc: DocumentSyncService) -> str:
    return load_project(Path(svc.ws.path)).model_dump_json(
        exclude={
            "history": True,
            "document_sync": True,
            "meta": True,
            "editorial": {"edit_decisions"},
        }
    )


def test_holding_adds_one_agent_item_and_nothing_else(svc: DocumentSyncService) -> None:
    before = _without_pending(svc)
    item_id = _hold(svc)
    (item,) = held_items(svc)
    assert item.id == item_id
    assert item.author == "agent:agent"
    assert item.review_required is True and item.applied is False
    assert item.command_proposal is not None
    assert item.command_proposal.command_type == "SetEnvelope"
    assert item.command_proposal.proposed_command_id == HELD_ID
    assert _without_pending(svc) == before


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
    assert len(held_items(svc)) == 1
    assert len(svc.ws.project.history.entries) == steps


def test_an_agent_submit_holds_with_no_test_helper(svc: DocumentSyncService) -> None:
    svc.submit(agent_command(svc, "SetEnvelope"), actor=HOST_AGENT)
    assert len(held_items(svc)) == 1
    assert [p.id for p in envelope_points(svc)] == ["p1"]


def test_a_held_http_reply_and_its_retry_name_the_proposal(svc: DocumentSyncService) -> None:
    command = agent_command(svc, "SetEnvelope", HELD_ID)
    body = {
        "type": command.type,
        "payload": command.payload,
        "client_id": command.client_id,
        "role": "agent",
        "command_id": HELD_ID,
    }
    client = TestClient(create_app())
    url = "/api/document/command"
    first = client.post(url, params={"path": str(svc.ws.path)}, json=body)
    retry = client.post(url, params={"path": str(svc.ws.path)}, json=body)
    assert first.status_code == 200, first.text
    assert retry.status_code == 200, retry.text
    assert retry.json()["idempotent"] is True
    (item,) = held_items(DocumentSyncService.open(Path(svc.ws.path)))
    for reply in (first.json(), retry.json()):
        assert (reply.get("outcome"), reply.get("proposal_ids")) == ("held", [item.id])


def _propose(svc: DocumentSyncService, **payload: Any) -> DocumentCommand:
    return DocumentCommand(
        type="ProposeCommand",
        payload={
            "command_type": "RenameProject",
            "proposed_command_id": "x",
            "payload": {"name": "PWNED"},
            **payload,
        },
        client_id="direct",
        client_seq=None,
        role="agent",
    )


@pytest.mark.parametrize("actor_kind", ["host_person", "host_agent", "editor", "commenter"])
def test_nobody_proposes_a_command_directly(svc: DocumentSyncService, actor_kind: str) -> None:
    actors = {
        "host_person": HOST_PERSON,
        "host_agent": HOST_AGENT,
        "editor": guest_actor(capabilities_for_role("editor")),
        "commenter": guest_actor(capabilities_for_role("commenter")),
    }
    with pytest.raises(PermissionError):
        svc.submit(_propose(svc), actor=actors[actor_kind], intent="apply")
    assert held_items(svc) == []
    assert not any(r["type"] == "ProposeCommand" for r in journal(svc))


def test_the_agent_cannot_hold_a_command_the_gate_does_not_hold(svc: DocumentSyncService) -> None:
    with pytest.raises(PermissionError) as raised:
        svc.submit(
            _propose(svc, command_type="ProposeCommand", summary="Fix a typo"),
            actor=HOST_AGENT,
        )
    assert raised.value.code == "actor_not_permitted"
    assert held_items(svc) == []


def test_the_card_summary_is_the_describers_text(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    _hold(svc)
    (item,) = held_items(svc)
    proposal = item.command_proposal
    described = COMMANDS["SetEnvelope"].describe(proposal.payload)
    assert proposal.summary == described.text == item.reason
    assert proposal.overrides_audio_checks is False


def test_the_rewritten_hold_carries_no_summary_of_its_own(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document_sync.payloads_proposals import ProposeCommandPayload

    assert set(ProposeCommandPayload.model_fields) == {
        "command_type",
        "proposed_command_id",
        "payload",
    }
    _hold(svc)
    (row,) = [r for r in journal(svc) if r["type"] == "ProposeCommand"]
    assert set(row["payload"]) - {"result"} == {"command_type", "proposed_command_id", "payload"}


def test_a_held_override_shows_on_the_card(svc: DocumentSyncService) -> None:
    item_id = hold(svc, "ShortenWordGaps", override_audio_checks=True)
    (item,) = [e for e in held_items(svc) if e.id == item_id]
    assert item.command_proposal.overrides_audio_checks is True


def test_the_generic_submit_cannot_propose_a_command(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document_sync.generic import submit_generic_document_command

    with pytest.raises(PermissionError) as raised:
        submit_generic_document_command(
            svc.ws.path,
            "ProposeCommand",
            {"command_type": "RenameProject", "proposed_command_id": "x", "payload": {}},
        )
    assert raised.value.code == "actor_not_permitted"
    assert held_items(svc) == []


def test_approving_replays_the_command_once_credited_to_the_agent(
    svc: DocumentSyncService,
) -> None:
    item_id = _hold(svc)
    result = host(svc, "ApproveEdits", ids=[item_id])
    assert result["count"] == 1
    assert result["held"] == []
    assert held_items(svc) == []
    assert [p.id for p in envelope_points(svc)] == ["p1"]
    steps = [e for e in svc.ws.project.history.entries if e.operation]
    assert steps[-1].author == "agent:agent"
    assert any(r.id == item_id for r in svc.ws.project.editorial.edit_log) or any(
        item_id in r.decision_ids for r in svc.ws.project.editorial.edit_log
    )


def test_the_audit_row_of_an_approval_names_the_host(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    host(svc, "ApproveEdits", ids=[item_id])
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
    points = envelope_points(svc)
    svc.submit(command, actor=HOST_PERSON, intent="apply")
    assert len(svc.ws.project.history.entries) == steps
    assert envelope_points(svc) == points


def test_a_replay_that_conflicts_stays_pending_and_is_reported(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    host(
        svc,
        "SetEnvelope",
        track_id="a",
        points=[{"id": "p9", "time": 2.0, "value": 0.3}],
        expected_points=[{"id": "p1", "time": 1.0, "value": 1.0}],
    )
    result = host(svc, "ApproveEdits", ids=[item_id])
    assert result["count"] == 0
    assert [h["id"] for h in result["held"]] == [item_id]
    assert result["held"][0]["code"]
    assert [e.id for e in held_items(svc)] == [item_id]


def test_rejecting_removes_the_item_and_changes_nothing_else(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    before = envelope_points(svc)
    result = host(svc, "RejectEdits", ids=[item_id])
    assert result["count"] == 1
    assert held_items(svc) == []
    assert envelope_points(svc) == before


def test_undoing_the_hold_step_makes_the_item_absent(svc: DocumentSyncService) -> None:
    _hold(svc)
    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert held_items(svc) == []


def test_a_held_item_survives_retiring_unplayed_pending_edits(svc: DocumentSyncService) -> None:
    from podcast_mcp.edits.decisions import retire_unplayed_pending

    item_id = _hold(svc)
    retire_unplayed_pending(svc.ws.project)
    assert [e.id for e in held_items(svc)] == [item_id]


def test_a_held_command_cannot_be_edited(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    with pytest.raises(CodedValueError) as raised:
        host(
            svc,
            "UpdatePendingEdit",
            id=item_id,
            start=1.0,
            end=2.0,
            expected=pending_baseline(svc.ws.project, item_id),
        )
    assert raised.value.code == "held_command_not_editable"


def test_the_row_carries_its_summary_and_changes_since(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline

    item_id = _hold(svc)
    host(svc, "RenameProject", name="Later")
    rows = map_pending_edits_to_timeline(svc.ws.project, held_items(svc))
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
    assert [e.id for e in held_items(svc)] == [item_id]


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
    assert [e.id for e in held_items(svc)] == [item_id]


def _agent_chapter(svc: DocumentSyncService, title: str = "Intro") -> str:
    svc.submit(
        DocumentCommand(
            type="ProposeChapter",
            payload={"time": 1.0, "title": title},
            client_id="agent",
            client_seq=None,
            role="agent",
        ),
        actor=HOST_AGENT,
    )
    (chapter,) = [e for e in svc.ws.project.edit_decisions if e.chapter_proposal is not None]
    assert chapter.author == "agent:agent"
    return str(chapter.id)


ANY_BASELINE = {
    "track_id": "c",
    "type": "remove",
    "timebase": "source",
    "start": 1.0,
    "end": 2.0,
}


def _guest_command(command_type: str, role: str, **payload: Any) -> DocumentCommand:
    return DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=payload,
        client_id="guest",
        client_seq=None,
        role=role,  # type: ignore[arg-type]
    )


def test_guests_never_see_agent_items_native_or_held(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline

    chapter_id = _agent_chapter(svc)
    _hold(svc)
    rows = map_pending_edits_to_timeline(svc.ws.project, svc.ws.project.edit_decisions)
    assert {r["type"] for r in rows} >= {"command", "add_chapter"}
    view = sanitize_guest_project_view({"pending_edits": rows}, words=None)
    seen = {r["id"] for r in view["pending_edits"]}
    assert seen == {r["id"] for r in rows if not str(r["author"]).startswith("agent:")}
    assert chapter_id not in seen
    assert not seen & {e.id for e in held_items(svc)}


@pytest.mark.parametrize("command_type", ["ApproveEdits", "RejectEdits"])
def test_a_guest_editor_cannot_decide_an_agent_native_item(
    svc: DocumentSyncService, command_type: str
) -> None:
    chapter_id = _agent_chapter(svc)
    editor = guest_actor(capabilities_for_role("editor"))
    with pytest.raises(CodedPermissionError) as raised:
        svc.submit(_guest_command(command_type, "editor", ids=[chapter_id]), actor=editor)
    assert raised.value.code == "host_decides_agent_proposals"
    assert [e.id for e in svc.ws.project.edit_decisions if e.id == chapter_id] == [chapter_id]


def test_a_guest_editor_cannot_retime_or_apply_an_agent_item_by_id(
    svc: DocumentSyncService,
) -> None:
    chapter_id = _agent_chapter(svc)
    editor = guest_actor(capabilities_for_role("editor"))
    for command_type, payload in (
        (
            "UpdatePendingEdit",
            {"id": chapter_id, "start": 1.0, "end": 1.5, "expected": ANY_BASELINE},
        ),
        ("ApplySuggestedActions", {"ids": [chapter_id]}),
    ):
        with pytest.raises(CodedPermissionError) as raised:
            svc.submit(_guest_command(command_type, "editor", **payload), actor=editor)
        assert raised.value.code == "host_decides_agent_proposals"


def test_a_guest_editor_revise_is_not_blocked_by_a_pending_agent_item(
    svc: DocumentSyncService,
) -> None:
    _agent_chapter(svc)
    editor = guest_actor(capabilities_for_role("editor"))
    with pytest.raises(CodedValueError) as raised:
        svc.submit(_guest_command("ApplySuggestedActions", "editor", revise=True), actor=editor)
    assert raised.value.code != "revise_takes_no_ids"


def test_a_guest_does_not_see_or_decide_a_held_command_through_the_real_paths(
    svc: DocumentSyncService,
) -> None:
    from podcast_mcp.services.collaboration import sanitize_guest_document_event
    from podcast_mcp.services.session_sync.hub import get_hub

    events: list[dict[str, Any]] = []
    hub = get_hub()
    original = hub.publish
    hub.publish = lambda key, event: (events.append(event), original(key, event))[1]
    try:
        _hold(svc)
    finally:
        hub.publish = original
    (event,) = [e for e in events if e["command"]["type"] == "ProposeCommand"]
    cleaned = sanitize_guest_document_event(event)
    assert cleaned["command"] == {"type": "ExternalMutate"}
    assert "command_proposal" not in str(cleaned)
    assert "command_proposal" not in str(cleaned["snapshot"])


def test_a_saved_project_without_held_commands_has_no_new_keys(svc: DocumentSyncService) -> None:
    text = Path(svc.ws.path).read_text()
    assert "command_proposal" not in text


def test_a_held_project_round_trips(svc: DocumentSyncService) -> None:
    item_id = _hold(svc)
    reloaded = load_project(Path(svc.ws.path))
    (item,) = [e for e in reloaded.edit_decisions if e.id == item_id]
    assert item.command_proposal is not None
    assert item.command_proposal.payload["track_id"] == "a"


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ({"type": "StageTimeRangeCut", "role": "agent"}, "ExternalMutate"),
        ({"type": "SystemMutation", "role": "agent"}, "SystemMutation"),
        ({"type": "StageTimeRangeCut", "role": "host"}, "StageTimeRangeCut"),
    ],
)
def test_a_guest_event_hides_the_type_of_an_agent_command(
    command: dict[str, str], shown: str
) -> None:
    from podcast_mcp.services.collaboration import sanitize_guest_document_event

    assert sanitize_guest_document_event({"command": command})["command"] == {"type": shown}


def test_a_guest_editor_cannot_override_an_agent_item_by_id(svc: DocumentSyncService) -> None:
    chapter_id = _agent_chapter(svc)
    editor = guest_actor(capabilities_for_role("editor"))
    with pytest.raises(CodedPermissionError) as raised:
        svc.submit(
            _guest_command("ApplySuggestedActions", "editor", overrides={chapter_id: "cut"}),
            actor=editor,
        )
    assert raised.value.code == "host_decides_agent_proposals"

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON
from podcast_mcp.models import EditDecision, load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.payloads import validate_payload
from test_propose_tighten_tool_pin import _path as tighten_project
from test_propose_tighten_tool_pin import _stale

pytestmark = [pytest.mark.refine_gate, pytest.mark.agent_review_required]


def _hold_and_approve(path: str, command_type: str, **payload: Any) -> list[EditDecision]:
    svc = DocumentSyncService.open(path)
    svc.submit(
        DocumentCommand(
            type=command_type,  # type: ignore[arg-type]
            payload=dict(validate_payload(command_type, payload)),
            client_id="agent",
            client_seq=None,
            role="agent",
        ),
        actor=HOST_AGENT,
    )
    (item,) = [e for e in svc.ws.project.edit_decisions if e.command_proposal is not None]
    known = {e.id for e in svc.ws.project.edit_decisions}
    reply = svc.submit(
        DocumentCommand(
            type="ApproveEdits",
            payload={"ids": [item.id]},
            client_id="host",
            client_seq=None,
            role="editor",
        ),
        actor=HOST_PERSON,
        intent="apply",
    )
    assert reply["command"]["payload"]["result"]["approved_ids"] == [item.id]
    return [e for e in load_project(Path(path)).edit_decisions if e.id not in known]


def test_a_held_propose_tighten_pends_its_cuts_as_the_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        path = tighten_project(tmp_path, monkeypatch, existing=[_stale()])
    added = _hold_and_approve(path, "ProposeTighten")
    assert added
    assert {e.author for e in added} == {"agent:agent"}

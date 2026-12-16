from __future__ import annotations

from pathlib import Path

import pytest

from actors import HOST_AGENT, HOST_PERSON, guest_actor
from podcast_mcp.models.actor import HostPerson, System, acting_as
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync import policy as gate_policy
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.policy import (
    HOST_GATE,
    StructuralMutationMode,
    authorize_own,
    may_decide_exact_range,
    open_gate,
    range_mode,
    range_reason,
)

SYNC_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "podcast_mcp" / "services" / "document_sync"
)
RETIRED = (
    "capabilities is None",
    "share_checked_comment",
    "SHARE_CHECKED_COMMENT_TYPES",
    "gate_inputs",
    "GateInputs",
    "authorize_pending_update",
    "suggestions_allowed",
)
COMMENTER = capabilities_for_role("commenter")
EDITOR = capabilities_for_role("editor")


def test_the_retired_sentinels_are_gone_from_document_sync() -> None:
    found = {
        (path.name, token)
        for path in SYNC_DIR.rglob("*.py")
        for token in RETIRED
        if token in path.read_text(encoding="utf-8")
    }
    assert found == set()
    assert "caps is None" not in (SYNC_DIR / "policy.py").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("actor", "intent", "decides"),
    [
        (HOST_PERSON, "apply", True),
        (HOST_PERSON, "propose", True),
        (HOST_PERSON, None, False),
        (HOST_AGENT, "apply", True),
        (HOST_AGENT, None, False),
        (guest_actor(EDITOR), None, True),
        (guest_actor(EDITOR), "apply", True),
    ],
)
def test_who_may_decide_an_exact_range(actor, intent, decides) -> None:
    assert may_decide_exact_range(open_gate(actor, "ApproveEdits", intent)) is decides


@pytest.mark.parametrize(
    ("intent", "mode", "reason"),
    [
        ("apply", StructuralMutationMode.APPLY, "host:range"),
        ("propose", StructuralMutationMode.PROPOSE, "host:range"),
        (None, StructuralMutationMode.PROPOSE, "agent:range"),
    ],
)
def test_a_host_range_follows_its_intent(intent, mode, reason) -> None:
    gate = open_gate(HOST_PERSON, "EditSelectedRange", intent)
    assert range_mode(gate) is mode
    assert range_reason(gate, mode) == reason


def test_a_guest_range_follows_its_role_whatever_the_intent() -> None:
    editor = open_gate(guest_actor(EDITOR), "EditSelectedRange", None)
    commenter = open_gate(guest_actor(COMMENTER), "EditSelectedRange", "apply")
    assert range_mode(editor) is StructuralMutationMode.APPLY
    assert range_reason(editor, StructuralMutationMode.APPLY) == "guest:range"
    assert range_mode(commenter) is StructuralMutationMode.PROPOSE
    assert range_reason(commenter, StructuralMutationMode.PROPOSE).startswith("guest")


def test_a_commenter_retimes_only_its_own_pending_edit() -> None:
    gate = open_gate(guest_actor(COMMENTER, "share:s1"), "UpdatePendingEdit", None)
    assert gate.verdict is Verdict.ALLOW_OWN
    authorize_own(gate, "share:s1")
    for other in ("share:s2", "host", None):
        with pytest.raises(PermissionError) as raised:
            authorize_own(gate, other)
        assert raised.value.code == "share_capability_required"
    authorize_own(open_gate(guest_actor(EDITOR), "UpdatePendingEdit", None), "host")
    authorize_own(HOST_GATE, None)


def test_the_gate_reads_the_actor_it_is_given_not_the_ambient_one() -> None:
    with acting_as(System()):
        gate = open_gate(guest_actor(EDITOR, "share:s9"), "ApproveEdits", None)
    assert gate.guest_editor is True
    assert gate.author == "share:s9"


def test_the_host_agent_takes_the_host_person_row(monkeypatch: pytest.MonkeyPatch) -> None:
    assert gate_policy.HOST_AGENT_GATE_ROW == "host_person"
    assert open_gate(HOST_AGENT, "ApproveEdits", None).verdict is Verdict.ALLOW
    monkeypatch.setattr(gate_policy, "HOST_AGENT_GATE_ROW", "host_agent")
    with pytest.raises(PermissionError) as raised:
        open_gate(HOST_AGENT, "ApproveEdits", None)
    assert raised.value.code == "actor_not_permitted"
    assert open_gate(HostPerson("cli", "c"), "ApproveEdits", None).verdict is Verdict.ALLOW


def test_a_refused_guest_command_never_reaches_the_journal(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    command = DocumentCommand(
        type="ApproveEdits", payload={"ids": []}, client_id="g", client_seq=None, role="guest"
    )
    with pytest.raises(PermissionError) as raised:
        svc.submit(command, actor=guest_actor(COMMENTER))
    assert raised.value.code == "share_capability_required"
    assert svc.store is None or svc.store.commands_after(0) == []

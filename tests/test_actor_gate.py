from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON, HTTP_AGENT, NAMED_AGENT, guest_actor
from fixtures.command_samples import COMMENT_ID, OTHER_EDIT, SAMPLES, build_fixture_project
from podcast_mcp.models import EditDecision, TimelineComment, load_project, save_project
from podcast_mcp.models.actor import HostPerson, System, acting_as, author_of
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.actor_policy import policy_matrix
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.own_items import authorize_own_targets
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.policy import (
    HOST_GATE,
    StructuralMutationMode,
    may_decide_exact_range,
    open_gate,
    range_mode,
    range_reason,
)
from podcast_mcp.services.document_sync.registry import COMMANDS
from test_guest_document_gate import journal_types

pytestmark = pytest.mark.agent_review_required

SYNC_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "podcast_mcp" / "services" / "document_sync"
)
RETIRED = (
    "capabilities is None",
    "caps is None",
    "gate_inputs",
    "GateInputs",
    "authorize_pending_update",
    "suggestions_allowed",
    "resolve_range_mode",
    "resolve_structural_mode",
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


@pytest.mark.parametrize(
    ("actor", "intent", "decides"),
    [
        (HOST_PERSON, "apply", True),
        (HOST_PERSON, "propose", True),
        (HOST_PERSON, None, False),
        (guest_actor(EDITOR), None, True),
        (guest_actor(EDITOR), "apply", True),
    ],
)
def test_who_may_decide_an_exact_range(actor, intent, decides) -> None:
    assert may_decide_exact_range(open_gate(actor, "ApproveEdits", intent)) is decides


@pytest.mark.parametrize("intent", [None, "apply", "propose"])
def test_an_agent_never_decides_an_exact_range(intent) -> None:
    assert may_decide_exact_range(open_gate(HOST_AGENT, "RejectEdits", intent)) is False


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


@pytest.mark.parametrize("intent", [None, "apply", "propose"])
def test_an_agent_range_is_always_proposed_and_credited_to_the_agent(intent) -> None:
    gate = open_gate(HOST_AGENT, "EditSelectedRange", intent)
    assert gate.verdict is Verdict.PROPOSE
    assert range_mode(gate) is StructuralMutationMode.PROPOSE
    assert range_reason(gate, StructuralMutationMode.PROPOSE) == "agent:range"


def test_a_guest_range_follows_its_role_whatever_the_intent() -> None:
    editor = open_gate(guest_actor(EDITOR), "EditSelectedRange", None)
    commenter = open_gate(guest_actor(COMMENTER), "EditSelectedRange", "apply")
    assert range_mode(editor) is StructuralMutationMode.APPLY
    assert range_reason(editor, StructuralMutationMode.APPLY) == "guest:range"
    assert range_mode(commenter) is StructuralMutationMode.PROPOSE
    assert range_reason(commenter, StructuralMutationMode.PROPOSE).startswith("guest")


def _project_with(template: Path, *authors: str | None) -> Any:
    project = load_project(template)
    project.edit_decisions = [
        EditDecision(
            id=f"e{i}",
            track_id="c",
            start=6.0,
            end=6.5,
            reason="r",
            author=author,
            review_required=True,
            applied=False,
        )
        for i, author in enumerate(authors)
    ]
    return project


def test_a_commenter_retimes_only_its_own_pending_edit(flip_template: Path) -> None:
    gate = open_gate(guest_actor(COMMENTER, "share:s1"), "UpdatePendingEdit", None)
    assert gate.verdict is Verdict.ALLOW_OWN
    project = _project_with(flip_template, "share:s1", "share:s2", None)
    authorize_own_targets(gate, "UpdatePendingEdit", {"id": "e0"}, SimpleNamespace(project=project))
    for other in ("e1", "e2"):
        with pytest.raises(PermissionError) as raised:
            authorize_own_targets(
                gate, "UpdatePendingEdit", {"id": other}, SimpleNamespace(project=project)
            )
        assert raised.value.code == "share_capability_required"
    editor = open_gate(guest_actor(EDITOR), "UpdatePendingEdit", None)
    authorize_own_targets(
        editor, "UpdatePendingEdit", {"id": "e2"}, SimpleNamespace(project=project)
    )
    authorize_own_targets(
        HOST_GATE, "UpdatePendingEdit", {"id": "e2"}, SimpleNamespace(project=project)
    )


def test_the_gate_reads_the_actor_it_is_given_not_the_ambient_one() -> None:
    with acting_as(System()):
        gate = open_gate(guest_actor(EDITOR, "share:s9"), "ApproveEdits", None)
    assert gate.guest_editor is True
    assert gate.edit_author == gate.audit_author == "share:s9"


def test_the_host_agent_reads_its_own_column() -> None:
    with pytest.raises(PermissionError) as raised:
        open_gate(HOST_AGENT, "ApproveEdits", None)
    assert raised.value.code == "actor_not_permitted"
    assert open_gate(HostPerson("cli", "c"), "ApproveEdits", None).verdict is Verdict.ALLOW
    assert open_gate(HOST_AGENT, "MoveClips", None).verdict is Verdict.HOLD


def test_a_refused_guest_command_never_reaches_the_journal(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    before = journal_types(minimal_project)
    command = DocumentCommand(
        type="ApproveEdits", payload={"ids": []}, client_id="g", client_seq=None, role="guest"
    )
    with pytest.raises(PermissionError) as raised:
        svc.submit(command, actor=guest_actor(COMMENTER))
    assert raised.value.code == "share_capability_required"
    assert journal_types(minimal_project) == before


AGENT_AUTHOR = author_of(NAMED_AGENT)
OWN_ITEMS = {
    "RejectEdits": {"ids": ["agent-edit"]},
    "UpdateComment": {"comment_id": "agent-comment"},
    "DeleteComment": {"comment_id": "agent-comment"},
}


def test_the_agent_own_cases_cover_every_own_only_command() -> None:
    own_only = {
        t
        for (t, cls), v in policy_matrix("required").items()
        if cls == "host_agent" and v is Verdict.ALLOW_OWN
    }
    assert own_only == set(OWN_ITEMS)


@pytest.mark.parametrize("command_type", sorted(COMMANDS))
def test_the_host_agent_gets_every_command_its_matrix_verdict(command_type: str) -> None:
    expected = policy_matrix("required")[(command_type, "host_agent")]
    if expected is Verdict.REFUSE:
        with pytest.raises(PermissionError) as raised:
            open_gate(HOST_AGENT, command_type, None)
        assert raised.value.code == "actor_not_permitted"
    else:
        assert open_gate(HOST_AGENT, command_type, None).verdict is expected


@pytest.fixture(scope="module")
def flip_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("flip") / "template")


@pytest.fixture
def flipped(flip_template: Path, tmp_path: Path) -> Callable[[], DocumentSyncService]:
    def open_copy() -> DocumentSyncService:
        target = tmp_path / "cell"
        shutil.copytree(flip_template.parent, target)
        path = target / flip_template.name
        project = load_project(path)
        project.edit_decisions.append(
            EditDecision(
                id="agent-edit",
                track_id="c",
                start=6.0,
                end=6.5,
                reason="agent:suggest",
                author=AGENT_AUTHOR,
                review_required=True,
                applied=False,
            )
        )
        project.review.comments.append(
            TimelineComment(
                id="agent-comment",
                body="mine",
                author=AGENT_AUTHOR,
                created_at="2026-01-01T00:00:00Z",
                timeline_start=3.0,
            )
        )
        save_project(project)
        return DocumentSyncService.open(path)

    return open_copy


def _submit_as_agent(svc: DocumentSyncService, command_type: str, **override: Any) -> None:
    payload = {**SAMPLES[command_type](svc.ws.project), **override}
    svc.submit(
        DocumentCommand(
            type=command_type,  # type: ignore[arg-type]
            payload=dict(validate_payload(command_type, payload)),
            client_id="agent",
            client_seq=None,
            role="agent",
        ),
        actor=NAMED_AGENT,
    )


def _without_pending(project_file: Path) -> str:
    project = load_project(project_file)
    return project.model_dump_json(
        exclude={
            "history": True,
            "document_sync": True,
            "meta": True,
            "editorial": {"edit_decisions"},
        }
    )


def test_a_held_agent_command_leaves_the_timeline_and_adds_one_agent_item(
    flipped: Callable[[], DocumentSyncService],
) -> None:
    svc = flipped()
    path = Path(svc.ws.path)
    before = _without_pending(path)
    known = {e.id for e in load_project(path).edit_decisions}
    _submit_as_agent(svc, "SetEnvelope")
    added = [e for e in load_project(path).edit_decisions if e.id not in known]
    assert _without_pending(path) == before
    assert len(added) == 1
    assert (added[0].author or "").startswith("agent:")


def _pending_after_stage_cut(svc: DocumentSyncService, **override: Any) -> list[EditDecision]:
    path = Path(svc.ws.path)
    known = {e.id for e in load_project(path).edit_decisions}
    _submit_as_agent(svc, "StageTimeRangeCut", **override)
    return [e for e in load_project(path).edit_decisions if e.id not in known]


def test_a_proposing_agent_command_pends_with_the_agent_credited(
    flipped: Callable[[], DocumentSyncService],
) -> None:
    added = _pending_after_stage_cut(flipped())
    assert [(e.review_required, e.applied) for e in added] == [(True, False)]
    assert added[0].author == AGENT_AUTHOR


def test_an_agent_cannot_turn_review_off_on_a_proposing_command(
    flipped: Callable[[], DocumentSyncService],
) -> None:
    added = _pending_after_stage_cut(flipped(), review_required=False)
    assert [(e.review_required, e.applied) for e in added] == [(True, False)]


def test_an_agent_gate_carries_the_agent_author_and_a_host_gate_none() -> None:
    gate = open_gate(HOST_AGENT, "StageTimeRangeCut", None)
    assert gate.edit_author == gate.audit_author == "agent:agent"
    assert open_gate(HOST_PERSON, "StageTimeRangeCut", "apply").edit_author is None


@pytest.mark.parametrize("actor", [HOST_AGENT, HTTP_AGENT])
@pytest.mark.parametrize("command_type", sorted(OWN_ITEMS))
def test_an_unnamed_agent_owns_nothing(actor: Any, command_type: str, flip_template: Path) -> None:
    gate = open_gate(actor, command_type, None)
    project = _project_with(flip_template, gate.edit_author)
    project.edit_decisions[0].id = "agent-edit"
    with pytest.raises(PermissionError) as raised:
        authorize_own_targets(
            gate, command_type, OWN_ITEMS[command_type], SimpleNamespace(project=project)
        )
    assert raised.value.code == "actor_not_permitted"


@pytest.mark.parametrize("command_type", sorted(OWN_ITEMS))
def test_an_agent_changes_its_own_item(
    flipped: Callable[[], DocumentSyncService], command_type: str
) -> None:
    _submit_as_agent(flipped(), command_type, **OWN_ITEMS[command_type])


@pytest.mark.parametrize(
    ("command_type", "override"),
    [
        ("RejectEdits", {"ids": [OTHER_EDIT]}),
        ("UpdateComment", {"comment_id": COMMENT_ID}),
        ("DeleteComment", {"comment_id": COMMENT_ID}),
    ],
)
def test_an_agent_never_changes_the_hosts_item(
    flipped: Callable[[], DocumentSyncService], command_type: str, override: dict[str, Any]
) -> None:
    svc = flipped()
    before = journal_types(svc.ws.path)
    with pytest.raises(PermissionError) as raised:
        _submit_as_agent(svc, command_type, **override)
    assert raised.value.code == "actor_not_permitted"
    assert journal_types(svc.ws.path) == before

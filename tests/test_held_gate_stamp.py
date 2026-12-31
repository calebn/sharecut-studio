from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from fixtures.command_samples import SAMPLES, build_fixture_project
from hold_support import head_seq, held_items, hold, host, host_reply, journal, open_cell
from podcast_mcp.edits.align_accept_status import ALIGN_GATE, current_plan_digest
from podcast_mcp.edits.align_artifact import write_alignment_artifact
from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools.document import submit_document_command_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.command_summary import describe_stamp_review_gate
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.coded_error import CodedError

pytestmark = [pytest.mark.refine_gate, pytest.mark.agent_review_required]

CLAUDE = Implementation(name="claude-code", version="1")
TOOLS = [
    ("transcript_refine_done_tool", "refine", {"notes": "read it all"}),
    ("transcript_refine_waive_tool", "refine", {"reason": "cannot listen"}),
    ("align_done_tool", "align", {"notes": "listened"}),
    ("align_waive_tool", "align", {"reason": "cannot listen"}),
]
GATES = {"refine": REFINE_GATE, "align": ALIGN_GATE}


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("stamp") / "template")


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    return open_cell(template, tmp_path)


def _set_review(svc: DocumentSyncService, review: str) -> None:
    project = load_project(Path(svc.ws.path))
    project.meta.agent_review = review  # type: ignore[assignment]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    svc.ws.reload()


async def _agent(svc: DocumentSyncService, tool: str, **arguments: Any) -> dict[str, Any]:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(tool, {"project_path": str(svc.ws.path), **arguments})
    assert reply.is_error is not True, reply.content
    return json.loads(reply.content[0].text)


def _gate_data(svc: DocumentSyncService, gate: str) -> dict[str, Any] | None:
    return GATES[gate].load(load_project(Path(svc.ws.path)))


def _approve(svc: DocumentSyncService, ids: list[str]) -> dict[str, Any]:
    return host(svc, "ApproveEdits", ids=ids)


def _pending(svc: DocumentSyncService) -> list[str]:
    return [e.id for e in load_project(Path(svc.ws.path)).edit_decisions if e.command_proposal]


def _stamps(svc: DocumentSyncService, after: int = 0) -> list[dict[str, Any]]:
    return [r for r in journal(svc, after) if r["type"] == "StampReviewGate"]


def _write_plan(svc: DocumentSyncService, offset: float) -> None:
    write_alignment_artifact(
        svc.ws.project,
        AlignResult(
            plans=[
                ClipAlignPlan(track_id="a", clip_id="x", offset_sec=0.0, method="reference"),
                ClipAlignPlan(track_id="b", clip_id="y", offset_sec=offset, method="bleed"),
            ],
            reference_track_id="a",
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "gate", "args"), TOOLS)
async def test_each_gate_tool_holds_for_an_agent_and_writes_nothing(
    svc: DocumentSyncService, tool: str, gate: str, args: dict[str, Any]
) -> None:
    before = _gate_data(svc, gate)
    reply = await _agent(svc, tool, **args)
    assert reply["status"] == "pending_host_approval"
    assert len(reply["proposal_ids"]) == 1
    assert _gate_data(svc, gate) == before
    assert _pending(svc) == reply["proposal_ids"]


@pytest.mark.asyncio
async def test_approving_a_held_stamp_clears_the_gate_in_one_history_step(
    svc: DocumentSyncService,
) -> None:
    fingerprint = REFINE_GATE.fingerprint(svc.ws.project)
    (item_id,) = (await _agent(svc, "transcript_refine_done_tool", notes="read it"))["proposal_ids"]
    svc.ws.reload()
    steps = len(svc.ws.project.history.entries)
    seq0 = head_seq(svc)
    result = _approve(svc, [item_id])
    assert result["approved_ids"] == [item_id]
    data = _gate_data(svc, "refine")
    assert data is not None
    assert (data["status"], data["source"], data["notes"]) == ("done", "agent", "read it")
    assert data["transcript_fingerprint"] == fingerprint
    assert held_items(svc) == []
    assert any(item_id in r.decision_ids for r in svc.ws.project.editorial.edit_log)
    assert len(svc.ws.project.history.entries) > steps
    assert svc.ws.project.history.entries[-1].operation == "stamp_review_gate"
    assert svc.ws.project.history.entries[-1].label == "after mark refine done"
    assert len(_stamps(svc, seq0)) == 1
    (proposal,) = [r for r in journal(svc) if r["type"] == "ProposeCommand"]
    assert proposal["audit"]["actor_author"] == "agent:claude-code"


@pytest.mark.asyncio
async def test_a_second_approval_finds_nothing(svc: DocumentSyncService) -> None:
    (item_id,) = (await _agent(svc, "transcript_refine_done_tool"))["proposal_ids"]
    svc.ws.reload()
    _approve(svc, [item_id])
    stamped = _gate_data(svc, "refine")
    seq0 = head_seq(svc)
    again = _approve(svc, [item_id])
    assert again == {"count": 0}
    assert _stamps(svc, seq0) == []
    assert _gate_data(svc, "refine") == stamped


@pytest.mark.asyncio
async def test_a_transcript_edit_after_the_hold_keeps_the_item_pending(
    svc: DocumentSyncService,
) -> None:
    (item_id,) = (await _agent(svc, "transcript_refine_done_tool"))["proposal_ids"]
    svc.ws.reload()
    host(svc, "CorrectTranscriptWord", track_id="a", word_index=0, text="Changed")
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["transcript_changed"]
    assert _pending(svc) == [item_id]
    assert _gate_data(svc, "refine") is None


@pytest.mark.asyncio
async def test_an_align_replan_after_the_hold_keeps_the_item_pending(
    svc: DocumentSyncService,
) -> None:
    _write_plan(svc, 1.0)
    (item_id,) = (await _agent(svc, "align_done_tool"))["proposal_ids"]
    svc.ws.reload()
    _write_plan(svc, 9.0)
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["align_plan_changed"]
    assert _gate_data(svc, "align") is None


@pytest.mark.asyncio
async def test_a_clip_move_after_the_hold_keeps_the_align_item_pending(
    svc: DocumentSyncService,
) -> None:
    (item_id,) = (await _agent(svc, "align_waive_tool", reason="no time"))["proposal_ids"]
    svc.ws.reload()
    host(svc, "MoveClips", **SAMPLES["MoveClips"](svc.ws.project))
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["alignment_changed"]
    assert _gate_data(svc, "align") is None


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"gate": "refine", "status": "done"}, "expected_fingerprint"),
        ({"gate": "align", "status": "done", "expected_fingerprint": "f"}, "pins the plan"),
        (
            {
                "gate": "refine",
                "status": "done",
                "expected_fingerprint": "f",
                "expected_plan_digest": "d",
            },
            "only the align gate",
        ),
        ({"gate": "refine", "status": "waived", "expected_fingerprint": "f"}, "needs a reason"),
        (
            {"gate": "refine", "status": "done", "expected_fingerprint": "f", "source": "user"},
            "source",
        ),
        (
            {"gate": "refine", "status": "done", "expected_fingerprint": "f", "text": "x" * 2001},
            "2000",
        ),
        ({"gate": "refine", "status": "done", "expected_fingerprint": ""}, "expected_fingerprint"),
    ],
)
def test_a_generic_submit_without_pins_is_invalid(
    svc: DocumentSyncService, payload: dict[str, Any], fragment: str
) -> None:
    with pytest.raises(CodedError) as caught:
        submit_document_command_tool(str(svc.ws.path), "StampReviewGate", payload)
    assert caught.value.code == "invalid_payload"
    assert fragment in str(caught.value)
    assert _pending(svc) == []


@pytest.mark.asyncio
async def test_a_failed_save_after_the_stamp_converges_on_reapproval(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    (item_id,) = (await _agent(svc, "transcript_refine_done_tool"))["proposal_ids"]
    svc.ws.reload()
    real = ProjectStore.commit
    calls: list[int] = []

    def flaky(self: ProjectStore, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ProjectStore, "commit", flaky)
    seq0 = head_seq(svc)
    first = _approve(svc, [item_id])
    assert first.get("approved_ids", []) == []
    assert _pending(svc) == [item_id]
    assert _gate_data(svc, "refine") is None
    assert not REFINE_GATE.is_clear(load_project(Path(svc.ws.path)))
    second = _approve(svc, [item_id])
    assert second["approved_ids"] == [item_id]
    assert _pending(svc) == []
    assert len(_stamps(svc, seq0)) == 1
    records = [r for r in svc.ws.project.editorial.edit_log if item_id in r.decision_ids]
    assert len(records) == 1
    assert (_gate_data(svc, "refine") or {}).get("status") == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("fingerprint", ["deadbeef", ""])
async def test_a_stale_or_empty_pin_is_refused_before_holding(
    svc: DocumentSyncService, fingerprint: str
) -> None:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(
                "transcript_refine_done_tool",
                {"project_path": str(svc.ws.path), "expected_fingerprint": fingerprint},
            )
    assert reply.is_error is True
    assert reply.structured_content["error_code"] == "transcript_changed"
    assert _pending(svc) == []
    assert _gate_data(svc, "refine") is None


@pytest.mark.asyncio
async def test_a_plan_written_after_a_null_pin_keeps_the_align_item_pending(
    svc: DocumentSyncService,
) -> None:
    (item_id,) = (await _agent(svc, "align_done_tool"))["proposal_ids"]
    svc.ws.reload()
    _write_plan(svc, 1.0)
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["align_plan_changed"]
    assert _gate_data(svc, "align") is None


@pytest.mark.asyncio
async def test_approving_a_held_align_stamp_records_the_pinned_plan(
    svc: DocumentSyncService,
) -> None:
    _write_plan(svc, 1.0)
    digest = current_plan_digest(svc.ws.project)
    (item_id,) = (await _agent(svc, "align_done_tool", notes="listened"))["proposal_ids"]
    svc.ws.reload()
    result = _approve(svc, [item_id])
    assert result["approved_ids"] == [item_id]
    data = _gate_data(svc, "align")
    assert data is not None
    assert (data["status"], data["source"]) == ("done", "agent")
    assert data["accepted_plan_digest"] == digest
    assert ALIGN_GATE.is_clear(load_project(Path(svc.ws.path)))


@pytest.mark.parametrize(
    ("gate", "status", "text", "expected"),
    [
        ("refine", "done", "read it", "Mark the transcript check done: read it"),
        (
            "refine",
            "waived",
            "no time",
            "Skip the transcript check and allow cuts. Reason: no time",
        ),
        ("align", "done", "listened", "Accept the alignment: listened"),
        ("align", "waived", "no time", "Skip the alignment check. Reason: no time"),
        ("refine", "done", "", "Mark the transcript check done"),
        ("align", "done", "x" * 200, "Accept the alignment: " + "x" * 137 + "…"),
    ],
)
def test_the_held_label_leads_with_the_effect(
    gate: str, status: str, text: str, expected: str
) -> None:
    summary = describe_stamp_review_gate({"gate": gate, "status": status, "text": text})
    assert summary.text == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "gate", "args"), TOOLS)
async def test_each_gate_tool_applies_at_off(
    svc: DocumentSyncService, tool: str, gate: str, args: dict[str, Any]
) -> None:
    _set_review(svc, "off")
    reply = await _agent(svc, tool, **args)
    assert reply["status"] in ("done", "waived")
    assert _pending(svc) == []
    data = _gate_data(svc, gate)
    assert data is not None and data["status"] == reply["status"]
    svc.ws.reload()
    assert svc.ws.project.history.entries[-1].author.startswith("agent:")


@pytest.mark.asyncio
async def test_a_held_cut_approved_before_the_stamp_stays_pending(
    svc: DocumentSyncService,
) -> None:
    cut = hold(svc, "CutRange")
    (waive,) = (await _agent(svc, "transcript_refine_waive_tool", reason="no time"))["proposal_ids"]
    svc.ws.reload()
    result = _approve(svc, [cut, waive])
    assert result["approved_ids"] == [waive]
    assert {h["id"]: h["code"] for h in result["held"]} == {cut: "transcript_refine_required"}


def test_a_guest_cannot_stamp_a_gate() -> None:
    for role in ("guest_viewer", "guest_commenter", "guest_editor"):
        assert verdict(role, "StampReviewGate") is Verdict.REFUSE
    assert COMMANDS["StampReviewGate"].guest is None


def test_a_host_stamp_applies_without_an_epilogue(svc: DocumentSyncService) -> None:
    seq0 = head_seq(svc)
    payload = SAMPLES["StampReviewGate"](svc.ws.project)
    reply = host_reply(svc, "StampReviewGate", **payload)
    assert reply["command"]["payload"]["result"]["status"] == "done"
    assert len(_stamps(svc, seq0)) == 1
    assert (_gate_data(svc, "refine") or {}).get("source") == "mcp"
    assert verdict("host_agent", "StampReviewGate") is Verdict.HOLD


@pytest.mark.asyncio
async def test_approving_a_sign_off_that_is_already_recorded_settles_it(
    svc: DocumentSyncService,
) -> None:
    (item_id,) = (await _agent(svc, "transcript_refine_done_tool", notes="read it"))["proposal_ids"]
    _set_review(svc, "off")
    await _agent(svc, "transcript_refine_done_tool", notes="read it")
    svc.ws.reload()
    steps = len(svc.ws.project.history.entries)

    result = _approve(svc, [item_id])

    assert result["approved_ids"] == [item_id]
    assert held_items(svc) == []
    assert _pending(svc) == []
    assert len(load_project(Path(svc.ws.path)).history.entries) == steps
    assert REFINE_GATE.is_clear(load_project(Path(svc.ws.path)))

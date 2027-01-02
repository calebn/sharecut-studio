from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.types import Implementation
from typer.testing import CliRunner

from actors import CLI_PERSON, HOST_AGENT, HOST_PERSON, HTTP_AGENT, NAMED_AGENT, guest_actor
from fixtures.command_samples import OWN_AUTHOR, build_fixture_project
from hold_support import host
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.clips.social import propose_social_clips_replaces
from podcast_mcp.edits.tighten.propose import propose_tighten_replaces
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    EditDecision,
    SocialClipCandidate,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import AgentReview, Verdict
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_sanitize import (
    sanitize_guest_document_event,
    sanitize_guest_project_view,
)
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService
from podcast_mcp.services.document_sync import service as service_mod
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.projection_assembler import build_project_view
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.coded_error import CodedPermissionError

CLAUDE = Implementation(name="claude-code", version="1")
SRC = Path(__file__).resolve().parent.parent / "src" / "podcast_mcp"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("setting") / "template")


@pytest.fixture
def cell(template: Path, tmp_path: Path) -> Callable[[AgentReview], DocumentSyncService]:
    count = 0

    def make(review: AgentReview = "required") -> DocumentSyncService:
        nonlocal count
        count += 1
        target = tmp_path / f"cell{count}"
        shutil.copytree(template.parent, target)
        path = target / template.name
        project = load_project(path)
        project.meta.agent_review = review
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(project)
        return DocumentSyncService.open(path)

    return make


def _set(
    svc: DocumentSyncService, mode: str, actor: Any = HOST_PERSON, role: str = "editor"
) -> Any:
    command = DocumentCommand(
        type="SetAgentReview",
        payload=dict(validate_payload("SetAgentReview", {"mode": mode})),
        client_id="test",
        client_seq=None,
        role=role,  # type: ignore[arg-type]
    )
    return svc.submit(command, actor=actor)


def _result(reply: Any) -> dict[str, Any]:
    return dict(reply["command"]["payload"]["result"])


def _stored(svc: DocumentSyncService) -> AgentReview:
    return load_project(svc.ws.path).meta.agent_review


def _rows(svc: DocumentSyncService) -> list[dict[str, Any]]:
    return [r for r in svc.store.commands_after(0) if r["type"] == "SetAgentReview"]


@pytest.mark.parametrize(("actor", "role"), [(HOST_PERSON, "viewer"), (CLI_PERSON, "cli")])
def test_the_host_person_sets_off_with_a_journal_row_and_no_history_step(
    cell: Callable[..., DocumentSyncService], actor: Any, role: str
) -> None:
    svc = cell("required")
    steps = len(load_project(svc.ws.path).history.entries)
    reply = _set(svc, "off", actor, role)
    assert _result(reply) == {"agent_review": "off", "previous": "required"}
    assert _stored(svc) == "off"
    project = load_project(svc.ws.path)
    assert len(project.history.entries) == steps
    (row,) = _rows(svc)
    assert row["audit"]["actor_kind"] == "host_person"
    assert row["payload"]["result"] == {"agent_review": "off", "previous": "required"}
    back = _result(_set(svc, "required", actor, role))
    assert back == {"agent_review": "required", "previous": "off"}
    assert len(load_project(svc.ws.path).history.entries) == steps


def test_the_same_value_again_is_unchanged_and_writes_no_new_file_revision(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("off")
    path = svc.ws.path
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert _result(_set(svc, "off")) == {"unchanged": True, "agent_review": "off"}
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert _stored(svc) == "off"


@pytest.mark.parametrize("review", ["required", "off"])
@pytest.mark.parametrize("actor", [NAMED_AGENT, HOST_AGENT, HTTP_AGENT])
def test_an_agent_is_refused_at_both_settings_and_nothing_changes(
    cell: Callable[..., DocumentSyncService], actor: Any, review: AgentReview
) -> None:
    svc = cell(review)
    path = svc.ws.path
    before = path.read_bytes()
    seq = len(svc.store.commands_after(0))
    other: AgentReview = "off" if review == "required" else "required"
    with pytest.raises(CodedPermissionError) as raised:
        _set(svc, other, actor, "agent")
    assert raised.value.code == "actor_not_permitted"
    assert path.read_bytes() == before
    assert len(svc.store.commands_after(0)) == seq


@pytest.mark.parametrize("review", ["required", "off"])
@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_a_guest_is_refused_whatever_the_role(
    cell: Callable[..., DocumentSyncService], role: str, review: AgentReview
) -> None:
    svc = cell(review)
    path = svc.ws.path
    before = path.read_bytes()
    seq = len(svc.store.commands_after(0))
    other: AgentReview = "off" if review == "required" else "required"
    with pytest.raises(CodedPermissionError) as raised:
        _set(svc, other, guest_actor(capabilities_for_role(role), OWN_AUTHOR), role)
    assert raised.value.code == "share_capability_required"
    assert path.read_bytes() == before
    assert len(svc.store.commands_after(0)) == seq


def test_history_moves_never_change_the_setting(cell: Callable[..., DocumentSyncService]) -> None:
    svc = cell("required")
    host(svc, "SetClipGain", clip_id="first", gain_db=-1.0, expected={"gain_db": 0.0})
    first = svc.ws.project.history.entries[-1].id
    _set(svc, "off")
    host(svc, "SetClipGain", clip_id="first", gain_db=-2.0, expected={"gain_db": -1.0})
    head = svc.ws.project.history.head_id()
    host(svc, "UndoHistory", expected_head_id=head)
    assert _stored(svc) == "off"
    host(svc, "RedoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert _stored(svc) == "off"
    host(
        svc,
        "RestoreHistory",
        target={"entry_id": first},
        expected_head_id=svc.ws.project.history.head_id(),
    )
    assert load_project(svc.ws.path).clips[0].gain_db == -1.0
    assert _stored(svc) == "off"
    guest = guest_actor(capabilities_for_role("editor"), OWN_AUTHOR)
    edit = DocumentCommand(
        type="SetClipGain",
        payload=dict(
            validate_payload(
                "SetClipGain", {"clip_id": "first", "gain_db": -4.0, "expected": {"gain_db": -1.0}}
            )
        ),
        client_id="guest",
        client_seq=None,
        role="editor",
    )
    svc.submit(edit, actor=guest)
    undo = DocumentCommand(
        type="UndoHistory",
        payload=dict(
            validate_payload("UndoHistory", {"expected_head_id": svc.ws.project.history.head_id()})
        ),
        client_id="guest",
        client_seq=None,
        role="editor",
    )
    svc.submit(undo, actor=guest)
    assert load_project(svc.ws.path).clips[0].gain_db == -1.0
    assert _stored(svc) == "off"
    fresh = DocumentSyncService.open(svc.ws.path)
    assert fresh.ws.project.meta.agent_review == "off"


def test_guests_see_neither_the_value_nor_the_event_type(
    cell: Callable[..., DocumentSyncService], monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = cell("required")
    host_view = build_project_view(svc.ws, audience="host").model_dump(mode="json")
    assert host_view["meta"]["agent_review"] == "required"
    published: list[Any] = []
    real = service_mod.published_applied
    monkeypatch.setattr(
        service_mod,
        "published_applied",
        lambda event, **kw: published.append(real(event, **kw)) or published[-1],
    )
    reply = _set(svc, "off")
    guest_view = sanitize_guest_project_view(
        build_project_view(svc.ws, audience="host").model_dump(mode="json")
    )
    assert "agent_review" not in guest_view["meta"]
    audience_view = build_project_view(svc.ws, audience="guest").model_dump(mode="json")
    assert "agent_review" not in audience_view["meta"]
    event = sanitize_guest_document_event(published[-1])
    assert event["command"] == {"type": "ExternalMutate"}
    text = json.dumps(event, default=str)
    assert "SetAgentReview" not in text and "agent_review" not in text and '"off"' not in text
    assert reply["command"]["type"] == "SetAgentReview"


def test_no_registered_mcp_tool_submits_the_setting_and_the_generic_tool_refuses_it() -> None:
    spec = COMMANDS["SetAgentReview"]
    assert spec.generic_refusal
    assert not hasattr(spec.mcp, "names")
    for source in (SRC / "mcp").rglob("*.py"):
        assert "SetAgentReview" not in source.read_text(), source


@pytest.mark.asyncio
async def test_the_generic_mcp_tool_refuses_the_setting_for_an_agent(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    before = svc.ws.path.read_bytes()
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            result = await client.call_tool(
                "submit_document_command_tool",
                {
                    "project_path": str(svc.ws.path),
                    "command_type": "SetAgentReview",
                    "payload": {"mode": "off"},
                },
            )
    assert not [n for n in names if "agent_review" in n]
    assert result.is_error is True
    assert "cannot be submitted generically" in result.content[0].text
    assert svc.ws.path.read_bytes() == before


runner = CliRunner()
ENV = {"PODCAST_NO_STUDIO_HANDOFF": "1"}


def _cli(path: Path, *args: str, actor: str | None = None) -> Any:
    env = {**ENV, **({"PODCAST_ACTOR": actor} if actor else {})}
    return runner.invoke(
        cli_app, ["episode", "set-agent-review", "--project", str(path), *args], env=env
    )


def test_the_cli_changes_the_value_and_prints_previous_and_new(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    off = _cli(svc.ws.path, "--mode", "off")
    assert off.exit_code == 0, off.output
    assert json.loads(off.stdout) == {"agent_review": "off", "previous": "required"}
    assert _stored(svc) == "off"
    again = _cli(svc.ws.path, "--mode", "off")
    assert json.loads(again.stdout) == {
        "agent_review": "off",
        "previous": "off",
        "unchanged": True,
    }
    info = runner.invoke(cli_app, ["info", "--project", str(svc.ws.path)], env=ENV)
    assert json.loads(info.stdout)["agent_review"] == "off"
    back = _cli(svc.ws.path, "--mode", "required")
    assert json.loads(back.stdout) == {"agent_review": "required", "previous": "off"}


def test_the_cli_refuses_an_agent_actor_and_a_bad_mode(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    before = svc.ws.path.read_bytes()
    refused = _cli(svc.ws.path, "--mode", "off", actor="agent:x")
    assert refused.exit_code != 0
    assert "actor_not_permitted" in (refused.output + repr(refused.exception))
    assert svc.ws.path.read_bytes() == before
    bad = _cli(svc.ws.path, "--mode", "maybe")
    assert bad.exit_code == 2
    assert svc.ws.path.read_bytes() == before


@pytest.mark.asyncio
async def test_the_session_tool_tells_a_host_agent_the_value(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("off")
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            result = await client.call_tool(
                "get_session_state_tool", {"project_path": str(svc.ws.path)}
            )
    assert json.loads(result.content[0].text)["agent_review"] == "off"


async def _tool(path: Path, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            result = await client.call_tool(tool, {"project_path": str(path), **arguments})
    assert result.is_error is not True, result
    return dict(json.loads(result.content[0].text))


CUT = {"track_id": "c", "start": 5.0, "end": 5.4, "use_inaudible_opt": False}
CHAPTER = {"at_time": 3.0, "title": "Fresh chapter"}


@pytest.mark.asyncio
async def test_at_off_the_real_tools_apply_and_review_required_makes_them_wait(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("off")
    path = svc.ws.path
    cut = await _tool(path, "cut_time_range_tool", CUT)
    assert cut["status"] == "applied"
    chapter = await _tool(path, "add_chapter_tool", CHAPTER)
    assert chapter["status"] == "applied"
    project = load_project(path)
    assert "Fresh chapter" in [c.title for c in project.editorial.chapters]
    wait_path = cell("off").ws.path
    chapters = len(load_project(wait_path).editorial.chapters)
    waiting = len([e for e in load_project(wait_path).edit_decisions if not e.applied])
    staged = await _tool(
        wait_path,
        "submit_document_command_tool",
        {
            "command_type": "StageTimeRangeCut",
            "payload": {**CUT, "start": 6.0, "end": 6.4, "review_required": True},
        },
    )
    assert staged
    pending = [e for e in load_project(wait_path).edit_decisions if not e.applied]
    assert len(pending) == waiting + 1
    proposed = await _tool(
        wait_path,
        "submit_document_command_tool",
        {
            "command_type": "ProposeChapter",
            "payload": {"time": 3.0, "title": "Held", "review_required": True},
        },
    )
    assert proposed
    after = load_project(wait_path)
    assert len(after.editorial.chapters) == chapters
    assert len([e for e in after.edit_decisions if not e.applied]) == waiting + 2


def test_the_command_is_host_only_and_both_agent_readings_refuse() -> None:
    spec = COMMANDS["SetAgentReview"]
    assert spec.host_only_reason and spec.guest is None
    assert verdict("host_agent", "SetAgentReview") is Verdict.REFUSE
    assert verdict("host_agent", "SetAgentReview", agent_review="off") is Verdict.REFUSE
    assert verdict("host_person", "SetAgentReview") is Verdict.ALLOW


def test_podcast_doc_submit_refuses_the_setting_even_for_the_host(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    before = svc.ws.path.read_bytes()
    out = runner.invoke(
        cli_app,
        [
            "doc",
            "submit",
            "SetAgentReview",
            "--project",
            str(svc.ws.path),
            "--payload",
            '{"mode": "off"}',
        ],
        env=ENV,
    )
    assert out.exit_code != 0 and "document_command_not_generic" in out.output
    assert svc.ws.path.read_bytes() == before


def test_the_host_http_route_maps_the_role_to_the_actor(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    client = TestClient(create_app())
    url = f"/api/document/command?path={svc.ws.path}"

    def body(role: str) -> dict[str, Any]:
        command = DocumentCommand(
            type="SetAgentReview",
            payload={"mode": "off"},
            client_id="web",
            client_seq=None,
            role=role,  # type: ignore[arg-type]
        )
        return dict(command.to_row())

    before = svc.ws.path.read_bytes()
    assert client.post(url, json=body("agent")).status_code == 403
    assert svc.ws.path.read_bytes() == before
    assert client.post(url, json=body("viewer")).status_code == 200
    assert _stored(svc) == "off"


def _save(svc: DocumentSyncService) -> DocumentSyncService:
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(svc.ws.project)
    return DocumentSyncService.open(svc.ws.path)


def _submit_as_agent(
    svc: DocumentSyncService, command_type: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    cmd = DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=dict(validate_payload(command_type, payload or {})),
        client_id="mcp-agent",
        client_seq=None,
        role="agent",
    )
    return dict(svc.submit(cmd, actor=NAMED_AGENT)["command"]["payload"]["result"])


def test_propose_tighten_applies_when_replacing_nothing_and_holds_otherwise(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    kept_manual = EditDecision(
        id="kept-manual",
        track_id="a",
        start=0.5,
        end=0.9,
        reason="manual:cut",
        review_required=True,
        applied=False,
    )
    kept_reviewed = EditDecision(
        id="kept-reviewed",
        track_id="a",
        start=1.5,
        end=1.8,
        reason="filler:um",
        review_required=True,
        applied=True,
    )
    svc.ws.project.edit_decisions = [kept_manual, kept_reviewed]
    svc.ws.project.transcript_data.per_track = [
        Transcript(
            track_id="a",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.4),
                TranscriptWord(text="um", start=2.0, end=2.4),
                TranscriptWord(text="world", start=2.8, end=3.2),
            ],
        )
    ]
    svc = _save(svc)

    assert not propose_tighten_replaces(svc.ws.project)
    assert verdict("host_agent", "ProposeTighten", project=svc.ws.project) is Verdict.ALLOW
    assert verdict("host_agent", "ProposeTighten") is Verdict.HOLD

    rows_before = len(svc.store.commands_after(0))
    applied = _submit_as_agent(svc, "ProposeTighten")
    assert applied.get("status") != "held"
    after = load_project(svc.ws.path)
    assert {e.id for e in after.edit_decisions} >= {"kept-manual", "kept-reviewed"}
    assert not [e for e in after.edit_decisions if e.command_proposal is not None]
    assert [r["type"] for r in svc.store.commands_after(0)[rows_before:]] == ["ProposeTighten"]

    # Adding a pending tighten decision (e.g. a host-retimed filler hit) switches verdict to HOLD.
    svc = DocumentSyncService.open(svc.ws.path)
    if not propose_tighten_replaces(svc.ws.project):
        svc.ws.project.edit_decisions.append(
            EditDecision(
                id="retimed-filler",
                track_id="a",
                start=2.05,
                end=2.35,
                reason="filler:um",
                review_required=True,
                applied=False,
            )
        )
        svc = _save(svc)
    assert propose_tighten_replaces(svc.ws.project)
    assert verdict("host_agent", "ProposeTighten", project=svc.ws.project) is Verdict.HOLD

    before_ids = [e.id for e in svc.ws.project.edit_decisions]
    held = _submit_as_agent(svc, "ProposeTighten")
    assert held["status"] == "held"
    reloaded = load_project(svc.ws.path)
    held_cmds = [e for e in reloaded.edit_decisions if e.command_proposal is not None]
    assert len(held_cmds) == 1
    assert held_cmds[0].command_proposal is not None
    assert held_cmds[0].command_proposal.command_type == "ProposeTighten"
    assert [e.id for e in reloaded.edit_decisions if e.command_proposal is None] == before_ids

    # An unreviewed applied filler/pause cut is also regenerated on rerun, so it holds too.
    svc.ws.project.edit_decisions = [
        EditDecision(
            id="applied-auto-filler",
            track_id="a",
            start=2.0,
            end=2.4,
            reason="filler:um",
            review_required=False,
            applied=True,
        )
    ]
    svc = _save(svc)
    assert propose_tighten_replaces(svc.ws.project)
    assert verdict("host_agent", "ProposeTighten", project=svc.ws.project) is Verdict.HOLD


def test_propose_social_clips_applies_when_replacing_nothing_and_holds_otherwise(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    manual = SocialClipCandidate(
        id="manual_keep",
        track_id="a",
        start=40.0,
        end=60.0,
        title_suggestion="Manual",
        review_required=True,
        approved=False,
    )
    approved = SocialClipCandidate(
        id="clip-approved",
        track_id="a",
        start=80.0,
        end=100.0,
        title_suggestion="Approved",
        review_required=False,
        approved=True,
    )
    svc.ws.project.transcript_data.per_track = []
    svc.ws.project.social.clip_candidates = [manual, approved]
    svc.ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="a",
                speaker="Host",
                start=120.0,
                end=145.0,
                text="Why does this work? Here is the secret in 3 steps!",
            )
        ]
    )
    svc.ws.project.clips[1].source_end = 200.0
    assert svc.ws.project.tracks[0].media is not None
    svc.ws.project.tracks[0].media.duration_sec = 300.0
    svc = _save(svc)

    assert not propose_social_clips_replaces(svc.ws.project)
    assert verdict("host_agent", "ProposeSocialClips", project=svc.ws.project) is Verdict.ALLOW
    assert verdict("host_agent", "ProposeSocialClips") is Verdict.HOLD

    rows_before = len(svc.store.commands_after(0))
    applied = _submit_as_agent(svc, "ProposeSocialClips", {"max_clips": 2})
    assert applied.get("status") != "held"
    assert applied["proposed"] >= 1
    after = load_project(svc.ws.path)
    assert {c.id for c in after.social.clip_candidates[:2]} == {"manual_keep", "clip-approved"}
    assert len(after.social.clip_candidates) >= 3
    assert not [e for e in after.edit_decisions if e.command_proposal is not None]
    assert [r["type"] for r in svc.store.commands_after(0)[rows_before:]] == ["ProposeSocialClips"]

    # An unapproved auto-proposed candidate (even host-retitled) would be dropped -> HOLD.
    svc = DocumentSyncService.open(svc.ws.path)
    unapproved = next(
        c for c in svc.ws.project.social.clip_candidates if not c.approved and c.id != "manual_keep"
    )
    unapproved.title_suggestion = "Host retitled hook"
    svc = _save(svc)
    assert propose_social_clips_replaces(svc.ws.project)
    assert verdict("host_agent", "ProposeSocialClips", project=svc.ws.project) is Verdict.HOLD

    held = _submit_as_agent(svc, "ProposeSocialClips", {"max_clips": 2})
    assert held["status"] == "held"
    reloaded = load_project(svc.ws.path)
    assert [
        c.title_suggestion for c in reloaded.social.clip_candidates if c.id == unapproved.id
    ] == ["Host retitled hook"]
    held_cmds = [e for e in reloaded.edit_decisions if e.command_proposal is not None]
    assert [e.command_proposal.command_type for e in held_cmds if e.command_proposal] == [
        "ProposeSocialClips"
    ]


def test_conditional_propose_rechecks_under_the_project_lock(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    svc.ws.project.social.clip_candidates = []
    svc.ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="a",
                speaker="Host",
                start=120.0,
                end=145.0,
                text="Why does this work? Here is the secret in 3 steps!",
            )
        ]
    )
    assert svc.ws.project.tracks[0].media is not None
    svc.ws.project.tracks[0].media.duration_sec = 300.0
    svc = _save(svc)

    injected = False
    real_lock = svc._journal_write_lock

    @contextmanager
    def inject_unapproved_clip() -> Iterator[Any]:
        nonlocal injected
        if not injected:
            injected = True
            on_disk = load_project(svc.ws.path)
            on_disk.social.clip_candidates.append(
                SocialClipCandidate(
                    id="concurrent-retitled",
                    track_id="a",
                    start=10.0,
                    end=30.0,
                    title_suggestion="Concurrent title",
                )
            )
            with write_grant(WriteGrantKind.DISPATCHER):
                save_project(on_disk)
        with real_lock() as store:
            yield store

    svc._journal_write_lock = inject_unapproved_clip  # type: ignore[method-assign]
    result = _submit_as_agent(svc, "ProposeSocialClips", {"max_clips": 2})
    assert injected
    assert result["status"] == "held"
    reloaded = load_project(svc.ws.path)
    assert [c.id for c in reloaded.social.clip_candidates] == ["concurrent-retitled"]
    held_cmds = [e for e in reloaded.edit_decisions if e.command_proposal is not None]
    assert [e.command_proposal.command_type for e in held_cmds if e.command_proposal] == [
        "ProposeSocialClips"
    ]

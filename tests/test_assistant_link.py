"""What is done through a link an assistant made carries the assistant's limits (#3125)."""

from __future__ import annotations

import dataclasses
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.guest_helpers import call_tool, mcp_refusal
from tests.test_deliver_listen_pin import _seed_dialogue
from tests.test_held_av_exports import _review
from tests.test_share_http_mcp_parity import _load_contract

from actors import HOST_AGENT, HOST_PERSON, guest_actor
from fixtures.command_samples import (
    OTHER_EDIT,
    REVIEW_VERSION,
    SAMPLES,
    build_fixture_project,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.models.actor import Guest, SubmitActor, acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    REVIEW_ROLE_CAPABILITIES,
    ReviewRole,
    ReviewService,
    ShareService,
    capabilities_for_role,
)
from podcast_mcp.services.collaboration.assistant_link import (
    ACTIONS,
    LINK_LIMITED,
    READ_TOOLS,
    REFUSING_RULES,
    Rule,
)
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document.boundary import TrimBoundaryTarget
from podcast_mcp.services.document_sync import COMMANDS, DocumentSyncService
from podcast_mcp.services.document_sync import service as sync_service
from podcast_mcp.services.document_sync.actor_policy import guest_verdict
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.remote_mcp.tools import TOOL_HANDLERS
from podcast_mcp.util.coded_error import CodedError

LIMITED = tuple(a for a in ACTIONS if a.rule in REFUSING_RULES)
ROLES = (ReviewRole.COMMENTER, ReviewRole.EDITOR)
_READS = frozenset({"GET", "HEAD", "OPTIONS"})

#: Guest mutations outside ``/api/review/``, and why the table does not hold them.
OUTSIDE_THE_TABLE = {
    ("DELETE", "/api/rec/{token}/upload"): "a recording room seat sends its own recording",
    ("POST", "/api/rec/{token}/upload"): "a recording room seat sends its own recording",
    (
        "POST",
        "/api/rec/{token}/upload/exclude",
    ): "a recording seat resolves its own off-record index",
    ("POST", "/api/rec/{token}/upload/commit"): "a recording room seat sends its own recording",
    ("POST", "/api/rec/{token}/upload/presign"): "a recording room seat sends its own recording",
    (
        "POST",
        "/api/rec/{token}/video/segments/complete",
    ): "a recording room seat sends its own recording",
    (
        "POST",
        "/api/rec/{token}/video/segments/presign",
    ): "a recording room seat sends its own recording",
    ("POST", "/mcp/{token}/mcp"): "each tool it calls has its own rule",
    (
        "WEBSOCKET",
        "/api/rec/{token}/ws",
    ): "the room's control plane; it refuses showing guests the notes",
    ("WEBSOCKET", "/api/review/{token}/daw/ws"): "takes presence only; edits use the command route",
}


@pytest.fixture
def world(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SimpleNamespace]:
    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    version = ReviewService(ws).publish(label="v1")["id"]
    ws.reload()

    def mint() -> str:
        return ShareService(ws).create(
            review_version_id=version,
            capabilities=capabilities_for_role("editor", with_mcp=True),
        )["token"]

    tokens = {"host": mint()}
    with acting_as(HOST_AGENT):
        tokens["assistant"] = mint()
    yield SimpleNamespace(client=TestClient(create_app()), tokens=tokens, path=ws.path)


def _files(path: Path) -> dict[str, bytes]:
    root = path.parent
    kept = [path, *root.glob("artifacts/**/*"), *root.glob("export/**/*"), *root.glob("*.yaml")]
    return {
        str(f.relative_to(root)): f.read_bytes()
        for f in kept
        if f.is_file() and not f.name.endswith(".lock") and "session" not in f.parts
    }


def _http(world: SimpleNamespace, link: str, method: str, template: str) -> Any:
    path = template.replace("{token}", world.tokens[link])
    return world.client.request(method, re.sub(r"\{[^}]+\}", "x", path), json={})


def _code(response: Any) -> str | None:
    return response.headers.get("X-Sharecut-Error-Code")


def test_every_guest_mutation_and_tool_has_one_rule() -> None:
    live = _load_contract()._iter_app_routes()
    mutations = {
        (method, path) for method, path in live if method not in _READS and "{token}" in path
    }
    rows = [(a.method, a.path) for a in ACTIONS]
    tools = [a.tool for a in ACTIONS if a.tool]

    assert len(rows) == len(set(rows))
    assert set(rows) | set(OUTSIDE_THE_TABLE) == mutations
    assert len(tools) == len(set(tools))
    assert not READ_TOOLS & set(tools)
    assert READ_TOOLS | set(tools) == set(TOOL_HANDLERS)


@pytest.mark.parametrize(
    "tail", ["daw/made-up", "daw/export/", "daw%2Fmade-up"], ids=["unknown", "slash", "encoded"]
)
def test_a_route_with_no_row_is_refused(world: SimpleNamespace, tail: str) -> None:
    refused = _http(world, "assistant", "POST", f"/api/review/{{token}}/{tail}")
    plain = _http(world, "host", "POST", f"/api/review/{{token}}/{tail}")

    assert (refused.status_code, _code(refused)) == (403, LINK_LIMITED)
    assert _code(plain) != LINK_LIMITED


@pytest.mark.parametrize("action", LIMITED, ids=lambda a: f"{a.method} {a.path[20:]}")
def test_a_limited_action_is_refused_over_http_and_mcp(world: SimpleNamespace, action: Any) -> None:
    before = _files(world.path)

    response = _http(world, "assistant", action.method, action.path)
    assert (response.status_code, _code(response)) == (403, LINK_LIMITED)
    assert response.json()["detail"].startswith("This link was made by the host's AI assistant")
    if action.tool:
        code, text = mcp_refusal(call_tool(world, action.tool, {}, "assistant"))
        assert code == LINK_LIMITED
        assert "Nothing was changed." in text
    assert _files(world.path) == before

    assert _code(_http(world, "host", action.method, action.path)) != LINK_LIMITED
    if action.tool:
        assert LINK_LIMITED not in str(call_tool(world, action.tool, {}, "host"))


@pytest.mark.parametrize(
    "action", [a for a in ACTIONS if a.rule is Rule.WAITS], ids=lambda a: str(a.tool)
)
def test_what_waits_runs_at_review_off(world: SimpleNamespace, action: Any) -> None:
    _review(world.path, "off")

    assert _code(_http(world, "assistant", action.method, action.path)) != LINK_LIMITED
    assert LINK_LIMITED not in str(call_tool(world, action.tool, {}, "assistant"))


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("assistant-link") / "template")


def _cell(template: Path, root: Path, review: str) -> Path:
    path = shutil.copytree(template.parent, root) / template.name
    _review(path, review)
    return path


def _link(role: ReviewRole, *, assistant: bool) -> Guest:
    guest = guest_actor(REVIEW_ROLE_CAPABILITIES[role], "share:matrix-guest")
    return dataclasses.replace(guest, assistant_made=assistant)


def _submit(path: Path, actor: SubmitActor, command_type: str, payload: dict[str, Any]) -> None:
    DocumentSyncService.open(path).submit(
        DocumentCommand(
            type=command_type,  # type: ignore[arg-type]
            payload=dict(validate_payload(command_type, payload)),
            client_id="test",
            client_seq=None,
            role="agent" if actor == HOST_AGENT else "guest",
        ),
        actor=actor,
    )


def _sample(path: Path, command_type: str, extra: dict[str, Any]) -> dict[str, Any]:
    payload = {**SAMPLES[command_type](load_project(path)), **extra}
    if "entry" in payload:
        payload["edits"] = [{**e, **payload.pop("entry")} for e in payload["edits"]]
    return payload


def _clips(path: Path) -> list[dict[str, Any]]:
    return [clip.model_dump(mode="json") for clip in load_project(path).clips]


def _attempt(
    path: Path, actor: SubmitActor, command_type: str, extra: dict[str, Any]
) -> tuple[bool, str | None]:
    before = _clips(path)
    refusal = None
    try:
        _submit(path, actor, command_type, _sample(path, command_type, extra))
    except (CodedError, ValueError, KeyError) as exc:
        refusal = getattr(exc, "code", type(exc).__name__)
    return _clips(path) != before, refusal


#: Payloads an assistant's own call never honours: each asks to skip the host.
FORGED: tuple[tuple[str, dict[str, Any]], ...] = (
    ("StageTimeRangeCut", {"review_required": False}),
    ("ApplyEditPlan", {"review_required": False}),
    ("ApplyEditPlan", {"review_required": False, "entry": {"applied": True}}),
    ("CutRange", {"override_audio_checks": True}),
    ("EditSelectedRange", {"override_audio_checks": True}),
)


@pytest.mark.parametrize("role", ROLES, ids=str)
@pytest.mark.parametrize("review", ["required", "off"])
def test_the_link_changes_no_clip_the_assistant_could_not(
    review: str, role: ReviewRole, template: Path, tmp_path: Path
) -> None:
    cases = [(t, {}) for t in sorted(COMMANDS) if t in SAMPLES] + list(FORGED)
    looser = []
    for index, (command_type, extra) in enumerate(cases):
        if guest_verdict(REVIEW_ROLE_CAPABILITIES[role], command_type) == "refuse":
            continue
        theirs = _cell(template, tmp_path / f"link-{index}", review)
        changed, _ = _attempt(theirs, _link(role, assistant=True), command_type, extra)
        if not changed:
            continue
        own = _cell(template, tmp_path / f"own-{index}", review)
        if not _attempt(own, HOST_AGENT, command_type, extra)[0]:
            looser.append((command_type, extra))

    assert looser == []


@pytest.mark.parametrize("review", ["required", "off"])
@pytest.mark.parametrize(("command_type", "extra"), FORGED[:3], ids=str)
def test_a_marked_link_stages_no_row_that_skips_the_host(
    command_type: str, extra: dict[str, Any], review: str, template: Path, tmp_path: Path
) -> None:
    def waived(actor: SubmitActor, root: Path) -> list[bool]:
        path = _cell(template, root, review)
        seeded = {edit.id for edit in load_project(path).edit_decisions}
        _attempt(path, actor, command_type, extra)
        return [
            not edit.review_required
            for edit in load_project(path).edit_decisions
            if edit.id not in seeded
        ]

    assert waived(_link(ReviewRole.EDITOR, assistant=True), tmp_path / "limited") == [False]


@pytest.mark.parametrize("review", ["required", "off"])
def test_a_marked_link_may_not_override_the_audio_checks(
    review: str, template: Path, tmp_path: Path
) -> None:
    extra = {"override_audio_checks": True}
    path = _cell(template, tmp_path / "cell", review)

    changed, refusal = _attempt(
        path, _link(ReviewRole.EDITOR, assistant=True), "EditSelectedRange", extra
    )

    assert (changed, refusal) == (False, LINK_LIMITED)


def test_a_marked_editor_decides_only_its_own_items_at_review_off(
    template: Path, tmp_path: Path
) -> None:
    path = _cell(template, tmp_path / "cell", "off")

    with pytest.raises(CodedError) as refused:
        _submit(
            path, _link(ReviewRole.EDITOR, assistant=True), "RejectEdits", {"ids": [OTHER_EDIT]}
        )

    assert refused.value.code == LINK_LIMITED


def test_review_turned_on_during_a_marked_command_refuses_it(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _cell(template, tmp_path / "cell", "off")
    lock = sync_service.request_render_lock

    def host_turns_review_on(*args: Any) -> Any:
        _review(path, "required")
        return lock(*args)

    monkeypatch.setattr(sync_service, "request_render_lock", host_turns_review_on)

    with pytest.raises(CodedError) as refused:
        _submit(
            path,
            _link(ReviewRole.EDITOR, assistant=True),
            "SetTrackMute",
            {"track_id": "a", "muted": True},
        )

    assert refused.value.code == LINK_LIMITED
    assert not any(track.muted for track in load_project(path).tracks)


#: Ripple cuts on track "a" that also cut the words track "b" says at the same moment.
CROSSING_CUTS: dict[str, dict[str, Any]] = {
    "DeleteClip": {"clip_id": "first", "mode": "ripple"},
    "TrimClipEdge": {"clip_id": "first", "edge": "out", "source_sec": 1.0, "mode": "ripple"},
    "CutRange": {"start": 1.0, "end": 2.0, "mode": "ripple", "track_ids": ["a"]},
}


def _share(path: Path, *, assistant: bool) -> str:
    with acting_as(HOST_AGENT if assistant else HOST_PERSON):
        return ShareService(ProjectWorkspace.open(path)).create(
            review_version_id=REVIEW_VERSION,
            capabilities=capabilities_for_role("editor", with_mcp=True),
        )["token"]


def _crossing_payload(path: Path, command_type: str) -> dict[str, Any]:
    payload = dict(CROSSING_CUTS[command_type])
    if command_type == "TrimClipEdge":
        ws = ProjectWorkspace.open(path)
        target = TrimBoundaryTarget(
            clip_id=payload["clip_id"], edge=payload["edge"], mode=payload["mode"]
        )
        with ws.transaction():
            payload["expected_token"] = EditService(ws).boundary_context(target).token
    if command_type == "CutRange":
        _submit(path, HOST_PERSON, "StampReviewGate", _sample(path, "StampReviewGate", {}))
    return payload


def _over_http(token: str, command_type: str, payload: dict[str, Any]) -> None:
    response = TestClient(create_app()).post(
        f"/api/review/{token}/daw/document/command",
        json={"type": command_type, "payload": payload, "client_id": "guest"},
    )
    assert response.status_code == 200, response.text


def _over_mcp(token: str, command_type: str, payload: dict[str, Any]) -> None:
    link = SimpleNamespace(tokens={"editor": token})
    reply = call_tool(
        link, "guest_submit_document_command", {"type": command_type, "payload": payload}
    )
    assert reply["result"]["isError"] is False, reply


@pytest.mark.parametrize("send", [_over_http, _over_mcp], ids=["http", "mcp"])
@pytest.mark.parametrize("command_type", CROSSING_CUTS)
def test_a_marked_link_cuts_no_speech_the_assistant_would_ask_about(
    command_type: str, send: Any, template: Path, tmp_path: Path
) -> None:
    own = _cell(template, tmp_path / "own", "off")
    before = _clips(own)
    _submit(own, HOST_AGENT, command_type, _crossing_payload(own, command_type))
    theirs = _cell(template, tmp_path / "link", "off")

    send(_share(theirs, assistant=True), command_type, _crossing_payload(theirs, command_type))

    assert _clips(own) == before
    assert _clips(theirs) == before


@pytest.mark.parametrize("command_type", CROSSING_CUTS)
def test_a_persons_editor_link_still_cuts_across_speech(
    command_type: str, template: Path, tmp_path: Path
) -> None:
    path = _cell(template, tmp_path / "cell", "off")
    before = _clips(path)

    _over_http(_share(path, assistant=False), command_type, _crossing_payload(path, command_type))

    assert _clips(path) != before


def test_a_marked_links_staged_cut_is_not_a_persons(template: Path, tmp_path: Path) -> None:
    path = _cell(template, tmp_path / "cell", "required")
    seeded = {edit.id for edit in load_project(path).edit_decisions}

    _over_http(
        _share(path, assistant=True), "EditSelectedRange", _sample(path, "EditSelectedRange", {})
    )

    staged = [e for e in load_project(path).edit_decisions if e.id not in seeded]
    assert [(e.proposal_origin, e.boundary_intent) for e in staged] == [
        ("programmatic", "programmatic")
    ]


@pytest.mark.parametrize("role", ROLES, ids=str)
@pytest.mark.parametrize("command_type", ["ProposeChapter", "ProposeEnvelope"])
def test_a_marked_links_proposal_waits_at_review_off(
    command_type: str, role: ReviewRole, template: Path, tmp_path: Path
) -> None:
    path = _cell(template, tmp_path / "cell", "off")
    before = load_project(path)

    _submit(path, _link(role, assistant=True), command_type, _sample(path, command_type, {}))

    after = load_project(path)
    seeded = {edit.id for edit in before.edit_decisions}
    assert [(e.review_required, e.applied) for e in after.edit_decisions if e.id not in seeded] == [
        (True, False)
    ]
    assert after.chapters == before.chapters
    assert after.tracks == before.tracks


def test_a_comment_through_a_marked_link_keeps_the_typed_name(world: SimpleNamespace) -> None:
    response = world.client.post(
        f"/api/review/{world.tokens['assistant']}/comments",
        json={"body": "Tighten this", "author": "Sam", "timeline_start": 0.5},
    )

    assert response.status_code == 200, response.text
    assert [c.author for c in load_project(world.path).comments] == ["Sam"]

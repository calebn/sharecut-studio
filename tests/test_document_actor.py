"""Tests for the document-plane Actor value object and call-site wiring (#3115 Item 3)."""

from __future__ import annotations

import contextvars
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from actors import CLI_PERSON, HOST_AGENT, HOST_PERSON, guest_actor
from pending_baseline import pending_baseline
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    MediaAsset,
    Track,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import (
    DEFAULT_AGENT_SLUG,
    HTTP_AGENT_SLUG,
    Guest,
    HostAgent,
    HostPerson,
    System,
    acting_as,
    author_of,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import (
    capabilities_for_role,
)
from podcast_mcp.services.collaboration.share_comments import (
    share_add_comment,
    share_add_reply,
    share_set_action_done,
)
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import (
    PROGRAMMATIC_COMMAND,
    DocumentCommand,
    DocumentSyncService,
    actor_class,
    host_actor_for_role,
    submit_guest_comment_command,
    submit_host_document_command,
)
from podcast_mcp.services.document_sync.actor import journal_role
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError


def _add_comment_cmd(client_id: str, role: Any, client_seq: int | None = 1) -> DocumentCommand:
    return DocumentCommand(
        type="AddComment",
        payload={"body": "note", "author": client_id, "timeline_start": 1.0},
        client_id=client_id,
        role=role,
        client_seq=client_seq,
    )


def _seed_host_track(ws: ProjectWorkspace) -> None:
    def _add(project: Any) -> None:
        if not any(t.id == "host" for t in project.tracks):
            project.tracks.append(
                Track(
                    id="host",
                    label="Host",
                    media=MediaAsset(path="raw/host.wav", duration_sec=5.0),
                )
            )
            project.clips.append(
                Clip(
                    id="c1",
                    track_id="host",
                    source_start=0.0,
                    source_end=5.0,
                    timeline_start=0.0,
                )
            )

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("seed track", "seed track", _add)


def _share(
    minimal_project: Path, sample_wav: Path, caps: list[str], *, label: str
) -> dict[str, Any]:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    _seed_host_track(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        version = ReviewService(ws).publish(label=label)
    return ShareService(ws).create(
        review_version_id=version["id"],
        public_base_url="https://share.example",
        capabilities=caps,
    )


def test_actor_types_are_immutable_and_name_their_author() -> None:
    assert author_of(HOST_PERSON) == "host"
    assert author_of(HOST_AGENT) == "agent:agent"
    assert author_of(CLI_PERSON) == "host"
    assert author_of(guest_actor({"view", "comment"}, "share:s1")) == "share:s1"
    assert author_of(System()) == "system"
    assert author_of(System(author="share:s2")) == "share:s2"
    with pytest.raises(FrozenInstanceError):
        cast(Any, HOST_PERSON).client_id = "tab-2"


def test_guest_without_capabilities_cannot_be_built() -> None:
    with pytest.raises(CodedPermissionError) as refused:
        Guest("s1", "guest:s1", frozenset())
    assert refused.value.code == "actor_capabilities_required"


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("viewer", HostPerson("studio", "c2")),
        ("cli", HostPerson("cli", "c2")),
        ("agent", HostAgent(HTTP_AGENT_SLUG, "c2")),
    ],
)
def test_host_route_roles_map_to_host_actors(role: str, expected: Any) -> None:
    assert host_actor_for_role(role, "c2") == expected


@pytest.mark.parametrize("role", ["guest", "admin", "host", ""])
def test_host_route_refuses_every_other_role(role: str) -> None:
    with pytest.raises(CodedValueError, match="Unknown client role"):
        host_actor_for_role(role, "c1")


@pytest.mark.parametrize(
    ("caps", "expected"),
    [
        (capabilities_for_role("viewer"), "guest_viewer"),
        (capabilities_for_role("commenter"), "guest_commenter"),
        (capabilities_for_role("editor"), "guest_editor"),
        (["play"], "guest_viewer"),
    ],
)
def test_actor_class_follows_the_share_role(caps: list[str], expected: str) -> None:
    assert actor_class(guest_actor(caps)) == expected
    assert actor_class(HOST_PERSON) == "host_person"
    assert actor_class(HOST_AGENT) == "host_agent"


def test_submit_without_an_actor_is_refused_by_the_signature(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    with pytest.raises(TypeError, match="actor"):
        cast(Any, svc).submit(_add_comment_cmd("tab-1", "viewer"))


def test_host_submit_outside_a_boundary_refuses_actor_missing(minimal_project: Path) -> None:
    def submit() -> None:
        submit_host_document_command(
            minimal_project,
            "AddComment",
            {"body": "a", "author": "agent", "timeline_start": 1.0},
        )

    with pytest.raises(CodedPermissionError) as refused:
        contextvars.Context().run(submit)
    assert refused.value.code == "actor_missing"
    with acting_as(System()), pytest.raises(CodedPermissionError) as system:
        submit()
    assert system.value.code == "actor_missing"


def test_submit_derives_capabilities_and_author_from_actor(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_host_track(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "seed decision",
            "seed decision",
            lambda p: p.edit_decisions.append(
                EditDecision(
                    id="e1",
                    type=EditDecisionType.MUTE,
                    track_id="host",
                    start=0.5,
                    end=1.0,
                    reason="filler:um",
                    author="Alice",
                )
            ),
        )

    svc = DocumentSyncService.open(minimal_project)
    # Commenter actor with capabilities carried only on Actor:
    # UpdatePendingEdit of another author's decision is refused via derived capabilities + author.
    commenter_actor = guest_actor(
        capabilities_for_role("commenter"), "share:bob", client_id="guest:1"
    )
    with pytest.raises(PermissionError):
        svc.submit(
            DocumentCommand(
                type="UpdatePendingEdit",
                payload={
                    "id": "e1",
                    "start": 0.4,
                    "end": 1.0,
                    "expected": pending_baseline(svc.ws.project, "e1"),
                },
                client_id="guest:1",
                role="guest",
                client_seq=1,
            ),
            actor=commenter_actor,
        )

    # Same actor authoring its own suggestion can retime it because Actor.author propagates.
    suggested = svc.submit(
        DocumentCommand(
            type="SuggestPendingEdit",
            payload={"track_id": "host", "start": 1.2, "end": 1.5, "reason": "trim"},
            client_id="guest:1",
            role="guest",
            client_seq=2,
        ),
        actor=commenter_actor,
    )
    created_id = suggested["command"]["payload"]["result"]["id"]
    updated = svc.submit(
        DocumentCommand(
            type="UpdatePendingEdit",
            payload={
                "id": created_id,
                "start": 1.25,
                "end": 1.5,
                "expected": pending_baseline(load_project(minimal_project), created_id),
            },
            client_id="guest:1",
            role="guest",
            client_seq=3,
        ),
        actor=commenter_actor,
    )
    assert updated["ok"] is True


def test_submit_preserves_viewer_deny_editor_allow_and_host_roles(minimal_project: Path) -> None:
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE

    ws = ProjectWorkspace.open(minimal_project)
    _seed_host_track(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "seed mute",
            "seed mute",
            lambda p: (
                REFINE_GATE.mark_done(p, notes="test"),
                p.edit_decisions.append(
                    EditDecision(
                        id="m1",
                        type=EditDecisionType.MUTE,
                        track_id="host",
                        start=0.5,
                        end=1.0,
                        reason="filler:um",
                    )
                ),
            ),
        )
        assert EditService(ws).approve(["m1"]) == 1
    record_id = ProjectWorkspace.open(minimal_project).project.editorial.edit_log[0].id

    svc = DocumentSyncService.open(minimal_project)
    viewer_actor = guest_actor(capabilities_for_role("viewer"), client_id="guest:v")
    with pytest.raises(PermissionError, match="RestoreAppliedEdit"):
        svc.submit(
            DocumentCommand(
                type="RestoreAppliedEdit",
                payload={"ids": [record_id], "dry_run": False},
                client_id="guest:v",
                role="guest",
                client_seq=1,
            ),
            actor=viewer_actor,
        )

    editor_actor = guest_actor(capabilities_for_role("editor"), client_id="guest:e")
    restored = svc.submit(
        DocumentCommand(
            type="RestoreAppliedEdit",
            payload={"ids": [record_id], "dry_run": True},
            client_id="guest:e",
            role="guest",
            client_seq=1,
        ),
        actor=editor_actor,
    )
    assert restored["ok"] is True

    for actor, cmd in (
        (HOST_PERSON, _add_comment_cmd("tab-1", "viewer", client_seq=1)),
        (HOST_AGENT, _add_comment_cmd("mcp:host", "agent", client_seq=None)),
        (CLI_PERSON, _add_comment_cmd("cli:host", "cli", client_seq=None)),
    ):
        reply = svc.submit(cmd, actor=actor)
        assert reply["ok"] is True


def test_partial_cap_guest_comment_remains_allowed(minimal_project: Path, sample_wav: Path) -> None:
    share = _share(minimal_project, sample_wav, ["play", "comment"], label="partial")
    added = share_add_comment(
        share["token"],
        body="partial-cap comment",
        author="Guest",
        timeline_start=1.0,
    )
    assert added["body"] == "partial-cap comment"


def test_each_submit_entry_point_stamps_its_actor(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Any, Any]] = []
    original_submit = DocumentSyncService.submit

    def spy_submit(
        self: DocumentSyncService, command: DocumentCommand, **kwargs: Any
    ) -> dict[str, Any]:
        seen.append((kwargs.get("actor"), kwargs.get("intent")))
        return original_submit(self, command, **kwargs)

    monkeypatch.setattr(DocumentSyncService, "submit", spy_submit)

    comment = {"body": "a", "author": "agent", "timeline_start": 1.0}
    with acting_as(HostAgent(DEFAULT_AGENT_SLUG, "mcp-agent")):
        submit_host_document_command(minimal_project, "AddComment", comment)
    with acting_as(HostPerson("cli", "cli:host")):
        submit_host_document_command(minimal_project, "AddComment", comment)
    with acting_as(HostAgent(DEFAULT_AGENT_SLUG, "mcp-agent")):
        submit_host_document_command(minimal_project, "AddComment", comment, client_id="tab-9")
    submit_guest_comment_command(
        ProjectWorkspace.open(minimal_project),
        {"id": "share-42", "capabilities": ["comment", "view"]},
        "AddComment",
        {"body": "g", "author": "Guest", "timeline_start": 1.0},
    )

    with TestClient(create_app()) as client:
        for role, client_id in (("viewer", "daw-tab"), ("agent", "http-agent"), ("cli", "cli-tab")):
            posted = client.post(
                f"/api/document/command?path={quote(str(minimal_project))}",
                json={
                    "type": "AddComment",
                    "payload": {"body": role, "author": "v", "timeline_start": 1.0},
                    "client_id": client_id,
                    "role": role,
                    "client_seq": 1,
                },
            )
            assert posted.status_code == 200, posted.text
        refused = client.post(
            f"/api/document/command?path={quote(str(minimal_project))}",
            json={
                "type": "AddComment",
                "payload": {"body": "g", "author": "v", "timeline_start": 1.0},
                "client_id": "forged",
                "role": "guest",
                "client_seq": 1,
            },
        )
        assert refused.status_code >= 400

        share = _share(
            minimal_project,
            sample_wav,
            capabilities_for_role("editor", with_mcp=True),
            label="GuestLabel",
        )
        r_guest = client.post(
            f"/api/review/{share['token']}/daw/document/command",
            json={
                "type": "SuggestPendingEdit",
                "payload": {"track_id": "host", "start": 0.2, "end": 0.4, "reason": "r"},
                "client_id": "guest-browser",
                "role": "viewer",
                "client_seq": 1,
            },
        )
        assert r_guest.status_code == 200, r_guest.text

    rpc = handle_mcp_jsonrpc(
        share["token"],
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "guest_submit_document_command",
                "arguments": {
                    "type": "SuggestPendingEdit",
                    "payload": {"track_id": "host", "start": 0.5, "end": 0.7, "reason": "r2"},
                    "client_id": "guest-mcp",
                },
            },
        },
    )
    assert "error" not in rpc, rpc

    caps = frozenset(capabilities_for_role("editor", with_mcp=True))
    share_id = str(share["id"])
    assert seen == [
        (HostAgent(DEFAULT_AGENT_SLUG, "mcp-agent"), None),
        (HostPerson("cli", "cli:host"), None),
        (HostAgent(DEFAULT_AGENT_SLUG, "tab-9"), None),
        (Guest("share-42", "guest:share-42", frozenset({"comment", "view"})), None),
        (HostPerson("studio", "daw-tab"), "apply"),
        (HostAgent(HTTP_AGENT_SLUG, "http-agent"), "apply"),
        (HostPerson("cli", "cli-tab"), "apply"),
        (Guest(share_id, "guest-browser", caps), "apply"),
        (Guest(share_id, "guest-mcp", caps, through_assistant=True), None),
    ]


@pytest.mark.parametrize(
    ("actor", "kind", "author", "client_seq"),
    [
        (HOST_PERSON, "host_person", None, 1),
        (HOST_AGENT, "host_agent", "agent:agent", None),
        (CLI_PERSON, "host_person", None, None),
        (
            guest_actor(capabilities_for_role("commenter"), "share:s1"),
            "guest_commenter",
            "share:s1",
            1,
        ),
        (guest_actor(["view", "comment"], "share:s2"), "guest_viewer", "share:s2", 1),
        (System(client_id="pipeline", author="Pipeline"), "system", "Pipeline", None),
    ],
)
def test_document_submit_persists_audit_stamp_for_every_actor_kind(
    minimal_project: Path, actor: Any, kind: str, author: str | None, client_seq: int | None
) -> None:
    svc = DocumentSyncService.open(minimal_project)
    cmd = DocumentCommand(
        type="AddComment",
        payload={"body": f"from {kind}", "author": "x", "timeline_start": 1.0},
        client_id=actor.client_id,
        role=journal_role(actor),
        client_seq=client_seq,
    )
    if isinstance(actor, System):
        reply = _system_comment(minimal_project, actor)
    else:
        reply = svc.submit(
            cmd,
            actor=actor,
            trusted_context=replace(PROGRAMMATIC_COMMAND, share_checked_comment=True),
        )
    seq = int(reply["server_seq"])

    audit = reply["command"]["audit"]
    assert audit["actor_kind"] == kind
    assert audit["actor_author"] == author
    assert audit["outcome"] == "applied"
    assert audit["file_before"] is not None
    assert audit["file_after"] is not None
    assert audit["file_after"] != audit["file_before"]

    persisted_row = svc.store.command_at(seq)
    assert persisted_row is not None
    assert persisted_row["audit"] == audit
    persisted_audit = svc.store.audit_at(seq)
    assert persisted_audit is not None
    assert persisted_audit.to_wire() == audit


def _system_comment(project: Path, actor: System) -> Any:
    svc = DocumentSyncService.open(project)
    svc.submit_system(
        "system comment",
        lambda p: None,
        client_id=actor.client_id,
        author=actor.author,
    )
    rows = svc.store.commands_after(0)
    return {"server_seq": rows[-1]["server_seq"], "command": rows[-1]}


def test_document_submit_unchanged_outcome_preserves_file_revision(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    actor = HOST_AGENT
    svc.submit(
        DocumentCommand(
            type="StageTextMatchCut",
            payload={"query": "warm-transcript-miss"},
            client_id=actor.client_id,
            role="agent",
            client_seq=1,
        ),
        actor=actor,
    )
    cmd = DocumentCommand(
        type="StageTextMatchCut",
        payload={"query": "phrase-that-does-not-exist-anywhere"},
        client_id=actor.client_id,
        role="agent",
        client_seq=2,
    )
    reply = svc.submit(cmd, actor=actor)
    seq = int(reply["server_seq"])
    audit = reply["command"]["audit"]
    assert audit["actor_kind"] == "host_agent"
    assert audit["actor_author"] == "agent:agent"
    assert audit["outcome"] == "unchanged"
    assert audit["file_before"] is not None
    assert audit["file_after"] == audit["file_before"]
    persisted = svc.store.audit_at(seq)
    assert persisted is not None
    assert persisted.to_wire() == audit


def test_idempotent_retry_returns_persisted_audit_stamp(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    cmd = DocumentCommand(
        type="AddComment",
        payload={"body": "retry me", "author": "Alice", "timeline_start": 1.0},
        client_id="tab-retry",
        role="viewer",
        client_seq=1,
    )
    first = svc.submit(cmd, actor=HOST_PERSON)
    retry = svc.submit(cmd, actor=HOST_PERSON)
    assert retry["idempotent"] is True
    assert retry["command"]["audit"] == first["command"]["audit"]


def test_submit_host_document_command_stamps_the_ambient_actor(minimal_project: Path) -> None:
    with acting_as(CLI_PERSON):
        reply = submit_host_document_command(
            minimal_project,
            "AddComment",
            {"body": "from the cli", "author": "Alice", "timeline_start": 0.5},
            client_id="cli:alice",
        )
    row = DocumentSyncService.open(minimal_project).store.command_at(int(reply["server_seq"]))
    assert row is not None
    assert row["client_id"] == "cli:alice"
    assert row["role"] == "cli"
    assert row["audit"]["actor_kind"] == "host_person"
    assert row["audit"]["actor_author"] is None


def test_share_guest_comments_stamp_guest_actor_and_author(
    minimal_project: Path, sample_wav: Path
) -> None:
    share = _share(
        minimal_project,
        sample_wav,
        ["play", "comment", "reply", "action"],
        label="commenter",
    )
    comment = share_add_comment(
        share["token"],
        body="needs trim",
        author="  Dana  ",
        timeline_start=1.0,
    )
    share_add_reply(
        share["token"],
        comment["id"],
        body="agreed",
        author="Eli",
    )
    added_action = submit_host_document_command(
        minimal_project,
        "AddAction",
        {"comment_id": comment["id"], "text": "cut intro"},
    )
    action_id = added_action["command"]["payload"]["result"]["action_item"]["id"]
    share_set_action_done(
        share["token"],
        comment["id"],
        action_id,
        done=True,
        by="Fran",
    )

    svc = DocumentSyncService.open(minimal_project)
    rows = svc.store.commands_after(0)
    by_type = {row["type"]: row for row in rows}
    assert by_type["AddComment"]["audit"]["actor_kind"] == "guest_viewer"
    assert by_type["AddComment"]["audit"]["actor_author"] == "Dana"
    assert by_type["AddReply"]["audit"]["actor_kind"] == "guest_viewer"
    assert by_type["AddReply"]["audit"]["actor_author"] == "Eli"
    assert by_type["SetActionDone"]["audit"]["actor_kind"] == "guest_viewer"
    assert by_type["SetActionDone"]["audit"]["actor_author"] == "Fran"


def test_sanitize_guest_document_event_strips_audit_stamp(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    reply = svc.submit(
        _add_comment_cmd("tab-1", "viewer", client_seq=1),
        actor=HOST_PERSON,
    )
    assert "audit" in reply["command"]
    sanitized = sanitize_guest_document_event(reply)
    assert sanitized["command"] == {"type": "AddComment"}
    assert "audit" not in sanitized["command"]
    assert "host_person" not in str(sanitized)

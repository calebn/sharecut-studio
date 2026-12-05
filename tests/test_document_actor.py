"""Tests for the document-plane Actor value object and call-site wiring (#3115 Item 3)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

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
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import (
    ShareService,
    sanitize_guest_document_event,
    share_add_comment,
    share_add_reply,
    share_set_action_done,
)
from podcast_mcp.services.collaboration.share_capabilities import (
    capabilities_for_role,
    share_author,
)
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import (
    Actor,
    DocumentCommand,
    DocumentSyncService,
    actor_for_host_role,
    actor_from_command,
    submit_guest_comment_command,
    submit_host_document_command,
)
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc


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


def test_actor_constructors_and_immutability() -> None:
    host = Actor.host("tab-1", author="Alice")
    assert host == Actor(kind="host", client_id="tab-1", role="viewer", author="Alice")

    agent = Actor.agent()
    assert agent == Actor(kind="agent", client_id="mcp-agent", role="agent")

    cli = Actor.cli(author="Bob")
    assert cli == Actor(kind="cli", client_id="cli", role="cli", author="Bob")

    guest = Actor.guest("guest:s1", capabilities=["comment", "view", "comment"], author="Guest")
    assert guest == Actor(
        kind="guest",
        client_id="guest:s1",
        role="guest",
        capabilities=("comment", "view"),
        author="Guest",
    )
    assert Actor.guest("guest:s2").capabilities is None

    system = Actor.system()
    assert system == Actor(kind="system", client_id="system", role="agent")

    with pytest.raises(FrozenInstanceError):
        cast(Any, host).client_id = "tab-2"


@pytest.mark.parametrize(
    ("role", "expected_kind"),
    [
        ("viewer", "host"),
        ("agent", "agent"),
        ("cli", "cli"),
        ("guest", "guest"),
    ],
)
def test_actor_helpers_map_roles(role: Any, expected_kind: Any) -> None:
    cmd = _add_comment_cmd("c1", role)
    from_cmd = actor_from_command(cmd, capabilities=["comment", "view"], author="Person")
    assert from_cmd == Actor(
        kind=expected_kind,
        client_id="c1",
        role=role,
        capabilities=("comment", "view"),
        author="Person",
    )

    from_host_role = actor_for_host_role(role, "c2", author="Host")
    assert from_host_role == Actor(
        kind=expected_kind,
        client_id="c2",
        role=role,
        capabilities=None,
        author="Host",
    )


def test_actor_helper_rejects_unknown_role() -> None:
    from podcast_mcp.util.coded_error import CodedValueError

    with pytest.raises(CodedValueError, match="Unknown client role"):
        actor_for_host_role(cast(Any, "admin"), "c1")

    # Legacy test/caller commands with non-ClientRole strings fall back without failing.
    legacy = actor_from_command(_add_comment_cmd("host", "host"))
    assert legacy == Actor(kind="agent", client_id="host", role=cast(Any, "host"))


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
    commenter_actor = Actor.guest(
        "guest:1",
        capabilities=capabilities_for_role("commenter"),
        author="Bob",
    )
    with pytest.raises(PermissionError):
        svc.submit(
            DocumentCommand(
                type="UpdatePendingEdit",
                payload={"id": "e1", "start": 0.4, "end": 1.0},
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
            payload={"id": created_id, "start": 1.25, "end": 1.5},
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
    viewer_actor = Actor.guest("guest:v", capabilities=capabilities_for_role("viewer"))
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

    editor_actor = Actor.guest("guest:e", capabilities=capabilities_for_role("editor"))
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
        (Actor.host("tab-1"), _add_comment_cmd("tab-1", "viewer", client_seq=1)),
        (Actor.agent("mcp:host"), _add_comment_cmd("mcp:host", "agent", client_seq=None)),
        (Actor.cli("cli:host"), _add_comment_cmd("cli:host", "cli", client_seq=None)),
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


def test_call_sites_pass_expected_actor(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Actor | None] = []
    original_submit = DocumentSyncService.submit

    def spy_submit(
        self: DocumentSyncService, command: DocumentCommand, **kwargs: Any
    ) -> dict[str, Any]:
        seen.append(kwargs.get("actor"))
        return original_submit(self, command, **kwargs)

    monkeypatch.setattr(DocumentSyncService, "submit", spy_submit)

    # 1. submit_host_document_command (agent, viewer, cli, explicit override)
    submit_host_document_command(
        minimal_project,
        "AddComment",
        {"body": "a", "author": "agent", "timeline_start": 1.0},
    )
    submit_host_document_command(
        minimal_project,
        "AddComment",
        {"body": "v", "author": "viewer", "timeline_start": 1.0},
        client_id="tab-9",
        role="viewer",
    )
    submit_host_document_command(
        minimal_project,
        "AddComment",
        {"body": "c", "author": "cli", "timeline_start": 1.0},
        client_id="cli:host",
        role="cli",
    )
    system_actor = Actor.system("sys-worker")
    submit_host_document_command(
        minimal_project,
        "AddComment",
        {"body": "s", "author": "sys", "timeline_start": 1.0},
        actor=system_actor,
    )

    # 2. submit_guest_comment_command
    submit_guest_comment_command(
        ProjectWorkspace.open(minimal_project),
        "share-42",
        "AddComment",
        {"body": "g", "author": "Guest", "timeline_start": 1.0},
    )

    # 3. post_document_command (HTTP host route)
    with TestClient(create_app()) as client:
        r_host = client.post(
            f"/api/document/command?path={quote(str(minimal_project))}",
            json={
                "type": "AddComment",
                "payload": {"body": "http-v", "author": "v", "timeline_start": 1.0},
                "client_id": "daw-tab",
                "role": "viewer",
                "client_seq": 1,
            },
        )
        assert r_host.status_code == 200, r_host.text

        # 4. post_daw_document_command (HTTP guest review route)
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

    # 5. guest_submit_document_command (remote MCP)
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
                    "payload": {
                        "track_id": "host",
                        "start": 0.5,
                        "end": 0.7,
                        "reason": "r2",
                    },
                    "client_id": "guest-mcp",
                },
            },
        },
    )
    assert "error" not in rpc, rpc

    expected_caps = tuple(sorted(set(capabilities_for_role("editor", with_mcp=True))))
    guest_author = share_author(share)
    assert seen == [
        Actor.agent("mcp-agent"),
        Actor.host("tab-9"),
        Actor.cli("cli:host"),
        system_actor,
        Actor.guest("guest:share-42"),
        Actor.host("daw-tab"),
        Actor.guest("guest-browser", capabilities=expected_caps, author=guest_author),
        Actor.guest("guest-mcp", capabilities=expected_caps, author=guest_author),
    ]


@pytest.mark.parametrize(
    ("actor", "client_seq"),
    [
        (Actor.host("tab-audit", author="Host User"), 1),
        (Actor.agent("mcp-audit", author="Agent Bot"), None),
        (Actor.cli("cli-audit", author="CLI User"), None),
        (Actor.guest("guest:audit", author="Guest User"), 1),
        (Actor.system("pipeline", author="Pipeline"), None),
    ],
)
def test_document_submit_persists_audit_stamp_for_every_actor_kind(
    minimal_project: Path, actor: Actor, client_seq: int | None
) -> None:
    svc = DocumentSyncService.open(minimal_project)
    cmd = DocumentCommand(
        type="AddComment",
        payload={
            "body": f"from {actor.kind}",
            "author": actor.author or "x",
            "timeline_start": 1.0,
        },
        client_id=actor.client_id,
        role=actor.role,
        client_seq=client_seq,
    )
    reply = svc.submit(cmd, actor=actor)
    seq = int(reply["server_seq"])

    audit = reply["command"]["audit"]
    assert audit["actor_kind"] == actor.kind
    assert audit["actor_author"] == actor.author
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


def test_document_submit_unchanged_outcome_preserves_file_revision(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    actor = Actor.agent("mcp-unchanged", author="Agent")
    # Warm combined_transcript once so the second non-matching query returns unchanged=True.
    svc.submit(
        DocumentCommand(
            type="StageTextMatchCut",
            payload={"query": "warm-transcript-miss"},
            client_id=actor.client_id,
            role=actor.role,
            client_seq=1,
        ),
        actor=actor,
    )
    cmd = DocumentCommand(
        type="StageTextMatchCut",
        payload={"query": "phrase-that-does-not-exist-anywhere"},
        client_id=actor.client_id,
        role=actor.role,
        client_seq=2,
    )
    reply = svc.submit(cmd, actor=actor)
    seq = int(reply["server_seq"])
    audit = reply["command"]["audit"]
    assert audit["actor_kind"] == "agent"
    assert audit["actor_author"] == "Agent"
    assert audit["outcome"] == "unchanged"
    assert audit["file_before"] is not None
    assert audit["file_after"] == audit["file_before"]
    persisted = svc.store.audit_at(seq)
    assert persisted is not None
    assert persisted.to_wire() == audit


def test_idempotent_retry_returns_persisted_audit_stamp(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    actor = Actor.host("tab-retry", author="Alice")
    cmd = DocumentCommand(
        type="AddComment",
        payload={"body": "retry me", "author": "Alice", "timeline_start": 1.0},
        client_id="tab-retry",
        role="viewer",
        client_seq=1,
    )
    first = svc.submit(cmd, actor=actor)
    retry = svc.submit(cmd, actor=actor)
    assert retry["idempotent"] is True
    assert retry["command"]["audit"] == first["command"]["audit"]


def test_submit_host_document_command_aligns_explicit_actor_identity(
    minimal_project: Path,
) -> None:
    actor = Actor.system("pipeline", author="AutoPipeline")
    reply = submit_host_document_command(
        minimal_project,
        "AddComment",
        {"body": "from pipeline", "author": "AutoPipeline", "timeline_start": 0.5},
        actor=actor,
    )
    seq = int(reply["server_seq"])
    svc = DocumentSyncService.open(minimal_project)
    row = svc.store.command_at(seq)
    assert row is not None
    assert row["client_id"] == "pipeline"
    assert row["role"] == "agent"
    assert row["audit"]["actor_kind"] == "system"
    assert row["audit"]["actor_author"] == "AutoPipeline"
    assert row["audit"]["outcome"] == "applied"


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
    assert by_type["AddComment"]["audit"]["actor_kind"] == "guest"
    assert by_type["AddComment"]["audit"]["actor_author"] == "Dana"
    assert by_type["AddReply"]["audit"]["actor_kind"] == "guest"
    assert by_type["AddReply"]["audit"]["actor_author"] == "Eli"
    assert by_type["SetActionDone"]["audit"]["actor_kind"] == "guest"
    assert by_type["SetActionDone"]["audit"]["actor_author"] == "Fran"


def test_sanitize_guest_document_event_strips_audit_stamp(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    reply = svc.submit(
        _add_comment_cmd("tab-1", "viewer", client_seq=1),
        actor=Actor.host("tab-1", author="SecretHost"),
    )
    assert "audit" in reply["command"]
    sanitized = sanitize_guest_document_event(reply)
    assert sanitized["command"] == {"type": "AddComment"}
    assert "audit" not in sanitized["command"]
    assert "SecretHost" not in str(sanitized)

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT
from hold_support import hold
from podcast_mcp.models import Clip, MediaAsset, ReviewMixVersion, Track, load_project, save_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    ShareService,
    guest_edit_impact_view,
    share_add_comment,
    share_audition_context_info,
    share_pending_preview_info,
)
from podcast_mcp.services.document_sync import DocumentSyncService, submit_host_command_result
from podcast_mcp.util.coded_error import CodedError

pytestmark = pytest.mark.agent_review_required


@pytest.fixture
def token(minimal_project: Path, sample_wav: Path) -> str:
    ws = ProjectWorkspace.open(minimal_project)
    version = ReviewMixVersion(
        id="ver-1",
        label="Mix 1",
        created_at="2026-12-05T00:00:00Z",
        audio_relpath="artifacts/review/ver-1/mix.wav",
    )
    (ws.path.parent / version.audio_relpath).parent.mkdir(parents=True, exist_ok=True)
    (ws.path.parent / version.audio_relpath).write_bytes(sample_wav.read_bytes())
    ws.project.review.versions.append(version)
    ws.project.tracks = [Track(id="host", label="host", media=MediaAsset(path="raw/host.wav"))]
    ws.project.clips = [
        Clip(id="c1", track_id="host", source_start=0, source_end=10, timeline_start=0)
    ]
    save_project(ws.project, minimal_project)
    link = ShareService(ws).create(
        review_version_id="ver-1", capabilities=["view", "play"], follow_latest=True
    )
    return str(link["token"])


def _code(token: str, edit_id: str) -> str:
    with pytest.raises(CodedError) as raised:
        share_pending_preview_info(token, edit_id=edit_id)
    return str(raised.value.code)


def test_a_guest_cannot_preview_an_agent_item_and_cannot_tell_it_exists(
    minimal_project: Path, token: str
) -> None:
    with acting_as(HOST_AGENT):
        submit_host_command_result(
            str(minimal_project),
            "SuggestPendingEdit",
            {"track_id": "host", "start": 1.0, "end": 2.0},
        )
    (agent_item,) = load_project(minimal_project).edit_decisions
    assert agent_item.author == "agent:agent"
    assert _code(token, agent_item.id) == _code(token, "no-such-edit") == "edit_not_found"


def test_a_guest_can_still_preview_a_host_item(minimal_project: Path, token: str) -> None:
    submit_host_command_result(
        str(minimal_project), "SuggestPendingEdit", {"track_id": "host", "start": 1.0, "end": 2.0}
    )
    (item,) = load_project(minimal_project).edit_decisions
    assert _code(token, item.id) != "edit_not_found"


def test_a_guest_edit_impact_view_omits_agent_items(minimal_project: Path, token: str) -> None:
    with acting_as(HOST_AGENT):
        submit_host_command_result(
            str(minimal_project),
            "SuggestPendingEdit",
            {"track_id": "host", "start": 1.0, "end": 2.0, "reason": "agent secret reason"},
        )
    (agent_item,) = load_project(minimal_project).edit_decisions
    ws = ProjectWorkspace.open(minimal_project)
    for markdown in (False, True):
        view = guest_edit_impact_view(ws, markdown=markdown)
        assert agent_item.id not in str(view)
        assert "agent secret reason" not in str(view)
    assert guest_edit_impact_view(ws, markdown=False)["pending_review_count"] == 0


def _hold_one(minimal_project: Path) -> str:
    svc = DocumentSyncService.open(minimal_project)
    held_id = hold(svc, "SetEnvelope", "held-ctx", track_id="host")
    return str(held_id)


def test_a_guest_hear_context_omits_held_commands_and_agent_cuts(
    minimal_project: Path, token: str
) -> None:
    with acting_as(HOST_AGENT):
        submit_host_command_result(
            str(minimal_project),
            "SuggestPendingEdit",
            {"track_id": "host", "start": 1.0, "end": 2.0, "reason": "agent secret reason"},
        )
    submit_host_command_result(
        str(minimal_project),
        "SuggestPendingEdit",
        {"track_id": "host", "start": 3.0, "end": 4.0, "reason": "host reason"},
    )
    held_id = _hold_one(minimal_project)
    items = load_project(minimal_project).edit_decisions
    agent_ids = {e.id for e in items if e.author == "agent:agent"} | {held_id}
    (host_item,) = [e for e in items if e.id not in agent_ids]
    info = share_audition_context_info(token, start=0.0, end=6.0, visual=False)
    shown = str(info)
    for hidden in agent_ids:
        assert hidden not in shown
    assert "agent secret reason" not in shown
    assert host_item.id in {row["id"] for row in info["edits"]["pending"]}


def _link_comment(minimal_project: Path, edit_id: str, body: str) -> None:
    submit_host_command_result(
        str(minimal_project),
        "AddComment",
        {"body": body, "author": "host", "edit_decision_id": edit_id, "timeline_start": 1.0},
    )


def test_a_guest_never_sees_the_edit_a_comment_names_when_the_edit_is_hidden(
    minimal_project: Path, token: str
) -> None:
    from podcast_mcp.services.collaboration import (
        sanitize_guest_document_event,
        share_daw_project_view,
        share_project_view,
    )

    with acting_as(HOST_AGENT):
        submit_host_command_result(
            str(minimal_project),
            "SuggestPendingEdit",
            {"track_id": "host", "start": 1.0, "end": 2.0},
        )
    submit_host_command_result(
        str(minimal_project), "SuggestPendingEdit", {"track_id": "host", "start": 3.0, "end": 4.0}
    )
    held_id = _hold_one(minimal_project)
    items = load_project(minimal_project).edit_decisions
    hidden_ids = {e.id for e in items if e.author == "agent:agent"} | {held_id}
    (host_item,) = [e for e in items if e.id not in hidden_ids]
    for hidden_id in hidden_ids - {held_id}:
        _link_comment(minimal_project, hidden_id, "about the agent cut")
    _link_comment(minimal_project, host_item.id, "about the host cut")

    views = [
        share_project_view(token),
        share_daw_project_view(token, phase="full"),
        sanitize_guest_document_event(
            DocumentSyncService.open(minimal_project).guest_document_state(projection="full")
        ),
        share_audition_context_info(token, start=0.0, end=6.0, visual=False),
    ]
    for view in views:
        shown = str(view)
        for hidden_id in hidden_ids:
            assert hidden_id not in shown
        assert host_item.id in shown


def _guest_comment_submits(minimal_project: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    from actors import guest_actor
    from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
    from podcast_mcp.services.document_sync.commands import DocumentCommand

    editor = guest_actor(capabilities_for_role("editor"), "share:abc")
    svc = DocumentSyncService.open(minimal_project)
    command = DocumentCommand(
        type="SuggestPendingEdit",
        payload={"track_id": "host", "start": 5.0, "end": 6.0},
        client_id="guest-1",
        role="guest",
        client_seq=1,
    )
    first = svc.submit(command, actor=editor, audience="guest", include_snapshot=True)
    second = svc.submit(command, actor=editor, audience="guest", include_snapshot=True)
    return dict(first), dict(second)


def test_a_guest_retry_reply_never_names_a_hidden_agent_edit(
    minimal_project: Path, token: str
) -> None:
    with acting_as(HOST_AGENT):
        submit_host_command_result(
            str(minimal_project),
            "SuggestPendingEdit",
            {"track_id": "host", "start": 1.0, "end": 2.0},
        )
    (hidden,) = [e.id for e in load_project(minimal_project).edit_decisions]
    _link_comment(minimal_project, hidden, "about the agent cut")
    first, second = _guest_comment_submits(minimal_project)
    assert not first.get("idempotent")
    assert second["idempotent"] is True
    assert "about the agent cut" in str(second)
    assert hidden not in str(first)
    assert hidden not in str(second)


def test_a_guest_comment_on_a_hidden_edit_gets_the_missing_edit_error(
    minimal_project: Path, token: str
) -> None:
    with acting_as(HOST_AGENT):
        submit_host_command_result(
            str(minimal_project),
            "SuggestPendingEdit",
            {"track_id": "host", "start": 1.0, "end": 2.0},
        )
    (hidden,) = [e.id for e in load_project(minimal_project).edit_decisions]
    link = ShareService(ProjectWorkspace.open(minimal_project)).create(
        review_version_id="ver-1", capabilities=["view", "comment"], follow_latest=True
    )
    codes = []
    for edit_id in (hidden, "no-such-edit"):
        with pytest.raises(CodedError) as raised:
            share_add_comment(
                str(link["token"]),
                body="x",
                author="g",
                timeline_start=1.0,
                edit_decision_id=edit_id,
            )
        codes.append(str(raised.value.code))
    assert codes == ["edit_not_found", "edit_not_found"]
    assert load_project(minimal_project).comments == []

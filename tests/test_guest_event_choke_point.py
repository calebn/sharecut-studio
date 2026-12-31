from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT
from hold_support import hold
from podcast_mcp.models import Clip, MediaAsset, Track, load_project, save_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.collaboration import frozen_guest_event, sanitize_guest_document_event
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    notify_document_changed,
    submit_host_command_result,
)
from podcast_mcp.services.session_sync.hub import get_hub
from sync_helpers import flush_hub_delivery

pytestmark = pytest.mark.agent_review_required


@pytest.fixture
def hidden_ids(minimal_project: Path) -> set[str]:
    project = load_project(minimal_project)
    project.tracks = [Track(id="host", label="host", media=MediaAsset(path="raw/host.wav"))]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0, source_end=10, timeline_start=0)
    ]
    save_project(project, minimal_project)
    with acting_as(HOST_AGENT):
        submit_host_command_result(
            str(minimal_project),
            "SuggestPendingEdit",
            {"track_id": "host", "start": 1.0, "end": 2.0},
        )
    held_id = hold(
        DocumentSyncService.open(minimal_project), "SetEnvelope", "held-choke", track_id="host"
    )
    ids = {e.id for e in load_project(minimal_project).edit_decisions}
    assert held_id in ids and len(ids) == 2
    for edit_id in ids:
        submit_host_command_result(
            str(minimal_project),
            "AddComment",
            {"body": "note", "author": "host", "edit_decision_id": edit_id, "timeline_start": 1.0},
        )
    return ids


def _guest_events(
    minimal_project: Path, publish: Callable[[DocumentSyncService], Any]
) -> list[dict[str, Any]]:
    svc = DocumentSyncService.open(minimal_project)
    loop = asyncio.new_event_loop()
    hub = get_hub()
    queue = hub.subscribe(svc._project_key, loop, audience="guest")
    try:
        publish(svc)
        flush_hub_delivery(loop)
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        return events
    finally:
        hub.unsubscribe(svc._project_key, queue)
        loop.close()


def _assert_clean(events: list[dict[str, Any]], hidden_ids: set[str]) -> None:
    assert events
    for event in events:
        for form in (event, frozen_guest_event(event)):
            shown = json.dumps(sanitize_guest_document_event(form, viewer="share:x"), default=str)
            for edit_id in hidden_ids:
                assert edit_id not in shown


def test_publish_document_changed_never_names_a_hidden_edit(
    minimal_project: Path, hidden_ids: set[str]
) -> None:
    events = _guest_events(minimal_project, lambda svc: svc.publish_document_changed())
    _assert_clean(events, hidden_ids)


def test_notify_document_changed_never_names_a_hidden_edit(
    minimal_project: Path, hidden_ids: set[str]
) -> None:
    events = _guest_events(minimal_project, lambda _svc: notify_document_changed(minimal_project))
    _assert_clean(events, hidden_ids)


def test_publish_cross_process_head_never_names_a_hidden_edit(
    minimal_project: Path, hidden_ids: set[str]
) -> None:
    def publish(svc: DocumentSyncService) -> None:
        svc.publish_document_changed()
        get_hub()._applied_seqs.clear()
        assert svc.publish_cross_process_head() is not None

    events = _guest_events(minimal_project, publish)
    _assert_clean(events, hidden_ids)


def test_a_guest_submit_event_never_names_a_hidden_edit(
    minimal_project: Path, hidden_ids: set[str]
) -> None:
    from actors import guest_actor
    from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
    from podcast_mcp.services.document_sync.commands import DocumentCommand

    editor = guest_actor(capabilities_for_role("editor"), "share:abc")
    command = DocumentCommand(
        type="SuggestPendingEdit",
        payload={"track_id": "host", "start": 5.0, "end": 6.0},
        client_id="guest-1",
        role="guest",
        client_seq=1,
    )
    events = _guest_events(
        minimal_project,
        lambda svc: svc.submit(command, actor=editor, audience="guest", include_snapshot=True),
    )
    _assert_clean(events, hidden_ids)

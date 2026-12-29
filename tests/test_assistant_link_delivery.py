"""The sharing deliveries mark an assistant's links and hand it none a person made (#3125)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.test_keyed_record_invite_delivery import _fake_keys, _ok_probe, two_track_project
from tests.test_record_recovery import _setup_stopped_session

from actors import HOST_AGENT
from podcast_mcp.mcp.actor_boundary import AGENT_HEADER
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    RecordInviteDeliveryRequest,
    ReviewShareDeliveryRequest,
    ShareService,
    capabilities_for_role,
    deliver_record_invite,
    deliver_review_share,
    share_qr_for_host,
)
from podcast_mcp.services.collaboration.assistant_link import LINK_HIDDEN
from podcast_mcp.util.coded_error import CodedPermissionError

__all__ = ["two_track_project"]

ORIGIN = "https://share.invalid"
AGENT = {AGENT_HEADER: "claude-code"}


def _invite(ws: ProjectWorkspace, **fields: Any) -> Any:
    keys = _fake_keys()
    return deliver_record_invite(
        ws,
        RecordInviteDeliveryRequest(public_base_url=ORIGIN, **fields),
        probe_fn=_ok_probe,
        key_resolver=lambda _ws, _sid: keys,
    )


def _mark(ws: ProjectWorkspace, token: str) -> object:
    [row] = [r for r in ShareService(ws).list() if r.get("token") == token]
    return row.get("minted_by")


def test_an_assistant_delivers_its_own_review_link(two_track_project: Path) -> None:
    ws = ProjectWorkspace.open(two_track_project)
    request = ReviewShareDeliveryRequest(public_base_url=ORIGIN, probe=False)
    with acting_as(HOST_AGENT):
        made = deliver_review_share(ws, request)

    assert _mark(ws, made["share"]["token"])


def test_an_assistant_is_delivered_no_persons_review_link(two_track_project: Path) -> None:
    ws = ProjectWorkspace.open(two_track_project)
    person = ShareService(ws).create(
        review_version_id="v1", capabilities=capabilities_for_role("editor")
    )["token"]
    request = ReviewShareDeliveryRequest(public_base_url=ORIGIN, existing_token=person, probe=False)

    with acting_as(HOST_AGENT):
        for hand_out in (
            lambda: deliver_review_share(ws, request),
            lambda: share_qr_for_host(ws, person, public_base_url=ORIGIN, probe=False),
        ):
            with pytest.raises(CodedPermissionError, match=LINK_HIDDEN):
                hand_out()

    assert deliver_review_share(ws, request)["url"] == f"{ORIGIN}/r/{person}"
    assert share_qr_for_host(ws, person, public_base_url=ORIGIN, probe=False)["token"] == person


def test_an_assistants_record_invite_joins_the_persons_room_on_its_own_link(
    two_track_project: Path,
) -> None:
    ws = ProjectWorkspace.open(two_track_project)
    room = ShareService(ws).create_record_room(public_base_url=ORIGIN)
    person = room["guest"]["token"]

    with acting_as(HOST_AGENT):
        first = _invite(ws)
        again = _invite(ws)

    assert first["session_id"] == again["session_id"] == room["session_id"]
    assert first["reused_existing_room"] is True
    assert first["share"]["token"] == again["share"]["token"]
    assert person not in json.dumps([first, again])
    assert _mark(ws, first["share"]["token"])
    assert _mark(ws, person) is None
    assert _invite(ws)["share"]["token"] == person


def test_an_assistant_reads_and_mints_no_persons_recovery_or_room_link(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, room, _svc, guest, client = _setup_stopped_session(minimal_project, sample_wav, monkeypatch)
    sid = room["session_id"]
    path = str(ws.path)
    body = {"path": path, "participant_id": guest}
    url = f"/api/record/sessions/{sid}/recovery-link"
    person = client.post(url, json=body).json()["recovery_link"]["token"]
    persons = [person, room["guest"]["token"], room["producer"]["token"]]

    listed = client.get("/api/record/sessions", headers=AGENT, params={"path": path})
    minted = client.post(url, headers=AGENT, json=body)

    assert listed.status_code == minted.status_code == 200, minted.text
    assert [t for t in persons if t in listed.text + minted.text] == []
    assert _mark(ws, minted.json()["recovery_link"]["token"])

    rooms = f"/api/shares/rooms/{sid}"
    ended = client.post(f"{rooms}/revoke", headers=AGENT, json={"path": path, "restorable": True})
    retried = client.post(f"{rooms}/revoke", headers=AGENT, json={"path": path, "restorable": True})
    restored = client.post(f"{rooms}/restore", headers=AGENT, json={"path": path})

    for response in (ended, retried, restored):
        assert response.status_code == 200, response.text
        assert [t for t in persons if t in response.text] == []
    assert set(persons) <= {row.get("token") for row in ShareService(ws).list()}

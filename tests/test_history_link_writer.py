"""The host's History says which person or assistant made a step through a share link."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import pytest

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.gui.routes.review_share_ws import _guest_client_id
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.session_sync import SessionSyncService, SyncCommand


@pytest.fixture
def world(tmp_path, tmp_workspace) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "maya": capabilities_for_role("editor", with_mcp=True),
            "ben": capabilities_for_role("editor"),
        },
    )


def join(world: AlignedShareWorld, link: str, name: str, client_id: str) -> None:
    seat = _guest_client_id(str(lookup_share(world.tokens[link])["id"]), client_id)
    SessionSyncService(load_project(world.path)).submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={"label": name, "playhead_sec": None, "meta": {"display_name": name}},
            client_id=seat,
            role="viewer",
            client_seq=1,
        )
    )


def chapter(time: float) -> dict[str, Any]:
    return {"time": time, "title": f"At {time:g}"}


def writers(world: AlignedShareWorld) -> list[tuple[str | None, str | None]]:
    """``(agent, guest)`` of each chapter step, oldest first, as the host's page reads it."""
    response = world.client.get(
        f"/api/document/state?projection=full&path={quote(str(world.path))}"
    )
    groups = response.json()["history"]["groups"]
    return [(g["agent"], g["guest"]) for g in groups if "hapter" in g["label"]]


def add_chapter(world: AlignedShareWorld, link: str, time: float, command_id: str) -> None:
    response = world.guest(link, "AddChapter", chapter(time), command_id)
    assert response.status_code == 200, response.text


def test_each_step_names_the_person_who_made_it(world):
    join(world, "maya", "Maya", "client-of-m1")
    join(world, "ben", "Ben", "client-of-b1")
    add_chapter(world, "maya", 1, "m1")
    add_chapter(world, "ben", 5, "b1")
    assert world.host("AddChapter", chapter(9)).status_code == 200

    assert writers(world) == [(None, "Maya"), (None, "Ben"), (None, None)]


def test_a_name_stays_after_the_link_is_off(world):
    join(world, "maya", "Maya", "client-of-m1")
    add_chapter(world, "maya", 1, "m1")
    ShareService(ProjectWorkspace.open(world.path)).revoke(world.tokens["maya"])

    assert writers(world) == [(None, "Maya")]


def test_an_assistant_on_a_link_is_named_as_one(world):
    assert "error" not in world.mcp("maya", "AddChapter", chapter(1))
    assert writers(world) == [("agent", "a guest")]

    join(world, "maya", "Maya", "client-of-m1")
    add_chapter(world, "maya", 5, "m1")
    assert writers(world) == [("agent", "Maya"), (None, "Maya")]


def test_a_person_without_a_name_is_a_guest_whoever_else_used_the_link(world):
    add_chapter(world, "maya", 1, "m0")
    for client, name, time in (("m1", "Maya", 5), ("m2", "Guest", 9)):
        join(world, "maya", name, f"client-of-{client}")
        add_chapter(world, "maya", time, client)
    assert writers(world) == [(None, "a guest"), (None, "Maya"), (None, "a guest")]


def test_an_assistant_is_nobodys_when_two_people_share_the_link(world):
    for client, name, time in (("m1", "Maya", 1), ("m2", "Ola", 5)):
        join(world, "maya", name, f"client-of-{client}")
        add_chapter(world, "maya", time, client)
    assert "error" not in world.mcp("maya", "AddChapter", chapter(9))
    assert writers(world) == [(None, "Maya"), (None, "Ola"), ("agent", "a guest")]


def test_a_guest_reads_no_names_from_history(world):
    join(world, "maya", "Maya", "client-of-m1")
    add_chapter(world, "maya", 1, "m1")

    for route in ("project", "document/state?projection=full"):
        response = world.client.get(f"/api/review/{world.tokens['ben']}/daw/{route}")
        assert response.status_code == 200
        assert response.json()["history"]["groups"] == []
        assert "Maya" not in response.text

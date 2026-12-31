"""A late edit to a listing value or a track's name never replaces a newer one in silence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.util.coded_error import guest_message_for_code

INTRO = "item.intro"


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    return build_aligned_share_world(tmp_path, {"editor": capabilities_for_role("editor")})


def _intro(world: AlignedShareWorld) -> object:
    pin = load_project(world.path).feed.pins.get(INTRO)
    return pin and pin.value


def _set(value: str, seen: str | None) -> dict[str, Any]:
    return {"key": INTRO, "value": value, "expected": {"value": seen}}


def _assert_refused(reply: Any, code: str) -> None:
    assert (reply.status_code, reply.headers["x-sharecut-error-code"]) == (409, code), reply.text
    assert guest_message_for_code(code) in reply.text


def _host_edit(world: AlignedShareWorld, edit: dict[str, Any], seen: str | None) -> Any:
    body = {"path": str(world.path), "edit": edit, "expected": {"value": seen}}
    return world.client.post("/api/feed/edit", json=body)


def test_a_late_listing_edit_is_refused_and_the_newer_text_stays(world: AlignedShareWorld) -> None:
    assert world.host("SetFeedField", {"key": INTRO, "value": "Final"}).status_code == 200
    head = load_project(world.path).history.head_id()

    _assert_refused(
        world.guest("editor", "SetFeedField", _set("Older", None)), "feed_field_changed"
    )
    _assert_refused(
        world.guest("editor", "ClearFeedField", {"key": INTRO, "expected": {"value": "Draft"}}),
        "feed_field_changed",
    )
    _assert_refused(
        _host_edit(world, {"op": "set", "key": INTRO, "value": "Other tab"}, "Draft"),
        "feed_field_changed",
    )
    assert _intro(world) == "Final"
    assert load_project(world.path).history.head_id() == head


def test_edits_in_a_row_and_edits_without_a_baseline_go_through(world: AlignedShareWorld) -> None:
    for value, seen in (("One", None), ("Two ", "One"), ("Three", "Two ")):
        assert world.guest("editor", "SetFeedField", _set(value, seen)).status_code == 200
    assert _intro(world) == "Three"
    assert world.guest("editor", "SetFeedField", _set("Three", "gone")).status_code == 200
    assert _host_edit(world, {"op": "unset", "key": INTRO}, "Three").status_code == 200
    assert _intro(world) is None
    assert world.guest("editor", "SetFeedField", {"key": INTRO, "value": "x"}).status_code == 200


def test_a_value_shown_otherwise_than_stored_is_no_conflict(world: AlignedShareWorld) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import FeedService

    key = "item.enclosure.url"
    first = {"key": key, "value": "https://media.example.com/{file}"}
    assert world.host("SetFeedField", first).status_code == 200
    fact = FeedService(ProjectWorkspace.open(world.path)).read().wire()["item"][key]
    shown = fact["value"] if fact["source"]["kind"] == "pinned" else None
    again = {"key": key, "value": "https://b.example.com/a.mp3", "expected": {"value": shown}}
    assert world.host("SetFeedField", again).status_code == 200


def test_the_text_that_was_seen_is_kept_only_as_a_digest(world: AlignedShareWorld) -> None:
    seen = "A long first draft of the notes"
    assert world.guest("editor", "SetFeedField", _set(seen, None)).status_code == 200
    payload = _set("Shorter", seen)
    assert world.guest("editor", "SetFeedField", payload, "cmd_again").status_code == 200
    assert world.guest("editor", "SetFeedField", payload, "cmd_again").status_code == 200
    saved = load_project(world.path).document_sync.last_command
    assert saved is not None and seen not in json.dumps(saved.payload)


def test_a_late_track_name_is_refused(world: AlignedShareWorld) -> None:
    track = load_project(world.path).tracks[0]
    seen = {"label": track.label, "speaker": track.speaker or ""}
    names = {"track_id": track.id, "label": "Ana", "speaker": "Dr Ana"}
    assert world.host("SetTrackMeta", {**names, "expected": seen}).status_code == 200

    late = {"track_id": track.id, "label": "Anna", "expected": seen}
    _assert_refused(world.guest("editor", "SetTrackMeta", late), "track_names_changed")
    _assert_refused(world.host("SetTrackMeta", late), "track_names_changed")
    assert load_project(world.path).tracks[0].label == "Ana"
    # A name that is already there, one that isn't being set, and a client that sends no baseline.
    for fine in (
        {"label": "Ana", "expected": seen},
        {"role": "music", "expected": seen},
        {"label": "Anna"},
    ):
        reply = world.guest("editor", "SetTrackMeta", {"track_id": track.id, **fine})
        assert reply.status_code == 200, reply.text


@pytest.mark.parametrize("label", ["Zoom  call", "Recording 9.41\u202fAM"])
def test_a_track_with_odd_spaces_in_its_name_can_be_renamed(
    world: AlignedShareWorld, label: str
) -> None:
    project = load_project(world.path)
    project.tracks[0].label = label
    save_project(project)
    rename = {"track_id": project.tracks[0].id, "label": "Ana", "expected": {"label": label}}
    assert world.host("SetTrackMeta", rename).status_code == 200
    assert load_project(world.path).tracks[0].label == "Ana"

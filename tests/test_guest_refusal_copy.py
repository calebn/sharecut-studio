"""What a guest reads when someone else changed the thing a moment before: a step they can take."""

from __future__ import annotations

import pytest

from aligned_share_world import MOODY, build_aligned_share_world
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE


@pytest.fixture
def world(tmp_path, tmp_workspace):
    return build_aligned_share_world(
        tmp_path,
        {
            "lc": capabilities_for_role("commenter"),
            "lc2": capabilities_for_role("commenter"),
            "e": capabilities_for_role("editor"),
        },
        unpinned=("lc", "lc2", "e"),
    )


def ok(r):
    assert r.status_code == 200, r.text
    return r


def says(r, code):
    assert r.headers["x-sharecut-error-code"] == code, r.text
    assert GENERIC_GUEST_MESSAGE not in r.text


@pytest.mark.parametrize("link", ["e", "lc"])
@pytest.mark.parametrize("action", ["cut", "mute"])
def test_selection_the_host_just_edited(world, link, action):
    picked = world.target(MOODY)
    ok(
        world.host(
            "EditSelectedRange", {"action": "cut", "mode": "ripple", "targets": [world.target(5)]}
        )
    )
    says(
        world.guest(link, "EditSelectedRange", {"action": action, "targets": [picked]}),
        "range_changed",
    )


def test_chapter_the_host_just_renamed(world):
    ok(world.host("AddChapter", {"time": 20, "title": "A"}))
    ok(world.host("UpdateChapter", {"old_time": 20, "old_title": "A", "time": 20, "title": "B"}))
    says(
        world.guest(
            "e", "UpdateChapter", {"old_time": 20, "old_title": "A", "time": 21, "title": "A"}
        ),
        "chapter_not_found",
    )


def _comment(world, link, **k):
    return world.client.post(
        f"/api/review/{world.tokens[link]}/comments",
        json={"author": "Sam", "body": "Why?", "timeline_start": 5.0, **k},
    )


def test_reply_to_a_comment_the_host_deleted(world):
    cid = ok(_comment(world, "lc")).json()["comment"]["id"]
    ok(world.host("DeleteComment", {"comment_id": cid}))
    says(
        world.client.post(
            f"/api/review/{world.tokens['lc']}/comments/{cid}/replies",
            json={"author": "Sam", "body": "r"},
        ),
        "comment_not_found",
    )


def test_second_person_asks_about_one_suggestion(world):
    ok(world.guest("lc", "EditSelectedRange", {"action": "cut", "targets": [world.target(MOODY)]}))
    e = load_project(world.path).edit_decisions[-1]
    ok(_comment(world, "lc", edit_decision_id=e.id))
    says(_comment(world, "lc2", edit_decision_id=e.id), "comment_thread_exists")


def test_blank_episode_name(world):
    says(world.guest("e", "RenameProject", {"name": " "}), "invalid_project_name")

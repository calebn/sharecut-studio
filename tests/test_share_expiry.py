"""When a link ends: one moment, decided where the link is made."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from expired_links import let_expire
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.review import create_record_room_tool
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.delegated_sharing import grant_delegated_sharing_approval
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_expiry import kept_expires_at, resolve_expires_at
from podcast_mcp.services.collaboration.share_registry import get_share_registry, share_is_usable
from podcast_mcp.util.coded_error import CodedValueError
from record_links import make_project

NOW = datetime(2030, 6, 1, 12, tzinfo=UTC)


@pytest.fixture
def denver(monkeypatch):
    monkeypatch.setenv("TZ", "America/Denver")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("typed", "moment"),
    [
        ("2030-12-31T18:00:00Z", "2030-12-31T18:00:00Z"),
        ("2030-12-31T18:00:00+02:00", "2030-12-31T16:00:00Z"),
        ("2030-12-31T18:00", "2031-01-01T01:00:00Z"),
        ("2030-07-04T18:00:00", "2030-07-05T00:00:00Z"),
        # Through the day, also on the day it is typed and on the day the clocks change.
        ("2030-12-31", "2031-01-01T07:00:00Z"),
        ("2030-06-01", "2030-06-02T06:00:00Z"),
        ("2030-11-03", "2030-11-04T07:00:00Z"),
        ("9999-12-31", "9999-12-31T00:00:00Z"),
        (None, None),
    ],
)
def test_what_was_typed_is_one_moment(denver, typed, moment):
    resolved = resolve_expires_at(typed, now=NOW)
    assert resolved == moment
    assert resolve_expires_at(resolved, now=NOW) == moment


@pytest.mark.parametrize("typed", ["2030-05-31", "2030-06-01T12:00:00Z", "2030-06-01T05:59"])
def test_a_moment_that_has_passed_is_refused(denver, typed):
    with pytest.raises(CodedValueError, match="already passed") as refused:
        resolve_expires_at(typed, now=NOW)
    assert refused.value.code == "expires_at_passed"


@pytest.mark.parametrize("typed", ["", "tomorrow", "2030-13-45"])
def test_anything_else_is_refused(denver, typed):
    with pytest.raises(CodedValueError, match="must be ISO 8601") as refused:
        resolve_expires_at(typed, now=NOW)
    assert refused.value.code == "expires_at_invalid"


@pytest.fixture
def episode(tmp_workspace) -> Path:
    return make_project(tmp_workspace)


def test_every_way_to_make_a_room_stores_and_says_the_moment(denver, episode):
    asked = {"path": str(episode), "expires_at": "2099-12-31"}
    for mint in (
        lambda: json.loads(create_record_room_tool(str(episode), expires_at="2099-12-31")),
        lambda: TestClient(create_app()).post("/api/shares/record", json=asked).json()["room"],
    ):
        room = mint()  # The next one ends this one's links.
        for role in ("guest", "producer"):
            assert room[role]["expires_at"] == "2100-01-01T07:00:00Z"
            row = get_share_registry().get_active(room[role]["token"])
            assert row is not None and row["expires_at"] == "2100-01-01T07:00:00Z"


def test_the_command_line_says_when_the_link_ends_here(denver, episode):
    args = ["review", "share", "--project", str(episode), "--kind", "record", "--expires-at"]
    made = CliRunner().invoke(cli_app, [*args, "2099-12-31T18:00"])
    assert made.exit_code == 0, made.output
    assert '"expires_at": "2100-01-01T01:00:00Z"' in made.stdout
    assert "Stops working: 2099-12-31 18:00 (UTC-0700)" in made.stderr
    late = CliRunner().invoke(cli_app, [*args, "2020-01-01"])
    assert late.exit_code == 1
    assert "already passed" in late.stderr


def test_the_routes_refuse_a_moment_that_has_passed(episode):
    client = TestClient(create_app())
    for path, extra in (
        ("/api/shares/record", {}),
        (
            "/api/shares/approvals",
            {"action": "launch_network_viewer", "scope_key": "network_viewer:0.0.0.0:8765"},
        ),
    ):
        refused = client.post(
            path, json={"path": str(episode), "expires_at": "2020-01-01T00:00:00Z", **extra}
        )
        assert refused.status_code == 400, refused.text
        assert refused.headers["X-Sharecut-Error-Code"] == "expires_at_passed"


def test_an_approval_takes_the_same_moment(denver, episode):
    grant = grant_delegated_sharing_approval(
        episode, action="create_record_room", scope_key="*", expires_at="2099-12-31"
    )
    assert datetime.fromisoformat(str(grant["expires_at"])) == datetime(2100, 1, 1, 7, tzinfo=UTC)


def test_a_link_stored_without_a_zone_keeps_its_moment(denver, episode):
    ws = ProjectWorkspace.open(episode)
    room = ShareService(ws).create_record_room()
    row = {**room["guest"], "expires_at": "2099-12-31T18:00:00"}
    assert kept_expires_at(row) == "2099-12-31T18:00:00Z"
    assert kept_expires_at({"expires_at": None}) is None
    let_expire(load_project(episode), room["guest"])
    expired = {**room["guest"], "expires_at": "2020-01-01T00:00:00"}
    assert not share_is_usable(expired)

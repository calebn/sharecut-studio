from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON
from join_placement_helpers import force_placement
from pause_policy_public_helpers import configure, defaults
from podcast_mcp.cli.main import app
from podcast_mcp.models import load_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result
from test_cut_range_wire import _applied, _held

pytestmark = pytest.mark.refine_gate


def _queue(path, start, end):
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost) as held:
        submit_host_command_result(path, "CutRange", {"start": start, "end": end, "mode": "ripple"})
    return held.value.envelope["proposal_ids"][0]


def _held_json(path):
    out = CliRunner().invoke(app, ["edit", "held", "--project", str(path), "--json"])
    assert out.exit_code == 0, out.output
    return json.loads(out.stdout)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    configure(monkeypatch, defaults())
    force_placement(monkeypatch, 2)


def _snapshot(path):
    files = (p for p in path.parent.rglob("*") if p.is_file() and "session" not in p.parts)
    return {p: p.read_bytes() for p in files}


def _approve_all(path):
    with acting_as(HOST_PERSON):
        out = CliRunner().invoke(app, ["edit", "approve", "--project", str(path), "--all"])
    assert out.exit_code in (0, 1), out.output
    return {e.id for e in load_project(path).edit_decisions}


def test_edit_held_lists_the_held_commands_that_approval_holds(tmp_path):
    episode = Path(_held(tmp_path))
    ids = [_queue(episode, 0.2, 0.65), _queue(episode, 0.75, 0.95)]
    files = _snapshot(episode)

    rows = _held_json(episode)

    assert [(r["id"], r["status"]) for r in rows] == [(i, "held") for i in ids]
    assert all("cuts Guest's speech" in r["reason"] for r in rows)
    assert _snapshot(episode) == files
    assert _approve_all(episode) == set(ids)


def test_edit_held_follows_an_earlier_queued_cut_as_approval_does(tmp_path):
    episode = Path(_applied(tmp_path))
    ids = [_queue(episode, 0.2, 0.65), _queue(episode, 2.5, 2.95)]

    assert _held_json(episode) == []
    out = CliRunner().invoke(app, ["edit", "held", "--project", str(episode)])
    assert "Nothing is held" in out.output
    assert not _approve_all(episode) & set(ids)


def test_edit_held_names_the_commands_it_does_not_check(tmp_path):
    episode = Path(_applied(tmp_path))
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost) as held:
        submit_host_command_result(episode, "SetTrackMute", {"track_id": "host", "muted": True})
    edit_id = held.value.envelope["proposal_ids"][0]

    out = CliRunner().invoke(app, ["edit", "held", "--project", str(episode)])

    assert "approve --all would apply every pending proposal" not in out.output
    assert f"Not checked {edit_id}:" in out.output
    assert [(r["id"], r["status"]) for r in _held_json(episode)] == [(edit_id, "not_checked")]


def test_play_context_claims_no_check_for_a_command_it_does_not_check(tmp_path):
    episode = Path(_held(tmp_path))
    cut = _queue(episode, 0.2, 0.65)
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost) as held:
        submit_host_command_result(
            episode,
            "SetEnvelope",
            {
                "track_id": "host",
                "points": [{"id": "p1", "time": 0.4, "value": 0.5}],
                "expected_points": [],
            },
        )
    envelope = held.value.envelope["proposal_ids"][0]

    ctx = PlayService(ProjectWorkspace.open(episode)).audition_context(0.0, 2.0, include_dsp=False)
    rows = {row["id"]: row for row in ctx["edits"]["pending"]}

    assert rows[cut]["audio_check"]["status"] == "held"
    assert "audio_check" not in rows[envelope]

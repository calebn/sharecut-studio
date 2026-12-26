"""A key planted on the transcript or a row reaches no guest route, socket or MCP tool (#6503)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aligned_share_world import UNCLE, AlignedShareWorld, build_aligned_share_world
from podcast_mcp.gui import assembler
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import lookup_share
from podcast_mcp.services.collaboration.review_versions import review_artifacts_dir
from podcast_mcp.services.collaboration.share import guest_words
from podcast_mcp.services.collaboration.share_capabilities import (
    GuestWords,
    capabilities_for_role,
)
from podcast_mcp.services.collaboration.share_pause import paused_snapshot_dir, set_share_paused
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc
from test_share_frozen_timeline import _api, _frames_until, _is_document

MARKER = "planted-marker-6503"

_CAPS = {
    "viewer": capabilities_for_role("viewer", with_mcp=True),
    "commenter": capabilities_for_role("commenter", with_mcp=True),
    "editor": capabilities_for_role("editor", with_mcp=True),
}
# Every link that can view reads words, so a link with no word grant cannot view.
_NO_WORDS = ["play", "mcp"]
LIVE = tuple(f"live_{name}" for name in _CAPS)
PINNED = tuple(f"pinned_{name}" for name in _CAPS)
PAUSED = tuple(f"paused_{name}" for name in _CAPS)


def _plant(transcript: dict[str, Any]) -> None:
    transcript["extra"] = MARKER
    for row in transcript["utterances"]:
        row["extra"] = MARKER


def _plant_file(path: Path) -> None:
    body = json.loads(path.read_text(encoding="utf-8"))
    _plant(body["view"]["transcript"])
    path.write_text(json.dumps(body), encoding="utf-8")


@pytest.fixture
def world(tmp_path, tmp_workspace, monkeypatch) -> AlignedShareWorld:
    built = build_aligned_share_world(
        tmp_path,
        {
            **{link: _CAPS[link.split("_", 1)[1]] for link in (*LIVE, *PINNED, *PAUSED)},
            "no_words": _NO_WORDS,
        },
        unpinned={*LIVE, *PAUSED},
    )
    real = assembler.map_transcript_utterances_to_timeline

    def planted(*args: Any, **kwargs: Any) -> Any:
        transcript = real(*args, **kwargs)
        _plant(transcript)
        return transcript

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(built.path)
        for link in PAUSED:
            set_share_paused(ws, built.tokens[link], paused=True)
    project = load_project(built.path)
    _plant_file(review_artifacts_dir(project) / project.review.versions[0].id / "timeline.json")
    for link in PAUSED:
        row = lookup_share(built.tokens[link])
        _plant_file(paused_snapshot_dir(project, str(row["id"])) / "timeline.json")
    monkeypatch.setattr(assembler, "map_transcript_utterances_to_timeline", planted)
    return built


def _mcp(world: AlignedShareWorld, link: str, name: str, arguments: dict[str, Any]) -> Any:
    reply = handle_mcp_jsonrpc(
        world.tokens[link],
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert "error" not in reply and not reply["result"].get("isError"), reply
    return reply


def _rows(view: dict[str, Any]) -> list[dict[str, Any]]:
    return view["transcript"]["utterances"]


def _state(world: AlignedShareWorld, link: str, phase: str) -> dict[str, Any]:
    res = world.client.get(_api(world, link, f"daw/document/state?phase={phase}"))
    assert res.status_code == 200, res.text
    return res.json()


def test_a_link_with_no_word_grant_gets_no_transcript(world):
    assert guest_words(_NO_WORDS) is GuestWords.NONE
    refused = [
        world.client.get(_api(world, "no_words", f"daw/{route}"))
        for route in ("project?phase=full", "document/state?phase=detail")
    ]
    assert [res.status_code for res in refused] == [403, 403]
    reply = handle_mcp_jsonrpc(
        world.tokens["no_words"],
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "guest_get_project", "arguments": {}},
        },
    )
    assert "error" in reply
    assert MARKER not in json.dumps([reply, *[res.json() for res in refused]])


@pytest.mark.parametrize("link", [*LIVE, *PINNED, *PAUSED])
def test_planted_keys_reach_no_guest_read(world, link):
    bodies: list[Any] = []
    res = world.client.get(_api(world, link, "daw/project?phase=full"))
    assert res.status_code == 200, res.text
    assert _rows(res.json())
    bodies.append(res.json())
    for phase in ("shell", "detail", "full"):
        state = _state(world, link, phase)
        assert _rows(state["patch" if phase == "detail" else "project"]), phase
        bodies.append(state)
    with world.client.websocket_connect(_api(world, link, "daw/ws")) as socket:
        frames = _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
    assert _rows(frames[-1]["snapshot"]["project"])
    bodies.extend(frames)
    project = _mcp(world, link, "guest_get_project", {})
    hits = _mcp(world, link, "guest_search_transcript", {"query": "uncle"})
    assert "uncle" in json.dumps(project).lower()
    assert "uncle" in json.dumps(hits).lower()
    bodies.extend([project, hits])
    assert MARKER not in json.dumps(bodies)


@pytest.mark.parametrize(
    ("link", "transport"),
    [("live_commenter", "http"), ("live_commenter", "mcp"), ("live_editor", "http")],
)
def test_planted_keys_reach_no_command_reply_or_event(world, link, transport):
    cut = {"action": "cut", "targets": [world.target(UNCLE)]}
    with world.client.websocket_connect(_api(world, link, "daw/ws")) as socket:
        _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
        if transport == "http":
            res = world.guest(link, "EditSelectedRange", cut)
            assert res.status_code == 200, res.text
            reply = res.json()
        else:
            reply = world.mcp(link, "EditSelectedRange", cut)
            assert "error" not in reply and not reply["result"].get("isError"), reply
        frames = _frames_until(socket, lambda f: _is_document(f) and f.get("command") is not None)
    assert MARKER not in json.dumps([reply, frames])

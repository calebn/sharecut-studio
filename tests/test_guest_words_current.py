from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aligned_share_world import UNCLE, AlignedShareWorld, build_aligned_share_world
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc
from test_guest_mix_current import _get, _pause, _publish, _undo
from test_share_frozen_timeline import _cut

MUTED = 6
CUT_WORD = "quetzal"
MUTED_WORD = "ocelot"


def _mark(path: Path) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(path)
        words = ws.project.transcripts[0].words
        words[UNCLE].text = CUT_WORD
        words[MUTED].text = MUTED_WORD
        rebuild_combined(ws.project, defaults=ws.effective_config())
        ws.save()


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    links = {
        role: capabilities_for_role(role, with_mcp=True)
        for role in ("viewer", "commenter", "editor")
    }
    links["paused"] = capabilities_for_role("viewer", with_mcp=True)
    return build_aligned_share_world(
        tmp_path,
        links,
        unpinned={"viewer", "commenter", "editor", "paused"},
        before_publish=_mark,
    )


def _remove_words(world: AlignedShareWorld) -> None:
    _cut(world)
    res = world.host("EditSelectedRange", {"action": "mute", "targets": [world.target(MUTED)]})
    assert res.status_code == 200, res.text


def _mcp(world: AlignedShareWorld, link: str, tool: str, arguments: dict[str, Any]) -> str:
    return json.dumps(
        handle_mcp_jsonrpc(
            world.tokens[link],
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
        )
    )


def _surfaces(world: AlignedShareWorld, link: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for phase in ("shell", "detail", "full"):
        res = _get(world, link, f"daw/document/state?phase={phase}")
        assert res.status_code == 200, res.text
        out[phase] = res.text
    for name, route in (
        ("daw-project", "daw/project"),
        ("project", "project"),
        ("audition", "daw/audition-context?start=2&end=6"),
    ):
        res = _get(world, link, route)
        assert res.status_code == 200, res.text
        out[name] = res.text
    with world.client.websocket_connect(f"/api/review/{world.tokens[link]}/daw/ws") as socket:
        out["ws-hello"] = json.dumps([socket.receive_json(), socket.receive_json()])
    out["mcp-project"] = _mcp(world, link, "guest_get_project", {})
    out["mcp-search"] = _mcp(world, link, "guest_search_transcript", {"query": "delighted"})
    out["mcp-audition"] = _mcp(
        world, link, "guest_audition_context", {"start": 2, "end": 6, "visual": False}
    )
    return out


def _leaks(surfaces: dict[str, str]) -> dict[str, list[str]]:
    found = {
        name: [word for word in (CUT_WORD, MUTED_WORD) if word in text]
        for name, text in surfaces.items()
    }
    return {name: words for name, words in found.items() if words}


@pytest.mark.parametrize("link", ["viewer", "commenter"])
def test_a_guest_reads_no_cut_or_muted_word_until_undo(world: AlignedShareWorld, link: str) -> None:
    assert CUT_WORD in _surfaces(world, link)["full"]

    _remove_words(world)
    assert _leaks(_surfaces(world, link)) == {}
    shell = _get(world, link, "daw/document/state?phase=shell").json()["project"]
    assert any("delighted" in row["text"] for row in shell["transcript"]["utterances"])

    _undo(world)
    _undo(world)
    restored = _surfaces(world, link)["full"]
    assert CUT_WORD in restored
    assert MUTED_WORD in restored


def test_an_editor_still_reads_the_words_it_can_restore(world: AlignedShareWorld) -> None:
    _remove_words(world)

    view = _get(world, "editor", "daw/document/state?phase=full").json()["project"]
    words = {w["text"] for row in view["transcript"]["utterances"] for w in row["words"]}
    assert {CUT_WORD, MUTED_WORD} <= words
    cutaway = [w["text"] for b in view["edit_boundaries"] for w in b["cutaway_word_ids"]]
    assert CUT_WORD in cutaway
    assert "unheard" not in json.dumps(view)


def test_the_host_view_keeps_every_word(world: AlignedShareWorld) -> None:
    _remove_words(world)

    res = world.client.get("/api/project", params={"path": str(world.path)})

    assert CUT_WORD in res.text
    assert MUTED_WORD in res.text


def test_a_muted_track_has_no_words_for_a_viewer(world: AlignedShareWorld) -> None:
    res = world.host("SetTrackMute", {"track_id": "reference", "muted": True})
    assert res.status_code == 200, res.text

    assert _leaks(_surfaces(world, "viewer")) == {}


@pytest.mark.parametrize("link", ["viewer", "editor"])
def test_live_deltas_follow_the_role(world: AlignedShareWorld, link: str) -> None:
    with world.client.websocket_connect(f"/api/review/{world.tokens[link]}/daw/ws") as socket:
        socket.receive_json()
        socket.receive_json()
        _cut(world)
        for _ in range(20):
            frame = socket.receive_json()
            if frame["plane"] == "document" and frame["type"] == "Applied":
                break
        else:
            pytest.fail("no document update")

    delta = json.dumps(frame["snapshot"]["delta"])
    assert (CUT_WORD in delta) is (link == "editor")
    assert "unheard" not in delta


def test_a_commenter_reply_holds_no_cut_word(world: AlignedShareWorld) -> None:
    _remove_words(world)

    res = world.guest(
        "commenter", "EditSelectedRange", {"action": "cut", "targets": [world.target(3)]}
    )

    assert res.status_code == 200, res.text
    assert _leaks({"reply": res.text}) == {}


def test_published_and_paused_views_hold_no_word_the_timeline_did_not_play(
    world: AlignedShareWorld,
) -> None:
    _remove_words(world)
    version = _publish(world)
    directory = load_project(world.path).artifacts_dir() / "review" / version
    assert _leaks({"published": (directory / "timeline.json").read_text()}) == {}
    with write_grant(WriteGrantKind.DISPATCHER):
        pinned = ShareService(ProjectWorkspace.open(world.path)).create(
            review_version_id=version,
            capabilities=capabilities_for_role("viewer", with_mcp=True),
        )
    world.tokens["pinned"] = pinned["token"]

    _pause(world, "paused")
    _undo(world)
    _undo(world)
    for link in ("pinned", "paused"):
        assert _leaks(_surfaces_of_frozen(world, link)) == {}


def _surfaces_of_frozen(world: AlignedShareWorld, link: str) -> dict[str, str]:
    out = {}
    for route in ("daw/document/state?phase=full", "daw/project", "project"):
        res = _get(world, link, route)
        assert res.status_code == 200, res.text
        out[route] = res.text
    out["mcp-search"] = _mcp(world, link, "guest_search_transcript", {"query": "delighted"})
    return out

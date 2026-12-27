"""A published or paused copy an older build wrote opens through the real routes (#6503)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import lookup_share
from podcast_mcp.services.collaboration.review_versions import review_artifacts_dir
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_pause import paused_snapshot_dir, set_share_paused
from test_share_frozen_timeline import _api
from transcript_word_helpers import seated

CAPTURED = Path(__file__).parent / "fixtures" / "transcript_words" / "captured"


@pytest.fixture
def world(tmp_path, tmp_workspace) -> AlignedShareWorld:
    commenter = capabilities_for_role("commenter")
    return build_aligned_share_world(
        tmp_path,
        {
            "pinned": commenter,
            "pinned_viewer": capabilities_for_role("viewer"),
            "paused": commenter,
            "paused_editor": capabilities_for_role("editor"),
        },
        unpinned={"paused", "paused_editor"},
    )


def _snapshot_path(world: AlignedShareWorld, link: str) -> Path:
    project = load_project(world.path)
    if link.startswith("pinned"):
        return review_artifacts_dir(project) / project.review.versions[0].id / "timeline.json"
    with write_grant(WriteGrantKind.DISPATCHER):
        set_share_paused(ProjectWorkspace.open(world.path), world.tokens[link], paused=True)
    row = lookup_share(world.tokens[link])
    return paused_snapshot_dir(load_project(world.path), str(row["id"])) / "timeline.json"


def _listed(rows: list[dict[str, Any]]) -> list[list[tuple[str, Any, Any]]]:
    return [
        [
            (w["text"], w["timeline_start"], w["timeline_end"])
            for w in row["words"]
            if not (w.get("suppressed") or w.get("ignored"))
        ]
        for row in rows
        if not row.get("suppressed_only")
    ]


@pytest.mark.parametrize(
    ("link", "capture"),
    [
        ("pinned", "c095a700-published"),
        ("pinned_viewer", "c095a700-published"),
        ("paused", "c095a700-paused"),
        ("paused_editor", "c095a700-paused"),
    ],
)
def test_a_format_2_copy_serves_its_stored_times_and_is_not_rewritten(world, link, capture):
    stored = (CAPTURED / f"{capture}.timeline.json").read_bytes()
    assert json.loads(stored)["format"] == 2
    path = _snapshot_path(world, link)
    path.write_bytes(stored)

    res = world.client.get(_api(world, link, "daw/document/state?phase=full"))

    assert res.status_code == 200, res.text
    served = seated(res.json()["project"]["transcript"])["utterances"]
    old = json.loads(stored)["view"]["transcript"]["utterances"]
    assert _listed(served) == _listed(old)
    assert any(_listed(served))
    assert path.read_bytes() == stored


@pytest.mark.parametrize(
    ("link", "capture"),
    [
        ("pinned", "v0-1-6-published"),
        ("pinned_viewer", "af23c309-published"),
        ("paused", "af23c309-paused"),
        ("paused_editor", "af23c309-paused"),
    ],
)
def test_a_format_1_copy_holds_cut_words_and_no_link_reads_it(world, link, capture):
    path = _snapshot_path(world, link)
    path.write_bytes((CAPTURED / f"{capture}.timeline.json").read_bytes())

    for route in ("daw/document/state?phase=full", "daw/project"):
        res = world.client.get(_api(world, link, route))

        assert res.status_code == 409, res.text
        assert "antonia" not in res.text


@pytest.mark.parametrize("link", ["pinned", "paused"])
def test_a_new_copy_holds_final_times(world, link):
    written = json.loads(_snapshot_path(world, link).read_text(encoding="utf-8"))
    assert written["format"] == 3
    words = written["view"]["transcript"]["words"]
    assert words["recordings"]
    assert {r["clock"]["kind"] for r in words["recordings"]} == {"fixed"}


@pytest.mark.parametrize(
    "damage",
    [
        lambda words: words["runs"].pop(),
        lambda words: words["runs"][0].append([9, 0, 1]),
        lambda words: words["recordings"][0]["clock"].update(times=[]),
        lambda words: words["recordings"][0].update(
            clock={"kind": "clips", "played": None, "main": None}
        ),
        lambda words: words["recordings"][0]["facts"].__setitem__(0, ["x"]),
        lambda words: words["recordings"][0].pop("source_id"),
        lambda words: words["recordings"][0]["facts"].__setitem__(0, ["x", 0, 1, None, 1 << 60]),
    ],
    ids=[
        "runs-length",
        "unknown-recording",
        "times-length",
        "clips-clock",
        "short-fact",
        "no-source-id",
        "unknown-flags",
    ],
)
def test_a_format_3_copy_with_malformed_words_is_refused(world, damage):
    path = _snapshot_path(world, "pinned")
    body = json.loads(path.read_text(encoding="utf-8"))
    damage(body["view"]["transcript"]["words"])
    path.write_text(json.dumps(body), encoding="utf-8")

    res = world.client.get(_api(world, "pinned", "daw/document/state?phase=full"))

    assert res.status_code == 409, res.text


def test_a_format_3_copy_whose_transcript_has_no_words_is_refused(world):
    path = _snapshot_path(world, "pinned")
    body = json.loads(path.read_text(encoding="utf-8"))
    del body["view"]["transcript"]["words"]
    path.write_text(json.dumps(body), encoding="utf-8")

    res = world.client.get(_api(world, "pinned", "daw/document/state?phase=full"))

    assert res.status_code == 409, res.text

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.video_plan_cases import GOLDEN_CASES, OUTPUT_ID

from podcast_mcp.engines import camera_frame, camera_short_pieces
from podcast_mcp.engines.video_plan import build_render_plan, sample_at
from podcast_mcp.engines.video_reframe import fit_inside

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "video-plan.json"
DATA = json.loads(CONTRACT.read_text(encoding="utf-8"))


def test_camera_frame_limits_are_the_contract_limits() -> None:
    constants = DATA["constants"]
    assert constants["min_piece_frames"] == camera_short_pieces.MIN_PIECE_FRAMES
    assert constants["hold_last_frame_max_sec"] == camera_frame.HOLD_LAST_FRAME_MAX_SEC


@pytest.mark.parametrize("layout", sorted(DATA["layouts"]))
def test_every_layout_fills_its_grid_but_the_ends_of_the_last_row(layout: str) -> None:
    for grid in DATA["layouts"][layout].values():
        cols, rows = grid["units"]
        cells = [
            (col, row)
            for x, y, w, h in grid["cells"]
            for col in range(x, x + w)
            for row in range(y, y + h)
        ]
        assert len(cells) == len(set(cells))
        empty = {(c, r) for c in range(cols) for r in range(rows)} - set(cells)
        assert {r for _, r in empty} <= {rows - 1}
        assert sorted(c for c, _ in empty) == sorted(cols - 1 - c for c, _ in empty)


def test_layout_slot_counts_are_one_to_nine() -> None:
    counts = {
        name: {len(grid["cells"]) for grid in table.values()}
        for name, table in DATA["layouts"].items()
    }
    names = ["single", "split_2up", *(f"grid_{n}up" for n in range(3, 10))]
    assert counts == {name: {n} for n, name in enumerate(names, start=1)}


@pytest.mark.parametrize("probe", DATA["probes"], ids=lambda p: f"{p['golden']}@{p['frame']}")
def test_contract_probes_are_what_the_plan_shows(probe: dict) -> None:
    project, kwargs = GOLDEN_CASES[probe["golden"]]()
    plan = build_render_plan(project, OUTPUT_ID, **kwargs)
    assert sample_at(plan, probe["frame"]) == probe["expected"]


@pytest.mark.parametrize("fit", DATA["fits"], ids=lambda f: f"{f['source']}in{f['into']}")
def test_a_whole_picture_goes_where_the_contract_says(fit: dict) -> None:
    x, y, w, h = fit_inside(tuple(fit["source"]), *fit["into"])
    assert [x, y, w, h] == fit["place"]
    width, height = fit["into"]
    assert all(v % 2 == 0 for v in (x, y, w, h))
    assert 0 <= x <= width - w and 0 <= y <= height - h
    # As large as fits, and in the middle, to the even pixel.
    assert w == width or h == height
    assert abs(width - w - 2 * x) <= 2 and abs(height - h - 2 * y) <= 2


def test_every_golden_has_probes_and_a_recorded_digest() -> None:
    rev = str(DATA["constants"]["plan_semantics_rev"])
    assert set(DATA["golden_digests"][rev]) == set(GOLDEN_CASES)
    assert {p["golden"] for p in DATA["probes"]} == set(GOLDEN_CASES)

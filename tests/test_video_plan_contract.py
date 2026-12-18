from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.video_plan_cases import GOLDEN_CASES, OUTPUT_ID

from podcast_mcp.engines import camera_frame
from podcast_mcp.engines.video_plan import build_render_plan, sample_at

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "video-plan.json"
DATA = json.loads(CONTRACT.read_text(encoding="utf-8"))


def test_camera_frame_limits_are_the_contract_limits() -> None:
    constants = DATA["constants"]
    assert constants["min_piece_frames"] == camera_frame.MIN_PIECE_FRAMES
    assert constants["hold_last_frame_max_sec"] == camera_frame.HOLD_LAST_FRAME_MAX_SEC


@pytest.mark.parametrize("layout", sorted(DATA["layouts"]))
def test_every_layout_tiles_the_frame_in_both_orientations(layout: str) -> None:
    for slots in DATA["layouts"][layout].values():
        cells = [
            (col, row) for x, y, w, h in slots for col in range(x, x + w) for row in range(y, y + h)
        ]
        assert sorted(cells) == [(0, 0), (0, 1), (1, 0), (1, 1)]


def test_layout_slot_counts_are_one_to_four() -> None:
    counts = {name: {len(s) for s in table.values()} for name, table in DATA["layouts"].items()}
    assert counts == {"single": {1}, "split_2up": {2}, "grid_3up": {3}, "grid_4up": {4}}


def test_fps_snap_rates_are_distinct_and_ascending() -> None:
    rates = [num / den for num, den in DATA["fps_snap"]]
    assert rates == sorted(set(rates))


@pytest.mark.parametrize("probe", DATA["probes"], ids=lambda p: f"{p['golden']}@{p['frame']}")
def test_contract_probes_are_what_the_plan_shows(probe: dict) -> None:
    project, kwargs = GOLDEN_CASES[probe["golden"]]()
    plan = build_render_plan(project, OUTPUT_ID, **kwargs)
    assert sample_at(plan, probe["frame"]) == probe["expected"]


def test_every_golden_has_probes_and_a_recorded_digest() -> None:
    rev = str(DATA["constants"]["plan_semantics_rev"])
    assert set(DATA["golden_digests"][rev]) == set(GOLDEN_CASES)
    assert {p["golden"] for p in DATA["probes"]} == set(GOLDEN_CASES)

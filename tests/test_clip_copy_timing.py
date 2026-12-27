"""Copy and paste keep a clip's timing corrections and clock drift (#1449)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from contract_project_helpers import contract_project, contract_timing
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.paste_values import PasteRejectedError
from podcast_mcp.edits.timeline_ops import copy_segment, duplicate_segment, paste_segment
from podcast_mcp.models import Clip, EditMode, EpisodeProject, load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.document_sync.handlers import edits as handlers
from test_timed_clip_step_stop import _built

pytestmark = pytest.mark.unscoped_ok

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "contracts" / "trim-edge-limits.json").read_text()
)
CASES = [pytest.param(case, id=case["name"]) for case in DATA["copy_cases"]]


def _project(case: dict[str, Any]) -> EpisodeProject:
    cid, at, source_start, source_end, source_id, *timing = case["clip"]
    clip = Clip(
        id=cid,
        track_id="host",
        source_id=source_id,
        timeline_start=at,
        source_start=source_start,
        source_end=source_end,
        timing=contract_timing(*timing),
    )
    return contract_project(DATA["tracks"], DATA["sources"], [clip])


def _extract(case: dict[str, Any]) -> dict[str, Any]:
    """The case's extract as Studio sends it: no quiet spans."""
    want = case["extract"]
    steps, drift = want.get("steps", []), want.get("drift_ppm", 0)
    timing = {
        "steps": [{"at": at, "delta_sec": delta} for at, delta in steps],
        **({"drift_ppm": drift} if drift else {}),
    }
    return {
        "track_id": "host",
        "source_start": want["source"][0],
        "source_end": want["source"][1],
        "relative_timeline_start": want["at"],
        **({"timing": timing} if steps or drift else {}),
    }


@pytest.mark.parametrize("case", CASES)
def test_copy_takes_the_span_and_its_timing(case: dict[str, Any]) -> None:
    extracts = copy_segment(_project(case), *case["range"])["extracts"]
    if case["extract"] is None:
        assert extracts == []
        return
    [got] = extracts
    want = _extract(case)
    for key in ("source_start", "source_end", "relative_timeline_start"):
        assert got[key] == pytest.approx(want[key], abs=1e-6)
    assert got.get("timing") == want.get("timing")


@pytest.mark.parametrize("from_studio", [False, True], ids=["assistant", "studio"])
@pytest.mark.parametrize("mode", list(EditMode))
@pytest.mark.parametrize("case", [c for c in CASES if c.values[0]["extract"]])
def test_a_paste_plays_as_the_copied_part_did(
    case: dict[str, Any], mode: EditMode, from_studio: bool
) -> None:
    start, end = case["range"]
    pasted, moved = _project(case), _project(case)
    board = copy_segment(pasted, start, end)
    if from_studio:
        board["extracts"] = [_extract(case)]
    defaults = load_defaults()
    at = max(clip.timeline_end for clip in pasted.clips)
    paste_segment(pasted, at, board["duration"], board["extracts"], mode=mode, defaults=defaults)
    duplicate_segment(moved, start, end, at, defaults=defaults)

    def played(project: EpisodeProject) -> list[tuple[float, float, float]]:
        clip = max(project.clips, key=lambda c: c.timeline_start)
        return [(*piece, clip.time_scale) for piece in clip.virtual_pieces()]

    assert played(pasted) == [pytest.approx(piece, abs=1e-6) for piece in played(moved)]


@pytest.mark.parametrize(
    ("timing", "code"),
    [
        ({"steps": [{"at": 30.0, "delta_sec": 0.2}]}, "paste_bad_extract"),  # outside the span
        ({"steps": [{"at": 11.0, "delta_sec": 500.0}]}, "paste_bad_range"),
        ({"steps": [], "drift_ppm": 5000}, "paste_bad_extract"),
        ({"steps": [{"at": 10 + i / 1000, "delta_sec": 0.01} for i in range(1, 250)]}, None),
        ({"drift_ppm": 50}, "paste_bad_extract"),
        ({"steps": [{"at": 11.0, "delta_sec": -(10**400)}]}, "paste_bad_extract"),
        ({"steps": [{"at": 11.0 + i, "delta_sec": 1e308} for i in (0, 0.5)]}, "paste_bad_extract"),
        ("fast", "paste_bad_extract"),
    ],
)
def test_a_timing_map_that_does_not_fit_is_refused(timing: Any, code: str | None) -> None:
    project = _project(DATA["copy_cases"][0])
    before = project.model_dump()
    extract = {"track_id": "host", "source_start": 10.0, "source_end": 12.0, "timing": timing}
    with pytest.raises(PasteRejectedError) as refused:
        paste_segment(project, 40.0, 2.0, [extract], mode=EditMode.RIPPLE, defaults=load_defaults())
    assert refused.value.code == (code or "paste_bad_extract")
    assert project.model_dump() == before


@pytest.mark.parametrize("drift_ppm", [0, 80, -300])
def test_a_copy_that_ends_where_a_hole_starts_leaves_the_hole_out(drift_ppm: float) -> None:
    for n in range(300):
        source_start, at = n * 1.017, n * 0.113
        step = source_start + 3 + n * 0.037
        clip = ["a", at, source_start, source_start + 20, None, [[step, 0.2]], drift_ppm]
        project = _project({"clip": clip})
        source_a, source_b, start = project.clips[0].virtual_pieces()[0]
        end = start + (source_b - source_a) * project.clips[0].time_scale
        [extract] = copy_segment(project, round(at + 1, 3), end)["extracts"]
        assert extract.get("timing", {"steps": []})["steps"] == []


def test_the_clipboard_of_assistants_and_the_cli_carries_the_timing(minimal_project: Path) -> None:
    clip = _project(DATA["copy_cases"][7]).clips[0]
    path = _built(minimal_project, [clip])
    result = TimelineService(ProjectWorkspace.open(path)).copy_segment(4.0, 6.0)
    [extract] = result.model_dump(mode="json")["extracts"]
    assert extract["timing"] == {"steps": [{"at": 15.0, "delta_sec": 0.2}], "drift_ppm": 200.0}
    payload = {"insert_at": 11.0, "duration": 2.0, "extracts": [extract], "mode": "ripple"}
    handlers.paste_segment(ProjectWorkspace.open(path), payload)
    pasted = max(load_project(path).clips, key=lambda c: c.timeline_start)
    assert pasted.timing is not None
    assert pasted.timeline_end == pytest.approx(13.0)

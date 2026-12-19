from __future__ import annotations

from random import Random
from typing import Any

import pytest
from tests.video_fixtures import lane_clip, lane_project
from tests.video_plan_cases import OUTPUT_ID, caption_cue, random_project, with_output

from podcast_mcp.engines import video_plan
from podcast_mcp.engines.video_plan import build_render_plan, plan_document
from podcast_mcp.models import Shot
from podcast_mcp.models.video import Overlay


def long_project(shots: int):
    length = float(shots)
    rows = [Shot(id=f"s{i}", start=float(i), end=float(i + 1), cam="cam0") for i in range(shots)]
    return with_output(lane_project([lane_clip("c1", 0.0, 0.0, length)], shots=rows))


def test_long_project_clips_a_bounded_number_of_cues(monkeypatch: pytest.MonkeyPatch) -> None:
    project = long_project(3000)
    cues = [caption_cue(i + 1, i + 0.25, i + 0.75, f"line {i}") for i in range(3000)]
    real = video_plan._clip
    calls = 0

    def counting(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        return real(*args)

    monkeypatch.setattr(video_plan, "_clip", counting)
    plan = build_render_plan(project, OUTPUT_ID, caption_cues=cues, caption_style="s")
    pieces = len(plan.pieces)
    assert sum(len(p.captions) for p in plan.pieces) == 3000
    assert pieces >= 3000
    assert calls <= 20 * pieces


@pytest.mark.parametrize("seed", range(8))
def test_windowed_lookup_equals_naive_scan(seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    rng = Random(seed)
    project = random_project(rng)
    project.timeline.program.overlays = [
        Overlay(
            id=f"o{i}",
            kind="lower_third",
            start=(a := rng.uniform(0, 140)),
            end=a + rng.uniform(0.01, 40),
            ref=f"r{i}",
            z=i,
        )
        for i in range(12)
    ]
    cues = []
    for i in range(300):
        a = rng.uniform(0, 151)
        cues.append(caption_cue(i + 1, a, a + rng.choice([0.001, 0.02, 1.5, 30.0]), f"w{i}"))
    rng.shuffle(cues)
    content = {f"r{i}": "sha256:" + f"{i:02x}" * 32 for i in range(12)}
    args = {"caption_cues": cues, "caption_style": "s", "overlay_content": content}
    fast = plan_document(build_render_plan(project, OUTPUT_ID, **args))
    monkeypatch.setattr(video_plan._Window, "near", lambda self, lo, hi: sorted(self.order))
    naive = plan_document(build_render_plan(project, OUTPUT_ID, **args))
    assert fast == naive
    assert any(p["captions"] for p in fast["pieces"])
    assert any(p["overlays"] for p in fast["pieces"])

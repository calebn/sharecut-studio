import math

import pytest

from podcast_mcp.edits.lane_pieces import _Cuts, _joined, times_heard
from podcast_mcp.models import Clip
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep


def _clip(name: str, start: float, end: float, at: float) -> Clip:
    return Clip(id=name, track_id="voice", source_start=start, source_end=end, timeline_start=at)


def test_times_heard_keeps_clip_order_and_both_sides_of_a_clock_step() -> None:
    later = _clip("later", 6, 9, 12)
    earlier = _clip("earlier", 1, 5, 0)
    earlier.timing = ClipTiming(steps=[TimingStep(at=3, delta_sec=0.25)], drift_ppm=50)
    spans = [(9, 12), (2.5, 4), (0, 1), (6, 7), (2, 3), (5, 6)]
    scale = earlier.time_scale
    after = 2 * scale + 0.25
    assert times_heard([later, earlier], iter(spans)) == [
        (12, 13),
        (scale, 2 * scale),
        (after, after + scale),
    ]


@pytest.mark.parametrize("direction", [-1, 1])
def test_join_checks_the_nearest_cut_even_at_the_edge_of_the_window(direction: int) -> None:
    left = _clip("left", 0, 1, 0)
    right = _clip("right", 1, 2, 1)

    def join(at: float) -> list[Clip]:
        other = 1 + direction
        cuts = _Cuts(at=[other, at, other], heard=[], arrived=[], halves=[])
        return _joined([right, left], cuts)

    edge = 1 + direction * 1e-6
    inside = math.nextafter(edge, 1)
    outside = math.nextafter(edge, 1 + direction)
    assert join(inside) == [_clip("left", 0, 2, 0)]
    assert join(outside) == [left, right]
    assert join(1) == [_clip("left", 0, 2, 0)]

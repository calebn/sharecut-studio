"""Line up leaves a lane that has cuts where Restore finds them (#1449)."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_apply import apply_alignment_plans
from podcast_mcp.edits.align_plan import UNSURE_METHODS, AlignResult, ClipAlignPlan
from podcast_mcp.edits.align_settle import keep_cut_lanes
from podcast_mcp.edits.edit_log import plan_restores
from podcast_mcp.edits.ripple import RippleRemoval
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.models import Clip, EpisodeProject
from ripple_restore_helpers import LENGTH, build

DEFAULTS = load_defaults()


@pytest.fixture
def episode(tmp_path: Path) -> EpisodeProject:
    """The guest's file starts 0.6 s after the host's; 2-3 s is cut."""
    project = build(tmp_path)
    [guest] = _guest(project)
    guest.timing, guest.timeline_start, guest.source_end = None, 0.6, LENGTH - 0.6
    _write_ripple_delete(project, RippleRemoval.of([], unselected=[(2.0, 3.0)]), defaults=DEFAULTS)
    return project


def _guest(project: EpisodeProject) -> list[Clip]:
    clips = [c for c in project.clips if c.track_id == "guest"]
    return sorted(clips, key=lambda c: c.timeline_start)


def _line_up(project: EpisodeProject, offset: float, method: str = "gaps") -> list[float]:
    """Where in the file each guest clip starts after Line up measured *offset*."""
    plans = [ClipAlignPlan("guest", clip.id, offset, method) for clip in _guest(project)]
    result = AlignResult(plans=plans, reference_track_id="host")
    keep_cut_lanes(project, result)
    apply_alignment_plans(project, result, defaults=DEFAULTS)
    assert ("moved" in result.summary()) == (method not in UNSURE_METHODS)
    return [round(clip.source_start, 3) for clip in _guest(project)]


@pytest.mark.parametrize(
    ("offset", "method", "starts"),
    [
        (0.54, "gaps", [0.0, 2.4]),
        (0.0, "weak_hold", [0.0, 2.4]),
        (0.0, "unconfirmed_hold", [0.0, 2.4]),
        (0.8, "gaps", [0.0, 2.2]),
        (0.54, "bleed_lag", [0.06, 2.46]),
    ],
    ids=["a hair away", "unsure", "unconfirmed", "clearly elsewhere", "bleed measured it"],
)
def test_a_lane_with_cuts_moves_only_for_a_good_reason(episode, offset, method, starts):
    assert _line_up(episode, offset, method) == starts
    [record] = episode.editorial.edit_log
    _plans, conflicts = plan_restores(episode, [record.id], defaults=DEFAULTS)
    assert bool(conflicts) == (starts != [0.0, 2.4])


@pytest.mark.parametrize(
    ("offset", "method", "starts"), [(0.54, "gaps", [0.06, 2.46]), (0.0, "weak_hold", [0.0, 3.0])]
)
def test_a_lane_that_no_cut_holds_is_lined_up_as_before(episode, offset, method, starts):
    episode.editorial.edit_log = []
    assert _line_up(episode, offset, method) == starts


def test_a_dragged_part_goes_back_in_step_with_its_lane(episode):
    _first, last = _guest(episode)
    split = {"id": "last", "source_start": 8.4, "timeline_start": 8.3}
    episode.clips.append(last.model_copy(update=split))
    last.source_end = 8.4
    # The last part was dragged 0.3 s later. The lane itself is still at 0.6 s.
    assert _line_up(episode, 0.54) == [0.0, 2.4, 8.7]


@pytest.mark.parametrize("method", ["weak_hold", "unconfirmed_hold"])
def test_unsure_moves_no_part_at_all(episode, method):
    _first, last = _guest(episode)
    last.timeline_start += 1.0
    assert _line_up(episode, 0.0, method) == [0.0, 2.4]


def test_a_nudge_of_the_longest_part_does_not_take_the_others_along(episode):
    _first, last = _guest(episode)
    last.timeline_start += 0.06
    # The first part is right where Line up measures the lane.
    assert _line_up(episode, 0.6) == [0.0, 2.46]

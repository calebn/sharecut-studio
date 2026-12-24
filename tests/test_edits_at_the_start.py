"""Rounding never leaves something before 0, where the project can't be saved (#1449)."""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.pending_ops import propose_chapter
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.timeline_ops import copy_segment, move_segment, paste_segment
from podcast_mcp.models import ChapterMarker, EditMode, EpisodeProject
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.project.invariants import project_invariant_violations
from ripple_restore_helpers import build, comment
from test_timeline_follow import _ripple_cut as ripple_cut


def _chapter(project: EpisodeProject, at: float) -> None:
    project.editorial.chapters = [ChapterMarker(time=at, title="New")]


def _comment(project: EpisodeProject, at: float) -> None:
    project.review.comments = [comment("c", at, at + 1)]


def _social_clip(project: EpisodeProject, at: float) -> None:
    clip = SocialClipCandidate(id="s", track_id="host", start=at, end=at + 1)
    project.social.clip_candidates = [clip]


def _suggested_chapter(project: EpisodeProject, at: float) -> None:
    propose_chapter(project, time=at, title="New", end=at + 1)


def _suggested_cut(project: EpisodeProject, at: float) -> None:
    target = build_range_target(project, [RangeInterval(start=at, end=at + 1)], ["host"])
    edit_selected_range(
        project,
        [target],
        "cut",
        propose=True,
        reason="agent:range",
        action_id="r",
        defaults=load_defaults(),
    )


def _cut_the_rest(project: EpisodeProject, seam: float) -> None:
    ripple_cut(project, 0.0, seam)


def _move_to_the_start(project: EpisodeProject, seam: float) -> None:
    move_segment(project, seam, seam + 1.5, 0.0, defaults=load_defaults())


def _move_the_opening_later(project: EpisodeProject, seam: float) -> None:
    move_segment(project, 0.0, seam, 6.0, defaults=load_defaults())


@pytest.mark.parametrize("then", [_cut_the_rest, _move_to_the_start, _move_the_opening_later])
@pytest.mark.parametrize(
    "add", [_chapter, _comment, _social_clip, _suggested_chapter, _suggested_cut]
)
@pytest.mark.parametrize(("start", "end"), [(0.07, 0.63), (0.23, 2.09), (0.07, 2.65)])
def test_nothing_lands_before_zero(
    tmp_path: Path,
    start: float,
    end: float,
    add: Callable[[EpisodeProject, float], None],
    then: Callable[[EpisodeProject, float], None],
) -> None:
    project = build(tmp_path)
    project.review.comments, project.editorial.chapters = [], []
    add(project, end)
    ripple_cut(project, start, end)
    then(project, start)
    assert project_invariant_violations(project) == []
    EpisodeProject.model_validate(project.model_dump())


def test_a_comment_in_two_parts_moves_to_the_start(tmp_path: Path) -> None:
    project = build(tmp_path)
    parts = [RangeInterval(start=0.06, end=0.75), RangeInterval(start=1.25, end=2.0)]
    two_parts = comment("c", 0.06, 2.0).model_copy(update={"timeline_spans": parts})
    project.review.comments = [two_parts]
    # A clip's own edge after a cut, where a comment's times are rounded to 0.06.
    move_segment(project, 0.06000000000000005, 2.26, 0.0, defaults=load_defaults())
    [moved] = project.review.comments
    assert moved.timeline_start == 0.0
    assert [span.start for span in moved.timeline_spans] == pytest.approx([0.0, 1.19])


@pytest.mark.parametrize("add", [_chapter, _comment, _social_clip, _suggested_chapter])
@pytest.mark.parametrize(
    ("moved", "to", "cut"),
    [(2.58, 5.09, (0.38, 1.28)), (1.98, 11.43, (0.38, 1.99)), (2.13, 7.23, (0.4, 1.49))],
)
def test_restore_puts_nothing_before_zero(
    tmp_path: Path,
    moved: float,
    to: float,
    cut: tuple[float, float],
    add: Callable[[EpisodeProject, float], None],
) -> None:
    project = build(tmp_path)
    project.review.comments, project.editorial.chapters = [], []
    move_segment(project, 0.0, moved, to, defaults=load_defaults())
    add(project, 0.0)
    ripple_cut(project, *cut)
    [record] = project.editorial.edit_log
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert project_invariant_violations(project) == []


def test_a_paste_over_a_clip_that_starts_a_rounding_earlier(tmp_path: Path) -> None:
    project = build(tmp_path, layout="edges")
    clip = next(c for c in project.clips if c.id == "host-m")
    clip.timeline_start = math.nextafter(1.0, 0.0)
    copied = copy_segment(project, 4.0, 4.5)
    paste_segment(
        project,
        1.0,
        copied["duration"],
        copied["extracts"],
        mode=EditMode.GAP,
        defaults=load_defaults(),
    )
    starts = sorted(c.timeline_start for c in project.clips if c.track_id == "host")
    assert starts == pytest.approx([0.0, 1.0, 1.5, 1.9])

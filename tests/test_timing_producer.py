"""The aligner's timing-map producer: steps from lag segments and the window they fit (#2860, 4b)."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_apply import (
    apply_alignment_plans,
    restore_clip_geometry,
    snapshot_clip_geometry,
)
from podcast_mcp.edits.align_artifact import alignment_fingerprint
from podcast_mcp.edits.align_clips import _base_shift, _played_shift
from podcast_mcp.edits.align_lag_steps import lane_shift
from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan
from podcast_mcp.edits.align_timing import _piecewise_plan, _timed_range, _timing_for
from podcast_mcp.engines.bleed_lag_segments import LagSegment, LagSteps
from podcast_mcp.engines.bleed_latency import LatencySettings
from podcast_mcp.engines.session_timeline import slip_clip_to_shift
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    EpisodeProject,
    MediaAsset,
    ProjectMeta,
    Track,
    TrackRole,
)
from podcast_mcp.models.clip_timing import MAX_TIMING_STEPS, ClipTiming
from podcast_mcp.models.timeline import SourceSpan


def _segment(start: float, shift: float, gap: tuple[float, float] | None = None) -> LagSegment:
    return LagSegment(start_sec=start, shift_sec=shift, frames=100, correlation=0.9, gap_sec=gap)


def _clip(start: float = 0.0, end: float = 240.0, timeline: float = 0.0, **kw) -> Clip:
    return Clip(
        id="c", track_id="t", source_start=start, source_end=end, timeline_start=timeline, **kw
    )


def _timed(*steps: dict) -> ClipTiming:
    return ClipTiming.model_validate({"steps": list(steps)})


def test_base_shift_reads_the_first_piece_of_a_timed_clip() -> None:
    clip = _clip(10.0, 100.0, 4.0, timing=_timed({"at": 50, "delta_sec": 0.5}))

    assert _base_shift(clip) == -6.0
    assert _base_shift(_clip(10.0, 100.0, 4.0)) == -6.0


def test_slip_clip_to_shift_slips_a_timed_clip_by_its_first_shift() -> None:
    clip = _clip(10.0, 100.0, 4.0, timing=_timed({"at": 50, "delta_sec": 0.5}))

    assert slip_clip_to_shift(clip, -5.0, media_duration=0.0) == (9.0, 99.0, 4.0)


@pytest.mark.parametrize(("delta", "at"), [(-0.08, 100.0 - 0.04), (0.08, 100.0 + 0.04)])
def test_the_step_sits_at_mid_plus_half_its_delta_for_both_signs(delta: float, at: float) -> None:
    segments = [_segment(0.0, -0.12), _segment(100.0, -0.12 + delta, (98.0, 102.0))]

    timing, base, _problem = _timing_for(_clip(), segments, "note")

    assert timing is not None
    assert base == -0.12
    assert [(s.at, round(s.delta_sec, 9)) for s in timing.steps] == [(at, delta)]
    assert timing.steps[0].quiet.model_dump() == {"start_s": 98.0, "end_s": 102.0}
    assert (timing.method, timing.evidence) == ("bleed_lag", "note")


def test_a_gap_less_segment_makes_the_next_delta_relative_to_the_last_kept_shift() -> None:
    segments = [
        _segment(0.0, -0.10),
        _segment(60.0, -0.20, None),
        _segment(120.0, -0.30, (118.0, 122.0)),
    ]

    timing, base, _problem = _timing_for(_clip(), segments, "")

    assert timing is not None
    assert base == -0.20
    assert [round(s.delta_sec, 9) for s in timing.steps] == [-0.10]


def test_a_quiet_span_outside_the_clip_adds_no_step() -> None:
    segments = [
        _segment(0.0, 0.0),
        _segment(5.0, -0.5, (4.9, 5.1)),
        _segment(300.0, -1.5, (299.0, 301.0)),
    ]

    assert _timing_for(_clip(10.0, 240.0), segments, "") == (None, -0.5, None)


def test_a_step_too_big_for_its_quiet_span_is_reported_not_dropped() -> None:
    segments = [_segment(0.0, 0.0), _segment(100.0, -1.0, (99.9, 100.1))]

    timing, _base, problem = _timing_for(_clip(), segments, "")

    assert timing is None
    assert problem is not None and "step at 100.00s" in problem


def test_the_chain_of_kept_dropped_kept_steps_reads_each_delta_from_the_last_kept_shift() -> None:
    segments = [
        _segment(0.0, -0.10),
        _segment(60.0, -0.20, (58.0, 62.0)),
        _segment(120.0, -0.30, None),
        _segment(180.0, -0.50, (178.0, 182.0)),
    ]

    timing, base, problem = _timing_for(_clip(), segments, "")

    assert problem is None and timing is not None and base == -0.10
    assert [round(s.delta_sec, 9) for s in timing.steps] == [-0.10, -0.30]


def _chain(count: int) -> list[LagSegment]:
    return [_segment(0.0, 0.0)] + [
        _segment(10.0 * (i + 1), -0.01 * (i + 1), (10.0 * (i + 1) - 1.0, 10.0 * (i + 1) + 1.0))
        for i in range(count)
    ]


@pytest.mark.parametrize(
    ("count", "refused"), [(MAX_TIMING_STEPS, False), (MAX_TIMING_STEPS + 1, True)]
)
def test_a_lane_over_the_render_step_cap_is_not_timed(count: int, refused: bool) -> None:
    timing, _base, problem = _timing_for(_clip(0.0, 3000.0), _chain(count), "")

    assert (timing is None, problem is not None) == (refused, refused)
    if timing is not None:
        assert len(timing.steps) == MAX_TIMING_STEPS


def test_a_clip_with_bleed_restore_regions_is_not_timed() -> None:
    restore = ClipBleedRestore(
        source_sha256="0" * 64, regions=[SourceSpan(start_s=10.0, end_s=11.0)]
    )
    segments = [_segment(0.0, -0.12), _segment(100.0, -0.2, (98.0, 102.0))]

    timing, _base, problem = _timing_for(_clip(bleed_restore=restore), segments, "")

    assert timing is None and problem is not None and "Bleed Restore" in problem


def test_a_quiet_span_inside_the_window_a_rerun_sees_is_the_same_on_both_runs() -> None:
    segments = [
        _segment(0.0, 0.0),
        _segment(100.0, 0.1, (98.0, 102.0)),
        _segment(239.0, 0.3, (238.5, 239.9)),
    ]
    first, _base, _ = _timing_for(_clip(0.0, 240.0), segments, "")
    assert first is not None
    placed = _timed_range((0.0, 240.0, 0.0), first, 0.0)
    assert placed is not None and placed[3] is not None
    rerun = _clip(placed[0], placed[1], placed[2], timing=placed[3])

    again, _base, _ = _timing_for(rerun, segments, "")

    assert again is not None
    assert [s.at for s in again.steps] == [s.at for s in placed[3].steps]


def test_a_quiet_span_that_straddles_the_final_window_is_dropped_by_the_range() -> None:
    timing = _timed(
        {"at": 100.0, "delta_sec": 0.3, "quiet": {"start_s": 99.0, "end_s": 101.0}},
        {"at": 239.7, "delta_sec": 0.1, "quiet": {"start_s": 239.5, "end_s": 239.8}},
    )

    out = _timed_range((0.0, 240.0, 0.0), timing, 0.0)

    assert out is not None and out[3] is not None
    assert [s.at for s in out[3].steps] == [100.0]
    assert out[1] == pytest.approx(239.7)


def test_a_clip_with_no_step_takes_the_shift_of_the_segment_at_its_middle() -> None:
    segments = [_segment(0.0, -0.1), _segment(100.0, -0.3, (99.0, 101.0))]

    assert _timing_for(_clip(0.0, 80.0), segments, "") == (None, -0.1, None)
    assert _timing_for(_clip(120.0, 200.0), segments, "") == (None, -0.3, None)


def test_the_source_end_gives_back_the_total_delta() -> None:
    timing = _timed({"at": 100, "delta_sec": -0.08, "quiet": {"start_s": 99, "end_s": 101}})

    out = _timed_range((0.12, 240.0 - 0.12, 0.0), timing, 240.0)

    assert out is not None
    assert out[:3] == pytest.approx((0.12, 240.0 - 0.12 + 0.08, 0.0))
    assert out[3] is not None
    assert out[4] == 0.0


def test_a_hole_shortens_the_source_end_and_the_media_clamps_it() -> None:
    hole = _timed({"at": 100, "delta_sec": 0.2})
    skip = _timed({"at": 100, "delta_sec": -0.2, "quiet": {"start_s": 99, "end_s": 101}})

    wide = _timed_range((0.0, 240.0, 0.0), hole, 0.0)
    clamped = _timed_range((0.0, 240.0, 0.0), hole, 239.9)
    skipped = _timed_range((0.0, 240.0, 0.0), skip, 240.0)

    assert wide is not None and clamped is not None and skipped is not None
    assert (wide[1], clamped[1], skipped[1]) == pytest.approx((239.8, 239.8, 240.0))
    clamped = _timed_range((0.0, 240.0, 0.0), hole, 239.5)
    assert clamped is not None and clamped[1] == 239.5


def test_a_step_the_final_range_no_longer_holds_is_dropped_and_the_total_recomputed() -> None:
    timing = _timed({"at": 10, "delta_sec": 0.5}, {"at": 239.9, "delta_sec": 0.5})

    out = _timed_range((0.0, 240.0, 0.0), timing, 0.0)

    assert out is not None
    assert out[1] == pytest.approx(239.5)
    assert out[3] is not None and [s.at for s in out[3].steps] == [10]


def test_a_step_at_or_before_the_slipped_start_is_reported_as_head_delta() -> None:
    timing = _timed({"at": 1.0, "delta_sec": 0.5}, {"at": 50.0, "delta_sec": 0.25})

    out = _timed_range((1.5, 200.0, 3.0), timing, 0.0)

    assert out is not None
    assert out[4] == 0.5
    assert out[3] is not None and [s.at for s in out[3].steps] == [50.0]


def test_a_range_with_no_audio_left_is_none() -> None:
    assert _timed_range((5.0, 5.0, 0.0), _timed({"at": 10, "delta_sec": 0.5}), 0.0) is None


def _project(tmp_path: Path, clip: Clip) -> EpisodeProject:
    project = EpisodeProject(meta=ProjectMeta(name="timing", workspace_dir=str(tmp_path)))
    project.clips.append(clip)
    return project


def test_snapshot_and_restore_carry_the_timing(tmp_path: Path) -> None:
    clip = _clip(timing=_timed({"at": 100, "delta_sec": 0.2}))
    project = _project(tmp_path, clip)
    snap = snapshot_clip_geometry(project)

    clip.timing = None
    clip.timeline_start = 3.0
    restore_clip_geometry(project, snap)

    assert clip.timeline_start == 0.0
    assert clip.timing is not None
    assert snap[0][5].steps[0].delta_sec == 0.2


def test_a_snapshot_does_not_follow_an_in_place_timing_edit(tmp_path: Path) -> None:
    clip = _clip(timing=_timed({"at": 100, "delta_sec": 0.2}))
    project = _project(tmp_path, clip)
    snap = snapshot_clip_geometry(project)

    clip.timing.steps[0].delta_sec = 0.9
    restore_clip_geometry(project, snap)

    assert clip.timing.steps[0].delta_sec == 0.2


def test_the_fingerprint_changes_with_a_timing_edit_and_not_for_an_untimed_clip(
    tmp_path: Path,
) -> None:
    plain = _project(tmp_path, _clip())
    timed = _project(tmp_path, _clip(timing=_timed({"at": 100, "delta_sec": 0.2})))
    moved = _project(tmp_path, _clip(timing=_timed({"at": 100, "delta_sec": 0.3})))

    assert alignment_fingerprint(plain) == alignment_fingerprint(_project(tmp_path, _clip()))
    assert len({alignment_fingerprint(p) for p in (plain, timed, moved)}) == 3


def _lane(tmp_path: Path, clip: Clip | None = None, *, media: float = 240.0) -> EpisodeProject:
    project = EpisodeProject(meta=ProjectMeta(name="apply", workspace_dir=str(tmp_path)))
    project.tracks.append(
        Track(
            id="t",
            label="T",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/t.wav", duration_sec=media),
        )
    )
    project.clips.append(clip or _clip(0.0, media))
    return project


def _apply(project: EpisodeProject, plan: ClipAlignPlan) -> int:
    result = AlignResult(plans=[plan], reference_track_id=None)
    return apply_alignment_plans(project, result, defaults=load_defaults())


def _skip_step(at: float = 182.77, delta: float = -0.08) -> ClipTiming:
    return _timed({"at": at, "delta_sec": delta, "quiet": {"start_s": at - 1.0, "end_s": at + 1.0}})


def test_apply_times_the_one_clip_and_keeps_its_window(tmp_path: Path) -> None:
    project = _lane(tmp_path)
    plan = ClipAlignPlan("t", "c", -0.12, "bleed_lag", timing=_skip_step())

    assert _apply(project, plan) == 1

    (clip,) = project.clips
    assert (clip.id, clip.source_start, clip.source_end, clip.timeline_start) == (
        "c",
        pytest.approx(0.12),
        240.0,
        0.0,
    )
    assert clip.timing == plan.timing
    assert clip.timeline_end == pytest.approx(239.8)
    assert next(iter(project.meta.ingest_alignment.values())).align_method == "bleed_lag"


def test_apply_gives_a_hole_back_to_the_source_end(tmp_path: Path) -> None:
    project = _lane(tmp_path, _clip(0.0, 230.0, 1.0))
    plan = ClipAlignPlan(
        "t", "c", -0.22, "bleed_lag", timing=_timed({"at": 60.0, "delta_sec": 0.1})
    )

    _apply(project, plan)

    (clip,) = project.clips
    assert clip.source_start == pytest.approx(1.22)
    assert clip.source_end == pytest.approx(230.0 + 1.22 - 0.1)
    assert clip.timeline_end == pytest.approx(231.0)
    assert clip.timeline_start == 1.0


def test_positive_base_whole_file_keeps_its_physical_end(tmp_path: Path) -> None:
    project = _lane(tmp_path)
    plan = ClipAlignPlan("t", "c", 0.5, "bleed_lag", timing=_timed({"at": 100.0, "delta_sec": 0.2}))

    _apply(project, plan)

    (clip,) = project.clips
    assert (clip.source_start, clip.timeline_start) == (0.0, 0.5)
    assert clip.source_end == 240.0
    assert clip.timeline_end == pytest.approx(240.7)
    last_start, last_end, last_timeline = clip.virtual_pieces()[-1]
    assert last_end == 240.0
    assert last_timeline + last_end - last_start == pytest.approx(clip.timeline_end)


def test_positive_base_whole_file_drops_a_step_past_media_end(tmp_path: Path) -> None:
    project = _lane(tmp_path)
    plan = ClipAlignPlan(
        "t",
        "c",
        0.5,
        "bleed_lag",
        timing=_timed(
            {"at": 100.0, "delta_sec": 0.2},
            {"at": 239.98, "delta_sec": -0.1, "quiet": {"start_s": 239.85, "end_s": 240.1}},
        ),
    )

    assert _apply(project, plan) == 1

    (clip,) = project.clips
    assert clip.timing is not None
    assert [step.at for step in clip.timing.steps] == [100.0]
    assert clip.source_end == 240.0
    assert clip.timeline_end == pytest.approx(240.7)


@pytest.mark.parametrize(
    ("source_start", "source_end"),
    [(0.0, 230.0), (0.0, 239.96), (0.04, 240.0)],
    ids=["tail-trim", "legacy-shortened-tail", "small-head-trim"],
)
def test_positive_base_preserves_a_shortened_clip_window(
    tmp_path: Path, source_start: float, source_end: float
) -> None:
    project = _lane(tmp_path, _clip(source_start, source_end))
    timeline_end = project.clips[0].timeline_end
    plan = ClipAlignPlan("t", "c", 0.5, "bleed_lag", timing=_timed({"at": 100.0, "delta_sec": 0.2}))

    assert _apply(project, plan) == 1

    (clip,) = project.clips
    assert clip.timeline_end == pytest.approx(timeline_end)
    assert clip.source_end == pytest.approx(timeline_end - 0.7)


@pytest.mark.parametrize("delta", [-0.08, 0.08], ids=["skip", "hole"])
def test_positive_base_whole_file_keeps_its_map_on_a_rerun(tmp_path: Path, delta: float) -> None:
    project = _lane(tmp_path)
    lane = LagSteps(
        (_segment(0.0, 0.14), _segment(100.0, 0.14 + delta, (98.0, 102.0))),
        step_cost=0.5,
    )
    base = ClipAlignPlan("t", "c", 0.0, "hold")
    settings = LatencySettings()

    first = _piecewise_plan(base, project.clips[0], lane, 0.0, settings, media_dur=240.0)
    assert _apply(project, first) == 1
    saved = project.clips[0].model_copy(deep=True)

    again = _piecewise_plan(base, project.clips[0], lane, 0.0, settings, media_dur=240.0)
    assert again.method == "bleed_lag_kept"
    assert _apply(project, again) == 1

    assert project.clips[0] == saved
    assert saved.source_end == 240.0
    assert saved.timeline_end == pytest.approx(240.14 + delta)


def test_positive_base_whole_file_rolls_back_a_new_same_source_overlap(tmp_path: Path) -> None:
    project = _lane(tmp_path)
    project.tracks.append(
        Track(
            id="other",
            label="Other",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/t.wav", duration_sec=240.0),
        )
    )
    project.clips.append(
        Clip(
            id="other", track_id="other", source_start=239.5, source_end=240.0, timeline_start=240.1
        )
    )
    original = project.clips[0].model_copy(deep=True)
    plan = ClipAlignPlan("t", "c", 0.5, "bleed_lag", timing=_timed({"at": 100.0, "delta_sec": 0.2}))

    assert _apply(project, plan) == 0

    assert project.clips[0] == original
    assert plan.skipped_reason is not None and "would stack" in plan.skipped_reason


def test_apply_folds_a_step_the_slipped_head_passes_into_the_base_shift(tmp_path: Path) -> None:
    project = _lane(tmp_path, _clip(0.0, 240.0, 10.0))
    timing = _timed({"at": 0.1, "delta_sec": 0.2}, {"at": 100.0, "delta_sec": 0.1})
    plan = ClipAlignPlan("t", "c", 9.0, "bleed_lag", timing=timing)

    _apply(project, plan)

    (clip,) = project.clips
    assert clip.timing is not None and [s.at for s in clip.timing.steps] == [100.0]
    assert plan.offset_sec == pytest.approx(9.2)


def test_apply_with_no_timing_clears_it_and_keeps_the_window(tmp_path: Path) -> None:
    timed = _clip(0.12, 240.0, 0.0, timing=_skip_step())
    project = _lane(tmp_path, timed)
    window = timed.timeline_end

    _apply(project, ClipAlignPlan("t", "c", -0.12, "bleed_lag"))

    (clip,) = project.clips
    assert clip.timing is None
    assert clip.timeline_end == pytest.approx(window)
    assert clip.source_start == pytest.approx(0.12)


def test_apply_leaves_a_timed_clip_alone_for_a_plan_that_is_not_bleed_lag(tmp_path: Path) -> None:
    timed = _clip(0.12, 240.0, 0.0, timing=_skip_step())
    project = _lane(tmp_path, timed)
    before = timed.model_dump()

    _apply(project, ClipAlignPlan("t", "c", 0.0, "bleed_lag_kept"))

    assert project.clips[0].model_dump() == before


def test_apply_skips_the_lane_when_the_slip_leaves_no_audio(tmp_path: Path) -> None:
    project = _lane(tmp_path, _clip(0.0, 5.0, 0.0), media=5.0)
    plan = ClipAlignPlan("t", "c", -9.0, "bleed_lag", timing=_timed({"at": 2.0, "delta_sec": 0.1}))

    assert _apply(project, plan) == 0

    assert plan.skipped_reason
    assert project.clips[0].timing is None
    assert project.clips[0].source_end == 5.0


def test_a_timed_rerun_over_the_same_lane_is_kept_and_a_changed_lane_is_not(
    tmp_path: Path,
) -> None:
    segments = (_segment(0.0, -0.12), _segment(182.81, -0.2, (152.5, 213.0)))
    lane = LagSteps(segments=segments, step_cost=0.5)
    settings = LatencySettings()
    base = ClipAlignPlan("t", "c", 0.0, "hold")
    first = _piecewise_plan(base, _clip(), lane, 0.0, settings)
    clip = _clip(0.12, 240.0, 0.0, timing=first.timing)

    again = _piecewise_plan(base, clip, lane, 0.0, settings)
    moved = _piecewise_plan(
        base,
        clip,
        LagSteps((segments[0], _segment(182.81, -0.3, (152.5, 213.0))), 0.5),
        0.0,
        settings,
    )

    assert (first.method, again.method, moved.method) == (
        "bleed_lag",
        "bleed_lag_kept",
        "bleed_lag",
    )
    assert again.offset_sec == pytest.approx(-0.12)


@pytest.mark.parametrize(
    ("quiet_end", "second_shift", "media_dur", "expected_steps", "expected_source_end"),
    [
        (10.22, -0.29, 20.0, [4.96, 10.15], 10.29),
        (10.32, -0.29, 20.0, [4.96], 10.33),
        (10.22, -0.39, 10.35, [4.96], 10.33),
    ],
    ids=["quiet-span-exposed-by-slip", "quiet-span-still-outside", "file-tail-clamps-new-map"],
)
def test_a_timed_clip_slip_is_stable_on_an_unchanged_rerun(
    tmp_path: Path,
    quiet_end: float,
    second_shift: float,
    media_dur: float,
    expected_steps: list[float],
    expected_source_end: float,
) -> None:
    project = _lane(tmp_path, _clip(0.0, 10.0), media=media_dur)
    lane = LagSteps(
        (
            _segment(0.0, -0.25),
            _segment(5.0, -0.33, (4.9, 5.1)),
            _segment(10.13, second_shift, (10.04, quiet_end)),
        ),
        step_cost=0.5,
    )
    base = ClipAlignPlan("t", "c", 0.0, "hold")
    settings = LatencySettings()

    first = _piecewise_plan(base, project.clips[0], lane, 0.0, settings, media_dur=media_dur)
    assert _apply(project, first) == 1
    placed = project.clips[0].model_copy(deep=True)

    again = _piecewise_plan(base, project.clips[0], lane, 0.0, settings, media_dur=media_dur)
    assert _apply(project, again) == 1

    assert project.clips[0] == placed
    assert placed.timing is not None
    assert [step.at for step in placed.timing.steps] == pytest.approx(expected_steps)
    assert placed.source_start == pytest.approx(0.25)
    assert placed.source_end == pytest.approx(expected_source_end)
    assert placed.timeline_start == 0.0
    assert placed.timeline_end == pytest.approx(10.0)


def _recorded_method(project: EpisodeProject) -> str:
    return next(iter((project.meta.ingest_alignment or {}).values())).align_method


def _placed_by(tmp_path: Path, method: str, *, timed: bool = False) -> EpisodeProject:
    project = _lane(tmp_path)
    plan = ClipAlignPlan("t", "c", -0.12, method, timing=_skip_step() if timed else None)
    assert _apply(project, plan) == 1
    return project


def test_a_kept_plan_at_a_recorded_bleed_lag_placement_is_relabelled_bleed_lag(
    tmp_path: Path,
) -> None:
    project = _placed_by(tmp_path, "bleed_lag")
    (clip,) = project.clips
    before = clip.model_dump()
    plan = ClipAlignPlan("t", "c", -0.12, "bleed_lag_kept", detail="within the deadband")

    assert _apply(project, plan) == 1

    assert (plan.method, plan.offset_sec, plan.timing) == ("bleed_lag", -0.12, None)
    assert project.clips[0].model_dump() == before
    assert _recorded_method(project) == "bleed_lag"


def test_a_relabelled_kept_plan_leaves_a_timed_clip_as_it_is(
    tmp_path: Path,
) -> None:
    project = _placed_by(tmp_path, "bleed_lag", timed=True)
    before = project.clips[0].model_dump()
    plan = ClipAlignPlan("t", "c", 0.0, "bleed_lag_kept")

    _apply(project, plan)

    (clip,) = project.clips
    assert plan.method == "bleed_lag"
    assert clip.model_dump() == before
    assert clip.timing is not None
    assert plan.timing == clip.timing and plan.timing is not clip.timing


def test_a_kept_plan_stays_kept_at_a_record_another_method_made(tmp_path: Path) -> None:
    project = _placed_by(tmp_path, "bleed")
    before = project.clips[0].model_dump()
    plan = ClipAlignPlan("t", "c", -0.12, "bleed_lag_kept")

    _apply(project, plan)

    assert plan.method == "bleed_lag_kept"
    assert project.clips[0].model_dump() == before


def test_a_kept_plan_off_its_recorded_placement_keeps_a_bleed_lag_record_and_label(
    tmp_path: Path,
) -> None:
    project = _placed_by(tmp_path, "bleed_lag")
    project.clips[0].timeline_start += 0.5
    plan = ClipAlignPlan("t", "c", -0.12, "bleed_lag_kept")

    _apply(project, plan)

    assert plan.method == "bleed_lag"
    assert _recorded_method(project) == "bleed_lag"


def test_a_kept_plan_with_a_skipped_reason_is_not_relabelled(tmp_path: Path) -> None:
    project = _placed_by(tmp_path, "bleed_lag")
    plan = ClipAlignPlan(
        "t",
        "c",
        -0.12,
        "bleed_lag_kept",
        skipped_reason="timing map unusable; track left unchanged",
    )

    _apply(project, plan)

    assert plan.method == "bleed_lag_kept"


def test_a_hold_plan_at_a_recorded_bleed_lag_placement_is_relabelled_with_its_offset(
    tmp_path: Path,
) -> None:
    project = _placed_by(tmp_path, "bleed_lag")
    before = project.clips[0].model_dump()
    plan = ClipAlignPlan("t", "c", 0.0, "hold")

    _apply(project, plan)

    assert (plan.method, plan.offset_sec, plan.timing) == ("bleed_lag", -0.12, None)
    assert project.clips[0].model_dump() == before
    assert _recorded_method(project) == "bleed_lag"


def test_a_hold_plan_over_a_timed_clip_is_not_relabelled(tmp_path: Path) -> None:
    project = _placed_by(tmp_path, "bleed_lag", timed=True)
    plan = ClipAlignPlan("t", "c", 0.0, "hold")

    _apply(project, plan)

    assert (plan.method, plan.offset_sec) == ("hold", 0.0)


def test_a_manual_plan_stays_manual_at_a_recorded_bleed_lag_placement(tmp_path: Path) -> None:
    project = _placed_by(tmp_path, "bleed_lag")
    plan = ClipAlignPlan("t", "c", 0.0, "manual")

    _apply(project, plan)

    assert plan.method == "manual"
    assert _recorded_method(project) == "bleed_lag"


def test_a_hold_plan_carrying_a_candidate_stays_hold(tmp_path: Path) -> None:
    project = _placed_by(tmp_path, "bleed_lag")
    plan = ClipAlignPlan("t", "c", 0.0, "hold", candidate_offset_sec=0.3)

    _apply(project, plan)

    assert (plan.method, plan.offset_sec) == ("hold", 0.0)


def test_a_hold_plan_moved_off_its_recorded_bleed_lag_placement_keeps_a_bleed_lag_record_and_label(
    tmp_path: Path,
) -> None:
    project = _placed_by(tmp_path, "bleed_lag")
    project.clips[0].timeline_start += 0.5
    plan = ClipAlignPlan("t", "c", 0.0, "hold")

    _apply(project, plan)

    assert (plan.method, plan.offset_sec) == ("bleed_lag", pytest.approx(0.38))
    assert _recorded_method(project) == "bleed_lag"


def test_a_legacy_piece_whose_edge_cuts_the_quiet_span_gets_no_timing() -> None:
    segments = [_segment(0.0, -0.12), _segment(182.81, -0.2, (152.5, 213.0))]

    left, right = _clip(0.12, 182.65, 0.0), _clip(182.85, 240.0, 182.65)

    assert [_timing_for(piece, segments, "")[0] for piece in (left, right)] == [None, None]


def test_a_step_exactly_at_the_slipped_start_folds_into_the_base_shift() -> None:
    out = _timed_range((1.0, 200.0, 0.0), _timed({"at": 1.0, "delta_sec": 0.5}), 0.0)

    assert out is not None and out[3] is None and out[4] == 0.5


def test_a_hole_step_whose_quiet_span_straddles_the_slipped_start_folds_in() -> None:
    timing = _timed({"at": 5.0, "delta_sec": 0.3, "quiet": {"start_s": 4.9, "end_s": 5.2}})

    out = _timed_range((5.1, 200.0, 0.0), timing, 0.0)

    assert out is not None and out[3] is None and out[4] == 0.3


def test_the_final_range_needs_the_minimum_slip_after_the_media_clamp() -> None:
    assert _timed_range((0.0, 240.0, 0.0), _timed({"at": 100.0, "delta_sec": 0.1}), 0.005) is None


def test_a_skipped_lane_keeps_its_plan_and_a_placed_one_gets_a_copy(tmp_path: Path) -> None:
    gone = _lane(tmp_path / "a", _clip(0.0, 5.0, 0.0), media=5.0)
    plan = ClipAlignPlan("t", "c", -9.0, "bleed_lag", timing=_timed({"at": 2.0, "delta_sec": 0.1}))
    original = plan.timing
    _apply(gone, plan)
    assert plan.skipped_reason and plan.timing is original and plan.offset_sec == -9.0

    placed = _lane(tmp_path / "b")
    plan = ClipAlignPlan("t", "c", -0.12, "bleed_lag", timing=_skip_step())
    _apply(placed, plan)
    assert placed.clips[0].timing == plan.timing
    assert placed.clips[0].timing is not plan.timing


def test_a_plan_that_is_not_bleed_lag_leaves_a_timed_clip_alone_whatever_its_offset(
    tmp_path: Path,
) -> None:
    timed = _clip(0.12, 240.0, 0.0, timing=_skip_step())
    project = _lane(tmp_path, timed)
    before = timed.model_dump()
    plan = ClipAlignPlan("t", "c", -0.5, "gap")
    result = AlignResult(plans=[plan])

    assert result.summary().startswith("1 moved (t:-0.50s/gap)")
    assert apply_alignment_plans(project, result, defaults=load_defaults()) == 1

    assert project.clips[0].model_dump() == before
    assert plan.offset_sec == -0.5
    assert "no moves applied" in result.summary()
    assert "kept existing timing for t/c" in result.summary()


def test_alignment_report_distinguishes_a_retained_timed_clip_from_a_moved_sibling(
    tmp_path: Path,
) -> None:
    timed = _clip(0.12, 200.0, 0.0, timing=_skip_step())
    project = _lane(tmp_path, timed)
    sibling = _clip(220.0, 230.0, 220.0).model_copy(update={"id": "sibling"})
    project.clips.append(sibling)
    before = timed.model_dump()
    result = AlignResult(
        plans=[ClipAlignPlan("t", "c", -0.5, "gap"), ClipAlignPlan("t", "sibling", 0.25, "gap")]
    )

    assert apply_alignment_plans(project, result, defaults=load_defaults()) == 2

    assert project.clips[0].model_dump() == before
    assert project.clips[1].source_start == pytest.approx(219.75)
    assert result.summary().startswith("1 moved (t:+0.25s/gap)")
    assert result.summary().endswith("kept existing timing for t/c")


def test_the_lane_shift_is_the_length_weighted_mean_over_the_pieces() -> None:
    clip = _clip(0.0, 240.0, 0.0, timing=_timed({"at": 100.0, "delta_sec": 0.2}))

    assert lane_shift([clip]) == pytest.approx((100.0 * 0.0 + 140.0 * 0.2) / 240.0)
    assert _played_shift(clip) == lane_shift([clip])
    assert _played_shift(_clip(3.0, 9.0, 5.0)) == 2.0


def test_a_lane_that_cannot_be_timed_is_left_where_it_is_with_the_reason() -> None:
    lane = LagSteps(segments=tuple(_chain(MAX_TIMING_STEPS + 1)), step_cost=0.5)
    base = ClipAlignPlan("t", "c", 0.0, "hold")

    plan = _piecewise_plan(base, _clip(0.0, 3000.0), lane, 0.0, LatencySettings())

    assert (plan.method, plan.timing) == ("bleed_lag_kept", None)
    assert plan.skipped_reason and "track left unchanged" in plan.skipped_reason

from __future__ import annotations

import itertools
import random

import pytest
from tests.video_fixtures import (
    CAMERA_ID,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    room_tone_source,
    sync_to,
)

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_remap import (
    remap_review_anchors_for_cuts,
    remap_review_anchors_for_replace,
    shift_review_anchors_for_insert,
)
from podcast_mcp.edits.program_remap import (
    ProgramRemap,
    moved_program,
    new_shot_ids,
    remap_program_for_cut,
    remap_program_for_replace,
    shift_program_for_insert,
)
from podcast_mcp.edits.timeline_moves import CutOut
from podcast_mcp.edits.timeline_ops import (
    copy_segment,
    duplicate_segment,
    insert_gap,
    move_segment,
    paste_segment,
)
from podcast_mcp.engines.camera_frame import CameraFrame, Hole
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditMode, EpisodeProject, Overlay, Program, Shot
from podcast_mcp.models.timeline import ClipMuteRegion
from ripple_helpers import ripple_cut, ripple_cut_spans, trim


def program_of(*shots: Shot, overlays: list[Overlay] | None = None) -> Program:
    return Program(shots=list(shots), overlays=overlays or [])


def shot(shot_id: str, start: float, end: float, cam: str = "cam0", **kw) -> Shot:
    return Shot(id=shot_id, start=start, end=end, cam=cam, **kw)


def spans_of(program: Program) -> list[tuple[str, float, float]]:
    return [(s.id, s.start, s.end) for s in program.shots]


def dual_lane_project(
    program: Program, guest_hole: tuple[float, float] | None = None
) -> EpisodeProject:
    guest = [lane_clip("g1", 0.0, 0.0, 40.0, track_id="track-1")]
    if guest_hole is not None:
        lo, hi = guest_hole
        guest = [
            lane_clip("g1", 0.0, 0.0, lo, track_id="track-1"),
            lane_clip("g2", hi, hi, 40.0, track_id="track-1"),
        ]
    project = lane_project(
        [lane_clip("h1", 0.0, 0.0, 40.0), *guest],
        leads=2,
        shots=list(program.shots),
    )
    project.timeline.program = program
    return project


def test_cut_before_inside_after_and_straddle() -> None:
    program = program_of(
        shot("a", 0.0, 3.0),
        shot("b", 4.5, 5.5),
        shot("c", 7.0, 9.0),
        shot("d", 3.0, 5.0),
        shot("e", 5.0, 8.0),
        shot("f", 2.0, 9.0),
    )
    result = remap_program_for_cut(program, 4.0, 6.0)
    assert spans_of(result.program) == [
        ("a", 0.0, 3.0),
        ("c", 5.0, 7.0),
        ("d", 3.0, 4.0),
        ("e", 4.0, 6.0),
        ("f", 2.0, 7.0),
    ]
    assert result.dropped_shots == ("b",)


def test_remap_keeps_ids_cameras_pins_and_review_flags() -> None:
    program = program_of(
        shot("a", 6.0, 9.0, "cam2", source="pinned", reviewed=True, reason="r"),
        overlays=[Overlay(id="o", kind="still", start=6.0, end=9.0, ref="raw/x.png", z=2)],
    )
    moved = remap_program_for_cut(program, 4.0, 6.0).program
    assert moved.shots[0].model_dump() == {
        **program.shots[0].model_dump(),
        "start": 4.0,
        "end": 7.0,
    }
    assert moved.overlays[0].model_dump() == {
        **program.overlays[0].model_dump(),
        "start": 4.0,
        "end": 7.0,
    }


def test_remap_never_mutates_the_program_it_was_given() -> None:
    program = program_of(shot("a", 0.0, 10.0), shot("b", 10.0, 20.0))
    before = program.model_dump_json()
    remap_program_for_cut(program, 4.0, 6.0)
    shift_program_for_insert(program, 4.0, 2.0)
    remap_program_for_replace(program, 4.0, 6.0, 1.0)
    assert program.model_dump_json() == before


def test_a_no_op_remap_is_idempotent() -> None:
    program = program_of(shot("a", 0.0, 10.0), shot("b", 10.0, 20.0))
    assert remap_program_for_cut(program, 5.0, 5.0).program == program
    assert shift_program_for_insert(program, 5.0, 0.0).program == program
    assert remap_program_for_replace(program, 5.0, 6.0, 1.0).program == program
    assert remap_program_for_cut(program, 30.0, 31.0) == ProgramRemap(program)


def test_insert_at_an_abutting_boundary_extends_the_earlier_shot() -> None:
    program = program_of(shot("a", 0.0, 4.0), shot("b", 4.0, 8.0))
    assert spans_of(shift_program_for_insert(program, 4.0, 2.0).program) == [
        ("a", 0.0, 6.0),
        ("b", 6.0, 10.0),
    ]
    gap = program_of(shot("a", 0.0, 4.0), shot("b", 5.0, 8.0))
    assert spans_of(shift_program_for_insert(gap, 4.0, 2.0).program) == [
        ("a", 0.0, 4.0),
        ("b", 7.0, 10.0),
    ]


def test_insert_then_the_inverse_pad_close_restores_the_shots() -> None:
    program = program_of(shot("a", 0.0, 4.0), shot("b", 4.0, 8.0))
    opened = shift_program_for_insert(program, 4.0, 2.0).program
    closed = shift_program_for_insert(opened, 6.0, -2.0).program
    assert spans_of(closed) == spans_of(program)


def hole_picture(project: EpisodeProject, t: float) -> CameraFrame | Hole:
    return SessionTimeline(project).camera_frame_at(CAMERA_ID, t)


def test_hole_on_one_lane_moves_the_program_by_time_alone() -> None:
    program = program_of(shot("a", 0.0, 6.0), shot("b", 6.0, 12.0), shot("c", 12.0, 30.0))
    solid = dual_lane_project(program)
    holed = dual_lane_project(program, guest_hole=(8.0, 11.0))
    ripple_cut(solid, 5.0, 7.0, use_inaudible_opt=False)
    ripple_cut(holed, 5.0, 7.0, use_inaudible_opt=False)
    expected = [("a", 0.0, 5.0), ("b", 5.0, 10.0), ("c", 10.0, 28.0)]
    assert spans_of(solid.timeline.program) == expected
    assert spans_of(holed.timeline.program) == expected
    assert solid.timeline.program == holed.timeline.program


def test_pad_equal_to_the_cut_leaves_the_program_and_the_picture_as_they_were() -> None:
    program = program_of(shot("a", 0.0, 6.0), shot("b", 6.0, 20.0))
    project = dual_lane_project(program)
    project.sources.append(room_tone_source())
    before = project.timeline.program.model_dump_json()
    ripple_cut(project, 4.0, 6.0, use_inaudible_opt=False)
    insert_gap(project, 4.0, 2.0, defaults=load_defaults(), shift_anchors=True)
    assert project.timeline.program.model_dump_json() == before
    host = sorted(
        (c for c in project.clips if c.track_id == "track-0"), key=lambda c: c.timeline_start
    )
    project.timeline.clips.append(lane_clip("pad", 4.0, 0.0, 2.0, source_id="room-tone-track-0"))
    assert [(c.timeline_start, c.timeline_end) for c in host] == [(0.0, 4.0), (6.0, 40.0)]
    found = hole_picture(project, 5.0)
    assert isinstance(found, CameraFrame)
    assert found.how == "continuity"
    assert found.pts_sec == pytest.approx(7.0)


def test_pad_shorter_than_the_cut_shifts_the_later_shots_and_cuts_the_picture() -> None:
    program = program_of(shot("a", 0.0, 6.0), shot("b", 6.0, 20.0))
    project = dual_lane_project(program)
    project.sources.append(room_tone_source())
    ripple_cut(project, 4.0, 6.0, use_inaudible_opt=False)
    insert_gap(project, 4.0, 0.4, defaults=load_defaults(), shift_anchors=True)
    assert spans_of(project.timeline.program) == [("a", 0.0, 4.4), ("b", 4.4, 18.4)]
    project.timeline.clips.append(lane_clip("pad", 4.0, 0.0, 0.4, source_id="room-tone-track-0"))
    held = hole_picture(project, 4.2)
    assert isinstance(held, CameraFrame)
    assert held.how == "hold"
    after = hole_picture(project, 4.4)
    assert isinstance(after, CameraFrame)
    assert after.seam


def test_mute_changes_no_time_and_keeps_the_program_and_the_picture() -> None:
    program = program_of(shot("a", 0.0, 20.0, source="pinned", reviewed=True))
    project = dual_lane_project(program)
    before = project.timeline.program.model_dump_json()
    plain = hole_picture(project, 10.0)
    host = next(c for c in project.clips if c.track_id == "track-0")
    assert add_source_mute(host, ClipMuteRegion(start_s=8.0, end_s=12.0))
    project.timeline.tracks[0].muted = True
    remap_review_anchors_for_cuts(project, [])
    assert project.timeline.program.model_dump_json() == before
    assert hole_picture(project, 10.0) == plain


@pytest.mark.parametrize("hole", [0.3, 0.5, 0.8])
def test_gap_punch_changes_no_program_and_keeps_the_picture_rolling(hole: float) -> None:
    program = program_of(shot("a", 0.0, 12.0), shot("b", 12.0, 30.0))
    project = dual_lane_project(program)
    project.timeline.clips[:] = [
        lane_clip("h1", 0.0, 0.0, 10.0),
        lane_clip("h2", 10.0 + hole, 10.0 + hole, 40.0),
        *[c for c in project.clips if c.track_id == "track-1"],
    ]
    before = project.timeline.program.model_dump_json()
    trim(project, "h1", "out", 10.0 - 0.1, EditMode.GAP)
    assert project.timeline.program.model_dump_json() == before
    found = hole_picture(project, 10.0 + hole / 2)
    assert isinstance(found, CameraFrame)
    assert found.how == "continuity"
    assert found.pts_sec == pytest.approx(10.0 + hole / 2 + 2.0)


def test_ripple_cut_hook_remaps_a_multi_span_cut_right_to_left() -> None:
    program = program_of(shot("a", 0.0, 10.0), shot("b", 10.0, 20.0), shot("c", 20.0, 30.0))
    project = dual_lane_project(program)
    ripple_cut_spans(project, [(3.0, 4.0), (10.0, 11.0)], use_inaudible_opt=False)
    assert spans_of(project.timeline.program) == [
        ("a", 0.0, 9.0),
        ("b", 9.0, 18.0),
        ("c", 18.0, 28.0),
    ]


def test_trim_ripple_hook_remaps_the_program() -> None:
    program = program_of(shot("a", 0.0, 20.0), shot("b", 20.0, 40.0))
    project = dual_lane_project(program)
    trim(project, "h1", "out", 30.0, EditMode.RIPPLE)
    assert spans_of(project.timeline.program) == [("a", 0.0, 20.0), ("b", 20.0, 30.0)]


def test_insert_gap_hook_shifts_the_program_only_when_anchors_follow() -> None:
    program = program_of(shot("a", 0.0, 10.0), shot("b", 10.0, 20.0))
    kept = dual_lane_project(program)
    insert_gap(kept, 10.0, 3.0, defaults=load_defaults())
    assert spans_of(kept.timeline.program) == [("a", 0.0, 10.0), ("b", 10.0, 20.0)]
    shifted = dual_lane_project(program)
    insert_gap(shifted, 10.0, 3.0, defaults=load_defaults(), shift_anchors=True)
    assert spans_of(shifted.timeline.program) == [("a", 0.0, 13.0), ("b", 13.0, 23.0)]


def test_choke_points_move_the_program_for_insert_and_replace() -> None:
    program = program_of(shot("a", 0.0, 10.0), shot("b", 10.0, 20.0))
    project = dual_lane_project(program)
    shift_review_anchors_for_insert(project, 10.0, 2.0)
    assert spans_of(project.timeline.program) == [("a", 0.0, 12.0), ("b", 12.0, 22.0)]
    remap_review_anchors_for_replace(project, 4.0, 6.0, 1.0)
    assert spans_of(project.timeline.program) == [("a", 0.0, 11.0), ("b", 11.0, 21.0)]


def test_move_segment_takes_the_shots_inside_it_along() -> None:
    program = program_of(shot("a", 0.0, 10.0), shot("b", 10.0, 20.0), shot("c", 20.0, 30.0))
    project = dual_lane_project(program)
    move_segment(project, 10.0, 20.0, 25.0, defaults=load_defaults())
    *kept, (split_off, *rest) = spans_of(project.timeline.program)
    assert kept == [("a", 0.0, 10.0), ("c", 10.0, 15.0), ("b", 15.0, 25.0)]
    assert split_off not in {"a", "b", "c"}
    assert rest == [25.0, 30.0]


def _picture(program: Program, at: float) -> str | None:
    return next((s.cam for s in program.shots if s.start <= at < s.end), None)


@pytest.mark.parametrize("to", [2.0, 5.0, 27.0, 30.0])
def test_a_move_changes_the_picture_of_no_moment(to: float) -> None:
    cameras = [("a", 0.0, 6.0), ("b", 6.0, 12.0), ("c", 14.0, 18.0), ("a", 18.0, 26.0)]
    shots = [shot(f"s{n}", lo, hi, cam=cam) for n, (cam, lo, hi) in enumerate(cameras)]
    before = program_of(*shots)
    project = dual_lane_project(before)
    move_segment(project, 10.0, 20.0, to, defaults=load_defaults())
    after = project.timeline.program

    at = to if to < 10.0 else to - 10.0  # where it lands, without it
    for tick in range(5, 260, 10):
        was = tick / 10
        rest = was if was < 10.0 else was - 10.0
        now = at + was - 10.0 if 10.0 <= was < 20.0 else rest + (10.0 if rest >= at else 0.0)
        assert _picture(after, now) == _picture(before, was), (was, now)
    assert len({s.id for s in after.shots}) == len(after.shots)
    ordered = [(s.start, s.end) for s in after.shots]
    assert all(end <= start for (_, end), (start, _) in itertools.pairwise(ordered))


def test_a_short_shot_that_ends_where_a_part_lands_stays() -> None:
    shots = [shot("a", 0.0, 4.9), shot("pin", 4.9, 5.0, cam="b"), shot("c", 5.0, 40.0)]
    project = dual_lane_project(program_of(*shots))
    move_segment(project, 10.0, 20.0, 5.0, defaults=load_defaults())
    assert ("pin", 4.9, 5.0) in spans_of(project.timeline.program)


@pytest.mark.parametrize("to", [5.0, 30.0])
def test_a_move_leaves_no_flash_of_the_shot_that_led_into_a_word(to: float) -> None:
    lead = 0.12  # each shot begins this much before the word that the move goes by
    words = [0.0, 5.0, 10.0, 20.0, 30.0, 40.0]
    shots = [
        shot(f"s{n}", max(0.0, lo - lead), hi - lead, cam="ab"[n % 2], source="pinned")
        for n, (lo, hi) in enumerate(itertools.pairwise(words))
    ]
    project = dual_lane_project(program_of(*shots))
    move_segment(project, 10.0, 20.0, to, defaults=load_defaults())
    after = project.timeline.program.shots
    assert min(s.end - s.start for s in after) > 4.0
    assert all(b.start == pytest.approx(a.end) for a, b in itertools.pairwise(after))


def title(overlay_id: str, start: float, end: float, z: int = 0) -> Overlay:
    return Overlay(id=overlay_id, kind="lower_third", ref="host", start=start, end=end, z=z)


@pytest.mark.parametrize(("to", "at"), [(25.0, 17.0), (2.0, 4.0)])
def test_move_segment_takes_the_overlays_inside_it_along(to: float, at: float) -> None:
    whole = [title("ana", 12.0, 14.0), title("pic", 10.0, 20.0, z=1)]
    project = dual_lane_project(program_of(overlays=whole))
    move_segment(project, 10.0, 20.0, to, defaults=load_defaults())
    moved = project.timeline.program.overlays
    assert [(o.id, o.start, o.end, o.z) for o in moved] == [
        ("ana", at, at + 2.0, 0),
        ("pic", at - 2.0, at + 8.0, 1),
    ]


def test_a_moved_overlay_may_end_a_hair_past_the_segment() -> None:
    project = dual_lane_project(program_of(overlays=[title("ana", 9.9996, 20.0004)]))
    move_segment(project, 10.0, 20.0, 25.0, defaults=load_defaults())
    assert [(o.id, o.start, o.end) for o in project.timeline.program.overlays] == [
        ("ana", 15.0, 25.0)
    ]


def test_moved_overlays_keep_which_one_covers_the_other() -> None:
    low, high = title("low", 12.0, 16.0, z=1), title("high", 12.0, 14.0, z=2)
    project = dual_lane_project(program_of(overlays=[low, high, title("there", 22.0, 28.0, z=1)]))
    move_segment(project, 10.0, 20.0, 25.0, defaults=load_defaults())
    assert {o.id: o.z for o in project.timeline.program.overlays} == {
        "there": 1,
        "low": 2,
        "high": 3,
    }


def test_an_overlay_partly_in_a_moved_segment_stays_and_loses_that_part() -> None:
    project = dual_lane_project(program_of(overlays=[title("bo", 8.0, 12.0)]))
    move_segment(project, 10.0, 20.0, 30.0, defaults=load_defaults())
    assert [(o.start, o.end) for o in project.timeline.program.overlays] == [(8.0, 10.0)]


def test_a_moved_overlay_takes_a_free_row_where_another_one_goes_on() -> None:
    project = dual_lane_project(
        program_of(overlays=[title("ana", 12.0, 14.0), title("long", 22.0, 28.0)])
    )
    move_segment(project, 10.0, 20.0, 25.0, defaults=load_defaults())
    assert [(o.id, o.start, o.end, o.z) for o in project.timeline.program.overlays] == [
        ("long", 12.0, 28.0, 0),
        ("ana", 17.0, 19.0, 1),
    ]


def test_a_duplicate_a_paste_and_a_trim_that_adds_time_shift_the_program() -> None:
    program = program_of(shot("a", 0.0, 10.0), shot("b", 10.0, 20.0))
    duplicated = dual_lane_project(program)
    duplicate_segment(duplicated, 2.0, 4.0, 10.0, defaults=load_defaults())
    pasted = dual_lane_project(program)
    extracts = copy_segment(pasted, 2.0, 4.0)["extracts"]
    paste_segment(pasted, 10.0, 2.0, extracts, mode=EditMode.RIPPLE, defaults=load_defaults())
    for project in (duplicated, pasted):
        assert spans_of(project.timeline.program) == [("a", 0.0, 12.0), ("b", 12.0, 22.0)]
    trimmed = dual_lane_project(program)
    trim(trimmed, "h1", "in", 5.0, EditMode.RIPPLE)
    trim(trimmed, "h1", "in", 3.0, EditMode.RIPPLE)
    assert spans_of(trimmed.timeline.program) == [("a", 2.0, 7.0), ("b", 7.0, 17.0)]


def test_an_empty_program_is_left_untouched_by_every_hook() -> None:
    project = dual_lane_project(Program())
    before = project.timeline.program
    ripple_cut(project, 5.0, 7.0, use_inaudible_opt=False)
    shift_review_anchors_for_insert(project, 5.0, 2.0)
    remap_review_anchors_for_replace(project, 5.0, 6.0, 1.0)
    assert project.timeline.program is before


def test_every_cut_keeps_the_program_inside_the_invariants() -> None:
    from podcast_mcp.project.invariants import project_invariant_violations

    camera, sources = make_camera("cam0", [media_file("cam0-m0", sync_to("cam0-m0"))])
    project = lane_project(
        [lane_clip("h1", 0.0, 0.0, 40.0)],
        cameras=[(camera, sources)],
        shots=[shot("a", 0.0, 10.0), shot("b", 10.0, 20.0), shot("c", 20.0, 30.0)],
    )
    ripple_cut(project, 8.0, 12.0, use_inaudible_opt=False)
    assert not project_invariant_violations(project)
    assert spans_of(project.timeline.program) == [
        ("a", 0.0, 8.0),
        ("b", 8.0, 16.0),
        ("c", 16.0, 26.0),
    ]


def test_new_shots_get_ids_that_none_had_before() -> None:
    shots = [shot("shot-0001", 0.0, 10.0)]
    first, second, again = (next(new_shot_ids(shots)) for _ in range(3))
    assert len({"shot-0001", first, second, again}) == 4
    assert first.startswith("shot-")


def _sequential_cutout_program(program: Program, spans: tuple[tuple[float, float], ...]) -> Program:
    ref = program
    for cut_start, cut_end in sorted(spans, key=lambda r: r[0], reverse=True):
        ref = remap_program_for_cut(ref, cut_start, cut_end).program
    return ref


def _assert_program_approx(got: Program, want: Program) -> None:
    assert [s.id for s in got.shots] == [s.id for s in want.shots]
    for g, w in zip(got.shots, want.shots, strict=True):
        assert (g.start, g.end) == pytest.approx((w.start, w.end), abs=1e-12)
    assert [o.id for o in got.overlays] == [o.id for o in want.overlays]
    for g, w in zip(got.overlays, want.overlays, strict=True):
        assert (g.start, g.end) == pytest.approx((w.start, w.end), abs=1e-12)


def test_moved_program_cutout_edge_cases_and_identity() -> None:
    base = program_of(
        shot("a", 0.0, 3.0),
        shot("b", 3.0, 6.0),
        shot("c", 6.0, 10.0),
        overlays=[title("ov1", 2.0, 7.0), title("ov2", 8.0, 9.0)],
    )
    assert moved_program(Program(), CutOut(spans=((1.0, 2.0),))) == Program()
    assert moved_program(base, CutOut(spans=())) is base
    assert moved_program(base, CutOut(spans=((5.0, 5.0), (20.0, 25.0)))) is base

    touching = ((3.0, 5.0), (5.0, 7.0))
    _assert_program_approx(
        moved_program(base, CutOut(spans=touching)),
        _sequential_cutout_program(base, touching),
    )

    overlapping = ((2.0, 5.0), (4.0, 7.0), (4.0, 4.5))
    _assert_program_approx(
        moved_program(base, CutOut(spans=overlapping)),
        _sequential_cutout_program(base, overlapping),
    )

    eps_collapse = program_of(shot("tiny", 4.0, 4.0 + 2e-9), shot("keep", 10.0, 12.0))
    collapse_spans = ((4.0 + 1.5e-9, 8.0),)
    _assert_program_approx(
        moved_program(eps_collapse, CutOut(spans=collapse_spans)),
        _sequential_cutout_program(eps_collapse, collapse_spans),
    )


def test_moved_program_cutout_120_case_fuzz_parity() -> None:
    rng = random.Random(7434)
    for case_idx in range(120):
        n_shots = rng.randint(0, 18)
        n_overlays = rng.randint(0, 8)
        shots = []
        cursor = 0.0
        for i in range(n_shots):
            cursor += rng.choice([0.0, 0.25, 1.5])
            dur = rng.choice([1e-6, 0.1, 0.75, 2.5, 5.0])
            shots.append(shot(f"s{i}", cursor, cursor + dur, cam=f"cam{i % 3}"))
            cursor += dur
        overlays = []
        for i in range(n_overlays):
            start = round(rng.uniform(0.0, max(cursor, 5.0)), 4)
            dur = rng.choice([1e-6, 0.2, 1.5, 4.0])
            overlays.append(title(f"o{i}", start, start + dur, z=i % 3))
        program = program_of(*shots, overlays=overlays)

        mode = case_idx % 4
        raw_spans: list[tuple[float, float]] = []
        if mode == 0:
            # Strictly disjoint + occasional degenerate cut
            pos = 0.0
            for _ in range(rng.randint(1, 10)):
                pos += rng.uniform(0.1, 2.0)
                w = rng.choice([0.0, 0.25, 1.0, 2.5])
                raw_spans.append((pos, pos + w))
                pos += w
            rng.shuffle(raw_spans)
        elif mode == 1:
            # Touching cuts
            pos = round(rng.uniform(0.0, 3.0), 3)
            for _ in range(rng.randint(2, 8)):
                w = rng.uniform(0.2, 2.0)
                raw_spans.append((pos, pos + w))
                pos += w
            rng.shuffle(raw_spans)
        elif mode == 2:
            # Overlapping & duplicate-start cuts
            for _ in range(rng.randint(2, 10)):
                s = round(rng.uniform(0.0, max(cursor, 10.0)), 3)
                w = rng.choice([0.0, 0.3, 1.2, 3.5])
                raw_spans.append((s, s + w))
        else:
            # Boundary / _EPS / zero-clamp cuts
            for s_item in shots[:4]:
                raw_spans.append((s_item.start, s_item.end - 5e-10))
            raw_spans.append((0.0, rng.uniform(0.5, 3.0)))

        spans = tuple(raw_spans)
        got = moved_program(program, CutOut(spans=spans))
        want = _sequential_cutout_program(program, spans)
        _assert_program_approx(got, want)

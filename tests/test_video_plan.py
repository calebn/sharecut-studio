from __future__ import annotations

import math
from dataclasses import replace
from fractions import Fraction
from random import Random

import pytest
from tests.video_fixtures import lane_clip, lane_project, make_camera, media_file, sync_to
from tests.video_plan_cases import (
    GOLDEN_CASES,
    OUTPUT_ID,
    ShotGrid,
    caption_cue,
    plan_project,
    random_project,
    tick_time,
    with_output,
)

from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_captions import CaptionCue
from podcast_mcp.engines.video_plan import (
    TICK_HZ,
    PictureLayer,
    Piece,
    RenderPlan,
    build_render_plan,
    plan_document,
    sample_at,
)
from podcast_mcp.models import Camera, Clip, EpisodeProject, MediaStorage, Shot, SourceRecording
from podcast_mcp.models.editorial import TimelineComment
from podcast_mcp.models.video import FrameBox, Overlay, ProgramOutput
from podcast_mcp.util.coded_error import CodedError
from ripple_helpers import ripple_cut

SEEDS = range(12)


def keys(plan: RenderPlan) -> list[str]:
    return [p.key for p in plan.pieces]


def cut_at(rng: Random, project: EpisodeProject) -> tuple[float, float]:
    start = rng.randint(20 * TICK_HZ, 100 * TICK_HZ)
    length = rng.randint(TICK_HZ // 10, 7 * TICK_HZ // 10)
    return tick_time(start), tick_time(start + length)


def off_grid_cut(rng: Random, grid: str) -> tuple[float, float]:
    if grid == "44k":
        s = rng.randint(20 * 44100, 100 * 44100)
        e = s + rng.randint(4410, 30870)
        return s / 44100, e / 44100
    start = rng.uniform(20.0, 100.0)
    return start, start + rng.uniform(0.1, 0.7)


def jittered_cues(rng: Random) -> list[CaptionCue]:
    return [
        caption_cue(
            i + 1,
            3.0 * i + 0.5 + rng.uniform(0, 0.2),
            3.0 * i + 2.9 + rng.uniform(0, 0.05),
            f"line {i}",
        )
        for i in range(50)
    ]


def lines_of(piece: Piece) -> list[tuple[str, ...]]:
    return [row.lines for row in piece.captions]


def shifted_cues(cues: list[CaptionCue], start: float, end: float) -> list[CaptionCue]:
    moved: list[CaptionCue] = []
    for cue in cues:
        if cue.end_sec <= start:
            moved.append(cue)
        elif cue.start_sec >= end:
            moved.append(
                caption_cue(
                    cue.index, cue.start_sec - (end - start), cue.end_sec - (end - start), cue.text
                )
            )
        else:
            moved.append(
                caption_cue(cue.index, cue.start_sec, cue.end_sec - (end - start), "edited")
            )
    return moved


@pytest.mark.parametrize("seed", SEEDS)
def test_a_one_word_cut_rehashes_at_most_two_pieces(seed: int) -> None:
    rng = Random(seed)
    project = random_project(rng)
    before = build_render_plan(project, OUTPUT_ID)
    start, end = cut_at(rng, project)
    ripple_cut(project, start, end, use_inaudible_opt=False)
    after = build_render_plan(project, OUTPUT_ID)
    later = {p.key for p in before.pieces if p.t_in >= round(end * TICK_HZ)}
    assert later
    assert later <= set(keys(after))
    assert len(set(keys(after)) - set(keys(before))) <= 2


@pytest.mark.parametrize("seed", SEEDS)
def test_with_captions_the_extra_pieces_are_the_ones_whose_captions_changed(seed: int) -> None:
    rng = Random(seed)
    project = random_project(rng)
    cues = [caption_cue(i + 1, 3.0 * i + 0.5, 3.0 * i + 2.9, f"line {i}") for i in range(60)]
    before = build_render_plan(project, OUTPUT_ID, caption_cues=cues, caption_style="s1")
    start, end = cut_at(rng, project)
    ripple_cut(project, start, end, use_inaudible_opt=False)
    after = build_render_plan(
        project, OUTPUT_ID, caption_cues=shifted_cues(cues, start, end), caption_style="s1"
    )
    shift = round(end * TICK_HZ) - round(start * TICK_HZ)
    by_start = {p.t_in: p for p in before.pieces}
    old = set(keys(before))
    at_cut = round(start * TICK_HZ)
    for piece in after.pieces:
        if piece.key in old or piece.t_in <= at_cut < piece.t_out + TICK_HZ:
            continue
        twin = by_start[piece.t_in + shift] if piece.t_in > at_cut else by_start[piece.t_in]
        assert lines_of(twin) != lines_of(piece)


@pytest.mark.parametrize("seed", SEEDS)
def test_reused_pieces_match_a_clean_full_render_frame_by_frame(seed: int) -> None:
    rng = Random(seed)
    project = random_project(rng)
    cues = [caption_cue(i + 1, 3.0 * i + 0.5, 3.0 * i + 2.9, f"line {i}") for i in range(60)]
    before = build_render_plan(project, OUTPUT_ID, caption_cues=cues, caption_style="s1")
    start, end = cut_at(rng, project)
    ripple_cut(project, start, end, use_inaudible_opt=False)
    after = build_render_plan(
        project, OUTPUT_ID, caption_cues=shifted_cues(cues, start, end), caption_style="s1"
    )
    cached = {p.key: p for p in before.pieces}
    reused = [p for p in after.pieces if p.key in cached]
    assert len(reused) >= len(after.pieces) - 4
    for piece in reused:
        old = cached[piece.key]
        assert piece.take <= old.frames
        solo = replace(after, frames=piece.f0 + piece.take, pieces=(replace(old, f0=piece.f0),))
        for n in range(piece.f0, piece.f0 + piece.take):
            assert sample_at(solo, n) == sample_at(after, n)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize(
    ("cut", "grid", "captions"),
    [("44k", "tick", True), ("44k", "frame2997", False), ("float", "float", True)],
)
def test_later_keys_survive_a_cut_off_the_tick_grid(
    seed: int, cut: str, grid: ShotGrid, captions: bool
) -> None:
    rng = Random(seed)
    project = random_project(rng, shot_grid=grid)
    cues = jittered_cues(rng) if captions else []
    before = build_render_plan(project, OUTPUT_ID, caption_cues=cues, caption_style="s1")
    start, end = off_grid_cut(rng, cut)
    ripple_cut(project, start, end, use_inaudible_opt=False)
    after = build_render_plan(
        project, OUTPUT_ID, caption_cues=shifted_cues(cues, start, end), caption_style="s1"
    )
    shift = round(end * TICK_HZ) - round(start * TICK_HZ)
    kept = set(keys(after))
    later = [p for p in before.pieces if p.t_in >= round(end * TICK_HZ)]
    assert later
    for piece in later:
        if piece.key not in kept:
            twin = min(after.pieces, key=lambda p: abs(p.t_in - (piece.t_in - shift)))
            assert lines_of(twin) != lines_of(piece)
    if not captions:
        assert len(kept - set(keys(before))) <= 2


@pytest.mark.parametrize("seed", SEEDS)
def test_every_frame_shows_a_source_frame_within_one_output_frame_of_the_audio(seed: int) -> None:
    plan = build_render_plan(random_project(Random(seed)), OUTPUT_ID)
    half = Fraction(1, 2) / plan.fps
    one = 1 / plan.fps
    tick = Fraction(1, TICK_HZ)
    media_fps = {m.key: m.fps for m in plan.media}
    checked = 0
    for piece in plan.pieces:
        for n in range(piece.f0, piece.f0 + piece.take):
            shown = sample_at(plan, n)["layers"]
            for out, layer in zip(shown, piece.layers, strict=True):
                assert isinstance(layer, PictureLayer)
                scale = layer.step * plan.fps / TICK_HZ
                audio = (
                    Fraction(layer.s_in, TICK_HZ)
                    + (Fraction(n) / plan.fps - Fraction(piece.t_in, TICK_HZ)) * scale
                )
                sampled = Fraction(out["sourceTick"], TICK_HZ)
                assert abs(sampled - audio) <= half * scale + tick
                rate = media_fps[out["mediaKey"]]
                shown_pts = Fraction(math.floor(sampled * rate)) / rate
                assert shown_pts <= audio + one + tick
                assert shown_pts + 1 / rate > audio - one - tick
                checked += 1
    assert checked >= plan.frames


@pytest.mark.parametrize("seed", SEEDS)
def test_pieces_tile_the_output_and_render_enough_frames(seed: int) -> None:
    plan = build_render_plan(random_project(Random(seed)), OUTPUT_ID)
    starts = [p.f0 for p in plan.pieces]
    ends = [p.f0 + p.take for p in plan.pieces]
    assert starts[0] == 0 and ends[-1] == plan.frames
    assert starts[1:] == ends[:-1]
    for piece in plan.pieces[:-1]:
        assert piece.take >= 1 and piece.frames - 2 <= piece.take <= piece.frames
    assert 1 <= plan.pieces[-1].take <= plan.pieces[-1].frames
    for piece in plan.pieces:
        assert abs(Fraction(piece.f0) / plan.fps - Fraction(piece.t_in, TICK_HZ)) <= 1 / (
            2 * plan.fps
        )


def first_frame_on_the_new_clip(seam_tick: int) -> int:
    fps = Fraction(30000, 1001)
    seam = seam_tick / TICK_HZ
    clips = [lane_clip("a", 0.0, 0.0, seam), lane_clip("b", seam, 14.0, 30.0)]
    shots = [Shot(id="s0", start=0.0, end=26.0, cam="cam0")]
    plan = build_render_plan(with_output(lane_project(clips, shots=shots), preset=None), OUTPUT_ID)
    assert plan.fps == fps
    ticks = [sample_at(plan, n)["layers"][0]["sourceTick"] for n in range(295, 310)]
    first = 295 + next(i for i, tick in enumerate(ticks) if tick >= 14 * TICK_HZ)
    assert ticks[first - 1 - 295] < round((seam + 2.0) * TICK_HZ)
    return first


@pytest.mark.parametrize("phase", [0.05 + 0.1 * k for k in range(10)])
def test_a_seam_switches_the_picture_on_the_first_frame_whose_middle_follows_it(
    phase: float,
) -> None:
    fps = Fraction(30000, 1001)
    seam_tick = round((300 + Fraction(phase)) / fps * TICK_HZ)
    first = first_frame_on_the_new_clip(seam_tick)
    seam = Fraction(seam_tick, TICK_HZ)
    assert (Fraction(first) + Fraction(1, 2)) / fps >= seam
    assert (Fraction(first - 1) + Fraction(1, 2)) / fps < seam


def test_a_frame_whose_middle_is_exactly_on_the_seam_belongs_to_the_later_piece() -> None:
    fps = Fraction(30000, 1001)
    seam_tick = 484484
    assert Fraction(seam_tick, TICK_HZ) * fps == 302 + Fraction(1, 2)
    assert first_frame_on_the_new_clip(seam_tick) == 302
    assert first_frame_on_the_new_clip(seam_tick + 1) == 303
    assert first_frame_on_the_new_clip(seam_tick - 1) == 302


def test_a_long_shot_splits_at_each_source_chunk() -> None:
    plan = build_render_plan(plan_project(150.0), OUTPUT_ID)
    layers = [p.layers[0] for p in plan.pieces]
    assert all(isinstance(layer, PictureLayer) for layer in layers)
    assert [layer.chunk for layer in layers if isinstance(layer, PictureLayer)] == [0, 1, 2]


def test_the_hash_ignores_ids_review_flags_gain_mute_and_comments() -> None:
    base = build_render_plan(plan_project(30.0), OUTPUT_ID).plan_hash
    project = plan_project(30.0)
    project.timeline.program.shots[0].id = "renamed"
    project.timeline.program.shots[0].reviewed = True
    project.timeline.clips[0].gain_db = -6.0
    project.timeline.tracks[0].muted = True
    project.review.comments.append(
        TimelineComment(id="c", body="note", author="a", created_at="t", timeline_start=1.0)
    )
    assert build_render_plan(project, OUTPUT_ID).plan_hash == base


def test_framing_captions_and_preset_change_the_hash() -> None:
    base = build_render_plan(plan_project(30.0), OUTPUT_ID)
    framed = plan_project(30.0)
    framed.timeline.program.shots[0].framing = {"16:9": FrameBox(aspect="16:9", zoom=2.0)}
    cue = caption_cue(1, 1.0, 2.0, "hi")
    worded = build_render_plan(plan_project(30.0), OUTPUT_ID, caption_cues=[cue])
    reworded = build_render_plan(
        plan_project(30.0), OUTPUT_ID, caption_cues=[caption_cue(1, 1.0, 2.0, "ho")]
    )
    smaller = plan_project(30.0)
    smaller.timeline.program.outputs[0].preset = "youtube_4k"
    hashes = {
        base.plan_hash,
        build_render_plan(framed, OUTPUT_ID).plan_hash,
        worded.plan_hash,
        reworded.plan_hash,
        build_render_plan(smaller, OUTPUT_ID).plan_hash,
    }
    assert len(hashes) == 5


def test_the_document_is_integers_and_strings_with_its_own_hash() -> None:
    plan = build_render_plan(
        plan_project(30.0), OUTPUT_ID, caption_cues=[caption_cue(1, 1.0, 2.0, "hi")]
    )
    document = plan_document(plan)
    assert document["plan_hash"] == plan.plan_hash

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        else:
            assert type(value) in (int, str)

    walk(document)


def coded(project: EpisodeProject, output_id: str = OUTPUT_ID) -> str:
    with pytest.raises(CodedError) as raised:
        build_render_plan(project, output_id)
    return raised.value.code


def test_refusals_carry_codes() -> None:
    assert coded(plan_project(30.0), "missing") == "output_not_found"
    mismatch = plan_project(30.0)
    mismatch.timeline.program.outputs[0].preset = "social_vertical"
    assert coded(mismatch) == "plan_preset_aspect_mismatch"
    bare = plan_project(30.0)
    bare.sources = [s for s in bare.sources if s.video is None]
    assert coded(bare) == "plan_no_video"
    crowded = plan_project(30.0, cameras=10)
    crowded.timeline.program.shots[0].also = [f"cam{c}" for c in range(1, 10)]
    assert coded(crowded) == "plan_too_many_layers"


def test_output_size_follows_the_dominant_camera_without_a_preset() -> None:
    project = plan_project(30.0)
    project.timeline.program.outputs = [ProgramOutput(id=OUTPUT_ID, aspect="9:16")]
    plan = build_render_plan(project, OUTPUT_ID)
    assert (plan.out_w, plan.out_h) == (1080, 1920)
    assert plan.fps == 30


def test_the_stored_output_fps_is_honored() -> None:
    project = plan_project(10.0)
    project.timeline.program.outputs[0].fps_num = 25
    project.timeline.program.outputs[0].fps_den = 1
    plan = build_render_plan(project, OUTPUT_ID)
    assert plan.fps == 25
    assert plan.frames == 250


def test_a_cut_that_changes_the_dominant_camera_keeps_the_keys() -> None:
    def first_piece(tail_cam: str) -> tuple[Fraction, str]:
        project = plan_project(12.0, cameras=2)
        source = next(s for s in project.sources if s.id == "cam0-m0")
        assert source.video is not None
        source.video = source.video.model_copy(update={"fps_num": 25, "fps_den": 1})
        project.timeline.program.shots = [
            Shot(id="s0", start=0.0, end=5.0, cam="cam0"),
            Shot(id="s1", start=5.0, end=6.0, cam="cam1"),
            Shot(id="s2", start=6.0, end=12.0, cam=tail_cam),
        ]
        plan = build_render_plan(project, OUTPUT_ID)
        return plan.fps, plan.pieces[0].key

    assert first_piece("cam0") == first_piece("cam1")


def test_a_grid_closes_up_when_a_camera_has_no_picture() -> None:
    project = plan_project(40.0, cameras=2)
    project.timeline.program.shots[0].also = ["cam1"]
    short = next(s for s in project.sources if s.id == "cam1-m0")
    assert short.video is not None
    short.video.duration_sec = 22.0
    plan = build_render_plan(project, OUTPUT_ID)
    early = sample_at(plan, 30)["layers"]
    late = sample_at(plan, 900)["layers"]
    assert [layer.get("mediaKey") for layer in early] == ["qfp:fp-cam0-m0", "qfp:fp-cam1-m0"]
    assert [(layer["mediaKey"], layer["dest"], layer["crop"]) for layer in late] == [
        ("qfp:fp-cam0-m0", [0, 0, 1920, 1080], [0, 0, 1920, 1080])
    ]
    assert plan.pieces[-1].layout == "single"


def test_with_no_usable_camera_the_whole_frame_is_a_slate() -> None:
    project = plan_project(10.0)
    project.timeline.cameras[0].media[0].sync[0].confidence = 1.0
    plan = build_render_plan(project, OUTPUT_ID)
    assert sample_at(plan, 5)["layers"] == [
        {"slate": "no_camera", "dest": [0, 0, 1920, 1080], "z": 0}
    ]
    assert plan.media == ()


def test_a_short_gap_holds_the_last_frame() -> None:
    project = plan_project(30.0)
    project.timeline.clips = [
        lane_clip("a", 0.0, 0.0, 10.0),
        lane_clip("b", 10.3, 14.0, 30.0),
    ]
    plan = build_render_plan(project, OUTPUT_ID)
    held = [sample_at(plan, n)["layers"][0]["sourceTick"] for n in (303, 305, 307)]
    assert len(set(held)) == 1
    assert held[0] == pytest.approx(12.0 * TICK_HZ, abs=1)


def test_overlays_show_inside_their_span_with_their_content() -> None:
    project = plan_project(10.0)
    project.timeline.program.overlays = [
        Overlay(id="o", kind="still", start=4.0, end=6.0, ref="card", z=3)
    ]
    plan = build_render_plan(project, OUTPUT_ID, overlay_content={"card": "sha256:abc"})
    assert sample_at(plan, 150)["overlays"] == [
        {"kind": "still", "content": "sha256:abc", "dest": [0, 0, 1920, 1080], "z": 3}
    ]
    assert sample_at(plan, 30)["overlays"] == []


def test_captions_show_while_their_cue_runs() -> None:
    plan = build_render_plan(
        plan_project(10.0), OUTPUT_ID, caption_cues=[caption_cue(1, 1.0, 2.0, "hi there")]
    )
    assert sample_at(plan, 45)["captions"] == [["hi there"]]
    assert sample_at(plan, 75)["captions"] == []


def test_a_bucket_copy_changes_no_media_key() -> None:
    project = plan_project(10.0, cameras=3)
    project.timeline.program.shots[0].also = ["cam1", "cam2"]
    storages = {s.id: s for s in project.sources}
    storages["cam0-m0"].storage = MediaStorage(mode="reference", sha256="ab" * 32, quick_fp="x")
    storages["cam2-m0"].storage = None
    plan = build_render_plan(project, OUTPUT_ID)
    assert [m.key for m in plan.media] == ["qfp:x", "qfp:fp-cam1-m0", "src:cam2-m0"]


def test_a_frame_outside_the_plan_is_refused() -> None:
    plan = build_render_plan(plan_project(10.0), OUTPUT_ID)
    with pytest.raises(CodedError) as raised:
        sample_at(plan, plan.frames)
    assert raised.value.code == "plan_frame_out_of_range"


def test_a_pad_with_equal_offsets_keeps_one_rolling_piece() -> None:
    project, _ = GOLDEN_CASES["pad_continuity"]()
    plan = build_render_plan(project, OUTPUT_ID)
    assert [(p.f0, p.take) for p in plan.pieces] == [(0, plan.frames)]


def at_30_fps(length: float) -> EpisodeProject:
    project = plan_project(length)
    source = next(s for s in project.sources if s.video is not None)
    assert source.video is not None
    source.video = source.video.model_copy(update={"fps_num": 30, "fps_den": 1})
    return project


@pytest.mark.parametrize("seed", [*SEEDS, None])
def test_the_plan_ends_within_one_output_frame_of_the_audio(seed: int | None) -> None:
    project = at_30_fps(10.01) if seed is None else random_project(Random(seed))
    plan = build_render_plan(project, OUTPUT_ID)
    gap = Fraction(plan.frames) / plan.fps - Fraction(timeline_duration_sec(project))
    assert abs(gap) < 1 / plan.fps


def test_a_chunk_edge_next_to_a_shot_edge_makes_no_sliver() -> None:
    project = plan_project(150.0)
    project.timeline.program.shots = [
        Shot(id="s0", start=0.0, end=58.0085, cam="cam0"),
        Shot(id="s1", start=58.0085, end=150.0, cam="cam0"),
    ]
    before = build_render_plan(project, OUTPUT_ID)
    assert all(p.take >= 2 for p in before.pieces)
    start, end = 10.0, 10.0 + 13230 / 44100
    ripple_cut(project, start, end, use_inaudible_opt=False)
    after = build_render_plan(project, OUTPUT_ID)
    later = {p.key for p in before.pieces if p.t_in >= round(end * TICK_HZ)}
    assert later and later <= set(keys(after))


def plan_at_30(
    clips: list[Clip],
    cameras: list[tuple[Camera, list[SourceRecording]]] | None = None,
    end: float = 30.0,
) -> RenderPlan:
    shots = [Shot(id="s0", start=0.0, end=end, cam="cam0")]
    project = lane_project(clips, cameras=cameras, shots=shots)
    return build_render_plan(with_output(project, preset=None, fps=(30, 1)), OUTPUT_ID)


def source_tick(plan: RenderPlan, frame: int) -> int | None:
    return sample_at(plan, frame)["layers"][0].get("sourceTick")


def test_a_clip_starting_one_float_step_after_a_frame_start_shows_on_that_frame() -> None:
    edge = math.nextafter(10.0, 11.0)
    plan = plan_at_30([lane_clip("a", 0.0, 0.0, 5.0), lane_clip("b", edge, 14.0, 30.0)])
    assert source_tick(plan, 299) is None
    assert source_tick(plan, 300) == 16 * TICK_HZ


@pytest.mark.parametrize(
    "seam",
    [10.0, math.nextafter(10.0, 11.0), math.nextafter(10.0, 9.0), 10.0 - 5e-10, 10.0 + 5e-10],
)
def test_a_seam_within_a_float_step_of_a_frame_start_switches_on_that_frame(seam: float) -> None:
    plan = plan_at_30([lane_clip("a", 0.0, 0.0, seam), lane_clip("b", seam, 14.0, 30.0)])
    assert source_tick(plan, 299) == round((Fraction(299, 30) + 2) * TICK_HZ)
    assert source_tick(plan, 300) == 16 * TICK_HZ


def test_a_camera_edge_that_moves_a_float_step_with_the_query_start_still_plans() -> None:
    row = sync_to("m0", offset_sec=-44.95, lip_offset_ms=-20.0)
    cameras = [make_camera("cam0", [media_file("m0", row, duration=17.77)])]
    plan = plan_at_30([lane_clip("c1", 0.0, 0.0, 200.0)], cameras, end=200.0)
    assert [p.f0 for p in plan.pieces] == [0, 1349, 1882]
    assert source_tick(plan, 1348) is None
    assert source_tick(plan, 1349) == 0
    assert source_tick(plan, 1881) is not None
    assert source_tick(plan, 1882) is None

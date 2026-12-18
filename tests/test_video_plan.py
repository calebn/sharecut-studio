from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from random import Random

import pytest
from tests.video_fixtures import lane_clip
from tests.video_plan_cases import (
    GOLDEN_CASES,
    OUTPUT_ID,
    caption_cue,
    plan_project,
    random_project,
    seam_project,
    tick_time,
)

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_captions import CaptionCue
from podcast_mcp.engines.video_plan import (
    TICK_HZ,
    PictureLayer,
    RenderPlan,
    build_render_plan,
    plan_document,
    sample_at,
)
from podcast_mcp.models import EpisodeProject, MediaStorage
from podcast_mcp.models.episode import TimelineComment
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
        assert twin.captions != piece.captions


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
def test_later_keys_survive_sub_tick_shifts(seed: int) -> None:
    rng = Random(seed)
    project = random_project(rng)
    before = build_render_plan(project, OUTPUT_ID)
    offset = rng.uniform(1e-9, 1e-7)
    for clip in project.timeline.clips:
        clip.timeline_start += offset
    for shot in project.timeline.program.shots:
        shot.start += offset
        shot.end += offset
    assert keys(build_render_plan(project, OUTPUT_ID)) == keys(before)


@pytest.mark.parametrize("seed", SEEDS)
def test_every_frame_is_within_half_an_output_frame_of_the_audio(seed: int) -> None:
    project = random_project(Random(seed))
    plan = build_render_plan(project, OUTPUT_ID)
    timeline = SessionTimeline(project)
    camera_of = {f"qfp:fp-{m.source_id}": c.id for c in project.timeline.cameras for m in c.media}
    frame_sec = 1 / plan.fps
    checked = 0
    for piece in plan.pieces:
        for n in range(piece.f0, piece.f0 + piece.take):
            shown = sample_at(plan, n)
            at = max(Fraction(n) / plan.fps, Fraction(piece.t_in, TICK_HZ))
            for layer in shown["layers"]:
                if "mediaKey" not in layer:
                    continue
                expected = timeline.camera_frame_at(camera_of[layer["mediaKey"]], float(at))
                error = Fraction(layer["sourceTick"], TICK_HZ) - Fraction(expected.pts_sec)
                assert abs(error) <= frame_sec / 2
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


def test_the_frame_that_holds_a_seam_shows_the_picture_after_it() -> None:
    plan = build_render_plan(seam_project(), OUTPUT_ID)
    after = sample_at(plan, 300)["layers"][0]
    before = sample_at(plan, 299)["layers"][0]
    assert after["sourceTick"] == 16 * TICK_HZ
    assert before["sourceTick"] == pytest.approx((299 * 1001 / 30000 + 2.0) * TICK_HZ, abs=1)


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
    crowded = plan_project(30.0, cameras=5)
    crowded.timeline.program.shots[0].also = ["cam1", "cam2", "cam3", "cam4"]
    assert coded(crowded) == "plan_too_many_layers"


def test_output_size_follows_the_dominant_camera_without_a_preset() -> None:
    project = plan_project(30.0)
    project.timeline.program.outputs = [ProgramOutput(id=OUTPUT_ID, aspect="9:16")]
    plan = build_render_plan(project, OUTPUT_ID)
    assert (plan.out_w, plan.out_h) == (1080, 1920)
    assert plan.fps == Fraction(30000, 1001)


def test_a_shot_slot_whose_camera_has_no_picture_shows_a_slate() -> None:
    project = plan_project(40.0, cameras=2)
    project.timeline.program.shots[0].also = ["cam1"]
    short = next(s for s in project.sources if s.id == "cam1-m0")
    assert short.video is not None
    short.video.duration_sec = 22.0
    plan = build_render_plan(project, OUTPUT_ID)
    early = sample_at(plan, 30)["layers"]
    late = sample_at(plan, 900)["layers"]
    assert [layer.get("mediaKey") for layer in early] == ["qfp:fp-cam0-m0", "qfp:fp-cam1-m0"]
    assert late[1] == {"slate": "no_camera", "dest": [960, 0, 960, 1080], "z": 1}
    assert plan.pieces[-1].layout == "split_2up"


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


def test_media_keys_prefer_the_content_hash_then_the_quick_fingerprint() -> None:
    project = plan_project(10.0, cameras=3)
    project.timeline.program.shots[0].also = ["cam1", "cam2"]
    storages = {s.id: s for s in project.sources}
    storages["cam0-m0"].storage = MediaStorage(mode="reference", sha256="ab" * 32, quick_fp="x")
    storages["cam2-m0"].storage = None
    plan = build_render_plan(project, OUTPUT_ID)
    assert [m.key for m in plan.media] == ["sha256:" + "ab" * 32, "qfp:fp-cam1-m0", "src:cam2-m0"]


def test_a_frame_outside_the_plan_is_refused() -> None:
    plan = build_render_plan(plan_project(10.0), OUTPUT_ID)
    with pytest.raises(CodedError) as raised:
        sample_at(plan, plan.frames)
    assert raised.value.code == "plan_frame_out_of_range"


def test_a_pad_with_equal_offsets_keeps_one_rolling_piece() -> None:
    project, _ = GOLDEN_CASES["pad_continuity"]()
    plan = build_render_plan(project, OUTPUT_ID)
    assert [(p.f0, p.take) for p in plan.pieces] == [(0, plan.frames)]

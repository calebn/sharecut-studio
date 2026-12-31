from __future__ import annotations

from pathlib import Path
from typing import get_args

import pytest
from tests.video_fixtures import (
    TALK_SEC,
    alike,
    cut_shots,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    sync_to,
    talk_project,
)

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.program_direct import (
    ENGINE_REASON,
    ShotReason,
    _seams,
    _turns,
    direct_full,
    director_config,
    redirect_after_edit,
    switch_count,
)
from podcast_mcp.edits.program_remap import remap_program_for_cut
from podcast_mcp.edits.timeline_ops import move_segment
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import utterance_runs
from podcast_mcp.engines.video_director import direct_episode
from podcast_mcp.engines.video_director_types import AudioSeam, CameraAngle, SpeechTurn, TimeSpan
from podcast_mcp.models import (
    ClipMuteRegion,
    EditMode,
    EpisodeProject,
    FrameBox,
    Program,
    Shot,
    TimelineComment,
    load_project,
    save_project,
)
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_program import apply_program_mode
from ripple_helpers import ripple_cut, ripple_cut_spans, trim

ROOT = Path(__file__).resolve().parents[1]
WINDOW = 12.0
WORD = (450.1, 450.4)


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _saved(root: Path, project: EpisodeProject) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    project.meta.workspace_dir = str(root.resolve())
    return save_project(project)


def _pair(tmp_path: Path, shots: list[Shot] | None = None) -> tuple[Path, Path]:
    return (
        _saved(tmp_path / "auto", talk_project(shots)),
        _saved(tmp_path / "manual", talk_project(shots, enabled=False)),
    )


def _cut(path: Path, start: float, end: float) -> None:
    ProjectWorkspace.open(path).mutate(
        "before cut", "after cut", lambda p: ripple_cut(p, start, end, use_inaudible_opt=False)
    )


def _program(path: Path) -> Program:
    return load_project(path).timeline.program


def _outside(program: Program, lo: float, hi: float) -> list[Shot]:
    return [s for s in program.shots if s.end < lo or s.start > hi]


def _assert_one_window(got: Program, ref: Program, seam: float) -> None:
    lo, hi = seam - WINDOW, seam + WINDOW
    assert _outside(got, lo, hi) == _outside(ref, lo, hi)
    changed = [s for s in got.shots if s not in ref.shots]
    assert changed
    assert all(s.start <= hi and s.end >= lo for s in changed)


def test_an_edit_that_changes_nothing_adds_no_history_entry(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project())
    ws = ProjectWorkspace.open(path)
    ws.mutate("before seed", "after seed", lambda p: None)
    history = load_project(path).history
    entries, head = len(history.entries), history.head_id()

    ws.mutate("before noop", "after noop", lambda p: None)

    def same_shots(project: EpisodeProject) -> None:
        project.timeline.program.shots = [s.model_copy() for s in project.timeline.program.shots]

    ws.mutate("before same", "after same", same_shots)
    history = load_project(path).history
    assert (len(history.entries), history.head_id()) == (entries, head)


def test_a_one_word_cut_re_cuts_only_the_window_around_it(tmp_path: Path) -> None:
    auto, manual = _pair(tmp_path)
    _cut(auto, *WORD)
    _cut(manual, *WORD)
    _assert_one_window(_program(auto), _program(manual), WORD[0])


def test_a_program_hole_far_from_the_cut_stays_empty(tmp_path: Path) -> None:
    shots = cut_shots(0.0, 100.0, 6.0, ("camA", "camB")) + cut_shots(
        130.0, 590.0, 6.0, ("camB", "camA")
    )
    shots = [s.model_copy(update={"id": f"shot-{i + 1:04d}"}) for i, s in enumerate(shots)]
    auto, manual = _pair(tmp_path, shots)
    _cut(auto, *WORD)
    _cut(manual, *WORD)
    got = _program(auto)
    assert not [s for s in got.shots if s.start < 130.0 and s.end > 100.0]
    _assert_one_window(got, _program(manual), WORD[0])


def test_the_cut_and_its_re_cut_are_one_undo_step(tmp_path: Path) -> None:
    auto, manual = _pair(tmp_path)
    before = _program(auto).model_dump_json()
    _cut(auto, *WORD)
    _cut(manual, *WORD)
    after = _program(auto).model_dump_json()
    assert _program(auto).shots != _program(manual).shots

    ProjectWorkspace.open(auto).undo()
    assert _program(auto).model_dump_json() == before
    ProjectWorkspace.open(auto).redo()
    assert _program(auto).model_dump_json() == after


def _ref_recut(path: Path, spans: list[tuple[float, float]]) -> list[Shot]:
    project = load_project(path)
    project.timeline.program.director.enabled = True
    redirect_after_edit(project, spans)
    return alike(project.timeline.program.shots)


def _comment(cid: str, start: float, end: float, *, resolved: bool = False) -> TimelineComment:
    return TimelineComment(
        id=cid,
        body="note",
        author="host",
        created_at="2026-12-01T00:00:00Z",
        timeline_start=start,
        timeline_end=end,
        resolved=resolved,
    )


def test_a_full_direct_and_the_same_cut_are_deterministic(tmp_path: Path) -> None:
    paths = []
    for name in ("one", "two"):
        project = talk_project([])
        direct_full(project)
        paths.append(_saved(tmp_path / name, project))
    assert alike(_program(paths[0]).shots) == alike(_program(paths[1]).shots)
    for path in paths:
        _cut(path, *WORD)
    assert alike(_program(paths[0]).shots) == alike(_program(paths[1]).shots)


def test_a_text_only_fix_leaves_the_program_byte_equal(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project())
    before = _program(path).model_dump_json()

    def retext(project: EpisodeProject) -> None:
        project.transcripts[0].words[5].text = "fixed"

    ProjectWorkspace.open(path).mutate("before fix", "after fix", retext)
    assert load_project(path).transcripts[0].words[5].text == "fixed"
    assert _program(path).model_dump_json() == before


def _locked_layout(*, locked: bool, resolved: bool = False) -> EpisodeProject:
    project = talk_project()
    shots = project.timeline.program.shots
    pin, review = (next(i for i, s in enumerate(shots) if s.start == t) for t in (438, 450))
    if locked:
        shots[pin] = shots[pin].model_copy(
            update={"source": "pinned", "also": ["camA"], "reason": "manual_pin"}
        )
        shots[review] = shots[review].model_copy(update={"reviewed": True})
    if locked or resolved:
        project.review.comments = [_comment("c-1", 457.0, 461.0, resolved=resolved)]
    return project


def test_pinned_reviewed_and_open_comment_shots_never_change(tmp_path: Path) -> None:
    ids = ("shot-0074", "shot-0076", "shot-0077")
    runs = {
        "locked": _locked_layout(locked=True),
        "free": _locked_layout(locked=False),
        "resolved": _locked_layout(locked=False, resolved=True),
        "reference": _locked_layout(locked=True),
    }
    runs["reference"].timeline.program.director.enabled = False
    paths = {name: _saved(tmp_path / name, p) for name, p in runs.items()}
    for path in paths.values():
        _cut(path, *WORD)
    shots = {name: {s.id: s for s in _program(path).shots} for name, path in paths.items()}
    for sid in ids:
        assert shots["locked"][sid] == shots["reference"][sid]
    assert shots["locked"]["shot-0074"].also == ["camA"]
    assert all(shots["free"].get(sid) != shots["reference"][sid] for sid in ids)
    assert alike(_program(paths["resolved"]).shots) == alike(_program(paths["free"]).shots)


def test_a_batch_cut_re_cuts_each_window_in_post_edit_coordinates(tmp_path: Path) -> None:
    spans = [(100.1, 100.4), (300.1, 300.4), (500.1, 500.4)]
    auto, manual = _pair(tmp_path)
    for path in (auto, manual):
        ProjectWorkspace.open(path).mutate(
            "before cut",
            "after cut",
            lambda p: ripple_cut_spans(p, spans, use_inaudible_opt=False),
        )
    seams = [100.1, 299.8, 499.5]
    got, ref = _program(auto), _program(manual)
    outside = [
        s for s in got.shots if all(s.end < t - WINDOW or s.start > t + WINDOW for t in seams)
    ]
    assert outside == [
        s for s in ref.shots if all(s.end < t - WINDOW or s.start > t + WINDOW for t in seams)
    ]
    assert alike(got.shots) == _ref_recut(manual, [(t, t) for t in seams])


def test_a_move_re_cuts_at_its_origin_and_its_destination(tmp_path: Path) -> None:
    auto, manual = _pair(tmp_path)
    for path in (auto, manual):
        ProjectWorkspace.open(path).mutate(
            "before move",
            "after move",
            lambda p: move_segment(p, 200.0, 210.0, 400.0, defaults=load_defaults()),
        )
    got = alike(_program(auto).shots)
    assert got == _ref_recut(manual, [(200.0, 200.0), (390.0, 400.0)])
    assert got != _ref_recut(manual, [(200.0, 200.0)])


def test_a_ripple_trim_re_cuts_from_the_words_it_leaves(tmp_path: Path) -> None:
    auto, manual = _pair(tmp_path)
    for path in (auto, manual):
        ProjectWorkspace.open(path).mutate(
            "before trim", "after trim", lambda p: trim(p, "c0", "out", 520.0, EditMode.RIPPLE)
        )
    got = alike(_program(auto).shots)
    assert got != _program(manual).shots
    assert got == _ref_recut(manual, [(520.0, 520.0)])


def test_manual_mode_edits_equal_the_plain_remap(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    expected = remap_program_for_cut(project.timeline.program, *WORD).program.shots
    path = _saved(tmp_path, project)
    _cut(path, *WORD)
    assert _program(path).shots == expected


def _sweep_turns() -> list[list[SpeechTurn]]:
    talk = [SpeechTurn("t0", 6, 70), SpeechTurn("t1", 70, 76), SpeechTurn("t0", 78, 110)]
    return [talk, [SpeechTurn("t1", 0, 5), *talk]]


def test_every_engine_reason_maps_to_a_gui_code() -> None:
    source = (ROOT / "gui/web/src/video/programSwitchState.ts").read_text()
    rows = [line.strip().strip('",').split("|") for line in source.splitlines() if "|" in line]
    rows = [cols for cols in rows if len(cols) >= 6 and cols[0].isidentifier()]
    assert list(get_args(ShotReason)) == [cols[0] for cols in rows]
    aliases = {cols[6]: cols[0] for cols in rows if len(cols) > 6 and cols[6]}
    aliases.pop("pinned")
    assert aliases == ENGINE_REASON
    a = CameraAngle(
        "a",
        follows_track_id="t0",
        available_spans=(TimeSpan(0, 50), TimeSpan(50.3, 80), TimeSpan(90, 120)),
    )
    b = CameraAngle("b", follows_track_id="t1", available_spans=(TimeSpan(0, 120),))
    w = CameraAngle("w", role="wide", available_spans=(TimeSpan(0, 120),))
    emitted = {
        shot.reason
        for cams in ([a, b, w], [a, b])
        for turns in _sweep_turns()
        for shot in direct_episode(
            duration_sec=130,
            cameras=cams,
            turns=turns,
            seams=[AudioSeam(30.0), AudioSeam(100.0)],
        ).shots
    }
    assert emitted == set(ENGINE_REASON)


def test_a_re_cut_hands_a_new_shot_only_the_crop_of_its_own_camera_there(tmp_path: Path) -> None:
    project = talk_project()
    shots = project.timeline.program.shots
    framed = FrameBox(aspect="16:9", zoom=1.5)
    for i, s in enumerate(shots):
        if 438 <= s.start < 462:
            shots[i] = s.model_copy(update={"also": ["camA"], "framing": {"16:9": framed}})
    before = {s.id: s for s in shots}
    path = _saved(tmp_path, project)
    _cut(path, *WORD)
    after = _program(path).shots
    fresh = [s for s in after if s.id not in before]
    assert fresh
    assert all(s.also == [] for s in fresh)
    for s in fresh:
        lost = {b.cam for b in before.values() if b.framing and b.start < s.end and b.end > s.start}
        assert s.framing in ((None, {"16:9": framed}) if s.cam in lost else (None,)), s
    assert all(before[s.id].cam == s.cam for s in after if s.id in before)
    assert len({s.id for s in after}) == len(after)


def test_a_full_direct_with_nothing_locked_equals_direct_episode() -> None:
    project = talk_project([])
    direct_full(project)
    turns = [
        SpeechTurn(f"track-{i}", run[0].start, run[-1].end)
        for i, transcript in enumerate(project.transcripts)
        for run in (transcript.words[r.start : r.stop] for r in utterance_runs(transcript.words))
    ]
    cams = [
        CameraAngle("camA", follows_track_id="track-0", available_spans=(TimeSpan(0, TALK_SEC),)),
        CameraAngle(
            "camB",
            follows_track_id="track-1",
            available_spans=(TimeSpan(0, TALK_SEC),),
            priority=1,
        ),
    ]
    plan = direct_episode(
        duration_sec=TALK_SEC,
        cameras=cams,
        turns=sorted(turns, key=lambda t: (t.start_sec, t.track_id)),
        config=director_config(project.timeline.program.director),
    )
    expected = [
        (s.start_sec, s.end_sec, s.camera_id, ENGINE_REASON[s.reason])
        for s in plan.shots
        if s.camera_id
    ]
    got = [(s.start, s.end, s.cam, s.reason) for s in project.timeline.program.shots]
    assert got == expected
    assert switch_count(project.timeline.program.shots) == len(expected)


def test_an_unrounded_cut_inside_an_auto_program_saves(tmp_path: Path) -> None:
    project = talk_project([])
    direct_full(project)
    path = _saved(tmp_path, project)
    ws = ProjectWorkspace.open(path)
    ws.mutate(
        "before cut",
        "after cut",
        lambda p: ripple_cut(p, 185.15471006491282, 186.18268217364857, use_inaudible_opt=False),
    )
    assert project_invariant_violations(load_project(path)) == []


def _framed(project: EpisodeProject, lo: float, hi: float, reason: str | None = None) -> None:
    framed = FrameBox(aspect="16:9", zoom=1.5)
    shots = project.timeline.program.shots
    for i, s in enumerate(shots):
        if lo <= s.start < hi:
            shots[i] = s.model_copy(
                update={"also": ["camA"], "framing": {"16:9": framed}, "reason": reason}
            )


def test_a_re_cut_near_the_show_start_does_not_inherit_layout_metadata(tmp_path: Path) -> None:
    auto_project, manual_project = talk_project(), talk_project(enabled=False)
    for project in (auto_project, manual_project):
        _framed(project, 0.0, 40.0, "layout_override")
    auto = _saved(tmp_path / "auto", auto_project)
    manual = _saved(tmp_path / "manual", manual_project)
    _cut(auto, 10.1, 10.4)
    _cut(manual, 10.1, 10.4)
    plain = _program(manual).shots
    changed = [s for s in _program(auto).shots if s not in plain]
    assert changed
    for s in changed:
        assert s.also == [], s.id
        assert s.reason in get_args(ShotReason) and s.reason != "layout_override", s.id


def test_switching_a_framed_program_to_auto_gives_every_auto_shot_a_reason() -> None:
    project = talk_project(enabled=False)
    _framed(project, 0.0, TALK_SEC)
    apply_program_mode(project, "auto")
    auto = [s for s in project.timeline.program.shots if s.source == "auto"]
    assert auto
    assert all(s.reason in get_args(ShotReason) for s in auto)


@pytest.mark.parametrize("late", [0.0, 0.3])
def test_a_cut_that_a_camera_holds_its_last_frame_over_is_still_a_cut(late: float) -> None:
    """10 s were cut out, and the camera's next file begins *late* after that."""
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 10.0), lane_clip("c2", 10.0, 20.0, 30.0)],
        cameras=[
            make_camera(
                "a",
                [
                    media_file("m0", sync_to("m0", offset_sec=0.0), start_pts=0.0, duration=12.0),
                    media_file(
                        "m1", sync_to("m1", offset_sec=-20.0 - late), start_pts=0.0, duration=9.0
                    ),
                ],
            )
        ],
    )
    assert _seams(SessionTimeline(project, frozen=True), project, [], 20.0) == [
        AudioSeam(10.0, kind="cut")
    ]


def _speakers_shown(project: EpisodeProject) -> set[str]:
    """The cameras on somebody for talking, not to break up a long shot."""
    direct_full(project)
    return {s.cam for s in project.timeline.program.shots if s.reason != "monologue_cutaway"}


@pytest.mark.parametrize("silence", ["track", "words", "clip", "no words"])
def test_the_picture_does_not_cut_to_somebody_nobody_hears(silence: str) -> None:
    project = talk_project([])
    assert _speakers_shown(project) == {"camA", "camB"}
    guest = project.transcripts[1]
    if silence == "words":
        for word in guest.words:
            word.ignored = True
    elif silence == "clip":
        project.clips[1].mute_regions = [ClipMuteRegion(start_s=0.0, end_s=TALK_SEC)]
    else:
        project.tracks[1].muted = True
    if silence == "no words":
        project.transcripts = [project.transcripts[0]]

    assert _speakers_shown(project) == {"camA"}


def test_a_muted_cough_ends_no_turn_and_a_muted_start_leads_nowhere() -> None:
    project = talk_project([])
    project.clips[0].mute_regions = [
        ClipMuteRegion(start_s=0.0, end_s=2.0),
        ClipMuteRegion(start_s=3.0, end_s=3.4),
    ]
    whole = _turns(SessionTimeline(talk_project([]), frozen=True), talk_project([]), 0.0, 1e9)
    turns = _turns(SessionTimeline(project, frozen=True), project, 0.0, 1e9)

    assert 1.9 <= turns[0].start_sec <= 2.6
    assert turns[0].first_word_sec == turns[0].start_sec
    assert turns[0].end_sec == whole[0].end_sec
    assert turns[1:] == whole[1:]


def test_with_everybody_muted_the_picture_is_cut_as_without_speech() -> None:
    muted, wordless = talk_project([]), talk_project([])
    for track in muted.tracks:
        track.muted = True
    wordless.transcripts, wordless.tracks = (
        [],
        [t.model_copy(update={"muted": True}) for t in wordless.tracks],
    )
    direct_full(muted)
    direct_full(wordless)

    assert muted.timeline.program.shots
    assert alike(muted.timeline.program.shots) == alike(wordless.timeline.program.shots)

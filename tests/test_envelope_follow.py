"""Volume points go with a clip that is dragged or trimmed on its own; every other one stays."""

from __future__ import annotations

import random

import pytest

from late_view import Show
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import envelope_follow
from podcast_mcp.edits.ducking import plan_ducking
from podcast_mcp.edits.envelope_ripple import level_after, paste_levels
from podcast_mcp.edits.envelopes import apply_envelopes
from podcast_mcp.edits.pending_ops import propose_envelope
from podcast_mcp.edits.ripple import apply_trim_geometry, plan_trim, ripple_remove_clips
from podcast_mcp.edits.timeline_ops import move_clips
from podcast_mcp.engines.duck_dips import as_mix_dips, read_dips, without_settings
from podcast_mcp.engines.ducking import DuckingParams, EnvPoint, plan_envelope
from podcast_mcp.engines.envelope_fades import merge_fades
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EditMode,
    EnvelopePoint,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clipboard import CopiedCurve, CopiedLevels

FADES = merge_fades([], 20.0, 2.0, 3.0).points
OWN = [("a", 0.0, 0.0), ("b", 2.0, 1.0), ("c", 17.0, 1.0), ("d", 20.0, 0.0)]


def _project(*clips: tuple[str, str, float, float]) -> EpisodeProject:
    """Music tracks with clips given as (id, track, start, length)."""
    project = EpisodeProject.create("drag", "/tmp/never-written")
    media = MediaAsset(path="raw/m.wav", duration_sec=400.0)
    project.timeline.tracks = [
        Track(id=t, label=t, role=TrackRole.MUSIC, media=media) for t in ("music", "other")
    ]
    project.timeline.clips = [
        Clip(id=i, track_id=t, source_start=0.0, source_end=length, timeline_start=at)
        for i, t, at, length in clips
    ]
    return project


def _draw(project: EpisodeProject, points, track_id: str = "music") -> None:
    project.mix.automation_envelopes.append(
        AutomationEnvelope(
            track_id=track_id,
            points=[AutomationPoint(id=i, time=t, value=v) for i, t, v in points],
        )
    )


def _points(project: EpisodeProject, track_id: str = "music") -> list[EnvPoint]:
    env = project.volume_envelope_for(track_id)
    return [EnvPoint(p.id, p.time, p.value) for p in env.points] if env else []


def _curve(project: EpisodeProject, track_id: str = "music") -> list[tuple[str, float, float]]:
    return [(p.id, round(p.time, 6), round(p.value, 4)) for p in _points(project, track_id)]


def _drag(project: EpisodeProject, *moves: tuple[str, float] | tuple[str, float, str]) -> None:
    rows = [
        {"clip_id": m[0], "timeline_start": m[1], "track_id": m[2] if len(m) > 2 else "music"}
        for m in moves
    ]
    move_clips(project, rows, defaults=load_defaults())


def _trim(project: EpisodeProject, clip: str, edge: str, to: float, mode=EditMode.GAP) -> None:
    plan = plan_trim(project, clip, edge, to, mode)
    apply_trim_geometry(project, plan, defaults=load_defaults())


def _shifted(points, by: float) -> list[tuple[str, float, float]]:
    return [(i, t + by, v) for i, t, v in points]


def test_a_dragged_bed_keeps_its_own_fades_and_goes_back_as_it_was() -> None:
    project = _project(("bed", "music", 0.0, 20.0))
    _draw(project, OWN)
    _drag(project, ("bed", 12.0))
    assert _curve(project) == _shifted(OWN, 12.0)
    _drag(project, ("bed", 0.0))
    assert _curve(project) == OWN


def test_a_dragged_bed_has_the_fades_that_the_next_mix_would_give_it() -> None:
    project = _project(("bed", "music", 0.0, 20.0))
    _draw(project, FADES)
    _drag(project, ("bed", 12.0))
    assert _points(project) == merge_fades([], 32.0, 2.0, 3.0, start=12.0).points
    assert merge_fades(_points(project), 32.0, 2.0, 3.0, start=12.0).points == _points(project)


def test_the_clips_that_stay_keep_their_points_and_levels() -> None:
    project = _project(("one", "music", 0.0, 10.0), ("two", "music", 10.0, 10.0))
    mine = [("a", 4.0, 0.2), ("b", 10.0, 0.6), ("c", 16.0, 1.0)]
    _draw(project, mine)
    _drag(project, ("one", 30.0))
    # The point where both meet stays, and what left holds its level there with one of its own.
    assert [(i.partition(":")[0], t, v) for i, t, v in _curve(project)] == [
        ("b", 10.0, 0.6),
        ("c", 16.0, 1.0),
        ("seam", 20.0, 1.0),
        ("seam", 30.0, 0.2),
        ("a", 34.0, 0.2),
        ("seam", 40.0, 0.6),
    ]


def test_a_clip_dropped_on_another_leaves_that_ones_points_alone() -> None:
    project = _project(("one", "music", 0.0, 4.0), ("two", "music", 10.0, 10.0))
    _draw(project, [("a", 0.0, 0.5), ("b", 4.0, 0.5), ("c", 10.0, 1.0), ("d", 14.0, 0.8)])
    _drag(project, ("one", 12.0))
    assert _curve(project) == [("c", 10.0, 1.0), ("d", 14.0, 0.8)]
    _drag(project, ("one", 18.0))
    points = _points(project)
    assert [round(level_after(points, t), 3) for t in (10.0, 12.0, 14.0, 19.9, 20.1, 21.9)] == [
        1.0,
        0.9,
        0.8,
        0.8,
        0.8,
        0.8,
    ]


def test_a_clip_nudged_across_another_takes_none_of_its_points() -> None:
    project = _project(("sting", "music", 0.0, 3.0), ("bed", "music", 10.0, 20.0))
    bed = [("b1", 12.0, 1.0), ("b2", 13.0, 0.2), ("b3", 18.0, 0.2), ("b4", 19.0, 1.0)]
    _draw(project, [("s", 1.0, 0.8), *bed])
    before = _points(project)
    for second in range(1, 36):
        _drag(project, ("sting", float(second)))
        assert [p for p in _curve(project) if p[0].startswith("b")] == bed
    after = _points(project)
    assert len(after) <= len(before) + 1
    for time in (10.0, 11.0, 12.5, 15.0, 18.5, 29.9, 35.5):
        assert level_after(after, time) == pytest.approx(level_after(before, time))


def test_clips_dragged_together_take_the_pause_between_them_along() -> None:
    project = _project(("one", "music", 0.0, 5.0), ("two", "music", 8.0, 5.0))
    mine = [("a", 1.0, 1.0), ("pause", 6.0, 0.3), ("b", 9.0, 0.7)]
    _draw(project, mine)
    _drag(project, ("one", 20.0), ("two", 28.0))
    assert _curve(project) == _shifted(mine, 20.0)


@pytest.mark.parametrize("pause", [0.0, 3.0])
def test_clips_nudged_together_keep_their_points_at_every_step(pause: float) -> None:
    second = 5.0 + pause
    project = _project(("one", "music", 0.0, 5.0), ("two", "music", second, 5.0))
    mine = [("a", 1.0, 1.0), ("b", 5.0, 0.5), ("c", 5.0 + pause / 2, 0.3), ("d", 9.0, 0.7)]
    _draw(project, mine)
    for step in range(1, 13):
        _drag(project, ("one", 0.25 * step), ("two", second + 0.25 * step))
        assert _curve(project) == _shifted(mine, 0.25 * step)


def test_a_drag_looks_only_at_the_points_beside_each_clip(monkeypatch) -> None:
    clips = [(f"c{i}", "music", 4.0 * i, 3.0) for i in range(120)]
    every_other = [(name, start + 0.5) for name, _, start, _ in clips[::2]]
    bare = _project(*clips)
    with monkeypatch.context() as patch:
        patch.setattr(envelope_follow, "_blocks", None)
        _drag(bare, *every_other)

    def few(points, time):
        assert len(points) < 12
        return level_after(points, time)

    monkeypatch.setattr(envelope_follow, "level_after", few)
    project = _project(*clips)
    _draw(project, [(f"p{i}", 2.0 * i, (i % 5 + 1) / 5) for i in range(240)])
    _drag(project, *every_other)
    assert len(_points(project)) < 600


def test_a_clip_takes_its_points_to_another_track_and_leaves_the_fades() -> None:
    project = _project(("bed", "music", 0.0, 20.0), ("last", "music", 30.0, 10.0))
    points = [EnvPoint("mine", 8.0, 0.4), EnvPoint("up", 12.0, 1.0)]
    _draw(project, merge_fades(points, 40.0, 2.0, 3.0).points)
    _drag(project, ("bed", 5.0, "other"))
    theirs = _points(project, "other")
    assert [round(level_after(theirs, t), 3) for t in (5.0, 13.0, 15.0, 17.0, 25.0)] == [
        0.4,
        0.4,
        0.7,
        1.0,
        1.0,
    ]
    assert not any(p.id.startswith("mix:") for p in theirs)
    assert _points(project) == merge_fades([], 40.0, 2.0, 3.0, start=30.0).points


def test_a_clip_from_a_track_without_points_changes_none() -> None:
    project = _project(("bed", "music", 0.0, 10.0), ("new", "other", 0.0, 5.0))
    _draw(project, [("a", 0.0, 1.0), ("b", 10.0, 0.5)])
    _drag(project, ("new", 20.0))
    assert _curve(project) == [("a", 0.0, 1.0), ("b", 10.0, 0.5)]
    empty = _project(("new", "other", 0.0, 5.0))
    _drag(empty, ("new", 20.0))
    assert empty.mix.automation_envelopes == []


@pytest.mark.parametrize("by_mix", [False, True])
def test_dips_stay_under_the_speech_when_the_bed_is_nudged(by_mix: bool) -> None:
    speech, params = [(5.0, 8.0), (12.0, 13.0)], DuckingParams(depth_db=-18.0)
    project = _project(("bed", "music", 0.0, 20.0))
    was = plan_envelope(speech, FADES, params, 20.0, 999).points
    if by_mix:
        was = [p._replace(id=p.id.replace("duck:", "mix:duck:", 1)) for p in was]
    _draw(project, was)
    _drag(project, ("bed", 1.0))
    fades = merge_fades([], 21.0, 2.0, 3.0, start=1.0).points
    want = plan_envelope(speech, fades, params, 21.0, 999).points
    assert [(p.time, p.value) for p in _points(project)] == [(p.time, p.value) for p in want]
    assert all(p.id.startswith("mix:") for p in _points(project)) is by_mix
    _drag(project, ("bed", 0.0))
    assert _points(project) == was


def _talking(project: EpisodeProject, speech) -> None:
    media = MediaAsset(path="raw/h.wav", duration_sec=60.0)
    project.timeline.tracks.append(
        Track(id="host", label="host", role=TrackRole.DIALOGUE, speaker="h", media=media)
    )
    project.timeline.clips.append(
        Clip(id="h", track_id="host", source_start=0.0, source_end=60.0, timeline_start=0.0)
    )
    words = [TranscriptWord(text="so", start=start, end=end) for start, end in speech]
    project.transcripts = [Transcript(track_id="host", words=words)]


@pytest.mark.parametrize("by_mix", [False, True])
@pytest.mark.parametrize(
    "way", [("drag", 11.0), ("drag", 70.0), ("in", 9.0), ("in", 15.0), ("out", 10.5), ("out", 2.0)]
)
def test_dips_are_right_for_the_speech_under_the_bed_and_back_when_it_is(way, by_mix) -> None:
    speech, params = [(5.0, 8.0), (12.0, 13.0), (24.0, 26.0)], DuckingParams(depth_db=-15.0)
    project = _project(("bed", "music", 0.0, 20.0))
    _talking(project, speech)

    def ducked(start: float, end: float) -> list[EnvPoint]:
        fades = merge_fades([], end, 2.0, 3.0, start=start).points
        points = plan_envelope(speech, fades, params, max(end, 60.0), 999).points
        return as_mix_dips(points) if by_mix else points

    def levels(points: list[EnvPoint], start: float, end: float) -> list[float]:
        return [level_after(points, start + (end - start) * part / 50) for part in range(50)]

    was = ducked(0.0, 20.0)
    _draw(project, was)
    how, to = way
    ends = {"drag": (to, to + 20.0), "in": (to, 20.0), "out": (0.0, to)}[how]
    move = _drag if how == "drag" else _trim
    there, back = {
        "drag": ([("bed", to)], [("bed", 0.0)]),
        "in": (["bed", "in", to], ["bed", "in", 0.0]),
        "out": (["bed", "out", to], ["bed", "out", 20.0]),
    }[how]
    move(project, *there)
    now = _points(project)
    assert levels(now, *ends) == pytest.approx(levels(ducked(*ends), *ends), abs=1e-5)
    if not by_mix:
        plans = plan_ducking(project, {"depth_db": -15.0, "track_ids": ["music"]}, load_defaults())
        assert not plans.changed
    move(project, *back)
    assert _points(project) == was


def test_a_waiting_volume_change_goes_along_and_still_fits_the_curve() -> None:
    project = _project(("bed", "music", 0.0, 20.0))
    _draw(project, OWN)
    decision = propose_envelope(
        project,
        track_id="music",
        points=[{"id": "n", "time": 10.0, "value": 0.5}],
        expected_points=[p._asdict() for p in _points(project)],
    )
    _drag(project, ("bed", 12.0))
    [waiting] = [d for d in project.editorial.edit_decisions if d.id == decision.id]
    proposal = waiting.envelope_proposal
    assert [(p.id, p.time) for p in proposal.points] == [("n", 22.0)]
    assert [tuple(p.model_dump().values()) for p in proposal.expected_points] == _points(project)


def test_a_waiting_volume_change_fits_a_track_that_gets_its_first_points() -> None:
    project = _project(("bed", "music", 0.0, 20.0), ("own", "other", 30.0, 5.0))
    _draw(project, [("a", 3.0, 0.4), ("b", 9.0, 0.8)])
    points = [{"id": "n", "time": 31.0, "value": 0.5}]
    propose_envelope(project, track_id="other", points=points, expected_points=[])
    _drag(project, ("bed", 40.0, "other"))
    [waiting] = project.editorial.edit_decisions
    expected = waiting.envelope_proposal.expected_points
    assert [tuple(p.model_dump().values()) for p in expected] == _points(project, "other") != []


def test_a_waiting_volume_change_fits_a_track_that_a_paste_leaves_without_points() -> None:
    project = _project(("bed", "music", 0.0, 20.0))
    _draw(project, [])
    points = [{"id": "n", "time": 1.0, "value": 0.5}]
    propose_envelope(project, track_id="music", points=points, expected_points=[])
    copied = CopiedCurve(track_id="music", points=[EnvelopePoint(id="c", time=5.0, value=0.4)])
    paste_levels(project, CopiedLevels(start=0.0, curves=[copied]), 8.0, 10.0, ["music"])
    [waiting] = project.editorial.edit_decisions
    assert waiting.envelope_proposal.expected_points == _points(project) == []


def _ducked_with_a_long_hold() -> EpisodeProject:
    project = _project(("bed", "music", 3.0, 57.0))
    _talking(project, [(8.0, 11.0), (20.0, 24.0)])
    _draw(project, merge_fades([], 60.0, 2.0, 3.0, start=3.0).points)
    plan = {"track_ids": ["music"], "hold_sec": 0.7}
    apply_envelopes(project, plan_ducking(project, plan, load_defaults()).envelopes())
    return project


def _hold(project: EpisodeProject) -> float:
    run = read_dips(_points(project))
    assert run is not None
    return run.params.hold_sec


@pytest.mark.parametrize("change", ["deleted", "raised", "moved"])
def test_the_settings_of_a_run_are_never_heard_after_an_edit_of_the_first_point(change) -> None:
    project = _ducked_with_a_long_hold()
    settings, first, *rest = _points(project)
    assert settings[1:] == first[1:]
    now = {
        "deleted": [],
        "raised": [first._replace(value=0.6)],
        "moved": [first._replace(time=4.0)],
    }[change]
    drawn = [*now, *rest]
    apply_envelopes(project, {"music": [p._asdict() for p in (settings, *drawn)]})
    saved = _points(project)
    assert (without_settings(saved), saved[0][1:]) == (drawn, drawn[0][1:])
    assert _hold(project) == 0.7


def test_the_settings_of_a_run_stay_when_a_cut_takes_the_first_point() -> None:
    project = _ducked_with_a_long_hold()
    ripple_remove_clips(project, [(2.0, 4.0)], ["music", "host"], defaults=load_defaults())
    assert _hold(project) == 0.7


@pytest.mark.parametrize(
    ("edge", "to", "start", "end"),
    [("out", 30.0, 0.0, 30.0), ("out", 9.0, 0.0, 9.0), ("in", 6.0, 6.0, 20.0)],
)
def test_a_mixs_fades_go_to_the_ends_of_a_trimmed_clip(edge, to, start, end) -> None:
    project = _project(("bed", "music", 0.0, 20.0))
    _draw(project, FADES)
    _trim(project, "bed", edge, to)
    assert _points(project) == merge_fades([], end, 2.0, 3.0, start=start).points


def test_a_trim_leaves_the_users_points_on_the_audio_under_them() -> None:
    project = _project(("bed", "music", 0.0, 20.0))
    _draw(project, OWN)
    _trim(project, "bed", "out", 30.0)
    assert _curve(project) == OWN


def test_a_fade_that_shapes_the_users_line_leaves_a_point_of_theirs_behind() -> None:
    project = _project(("bed", "music", 0.0, 20.0))
    _draw(project, sorted([*FADES, EnvPoint("dip", 10.0, 0.3)], key=lambda p: p.time))
    before = _points(project)
    _trim(project, "bed", "out", 30.0)
    after = _points(project)
    for time in (3.0, 9.0, 12.0, 16.0):
        assert level_after(after, time) == pytest.approx(level_after(before, time))
    assert [(p.time, p.value) for p in after][-2:] == [(27.0, 1.0), (30.0, 0.0)]


def test_random_drags_keep_every_clip_as_loud_as_it_was() -> None:
    rnd = random.Random(451)
    for _ in range(300):
        at, clips = 0.0, []
        for name in "abcd"[: rnd.randint(1, 4)]:
            clips.append((name, "music", round(at, 3), round(rnd.uniform(2, 9), 3)))
            at += clips[-1][3] + rnd.choice([0.0, 0.0, 4.0])
        project = _project(*clips)
        edges = [t for _, _, start, long in clips for t in (start, start + long)]
        times = sorted(rnd.choice([rnd.uniform(0, at), *edges]) for _ in range(rnd.randint(1, 6)))
        _draw(
            project, [(f"p{i}", t, rnd.choice([0.0, 0.2, 0.5, 1.0])) for i, t in enumerate(times)]
        )
        before = _points(project)
        was = {c.id: c.timeline_start for c in project.clips}
        gone = rnd.sample(sorted(was), rnd.randint(1, len(was)))
        # Far enough apart that none lands on another.
        _drag(project, *((name, 60.0 + 12.0 * i + rnd.random()) for i, name in enumerate(gone)))
        after = _points(project)
        assert len({p.id for p in after}) == len(after)
        assert [p.time for p in after] == sorted(p.time for p in after)
        for clip in project.clips:
            long = clip.timeline_end - clip.timeline_start
            for part in (0.001, 0.3, 0.6, 0.999):
                old = level_after(before, was[clip.id] + long * part)
                new = level_after(after, clip.timeline_start + long * part)
                assert new == pytest.approx(old, rel=0.05, abs=1e-6)


def test_undo_and_redo_of_a_drag_put_every_point_back(minimal_project) -> None:
    show = Show(minimal_project)
    points = [{"id": i, "time": t + 115.0, "value": v} for i, t, v in OWN]
    show.send("SetEnvelope", {"track_id": "music", "points": points, "expected_points": []})
    before = _points(show.sync.ws.project)
    move = {"clip_id": "m", "track_id": "music", "timeline_start": 40.0}
    show.send("MoveClips", {"clips": [move]})
    after = _points(show.sync.ws.project)
    assert [p.time for p in after] == [40.0, 42.0, 57.0, 60.0]

    def step(kind: str) -> list[EnvPoint]:
        show.send(kind, {"expected_head_id": show.sync.ws.project.history.head_id()})
        return _points(show.sync.ws.project)

    assert step("UndoHistory") == before
    assert step("RedoHistory") == after


@pytest.mark.parametrize("bare", [True, False])
def test_two_dense_curves_on_one_track_leave_it_its_own(monkeypatch, bare: bool) -> None:
    monkeypatch.setattr(envelope_follow, "ENVELOPE_POINTS_MAX", 5)
    monkeypatch.setattr("podcast_mcp.edits.envelope_ripple.ENVELOPE_POINTS_MAX", 5)
    project = _project(("bed", "music", 0.0, 10.0), ("stays", "other", 0.0, 10.0))
    _draw(project, [(f"m{i}", float(i), i % 2) for i in range(0 if bare else 5)], "other")
    dense = 6 if bare else 5
    _draw(project, [(f"n{i}", i + 0.5, 0.5) for i in range(dense)])
    before = _curve(project, "other")
    _drag(project, ("bed", 20.0, "other"))
    assert _curve(project, "other") == before

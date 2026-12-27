"""A guest's file that lands after the session was edited gets those edits (#1449)."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_replay import forget_source
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.record_placement import ClipSpan, TakeSource, place_take_clips
from podcast_mcp.edits.ripple import apply_trim_geometry, plan_trim, ripple_insert_clips
from podcast_mcp.edits.session_cuts import edits_since, keep_followed
from podcast_mcp.edits.timeline_ops import (
    _write_ripple_delete_clips,
    copy_segment,
    paste_segment,
    plan_delete_clips,
    split_clip,
)
from podcast_mcp.models import Clip, EditMode, EpisodeProject
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from test_late_recording import _cut, _range_cut

DEFAULTS = load_defaults()
HOST = {"h0": [ClipSpan(0, 30, 14.0)], "h1": [ClipSpan(0, 18, 46.0)]}
"""Two takes, after an episode of 12 seconds and with the gap between takes."""

THIRD = {"t0": [ClipSpan(0, 28, 16.0)]}

GUESTS = {
    "whole take": {"g0": [ClipSpan(0, 28, 16.0)]},
    "two files": {"g0": [ClipSpan(0, 9, 14.0)], "g1": [ClipSpan(0, 18, 25.0)]},
    "a pause": {"g0": [ClipSpan(0, 10, 14.0), ClipSpan(13, 31, 24.0)]},
}

WHOLE = {"host": "h0", "third": "t0", "guest": "g0"}

Edit = tuple[str, float, float]
Recorded = dict[str, list[ClipSpan]]


def _land(project: EpisodeProject, track: str, source_id: str, spans: list[ClipSpan]) -> list[Clip]:
    source = TakeSource(source_id, f"raw/{source_id}.wav", 60.0, 48_000, 1)
    return place_take_clips(
        project, track_id=track, label=track, source=source, spans=spans, previous_rel=None
    )


def _session(tmp_path, *people: tuple[str, Recorded]) -> EpisodeProject:
    project = EpisodeProject.create("late landing", str(tmp_path))
    _land(project, "host", "before", [ClipSpan(0, 12, 0.0)])
    for track, recorded in people:
        for source_id, spans in recorded.items():
            _land(project, track, source_id, spans)
    return project


def _edit(project: EpisodeProject, edits: list[Edit]) -> None:
    for number, (kind, start, end) in enumerate(edits):
        if kind == "cut":
            _range_cut(project, f"cut{number}", start, end)
        else:
            lanes = [track.id for track in project.tracks]
            ripple_insert_clips(project, start, end - start, lanes, defaults=DEFAULTS)


def _arrive(project: EpisodeProject, guest: Recorded, late: list[str], recorded: Recorded) -> bool:
    """Land the guest's *late* files; whether the edits could be told."""
    there = {s: spans for s, spans in recorded.items() if project.source_by_id(s) is not None}
    people = [["h0", "h1"], ["t0"], list(guest)]
    edits = edits_since(project, there, people, defaults=DEFAULTS)
    if edits is None:
        return False
    for source_id in late:
        take = edits.follow(project, "guest", source_id, guest[source_id], defaults=DEFAULTS)
        spans = [ClipSpan(c.source_start, c.source_end, c.timeline_start) for c in take.clips]
        keep_followed(project, "guest", _land(project, "guest", source_id, spans), take)
    return True


def _played(project: EpisodeProject, track: str) -> list[tuple[str | None, float, float, float]]:
    """What the track plays; pieces that go on without a break are one."""
    out: list[tuple[str | None, float, float, float]] = []
    clips = [clip for clip in project.clips if clip.track_id == track]
    for clip in sorted(clips, key=lambda c: c.timeline_start):
        if out:
            source_id, start, end, at = out[-1]
            goes_on = abs(end - clip.source_start) < 1e-6
            if (
                source_id == clip.source_id
                and goes_on
                and abs(at + end - start - clip.timeline_start) < 1e-6
            ):
                out[-1] = (source_id, start, clip.source_end, at)
                continue
        out.append((clip.source_id, clip.source_start, clip.source_end, clip.timeline_start))
    return [(s, round(a, 4), round(b, 4), round(at, 4)) for s, a, b, at in out]


def _restore_each(late: EpisodeProject, there: EpisodeProject) -> None:
    """Restore the cuts one by one on both; they answer and play the same."""
    records = zip(
        *([r.id for r in project.editorial.edit_log] for project in (late, there)), strict=True
    )
    for pair in list(records):
        answers = []
        for project, record_id in zip((late, there), pair, strict=True):
            plans, conflicts = plan_restores(project, [record_id], defaults=DEFAULTS)
            answers.append([conflict.code for conflict in conflicts])
            if not conflicts:
                apply_restores(project, plans, defaults=DEFAULTS)
        assert answers[0] == answers[1]
        assert _played(late, "guest") == _played(there, "guest")
        assert _played(late, "host") == _played(there, "host")


@pytest.mark.parametrize("arrives", GUESTS)
@pytest.mark.parametrize(
    "edits",
    [
        [("cut", 20.0, 23.0)],
        [("cut", 14.0, 17.0), ("cut", 26.0, 27.5)],
        [("cut", 3.0, 8.0), ("cut", 15.0, 18.0)],
        [("cut", 18.0, 26.0), ("cut", 16.0, 20.0)],
        [("cut", 35.0, 47.0)],
        [("open", 0.0, 8.0)],
        [("open", 15.0, 21.0), ("cut", 40.0, 42.0)],
        [("open", 20.0, 26.0), ("cut", 17.0, 23.0)],
        [("open", 20.0, 26.0), ("cut", 23.0, 29.0)],
        [("open", 20.0, 26.0), ("cut", 18.0, 28.0), ("cut", 17.0, 19.0)],
        [("open", 20.0, 26.0), ("cut", 17.0, 23.0), ("cut", 19.0, 25.0)],
        [("open", 18.0, 21.0), ("open", 40.0, 45.0)],
    ],
    ids=[
        "a cut",
        "at the start and later",
        "before the session and in it",
        "around an earlier cut",
        "over the gap between takes",
        "an intro",
        "an ad near the start and a cut",
        "a cut into an ad",
        "a cut out of an ad",
        "a cut over an ad",
        "two cuts beside an ad",
        "two ads",
    ],
)
def test_a_late_guest_is_edited_like_one_who_was_there(tmp_path, arrives, edits):
    guest = GUESTS[arrives]
    recorded = HOST | THIRD | guest
    there = _session(tmp_path, ("host", HOST), ("third", THIRD), ("guest", guest))
    _edit(there, edits)
    for late in ([*guest], [*guest][-1:]):
        early = {s: spans for s, spans in guest.items() if s not in late}
        project = _session(tmp_path, ("host", HOST), ("third", THIRD), ("guest", early))
        _edit(project, edits)
        assert _arrive(project, guest, late, recorded)
        assert _played(project, "guest") == _played(there, "guest")
        _restore_each(project, there.model_copy(deep=True))


def test_a_gap_left_by_a_cut_is_left_for_the_late_guest(tmp_path):
    guest = {"g0": [ClipSpan(0, 30, 0.0)]}
    host = {"h0": [ClipSpan(0, 30, 0.0)]}
    projects = []
    for people in ([("host", host), ("guest", guest)], [("host", host)]):
        project = EpisodeProject.create("late landing", str(tmp_path))
        for track, recorded in people:
            _land(project, track, "h0" if track == "host" else "g0", next(iter(recorded.values())))
        _cut(project, "x", 5.0, 8.0, gap=0.5)
        _range_cut(project, "y", 12.0, 14.0)
        projects.append(project)
    there, late = projects
    assert _arrive(late, guest, ["g0"], host | guest)
    assert _played(late, "guest") == _played(there, "guest")
    _restore_each(late, there)


def test_the_fades_at_a_cut_are_the_late_guest_s_too(tmp_path):
    guest = GUESTS["whole take"]
    there = _session(tmp_path, ("host", HOST), ("guest", guest))
    late = _session(tmp_path, ("host", HOST))
    for project in (there, late):
        _edit(project, [("cut", 20.0, 23.0)])
    assert _arrive(late, guest, ["g0"], HOST | guest)
    fades = [
        [
            (c.fade_in_ms, c.fade_out_ms, c.join_in_mode)
            for c in sorted(project.clips, key=lambda c: c.timeline_start)
            if c.track_id == "guest"
        ]
        for project in (there, late)
    ]
    assert fades[0][0][1] > 0
    assert fades[0] == fades[1]


def _copy(project: EpisodeProject, start: float, end: float, to: float) -> None:
    held = copy_segment(project, start, end)
    paste_segment(
        project, to, held["duration"], held["extracts"], mode=EditMode.RIPPLE, defaults=DEFAULTS
    )


@pytest.mark.parametrize("cut", [None, (30.0, 33.0)], ids=["alone", "and a cut"])
@pytest.mark.parametrize(
    ("start", "end", "to", "at"),
    [(38.0, 41.0, 0.0, 19.0), (17.0, 20.0, 70.0, 16.0), (43.0, 43.9, 70.0, 16.0)],
    ids=["to the front", "past the end", "last words past the end"],
)
def test_a_passage_that_plays_twice_moves_only_what_comes_after_it(
    tmp_path, start, end, to, at, cut
):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), ("third", THIRD))
    _copy(project, start, end, to)
    if cut:
        _edit(project, [("cut", *cut)])
    assert _arrive(project, guest, ["g0"], HOST | THIRD | guest)
    if cut is None:
        assert _played(project, "guest") == [("g0", 0.0, 28.0, at)]
    else:
        [first, second] = _played(project, "guest")
        assert first == ("g0", 0.0, round(30.0 - at, 4), at)
        assert second == ("g0", round(33.0 - at, 4), 28.0, 30.0)


@pytest.mark.parametrize("others", [[], [("third", THIRD)]], ids=["host alone", "and another"])
@pytest.mark.parametrize(
    ("to", "cut", "at"),
    [(0.0, (1.0, 3.0), 19.0), (70.0, (71.0, 73.0), 16.0)],
    ids=["teaser", "copy at the end"],
)
def test_a_cut_in_a_copy_leaves_the_place_it_was_copied_from(tmp_path, others, to, cut, at):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), *others)
    _copy(project, 30.0, 35.0, to)
    _edit(project, [("cut", *cut)])
    assert _arrive(project, guest, ["g0"], HOST | THIRD | guest)
    assert _played(project, "guest") == [("g0", 0.0, 28.0, at)]
    [record] = project.editorial.edit_log
    _plans, conflicts = plan_restores(project, [record.id], defaults=DEFAULTS)
    assert not conflicts


@pytest.mark.parametrize("others", [[], [("third", THIRD)]], ids=["host alone", "and another"])
def test_a_cut_in_a_passage_that_a_teaser_has_too(tmp_path, others):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), *others)
    _copy(project, 30.0, 35.0, 0.0)
    _edit(project, [("cut", 36.0, 38.0)])
    assert _arrive(project, guest, ["g0"], HOST | THIRD | guest)
    assert _played(project, "guest") == [("g0", 0.0, 15.0, 21.0), ("g0", 17.0, 28.0, 36.0)]


def test_a_cut_in_a_teaser_of_a_passage_that_was_split(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST))
    _copy(project, 30.0, 35.0, 0.0)
    split_clip(project, "host", 37.0, defaults=DEFAULTS)
    _edit(project, [("cut", 1.0, 3.0)])
    assert _arrive(project, guest, ["g0"], HOST | guest)
    assert _played(project, "guest") == [("g0", 0.0, 28.0, 19.0)]


@pytest.mark.parametrize("third", [False, True], ids=["host alone", "and another"])
@pytest.mark.parametrize(
    "edits",
    [
        [("cut", 39.5, 41.0), ("cut", 4.5, 5.0)],
        [("cut", 39.5, 41.0), ("cut", 4.2, 5.0)],
        [("cut", 4.8, 5.0), ("cut", 39.3, 40.8)],
        [("cut", 37.0, 39.0), ("cut", 1.0, 3.0)],
        [("cut", 36.5, 42.0)],
        [("cut", 35.0, 40.0)],
    ],
    ids=[
        "the same words",
        "more in the teaser",
        "the teaser first",
        "a part of the same words",
        "most of the original",
        "all of the original",
    ],
)
def test_a_teaser_and_its_passage_are_cut_apart(tmp_path, third, edits):
    """A teaser of 30 to 35 before a session that starts the episode."""
    people = {name: {source_id: [ClipSpan(0, 60, 0.0)]} for name, source_id in WHOLE.items()}
    recorded = {source_id: spans for each in people.values() for source_id, spans in each.items()}
    there, late = (
        EpisodeProject.create("a", str(tmp_path)),
        EpisodeProject.create("b", str(tmp_path)),
    )
    for project in (there, late):
        for name, takes in people.items():
            if (name != "third" or third) and (name != "guest" or project is there):
                _land(project, name, *next(iter(takes.items())))
        _copy(project, 30.0, 35.0, 0.0)
        _edit(project, edits)
    assert _arrive(late, people["guest"], ["g0"], recorded)
    everything = _played(there, "guest")
    session = everything[[start for _source, start, _end, _at in everything].index(0.0) :]
    assert len(session) == 2
    assert _played(late, "guest") == session


def test_a_cut_from_an_intro_into_a_session_that_starts_the_episode(tmp_path):
    host, guest = {"h0": [ClipSpan(0, 30, 0.0)]}, {"g0": [ClipSpan(0, 29, 1.0)]}
    projects = []
    for people in ([("host", host), ("guest", guest)], [("host", host)]):
        project = EpisodeProject.create("late landing", str(tmp_path))
        for track, recorded in people:
            [(source_id, spans)] = recorded.items()
            _land(project, track, source_id, spans)
        _copy(project, 20.0, 28.0, 0.0)
        _edit(project, [("cut", 7.0, 11.0)])
        projects.append(project)
    there, late = projects
    assert _arrive(late, guest, ["g0"], host | guest)
    [teaser, *session] = _played(there, "guest")
    assert teaser[-1] == 0.0
    assert _played(late, "guest") == session == [("g0", 2.0, 29.0, 7.0)]


def _trim_head(project: EpisodeProject, sec: float) -> None:
    [first, *_] = _host_clips(project)
    plan = plan_trim(project, first.id, "in", first.source_start + sec, EditMode.RIPPLE)
    apply_trim_geometry(project, plan, defaults=DEFAULTS)


def test_a_session_whose_start_was_trimmed(tmp_path):
    guest = GUESTS["whole take"]
    there = _session(tmp_path, ("host", HOST), ("guest", guest))
    late = _session(tmp_path, ("host", HOST))
    for project in (there, late):
        _trim_head(project, 5.0)
    assert _arrive(late, guest, ["g0"], HOST | guest)
    assert _played(late, "guest") == _played(there, "guest") == [("g0", 3.0, 28.0, 14.0)]


@pytest.mark.parametrize(
    ("beside", "gap", "at"),
    [((3.0, 5.0), None, 12.0), ((3.0, 5.0), 0.5, 12.5), ((70.0, 72.0), None, 14.0)],
    ids=["before", "before with a gap", "after"],
)
def test_a_trimmed_start_and_a_cut_beside_the_session(tmp_path, beside, gap, at):
    guest = GUESTS["whole take"]
    there = _session(tmp_path, ("host", HOST), ("guest", guest))
    late = _session(tmp_path, ("host", HOST))
    for project in (there, late):
        _land(project, "host", "after", [ClipSpan(0, 10, 66.0)])
        if gap:
            _cut(project, "x", *beside, gap=gap)
        else:
            _edit(project, [("cut", *beside)])
        _trim_head(project, 5.0)
    assert _arrive(late, guest, ["g0"], HOST | guest)
    assert _played(late, "guest") == _played(there, "guest") == [("g0", 3.0, 28.0, at)]


@pytest.mark.parametrize("take", [0, 1])
def test_a_take_that_was_deleted_closed_up(tmp_path, take):
    host = {
        "h0": [ClipSpan(0, 10, 14.0)],
        "h1": [ClipSpan(0, 10, 26.0)],
        "h2": [ClipSpan(0, 10, 38.0)],
    }
    guest = {"g0": host["h0"], "g1": host["h1"], "g2": host["h2"]}
    there = _session(tmp_path, ("host", host), ("guest", guest))
    late = _session(tmp_path, ("host", host))
    for project in (there, late):
        [clip] = [clip for clip in project.clips if clip.source_id == f"h{take}"]
        spans = plan_delete_clips(project, [clip.id])
        _write_ripple_delete_clips(project, [clip.id], spans, defaults=DEFAULTS)
    edits = edits_since(late, host, [[*host], []], defaults=DEFAULTS)
    for source_id in guest:
        found = edits.follow(late, "guest", source_id, guest[source_id], defaults=DEFAULTS)
        places = [ClipSpan(c.source_start, c.source_end, c.timeline_start) for c in found.clips]
        _land(late, "guest", source_id, places)
    assert _played(late, "guest") == _played(there, "guest")
    assert len(_played(late, "guest")) == 2


@pytest.mark.parametrize("cut", [(26.0, 34.0), (18.0, 24.0), (21.0, 27.5)])
def test_a_cut_beside_what_the_host_alone_silenced(tmp_path, cut):
    guest = GUESTS["whole take"]
    there = _session(tmp_path, ("host", HOST), ("guest", guest))
    late = _session(tmp_path, ("host", HOST))
    for project in (there, late):
        [whole, *_] = _host_clips(project)
        rest = whole.model_copy(update={"id": "rest", "source_start": 14.0, "timeline_start": 28.0})
        whole.source_end = 8.0
        project.clips.append(rest)
        _edit(project, [("cut", *cut)])
    assert _arrive(late, guest, ["g0"], HOST | guest)
    assert _played(late, "guest") == _played(there, "guest")
    _restore_each(late, there)


def test_nothing_plays_of_a_file_that_was_trimmed_away(tmp_path):
    guest = {"g0": [ClipSpan(0, 2, 14.0)]}
    project = _session(tmp_path, ("host", HOST))
    _trim_head(project, 5.0)
    assert _arrive(project, guest, ["g0"], HOST | guest)
    assert _played(project, "guest") == []
    assert project.track_by_id("guest").timeline_empty


def test_replaying_leaves_the_project_as_it_is(tmp_path):
    guest = GUESTS["two files"]
    project = _session(tmp_path, ("host", HOST), ("guest", {"g1": guest["g1"]}))
    _edit(project, [("cut", 13.5, 24.0)])
    before = project.model_dump()
    edits = edits_since(
        project, HOST | {"g1": guest["g1"]}, [["h0", "h1"], ["g1"]], defaults=DEFAULTS
    )
    take = edits.follow(project, "guest", "g0", guest["g0"], defaults=DEFAULTS)
    assert take.clips == []
    assert project.model_dump() == before


def _host_clips(project: EpisodeProject) -> list[Clip]:
    return [clip for clip in project.clips if clip.source_id in HOST]


def _word_moved_by_hand(project: EpisodeProject) -> None:
    _host_clips(project)[0].timeline_start -= 5.0


def _people_moved_apart(project: EpisodeProject) -> None:
    for clip in _host_clips(project):
        clip.timeline_start += 3.0


def _word_moved_to_the_end(project: EpisodeProject) -> None:
    [_first, whole, last] = _host_clips(project)
    word = {"source_start": 14.0, "source_end": 15.0, "timeline_start": 60.0}
    rest = {"source_start": 15.0, "timeline_start": 25.0}
    project.clips += [
        whole.model_copy(update={"id": "word", **word}),
        whole.model_copy(update={"id": "rest", **rest}),
    ]
    whole.source_end = 14.0
    last.timeline_start -= 1.0
    project.clips = [clip for clip in project.clips if clip.source_id != "t0"]


@pytest.mark.parametrize(
    "change", [_word_moved_by_hand, _people_moved_apart, _word_moved_to_the_end]
)
def test_a_session_moved_by_hand_says_nothing(tmp_path, change):
    project = _session(tmp_path, ("host", HOST), ("third", THIRD))
    _edit(project, [("cut", 20.0, 23.0)])
    change(project)
    assert not _arrive(project, GUESTS["whole take"], ["g0"], HOST | THIRD | GUESTS["whole take"])


def test_a_nudge_of_the_host_alone_moves_nobody_else(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), ("third", THIRD))
    for clip in _host_clips(project):
        clip.timeline_start += 0.3
    assert _arrive(project, guest, ["g0"], HOST | THIRD | guest)
    assert _played(project, "guest") == [("g0", 0.0, 28.0, 16.0)]


def test_a_nudge_of_the_host_alone_and_an_ad(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), ("third", THIRD))
    _edit(project, [("open", 30.0, 40.0)])
    for clip in _host_clips(project):
        clip.timeline_start += 0.3
    assert _arrive(project, guest, ["g0"], HOST | THIRD | guest)
    assert _played(project, "guest") == [("g0", 0.0, 14.0, 16.0), ("g0", 14.0, 28.0, 40.0)]


@pytest.mark.parametrize(
    ("gap", "edits"),
    [
        ((55.0, 60.0), [("open", 57.0, 77.0)]),
        ((55.0, 60.0), [("cut", 10.0, 13.0), ("open", 54.0, 74.0)]),
        ((50.0, 60.0), [("open", 52.0, 72.0), ("cut", 64.0, 74.0)]),
        ((30.0, 40.0), [("open", 38.0, 43.0), ("open", 33.0, 38.0)]),
        ((30.0, 40.0), [("open", 38.0, 43.0), ("open", 33.0, 38.0), ("cut", 36.0, 39.0)]),
    ],
    ids=["an ad", "a cut and an ad", "a cut out of an ad", "two ads", "two ads and a cut"],
)
def test_what_changed_while_the_guest_s_other_files_have_nothing(tmp_path, gap, edits):
    host = {"h0": [ClipSpan(0, 60, 0.0)]}
    start, end = gap
    guest = {
        "g0": [ClipSpan(0, start - 1, 0.0)],
        "g1": [ClipSpan(0, end - start, start)],
        "g2": [ClipSpan(0, 60 - end, end)] if end < 60 else [],
    }
    projects = []
    for files in (guest, {"g0": guest["g0"], "g2": guest["g2"]}):
        project = EpisodeProject.create("late landing", str(tmp_path))
        _land(project, "host", "h0", host["h0"])
        for source_id, spans in files.items():
            _land(project, "guest", source_id, spans)
        _edit(project, edits)
        projects.append(project)
    there, late = projects
    landed = host | {"g0": guest["g0"], "g2": guest["g2"]}
    found = edits_since(late, landed, [["h0"], ["g0", "g2"]], defaults=DEFAULTS)
    take = found.follow(late, "guest", "g1", guest["g1"], defaults=DEFAULTS)
    places = [ClipSpan(c.source_start, c.source_end, c.timeline_start) for c in take.clips]
    keep_followed(late, "guest", _land(late, "guest", "g1", places), take)
    assert _played(late, "guest") == _played(there, "guest")
    _restore_each(late, there)


def test_restore_of_a_cut_that_a_teaser_has_too(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST))
    _edit(project, [("cut", 30.0, 32.0)])
    _copy(project, 25.0, 35.0, 0.0)
    assert _arrive(project, guest, ["g0"], HOST | guest)
    [record] = project.editorial.edit_log
    plans, conflicts = plan_restores(project, [record.id], defaults=DEFAULTS)
    assert not conflicts
    apply_restores(project, plans, defaults=DEFAULTS)
    assert _played(project, "guest") == [("g0", 0.0, 28.0, 26.0)]


def test_restore_doesn_t_choose_between_two_copies(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), ("guest", guest))
    _edit(project, [("cut", 30.0, 32.0)])
    _copy(project, 25.0, 35.0, 70.0)
    for clip in _host_clips(project):
        if clip.timeline_start < 60:
            clip.timeline_start += 0.3
    [record] = project.editorial.edit_log
    _plans, conflicts = plan_restores(project, [record.id], defaults=DEFAULTS)
    assert [conflict.code for conflict in conflicts] == ["seam_copied"]


def test_a_cut_across_a_trim(tmp_path):
    guest = GUESTS["whole take"]
    there = _session(tmp_path, ("host", HOST), ("guest", guest))
    late = _session(tmp_path, ("host", HOST))
    for project in (there, late):
        split_clip(project, "host", 24.0, defaults=DEFAULTS)
        [_before, clip, *_] = sorted(_host_clips(project), key=lambda c: c.timeline_start)
        plan = plan_trim(project, clip.id, "in", clip.source_start + 2.0, EditMode.RIPPLE)
        apply_trim_geometry(project, plan, defaults=DEFAULTS)
        _edit(project, [("cut", 22.0, 27.0)])
    assert _arrive(late, guest, ["g0"], HOST | guest)
    assert _played(late, "guest") == _played(there, "guest")
    assert _played(late, "guest") == [("g0", 0.0, 6.0, 16.0), ("g0", 13.0, 28.0, 22.0)]
    _restore_each(late, there)


@pytest.mark.parametrize("gap", [None, 0.5])
def test_a_silenced_start_and_a_cut_before_the_session(tmp_path, gap):
    guest = {"g0": [ClipSpan(0, 28, 14.0)]}
    there = _session(tmp_path, ("host", HOST), ("guest", guest))
    late = _session(tmp_path, ("host", HOST))
    for project in (there, late):
        _cut(project, "x", 3.0, 5.0, gap=gap)
        [first, *_] = _host_clips(project)
        first.source_start += 5.0
        first.timeline_start += 5.0
    assert _arrive(late, guest, ["g0"], HOST | guest)
    assert _played(late, "guest") == _played(there, "guest")
    assert _played(late, "guest") == [("g0", 0.0, 28.0, 12.0 + (gap or 0.0))]


def test_more_was_trimmed_than_the_session_s_start(tmp_path):
    guest = {"g0": [ClipSpan(0, 28, 14.0)]}
    there = _session(tmp_path, ("host", HOST), ("guest", guest))
    late = _session(tmp_path, ("host", HOST))
    for project in (there, late):
        _trim_head(project, 5.0)
        [before] = [clip for clip in project.clips if clip.source_id == "before"]
        plan = plan_trim(project, before.id, "in", 3.0, EditMode.RIPPLE)
        apply_trim_geometry(project, plan, defaults=DEFAULTS)
    assert _arrive(late, guest, ["g0"], HOST | guest)
    assert _played(late, "guest") == _played(there, "guest") == [("g0", 5.0, 28.0, 11.0)]


def test_a_trim_before_the_session_and_a_guest_who_began_before_the_host(tmp_path):
    host, guest = {"h0": [ClipSpan(0, 30, 16.0)]}, {"g0": [ClipSpan(0, 32, 14.0)]}
    there = _session(tmp_path, ("host", host), ("guest", guest))
    late = _session(tmp_path, ("host", host))
    for project in (there, late):
        [before] = [clip for clip in project.clips if clip.source_id == "before"]
        plan = plan_trim(project, before.id, "in", 3.0, EditMode.RIPPLE)
        apply_trim_geometry(project, plan, defaults=DEFAULTS)
    assert _arrive(late, guest, ["g0"], host | guest)
    assert _played(late, "guest") == _played(there, "guest") == [("g0", 0.0, 32.0, 11.0)]


def test_a_trim_over_the_gap_between_takes(tmp_path):
    guest = {"g0": HOST["h0"], "g1": HOST["h1"]}
    project = _session(tmp_path, ("host", HOST))
    [_first, second] = _host_clips(project)
    second.source_start, second.timeline_start = 1.0, 44.5
    assert _arrive(project, guest, ["g0", "g1"], HOST | guest)
    assert _played(project, "guest") == [("g0", 0.0, 30.0, 14.0), ("g1", 1.0, 18.0, 44.5)]


def test_the_host_was_dragged_to_the_start_of_the_episode(tmp_path):
    host, guest = {"h0": [ClipSpan(0, 30, 5.0)]}, {"g0": [ClipSpan(0, 35, 0.0)]}
    project = EpisodeProject.create("late landing", str(tmp_path))
    [clip] = _land(project, "host", "h0", host["h0"])
    clip.timeline_start = 0.0
    assert _arrive(project, guest, ["g0"], host | guest)
    assert _played(project, "guest") == [("g0", 5.0, 35.0, 0.0)]


def test_a_nudged_word_is_no_time_put_in(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST))
    [whole, *_] = _host_clips(project)
    word = whole.model_copy(
        update={"id": "word", "source_start": 10.0, "source_end": 11.0, "timeline_start": 24.2}
    )
    rest = whole.model_copy(update={"id": "rest", "source_start": 11.2, "timeline_start": 25.2})
    whole.source_end = 10.0
    project.clips += [word, rest]
    assert _arrive(project, guest, ["g0"], HOST | guest)
    assert _played(project, "guest") == [("g0", 0.0, 28.0, 16.0)]


def test_a_trim_that_would_take_what_another_still_plays(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), ("third", THIRD))
    [whole, last] = _host_clips(project)
    rest = whole.model_copy(update={"id": "rest", "source_start": 10.4, "timeline_start": 24.0})
    whole.source_end = 10.0
    last.timeline_start -= 0.4
    project.clips.append(rest)
    [third] = [clip for clip in project.clips if clip.track_id == "third"]
    third.timing = ClipTiming(steps=[TimingStep(at=27.0, delta_sec=0.01)])  # No measure itself.
    assert not _arrive(project, guest, ["g0"], HOST | THIRD | guest)


def test_a_session_with_much_moved_by_hand_says_nothing(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST))
    [whole, *_] = _host_clips(project)
    middle = {"source_start": 10.0, "source_end": 18.0, "timeline_start": 26.0}
    project.clips += [
        whole.model_copy(update={"id": "middle", **middle}),
        whole.model_copy(update={"id": "rest", "source_start": 20.0, "timeline_start": 34.0}),
    ]
    whole.source_end = 10.0
    assert not _arrive(project, guest, ["g0"], HOST | guest)


def test_a_cut_that_only_another_person_knows(tmp_path):
    host, third = {"h0": [ClipSpan(0, 20, 0.0)]}, {"t0": [ClipSpan(0, 40, 0.0)]}
    guest = {"g0": [ClipSpan(0, 40, 0.0)]}
    projects = []
    for people in ((host, third, guest), (host, third)):
        project = EpisodeProject.create("late landing", str(tmp_path))
        for track, recorded in zip(("host", "third", "guest"), people, strict=False):
            [(source_id, spans)] = recorded.items()
            _land(project, track, source_id, spans)
        _edit(project, [("cut", 30.0, 35.0)])
        projects.append(project)
        for clip in project.clips:
            if clip.track_id == "third":  # So it's no measure itself.
                clip.timing = ClipTiming(steps=[TimingStep(at=clip.source_end - 1, delta_sec=0.01)])
    there, late = projects
    edits = edits_since(late, host | third, [["h0"], ["t0"], []], defaults=DEFAULTS)
    take = edits.follow(late, "guest", "g0", guest["g0"], defaults=DEFAULTS)
    places = [(c.source_start, c.source_end, c.timeline_start) for c in take.clips]
    assert places == [(0.0, 30.0, 0.0), (35.0, 40.0, 30.0)]
    assert [place[1:] for place in _played(there, "guest")] == places


def test_someone_with_a_corrected_clock_is_no_measure(tmp_path):
    guest = GUESTS["whole take"]
    there = _session(tmp_path, ("host", HOST), ("third", THIRD), ("guest", guest))
    late = _session(tmp_path, ("host", HOST), ("third", THIRD))
    for project in (there, late):
        _edit(project, [("cut", 20.0, 23.0)])
    [first, *_] = _host_clips(late)
    first.timing = ClipTiming(steps=[TimingStep(at=2.0, delta_sec=0.05)])
    assert _arrive(late, guest, ["g0"], HOST | THIRD | guest)
    assert _played(late, "guest") == _played(there, "guest")
    first.source_id = "elsewhere"
    alone = _session(tmp_path, ("host", HOST))
    for clip in _host_clips(alone):
        clip.timing = ClipTiming(steps=[TimingStep(at=2.0, delta_sec=0.05)])
    assert not _arrive(alone, guest, ["g0"], HOST | guest)


def test_a_guest_who_was_cut_out_whole_comes_back_with_restore(tmp_path):
    guest = {"g0": [ClipSpan(0, 2, 20.0)]}
    project = _session(tmp_path, ("host", HOST))
    _edit(project, [("cut", 18.0, 26.0)])
    assert _arrive(project, guest, ["g0"], HOST | guest)
    assert _played(project, "guest") == []
    [record] = project.editorial.edit_log
    plans, _conflicts = plan_restores(project, [record.id], defaults=DEFAULTS)
    apply_restores(project, plans, defaults=DEFAULTS)
    assert _played(project, "guest") == [("g0", 0.0, 2.0, 20.0)]


def test_what_began_before_the_episode_does_is_left_off(tmp_path):
    host, guest = {"h0": [ClipSpan(2, 20, 0.0)]}, {"g0": [ClipSpan(0, 20, 0.0)]}
    project = EpisodeProject.create("late landing", str(tmp_path))
    _land(project, "host", "h0", host["h0"])
    recorded = {"h0": [ClipSpan(0, 20, 0.0)], **guest}
    assert _arrive(project, guest, ["g0"], recorded)
    assert _played(project, "guest") == [("g0", 2.0, 20.0, 0.0)]


def test_a_recording_that_left_is_not_brought_back(tmp_path):
    guest = GUESTS["whole take"]
    project = _session(tmp_path, ("host", HOST), ("guest", guest))
    _edit(project, [("cut", 20.0, 23.0)])
    project.clips = [clip for clip in project.clips if clip.source_id != "g0"]
    forget_source(project, "g0")
    [record] = project.editorial.edit_log
    assert [seam.track_id for seam in record.inverse.tracks] == ["host"]
    assert {edge.track_id for edge in record.inverse.edges} == {"host"}


@pytest.mark.parametrize("first", [0, 1])
def test_restore_the_same_words_cut_in_a_teaser_and_its_passage(tmp_path, first):
    project = EpisodeProject.create("teaser", str(tmp_path))
    _land(project, "host", "h0", [ClipSpan(0, 60, 0.0)])
    _copy(project, 30.0, 35.0, 0.0)
    before = _played(project, "host")
    _edit(project, [("cut", 39.5, 41.0), ("cut", 4.5, 5.0)])
    # Both now end at 34.5, so that second is beside either cut.
    ids = [record.id for record in project.editorial.edit_log]
    for record_id in (ids[first], ids[1 - first]):
        plans, conflicts = plan_restores(project, [record_id], defaults=DEFAULTS)
        assert not conflicts
        apply_restores(project, plans, defaults=DEFAULTS)
    assert _played(project, "host") == before


@pytest.mark.parametrize(
    ("then", "code"),
    [(("silence", 20.0, 25.0), "seam_copied"), (("cut", 19.0, 20.0), "seam_gone")],
    ids=["an ad", "the words before it"],
)
def test_restore_doesn_t_go_into_a_copy_at_the_end(tmp_path, then, code):
    project = EpisodeProject.create("recap", str(tmp_path))
    _land(project, "host", "h0", [ClipSpan(0, 60, 0.0)])
    _range_cut(project, "first", 20.0, 22.0)
    _copy(project, 18.0, 24.0, 58.0)
    _edit(project, [then])  # The two sides of the cut meet only in the copy now.
    record = project.editorial.edit_log[0]
    plans, conflicts = plan_restores(project, [record.id], defaults=DEFAULTS)
    assert not plans
    assert [conflict.code for conflict in conflicts] == [code]


def test_restore_doesn_t_go_into_a_copy_of_the_ending(tmp_path):
    project = EpisodeProject.create("recap", str(tmp_path))
    _land(project, "host", "h0", [ClipSpan(0, 60, 0.0)])
    _range_cut(project, "first", 55.0, 56.0)
    _copy(project, 53.0, 59.0, 59.0)
    _edit(project, [("cut", 51.0, 55.0)])  # Less is left of the ending than of its copy.
    plans, _conflicts = plan_restores(
        project, [project.editorial.edit_log[0].id], defaults=DEFAULTS
    )
    assert not plans


def test_a_late_guest_pauses_for_an_ad_while_the_others_were_away(tmp_path):
    host = {"h0": [ClipSpan(0, 10, 0.0)], "h1": [ClipSpan(0, 20, 40.0)]}
    guest = {"g0": [ClipSpan(0, 45, 15.0)]}
    late = _session(tmp_path, ("host", host))
    _edit(late, [("silence", 40.0, 45.0)])
    assert _arrive(late, guest, ["g0"], host | guest)
    assert _played(late, "guest") == [("g0", 0.0, 25.0, 15.0), ("g0", 25.0, 45.0, 45.0)]

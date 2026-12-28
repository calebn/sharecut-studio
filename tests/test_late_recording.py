"""A recording that arrives after the episode was cut joins with those cuts (#1449)."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

import test_split_align as conversation
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import late_recording
from podcast_mcp.edits.align_apply import apply_alignment_plans
from podcast_mcp.edits.align_plan import UNCONFIRMED_HOLD, AlignResult, ClipAlignPlan
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.late_recording import join_earlier_cuts
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.timeline_ops import insert_gap
from podcast_mcp.engines.clips_ops import update_timeline_duration
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.models import (
    Clip,
    CutIntent,
    EditMode,
    EpisodeProject,
    SourceRecording,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.pipeline.steps import align_tracks
from ripple_restore_helpers import LENGTH, build, cut

DEFAULTS = load_defaults()
Place = tuple[float, float, float]


def _cut(
    project: EpisodeProject,
    decision_id: str,
    start: float,
    end: float,
    gap: float | None = None,
    track: str = "host",
) -> None:
    decision = cut(decision_id, start, end, gap=gap)
    decision.track_id = track
    project.edit_decisions.append(decision)
    approve_edits(
        project,
        [decision_id],
        defaults=DEFAULTS,
        application_intent=CutIntent.HUMAN_BOUNDARIES,
    )


def _restore(project: EpisodeProject, *ids: str) -> None:
    records = [r.id for r in project.editorial.edit_log if set(r.decision_ids) & set(ids)]
    plans, conflicts = plan_restores(project, records, defaults=DEFAULTS)
    assert not conflicts
    apply_restores(project, plans, defaults=DEFAULTS)


def _played(project: EpisodeProject, track_id: str) -> list[Place]:
    """What the track plays, without room tone; pieces that go on without a break are one."""
    out: list[Place] = []
    pads = {
        clip_id
        for record in project.editorial.edit_log
        if record.inverse.pad is not None
        for clip_id in record.inverse.pad.clip_ids
    }
    clips = [c for c in project.clips if c.track_id == track_id and c.id not in pads]
    for clip in sorted(clips, key=lambda c: c.timeline_start):
        if out:
            start, end, at = out[-1]
            joins = abs(end - clip.source_start) < 1e-6
            if joins and abs(at + end - start - clip.timeline_start) < 1e-6:
                out[-1] = (start, clip.source_end, at)
                continue
        out.append((clip.source_start, clip.source_end, clip.timeline_start))
    return [(round(a, 4), round(b, 4), round(at, 4)) for a, b, at in out]


def _words(project: EpisodeProject, track_id: str) -> list[str]:
    [transcript] = [t for t in project.transcripts if t.track_id == track_id]
    return [word.text for word in transcript.words]


def _found(
    monkeypatch: pytest.MonkeyPatch,
    offset: float,
    method: str = "gaps",
    timing: ClipTiming | None = None,
) -> list[EpisodeProject]:
    """Have Line up find *offset* for the guest; the projects it was asked to measure."""
    seen: list[EpisodeProject] = []

    def plan(project: EpisodeProject, **_kwargs: object) -> AlignResult:
        seen.append(project)
        return AlignResult(plans=[ClipAlignPlan("guest", "late", offset, method, timing=timing)])

    monkeypatch.setattr(late_recording, "plan_conversation_alignment", plan)
    return seen


def _range_cut(project: EpisodeProject, name: str, start: float, end: float) -> None:
    lanes = [track.id for track in project.tracks]
    edit_selected_range(
        project,
        [build_range_target(project, [RangeInterval(start=start, end=end)], lanes)],
        "cut",
        mode=EditMode.RIPPLE,
        propose=False,
        reason="host:range",
        action_id=name,
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=DEFAULTS,
    )


def _fades(project: EpisodeProject, track_id: str) -> list[int]:
    """The fades at the cuts, so not those at the two ends of the track."""
    clips = [c for c in project.clips if c.track_id == track_id]
    clips.sort(key=lambda c: c.timeline_start)
    return [fade for c in clips for fade in (c.fade_in_ms, c.fade_out_ms)][1:-1]


def _undo_facts(project: EpisodeProject) -> list[object]:
    """What the cuts say Restore has to put back on the guest."""
    facts: list[object] = []
    for record in project.editorial.edit_log:
        [seam] = [s for s in record.inverse.tracks if s.track_id == "guest"]
        facts += [(c.source_start, c.source_end, c.timeline_start) for c in seam.removed]
        facts += [seam.pre, seam.post]
        edges = [e for e in record.inverse.edges if e.track_id == "guest"]
        facts.append({(e.side, e.source_sec) for e in edges})
    return facts


def _episode(tmp_path: Path, offset: float = 0.0) -> EpisodeProject:
    project = build(tmp_path)
    [guest] = [c for c in project.clips if c.track_id == "guest"]
    guest.timing = None
    guest.source_start, guest.timeline_start = max(0.0, -offset), max(0.0, offset)
    project.transcripts = [
        Transcript(
            track_id=track,
            words=[
                TranscriptWord(text=f"{track}{n}", start=n + 0.3 - late, end=n + 0.7 - late)
                for n in range(1, 10)
            ],
        )
        for track, late in (("host", 0.0), ("guest", offset))
    ]
    return project


def _without_guest(project: EpisodeProject) -> EpisodeProject:
    alone = project.model_copy(deep=True)
    alone.tracks = [t for t in alone.tracks if t.id != "guest"]
    alone.clips = [c for c in alone.clips if c.track_id != "guest"]
    alone.transcripts = [t for t in alone.transcripts if t.track_id != "guest"]
    return alone


def _guest_arrives(project: EpisodeProject, episode: EpisodeProject) -> None:
    project.tracks.append(episode.track_by_id("guest"))
    project.transcripts += [t for t in episode.transcripts if t.track_id == "guest"]
    whole = full_span_clip("guest", LENGTH)
    project.clips.append(whole.model_copy(update={"id": "late"}))


@pytest.mark.parametrize("offset", [0.0, 0.8, -0.6], ids=["together", "later", "earlier"])
@pytest.mark.parametrize(
    "cuts",
    [
        {"x": (2.0, 3.0), "y": (6.0, 7.1)},
        {"x": (0.0, 1.5), "y": (5.0, 6.0)},
        {"x": (3.0, 4.0), "y": (10.5, LENGTH)},
        {"x": (2.0, 3.0, 0.3), "y": (6.0, 7.1, 0.4)},
    ],
    ids=["in the middle", "at the start", "at the end", "with a gap left"],
)
def test_a_late_guest_is_cut_like_one_who_was_there(tmp_path, monkeypatch, offset, cuts):
    there = _episode(tmp_path, offset)
    late = _without_guest(there)
    guest = there.model_copy(deep=True)
    for name, span in cuts.items():
        _cut(there, name, *span)
        _cut(late, name, *span)
    _guest_arrives(late, guest)
    [measured] = [_found(monkeypatch, offset)]
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert len(measured) == 1
    assert _undo_facts(late) == _undo_facts(there)
    # Line up measured the episode as it was recorded.
    assert _played(measured[0], "host") == [(0.0, LENGTH, 0.0)]
    assert len(_words(measured[0], "host")) == 9

    for names in ((), ("y",), ("x",)):
        if names:
            _restore(there, *names)
            _restore(late, *names)
        assert _played(late, "guest") == _played(there, "guest")
        assert _played(late, "host") == _played(there, "host")
        assert _words(late, "guest") == _words(there, "guest")
        assert late.timeline.duration_sec == pytest.approx(there.timeline.duration_sec)
    assert _fades(late, "guest") == _fades(there, "guest")
    assert _played(late, "guest") == [(max(0.0, -offset), LENGTH, max(0.0, offset))]


def test_a_cut_around_an_earlier_one(tmp_path, monkeypatch):
    there = _episode(tmp_path)
    late, guest = _without_guest(there), there.model_copy(deep=True)
    for project in (there, late):
        _cut(project, "x", 5.0, 6.0)
        _range_cut(project, "y", 4.5, 5.6)
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    join_earlier_cuts(late, defaults=DEFAULTS)
    assert _played(late, "guest") == _played(there, "guest") == [(0.0, 4.5, 0.0), (6.6, 12.0, 4.5)]
    for project in (there, late):
        for record in reversed(list(project.editorial.edit_log)):
            plans, conflicts = plan_restores(project, [record.id], defaults=DEFAULTS)
            assert not conflicts
            apply_restores(project, plans, defaults=DEFAULTS)
    assert _played(late, "guest") == _played(there, "guest") == [(0.0, LENGTH, 0.0)]


def test_an_episode_that_starts_late_and_a_cut_beside_a_hole(tmp_path, monkeypatch):
    there = _episode(tmp_path)
    late, guest = _without_guest(there), there.model_copy(deep=True)
    for project in (there, late):
        for clip in project.clips:
            clip.timeline_start += 0.5
        [host] = [c for c in project.clips if c.track_id == "host"]
        rest = host.model_copy(update={"id": "b", "source_start": 6.0, "timeline_start": 6.5})
        project.clips.append(rest)
        host.source_end = 4.0
        update_timeline_duration(project)
        _range_cut(project, "x", 5.5, 7.0)
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert _played(late, "guest") == _played(there, "guest") == [(0.0, 5.0, 0.5), (6.5, 12.0, 5.5)]


def test_a_cut_that_begins_before_anybody_does(tmp_path, monkeypatch):
    there = _episode(tmp_path)
    late, guest = _without_guest(there), there.model_copy(deep=True)
    for project in (there, late):
        for clip in project.clips:
            clip.timeline_start += 2.0
        update_timeline_duration(project)
        _range_cut(project, "x", 1.0, 4.0)
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert _played(late, "guest") == _played(there, "guest") == [(2.0, LENGTH, 1.0)]


def test_a_cut_where_the_reference_has_nothing(tmp_path, monkeypatch):
    late = build(tmp_path, layout="hole-left")
    guest = late.model_copy(deep=True)
    late = _without_guest(late)
    host_a, host_b, extra, *_rest = sorted(late.clips, key=lambda c: (c.track_id != "host", c.id))
    host_a.source_end, host_b.source_start, host_b.timeline_start = 3.0, 6.0, 6.0
    extra.source_end = LENGTH
    extra.timing = ClipTiming(steps=[TimingStep(at=8.0, delta_sec=0.02)])
    late.clips = [host_a, host_b, extra]
    _range_cut(late, "x", 4.0, 6.0)
    assert not late.editorial.edit_log[0].inverse.tracks[0].removed
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    join_earlier_cuts(late, defaults=DEFAULTS)
    assert _played(late, "guest") == [(0.0, 4.0, 0.0), (6.0, LENGTH, 4.0)]


@pytest.mark.parametrize("host", [(0.0, 5.0), (8.0, LENGTH)], ids=["stopped", "came in"])
def test_a_cut_that_only_another_person_knows(tmp_path, monkeypatch, host):
    """The usual reference was not recording yet, or no longer, when that part was said."""
    late = build(tmp_path, layout="hole-left")
    guest = late.model_copy(deep=True)
    late = _without_guest(late)
    first = {c.track_id: c for c in late.clips}
    first["host"].source_start = first["host"].timeline_start = host[0]
    first["host"].source_end = host[1]
    first["extra"].source_start = first["extra"].timeline_start = 0.0
    first["extra"].source_end = LENGTH
    late.clips = [first["host"], first["extra"]]
    for name, span in {"x": (2.0, 3.0), "y": (5.0, 6.0), "z": (8.0, 8.5)}.items():
        _cut(late, name, *span, track="extra")
    assert not all("host" in record.track_ids for record in late.editorial.edit_log)
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert _played(late, "guest") == _played(late, "extra")
    assert len(_played(late, "guest")) == 4


def test_a_rounding_below_zero_is_zero(tmp_path, monkeypatch):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 2.0, 3.0)
    _guest_arrives(late, episode)
    _found(monkeypatch, -8.9e-16)
    join_earlier_cuts(late, defaults=DEFAULTS)
    _cut(late, "y", 0.5, 1.0)
    assert min(c.timeline_start for c in late.clips) == 0.0
    assert _played(late, "guest") == _played(late, "host")


def test_a_gap_that_is_not_right_at_its_cut(tmp_path, monkeypatch):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 2.0, 3.0, 0.3)
    late.editorial.edit_log[0].inverse.pad.offset_from_seam = -0.5
    _guest_arrives(late, episode)
    _found(monkeypatch, 0.0)
    join_earlier_cuts(late, defaults=DEFAULTS)
    assert _played(late, "guest") == [(0.0, 1.5, 0.0), (1.5, 2.0, 1.8), (3.0, LENGTH, 2.3)]


def test_only_the_reference_s_own_recording_says_where_a_cut_was(tmp_path, monkeypatch):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 2.0, 3.0, 0.3)
    host = [c for c in late.clips if c.track_id == "host"]
    [record] = late.editorial.edit_log
    pickup = host[0].model_copy(update={"id": "p", "source_id": "pickup", "source_start": 7.0})
    late.sources.append(SourceRecording(id="pickup", path="raw/guest.wav", duration_sec=LENGTH))
    late.clips.append(pickup.model_copy(update={"timeline_start": 11.3}))
    [seam] = record.inverse.tracks
    seam.removed.insert(0, pickup)
    assert record.inverse.pad.clip_ids
    own = late_recording._own_clips(late, late.track_by_id("host"))
    assert [(c.source_start, c.source_end) for c in own] == [(0.0, 2.0), (3.0, LENGTH)]

    _guest_arrives(late, episode)
    _found(monkeypatch, 0.0)
    join_earlier_cuts(late, defaults=DEFAULTS)
    assert _played(late, "guest") == [(0.0, 2.0, 0.0), (3.0, LENGTH, 2.3)]


def test_a_corrected_clock_goes_with_the_pieces(tmp_path, monkeypatch):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 2.0, 3.0)
    _guest_arrives(late, episode)
    _found(monkeypatch, 0.0, timing=ClipTiming(steps=[TimingStep(at=8.0, delta_sec=0.02)]))
    join_earlier_cuts(late, defaults=DEFAULTS)
    first, second = sorted(
        (c for c in late.clips if c.track_id == "guest"), key=lambda c: c.timeline_start
    )
    assert first.timing is None
    assert [step.at for step in second.timing.steps] == [8.0]


def _lift_a_cough(clips: list[Clip]) -> None:
    clips.append(
        clips[-1].model_copy(update={"id": "z", "source_start": 9.0, "timeline_start": 8.0})
    )
    clips[-2].source_end = 8.0


def _trim_both_ends(clips: list[Clip]) -> None:
    clips[0].source_start = clips[0].timeline_start = 1.0
    clips[-1].source_end = 11.0


def _nudge_a_word(clips: list[Clip]) -> None:
    last = clips[-1]
    word = {"id": "w", "source_start": 6.0, "source_end": 6.4, "timeline_start": 5.1}
    rest = {"id": "z", "source_start": 6.4, "timeline_start": 5.4}
    clips += [last.model_copy(update=word), last.model_copy(update=rest)]
    last.source_end = 6.0


@pytest.mark.parametrize("change", [_lift_a_cough, _trim_both_ends, _nudge_a_word])
def test_what_changed_on_the_reference_alone_is_no_cut(tmp_path, monkeypatch, change):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 2.0, 3.0)
    host = sorted(late.clips, key=lambda c: c.timeline_start)
    change(host)
    late.clips = host
    _guest_arrives(late, episode)
    _found(monkeypatch, 0.0)
    join_earlier_cuts(late, defaults=DEFAULTS)
    assert _played(late, "guest") == [(0.0, 2.0, 0.0), (3.0, LENGTH, 2.0)]


@pytest.mark.parametrize("offset", [0.0, 0.8, -0.6], ids=["together", "later", "earlier"])
@pytest.mark.parametrize(
    "ads",
    [[(5.0, 30.0)], [(2.0, 30.0)], [(10.5, 30.0)], [(8.0, 3.0), (4.0, 30.0)]],
    ids=["in the middle", "at the cut", "near the end", "two"],
)
def test_time_put_in_since_is_put_into_a_late_guest_too(tmp_path, monkeypatch, offset, ads):
    there = _episode(tmp_path, offset)
    late, guest = _without_guest(there), there.model_copy(deep=True)
    for project in (there, late):
        _cut(project, "x", 2.0, 3.0)
        for at, sec in ads:
            insert_gap(project, at, sec, defaults=DEFAULTS, shift_anchors=True)
    _guest_arrives(late, guest)
    [measured] = [_found(monkeypatch, offset)]
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert _played(measured[0], "host") == [(0.0, LENGTH, 0.0)]
    assert _played(late, "guest") == _played(there, "guest")
    assert len(_played(late, "guest")) >= 2
    assert _words(late, "guest") == _words(there, "guest")


@pytest.mark.parametrize("span", [(4.0, 5.0), (15.0, 16.0)], ids=["before it", "after it"])
def test_a_cut_beside_put_in_time_can_be_restored_with_a_late_guest(tmp_path, monkeypatch, span):
    there = _episode(tmp_path)
    late, guest = _without_guest(there), there.model_copy(deep=True)
    for project in (there, late):
        insert_gap(project, 5.0, 10.0, defaults=DEFAULTS, shift_anchors=True)
        _range_cut(project, "x", *span)
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert _undo_facts(late) == _undo_facts(there)
    for project in (there, late):
        cuts = [record.id for record in project.editorial.edit_log]
        plans, conflicts = plan_restores(project, cuts, defaults=DEFAULTS)
        assert not conflicts
        apply_restores(project, plans, defaults=DEFAULTS)
    assert _played(late, "guest") == _played(there, "guest") == _played(late, "host")


@pytest.mark.parametrize("extra", [(0.0, 4.0), (8.0, LENGTH)], ids=["stopped", "came in"])
def test_put_in_time_that_nobody_else_confirms_leaves_a_late_guest_alone(
    tmp_path, monkeypatch, extra
):
    """The host may as well have been dragged alone, so its place is unsure."""
    late = build(tmp_path, layout="hole-left")
    guest = late.model_copy(deep=True)
    late = _without_guest(late)
    first = {c.track_id: c for c in late.clips}
    late.clips = [first["host"], first["extra"]]
    for clip, span in zip(late.clips, ((0.0, LENGTH), extra), strict=True):
        clip.source_start, clip.source_end = span
        clip.timeline_start, clip.timing = span[0], None
    _range_cut(late, "x", 2.0, 3.0)
    insert_gap(late, 5.0, 10.0, defaults=DEFAULTS, shift_anchors=True)
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == []
    assert _played(late, "guest") == [(0.0, LENGTH, 0.0)]


def test_a_clip_that_only_the_reference_plays_later_is_no_put_in_time(tmp_path, monkeypatch):
    late = build(tmp_path, layout="hole-left")
    guest = late.model_copy(deep=True)
    late = _without_guest(late)
    for clip in late.clips:
        clip.source_start = clip.timeline_start = 0.0
        clip.source_end, clip.timing = LENGTH, None
    late.clips = [next(c for c in late.clips if c.track_id == name) for name in ("host", "extra")]
    _range_cut(late, "x", 2.0, 3.0)
    [host] = [c for c in late.clips if c.track_id == "host" and c.timeline_start > 1.0]
    dragged = {"id": "d", "source_start": 11.5, "timeline_start": 12.5}
    late.clips.append(host.model_copy(update=dragged))
    host.source_end = 11.5
    _guest_arrives(late, guest)
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert _played(late, "guest") == _played(late, "extra") == [(0.0, 2.0, 0.0), (3.0, LENGTH, 2.0)]


def test_a_clip_that_names_its_file_can_be_restored_too(tmp_path, monkeypatch):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 2.0, 3.0)
    _guest_arrives(late, episode)
    path = late.track_by_id("guest").media.path
    late.sources.append(SourceRecording(id="file", path=path, duration_sec=LENGTH))
    late.clips[-1].source_id = "file"
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    _restore(late, "x")
    assert _played(late, "guest") == [(0.0, LENGTH, 0.0)]


def test_a_recording_that_no_cut_touches_is_done_after_once(tmp_path, monkeypatch):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 9.0, 10.0)
    _guest_arrives(late, episode)
    late.track_by_id("guest").media.duration_sec = late.clips[-1].source_end = 5.0
    _found(monkeypatch, 0.0)
    assert join_earlier_cuts(late, defaults=DEFAULTS) == ["guest"]
    assert join_earlier_cuts(late, defaults=DEFAULTS) == []
    assert _played(late, "guest") == [(0.0, 5.0, 0.0)]


def _several_pieces(project: EpisodeProject) -> None:
    [clip] = [c for c in project.clips if c.track_id == "guest"]
    project.clips.append(
        clip.model_copy(update={"id": "b", "source_start": 5.0, "timeline_start": 5.0})
    )
    clip.source_end = 5.0


def _known_to_a_cut(project: EpisodeProject) -> None:
    project.editorial.edit_log[0].track_ids.append("guest")


def _from_a_later_session(project: EpisodeProject) -> None:
    next(c for c in project.clips if c.track_id == "guest").timeline_start = 65.0


def _moved_by_more_than_the_log(project: EpisodeProject) -> None:
    # Half a minute put in while the host says nothing is in no record that says where.
    for clip in project.clips:
        if clip.track_id == "host" and clip.timeline_start > 1.0:
            clip.source_start += 1.0
            clip.timeline_start += 31.0


def _no_cut_left(project: EpisodeProject) -> None:
    project.editorial.edit_log = []


def _corrected_reference(project: EpisodeProject) -> None:
    host: Clip = next(c for c in project.clips if c.track_id == "host")
    host.timing = ClipTiming(steps=[TimingStep(at=1.0, delta_sec=0.02)])


@pytest.mark.parametrize(
    ("change", "method"),
    [
        (_several_pieces, "gaps"),
        (_known_to_a_cut, "gaps"),
        (_no_cut_left, "gaps"),
        (_corrected_reference, "gaps"),
        (_from_a_later_session, "gaps"),
        (_moved_by_more_than_the_log, "gaps"),
        (lambda _project: None, UNCONFIRMED_HOLD),
        (lambda _project: None, "weak_hold"),
        (lambda _project: None, "manual"),
    ],
)
def test_a_recording_that_stays_as_it_is(tmp_path, monkeypatch, change, method):
    episode = _episode(tmp_path)
    late = _without_guest(episode)
    _cut(late, "x", 2.0, 3.0)
    _guest_arrives(late, episode)
    _found(monkeypatch, 0.4, method)
    change(late)
    before = late.model_dump()
    assert join_earlier_cuts(late, defaults=DEFAULTS) == []
    assert late.model_dump() == before


episode = conversation.episode


def test_line_up_after_a_cut_keeps_everybody_together(episode):
    late = episode.model_copy(deep=True)
    align_tracks(episode, DEFAULTS)
    [whole] = [c for c in episode.clips if c.track_id == conversation.ANA]
    offset = whole.timeline_start - whole.source_start
    assert offset

    guest = [c for c in late.clips if c.track_id == conversation.ANA]
    late.clips = [c for c in late.clips if c.track_id == conversation.HOST]
    kept, late.tracks = late.tracks, late.tracks[:1]
    _cut(late, "x", 20.0, 21.0)
    late.clips += guest
    late.tracks = kept
    assert "cut where the episode already was" in align_tracks(late, DEFAULTS)

    lanes = [
        sorted((c for c in late.clips if c.track_id == lane), key=lambda c: c.timeline_start)
        for lane in (conversation.HOST, conversation.ANA)
    ]
    for host, ana in zip(*lanes, strict=True):
        assert (host.timeline_start - host.source_start) + offset == pytest.approx(
            ana.timeline_start - ana.source_start
        )
    assert all(a.timeline_end <= b.timeline_start + 1e-6 for a, b in pairwise(lanes[1]))
    # Lining up again moves nothing, so the cut can still be restored on both.
    places = [_played(late, lane) for lane in (conversation.HOST, conversation.ANA)]
    align_tracks(late, DEFAULTS)
    assert [_played(late, lane) for lane in (conversation.HOST, conversation.ANA)] == places
    _restore(late, "x")
    assert len(_played(late, conversation.ANA)) == 1


def _lined_up(
    tmp_path: Path,
    host: list[Place],
    guest: list[Place],
    offsets: list[float],
    method: str = "gaps",
) -> list[tuple[Place, str | None]]:
    """Line up puts the guest's clips at *offsets* from the host's file; where they end up."""
    project = _episode(tmp_path)

    def clips(track: str, pieces: list[Place]) -> list[Clip]:
        return [
            Clip(id=f"{track}{n}", track_id=track, source_start=a, source_end=b, timeline_start=at)
            for n, (a, b, at) in enumerate(pieces)
        ]

    moving = clips("guest", guest)
    # The last ones first: their order in the project says nothing.
    project.clips = [*clips("host", host), *reversed(moving)]
    plans = [
        ClipAlignPlan("guest", c.id, offset, method)
        for c, offset in zip(moving, offsets, strict=True)
    ]
    result = AlignResult(plans=plans, reference_track_id="host")
    apply_alignment_plans(project, result, defaults=DEFAULTS)
    refused = {plan.clip_id: plan.skipped_reason for plan in plans}
    return [
        (
            (round(c.source_start, 4), round(c.source_end, 4), round(c.timeline_start, 4)),
            refused[c.id],
        )
        for c in moving
    ]


@pytest.mark.parametrize(
    ("method", "after_the_cut", "starts"),
    [("gaps", -0.1, 6.1), ("bleed_lag", -2.3, 6.3)],
    ids=["one offset for the file", "a lag at each clip"],
)
def test_a_clip_past_the_reference_counts_the_cuts_once(tmp_path, method, after_the_cut, starts):
    # A lag measured at the tail, against the host's only clip, has the cut's 2 s in it.
    assert _lined_up(
        tmp_path,
        [(0.0, 4.0, 0.0)],
        [(0.0, 4.0, 0.0), (6.0, 11.0, 4.0)],
        [-0.1, after_the_cut],
        method,
    ) == [((0.1, 4.1, 0.0), None), ((starts, starts + 5.0, 4.0), None)]


@pytest.mark.parametrize(
    ("offset", "host", "guest"),
    [
        # The whole lane was dragged by hand, then cut. Line up leaves it.
        (0.0, [(0.0, 6.0, 0.0)], [(0.0, 7.0, 2.0), (8.0, 12.0, 9.0)]),
        # Only one part was dragged, and Line up puts that one back: the first, then the last.
        (-0.5, [(0.0, 6.0, 0.0)], [(0.5, 2.0, 0.4), (2.5, 6.5, 2.0), (9.5, 12.0, 7.0)]),
        (-0.5, [(0.0, 6.0, 0.0)], [(0.5, 4.5, 0.0), (4.5, 9.5, 4.5), (10.5, 12.0, 9.5)]),
        # The host is in short pieces, which together play longer beside the first part.
        (
            -0.5,
            [(0.0, 1.4, 0.0), (1.5, 2.9, 1.5), (3.0, 6.0, 3.0)],
            [(0.5, 4.5, 0.0), (4.5, 6.5, 4.2), (9.5, 12.0, 7.0)],
        ),
        # A cut ran over the host's end, and the two meet there by a rounding.
        (
            0.0,
            [(0.0, 2.0, 0.0), (3.0, 7.0, 2.0)],
            [(0.0, 2.0, 0.0), (3.0, 7.0, 2.0), (9.0, 12.0, 6.0 - 7e-15)],
        ),
    ],
    ids=[
        "dragged",
        "first part dragged",
        "last part dragged",
        "host in pieces",
        "meets the reference",
    ],
)
def test_a_clip_past_the_reference_stays_when_its_lane_does(tmp_path, offset, host, guest):
    placed = _lined_up(tmp_path, host, guest, [offset] * len(guest))
    assert placed[-1] == ((*guest[-1][:2], round(guest[-1][2], 4)), None)


def test_a_clip_that_can_t_follow_its_lane_doesn_t_hold_it_back(tmp_path):
    placed = _lined_up(
        tmp_path,
        [(0.0, 6.0, 0.0)],
        [(0.0, 6.0, 0.0), (8.0, 11.5, 6.0), (11.5, 12.0, 9.5)],
        [-0.8, -0.8, -0.8],
    )
    assert [reason for _piece, reason in placed] == [None] * 3
    assert [piece for piece, _reason in placed[:2]] == [(0.8, 6.8, 0.0), (8.8, 12.0, 6.0)]


def test_a_pickup_does_not_say_how_the_recording_moves(tmp_path):
    project = _episode(tmp_path)
    [host], [guest] = ([c for c in project.clips if c.track_id == t] for t in ("host", "guest"))
    host.source_end = 6.0
    guest.source_end = 2.0
    pickup = {"id": "p", "source_id": "take 2", "source_start": 1.0, "source_end": 5.0}
    tail = {"id": "tail", "source_start": 8.0, "source_end": 10.0, "timeline_start": 7.0}
    for update in ({**pickup, "timeline_start": 2.0}, tail):
        project.clips.append(guest.model_copy(update=update))
    plans = [
        ClipAlignPlan("guest", "p", 0.5, "gaps"),
        ClipAlignPlan("guest", guest.id, -0.1, "gaps"),
        ClipAlignPlan("guest", "tail", -0.1, "gaps"),
    ]
    result = AlignResult(plans=plans, reference_track_id="host")
    apply_alignment_plans(project, result, defaults=DEFAULTS)
    assert _played(project, "guest")[-1] == (8.1, 10.1, 7.0)


def test_a_pickup_of_the_reference_does_not_place_the_recording(tmp_path):
    project = _episode(tmp_path)
    [host], [guest] = ([c for c in project.clips if c.track_id == t] for t in ("host", "guest"))
    host.source_end = 3.0
    pickup = {"id": "p", "source_id": "take 2", "source_end": 6.0, "timeline_start": 3.0}
    rest = {"id": "rest", "source_start": 10.0, "source_end": LENGTH, "timeline_start": 9.0}
    project.clips += [host.model_copy(update=u) for u in (pickup, rest)]
    guest.source_end = 2.0
    after = {"id": "after", "source_start": 3.0, "source_end": 11.0, "timeline_start": 2.0}
    project.clips.append(guest.model_copy(update=after))
    plans = [ClipAlignPlan("guest", clip_id, 0.0, "gaps") for clip_id in (guest.id, "after")]
    result = AlignResult(plans=plans, reference_track_id="host")
    apply_alignment_plans(project, result, defaults=DEFAULTS)
    assert _played(project, "guest") == [(0.0, 2.0, 0.0), (3.0, 11.0, 2.0)]

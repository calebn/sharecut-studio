"""Waiting suggestions and saved social clips keep pointing at their own audio."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from pause_policy_public_helpers import room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_remap import follow_trim
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.pending_ops import propose_chapter
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import (
    RangeChangedError,
    build_range_target,
    range_is_current,
)
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, apply_trim_geometry, plan_trim
from podcast_mcp.edits.segment_insert import SegmentAudio, insert_segment
from podcast_mcp.edits.timeline_follow import follow_replace
from podcast_mcp.edits.timeline_ops import (
    duplicate_segment,
    insert_gap,
    move_segment,
    paste_segment,
    ripple_delete_range,
    split_clips_at,
)
from podcast_mcp.edits.transcript_cuts import append_split_decision, cut_words
from podcast_mcp.models import (
    ChapterMarker,
    EditDecision,
    EditMode,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
)
from podcast_mcp.models.editorial import (
    CutIntent,
    CutSpeech,
    CutSpeechTrack,
    ExactRangeTarget,
    RangeInterval,
)
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.timeline import ClipBleedRestore, ClipMuteRegion, SourceSpan
from podcast_mcp.pipeline.runner import _run_step_published
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.segments.model import MediaEntry, SegmentClip, SegmentFile
from podcast_mcp.services.document import EditService
from podcast_mcp.util.coded_error import CodedValueError
from ripple_restore_helpers import WORDS, build, cut, workspace

UM, DELTA = (next(i for i, w in enumerate(WORDS) if w[0] == text) for text in ("um", "delta"))


@pytest.fixture
def dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _suggest_word(project: EpisodeProject, index: int) -> EditDecision:
    return cut_words(
        project, "host", index, index, use_inaudible_opt=False, defaults=load_defaults()
    )


def _now(project: EpisodeProject, decision: EditDecision) -> EditDecision:
    return next(e for e in project.edit_decisions if e.id == decision.id)


def _place(project: EpisodeProject, decision: EditDecision) -> tuple[float, float]:
    span = _now(project, decision).source_timeline_span
    assert span is not None
    return span.start, span.end


def _ripple_cut(project: EpisodeProject, start: float, end: float) -> None:
    ripple_delete_range(
        project,
        RippleRemoval.of([TrackExtent("host", start, end)]),
        remap_anchors=True,
        defaults=load_defaults(),
    )


def _trim_the_opening(project: EpisodeProject) -> None:
    first = next(c for c in project.clips if c.track_id == "host" and c.timeline_start == 0.0)
    plan = plan_trim(project, first.id, "in", 1.0, EditMode.RIPPLE)
    apply_trim_geometry(project, plan, defaults=load_defaults())
    follow_trim(project, plan)


# Each edit, and what it adds to a moment at 6 seconds.
EDITS: dict[str, tuple[Callable[[EpisodeProject], object], float]] = {
    "cut": (lambda p: _ripple_cut(p, 2.0, 2.5), -0.5),
    "gap": (lambda p: insert_gap(p, 2.0, 1.5, defaults=load_defaults(), shift_anchors=True), 1.5),
    "carried": (lambda p: move_segment(p, 5.5, 8.0, 1.0, defaults=load_defaults()), -4.5),
    "passed": (lambda p: move_segment(p, 1.0, 2.0, 10.0, defaults=load_defaults()), -1.0),
    "paste": (
        lambda p: paste_segment(
            p,
            2.0,
            0.5,
            [
                {
                    "track_id": "guest",
                    "source_id": None,
                    "source_start": 0.0,
                    "source_end": 0.5,
                    "relative_start": 0.0,
                }
            ],
            mode=EditMode.RIPPLE,
            defaults=load_defaults(),
        ),
        0.5,
    ),
    "trim": (_trim_the_opening, -1.0),
}


def _add_social_clip(project: EpisodeProject, start: float, end: float) -> None:
    project.social_clip_candidates = [
        SocialClipCandidate(
            id="clip", track_id="host", start=start, end=end, approved=True, exported_path="a.wav"
        )
    ]


def _social_clip(project: EpisodeProject) -> tuple[float, float]:
    [clip] = project.social_clip_candidates
    return clip.start, clip.end


@pytest.mark.parametrize("name", EDITS)
def test_suggestions_and_social_clips_follow_the_audio(tmp_path, name):
    project = build(tmp_path)
    _add_social_clip(project, 6.0, 7.5)
    word = _suggest_word(project, DELTA)
    chapter = propose_chapter(project, time=6.0, title="new part", end=7.0)
    split = append_split_decision(project, 6.5, ["host"])
    start, end = _place(project, word)
    edit, moved = EDITS[name]

    edit(project)

    assert _place(project, word) == pytest.approx((start + moved, end + moved))
    proposal = _now(project, chapter).chapter_proposal
    assert (proposal.time, proposal.end) == pytest.approx((6.0 + moved, 7.0 + moved))
    assert _now(project, chapter).start == proposal.time
    assert _now(project, split).start == _now(project, split).end == pytest.approx(6.5 + moved)
    assert _social_clip(project) == pytest.approx((6.0 + moved, 7.5 + moved))
    assert project.social_clip_candidates[0].exported_path == "a.wav"


@pytest.mark.parametrize(
    ("cut_span", "left"),
    [((6.2, 6.7), (6.0, 7.0)), ((5.0, 6.5), (5.0, 6.0)), ((5.5, 8.0), None)],
    ids=["inside", "its start", "all of it"],
)
def test_a_cut_in_a_social_clip_shortens_it(tmp_path, cut_span, left):
    project = build(tmp_path)
    _add_social_clip(project, 6.0, 7.5)
    _ripple_cut(project, *cut_span)
    if left is None:
        assert project.social_clip_candidates == []
    else:
        assert _social_clip(project) == pytest.approx(left)
        assert project.social_clip_candidates[0].exported_path is None  # out of date


@pytest.mark.refine_gate
def test_a_refused_approval_leaves_the_social_clip_alone(tmp_path, monkeypatch, dispatcher_grant):
    project = build(tmp_path)
    _add_social_clip(project, 6.0, 7.5)
    chapter = propose_chapter(project, time=8.0, title="new part")
    project.edit_decisions.append(cut("first", 1.0, 1.9))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    # The cut moves the suggested chapter into a second that a saved chapter holds.
    ws.project.chapters.append(ChapterMarker(time=8.0, title="saved"))
    with pytest.raises(CodedValueError, match="already starts"):
        EditService(ws).approve(["first", chapter.id])
    assert _social_clip(ws.project) == (6.0, 7.5)
    assert _now(ws.project, chapter).start == 8.0


def test_a_moment_the_cut_took_waits_at_the_seam(tmp_path):
    project = build(tmp_path)
    chapter = propose_chapter(project, time=6.0, title="new part", end=7.0)
    split = append_split_decision(project, 6.2, ["host"])
    _ripple_cut(project, 5.5, 6.5)
    proposal = _now(project, chapter).chapter_proposal
    assert (proposal.time, proposal.end) == pytest.approx((5.5, 6.0))
    assert _now(project, split).start == pytest.approx(5.5)


def test_a_track_that_did_not_move_keeps_its_suggestion(tmp_path):
    project = build(tmp_path)
    project.tracks.append(
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
        )
    )
    on_music = append_split_decision(project, 6.0, ["music"])
    chapter = propose_chapter(project, time=6.0, title="new part")
    _ripple_cut(project, 2.0, 2.5)
    assert _now(project, on_music).start == 6.0
    assert _now(project, chapter).start == pytest.approx(5.5)


@pytest.mark.refine_gate
@pytest.mark.parametrize("gap", [None, 0.3])
def test_two_suggested_cuts_are_kept_one_after_the_other(
    tmp_path, monkeypatch, dispatcher_grant, gap
):
    project = build(tmp_path)
    second = _suggest_word(project, DELTA)
    project.edit_decisions.append(cut("first", 1.0, 1.9, gap=gap))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["first"]) == 1
    assert EditService(ws).approve([second.id]) == 1
    assert second.id not in {e.id for e in ws.project.edit_decisions}


@pytest.mark.refine_gate
@pytest.mark.parametrize("gap", [None, 0.3])
@pytest.mark.parametrize("word", [UM, DELTA], ids=["cut away", "later"])
def test_restore_brings_a_suggestion_back_to_its_place(
    tmp_path, monkeypatch, dispatcher_grant, gap, word
):
    project = build(tmp_path)
    waiting = _suggest_word(project, word)
    before = _place(project, waiting)
    project.edit_decisions.append(cut("first", 0.8, 1.9, gap=gap))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["first"]) == 1
    [record] = ws.project.editorial.edit_log
    EditService(ws).revert_applied([record.id])
    assert _place(ws.project, waiting) == pytest.approx(before)
    assert EditService(ws).approve([waiting.id]) == 1


@pytest.mark.refine_gate
def test_a_cut_a_chapter_and_a_split_approve_together(tmp_path, monkeypatch, dispatcher_grant):
    project = build(tmp_path)
    chapter = propose_chapter(project, time=8.0, title="new part")
    split = append_split_decision(project, 9.0, ["host"])
    project.edit_decisions.append(cut("first", 1.0, 1.9))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["first", chapter.id, split.id]) == 3
    assert [round(c.time, 3) for c in ws.project.chapters if c.title == "new part"] == [7.1]
    starts = [c.source_start for c in ws.project.clips if c.track_id == "host"]
    assert any(start == pytest.approx(9.0) for start in starts)


@pytest.mark.parametrize("name", EDITS)
@pytest.mark.parametrize("tracks", [["host"], ["host", "guest"]])
def test_a_suggested_range_follows_the_audio(tmp_path, name, tracks):
    project = build(tmp_path)
    [row] = edit_selected_range(
        project,
        [build_range_target(project, [RangeInterval(start=6.0, end=7.0)], tracks)],
        "cut",
        propose=True,
        reason="agent:range",
        action_id="range",
        defaults=load_defaults(),
    )["edits"]
    edit, moved = EDITS[name]
    edit(project)
    [waiting] = [e for e in project.edit_decisions if e.id == row["id"]]
    assert (waiting.start, waiting.end) == pytest.approx((6.0 + moved, 7.0 + moved))
    assert range_is_current(project, waiting.exact_range)


def _suggest_range(project: EpisodeProject, start: float, end: float, action: str = "cut") -> str:
    stretch = [RangeInterval(start=start, end=end)]
    return _suggest_target(project, build_range_target(project, stretch, ["host"]), action)


def _suggest_target(project: EpisodeProject, target: ExactRangeTarget, action: str = "cut") -> str:
    edit_selected_range(
        project,
        [target],
        action,
        propose=True,
        reason="agent:range",
        action_id="range",
        defaults=load_defaults(),
    )
    return "range"


def _cut_range(project: EpisodeProject, target: ExactRangeTarget) -> None:
    edit_selected_range(
        project,
        [target],
        "cut",
        mode=EditMode.RIPPLE,
        propose=False,
        reason="host:range",
        action_id="host-cut",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=load_defaults(),
    )


def _waiting(project: EpisodeProject, decision_id: str) -> EditDecision:
    return next(e for e in project.edit_decisions if e.id == decision_id)


def _saved(
    project: EpisodeProject,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    edit: Callable[[EpisodeProject], object],
) -> EpisodeProject:
    """``project`` after ``edit`` as the app makes it: in one saved step."""
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    ws.mutate("before", "after", edit)
    return ws.project


def _host(project: EpisodeProject) -> list[tuple[float, float, float]]:
    return sorted(
        (round(c.timeline_start, 3), round(c.source_start, 3), round(c.source_end, 3))
        for c in project.clips
        if c.track_id == "host"
    )


@pytest.mark.parametrize("change", ["mute", "bleed", "split"])
def test_a_range_follows_beside_a_mute_a_bleed_choice_and_a_split(
    tmp_path, monkeypatch, dispatcher_grant, change
):
    project = build(tmp_path)
    clip = next(c for c in project.clips if c.track_id == "host")
    if change == "mute":
        clip.mute_regions = [
            ClipMuteRegion(start_s=4.0, end_s=6.2),
            ClipMuteRegion(start_s=9.0, end_s=9.4),
        ]
    if change == "bleed":
        clip.bleed_restore = ClipBleedRestore(
            source_sha256="0" * 64, regions=[SourceSpan(start_s=1.0, end_s=6.5)]
        )
    _suggest_range(project, 6.0, 7.0)
    if change == "split":
        project = _saved(project, monkeypatch, tmp_path, _split(4.0))
    _ripple_cut(project, 2.0, 2.6)
    [waiting] = project.edit_decisions
    assert (waiting.start, waiting.end) == pytest.approx((5.4, 6.4))
    assert approve_edits(project, ["range"], defaults=load_defaults()) == 1
    held = [span for span in _host(project) if span[0] < 6.4 and span[0] + span[2] - span[1] > 5.4]
    assert held == []


@pytest.mark.parametrize("change", ["gain", "mute", "fade"])
def test_a_range_whose_own_audio_changed_does_not_follow(tmp_path, change):
    project = build(tmp_path)
    _suggest_range(project, 6.0, 7.0)
    clip = next(c for c in project.clips if c.track_id == "host")
    if change == "gain":
        clip.gain_db = -6.0
    elif change == "mute":
        clip.mute_regions = [ClipMuteRegion(start_s=6.5, end_s=6.8)]
    else:
        clip.fade_out_ms = 5500
    _ripple_cut(project, 2.0, 2.6)
    [waiting] = project.edit_decisions
    assert (waiting.start, waiting.end) == (6.0, 7.0)
    with pytest.raises(RangeChangedError):
        approve_edits(project, ["range"], defaults=load_defaults())


@pytest.mark.refine_gate
@pytest.mark.parametrize("between", [False, True])
@pytest.mark.parametrize(("pad_mode", "gap"), [("silence", None), ("room_tone", 0.2)])
def test_restore_makes_a_range_good_again(
    tmp_path, monkeypatch, dispatcher_grant, between, pad_mode, gap
):
    project = build(tmp_path)
    range_id = _suggest_range(project, 6.0, 7.0)
    project.edit_decisions.append(cut("inside", 6.3, 6.6, gap=gap))
    if between:
        project.edit_decisions.append(cut("before", 1.0, 1.9))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode=pad_mode)
    assert EditService(ws).approve(["inside"]) == 1
    [record] = ws.project.editorial.edit_log
    if between:
        assert EditService(ws).approve(["before"]) == 1
    EditService(ws).revert_applied([record.id])
    waiting = next(e for e in ws.project.edit_decisions if e.id == range_id)
    assert (waiting.start, waiting.end) == pytest.approx((5.1, 6.1) if between else (6.0, 7.0))
    assert range_is_current(ws.project, waiting.exact_range)


@pytest.mark.refine_gate
@pytest.mark.parametrize("pad_mode", ["silence", "room_tone"])
@pytest.mark.parametrize("span", [(6.0, 7.0), (0.5, 0.8)], ids=["after", "before"])
def test_a_range_stays_good_beside_a_padded_cut(
    tmp_path, monkeypatch, dispatcher_grant, pad_mode, span
):
    project = build(tmp_path)
    range_id = _suggest_range(project, *span)
    project.edit_decisions.append(cut("first", 1.0, 1.9, gap=0.3))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode=pad_mode)
    assert EditService(ws).approve(["first"]) == 1
    waiting = _waiting(ws.project, range_id)
    moved = -0.6 if span[0] > 1.0 else 0.0
    assert waiting.start == pytest.approx(span[0] + moved, abs=1e-3)
    assert EditService(ws).approve([range_id], allow_exact=True) == 1


def _paste_a_take(project: EpisodeProject) -> None:
    pasted = {
        "track_id": "host",
        "source_id": "take",
        "source_start": 0.0,
        "source_end": 0.5,
        "relative_start": 0.0,
    }
    paste_segment(project, 2.0, 0.5, [pasted], mode=EditMode.RIPPLE, defaults=load_defaults())


def _split(at: float) -> Callable[[EpisodeProject], object]:
    return lambda p: split_clips_at(p, at, ["host"], defaults=load_defaults())


@pytest.mark.parametrize(
    ("edit", "start"),
    [(_paste_a_take, 6.5), (_split(3.0), 6.0), (_split(6.5), 6.0)],
    ids=["paste", "split beside it", "split in it"],
)
def test_a_range_stays_good_after_a_pasted_take_or_a_split(
    tmp_path, monkeypatch, dispatcher_grant, edit, start
):
    project = build(tmp_path)
    project.sources.append(SourceRecording(id="take", path="raw/guest.wav"))
    range_id = _suggest_range(project, 6.0, 7.0)
    project = _saved(project, monkeypatch, tmp_path, edit)
    waiting = _waiting(project, range_id)
    assert (waiting.start, waiting.end) == (start, start + 1.0)
    assert range_is_current(project, waiting.exact_range)


def test_a_range_stays_good_after_a_pipeline_step(tmp_path):
    project = build(tmp_path)
    project.sources.append(SourceRecording(id="take", path="raw/guest.wav"))
    range_id = _suggest_range(project, 6.0, 7.0)

    def step(work: EpisodeProject, config: dict[str, object]) -> None:
        _paste_a_take(work)
        config["_pipeline_persist"]()
        _paste_a_take(work)

    _run_step_published(project, "step", step, load_defaults(), lambda: None)
    waiting = _waiting(project, range_id)
    assert (waiting.start, waiting.end) == (7.0, 8.0)
    assert range_is_current(project, waiting.exact_range)


def test_a_range_on_an_intro_stays_good_after_another_segment(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)

    def insert(project: EpisodeProject, source_id: str, path: str, at: float) -> None:
        clip = SegmentClip(audio="a.flac", offset_sec=0.0, duration_sec=2.0, lane=0)
        segment = SegmentFile(
            id="sting",
            name="Sting",
            kind="intro",
            role=TrackRole.INTRO,
            clips=[clip],
            media={"a.flac": MediaEntry(sha256="0" * 64, bytes=1)},
        )
        audio = SegmentAudio(source_id, path, 2.0, 48000, 1)
        insert_segment(project, segment, {"a.flac": audio}, at, defaults=load_defaults())

    insert(project, "first", "raw/guest.wav", 8.0)
    [intro] = {c.track_id for c in project.clips if c.source_id == "first"}
    stretch = [RangeInterval(start=8.5, end=9.0)]
    range_id = _suggest_target(project, build_range_target(project, stretch, [intro]))
    project = _saved(
        project, monkeypatch, tmp_path, lambda p: insert(p, "second", "raw/host.wav", 2.0)
    )
    assert {c.source_id for c in project.clips if c.track_id == intro} == {"first", "second"}
    waiting = _waiting(project, range_id)
    assert (waiting.start, waiting.end) == (10.5, 11.0)
    assert range_is_current(project, waiting.exact_range)


def test_a_range_stays_good_when_the_last_clip_of_another_take_is_cut(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    project.sources.append(SourceRecording(id="take", path="raw/guest.wav"))
    split_clips_at(project, 5.0, ["host"], defaults=load_defaults())
    split_clips_at(project, 6.0, ["host"], defaults=load_defaults())
    middle = next(c for c in project.clips if c.track_id == "host" and c.timeline_start == 5.0)
    middle.source_id = "take"
    range_id = _suggest_range(project, 8.0, 9.0)
    take = build_range_target(project, [RangeInterval(start=5.0, end=6.0)], ["host"])
    project = _saved(project, monkeypatch, tmp_path, lambda p: _cut_range(p, take))
    waiting = _waiting(project, range_id)
    assert (waiting.start, waiting.end) == pytest.approx((7.0, 8.0))
    assert range_is_current(project, waiting.exact_range)


@pytest.mark.parametrize("change", ["another file", "rewritten"])
def test_a_range_whose_recording_the_edit_replaced_is_refused(
    tmp_path, monkeypatch, dispatcher_grant, change
):
    project = build(tmp_path)
    project.sources.append(SourceRecording(id="take", path="raw/guest.wav"))
    next(c for c in project.clips if c.track_id == "host").source_id = "take"
    range_id = _suggest_range(project, 6.0, 7.0)

    def edit(p: EpisodeProject) -> None:
        if change == "rewritten":
            recording = tmp_path / "raw" / "guest.wav"
            recording.write_bytes(recording.read_bytes() + b"\0\0")
        else:
            next(s for s in p.sources if s.id == "take").path = "raw/host.wav"

    project = _saved(project, monkeypatch, tmp_path, edit)
    assert not range_is_current(project, _waiting(project, range_id).exact_range)


def test_a_range_over_a_recording_that_changed_stays_refused(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    range_id = _suggest_range(project, 6.0, 7.0)
    recording = tmp_path / "raw" / "host.wav"
    recording.write_bytes(recording.read_bytes() + b"\0\0")
    target = build_range_target(project, [RangeInterval(start=2.0, end=2.5)], ["guest"])
    project = _saved(project, monkeypatch, tmp_path, lambda p: _cut_range(p, target))
    assert not range_is_current(project, _waiting(project, range_id).exact_range)


@pytest.mark.refine_gate
@pytest.mark.parametrize("span", [(8.3, 9.5), (3.0, 3.5)], ids=["the copy", "the original"])
def test_restore_leaves_a_range_on_its_own_copy(tmp_path, monkeypatch, dispatcher_grant, span):
    project = build(tmp_path)
    duplicate_segment(project, 2.0, 4.0, 8.0, defaults=load_defaults())
    range_id = _suggest_range(project, *span)
    _ripple_cut(project, 2.5, 2.9)
    [record] = project.editorial.edit_log
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    waiting = _waiting(project, range_id)
    assert (waiting.start, waiting.end) == pytest.approx(span)
    assert range_is_current(project, waiting.exact_range)


def test_restore_puts_the_recorded_speech_of_a_cut_back(tmp_path):
    project = build(tmp_path)
    word = _suggest_word(project, DELTA)
    word.cut_speech = CutSpeech(
        spans=[RangeInterval(start=6.0, end=6.4)],
        tracks=[CutSpeechTrack(track_id="guest", speaker="Guest", words=[])],
    )
    _ripple_cut(project, 5.5, 7.0)
    [record] = project.editorial.edit_log
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _place(project, word) == pytest.approx((6.0, 6.4))
    assert _now(project, word).cut_speech == word.cut_speech


@pytest.mark.parametrize(
    ("length", "span", "now"),
    [
        (5.0, (1.0, 4.0), (1.0, 7.0)),
        (5.0, (2.5, 3.5), (2.5, 3.5)),
        (5.0, (1.0, 6.0), (1.0, 9.0)),
        (5.0, (4.0, 6.0), (7.0, 9.0)),
        (1.0, (1.0, 4.0), (1.0, 3.0)),
        (1.0, (2.0, 4.0), (2.0, 3.0)),
        (1.0, (3.0, 4.0), None),
    ],
)
def test_a_social_clip_ends_where_the_replaced_take_does(tmp_path, length, span, now):
    project = build(tmp_path)
    _add_social_clip(project, *span)
    follow_replace(project, 2.0, 4.0, length, ["host", "guest"])
    found = [(clip.start, clip.end) for clip in project.social_clip_candidates]
    assert found == ([] if now is None else [pytest.approx(now)])


@pytest.mark.parametrize(
    ("splits", "ends", "fade_ms", "cut_span", "second"),
    [((5.0,), 5.0, 300, (6.0, 7.0), 7.0), ((7.0, 10.0), 10.0, 8000, (4.0, 4.3), 7.7)],
    ids=["short", "longer than its clip"],
)
def test_a_range_of_two_stretches_follows_past_a_fade_between_them(
    tmp_path, splits, ends, fade_ms, cut_span, second
):
    project = build(tmp_path)
    for at in splits:
        split_clips_at(project, at, ["host"], defaults=load_defaults())
    faded = next(c for c in project.clips if c.track_id == "host" and c.timeline_end == ends)
    faded.fade_out_ms = fade_ms
    stretches = [RangeInterval(start=2.0, end=3.0), RangeInterval(start=8.0, end=9.0)]
    range_id = _suggest_target(project, build_range_target(project, stretches, ["host"]))
    _ripple_cut(project, *cut_span)
    waiting = _waiting(project, range_id).exact_range
    assert waiting.intervals[0] == stretches[0]
    assert waiting.intervals[1].start == pytest.approx(second)
    assert range_is_current(project, waiting)


@pytest.mark.refine_gate
def test_a_range_right_after_the_fade_of_a_padded_filler_stays_good(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    recording = room(12.0, seed=1214)
    for spoken in ((0.0, 1.0), (1.6, 1.95), (2.2, 2.6)):
        voice(recording, *spoken)
    write_wav(tmp_path / "raw" / "host.wav", recording)
    range_id = _suggest_range(project, 1.95, 2.8)
    filler = cut("first", 1.0, 1.9, gap=0.3)
    filler.next_burst_sec = 2.05
    project.edit_decisions.append(filler)
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="room_tone")
    boundaries = CutIntent.HUMAN_BOUNDARIES
    assert EditService(ws).approve(["first"], application_intent=boundaries) == 1
    assert max(c.fade_in_ms for c in ws.project.clips if c.track_id == "host") > 30
    assert range_is_current(ws.project, _waiting(ws.project, range_id).exact_range)


@pytest.mark.parametrize("span", [(2.5, 3.5), (2.0, 4.0), (1.0, 3.0), (5.0, 6.0)])
def test_a_replaced_take_outdates_the_exports_over_it(tmp_path, span):
    project = build(tmp_path)
    _add_social_clip(project, *span)
    follow_replace(project, 2.0, 4.0, 2.0, ["host", "guest"])
    [clip] = project.social_clip_candidates
    assert (clip.exported_path is None) == (span[0] < 4.0)


@pytest.mark.refine_gate
def test_word_cuts_whose_order_a_move_swapped_approve_together(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    early, late = _suggest_word(project, UM), _suggest_word(project, DELTA)
    move_segment(project, 5.5, 7.0, 0.5, defaults=load_defaults())
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve([early.id, late.id]) == 2
    assert ws.project.edit_decisions == []


@pytest.mark.refine_gate
def test_a_split_inside_a_cut_approves_with_it(tmp_path, monkeypatch, dispatcher_grant):
    project = build(tmp_path)
    split = append_split_decision(project, 1.5, ["host"])
    project.edit_decisions.append(cut("first", 1.0, 1.9))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["first", split.id]) == 2
    assert _host(ws.project) == [(0.0, 0.0, 1.0), (1.0, 1.9, 12.0)]


def test_a_move_inside_a_social_clip_outdates_its_export(tmp_path):
    project = build(tmp_path)
    _add_social_clip(project, 2.0, 9.0)
    move_segment(project, 3.0, 4.0, 6.0, defaults=load_defaults())
    assert _social_clip(project) == (2.0, 9.0)
    assert project.social_clip_candidates[0].exported_path is None


@pytest.mark.parametrize(
    ("moved", "left"),
    [
        ((5.9, 7.6), (2.1, 3.6)),
        ((6.05, 7.6), (2.0, 3.45)),
        ((5.9, 7.4), (2.1, 3.5)),
        ((7.2, 8.0), (6.8, 8.0)),
    ],
    ids=["all of it", "not its start", "not its end", "only its end"],
)
def test_a_social_clip_goes_with_its_longer_part(tmp_path, moved, left):
    project = build(tmp_path)
    _add_social_clip(project, 6.0, 7.5)
    move_segment(project, *moved, 2.0, defaults=load_defaults())
    assert _social_clip(project) == pytest.approx(left)
    kept = left[1] - left[0] == pytest.approx(1.5)
    assert project.social_clip_candidates[0].exported_path == ("a.wav" if kept else None)


@pytest.mark.parametrize(
    "moved",
    [(6.2, 7.4, 6.1), (6.4, 7.5, 6.0), (6.0, 7.1, 7.5), (6.2, 7.4, 7.5)],
    ids=["in it", "to its start", "from its start to its end", "to its end"],
)
def test_a_social_clip_stays_when_most_of_it_moves_inside_it(tmp_path, moved):
    project = build(tmp_path)
    _add_social_clip(project, 6.0, 7.5)
    move_segment(project, *moved, defaults=load_defaults())
    assert _social_clip(project) == pytest.approx((6.0, 7.5))
    assert project.social_clip_candidates[0].exported_path is None

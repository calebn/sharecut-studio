"""Removing a track takes its waiting suggestions along and leaves earlier cuts restorable."""

from __future__ import annotations

import pytest

from hold_support import hold, host
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.track_removal import forget_track
from podcast_mcp.models import (
    AppliedEditRecord,
    ChapterMarker,
    EditDecision,
    EditDecisionType,
    EditMode,
    EpisodeProject,
    ReinsertClips,
)
from podcast_mcp.models.editorial import (
    CommandProposal,
    CutIntent,
    CutSpeech,
    CutSpeechTrack,
    RangeInterval,
    SourceEdge,
    TrackSeam,
    UnmuteSource,
)
from podcast_mcp.models.pending_ops import DuckingProposal
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService, EpisodeService, HistoryService
from podcast_mcp.services.document_sync import DocumentSyncService
from ripple_restore_helpers import build, cut, workspace


@pytest.fixture(autouse=True)
def dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _waiting(kind: EditDecisionType, *tracks: str, **fields: object) -> EditDecision:
    return EditDecision(
        id=kind.value,
        track_id=tracks[0],
        track_ids=list(tracks),
        type=kind,
        start=1.0,
        end=2.0,
        applied=False,
        review_required=True,
        **fields,
    )


def _cut_everybody(project: EpisodeProject, start: float, end: float) -> None:
    target = build_range_target(project, [RangeInterval(start=start, end=end)], ["host", "guest"])
    edit_selected_range(
        project,
        [target],
        "cut",
        mode=EditMode.RIPPLE,
        propose=False,
        reason="host:range",
        action_id=f"cut-{start}-{end}",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=load_defaults(),
    )


def _drop(project: EpisodeProject, track_id: str) -> None:
    forget_track(project, track_id)
    project.tracks = [t for t in project.tracks if t.id != track_id]
    project.clips = [c for c in project.clips if c.track_id != track_id]


def _host_sound(project: EpisodeProject) -> list[list[float]]:
    """What the host plays, as ``[from, to, at]`` with clips that run on joined."""
    runs: list[list[float]] = []
    for clip in sorted(project.clips, key=lambda c: c.timeline_start):
        if clip.track_id != "host":
            continue
        if runs and clip.source_start == pytest.approx(runs[-1][1]):
            assert clip.timeline_start == pytest.approx(runs[-1][2] + runs[-1][1] - runs[-1][0])
            runs[-1][1] = clip.source_end
        else:
            runs.append([clip.source_start, clip.source_end, clip.timeline_start])
    return runs


@pytest.mark.parametrize("pad_mode", ["silence", "room_tone"])
@pytest.mark.parametrize("gap", [None, 0.3], ids=["closed", "padded"])
def test_a_cut_restores_after_another_track_is_removed(tmp_path, monkeypatch, gap, pad_mode):
    project = build(tmp_path)
    project.edit_decisions.append(cut("x", 1.0, 1.9, gap=gap))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode=pad_mode)
    edits = EditService(ws)
    assert edits.approve(["x"]) == 1
    [record] = ws.project.editorial.edit_log
    assert set(record.track_ids) == {"host", "guest"}

    EpisodeService(ws).remove_track("guest")

    assert edits.list_applied_edits()["records"][0]["restore"]["state"] == "ready"
    assert edits.revert_applied([record.id])["status"] == "restored"
    assert _host_sound(ws.project) == [pytest.approx([0.0, 12.0, 0.0])]
    assert ws.project.timeline.duration_sec == pytest.approx(12.0)
    assert [c.title for c in ws.project.editorial.chapters] == ["intro", "inside", "later"]
    assert [w.text for w in ws.project.transcripts[0].words][:3] == ["alpha", "um", "beta"]


def _applied(record_id: str, inverse: ReinsertClips | UnmuteSource) -> AppliedEditRecord:
    return AppliedEditRecord(
        id=record_id,
        applied_at="2026-01-01T00:00:00+00:00",
        operation="approve_edits",
        track_ids=["host", "guest"],
        inverse=inverse,
    )


def test_a_cut_that_took_nothing_from_the_tracks_left_stays_blocked(tmp_path):
    project = build(tmp_path)
    guest = next(c for c in project.clips if c.track_id == "guest")
    edge = SourceEdge(sec=12.0)
    seams = [
        TrackSeam(track_id="host", pre=edge),
        TrackSeam(track_id="guest", pre=edge, removed=[guest]),
    ]
    record = _applied("end", ReinsertClips(duration_sec=1.0, tracks=seams))
    project.editorial.edit_log = [record]
    forget_track(project, "guest")
    assert project.editorial.edit_log == [record]


def test_a_mute_of_two_tracks_restores_on_the_one_left(tmp_path):
    project = build(tmp_path)
    spans = [{"track_id": t, "start": 1.0, "end": 2.0} for t in ("host", "guest")]
    project.editorial.edit_log = [_applied("mute", UnmuteSource(spans=spans))]
    forget_track(project, "guest")
    [left] = project.editorial.edit_log
    assert left.track_ids == ["host"]
    assert [s.track_id for s in left.inverse.spans] == ["host"]


def test_a_chapter_goes_home_when_its_audio_plays_twice(tmp_path):
    project = build(tmp_path)
    host, guest = (next(c for c in project.clips if c.track_id == t) for t in ("host", "guest"))
    project.clips = [
        clip.model_copy(update=place | {"id": f"{clip.id}-{n}", "timing": None})
        for clip in (host, guest)
        for n, place in enumerate(
            (
                {"source_start": 0.0, "source_end": 4.0, "timeline_start": 0.0},
                {"source_start": 0.0, "source_end": 12.0, "timeline_start": 4.0},
            )
        )
    ]
    project.timeline.duration_sec = 16.0
    project.editorial.chapters = [ChapterMarker(time=t, title=str(t)) for t in (4.25, 5.7)]
    for start, end in ((0.0, 0.84), (0.0, 1.32), (2.13, 2.88)):
        _cut_everybody(project, start, end)
    _drop(project, "guest")
    defaults = load_defaults()
    for record_id in [r.id for r in reversed(project.editorial.edit_log)]:
        plans, conflicts = plan_restores(project, [record_id], defaults=defaults)
        assert not conflicts
        apply_restores(project, plans, defaults=defaults)
    assert [(c.title, c.time) for c in project.editorial.chapters] == [
        ("4.25", pytest.approx(4.25)),
        ("5.7", pytest.approx(5.7)),
    ]


def test_a_cut_whose_own_pad_was_deleted_stays_refused(tmp_path, monkeypatch):
    project = build(tmp_path)
    project.edit_decisions.append(cut("x", 0.0, 0.9, gap=0.3))
    ws = workspace(project, monkeypatch, tmp_path)
    assert EditService(ws).approve(["x"]) == 1
    [record] = ws.project.editorial.edit_log
    _cut_everybody(ws.project, 0.0, 0.3)
    ws.save()
    EpisodeService(ws).remove_track("guest")
    refused = EditService(ws).revert_applied([record.id])
    assert refused["conflicts"][0]["code"] == "pad_changed"


def test_both_cuts_restore_when_the_later_one_took_the_pad_of_the_first(tmp_path, monkeypatch):
    project = build(tmp_path)
    project.edit_decisions.append(cut("x", 1.0, 1.9, gap=0.3))
    ws = workspace(project, monkeypatch, tmp_path)
    assert EditService(ws).approve(["x"]) == 1
    _cut_everybody(ws.project, 0.8, 1.6)
    ws.save()
    EpisodeService(ws).remove_track("guest")
    for record in reversed(list(ws.project.editorial.edit_log)):
        assert EditService(ws).revert_applied([record.id])["status"] == "restored"
    assert _host_sound(ws.project) == [pytest.approx([0.0, 12.0, 0.0])]


def test_a_chapter_that_sat_on_the_removed_track_comes_back(tmp_path, monkeypatch):
    project = build(tmp_path)
    host = next(c for c in project.clips if c.track_id == "host")
    before = host.model_copy(update={"id": "host-1", "source_end": 1.5})
    after = host.model_copy(update={"source_start": 2.25, "timeline_start": 2.25})
    project.clips = [before, after, next(c for c in project.clips if c.track_id == "guest")]
    project.editorial.chapters = [ChapterMarker(time=t, title=str(t)) for t in (2.1, 4.6)]
    ws = workspace(project, monkeypatch, tmp_path)
    _cut_everybody(ws.project, 2.3, 4.5)  # the chapters now share a second, so the first goes
    _cut_everybody(ws.project, 1.7, 2.2)  # takes the guest's audio alone, where that chapter sat
    ws.save()
    [first, second] = [record.id for record in ws.project.editorial.edit_log]
    EpisodeService(ws).remove_track("guest")
    assert EditService(ws).revert_applied([first])["status"] == "restored"
    assert [c.title for c in ws.project.editorial.chapters] == ["2.1", "4.6"]
    refused = EditService(ws).revert_applied([second])
    assert refused["conflicts"][0]["code"] == "track_missing"


def test_only_what_is_about_the_removed_track_leaves_the_queue(tmp_path, monkeypatch):
    project = build(tmp_path)
    peer = CutSpeech(
        spans=[RangeInterval(start=1.0, end=1.9)],
        tracks=[CutSpeechTrack(track_id="guest", speaker="Guest")],
    )
    project.edit_decisions = [
        cut("guest", 3.0, 3.5).model_copy(update={"track_id": "guest"}),
        cut("host", 1.0, 1.9).model_copy(update={"cut_speech": peer}),
    ]
    ws = workspace(project, monkeypatch, tmp_path)
    EpisodeService(ws).remove_track("guest")
    [left] = ws.project.edit_decisions
    assert (left.id, left.cut_speech) == ("host", None)
    assert EditService(ws).approve(["host"]) == 1

    HistoryService(ws).undo()
    HistoryService(ws).undo()
    assert [e.id for e in ws.project.edit_decisions] == ["guest", "host"]


def test_a_suggested_range_goes_on_with_the_tracks_left(tmp_path, monkeypatch):
    project = build(tmp_path)
    target = build_range_target(project, [RangeInterval(start=6.0, end=7.0)], ["host", "guest"])
    edit_selected_range(
        project,
        [target],
        "cut",
        mode=EditMode.RIPPLE,
        propose=True,
        reason="host:range",
        action_id="range",
        defaults=load_defaults(),
    )
    ws = workspace(project, monkeypatch, tmp_path)
    [waiting] = ws.project.edit_decisions
    EpisodeService(ws).remove_track("guest")
    assert EditService(ws).approve([waiting.id], allow_exact=True) == 1
    assert ws.project.timeline.duration_sec == pytest.approx(11.0)


def _held(command_type: str, **payload: object) -> EditDecision:
    return EditDecision(
        id=command_type,
        type=EditDecisionType.COMMAND,
        start=0.0,
        end=0.0,
        applied=False,
        review_required=True,
        command_proposal=CommandProposal(
            command_type=command_type,
            payload=payload,
            proposed_command_id=command_type,
            base_head_id="b",
            summary="s",
        ),
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"track_id": "guest"},
        {"from_lane": "guest", "to_lane": "host"},
        {"track_ids": ["host"], "dialogue_track_ids": ["host", "guest"]},
        {"clip_id": "guest"},  # the clip has the track's name in these fixtures
        {"targets": [{"track_ids": ["host", "guest"]}]},
    ],
)
def test_a_held_command_that_acts_on_the_track_leaves_with_it(tmp_path, payload):
    project = build(tmp_path)
    project.edit_decisions = [_held("Anything", **payload)]
    forget_track(project, "guest")
    assert project.edit_decisions == []


def test_other_held_commands_stay(tmp_path):
    project = build(tmp_path)
    held = [
        _held("SetTrackMeta", track_id="host", label="guest"),
        _held("RemoveTrack", track_id="guest"),  # the approval that removes it settles this one
        _held("AddTrack", track_id="guest"),  # the track to add
    ]
    project.edit_decisions = list(held)
    forget_track(project, "guest")
    assert project.edit_decisions == held


def test_operations_on_several_tracks_keep_the_ones_left(tmp_path):
    project = build(tmp_path)
    project.edit_decisions = [
        _waiting(EditDecisionType.SPLIT, "guest", "host"),
        _waiting(
            EditDecisionType.APPLY_DUCKING,
            "music",
            ducking_proposal=DuckingProposal(
                track_ids=["music"], dialogue_track_ids=["host", "guest"]
            ),
        ),
    ]
    forget_track(project, "guest")
    split, ducking = project.edit_decisions
    assert (split.track_id, split.track_ids) == ("host", ["host"])
    assert ducking.ducking_proposal.track_ids == ["music"]
    assert ducking.ducking_proposal.dialogue_track_ids == ["host"]

    forget_track(project, "host")  # nobody left to duck under
    assert project.edit_decisions == []


def test_approving_the_removal_with_other_items_reports_only_what_ran(tmp_path, monkeypatch):
    project = build(tmp_path)
    ws = workspace(project, monkeypatch, tmp_path)
    svc = DocumentSyncService(ws)
    removal = hold(svc, "RemoveTrack", track_id="guest")
    mute = hold(svc, "SetTrackMute", track_id="guest", muted=True)
    add = hold(svc, "AddTrack", track_id="guest", label="Guest take 2", role="dialogue")
    ws.project.edit_decisions += [
        cut("guest-cut", 3.0, 3.5).model_copy(update={"track_id": "guest"}),
        cut("host-cut", 1.0, 1.9),
    ]
    ws.save()
    ids = [removal, mute, add, "guest-cut", "host-cut"]
    result = host(svc, "ApproveEdits", ids=ids, hold_blocked=True)
    assert set(result["approved_ids"]) == {removal, add, "host-cut"}
    assert (result["count"], result["held"]) == (3, [])
    assert mute not in {e.id for e in ws.project.edit_decisions}
    assert [t.id for t in ws.project.tracks] == ["host", "guest"]


def test_cuts_that_an_earlier_item_applied_count_as_approved(tmp_path, monkeypatch):
    project = build(tmp_path)
    ws = workspace(project, monkeypatch, tmp_path)
    svc = DocumentSyncService(ws)
    auto = hold(svc, "ApplyAutoEdits")
    ws.project.edit_decisions.append(cut("host-cut", 3.0, 3.5))
    ws.save()
    result = host(svc, "ApproveEdits", ids=[auto, "host-cut"], hold_blocked=True)
    assert set(result["approved_ids"]) == {auto, "host-cut"}

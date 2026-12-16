"""Tests for structural apply-vs-propose document policy and multi-track split."""

from __future__ import annotations

import sqlite3

import numpy as np
import pytest

from actors import HOST_PERSON, guest_actor
from pause_policy_public_helpers import RATE, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.timeline_ops import split_clips_at
from podcast_mcp.models import (
    Clip,
    EditDecisionType,
    EditMode,
    MediaAsset,
    Track,
    TrackRole,
)
from podcast_mcp.models.episode import save_project
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import EditService, TimelineService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.capabilities import authorize_document_command
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.policy import (
    HOST_GATE,
    StructuralMutationMode,
    open_gate,
    structural_mode,
)
from sqlite_helpers import FailingConnection


@pytest.fixture(scope="session")
def dialogue_wav(tmp_path_factory):
    path = tmp_path_factory.mktemp("structural-audio") / "dialogue.wav"
    write_wav(path, np.zeros(10 * RATE))
    return path


def _seed_dialogue_clips(project_path, dialogue_wav) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(project_path)
    p = ws.project
    dest = p.raw_dir() / "host.wav"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(dialogue_wav.read_bytes())
    guest = p.raw_dir() / "guest.wav"
    guest.write_bytes(dialogue_wav.read_bytes())
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=10.0),
        ),
    ]
    p.timeline.clips = [
        Clip(
            id="full_host",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        ),
        Clip(
            id="full_guest",
            track_id="guest",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        ),
    ]
    p.timeline.duration_sec = 10.0
    save_project(p)
    return ProjectWorkspace.open(project_path)


def _structural(caps):
    return structural_mode(open_gate(guest_actor(caps), "SplitAtTime", None))


def test_resolve_structural_mode():
    assert structural_mode(HOST_GATE) is StructuralMutationMode.APPLY
    assert _structural(capabilities_for_role("editor")) is StructuralMutationMode.APPLY
    assert _structural(capabilities_for_role("commenter")) is StructuralMutationMode.PROPOSE
    assert (
        _structural(capabilities_for_role("editor", with_mcp=True)) is StructuralMutationMode.APPLY
    )
    with pytest.raises(PermissionError):
        _structural(["view"])
    with pytest.raises(PermissionError):
        _structural(["comment"])


def test_authorize_structural_commands():
    authorize_document_command(capabilities_for_role("editor"), "SplitAtTime")
    authorize_document_command(capabilities_for_role("commenter"), "SplitAtTime")
    authorize_document_command(capabilities_for_role("editor"), "DeleteClip")
    authorize_document_command(capabilities_for_role("commenter"), "DeleteClip")
    with pytest.raises(PermissionError):
        authorize_document_command(["view"], "SplitAtTime")


def test_split_clips_at_multi_track(minimal_project, dialogue_wav):
    ws = _seed_dialogue_clips(minimal_project, dialogue_wav)
    report = split_clips_at(ws.project, 5.0, ["host", "guest"], defaults=load_defaults())
    assert report["operation"] == "split_clips_at"
    assert set(report["affected_tracks"]) == {"host", "guest"}
    assert any(r.operation == "split_clips_at" for r in ws.project.editorial.edit_log)
    assert len([c for c in ws.project.clips if c.track_id == "host"]) == 2


def test_split_at_time_apply_via_document(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    before = len(svc.ws.project.clips)
    cmd = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 5.0, "track_ids": ["host"]},
        client_id="host",
        role="viewer",
        client_seq=1,
    )
    out = svc.submit(cmd, actor=HOST_PERSON)
    assert out["ok"]
    assert len(svc.ws.project.clips) > before
    assert not any(e.type == EditDecisionType.SPLIT for e in svc.ws.project.edit_decisions)


def test_split_at_time_extra_times_is_one_history_step(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    before = len([c for c in svc.ws.project.clips if c.track_id == "host"])
    head = svc.ws.project.history.head_id()
    cmd = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 3.0, "extra_at_times": [6.0], "track_ids": ["host"]},
        client_id="host",
        role="viewer",
        client_seq=1,
    )
    out = svc.submit(cmd, actor=HOST_PERSON)
    assert out["ok"]
    host = sorted(
        (c for c in svc.ws.project.clips if c.track_id == "host"),
        key=lambda c: c.timeline_start,
    )
    assert len(host) == before + 2
    assert [round(c.timeline_start, 3) for c in host][-3:] == [0.0, 3.0, 6.0][-3:]
    undone = svc.ws.project.history.head_id()
    assert undone != head
    # One undo step returns to the state before both edges.
    from podcast_mcp.services.document import HistoryService

    HistoryService(svc.ws).undo(expected_head_id=undone)
    assert len([c for c in svc.ws.project.clips if c.track_id == "host"]) == before


def test_split_at_time_extra_time_without_clip_is_skipped(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    ws = ProjectWorkspace.open(minimal_project)
    TimelineService(ws).split_at_time(4.0, ["host"], extra_at_times=[99.0])
    assert len([c for c in ws.project.clips if c.track_id == "host"]) == 2
    with pytest.raises(ValueError, match="no clip at timeline"):
        TimelineService(ws).split_at_time(98.0, ["host"], extra_at_times=[99.0])


def test_split_at_time_suggest_proposes_every_edge(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    cmd = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 3.0, "extra_at_times": [6.0], "track_ids": ["host"]},
        client_id="guest",
        role="guest",
        client_seq=1,
    )
    out = svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")))
    assert out["ok"]
    pending = [e for e in svc.ws.project.edit_decisions if e.type == EditDecisionType.SPLIT]
    assert sorted(e.start for e in pending) == [3.0, 6.0]


def test_split_at_time_suggest_proposes(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    before_clips = len(svc.ws.project.clips)
    cmd = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 5.0, "track_ids": ["host"]},
        client_id="guest",
        role="guest",
        client_seq=1,
    )
    out = svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")))
    assert out["ok"]
    assert len(svc.ws.project.clips) == before_clips
    pending = [e for e in svc.ws.project.edit_decisions if e.type == EditDecisionType.SPLIT]
    assert len(pending) == 1
    assert pending[0].start == pending[0].end == 5.0
    assert pending[0].timebase == "timeline"

    count = EditService(svc.ws).approve([pending[0].id])
    assert count == 1
    assert len(svc.ws.project.clips) > before_clips
    assert not any(e.type == EditDecisionType.SPLIT for e in svc.ws.project.edit_decisions)


def _split_command(client_id: str, role: str) -> DocumentCommand:
    return DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 5.0, "track_ids": ["host"]},
        client_id=client_id,
        role=role,
        client_seq=1,
    )


def test_guest_split_proposal_reply_flags_the_proposal_at_the_top(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    before_clips = len(svc.ws.project.clips)
    reply = svc.submit(
        _split_command("guest", "guest"),
        audience="guest",
        actor=guest_actor(capabilities_for_role("commenter")),
    )
    assert reply["ok"]
    assert reply["split_outcome"] == {"kind": "suggested", "times": [5.0]}
    assert reply["command"] == {"type": "SplitAtTime"}
    assert len(svc.ws.project.clips) == before_clips


@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("retry", [False, True])
def test_applied_single_split_reports_its_actual_boundary(
    minimal_project, dialogue_wav, guest, retry
):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    command = _split_command("editor" if guest else "host", "guest" if guest else "viewer")
    audience = "guest" if guest else "host"
    actor = guest_actor(capabilities_for_role("editor")) if guest else HOST_PERSON
    reply = svc.submit(command, audience=audience, actor=actor)
    seq = reply["server_seq"]
    clips = len(svc.ws.project.clips)
    if retry:
        reply = svc.submit(command, audience=audience, actor=actor)
        assert reply["idempotent"] is True
        assert reply["server_seq"] == seq
        assert len(svc.ws.project.clips) == clips
    assert reply["ok"]
    piece = next(
        c for c in svc.ws.project.clips if c.track_id == "host" and c.timeline_start == 5.0
    )
    assert reply["split_outcome"] == {
        "kind": "split",
        "times": [5.0],
        "pieces": [{"track_id": "host", "clip_id": piece.id}],
    }
    if guest:
        assert reply["command"] == {"type": "SplitAtTime"}


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("guest", [False, True])
def test_split_reply_reports_only_applied_times(minimal_project, dialogue_wav, retry, guest):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    command = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 30.0, "extra_at_times": [5.0], "track_ids": ["host"]},
        client_id="editor",
        role="guest" if guest else "viewer",
        client_seq=1,
    )
    audience = "guest" if guest else "host"
    actor = guest_actor(capabilities_for_role("editor")) if guest else HOST_PERSON
    reply = svc.submit(command, audience=audience, actor=actor)
    clips_after_first = len(svc.ws.project.clips)
    if retry:
        first_seq = reply["server_seq"]
        reply = svc.submit(command, audience=audience, actor=actor)
        assert reply["idempotent"] is True
        assert reply["server_seq"] == first_seq
        assert len(svc.ws.project.clips) == clips_after_first
    assert reply["ok"]
    piece = next(
        c for c in svc.ws.project.clips if c.track_id == "host" and c.timeline_start == 5.0
    )
    assert reply["split_outcome"] == {
        "kind": "split",
        "times": [5.0],
        "pieces": [{"track_id": "host", "clip_id": piece.id}],
    }
    assert set(reply["split_outcome"]) == {"kind", "times", "pieces"}
    if guest:
        assert reply["command"] == {"type": "SplitAtTime"}
    assert reply["split_outcome"]["kind"] == "split"


def test_guest_split_proposal_retry_keeps_proposal_status(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    command = _split_command("guest", "guest")
    reply = svc.submit(
        command, audience="guest", actor=guest_actor(capabilities_for_role("commenter"))
    )
    seq = reply["server_seq"]
    clips = len(svc.ws.project.clips)
    retry = svc.submit(
        command, audience="guest", actor=guest_actor(capabilities_for_role("commenter"))
    )
    assert retry["idempotent"] is True
    assert retry["server_seq"] == seq
    assert retry["split_outcome"] == {"kind": "suggested", "times": [5.0]}
    assert retry["command"] == {"type": "SplitAtTime"}
    assert len(svc.ws.project.clips) == clips


def test_recovered_split_does_not_invent_lost_result_facts(
    minimal_project, dialogue_wav, monkeypatch
):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    command = _split_command("editor", "guest")
    real = svc.store._conn
    with monkeypatch.context() as patch:
        patch.setattr(svc.store, "_conn", FailingConnection(real, "INSERT INTO commands"))
        with pytest.raises(sqlite3.OperationalError):
            svc.submit(
                command, audience="guest", actor=guest_actor(capabilities_for_role("editor"))
            )
    clips = len(svc.ws.project.clips)
    recovered = DocumentSyncService.open(minimal_project)
    reply = recovered.submit(
        command, audience="guest", actor=guest_actor(capabilities_for_role("editor"))
    )
    assert reply["ok"]
    assert reply["idempotent"] is True
    assert "split_outcome" not in reply
    assert reply["command"] == {"type": "SplitAtTime"}
    assert len(recovered.ws.project.clips) == clips


def test_delete_clip_apply_and_suggest(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    TimelineService(svc.ws).split_at_time(4.0, ["host"])
    TimelineService(svc.ws).split_at_time(6.0, ["host"])
    clips = [c for c in svc.ws.project.clips if c.track_id == "host"]
    middle = next(
        c for c in clips if abs(c.timeline_start - 4.0) < 1e-6 and abs(c.timeline_end - 6.0) < 1e-6
    )
    cmd = DocumentCommand(
        type="DeleteClip",
        payload={"clip_id": middle.id, "mode": "gap"},
        client_id="guest",
        role="guest",
        client_seq=10,
    )
    out = svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")))
    assert out["ok"]
    pending = [e for e in svc.ws.project.edit_decisions if not e.applied]
    assert pending

    remaining = [c for c in svc.ws.project.clips if c.track_id == "host"]
    other = next(c for c in remaining if c.id != middle.id)
    cmd2 = DocumentCommand(
        type="DeleteClip",
        payload={"clip_id": other.id, "mode": "gap"},
        client_id="host",
        role="viewer",
        client_seq=11,
    )
    out2 = svc.submit(cmd2, actor=HOST_PERSON)
    assert out2["ok"]
    assert other.id not in {c.id for c in svc.ws.project.clips}


def test_ripple_delete_clip_apply(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    TimelineService(svc.ws).split_at_time(3.0, ["host"])
    TimelineService(svc.ws).split_at_time(5.0, ["host"])
    clips = [c for c in svc.ws.project.clips if c.track_id == "host"]
    middle = next(
        c for c in clips if abs(c.timeline_start - 3.0) < 1e-6 and abs(c.timeline_end - 5.0) < 1e-6
    )
    before_dur = svc.ws.project.timeline.duration_sec
    cmd = DocumentCommand(
        type="DeleteClip",
        payload={"clip_ids": [middle.id], "mode": "ripple"},
        client_id="host",
        role="viewer",
        client_seq=20,
    )
    out = svc.submit(cmd, actor=guest_actor(capabilities_for_role("editor")))
    assert out["ok"]
    assert svc.ws.project.timeline.duration_sec < before_dur


def test_structural_mode_from_payload_invalid():
    from podcast_mcp.services.document_sync.policy import structural_mode_from_payload

    with pytest.raises(ValueError, match="invalid _structural_mode"):
        structural_mode_from_payload({"_structural_mode": "nope"})


def test_split_at_time_no_tracks_raises(minimal_project, dialogue_wav):
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(ValueError, match="no tracks"):
        TimelineService(ws).split_at_time(1.0, [])


def test_delete_clips_empty_raises(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(ValueError, match="clip_ids required"):
        TimelineService(ws).delete_clips([], mode=EditMode.GAP)
    with pytest.raises(KeyError, match="unknown clip"):
        TimelineService(ws).delete_clips(["missing_clip"], mode=EditMode.RIPPLE)


def test_delete_clip_handler_requires_ids(minimal_project, dialogue_wav):
    from podcast_mcp.services.document_sync.registry import apply_command

    ws = _seed_dialogue_clips(minimal_project, dialogue_wav)
    with pytest.raises(ValueError, match="clip_id"):
        apply_command(ws, "DeleteClip", {"_structural_mode": "apply", "mode": "gap"})
    with pytest.raises(ValueError, match="clip_id"):
        apply_command(ws, "DeleteClip", {"_structural_mode": "propose", "mode": "ripple"})


def test_ripple_delete_clip_suggest(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    clip_id = next(c.id for c in svc.ws.project.clips if c.track_id == "host")
    before = len(svc.ws.project.clips)
    cmd = DocumentCommand(
        type="DeleteClip",
        payload={"clip_id": clip_id, "mode": "ripple", "reason": "guest cut"},
        client_id="guest",
        role="guest",
        client_seq=30,
    )
    out = svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")))
    assert out["ok"]
    assert len(svc.ws.project.clips) == before
    assert any(not e.applied for e in svc.ws.project.edit_decisions)


def test_split_clip_all_dialogue_tracks(minimal_project, dialogue_wav):
    ws = _seed_dialogue_clips(minimal_project, dialogue_wav)
    out = TimelineService(ws).split_clip(5.0)
    assert out.operation == "split_clips_at"
    assert set(out.affected_tracks) == {"host", "guest"}


def test_update_pending_split_and_skipped_track(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    cmd = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 5.0, "track_ids": ["host", "guest"]},
        client_id="guest",
        role="guest",
        client_seq=40,
    )
    svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")))
    pending = next(e for e in svc.ws.project.edit_decisions if e.type == EditDecisionType.SPLIT)
    updated = EditService(svc.ws).update_pending(
        pending.id, start=4.5, end=4.5, snap=False, track_ids=["host"]
    )
    assert updated.start == updated.end == 4.5
    assert updated.track_ids == ["host"]

    # Guest track has no clip past 10 - skip that id when applying multi-split mid-clip
    report = split_clips_at(
        svc.ws.project, 2.0, ["host", "nope"], record_log=True, defaults=load_defaults()
    )
    assert "host" in report["affected_tracks"]


def test_delete_clips_propose_ripple(minimal_project, dialogue_wav):
    ws = _seed_dialogue_clips(minimal_project, dialogue_wav)
    clip_id = next(c.id for c in ws.project.clips if c.track_id == "host")
    out = TimelineService(ws).delete_clips(
        [clip_id], mode=EditMode.RIPPLE, propose=True, reason="guest:ripple"
    )
    assert out.operation == "propose_delete_clips"
    assert out.mode == "ripple"
    assert any(e.reason == "guest:ripple" for e in ws.project.edit_decisions)


def test_append_split_requires_tracks(minimal_project, dialogue_wav):
    from podcast_mcp.edits.transcript_cuts import append_split_decision

    ws = _seed_dialogue_clips(minimal_project, dialogue_wav)
    with pytest.raises(ValueError, match="track_ids required"):
        append_split_decision(ws.project, 1.0, [])


def test_delete_clip_via_clip_ids_payload(minimal_project, dialogue_wav):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    TimelineService(svc.ws).split_at_time(5.0, ["host"])
    left = next(
        c for c in svc.ws.project.clips if c.track_id == "host" and abs(c.timeline_start) < 1e-6
    )
    cmd = DocumentCommand(
        type="DeleteClip",
        payload={"clip_ids": [left.id], "mode": "gap", "reason": "trim"},
        client_id="host",
        role="viewer",
        client_seq=50,
    )
    out = svc.submit(cmd, actor=guest_actor(capabilities_for_role("editor")))
    assert out["ok"]
    assert left.id not in {c.id for c in svc.ws.project.clips}


def test_split_clips_at_none_raises(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(ValueError, match="no tracks"):
        split_clips_at(ws.project, 1.0, [], defaults=load_defaults())


@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize(
    "times, first, end",
    [([5.0, 8.0], 5.0, 8.0), ([8.0, 5.0], 8.0, 10.0), ([30.0, 5.0, 8.0], 5.0, 8.0)],
)
@pytest.mark.parametrize("targets", [["host"], ["guest", "host"]])
def test_two_edge_split_reports_the_surviving_first_right_piece(
    minimal_project, dialogue_wav, guest, retry, times, first, end, targets
):
    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    command = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": times[0], "extra_at_times": times[1:], "track_ids": targets},
        client_id="editor" if guest else "host",
        role="guest" if guest else "viewer",
        client_seq=1,
    )
    audience = "guest" if guest else "host"
    actor = guest_actor(capabilities_for_role("editor")) if guest else HOST_PERSON
    reply = svc.submit(command, audience=audience, actor=actor)
    if retry:
        reply = svc.submit(command, audience=audience, actor=actor)
    pieces = [
        next(c for c in svc.ws.project.clips if c.track_id == tid and c.timeline_start == first)
        for tid in targets
    ]
    assert all(piece.timeline_end == end for piece in pieces)
    assert reply["split_outcome"]["pieces"] == [
        {"track_id": piece.track_id, "clip_id": piece.id} for piece in pieces
    ]
    if guest:
        assert reply["command"] == {"type": "SplitAtTime"}


@pytest.mark.parametrize(
    "pieces",
    [
        [{"track_id": "host", "clip_id": "right", "path": "/private"}],
        [{"track_id": "host", "clip_id": "right"}, {"track_id": "guest", "clip_id": "right"}],
        [{"track_id": "other", "clip_id": "right"}],
        [{"track_id": "host", "clip_id": "right"}, {"track_id": "guest", "clip_id": 42}],
        [],
        None,
    ],
)
def test_split_piece_projection_rejects_the_entire_invalid_selection(pieces):
    from podcast_mcp.services.document_sync.service import _split_reply_facts

    assert _split_reply_facts(
        "SplitAtTime",
        {
            "operation": "split_clips_at",
            "at_time": 5.0,
            "first_right_pieces": pieces,
        },
        ["host", "guest"],
    ) == {"split_outcome": {"kind": "split", "times": [5.0]}}


@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("retry", [False, True])
def test_repeated_target_keeps_every_surviving_piece_without_changing_the_mutation(
    minimal_project, dialogue_wav, guest, retry
):
    ws = _seed_dialogue_clips(minimal_project, dialogue_wav)
    host = next(c for c in ws.project.clips if c.track_id == "host")
    ws.project.timeline.clips.append(
        host.model_copy(update={"id": "overlap-host", "timeline_start": 2.0})
    )
    ws.project.timeline.duration_sec = 12.0
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    command = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 5.0, "extra_at_times": [8.0], "track_ids": ["host", "host"]},
        client_id="duplicate-target",
        role="guest" if guest else "viewer",
        client_seq=1,
    )
    audience = "guest" if guest else "host"
    actor = guest_actor(capabilities_for_role("editor")) if guest else HOST_PERSON
    reply = svc.submit(command, audience=audience, actor=actor)
    if retry:
        reply = svc.submit(command, audience=audience, actor=actor)
    expected = [
        next(
            c
            for c in svc.ws.project.clips
            if c.track_id == "host" and c.timeline_start == 5.0 and c.source_start == source
        )
        for source in [5.0, 3.0]
    ]
    assert len(svc.ws.project.clips) == 7
    assert all(c.timeline_end == 8.0 for c in expected)
    assert reply["split_outcome"]["pieces"] == [
        {"track_id": "host", "clip_id": c.id} for c in expected
    ]


def test_commenter_invalid_primary_time_is_rejected_before_saving_a_proposal(
    minimal_project, dialogue_wav
):
    from pydantic import ValidationError

    _seed_dialogue_clips(minimal_project, dialogue_wav)
    svc = DocumentSyncService.open(minimal_project)
    before = len(svc.ws.project.edit_decisions)
    from podcast_mcp.services.document_sync.payloads import parse_document_command

    with pytest.raises(ValidationError):
        command = parse_document_command(
            {
                "type": "SplitAtTime",
                "payload": {"at_time": -1.0, "track_ids": ["host"]},
                "client_id": "invalid-proposal",
                "role": "guest",
                "client_seq": 1,
            }
        )
        svc.submit(command, audience="guest", actor=guest_actor(capabilities_for_role("commenter")))
    assert len(svc.ws.project.edit_decisions) == before

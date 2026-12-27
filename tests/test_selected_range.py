from __future__ import annotations

import math
import random
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from actors import HOST_AGENT, HOST_PERSON, NAMED_AGENT, guest_actor
from pending_baseline import pending_baseline
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.decision_updates import update_pending_edit
from podcast_mcp.edits.edit_log import plan_restores
from podcast_mcp.edits.range_edits import _refuse_overlapping, edit_selected_range
from podcast_mcp.edits.range_target import RangeChangedError, range_geometry, range_media_seal
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    CutIntent,
    EditDecision,
    EditMode,
    EpisodeProject,
    ProposalOrigin,
    Track,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync import (
    INTERACTIVE_COMMAND,
    DocumentCommand,
    DocumentSyncService,
    validate_payload,
)
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.util.coded_error import CodedValueError


def fixture(project):
    project.tracks = [Track(id=t, label=t) for t in ["a", "b", "c"]]
    project.clips = [
        Clip(id="first", track_id="a", source_start=0, source_end=5, timeline_start=0),
        Clip(id="repeat", track_id="a", source_start=0, source_end=5, timeline_start=10),
        Clip(id="overlap", track_id="a", source_start=20, source_end=23, timeline_start=11),
        Clip(id="moved", track_id="b", source_start=30, source_end=35, timeline_start=10),
        Clip(id="other", track_id="c", source_start=0, source_end=20, timeline_start=0),
    ]
    project.timeline.duration_sec = 20
    return project


def target(project, intervals=((11, 12), (13, 14)), tracks=("a", "b")):
    spans = [RangeInterval(start=a, end=b) for a, b in intervals]
    return ExactRangeTarget(
        intervals=spans,
        track_ids=list(tracks),
        clips=range_geometry(project, spans, list(tracks)),
        media_seals={t: range_media_seal(project, t) for t in tracks},
    )


def spans(project, tid):
    return sorted(
        (c.source_start, c.source_end, c.timeline_start) for c in project.clips if c.track_id == tid
    )


def apply(project, selection, action="cut", propose=False):
    return edit_selected_range(
        project,
        [selection],
        action,
        propose=propose,
        reason="host:range",
        action_id="range_action",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=load_defaults(),
    )


def test_exact_cut_keeps_repeated_source_unselected_tracks_and_gaps(tmp_path):
    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    first, other = deepcopy(project.clips[0]), deepcopy(project.clips[-1])
    apply(project, target(project))
    assert spans(project, "a") == [(0, 1, 10), (0, 5, 0), (2, 3, 12), (4, 5, 14), (21, 22, 12)]
    assert spans(project, "b") == [(30, 31, 10), (32, 33, 12), (34, 35, 14)]
    assert next(c for c in project.clips if c.id == "first") == first
    assert next(c for c in project.clips if c.id == "other") == other
    assert project.timeline.duration_sec == 20
    assert project.editorial.edit_log[-1].params["action_id"] == "range_action"
    assert project.editorial.edit_log[-1].params["action"] == "cut"


def test_mute_is_local_to_occurrence(tmp_path):
    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    apply(project, target(project), "mute")
    assert project.editorial.edit_log[-1].params["action"] == "mute"
    assert not project.clips[0].mute_regions
    assert not next(c for c in project.clips if c.id == "other").mute_regions
    assert [
        (r.start_s, r.end_s)
        for r in next(c for c in project.clips if c.id == "repeat").mute_regions
    ] == [(1, 2), (3, 4)]
    assert [
        (r.start_s, r.end_s) for r in next(c for c in project.clips if c.id == "moved").mute_regions
    ] == [(31, 32), (33, 34)]


@pytest.mark.parametrize("second_action", ["cut", "mute"])
def test_bulk_exact_approval_composes_same_clip_baseline_and_one_undo(
    minimal_project, second_action
):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    before = deepcopy(ws.project.clips)
    for action_id, interval, action in [("one", (11, 12), "cut"), ("two", (13, 14), second_action)]:
        edit_selected_range(
            ws.project,
            [target(ws.project, (interval,), ("a", "b"))],
            action,
            propose=True,
            reason="guest:range",
            action_id=action_id,
            defaults=load_defaults(),
        )
    save_project(ws.project)
    sync = DocumentSyncService.open(minimal_project)
    sync.submit(
        DocumentCommand(
            type="ApproveEdits",
            payload={"ids": ["one", "two"]},
            client_id="host",
            role="viewer",
            client_seq=None,
        ),
        trusted_context=INTERACTIVE_COMMAND,
        actor=HOST_PERSON,
        intent="apply",
    )
    expected = [(0, 1, 10), (0, 5, 0), (2, 5, 12), (21, 23, 12)]
    if second_action == "cut":
        expected = [(0, 1, 10), (0, 5, 0), (2, 3, 12), (4, 5, 14), (21, 22, 12)]
    assert spans(sync.ws.project, "a") == expected
    assert spans(sync.ws.project, "b") == (
        [(30, 31, 10), (32, 33, 12), (34, 35, 14)]
        if second_action == "cut"
        else [(30, 31, 10), (32, 35, 12)]
    )
    if second_action == "mute":
        assert [
            (r.start_s, r.end_s)
            for r in next(
                c for c in sync.ws.project.clips if c.track_id == "b" and c.timeline_start == 12
            ).mute_regions
        ] == [(33, 34)]
    assert next(c for c in sync.ws.project.clips if c.id == "other") == before[-1]
    assert len(sync.ws.project.editorial.edit_log) == 2
    assert not sync.ws.project.edit_decisions
    HistoryService(sync.ws).undo()
    assert sync.ws.project.clips == before
    assert {e.id for e in sync.ws.project.edit_decisions} == {"one", "two"}


def test_exact_cut_uses_canonical_microfades_and_preserves_outer_edges(tmp_path):
    from podcast_mcp.config.defaults import join_micro_fade_ms

    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    project.clips[1].fade_in_ms = 3
    project.clips[1].fade_out_ms = 4
    apply(project, target(project, ((11, 12),), ("a",)))
    left = next(c for c in project.clips if c.track_id == "a" and c.timeline_start == 10)
    right = next(c for c in project.clips if c.timeline_start == 12 and c.source_start == 2)
    assert left.fade_in_ms == 3
    assert right.fade_out_ms == 4
    assert left.fade_out_ms == right.fade_in_ms == join_micro_fade_ms(defaults=load_defaults())


@pytest.mark.parametrize("action", ["cut", "mute"])
@pytest.mark.parametrize("propose", [False, True])
def test_unknown_implicit_lane_extent_rejects_whole_range(minimal_project, action, propose):
    from podcast_mcp.models import MediaAsset

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    ws.project.tracks.append(
        Track(id="unknown", label="unknown", media=MediaAsset(path="raw/host.wav"))
    )
    selection = target(ws.project, ((11, 12),), ("a", "unknown"))
    before = deepcopy(ws.project.model_dump())
    with pytest.raises(RangeChangedError, match="duration is unavailable"):
        apply(ws.project, selection, action, propose)
    assert ws.project.model_dump() == before


@pytest.mark.parametrize("action", ["cut", "mute"])
def test_all_gap_selected_lane_is_unchanged_at_exact_approval(minimal_project, action):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    selection = target(ws.project, ((6, 7),), ("a", "c"))
    gap_lane = deepcopy([c for c in ws.project.clips if c.track_id == "a"])
    apply(ws.project, selection, action, propose=True)
    approve_edits(ws.project, ["range_action"], defaults=load_defaults())
    assert [c for c in ws.project.clips if c.track_id == "a"] == gap_lane
    assert ws.project.track_by_id("a").timeline_empty is False


def test_pending_unknown_implicit_extent_rejects_approval_atomically(minimal_project):
    from podcast_mcp.models import MediaAsset
    from podcast_mcp.services.document import EditService

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    ws.project.tracks.append(
        Track(
            id="implicit", label="implicit", media=MediaAsset(path="raw/host.wav", duration_sec=20)
        )
    )
    apply(ws.project, target(ws.project, ((11, 12),), ("a", "implicit")), propose=True)
    ws.project.track_by_id("implicit").media.duration_sec = None
    before = deepcopy(ws.project.model_dump())
    with pytest.raises(RangeChangedError, match="duration is unavailable"):
        EditService(ws).approve(["range_action"], allow_exact=True)
    assert ws.project.model_dump() == before


@pytest.mark.parametrize("change", ["move", "gap_insert", "overlap", "mute"])
def test_stale_group_rejects_atomically_and_stays_pending(tmp_path, change):
    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    selection = target(project, ((11, 16),))
    apply(project, selection, propose=True)
    if change == "move":
        project.clips[1].timeline_start += 1
    elif change == "gap_insert":
        project.clips.append(
            Clip(id="new", track_id="a", source_start=40, source_end=41, timeline_start=15)
        )
    elif change == "overlap":
        project.clips.append(
            Clip(id="new", track_id="b", source_start=40, source_end=41, timeline_start=11)
        )
    else:
        project.clips[1].fade_in_ms = 25
    before = deepcopy(project.clips)
    with pytest.raises(RangeChangedError, match="again"):
        approve_edits(project, ["range_action"], defaults=load_defaults())
    assert project.clips == before
    assert len(project.edit_decisions) == 1


@pytest.mark.parametrize("snap", [True, False])
def test_exact_proposal_rejects_legacy_timing(tmp_path, snap):
    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    apply(project, target(project), propose=True)
    before = deepcopy(project.edit_decisions)
    with pytest.raises(ValueError, match="cannot change source timing"):
        update_pending_edit(
            project, "range_action", start=0, end=1, snap=snap, defaults=load_defaults()
        )
    assert project.edit_decisions == before


def test_gap_cannot_mutate(tmp_path):
    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    with pytest.raises(ValueError, match="No audible media"):
        apply(project, target(project, ((6, 8),)))


def command(selection, action="cut"):
    return DocumentCommand(
        type="EditSelectedRange",
        payload={"action": action, "targets": [selection.model_dump(mode="json")]},
        client_id="test-range",
        client_seq=None,
        role="viewer",
    )


@pytest.mark.parametrize(
    ("caps", "range_policy", "structural_mode"),
    [
        (None, "propose", None),
        (capabilities_for_role("commenter"), "apply", None),
        (capabilities_for_role("editor"), "apply", "propose"),
    ],
    ids=["agent", "commenter", "editor-offline"],
)
def test_agents_suggest_guests_and_offline_edits_propose(
    minimal_project, caps, range_policy, structural_mode
):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    cmd = command(target(svc.ws.project))
    before = deepcopy(svc.ws.project.clips)
    intent = structural_mode or (range_policy if range_policy == "apply" else None)
    result = svc.submit(cmd, actor=HOST_AGENT if caps is None else guest_actor(caps), intent=intent)
    assert result["ok"]
    assert svc.ws.project.clips == before
    [proposal] = svc.ws.project.edit_decisions
    assert proposal.reason == (
        ("agent:range" if caps is None else "guest:suggest") + ":acoustic_review:audio_unavailable"
    )
    if caps and "edit" not in caps:
        with pytest.raises(PermissionError):
            svc.submit(
                DocumentCommand(
                    type="ApproveEdits",
                    payload={"ids": [cmd.command_id]},
                    client_id="guest",
                    client_seq=None,
                    role="guest",
                ),
                actor=guest_actor(caps),
            )
    approve = DocumentCommand(
        type="ApproveEdits",
        payload={"ids": [cmd.command_id]},
        client_id="host",
        client_seq=None,
        role="viewer",
    )
    svc.submit(approve, trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply")
    assert not svc.ws.project.edit_decisions
    assert spans(svc.ws.project, "b") == [(30, 31, 10), (32, 33, 12), (34, 35, 14)]
    HistoryService(svc.ws).undo()
    assert svc.ws.project.clips == before
    assert len(svc.ws.project.edit_decisions) == 1


def test_only_trusted_context_marks_selected_boundaries_human(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)

    interactive = command(target(svc.ws.project))
    svc.submit(
        interactive,
        trusted_context=INTERACTIVE_COMMAND,
        actor=guest_actor(capabilities_for_role("commenter")),
        intent="apply",
    )
    automated = command(target(svc.ws.project))
    svc.submit(
        automated,
        actor=guest_actor(capabilities_for_role("commenter", with_mcp=True)),
        intent="apply",
    )

    by_id = {edit.id: edit for edit in svc.ws.project.edit_decisions}
    assert (
        by_id[interactive.command_id].proposal_origin,
        by_id[interactive.command_id].boundary_intent,
    ) == (ProposalOrigin.HUMAN, CutIntent.HUMAN_BOUNDARIES)
    assert (
        by_id[automated.command_id].proposal_origin,
        by_id[automated.command_id].boundary_intent,
    ) == (ProposalOrigin.PROGRAMMATIC, CutIntent.PROGRAMMATIC)

    svc.ws.project.edit_decisions.append(
        EditDecision(
            id="human-nudge",
            track_id="c",
            start=5.0,
            end=6.0,
            proposal_origin=ProposalOrigin.HUMAN,
            boundary_intent=CutIntent.HUMAN_BOUNDARIES,
            applied=False,
        )
    )
    svc.ws.save()
    svc.submit(
        DocumentCommand(
            type="UpdatePendingEdit",
            payload={
                "id": "human-nudge",
                "start": 5.1,
                "end": 6.1,
                "expected": pending_baseline(svc.ws.project, "human-nudge"),
            },
            client_id="host",
            client_seq=None,
            role="viewer",
        ),
        actor=HOST_PERSON,
    )
    updated = next(edit for edit in svc.ws.project.edit_decisions if edit.id == "human-nudge")
    assert (updated.proposal_origin, updated.boundary_intent) == (
        ProposalOrigin.HUMAN,
        CutIntent.PROGRAMMATIC,
    )

    svc.ws.project.edit_decisions.append(
        EditDecision(
            id="witnessed-human-nudge",
            track_id="b",
            type="remove",
            start=30.0,
            end=31.0,
            source_timeline_span=RangeInterval(start=10.0, end=11.0),
            proposal_origin=ProposalOrigin.PROGRAMMATIC,
            boundary_intent=CutIntent.HUMAN_BOUNDARIES,
            applied=False,
        )
    )
    svc.ws.save()
    svc.submit(
        DocumentCommand(
            type="UpdatePendingEdit",
            payload={
                "id": "witnessed-human-nudge",
                "start": 30.1,
                "end": 31.1,
                "snap": True,
                "expected": pending_baseline(svc.ws.project, "witnessed-human-nudge"),
            },
            client_id="host",
            client_seq=None,
            role="viewer",
        ),
        actor=HOST_PERSON,
    )
    saved = load_project(minimal_project)
    witnessed = next(e for e in saved.edit_decisions if e.id == "witnessed-human-nudge")
    assert (witnessed.start, witnessed.end) == (30.1, 31.1)
    assert witnessed.source_timeline_span is not None
    assert (
        witnessed.source_timeline_span.start,
        witnessed.source_timeline_span.end,
    ) == pytest.approx((10.1, 11.1))
    assert (witnessed.proposal_origin, witnessed.boundary_intent) == (
        ProposalOrigin.PROGRAMMATIC,
        CutIntent.PROGRAMMATIC,
    )


@pytest.mark.parametrize("command_type", ["EditSelectedRange", "UpdatePendingEdit"])
def test_payload_cannot_forge_internal_boundary_intent(command_type):
    payload = (
        {"action": "cut", "targets": [{}]}
        if command_type == "EditSelectedRange"
        else {"id": "pending", "start": 1.0, "end": 2.0, "snap": False}
    )
    with pytest.raises((ValidationError, CodedValueError), match="_boundary_intent"):
        validate_payload(command_type, payload | {"_boundary_intent": "human_boundaries"})


@pytest.mark.parametrize("action", ["cut", "mute"])
@pytest.mark.parametrize(
    "caps", [capabilities_for_role("editor"), capabilities_for_role("editor", with_mcp=True)]
)
def test_edit_guest_range_applies_with_one_undo(minimal_project, caps, action):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    before = deepcopy(svc.ws.project.clips)
    svc.submit(
        command(target(svc.ws.project), action),
        trusted_context=INTERACTIVE_COMMAND,
        actor=guest_actor(caps),
        intent="apply",
    )
    assert not svc.ws.project.edit_decisions
    assert svc.ws.project.editorial.edit_log[-1].params["action"] == action
    if action == "cut":
        assert spans(svc.ws.project, "b") == [(30, 31, 10), (32, 33, 12), (34, 35, 14)]
    else:
        assert [
            (r.start_s, r.end_s)
            for r in next(c for c in svc.ws.project.clips if c.id == "moved").mute_regions
        ] == [(31, 32), (33, 34)]
    HistoryService(svc.ws).undo()
    assert svc.ws.project.clips == before


def _history_params(ws):
    entry = next(
        e for e in reversed(ws.project.history.entries) if e.operation == "edit_selected_range"
    )
    return entry.params


def _spoken(ws, text_words):
    from podcast_mcp.models import Transcript, TranscriptWord

    ws.project.transcripts = [
        Transcript(
            track_id="b",
            words=[
                TranscriptWord(text=w, start=30 + i, end=30.9 + i) for i, w in enumerate(text_words)
            ],
        )
    ]
    save_project(ws.project)


@pytest.mark.parametrize("action", ["cut", "mute"])
def test_range_edit_history_records_where_and_what_was_said(minimal_project, action):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    _spoken(ws, ["so", "uncle", "said", "no"])
    svc = DocumentSyncService.open(minimal_project)
    svc.submit(
        command(target(svc.ws.project, intervals=((11, 13),), tracks=("b",)), action),
        trusted_context=INTERACTIVE_COMMAND,
        actor=guest_actor(capabilities_for_role("editor")),
        intent="apply",
    )
    params = _history_params(svc.ws)
    assert params["action"] == action
    assert (params["timeline_start"], params["timeline_end"]) == (11, 13)
    assert params["excerpt"] == "uncle said"


def test_range_edit_history_shortens_a_long_excerpt_and_omits_an_empty_one(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    _spoken(ws, ["extraordinarily"] * 6)
    svc = DocumentSyncService.open(minimal_project)
    svc.submit(
        command(target(svc.ws.project, intervals=((10, 16),), tracks=("b",)), "cut"),
        trusted_context=INTERACTIVE_COMMAND,
        actor=guest_actor(capabilities_for_role("editor")),
        intent="apply",
    )
    excerpt = _history_params(svc.ws)["excerpt"]
    assert excerpt == "extraordinarily extraordinarily…"

    svc.ws.project.transcripts = []
    svc.submit(
        command(target(svc.ws.project, intervals=((1, 2),), tracks=("a",)), "mute"),
        trusted_context=INTERACTIVE_COMMAND,
        actor=guest_actor(capabilities_for_role("editor")),
        intent="apply",
    )
    params = _history_params(svc.ws)
    assert "excerpt" not in params
    assert (params["timeline_start"], params["timeline_end"]) == (1, 2)


@pytest.mark.parametrize(
    ("command_type", "payload"),
    [
        ("EditSelectedRange", None),
        ("SuggestPendingEdit", {"track_id": "a", "start": 11.0, "end": 12.0}),
    ],
)
def test_view_play_comment_guest_cannot_edit_or_suggest(minimal_project, command_type, payload):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    before = deepcopy(svc.ws.project.clips)
    cmd = command(target(svc.ws.project))
    if payload is not None:
        cmd = DocumentCommand(
            type=command_type, payload=payload, client_id="guest", client_seq=None, role="guest"
        )
    with pytest.raises(PermissionError, match=command_type):
        svc.submit(
            cmd, actor=guest_actor(["view", "play", "comment", "reply", "action"]), intent="apply"
        )
    assert svc.ws.project.clips == before
    assert not svc.ws.project.edit_decisions


def test_host_atomic_undo_and_idempotent_replay(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    before = deepcopy(svc.ws.project.clips)
    cmd = command(target(svc.ws.project))
    svc.submit(cmd, trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply")
    assert not svc.ws.project.edit_decisions
    assert (
        svc.submit(cmd, trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply")[
            "idempotent"
        ]
        is True
    )
    HistoryService(svc.ws).undo()
    assert svc.ws.project.clips == before


@pytest.mark.parametrize("field", ["apply", "scope", "authority", "_range_policy"])
def test_wire_cannot_elevate(minimal_project, field):
    project = fixture(load_project(minimal_project))
    payload = command(target(project)).payload | {field: "apply"}
    with pytest.raises(ValidationError):
        validate_payload("EditSelectedRange", payload)


def test_service_stale_conflict(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    selection = target(ws.project)
    ws.project.clips[1].timeline_start = 20
    save_project(ws.project)
    with pytest.raises(DocumentConflictError):
        DocumentSyncService.open(minimal_project).submit(
            command(selection), actor=HOST_PERSON, intent="apply"
        )


def test_full_lane_cut_reload_render_and_undo(minimal_project):
    import wave

    import numpy as np

    from podcast_mcp.engines.clips_ops import set_track_clips
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.engines.timeline_render import render_track_segment
    from podcast_mcp.models import MediaAsset
    from podcast_mcp.util.timebase import SourceSec

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = [
        Track(id="a", label="a", media=MediaAsset(path="raw/host.wav", duration_sec=1))
    ]
    ws.project.clips = [
        Clip(id="full", track_id="a", source_start=0, source_end=1, timeline_start=0)
    ]
    ws.project.timeline.duration_sec = 1
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    svc.submit(
        command(target(svc.ws.project, ((0, 1),), ("a",))),
        trusted_context=INTERACTIVE_COMMAND,
        actor=HOST_PERSON,
        intent="apply",
    )
    project = load_project(minimal_project)
    assert project.tracks[0].timeline_empty is True
    assert project.clips == []
    assert SessionTimeline(project).source_to_timeline("a", SourceSec(0.5)) is None
    output = project.workspace_path() / "silent.wav"
    render_track_segment(project, "a", 0, 1, output, {})
    with wave.open(str(output), "rb") as audio:
        assert audio.getnframes() == 48000
        assert np.max(np.abs(np.frombuffer(audio.readframes(48000), dtype=np.int16))) == 0
    set_track_clips(
        project,
        "a",
        [Clip(id="added", track_id="a", source_start=0, source_end=1, timeline_start=0)],
    )
    assert project.tracks[0].timeline_empty is False
    HistoryService(svc.ws).undo()
    assert svc.ws.project.clips[0].id == "full"
    assert svc.ws.project.tracks[0].timeline_empty is False


def test_implicit_media_selection_is_read_only_until_apply(minimal_project):
    from podcast_mcp.models import MediaAsset

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = [
        Track(id="a", label="a", media=MediaAsset(path="raw/host.wav", duration_sec=5))
    ]
    selection = target(ws.project, ((1, 2),), ("a",))
    assert not ws.project.clips
    apply(ws.project, selection)
    assert spans(ws.project, "a") == [(0, 1, 0), (2, 5, 2)]


def test_media_change_invalidates_proposal(tmp_path):
    from podcast_mcp.models import MediaAsset

    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    selection = target(project)
    project.tracks[0].media = MediaAsset(path="different.wav")
    with pytest.raises(RangeChangedError):
        apply(project, selection)


@pytest.mark.refine_gate
def test_manual_range_and_exact_only_approval_work_with_pending_refinement(minimal_project):
    from podcast_mcp.edits.transcript_refine_status import (
        REFINE_GATE,
        TranscriptRefineRequiredError,
    )
    from podcast_mcp.models import EditDecision
    from podcast_mcp.services.document import EditService

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    REFINE_GATE.mark_pending(ws.project)
    service = EditService(ws)
    service.edit_selected_range(
        [target(ws.project)],
        "mute",
        propose=False,
        reason="host:range",
        action_id="manual",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
    )
    service.edit_selected_range(
        [target(ws.project)], "cut", propose=True, reason="guest:range", action_id="exact"
    )
    ws.project.edit_decisions.append(
        EditDecision(id="source", track_id="a", type="remove", start=0, end=1, applied=False)
    )
    with pytest.raises(TranscriptRefineRequiredError):
        service.approve(["exact", "source"], allow_exact=True)
    assert not next(e for e in ws.project.edit_decisions if e.id == "exact").applied
    with pytest.raises(TranscriptRefineRequiredError):
        service.approve(["source"], allow_exact=True)
    with pytest.raises(TranscriptRefineRequiredError):
        service.cut_text_match("word", track_id="a")
    assert (
        service.approve(["exact"], allow_exact=True, application_intent=CutIntent.HUMAN_BOUNDARIES)
        == 1
    )


def test_a_host_route_that_proposes_structural_edits_still_decides_exact_ranges(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    selection = target(ws.project)
    url = f"/api/document/command?path={quote(str(minimal_project))}"

    def post(command_type, payload, client_seq):
        return client.post(
            url,
            json={
                "type": command_type,
                "payload": payload,
                "client_id": "studio-tab",
                "client_seq": client_seq,
                "structural_mode": "propose",
            },
        )

    with TestClient(create_app()) as client:
        proposed = post("EditSelectedRange", command(selection).payload, 1)
        assert proposed.status_code == 200, proposed.text
        [proposal] = load_project(minimal_project).edit_decisions
        assert proposal.reason.startswith("host:range")
        approved = post("ApproveEdits", {"ids": [proposal.id]}, 2)
        assert approved.status_code == 200, approved.text
    assert not load_project(minimal_project).edit_decisions
    assert spans(load_project(minimal_project), "b") == [(30, 31, 10), (32, 33, 12), (34, 35, 14)]


def test_supported_agent_cannot_approve_exact_proposal(minimal_project):
    from podcast_mcp.services.document_sync import submit_host_document_command

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    with acting_as(NAMED_AGENT):
        result = submit_host_document_command(
            str(minimal_project), "EditSelectedRange", command(target(ws.project)).payload
        )
        proposal = load_project(minimal_project).edit_decisions[0]
        assert result["ok"]
        assert proposal.author == "agent:test"
        for deciding in ("ApproveEdits", "ApplySuggestedActions"):
            with pytest.raises(PermissionError) as raised:
                submit_host_document_command(str(minimal_project), deciding, {"ids": [proposal.id]})
            assert raised.value.code == "actor_not_permitted"
    assert len(load_project(minimal_project).edit_decisions) == 1


def test_saved_receipt_replay_has_no_result_or_second_history(minimal_project):
    import sqlite3
    from unittest.mock import patch

    from sqlite_helpers import FailingConnection

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    cmd = command(target(svc.ws.project))
    before = deepcopy(svc.ws.project.clips)
    with patch.object(
        svc.store, "_conn", FailingConnection(svc.store._conn, "INSERT INTO commands")
    ):
        with pytest.raises(sqlite3.OperationalError):
            svc.submit(cmd, trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply")
    retry = DocumentSyncService.open(minimal_project)
    result = retry.submit(
        cmd, trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply"
    )
    assert result["idempotent"] is True
    assert result["command"]["payload"]["result"] is None
    assert retry.ws.project.editorial.edit_log[-1].params["action_id"] == cmd.command_id
    HistoryService(retry.ws).undo()
    assert retry.ws.project.clips == before


def test_direct_mcp_cannot_reject_exact_proposal_but_human_cli_can(minimal_project):
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app
    from podcast_mcp.mcp import server

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    apply(ws.project, target(ws.project), propose=True)
    save_project(ws.project)
    before = deepcopy(ws.project.clips)
    with pytest.raises(PermissionError, match="interactive host"):
        server.reject_edits_tool(str(minimal_project), ["range_action"])
    assert len(load_project(minimal_project).edit_decisions) == 1
    result = CliRunner().invoke(
        app, ["edit", "reject", "--project", str(minimal_project), "--ids", "range_action"]
    )
    assert result.exit_code == 0, result.output
    assert "Removed 1 edit(s)" in result.output
    restored = load_project(minimal_project)
    assert restored.edit_decisions == []
    assert restored.clips == before


@pytest.mark.parametrize("ids", [None, "action", [{}], [["action"]], [1]])
@pytest.mark.parametrize("action", ["ApproveEdits", "RejectEdits"])
def test_decision_policy_validates_ids_before_membership(minimal_project, ids, action):
    svc = DocumentSyncService.open(minimal_project)
    fixture(svc.ws.project)
    apply(svc.ws.project, target(svc.ws.project), propose=True)
    save_project(svc.ws.project)
    with pytest.raises(ValueError):
        svc.submit(
            DocumentCommand(
                type=action, payload={"ids": ids}, client_id="agent", role="agent", client_seq=None
            ),
            actor=HOST_PERSON,
        )
    assert len(load_project(minimal_project).edit_decisions) == 1


def test_propose_range_cut_tool_assesses_edges_and_human_approval_overrides(minimal_project):
    import json
    import wave

    import numpy as np

    from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
    from podcast_mcp.mcp.tools.edits import propose_range_cut_tool
    from podcast_mcp.models import MediaAsset, Transcript, TranscriptWord

    ws = ProjectWorkspace.open(minimal_project)
    rate = 16000
    samples = np.zeros(rate * 3)
    samples[rate : rate * 2] = 0.2 * np.sin(2 * np.pi * 180 * np.arange(rate) / rate)
    path = ws.project.workspace_path() / "raw" / "edge.wav"
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes((samples * 32767).astype("<i2").tobytes())
    ws.project.tracks = [
        Track(id="a", label="a", media=MediaAsset(path="raw/edge.wav", duration_sec=3))
    ]
    ws.project.clips = [Clip(id="a", track_id="a", source_start=0, source_end=3, timeline_start=0)]
    ws.project.transcripts = [
        Transcript(track_id="a", words=[TranscriptWord(text="word", start=1, end=2)])
    ]
    save_project(ws.project)
    before = deepcopy(ws.project.clips)
    with acting_as(NAMED_AGENT):
        out = json.loads(
            propose_range_cut_tool(str(minimal_project), 1.2, 1.4, "agent-cut-1", ["a"])
        )
    assert (out["action_ids"], out["proposed"]) == (["agent-cut-1"], True)
    saved = load_project(minimal_project)
    assert saved.clips == before
    (proposal,) = saved.edit_decisions
    assert proposal.author == "agent:test"
    assert proposal.exact_range is not None
    assert proposal.exact_range.track_ids == ["a"]
    assert proposal.review_required
    assert "acoustic_review" in proposal.reason and "word_edge" in proposal.reason
    assert (proposal.start, proposal.end) == (1.2, 1.4)
    assert proposal.proposal_origin is ProposalOrigin.PROGRAMMATIC
    sync = DocumentSyncService.open(minimal_project)

    def approval():
        return DocumentCommand(
            type="ApproveEdits",
            payload={"ids": [proposal.id], "confirm_cut_speech": True},
            client_id="host",
            role="viewer",
            client_seq=None,
        )

    with pytest.raises(ScopeChangedAtApproval, match="held edges"):
        sync.submit(approval(), actor=HOST_PERSON, intent="apply")
    assert sync.ws.project.clips == before
    assert not sync.ws.project.editorial.edit_log
    assert sync.ws.project.edit_decisions[0].proposal_origin is ProposalOrigin.PROGRAMMATIC
    sync.submit(approval(), trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply")
    assert spans(sync.ws.project, "a") == [(0, 1.2, 0), (1.4, 3, 1.4)]
    assert len(sync.ws.project.editorial.edit_log) == 1
    HistoryService(sync.ws).undo()
    assert sync.ws.project.edit_decisions[0].proposal_origin is ProposalOrigin.PROGRAMMATIC
    assert sync.ws.project.edit_decisions[0].boundary_intent is CutIntent.PROGRAMMATIC


def test_cli_proposal_needs_trusted_human_approval_when_audio_is_unavailable(minimal_project):
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    runner = CliRunner()
    args = ["--project", str(minimal_project)]
    result = runner.invoke(
        app,
        [
            *("edit", "propose-range-cut", *args, "--start", "11", "--end", "12"),
            *("--tracks", "a,b", "--command-id", "cli-cut"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert runner.invoke(app, ["edit", "approve", *args, "--ids", "cli-cut"]).exit_code != 0
    sync = DocumentSyncService.open(minimal_project)
    sync.submit(
        DocumentCommand(
            type="ApproveEdits",
            payload={"ids": ["cli-cut"]},
            client_id="host",
            role="viewer",
            client_seq=None,
        ),
        trusted_context=INTERACTIVE_COMMAND,
        actor=HOST_PERSON,
        intent="apply",
    )
    cut = load_project(minimal_project)
    assert spans(cut, "b") == [(30, 31, 10), (32, 35, 12)]
    assert spans(cut, "c") == [(0, 20, 0)]


def test_per_speaker_targets_cut_each_track_only_and_undo_as_one_step(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    before = deepcopy(svc.ws.project.clips)
    host_hit = target(svc.ws.project, ((11, 12),), ("a",))
    guest_hit = target(svc.ws.project, ((11.5, 12.5),), ("b",))
    cmd = DocumentCommand(
        type="EditSelectedRange",
        payload={
            "action": "cut",
            "targets": [host_hit.model_dump(mode="json"), guest_hit.model_dump(mode="json")],
        },
        client_id="test-range",
        client_seq=None,
        role="viewer",
    )
    result = svc.submit(cmd, trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply")
    assert result["ok"]
    assert spans(svc.ws.project, "a") == [(0, 1, 10), (0, 5, 0), (2, 5, 12), (21, 23, 12)]
    assert spans(svc.ws.project, "b") == [(30, 31.5, 10), (32.5, 35, 12.5)]
    assert spans(svc.ws.project, "c") == [(0, 20, 0)]
    assert [e.params["action_id"] for e in svc.ws.project.editorial.edit_log] == [
        cmd.command_id,
        f"{cmd.command_id}:1",
    ]
    HistoryService(svc.ws).undo()
    assert svc.ws.project.clips == before


def test_two_proposed_targets_get_stable_ids(tmp_path):
    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    result = edit_selected_range(
        project,
        [target(project, ((11, 12),), ("a",)), target(project, ((11, 12),), ("b",))],
        "cut",
        propose=True,
        reason="agent:range",
        action_id="batch",
        defaults=load_defaults(),
    )
    assert result["action_ids"] == ["batch", "batch:1"]
    assert [e.id for e in project.edit_decisions] == ["batch", "batch:1"]


def test_one_bad_target_changes_nothing(tmp_path):
    project = fixture(EpisodeProject.create("range", str(tmp_path)))
    before = deepcopy(project.clips)
    with pytest.raises(ValueError, match="No audible media"):
        edit_selected_range(
            project,
            [target(project, ((11, 12),), ("a",)), target(project, ((6, 8),))],
            "cut",
            propose=False,
            reason="host:range",
            action_id="range_action",
            defaults=load_defaults(),
        )
    assert project.clips == before


def test_the_old_single_target_key_is_refused():
    with pytest.raises(ValidationError):
        validate_payload("EditSelectedRange", {"action": "cut", "target": {}})
    with pytest.raises(ValidationError):
        validate_payload("EditSelectedRange", {"action": "cut", "targets": []})


def one_speaker_project(tmp_path):
    project = EpisodeProject.create("range", str(tmp_path))
    project.tracks = [Track(id="a", label="a"), Track(id="b", label="b")]
    project.clips = [
        Clip(id="host", track_id="a", source_start=0, source_end=60, timeline_start=0),
        Clip(id="guest", track_id="b", source_start=0, source_end=60, timeline_start=0),
    ]
    project.timeline.duration_sec = 60
    return project


def cut_targets(project, targets, action_id="batch"):
    return edit_selected_range(
        project,
        targets,
        "cut",
        propose=False,
        reason="host:range",
        action_id=action_id,
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=load_defaults(),
    )


def test_batch_materializes_shared_implicit_clip_once(minimal_project):
    from podcast_mcp.models import MediaAsset

    project = ProjectWorkspace.open(minimal_project).project
    project.tracks = [
        Track(id="a", label="a", media=MediaAsset(path="raw/host.wav", duration_sec=5))
    ]
    assert not project.clips
    cut_targets(
        project,
        [
            target(project, ((1, 2),), ("a",)),
            target(project, ((3, 4),), ("a",)),
        ],
    )
    assert spans(project, "a") == [(0, 1, 0), (2, 3, 2), (4, 5, 4)]
    assert len(project.editorial.edit_log) == 2


@pytest.mark.parametrize(
    "first_tracks, second_tracks",
    [(("a",), ("a",)), (("a",), ("a", "b")), (("a", "b"), ("b",))],
)
def test_targets_overlapping_on_a_shared_track_are_refused(tmp_path, first_tracks, second_tracks):
    project = one_speaker_project(tmp_path)
    before = deepcopy(project.clips)
    with pytest.raises(ValueError, match="Two targets cover the same audio") as refused:
        cut_targets(
            project,
            [
                target(project, ((10, 12),), first_tracks),
                target(project, ((11, 13),), second_tracks),
            ],
        )
    assert refused.value.code == "overlapping_targets"
    assert project.clips == before
    assert project.editorial.edit_log == []


def test_targets_that_only_touch_or_share_no_track_are_cut(tmp_path):
    project = one_speaker_project(tmp_path)
    cut_targets(
        project,
        [
            target(project, ((10, 12),), ("a",)),
            target(project, ((12, 13),), ("a",)),
            target(project, ((10, 12),), ("b",)),
        ],
    )
    assert spans(project, "a") == [(0, 10, 0), (13, 60, 13)]
    assert spans(project, "b") == [(0, 10, 0), (12, 60, 12)]
    assert len(project.editorial.edit_log) == 3


def test_a_derived_id_cannot_reuse_an_id_another_command_chose(tmp_path):
    project = one_speaker_project(tmp_path)
    edit_selected_range(
        project,
        [target(project, ((10, 11),), ("a",))],
        "cut",
        propose=True,
        reason="agent:range",
        action_id="batch:1",
        defaults=load_defaults(),
    )
    with pytest.raises(ValueError, match="batch:1 is already used") as refused:
        edit_selected_range(
            project,
            [target(project, ((20, 21),), ("a",)), target(project, ((20, 21),), ("b",))],
            "cut",
            propose=True,
            reason="agent:range",
            action_id="batch",
            defaults=load_defaults(),
        )
    assert refused.value.code == "edit_id_taken"
    assert [e.id for e in project.edit_decisions] == ["batch:1"]


def test_an_empty_target_list_is_refused(tmp_path):
    project = one_speaker_project(tmp_path)
    with pytest.raises(ValueError, match="at least one target") as refused:
        cut_targets(project, [])
    assert refused.value.code == "no_targets"


def test_an_applied_command_id_cannot_be_reused_by_a_derived_id(tmp_path):
    project = one_speaker_project(tmp_path)
    cut_targets(project, [target(project, ((10, 11),), ("a",))], action_id="batch:1")
    with pytest.raises(ValueError, match="batch:1 is already used") as refused:
        cut_targets(
            project,
            [target(project, ((20, 21),), ("a",)), target(project, ((20, 21),), ("b",))],
        )
    assert refused.value.code == "edit_id_taken"
    assert len(project.editorial.edit_log) == 1


def wide_targets(count, per_target, tracks):
    return [
        ExactRangeTarget.model_construct(
            kind="exact_range",
            intervals=[
                RangeInterval(start=n * 2000 + i * 2, end=n * 2000 + i * 2 + 1)
                for i in range(per_target)
            ],
            track_ids=tracks,
            clips=[],
            media_seals={},
        )
        for n in range(count)
    ]


def brute_force_overlaps(targets):
    for i, first in enumerate(targets):
        for second in targets[i + 1 :]:
            if not set(first.track_ids) & set(second.track_ids):
                continue
            for a in first.intervals:
                for b in second.intervals:
                    if a.start < b.end and b.start < a.end:
                        return True
    return False


def test_the_overlap_check_agrees_with_a_pairwise_check_on_random_targets():
    rng = random.Random(7)
    refused = accepted = 0
    for _ in range(3000):
        targets = []
        for _ in range(rng.randint(1, 5)):
            cuts = sorted(rng.sample(range(0, 40), rng.randint(1, 3) * 2))
            intervals = [
                RangeInterval(start=cuts[i], end=cuts[i + 1]) for i in range(0, len(cuts), 2)
            ]
            tracks = rng.sample(["a", "b", "c"], rng.randint(1, 2))
            targets.append(
                ExactRangeTarget.model_construct(
                    kind="exact_range",
                    intervals=intervals,
                    track_ids=tracks,
                    clips=[],
                    media_seals={},
                )
            )
        try:
            _refuse_overlapping(targets)
        except ValueError:
            refused += 1
            assert brute_force_overlaps(targets)
        else:
            accepted += 1
            assert not brute_force_overlaps(targets)
    assert refused > 100 and accepted > 100


def test_the_overlap_check_is_fast_at_the_payload_limits():
    comparisons = 0

    class CountedFloat(float):
        def __eq__(self, other):
            nonlocal comparisons
            comparisons += 1
            return float.__eq__(self, other)

        def __lt__(self, other):
            nonlocal comparisons
            comparisons += 1
            return float.__lt__(self, other)

        def __gt__(self, other):
            nonlocal comparisons
            comparisons += 1
            return float.__gt__(self, other)

        __hash__ = float.__hash__

    targets = wide_targets(64, 1000, ["a"])
    for target in targets:
        for interval in target.intervals:
            object.__setattr__(interval, "start", CountedFloat(interval.start))
            object.__setattr__(interval, "end", CountedFloat(interval.end))
    total = 64 * 1000
    _refuse_overlapping(targets)
    assert 0 < comparisons <= 10 * total * math.log2(total)


def test_the_overlap_check_finds_one_late_clash_among_many_targets():
    targets = wide_targets(64, 1000, ["a"])
    clash = wide_targets(1, 1, ["a"])[0]
    object.__setattr__(
        clash, "intervals", [RangeInterval(start=63 * 2000 + 10.5, end=63 * 2000 + 11.5)]
    )
    with pytest.raises(ValueError, match="Two targets cover the same audio"):
        _refuse_overlapping([*targets, clash])


def test_the_limits_of_64_targets_and_1000_intervals_are_accepted():
    targets = wide_targets(64, 1000, ["a"])
    payload = {
        "action": "cut",
        "targets": [t.model_dump(mode="json") for t in targets],
    }
    assert len(validate_payload("EditSelectedRange", payload)["targets"]) == 64


def test_a_cut_all_record_is_restored_through_history_like_a_hand_cut(tmp_path):
    hand = one_speaker_project(tmp_path / "hand")
    cut_targets(hand, [target(hand, ((10, 11),), ("a",))])
    many = one_speaker_project(tmp_path / "many")
    cut_targets(many, [target(many, ((10, 11), (20, 21)), ("a",))])
    states = []
    for project in (hand, many):
        (record,) = project.editorial.edit_log
        _, conflicts = plan_restores(project, [record.id], defaults=load_defaults())
        states.append([c.code for c in conflicts])
    assert states == [["local_restore_requires_history"]] * 2


def _span_target(*intervals):
    from podcast_mcp.models.editorial import RangeInterval

    return SimpleNamespace(
        intervals=[RangeInterval(start=a, end=b) for a, b in intervals], track_ids=["a"]
    )


def test_range_history_params_record_times_for_one_interval_and_a_count_for_many():
    from podcast_mcp.services.document.range_params import range_edit_params

    one = range_edit_params([_span_target((5, 10))], "cut", "x")
    assert (one["timeline_start"], one["timeline_end"]) == (5, 10)
    many = range_edit_params([_span_target((5, 10), (580, 590))], "cut", "x")
    assert many["interval_count"] == 2
    assert "timeline_start" not in many


def test_range_history_excerpt_is_cut_at_a_word_and_never_holds_a_straight_quote():
    from podcast_mcp.services.document.range_params import shorten_excerpt

    assert shorten_excerpt('say "hi"') == "say ”hi”"
    long = shorten_excerpt("the quick brown fox jumps over the lazy dog again and again")
    assert long.endswith("…")
    assert " " + long.removesuffix("…").rsplit(" ", 1)[-1] in " " + long
    assert not long.removesuffix("…").endswith("aga")
    assert len(long) <= 41


def test_range_history_excerpt_failure_never_fails_the_edit(monkeypatch):
    from podcast_mcp.services.document import range_params

    def boom(*_a, **_k):
        raise RuntimeError("no source")

    monkeypatch.setattr(range_params, "speech_words_in", boom)
    monkeypatch.setattr(range_params, "guard_min_overlap_sec", lambda _d: 0.0)
    params = {"action": "cut"}
    range_params.add_range_excerpt(params, SimpleNamespace(), [_span_target((1, 2))], None)
    assert "excerpt" not in params


def test_range_history_excerpt_is_not_read_for_many_intervals(monkeypatch):
    from podcast_mcp.services.document import range_params

    def boom(*_a, **_k):
        raise AssertionError("must not read words")

    monkeypatch.setattr(range_params, "speech_words_in", boom)
    params = {"interval_count": 2}
    range_params.add_range_excerpt(params, SimpleNamespace(), [_span_target((1, 2))], None)
    assert params == {"interval_count": 2}


def test_guest_history_never_carries_what_was_said_in_a_cut():
    from podcast_mcp.services.collaboration.share_sanitize import _guest_history

    shown = _guest_history(
        {
            "head_id": "abc",
            "groups": [{"operation": "edit_selected_range", "params": {"excerpt": "secret"}}],
            "entries": [{"params": {"excerpt": "secret"}}],
        }
    )
    assert "secret" not in repr(shown)


def test_removed_track_history_keeps_the_track_name(minimal_project):
    from podcast_mcp.services.document.episode import EpisodeService

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    ws.project.track_by_id("b").label = "Guest"
    EpisodeService(ws).remove_track("b")
    entry = next(e for e in reversed(ws.project.history.entries) if e.operation == "remove_track")
    assert entry.params["track_label"] == "Guest"


def test_proposed_range_edit_is_marked_and_reads_no_words(minimal_project, monkeypatch):
    from podcast_mcp.services.document import range_params

    ws = ProjectWorkspace.open(minimal_project)
    fixture(ws.project)
    _spoken(ws, ["so", "uncle", "said"])
    monkeypatch.setattr(
        range_params,
        "speech_words_in",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("read words")),
    )
    svc = DocumentSyncService.open(minimal_project)
    svc.submit(
        command(target(svc.ws.project, intervals=((11, 13),), tracks=("b",)), "cut"),
        trusted_context=INTERACTIVE_COMMAND,
        actor=guest_actor(capabilities_for_role("commenter")),
    )
    params = _history_params(svc.ws)
    assert params["propose"] is True
    assert "excerpt" not in params


def ripple_cut(project, targets, action_id="batch", boundary_intent=CutIntent.HUMAN_BOUNDARIES):
    return edit_selected_range(
        project,
        targets,
        "cut",
        mode=EditMode.RIPPLE,
        propose=False,
        reason="host:range",
        action_id=action_id,
        boundary_intent=boundary_intent,
        defaults=load_defaults(),
    )


def lane_ends(project):
    return {t: max(c.timeline_end for c in project.clips if c.track_id == t) for t in ("a", "b")}


def test_a_ripple_cut_closes_every_dialogue_lane_and_shortens_the_session(tmp_path):
    project = one_speaker_project(tmp_path)
    ripple_cut(project, [target(project, ((10, 11),), ("a",))])
    assert spans(project, "a") == [(0, 10, 0), (11, 60, 10)]
    assert spans(project, "b") == [(0, 10, 0), (11, 60, 10)]
    assert lane_ends(project) == {"a": 59, "b": 59}
    assert project.timeline.duration_sec == 59


def test_a_ripple_cut_is_one_undo_that_restores_clips_comments_and_chapters(minimal_project):
    from podcast_mcp.models import ChapterMarker
    from podcast_mcp.services.document import EditService

    ws = ProjectWorkspace.open(minimal_project)
    one_speaker_project_into(ws.project)
    ws.project.editorial.chapters = [ChapterMarker(time=30, title="Later")]
    save_project(ws.project)
    before = deepcopy(ws.project.clips)
    chapters = deepcopy(ws.project.editorial.chapters)
    EditService(ws).edit_selected_range(
        [target(ws.project, ((10, 11),), ("a",))],
        "cut",
        mode=EditMode.RIPPLE,
        propose=False,
        reason="host:range",
        action_id="one",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
    )
    assert ws.project.editorial.chapters[0].time == 29
    assert ws.project.timeline.duration_sec == 59
    HistoryService(ws).undo()
    assert ws.project.clips == before
    assert ws.project.timeline.duration_sec == 60
    assert ws.project.editorial.chapters == chapters


def one_speaker_project_into(project):
    project.tracks = [Track(id="a", label="a"), Track(id="b", label="b")]
    project.clips = [
        Clip(id="host", track_id="a", source_start=0, source_end=60, timeline_start=0),
        Clip(id="guest", track_id="b", source_start=0, source_end=60, timeline_start=0),
    ]
    project.timeline.duration_sec = 60
    return project


def test_a_ripple_record_carries_a_seam_inverse_and_restores_the_span_once(tmp_path):
    from podcast_mcp.edits.edit_log import apply_restores
    from podcast_mcp.models import ReinsertClips

    project = one_speaker_project(tmp_path)
    ripple_cut(project, [target(project, ((10, 11),), ("a",))])
    (record,) = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)
    assert "exact_range" not in record.params
    assert record.params["mode"] == "ripple"
    assert (record.timeline_start, record.timeline_end) == (10, 11)
    assert sorted(record.track_ids) == ["a", "b"]
    plans, conflicts = plan_restores(project, [record.id], defaults=load_defaults())
    assert conflicts == []
    apply_restores(project, plans, defaults=load_defaults())
    assert spans(project, "a") == [(0, 10, 0), (10, 11, 10), (11, 60, 11)]
    assert spans(project, "b") == [(0, 10, 0), (10, 11, 10), (11, 60, 11)]
    assert project.timeline.duration_sec == 60


def impact_total(project):
    from podcast_mcp.edits.decisions import edit_impact_report

    return edit_impact_report(project)["total_removed_sec"]


def test_a_ripple_counts_the_span_once_for_two_intervals_and_two_speakers(tmp_path):
    two = one_speaker_project(tmp_path / "two")
    ripple_cut(two, [target(two, ((10, 11), (20, 21)), ("a",))])
    assert len(two.editorial.edit_log) == 2
    assert impact_total(two) == pytest.approx(2.0)
    both = one_speaker_project(tmp_path / "both")
    ripple_cut(
        both,
        [target(both, ((10, 11),), ("a",)), target(both, ((10, 11),), ("b",))],
    )
    assert len(both.editorial.edit_log) == 1
    (record,) = both.editorial.edit_log
    assert record.decision_ids == ["batch", "batch:1"]
    assert impact_total(both) == pytest.approx(1.0)
    assert both.timeline.duration_sec == 59


def test_a_proposed_ripple_is_pending_and_the_host_approval_ripples(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    one_speaker_project_into(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    before = deepcopy(svc.ws.project.clips)
    cmd = DocumentCommand(
        type="EditSelectedRange",
        payload={
            "action": "cut",
            "mode": "ripple",
            "targets": [target(svc.ws.project, ((10, 11),), ("a",)).model_dump(mode="json")],
        },
        client_id="guest",
        client_seq=None,
        role="viewer",
    )
    svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")), intent="apply")
    [proposal] = svc.ws.project.edit_decisions
    assert (proposal.scope, proposal.exact_range is not None) == ("session", True)
    assert svc.ws.project.clips == before
    svc.submit(
        DocumentCommand(
            type="ApproveEdits",
            payload={"ids": [cmd.command_id]},
            client_id="host",
            client_seq=None,
            role="viewer",
        ),
        trusted_context=INTERACTIVE_COMMAND,
        actor=HOST_PERSON,
        intent="apply",
    )
    assert not svc.ws.project.edit_decisions
    assert spans(svc.ws.project, "a") == [(0, 10, 0), (11, 60, 10)]
    assert spans(svc.ws.project, "b") == [(0, 10, 0), (11, 60, 10)]
    assert impact_total(svc.ws.project) == pytest.approx(1.0)


def test_a_legacy_selected_tracks_pending_cut_still_punches(tmp_path):
    project = one_speaker_project(tmp_path)
    edit_selected_range(
        project,
        [target(project, ((10, 11),), ("a",))],
        "cut",
        propose=True,
        reason="agent:range",
        action_id="old",
        defaults=load_defaults(),
    )
    [pending] = project.edit_decisions
    assert pending.scope == "selected_tracks"
    approve_edits(
        project, ["old"], application_intent=CutIntent.HUMAN_BOUNDARIES, defaults=load_defaults()
    )
    assert spans(project, "a") == [(0, 10, 0), (11, 60, 11)]
    assert spans(project, "b") == [(0, 60, 0)]
    assert project.timeline.duration_sec == 60


def test_a_batch_with_a_punch_and_a_ripple_on_one_lane_applies_without_a_stale_seal(tmp_path):
    project = one_speaker_project(tmp_path)
    punch = target(project, ((10, 11),), ("a",))
    ripple = target(project, ((30, 31),), ("a",))
    edit_selected_range(
        project,
        [ripple],
        "cut",
        mode=EditMode.RIPPLE,
        propose=True,
        reason="agent:range",
        action_id="rip",
        defaults=load_defaults(),
    )
    edit_selected_range(
        project,
        [punch],
        "cut",
        propose=True,
        reason="agent:range",
        action_id="pun",
        defaults=load_defaults(),
    )
    assert approve_edits(
        project,
        ["pun", "rip"],
        application_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=load_defaults(),
    )
    assert spans(project, "a") == [(0, 10, 0), (11, 30, 11), (31, 60, 30)]
    assert spans(project, "b") == [(0, 30, 0), (31, 60, 30)]
    assert project.timeline.duration_sec == 59


def test_a_ripple_whose_audio_changed_is_refused_and_changes_nothing(tmp_path):
    project = one_speaker_project(tmp_path)
    sealed = target(project, ((10, 11),), ("a",))
    project.clips[0].source_start = 1
    project.clips[0].source_end = 61
    before = deepcopy(project.clips)
    with pytest.raises(RangeChangedError):
        ripple_cut(project, [sealed])
    assert project.clips == before
    assert not project.editorial.edit_log


def test_a_timeline_range_cut_keeps_punching_a_hole(tmp_path):
    project = one_speaker_project(tmp_path)
    cut_targets(project, [target(project, ((10, 11),), ("a",))])
    assert spans(project, "a") == [(0, 10, 0), (11, 60, 11)]
    assert spans(project, "b") == [(0, 60, 0)]
    assert project.timeline.duration_sec == 60


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_a_proposed_ripple_cut_from_the_cli_or_mcp_approves_as_a_ripple(minimal_project, surface):
    import json

    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app
    from podcast_mcp.mcp.tools.edits import propose_range_cut_tool

    ws = ProjectWorkspace.open(minimal_project)
    one_speaker_project_into(ws.project)
    save_project(ws.project)
    if surface == "cli":
        result = CliRunner().invoke(
            app,
            [
                *("edit", "propose-range-cut", "--project", str(minimal_project)),
                *("--start", "10", "--end", "11", "--tracks", "a"),
                *("--mode", "ripple", "--command-id", "agent-ripple"),
            ],
        )
        assert result.exit_code == 0, result.output
    else:
        json.loads(
            propose_range_cut_tool(
                str(minimal_project), 10, 11, "agent-ripple", ["a"], mode="ripple"
            )
        )
    sync = DocumentSyncService.open(minimal_project)
    [proposal] = sync.ws.project.edit_decisions
    assert proposal.scope == "session"
    sync.submit(
        DocumentCommand(
            type="ApproveEdits",
            payload={"ids": ["agent-ripple"]},
            client_id="host",
            role="viewer",
            client_seq=None,
        ),
        trusted_context=INTERACTIVE_COMMAND,
        actor=HOST_PERSON,
        intent="apply",
    )
    assert spans(sync.ws.project, "b") == [(0, 10, 0), (11, 60, 10)]


@pytest.mark.parametrize(
    ("action", "scope", "expected"),
    [
        ("cut", "session", "ripple"),
        ("cut", "selected_tracks", "mute"),
        ("mute", "session", "mute"),
        ("cut", "track", "mute"),
    ],
)
def test_an_exact_edit_ripples_only_as_a_session_cut(tmp_path, action, scope, expected):
    from podcast_mcp.edits.cut_policy import edit_time_behavior

    project = one_speaker_project(tmp_path)
    edit_selected_range(
        project,
        [target(project, ((10, 11),), ("a",))],
        action,
        mode=EditMode.RIPPLE,
        propose=True,
        reason="agent:range",
        action_id="x",
        defaults=load_defaults(),
    )
    [edit] = project.edit_decisions
    edit.scope = scope
    assert edit_time_behavior(edit) == expected


def test_a_pending_ripple_is_auditioned_as_a_session_ripple_and_a_punch_as_selected_lanes(
    tmp_path,
):
    from podcast_mcp.edits.audition_cut_edges import pending_cut_target

    project = one_speaker_project(tmp_path)
    for action_id, mode in (("rip", EditMode.RIPPLE), ("pun", EditMode.GAP)):
        edit_selected_range(
            project,
            [target(project, ((10, 11) if mode is EditMode.RIPPLE else (30, 31),), ("a",))],
            "cut",
            mode=mode,
            propose=True,
            reason="agent:range",
            action_id=action_id,
            defaults=load_defaults(),
        )
    ripple, punch = (pending_cut_target(project, e) for e in project.edit_decisions)
    assert (ripple.scope, sorted(ripple.track_ids)) == ("session_ripple", ["a", "b"])
    assert (punch.scope, punch.track_ids) == ("selected_lanes", ["a"])


def propose_cut(project, intervals, lane, action_id, mode=EditMode.RIPPLE):
    edit_selected_range(
        project,
        [target(project, intervals, (lane,))],
        "cut",
        mode=mode,
        propose=True,
        reason="agent:range",
        action_id=action_id,
        defaults=load_defaults(),
    )


def approve_one(project, action_id):
    approve_edits(
        project,
        [action_id],
        application_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=load_defaults(),
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [(((10, 11),), ((30, 31),)), (((30, 31),), ((10, 11),))],
)
@pytest.mark.parametrize("second_lane", ["a", "b"])
def test_a_second_pending_ripple_stays_approvable_after_the_first(
    tmp_path, first, second, second_lane
):
    project = one_speaker_project(tmp_path)
    propose_cut(project, first, "a", "one")
    propose_cut(project, second, second_lane, "two")
    approve_one(project, "one")
    [pending] = project.edit_decisions
    later = second[0][0] > first[0][0]
    expected = second[0][0] - (1 if later else 0)
    assert (pending.start, pending.end) == (expected, expected + 1)
    assert pending.exact_range.intervals == [RangeInterval(start=expected, end=expected + 1)]
    approve_one(project, "two")
    assert not project.edit_decisions
    assert project.timeline.duration_sec == 58
    assert lane_ends(project) == {"a": 58, "b": 58}


def test_a_host_cut_keeps_a_proposal_on_the_other_lane_approvable(tmp_path):
    project = one_speaker_project(tmp_path)
    propose_cut(project, ((30, 31),), "b", "waiting")
    ripple_cut(project, [target(project, ((10, 11),), ("a",))])
    approve_one(project, "waiting")
    assert spans(project, "b") == [(0, 10, 0), (11, 30, 10), (31, 60, 29)]
    assert project.timeline.duration_sec == 58


def test_an_old_gap_proposal_survives_a_ripple_later_on_another_lane(tmp_path):
    project = one_speaker_project(tmp_path)
    propose_cut(project, ((10, 11),), "b", "old", EditMode.GAP)
    ripple_cut(project, [target(project, ((50, 51),), ("a",))])
    [pending] = project.edit_decisions
    assert (pending.scope, pending.start, pending.end) == ("selected_tracks", 10, 11)
    approve_one(project, "old")
    assert spans(project, "b") == [(0, 10, 0), (11, 50, 11), (51, 60, 50)]
    assert spans(project, "a") == [(0, 50, 0), (51, 60, 50)]


def with_music_lane(project):
    project.tracks.append(Track(id="m", label="m", role=TrackRole.MUSIC))
    project.clips.append(
        Clip(id="bed", track_id="m", source_start=0, source_end=60, timeline_start=0)
    )
    return project


def test_a_ripple_leaves_a_pending_cut_on_a_lane_it_does_not_move(tmp_path):
    project = with_music_lane(one_speaker_project(tmp_path))
    propose_cut(project, ((30, 31),), "m", "bed_cut", EditMode.GAP)
    ripple_cut(project, [target(project, ((10, 11),), ("a",))])
    [pending] = project.edit_decisions
    assert (pending.start, pending.end) == (30, 31)
    assert pending.exact_range.intervals == [RangeInterval(start=30, end=31)]
    approve_one(project, "bed_cut")
    assert spans(project, "m") == [(0, 30, 0), (31, 60, 31)]


def test_a_ripple_leaves_a_pending_cut_across_moving_and_fixed_lanes_stale(tmp_path):
    project = with_music_lane(one_speaker_project(tmp_path))
    edit_selected_range(
        project,
        [target(project, ((30, 31),), ("a", "m"))],
        "cut",
        mode=EditMode.GAP,
        propose=True,
        reason="agent:range",
        action_id="mixed",
        defaults=load_defaults(),
    )
    ripple_cut(project, [target(project, ((10, 11),), ("a",))])
    [pending] = project.edit_decisions
    assert (pending.start, pending.end) == (30, 31)
    with pytest.raises(RangeChangedError):
        approve_one(project, "mixed")


def test_a_pending_range_over_a_removed_span_or_changed_audio_stays_stale(tmp_path):
    project = one_speaker_project(tmp_path)
    propose_cut(project, ((10, 11),), "b", "inside")
    propose_cut(project, ((30, 31),), "b", "changed")
    changed = next(e for e in project.edit_decisions if e.id == "changed")
    project.clips = [
        c.model_copy(update={"source_start": c.source_start + 1, "source_end": c.source_end + 1})
        if c.track_id == "b"
        else c
        for c in project.clips
    ]
    ripple_cut(project, [target(project, ((10, 11),), ("a",))])
    with pytest.raises(RangeChangedError):
        approve_one(project, "inside")
    with pytest.raises(RangeChangedError):
        approve_one(project, "changed")
    assert (changed.start, changed.end) == (30, 31)


def test_a_commenters_two_ripple_proposals_both_approve_one_by_one(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    one_speaker_project_into(ws.project)
    save_project(ws.project)
    svc = DocumentSyncService.open(minimal_project)
    ids = []
    for interval, lane in (((10, 11), "a"), ((30, 31), "b")):
        cmd = DocumentCommand(
            type="EditSelectedRange",
            payload={
                "action": "cut",
                "mode": "ripple",
                "targets": [target(svc.ws.project, (interval,), (lane,)).model_dump(mode="json")],
            },
            client_id="guest",
            client_seq=None,
            role="viewer",
        )
        svc.submit(cmd, actor=guest_actor(capabilities_for_role("commenter")), intent="apply")
        ids.append(cmd.command_id)
    for edit_id in ids:
        svc.submit(
            DocumentCommand(
                type="ApproveEdits",
                payload={"ids": [edit_id]},
                client_id="host",
                client_seq=None,
                role="viewer",
            ),
            trusted_context=INTERACTIVE_COMMAND,
            actor=HOST_PERSON,
            intent="apply",
        )
    assert not svc.ws.project.edit_decisions
    assert spans(svc.ws.project, "a") == [(0, 10, 0), (11, 30, 10), (31, 60, 29)]
    assert spans(svc.ws.project, "b") == [(0, 10, 0), (11, 30, 10), (31, 60, 29)]
    assert svc.ws.project.timeline.duration_sec == 58

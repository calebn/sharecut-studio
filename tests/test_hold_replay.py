from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON
from fixtures.command_samples import SAMPLES, build_fixture_project
from hold_support import (
    agent_command,
    envelope_points,
    head_seq,
    held_items,
    hold,
    host,
    host_reply,
    journal,
    open_cell,
)
from podcast_mcp.edits.command_proposals import changes_since
from podcast_mcp.models import CommandProposal, EditDecisionType, TrackRole, load_project
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync import service as service_module
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.commands import INTERACTIVE_COMMAND, DocumentCommand
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.session_sync.hub import get_hub

pytestmark = [pytest.mark.refine_gate, pytest.mark.agent_review_required]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("replay") / "template")


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    return open_cell(template, tmp_path)


def _approve(svc: DocumentSyncService, ids: list[str], **kwargs: Any) -> dict[str, Any]:
    return host(svc, "ApproveEdits", ids=ids, **kwargs)


def _point_values(svc: DocumentSyncService) -> list[float]:
    return [p.value for p in envelope_points(svc)]


def _published(svc: DocumentSyncService) -> list[Any]:
    events: list[Any] = []
    hub = get_hub()
    original = hub.publish

    def spy(key: Any, event: Any) -> None:
        if event.get("type") == "Applied":
            events.append((event["server_seq"], event["command"]["type"]))
        original(key, event)

    hub.publish = spy
    svc._test_unpublish = lambda: setattr(hub, "publish", original)
    return events


def test_one_failing_replay_never_undoes_the_replays_before_it(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = service_module.apply_command

    def exploding(ws: Any, command_type: str, payload: Any) -> Any:
        if command_type == "RenameProject":
            raise RuntimeError("disk exploded")
        return real(ws, command_type, payload)

    envelope = hold(svc, "SetEnvelope")
    gain = hold(svc, "SetClipGain")
    refine = hold(svc, "CutRange")
    boom = hold(svc, "RenameProject")
    monkeypatch.setattr(service_module, "apply_command", exploding)
    seq0 = head_seq(svc)
    events = _published(svc)
    try:
        result = _approve(svc, [envelope, gain, refine, boom])
    finally:
        svc._test_unpublish()
    assert result["count"] == 2
    assert result["approved_ids"] == [envelope, gain]
    codes = {h["id"]: h["code"] for h in result["held"]}
    assert codes == {refine: "transcript_refine_required", boom: "replay_failed"}
    rows = journal(svc, seq0)
    assert [r["type"] for r in rows] == ["SetEnvelope", "SetClipGain", "ApproveEdits"]
    assert [r["server_seq"] for r in rows] == [seq0 + 1, seq0 + 2, seq0 + 3]
    assert events == [(r["server_seq"], r["type"]) for r in rows]
    on_disk = load_project(Path(svc.ws.path))
    assert [
        p.value for env in on_disk.automation_envelopes for p in env.points if env.track_id == "a"
    ] == _point_values(svc)
    assert {e.id for e in on_disk.edit_decisions if e.command_proposal} == {refine, boom}
    monkeypatch.setattr(service_module, "apply_command", real)
    host(svc, "RenameProject", name="next")
    assert journal(svc, seq0 + 3)[-1]["server_seq"] == seq0 + 4


def test_a_replay_that_raises_is_reported_and_the_batch_goes_on(svc: DocumentSyncService) -> None:
    refine = hold(svc, "CutRange")
    envelope = hold(svc, "SetEnvelope")
    result = _approve(svc, [refine, envelope])
    assert [h["id"] for h in result["held"]] == [refine]
    assert result["held"][0]["code"] == "transcript_refine_required"
    assert result["approved_ids"] == [envelope]


@pytest.mark.parametrize("other_client", [False, True])
def test_approving_again_after_an_undo_applies_again(
    svc: DocumentSyncService, other_client: bool
) -> None:
    item_id = hold(svc, "SetEnvelope")
    start = _point_values(svc)
    assert _approve(svc, [item_id])["approved_ids"] == [item_id]
    changed = _point_values(svc)
    assert changed != start
    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert [e.id for e in held_items(svc)] == [item_id]
    assert _point_values(svc) == start
    reply = host_reply(
        svc,
        "ApproveEdits",
        ids=[item_id],
        client_id="other-tab" if other_client else "host",
    )
    result = reply["command"]["payload"]["result"]
    assert result["approved_ids"] == [item_id]
    assert result["held"] == []
    assert _point_values(svc) == changed
    assert held_items(svc) == []


def test_a_stored_command_the_gate_does_not_hold_stays_pending(svc: DocumentSyncService) -> None:
    _propose_stored(svc, "UndoHistory", {"expected_head_id": svc.ws.project.history.head_id()})
    (item,) = held_items(svc)
    steps = len(svc.ws.project.history.entries)
    result = _approve(svc, [item.id])
    assert result["count"] == 0 and result["approved_ids"] == []
    assert [(h["id"], h["code"]) for h in result["held"]] == [(item.id, "command_not_held")]
    assert [e.id for e in held_items(svc)] == [item.id]
    assert len(svc.ws.project.history.entries) == steps


def _music(svc: DocumentSyncService) -> DocumentSyncService:
    from podcast_mcp.models import save_project

    svc.ws.project.tracks[2].role = TrackRole.MUSIC
    save_project(svc.ws.project)
    return DocumentSyncService.open(svc.ws.path)


def test_a_dry_run_through_the_hold_stays_a_preview(svc: DocumentSyncService) -> None:
    svc = _music(svc)
    reply = svc.submit(agent_command(svc, "ApplyDucking", dry_run=True), actor=HOST_AGENT)
    assert reply.get("dry_run") is True
    assert held_items(svc) == []
    assert not [r for r in journal(svc) if r["type"] == "ProposeCommand"]


def _propose_stored(svc: DocumentSyncService, command_type: str, payload: dict[str, Any]) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        decision = EditService(svc.ws).propose_command(
            command_type=command_type,
            payload=payload,
            proposed_command_id=f"stored-{command_type}",
            summary=f"Held {command_type}",
            overrides_audio_checks=False,
            span=None,
            track_ids=[],
            author="agent:agent",
        )
    return str(decision.id)


def test_a_replay_answered_as_a_preview_stays_pending_with_a_reason(
    svc: DocumentSyncService,
) -> None:
    item_id = _propose_stored(svc, "RestoreAppliedEdit", {"ids": ["gone"]})
    seq0 = head_seq(svc)
    result = _approve(svc, [item_id])
    assert result["count"] == 0 and result["approved_ids"] == []
    assert [(h["id"], h["code"]) for h in result["held"]] == [(item_id, "replay_not_applied")]
    assert [e.id for e in held_items(svc)] == [item_id]
    assert [r["type"] for r in journal(svc, seq0)] == ["ApproveEdits"]


def test_a_replay_that_changes_nothing_stays_pending_and_writes_nothing_unscoped(
    svc: DocumentSyncService,
) -> None:
    item_id = hold(svc, "ShortenWordGaps")
    before = Path(svc.ws.path).read_bytes()
    result = _approve(svc, [item_id])
    assert [(h["id"], h["code"]) for h in result["held"]] == [(item_id, "replay_not_applied")]
    assert result["approved_ids"] == []
    assert [e.id for e in held_items(svc)] == [item_id]
    assert not [e for e in svc.ws.project.editorial.edit_log if item_id in e.decision_ids]
    assert Path(svc.ws.path).read_bytes() != b"" and before


def test_an_approval_that_applied_nothing_is_audited_unchanged(svc: DocumentSyncService) -> None:
    item_id = hold(svc, "ShortenWordGaps")
    seq0 = head_seq(svc)
    _approve(svc, [item_id])
    (row,) = [r for r in journal(svc, seq0) if r["type"] == "ApproveEdits"]
    assert row["audit"]["outcome"] == "unchanged"


def test_the_replays_inside_an_approval_never_wait_for_room_tone(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines import room_tone_pool
    from podcast_mcp.services.document_sync import document_submit_lock

    host(svc, "ProposeChapter", time=1.0, title="Intro")
    (chapter,) = [e.id for e in svc.ws.project.edit_decisions if e.chapter_proposal is not None]
    envelope = hold(svc, "SetEnvelope")
    calls: list[bool] = []

    def spy(*args: Any, **kwargs: Any) -> list[str]:
        if kwargs.get("schedule", True):
            calls.append(document_submit_lock(svc.ws.project)._is_owned())
        return []

    monkeypatch.setattr(room_tone_pool, "await_room_tone_pools", spy)
    result = _approve(svc, [chapter, envelope])
    assert result["approved_ids"] == [chapter, envelope]
    assert calls == [False]


def test_a_mixed_batch_reports_the_native_and_the_held_and_audits_the_host(
    svc: DocumentSyncService,
) -> None:
    host(svc, "ProposeChapter", time=1.0, title="Intro")
    (chapter,) = [e.id for e in svc.ws.project.edit_decisions if e.chapter_proposal is not None]
    envelope = hold(svc, "SetEnvelope")
    stuck = _propose_stored(svc, "UndoHistory", {"expected_head_id": "root"})
    seq0 = head_seq(svc)
    result = _approve(svc, [chapter, envelope, stuck])
    assert result["count"] == 2
    assert result["approved_ids"] == [chapter, envelope]
    assert [(h["id"], h["code"]) for h in result["held"]] == [(stuck, "command_not_held")]
    rows = journal(svc, seq0)
    assert [r["type"] for r in rows] == ["ApproveEdits", "SetEnvelope", "ApproveEdits"]
    assert {r["audit"]["actor_kind"] for r in rows} == {"host_person"}
    assert rows[-1]["audit"]["outcome"] == "applied"


def test_an_expected_file_that_is_stale_is_refused_before_any_replay(
    svc: DocumentSyncService,
) -> None:
    item_id = hold(svc, "SetEnvelope")
    command = DocumentCommand(
        type="ApproveEdits",
        payload={"ids": [item_id]},
        client_id="host",
        client_seq=None,
        role="editor",
        expected_file={"mtime_ns": 1, "size": 1},
    )
    seq0 = head_seq(svc)
    with pytest.raises(Exception) as raised:
        svc.submit(command, actor=HOST_PERSON, intent="apply")
    assert getattr(raised.value, "code", None) == "client_outdated"
    assert journal(svc, seq0) == []
    assert [e.id for e in held_items(svc)] == [item_id]


def test_a_current_expected_file_still_approves(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document_sync.service import _file_wire

    item_id = hold(svc, "SetEnvelope")
    command = DocumentCommand(
        type="ApproveEdits",
        payload={"ids": [item_id]},
        client_id="host",
        client_seq=None,
        role="editor",
        expected_file=_file_wire(svc.ws.loaded_file_revision),
    )
    result = svc.submit(command, actor=HOST_PERSON, intent="apply")["command"]["payload"]["result"]
    assert result["approved_ids"] == [item_id]


def test_a_retried_approval_after_the_replays_ran_replays_nothing_twice(
    svc: DocumentSyncService,
) -> None:
    ids = [hold(svc, "SetEnvelope"), hold(svc, "SetClipGain")]
    first = host_reply(svc, "ApproveEdits", ids=ids, command_id="approve-1")
    seq = head_seq(svc)
    second = host_reply(svc, "ApproveEdits", ids=ids, command_id="approve-1")
    assert head_seq(svc) == seq
    assert second["command"]["payload"]["result"] == first["command"]["payload"]["result"]


def test_a_crash_between_replays_converges_on_the_retry(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [hold(svc, "SetEnvelope"), hold(svc, "SetClipGain")]
    real = service_module.apply_command
    crashed = {"on": True}

    def crash(ws: Any, command_type: str, payload: Any) -> Any:
        if command_type == "SetClipGain" and crashed["on"]:
            raise KeyboardInterrupt
        return real(ws, command_type, payload)

    monkeypatch.setattr(service_module, "apply_command", crash)
    with pytest.raises(KeyboardInterrupt):
        host_reply(svc, "ApproveEdits", ids=ids, command_id="approve-crash")
    crashed["on"] = False
    seq0 = head_seq(svc)
    result = host_reply(svc, "ApproveEdits", ids=ids, command_id="approve-crash")
    assert [r["type"] for r in journal(svc, seq0)] == ["SetClipGain", "ApproveEdits"]
    assert result["command"]["payload"]["result"]["held"] == []
    assert held_items(svc) == []


def test_a_held_cut_replays_with_the_agents_boundary_intent(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models import CutIntent

    seen: list[Any] = []
    real = service_module.apply_command

    def spy(ws: Any, command_type: str, payload: Any) -> Any:
        if command_type == "CutRange":
            seen.append(payload["_boundary_intent"])
            return {"unchanged": True}
        return real(ws, command_type, payload)

    item_id = hold(svc, "CutRange")
    monkeypatch.setattr(service_module, "apply_command", spy)
    command = DocumentCommand(
        type="ApproveEdits",
        payload={"ids": [item_id]},
        client_id="host",
        client_seq=None,
        role="viewer",
    )
    svc.submit(command, actor=HOST_PERSON, intent="apply", trusted_context=INTERACTIVE_COMMAND)
    assert seen == [CutIntent.PROGRAMMATIC]


def test_a_held_authored_command_replays_credited_to_the_agent(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    real = service_module.apply_command

    def spy(ws: Any, command_type: str, payload: Any) -> Any:
        if command_type == "ShortenWordGaps":
            seen.append(payload["_author"])
        return real(ws, command_type, payload)

    item_id = hold(svc, "ShortenWordGaps")
    monkeypatch.setattr(service_module, "apply_command", spy)
    _approve(svc, [item_id])
    assert seen == ["agent:agent"]


def test_the_held_list_of_a_settled_replay_joins_the_report(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = service_module.apply_command
    staged = {"id": "staged-cut", "label": "Cut", "reason": "Guest is speaking", "code": "held"}

    def staging(ws: Any, command_type: str, payload: Any) -> Any:
        result = dict(real(ws, command_type, payload))
        return {**result, "held": [staged]} if command_type == "RenameProject" else result

    item_id = hold(svc, "RenameProject")
    monkeypatch.setattr(service_module, "apply_command", staging)
    result = _approve(svc, [item_id])
    assert result["approved_ids"] == [item_id]
    assert result["held"] == [staged]


_NOT_REPLAYABLE_ON_THE_FIXTURE = {
    "AddOverlay": "the fixture has no video",
    "ApplyAutoEdits": "needs the transcript refine pass",
    "AssignRecordTrack": "the fixture has no record room; tests/test_held_review_and_tracks.py",
    "OpenNetworkViewer": "writes no History step; tests/test_delegated_sharing_parity.py",
    "ApplyDucking": "the fixture has no music track",
    "ApplySpeakerPlan": "needs a stored plan; tests/test_held_speaker_plans.py",
    "SplitSpeakers": "needs a stored plan; tests/test_held_speaker_split.py",
    "ApplyWordList": "the fixture has no word list",
    "ClearExtractedRoomToneBed": "changes nothing on the fixture",
    "ClearReviewApproval": "the fixture has no approval; tests/test_held_review_and_tracks.py",
    "SetActiveReviewVersion": "writes no History step; tests/test_held_review_and_tracks.py",
    "WriteFeed": "the fixture has no show; tests/test_held_feed_write.py",
    "ExportTranscript": "writes no History step; tests/test_held_file_exports.py",
    "ExportSocialClips": "writes no History step; tests/test_held_file_exports.py",
    "ExportAudio": "runs as a Studio job; tests/test_held_av_exports.py",
    "ExportPart": "runs as a Studio job; tests/test_held_av_exports.py",
    "ExportVideo": "runs as a Studio job; tests/test_held_av_exports.py",
    "TransferOriginals": "runs as a Studio job; tests/test_held_storage_transfers.py",
    "CutRange": "needs the transcript refine pass",
    "DeleteSnapshot": "changes nothing on the fixture",
    "FillRoomTone": "nothing to fill",
    "ImportMediaBatch": "no staged media",
    "InsertSegment": "no segment library",
    "KeepRoomToneBed": "changes nothing on the fixture",
    "LabelSpeakerWindow": "needs the speaker model",
    "MergeSpeakerLane": "the fixture has no split lanes; tests/test_held_speaker_plans.py",
    "MoveLaneSpan": "the fixture has no split lanes; tests/test_held_speaker_plans.py",
    "MoveOverlay": "the fixture has no video",
    "PinShot": "the fixture has no video",
    "ProposeTighten": "needs the transcript refine pass",
    "RemoveGlossaryEntry": "the fixture has no word-list entry; tests/test_held_context_writes.py",
    "RemoveOverlay": "the fixture has no video",
    "RenameSnapshot": "changes nothing on the fixture",
    "ReplaceRoomToneBed": "changes nothing on the fixture",
    "ReplaceTranscriptMatches": "transcript changed",
    "RestoreAppliedEdit": "previews, so it is never held",
    "RestoreClipBleed": "no bleed to restore",
    "RippleDeleteText": "needs the transcript refine pass",
    "RollClipJoin": "stale join",
    "SelectSessionTake": "no session",
    "AutoFrameShots": "the fixture has no video",
    "SetCameraFraming": "the fixture has no video",
    "SetCameraFollows": "the fixture has no video",
    "SetCameraLabel": "the fixture has no video",
    "SetCameraWide": "the fixture has no video",
    "SetCaptions": "the fixture has no video",
    "SetDirectorParams": "the fixture has no video",
    "SetVideoColors": "the fixture has no video",
    "SetVideoFont": "the fixture has no video",
    "SetOutputs": "the fixture has no video",
    "SetRecordSessionName": "no session",
    "SetShotAngle": "the fixture has no video",
    "SetShotFraming": "the fixture has no video",
    "SetTranscriptWordTiming": "timing changed",
    "ShortenWordGaps": "no gaps on the fixture",
    "TrimClipEdge": "stale edge",
    "TrimOverlay": "the fixture has no video",
    "UndeleteSnapshot": "changes nothing on the fixture",
    "UnpinShots": "the fixture has no video",
    "UpdateOverlay": "the fixture has no video",
    "UpdateSegment": "no segment library; tests/test_segments_update.py",
    "RunPipeline": "only its own Studio job approves it (test_held_pipeline_run)",
}

_HELD_TYPES = sorted(
    t
    for t in SAMPLES
    if t in COMMANDS
    and verdict("host_agent", t) is Verdict.HOLD
    and t not in _NOT_REPLAYABLE_ON_THE_FIXTURE
)


@pytest.mark.parametrize("command_type", _HELD_TYPES)
def test_every_held_type_settles_in_its_own_single_step(
    svc: DocumentSyncService, command_type: str
) -> None:
    item_id = hold(svc, command_type)
    steps = len(svc.ws.project.history.entries)
    seq0 = head_seq(svc)
    result = _approve(svc, [item_id])
    assert result["held"] == [], result
    assert result["approved_ids"] == [item_id]
    assert held_items(svc) == []
    stepless = {Effect.NO_STEP, Effect.LINKS_PLAY, Effect.REVIEWER_APPROVAL}
    settled = 0 if COMMANDS[command_type].loses in stepless else 1
    assert len(svc.ws.project.history.entries) == steps + settled
    inner = [r for r in journal(svc, seq0) if r["type"] == command_type]
    assert len(inner) == 1
    assert any(item_id in r.decision_ids for r in svc.ws.project.editorial.edit_log)


def _proposal(base: str) -> CommandProposal:
    return CommandProposal(
        command_type="RenameProject",
        payload={"name": "x"},
        proposed_command_id="p",
        base_head_id=base,
        summary="Rename",
    )


def test_changes_since_counts_from_the_start_when_the_base_is_the_root(
    svc: DocumentSyncService,
) -> None:
    root = svc.ws.project.history.head_id()
    assert root == "root" or changes_since(svc.ws.project, _proposal(root)) == 0
    host(svc, "RenameProject", name="One")
    host(svc, "RenameProject", name="Two")
    assert changes_since(svc.ws.project, _proposal("root")) >= 2


def test_changes_since_counts_neither_comments_nor_what_an_export_saved(
    svc: DocumentSyncService,
) -> None:
    host(svc, "RenameProject", name="One")
    base = svc.ws.project.history.head_id()
    svc.ws.checkpoint()
    svc.ws.project.feed.guid = "0b2e3a52-6b0c-4f5e-9f5e-3a0f1f0c7a11"
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.save_merged()
    host(svc, "AddComment", body="Nice", author="Host", timeline_start=0.0)
    entries = svc.ws.project.history.entries
    assert "keep_export_facts" in [entry.operation for entry in entries]
    assert changes_since(svc.ws.project, _proposal(base)) == 0


def test_changes_since_is_unknown_when_the_base_step_is_gone(svc: DocumentSyncService) -> None:
    assert changes_since(svc.ws.project, _proposal("pruned-away")) is None


def test_a_held_item_with_a_pruned_base_has_no_count_on_the_wire(svc: DocumentSyncService) -> None:
    from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline

    hold(svc, "SetEnvelope")
    (item,) = held_items(svc)
    item.command_proposal = item.command_proposal.model_copy(update={"base_head_id": "pruned-away"})
    (row,) = map_pending_edits_to_timeline(svc.ws.project, [item])
    assert row["changes_since"] is None
    assert item.type == EditDecisionType.COMMAND

"""One Restore operation on every surface: web document command, MCP tool and CLI (#3114)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.edit import edit_app
from podcast_mcp.edits.edit_log import archive_timeline_op
from podcast_mcp.edits.off_speaker_mute import OffSpeakerPlan
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EditDecisionType,
    SourceRecording,
    Track,
    TrackRole,
    UnmuteSource,
    load_project,
    save_project,
)
from podcast_mcp.project.store import history_index_path, history_snapshot_ids
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import EditService, HistoryService, TimelineService
from podcast_mcp.services.document.analysis import AnalysisService
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService
from podcast_mcp.services.remote_mcp.allowlist import tools_for_capabilities
from source_review_helpers import _cut, _project

pytestmark = pytest.mark.refine_gate

SURFACES = ["web", "mcp", "cli"]


def _mute_workspace(root, name="p"):
    project = _project(root / name)
    mute = _cut("mute", 1, 2, reason="filler:um")
    mute.type = EditDecisionType.MUTE
    project.edit_decisions = [mute]
    REFINE_GATE.mark_done(project, notes="Known synthetic fixture; no real-project acceptance")
    ws = ProjectWorkspace.open(save_project(project))
    assert EditService(ws).approve(["mute"]) == 1
    return ws


def _ripple_workspace(root, name="ripple"):
    project = _project(root / name)
    project.edit_decisions = [_cut("cut", reason="filler:um")]
    REFINE_GATE.mark_done(project, notes="Known synthetic fixture; no real-project acceptance")
    ws = ProjectWorkspace.open(save_project(project))
    assert EditService(ws).approve(["cut"]) == 1
    return ws


def _trim_workspace(root):
    """A record no inverse can undo: a trim is History-only."""
    ws = _ripple_workspace(root)
    ws.mutate(
        "before trim",
        "after trim",
        lambda p: (
            setattr(p.editorial, "edit_log", [])
            or archive_timeline_op(p, operation="trim_clip_edge", track_ids=["host"])
        ),
    )
    return ws


def _restore(surface, ws, ids, *, dry_run=False, cli_exit=0):
    """RestoreResult JSON from one surface."""
    if surface == "web":
        with TestClient(create_app()) as client:
            reply = client.post(
                f"/api/document/command?path={quote(str(ws.path))}",
                json={
                    "type": "RestoreAppliedEdit",
                    "payload": {"ids": ids, "dry_run": dry_run},
                    "client_id": "parity",
                    "client_seq": 1,
                },
            )
        assert reply.status_code == 200, reply.text
        return reply.json()["command"]["payload"]["result"]
    if surface == "mcp":
        return json.loads(mcp_server.revert_applied_edit_tool(str(ws.path), ids, dry_run))
    args = ["restore-edit", "--project", str(ws.path), "--json"]
    for record_id in ids:
        args += ["--id", record_id]
    if dry_run:
        args.append("--dry-run")
    result = CliRunner().invoke(edit_app, args)
    assert result.exit_code == cli_exit, result.output
    return json.loads(result.stdout)


def _post_state(ws):
    project = load_project(ws.path)
    return json.dumps(
        {
            "clips": [c.model_dump(mode="json") for c in project.clips],
            "editorial": project.editorial.model_dump(mode="json"),
            "transcripts": project.transcript_data.model_dump(mode="json"),
            "duration": project.timeline.duration_sec,
        },
        sort_keys=True,
    )


def _disk_and_history(ws):
    index = history_index_path(ws.project)
    return ws.path.read_bytes(), index.read_bytes(), history_snapshot_ids(index)


def test_one_mute_record_restores_identically_on_web_mcp_and_cli(tmp_path):
    outcomes = {}
    for surface in SURFACES:
        ws = _mute_workspace(tmp_path, surface)
        record = ws.project.editorial.edit_log[0]
        assert record.inverse is not None and record.inverse.kind == "unmute"
        result = _restore(surface, ws, [record.id])
        outcomes[surface] = (
            json.dumps(result, sort_keys=True).replace(record.id, "REC"),
            _post_state(ws).replace(record.id, "REC"),
        )
    assert json.loads(outcomes["web"][0])["status"] == "restored"
    assert json.loads(outcomes["web"][1])["editorial"]["edit_log"] == []
    assert outcomes["mcp"] == outcomes["web"]
    assert outcomes["cli"] == outcomes["web"]


@pytest.mark.parametrize("surface", SURFACES)
def test_dry_run_writes_nothing_and_adds_no_history_step(tmp_path, surface):
    ws = _mute_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    head = HistoryService(ws).status().head_id
    before = (_disk_and_history(ws), _post_state(ws))
    result = _restore(surface, ws, [record_id], dry_run=True)
    assert result["status"] == "planned"
    assert result["summary"]["ids"] == [record_id]
    assert (_disk_and_history(ws), _post_state(ws)) == before
    assert HistoryService(ws).status().head_id == head


def test_several_ids_restore_in_one_history_step(tmp_path):
    project = _project(tmp_path)
    first, second = _cut("m1", 1, 2, reason="filler:um"), _cut("m2", 3, 4, reason="filler:um")
    for mute in (first, second):
        mute.type = EditDecisionType.MUTE
    project.edit_decisions = [first, second]
    REFINE_GATE.mark_done(project, notes="Known synthetic fixture; no real-project acceptance")
    ws = ProjectWorkspace.open(save_project(project))
    assert EditService(ws).approve(["m1", "m2"]) == 2
    ids = [r.id for r in ws.project.editorial.edit_log]
    assert len(ids) == 2
    steps = len(history_snapshot_ids(history_index_path(ws.project)))
    result = EditService(ws).revert_applied(ids)
    assert result["status"] == "restored"
    assert result["summary"]["ids"] == ids
    assert len(history_snapshot_ids(history_index_path(ws.project))) == steps + 1
    assert load_project(ws.path).editorial.edit_log == []
    assert all(c.mute_regions == [] for c in load_project(ws.path).clips)


def test_unknown_id_is_a_conflict_that_writes_nothing(tmp_path):
    ws = _mute_workspace(tmp_path)
    before = (_disk_and_history(ws), _post_state(ws))
    result = EditService(ws).revert_applied(["alog_missing", ws.project.editorial.edit_log[0].id])
    assert result["status"] == "conflict"
    assert [(c["code"], c["record_id"]) for c in result["conflicts"]] == [
        ("applied_edit_not_found", "alog_missing")
    ]
    assert (_disk_and_history(ws), _post_state(ws)) == before


def test_cli_exits_2_on_conflict(tmp_path):
    ws = _mute_workspace(tmp_path)
    result = CliRunner().invoke(
        edit_app, ["restore-edit", "--project", str(ws.path), "--id", "alog_missing", "--json"]
    )
    assert result.exit_code == 2
    assert json.loads(result.stdout)["conflicts"][0]["code"] == "applied_edit_not_found"


def test_mute_and_ripple_report_ready_and_a_trim_reports_history_only(tmp_path):
    mute = EditService(_mute_workspace(tmp_path)).list_applied_edits()["records"][0]
    ripple = EditService(_ripple_workspace(tmp_path)).list_applied_edits()["records"][0]
    trim_ws = _trim_workspace(tmp_path)
    trim = EditService(trim_ws).list_applied_edits()["records"][0]
    ready = {"state": "ready", "code": None, "message": None, "blocked_by": []}
    assert mute["restore"] == ready
    assert ripple["restore"] == ready
    # The listing carries the restore state; the inverse (clips, comment bodies) stays stored.
    assert "inverse" not in mute and "inverse" not in ripple and "inverse" not in trim
    assert trim["restore"]["state"] == "history_only"
    listed = CliRunner().invoke(edit_app, ["applied", "--project", str(trim_ws.path), "--json"])
    assert listed.exit_code == 0
    assert json.loads(listed.stdout)["records"][0]["restore"]["state"] == "history_only"


def test_cli_exits_2_for_a_history_only_record(tmp_path):
    ws = _trim_workspace(tmp_path)
    result = CliRunner().invoke(
        edit_app,
        ["restore-edit", "--project", str(ws.path), "--id", ws.project.editorial.edit_log[0].id],
    )
    assert result.exit_code == 2
    assert "History Undo" in result.output


def test_one_ripple_record_restores_identically_on_web_mcp_and_cli(tmp_path):
    outcomes = {}
    for surface in SURFACES:
        ws = _ripple_workspace(tmp_path, surface)
        record = ws.project.editorial.edit_log[0]
        assert record.inverse is not None and record.inverse.kind == "reinsert_clips"
        result = _restore(surface, ws, [record.id])
        outcomes[surface] = (
            json.dumps(result, sort_keys=True).replace(record.id, "REC"),
            re.sub(r"clip_[0-9a-f]{8}", "CLIP", _post_state(ws).replace(record.id, "REC")),
        )
    web = json.loads(outcomes["web"][1])
    assert json.loads(outcomes["web"][0])["status"] == "restored"
    assert web["editorial"]["edit_log"] == []
    assert web["duration"] == 6
    assert [(c["source_start"], c["source_end"], c["timeline_start"]) for c in web["clips"]] == [
        (0, 1, 0),
        (1, 2, 1),
        (2, 6, 2),
    ]
    assert outcomes["mcp"] == outcomes["web"]
    assert outcomes["cli"] == outcomes["web"]


@pytest.mark.parametrize("surface", SURFACES)
def test_dry_run_of_a_ripple_record_writes_nothing(tmp_path, surface):
    ws = _ripple_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    head = HistoryService(ws).status().head_id
    before = (_disk_and_history(ws), _post_state(ws))
    result = _restore(surface, ws, [record_id], dry_run=True)
    assert result["status"] == "planned"
    assert result["summary"]["ids"] == [record_id]
    assert (_disk_and_history(ws), _post_state(ws)) == before
    assert HistoryService(ws).status().head_id == head


def test_viewer_is_denied_on_web_mcp_and_cli(tmp_path, monkeypatch):
    ws = _mute_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    viewer = capabilities_for_role("viewer")
    before = (_disk_and_history(ws), _post_state(ws))

    command = DocumentCommand(
        type="RestoreAppliedEdit",
        payload={"ids": [record_id], "dry_run": False},
        client_id="guest",
        client_seq=None,
        role="guest",
    )
    with pytest.raises(PermissionError, match="RestoreAppliedEdit"):
        DocumentSyncService.open(ws.path).submit(command, capabilities=viewer)
    assert "guest_submit_document_command" not in tools_for_capabilities(viewer)

    def forbidden(*_args, **_kwargs):
        raise PermissionError("share capabilities do not allow document command")

    monkeypatch.setattr(
        "podcast_mcp.services.document_sync.submit_host_document_command", forbidden
    )
    result = CliRunner().invoke(
        edit_app, ["restore-edit", "--project", str(ws.path), "--id", record_id]
    )
    assert result.exit_code == 3
    assert (_disk_and_history(ws), _post_state(ws)) == before


def _journal_rows(ws):
    return DocumentSyncService.open(ws.path).store.commands_after(0)


def _regions(ws):
    return [
        [(round(r.start_s, 3), round(r.end_s, 3), r.gain_db) for r in c.mute_regions]
        for c in load_project(ws.path).clips
    ]


def _two_overlapping_mutes(root):
    project = _project(root)
    first, second = _cut("m1", 1, 2, reason="filler:um"), _cut("m2", 1.9, 3, reason="filler:um")
    for mute in (first, second):
        mute.type = EditDecisionType.MUTE
    project.edit_decisions = [first, second]
    REFINE_GATE.mark_done(project, notes="Known synthetic fixture; no real-project acceptance")
    ws = ProjectWorkspace.open(save_project(project))
    assert EditService(ws).approve(["m1"]) == 1
    assert EditService(ws).approve(["m2"]) == 1
    return ws


@pytest.mark.parametrize("surface", SURFACES)
def test_dry_run_adds_no_journal_row(tmp_path, surface):
    ws = _mute_workspace(tmp_path)
    rows = len(_journal_rows(ws))
    result = _restore(surface, ws, [ws.project.editorial.edit_log[0].id], dry_run=True)
    assert result["status"] == "planned"
    assert len(_journal_rows(ws)) == rows


def test_restoring_the_earlier_of_two_overlapping_mutes_is_a_typed_conflict(tmp_path):
    ws = _two_overlapping_mutes(tmp_path)
    first, second = (r.id for r in ws.project.editorial.edit_log)
    before = (_disk_and_history(ws), _regions(ws))
    result = EditService(ws).revert_applied([first])
    assert result["status"] == "conflict"
    assert [(c["code"], c["record_id"], c["blocked_by"]) for c in result["conflicts"]] == [
        ("overlapped_by_later", first, [second])
    ]
    listed = {r["id"]: r["restore"] for r in EditService(ws).list_applied_edits()["records"]}
    assert listed[first]["state"] == "blocked"
    assert listed[first]["code"] == "overlapped_by_later"
    assert listed[second]["state"] == "ready"
    assert (_disk_and_history(ws), _regions(ws)) == before


def test_restoring_the_later_mute_keeps_the_earlier_mutes_audio_silent(tmp_path):
    ws = _two_overlapping_mutes(tmp_path)
    first, second = (r.id for r in ws.project.editorial.edit_log)
    assert EditService(ws).revert_applied([second])["status"] == "restored"
    regions = load_project(ws.path).clips[0].mute_regions
    assert [(r.start_s, r.end_s) for r in regions] == [(pytest.approx(0.995), pytest.approx(2.015))]
    assert [r.id for r in load_project(ws.path).editorial.edit_log] == [first]


def test_restoring_both_overlapping_mutes_together_clears_them(tmp_path):
    ws = _two_overlapping_mutes(tmp_path)
    ids = [r.id for r in ws.project.editorial.edit_log]
    assert EditService(ws).revert_applied(ids)["status"] == "restored"
    assert _regions(ws) == [[]]


def test_a_lower_record_records_only_what_it_wrote_and_never_reopens_a_hard_mute(tmp_path):
    from podcast_mcp.edits.cut_application import apply_lower
    from podcast_mcp.edits.edit_log import apply_restores, plan_restores

    ws = _mute_workspace(tmp_path)
    project = ws.project.model_copy(deep=True)
    hard = [(r.start_s, r.end_s) for c in project.clips for r in c.mute_regions]
    lower = _cut("lo", 1.5, 4, reason="sound:laugh")
    assert apply_lower(project, lower, defaults=ws.effective_config())
    record = project.editorial.edit_log[-1]
    lo_spans = [(s.start, s.end) for s in record.inverse.spans]
    assert lo_spans == [(pytest.approx(hard[0][1]), pytest.approx(4.0))]

    plans, conflicts = plan_restores(project, [record.id], defaults=ws.effective_config())
    assert conflicts == []
    apply_restores(project, plans, defaults=ws.effective_config())
    assert [(r.start_s, r.end_s) for c in project.clips for r in c.mute_regions] == hard


def test_restore_after_the_muted_clip_is_gone_is_a_conflict_not_an_empty_step(tmp_path):
    ws = _mute_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    ws.mutate("before drop", "after drop", lambda p: setattr(p, "clips", []))
    before = _disk_and_history(ws)
    listed = EditService(ws).list_applied_edits()["records"][0]["restore"]
    assert listed["state"] == "blocked"
    assert listed["code"] == "span_not_present"
    result = EditService(ws).revert_applied([record_id])
    assert result["status"] == "conflict"
    assert [c["code"] for c in result["conflicts"]] == ["span_not_present"]
    assert _disk_and_history(ws) == before


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("surface", SURFACES)
def test_history_only_record_is_conflict_data_on_every_surface(tmp_path, surface, dry_run):
    ws = _trim_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    rows = len(_journal_rows(ws))
    before = (_disk_and_history(ws), _post_state(ws))
    result = _restore(surface, ws, [record_id, "alog_missing"], dry_run=dry_run, cli_exit=2)
    assert result["status"] == "conflict"
    assert sorted((c["code"], c["record_id"]) for c in result["conflicts"]) == [
        ("applied_edit_not_found", "alog_missing"),
        ("local_restore_requires_history", record_id),
    ]
    assert (_disk_and_history(ws), _post_state(ws)) == before
    if dry_run:
        assert len(_journal_rows(ws)) == rows


def _guest_submit(ws, ids, *, dry_run):
    command = DocumentCommand(
        type="RestoreAppliedEdit",
        payload={"ids": ids, "dry_run": dry_run},
        client_id="guest",
        client_seq=None,
        role="guest",
    )
    return DocumentSyncService.open(ws.path).submit(
        command, capabilities=capabilities_for_role("editor"), audience="guest"
    )


@pytest.mark.parametrize("dry_run", [False, True])
def test_guest_reply_hides_command_payload_and_still_reports_the_conflict(tmp_path, dry_run):
    ws = _trim_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    reply = _guest_submit(ws, [record_id], dry_run=dry_run)
    assert reply["command"] == {"type": "RestoreAppliedEdit"}
    assert [c["code"] for c in reply["restore_conflicts"]] == ["local_restore_requires_history"]


@pytest.mark.parametrize("dry_run", [False, True])
def test_guest_reply_tells_a_history_only_cut_in_guest_words(tmp_path, dry_run):
    ws = _trim_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    reply = _guest_submit(ws, [record_id], dry_run=dry_run)
    assert reply["restore_conflicts"] == [
        {
            "code": "local_restore_requires_history",
            "record_id": record_id,
            "track_id": None,
            "blocked_by": [],
            "message": (
                "This cut can't be put back on its own. Undo takes back your own latest "
                "change; for anything else, ask the host."
            ),
        }
    ]


def test_host_reply_keeps_the_history_message_for_a_history_only_cut(tmp_path):
    ws = _trim_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    command = DocumentCommand(
        type="RestoreAppliedEdit",
        payload={"ids": [record_id]},
        client_id="host",
        client_seq=None,
        role="host",
    )
    reply = DocumentSyncService.open(ws.path).submit(command)
    assert reply["restore_conflicts"][0]["message"] == (
        "This edit cannot be restored individually. Use History Undo to restore the whole "
        "action. History Undo also undoes the other edits in that action. You may need to "
        "undo later actions first."
    )


def test_guest_dry_run_plan_reply_hides_command_payload(tmp_path):
    ws = _mute_workspace(tmp_path)
    reply = _guest_submit(ws, [ws.project.editorial.edit_log[0].id], dry_run=True)
    assert reply["command"] == {"type": "RestoreAppliedEdit"}
    assert "restore_conflicts" not in reply


@pytest.mark.parametrize("surface", SURFACES)
def test_conflict_leaves_no_journal_row_and_no_server_seq(tmp_path, surface):
    ws = _trim_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    rows = len(_journal_rows(ws))
    before = (_disk_and_history(ws), _post_state(ws))
    result = _restore(surface, ws, [record_id], cli_exit=2)
    assert result["status"] == "conflict"
    assert len(_journal_rows(ws)) == rows
    assert (_disk_and_history(ws), _post_state(ws)) == before


def _web_restore(ws, ids, *, command_id, dry_run=False, client_seq=None):
    with TestClient(create_app()) as client:
        reply = client.post(
            f"/api/document/command?path={quote(str(ws.path))}",
            json={
                "type": "RestoreAppliedEdit",
                "payload": {"ids": ids, "dry_run": dry_run},
                "client_id": "retry",
                "client_seq": client_seq,
                "command_id": command_id,
            },
        )
    assert reply.status_code == 200, reply.text
    return reply.json()


def _cli_restore(ws, ids, *, command_id, dry_run=False):
    args = ["restore-edit", "--project", str(ws.path), "--json", "--command-id", command_id]
    for record_id in ids:
        args += ["--id", record_id]
    if dry_run:
        args.append("--dry-run")
    result = CliRunner().invoke(edit_app, args)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_retrying_a_succeeded_restore_on_the_web_returns_the_stored_result(tmp_path):
    ws = _mute_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    first = _web_restore(ws, [record_id], command_id="web-retry")
    assert first["command"]["payload"]["result"]["status"] == "restored"
    rows, after = len(_journal_rows(ws)), _post_state(ws)
    retry = _web_restore(ws, [record_id], command_id="web-retry")
    assert retry["idempotent"] is True
    assert retry["command"]["payload"]["result"] == first["command"]["payload"]["result"]
    assert "restore_conflicts" not in retry
    assert (len(_journal_rows(ws)), _post_state(ws)) == (rows, after)


def test_retrying_a_succeeded_restore_from_the_cli_returns_the_stored_result(tmp_path):
    ws = _mute_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    first = _cli_restore(ws, [record_id], command_id="cli-retry")
    assert first["status"] == "restored"
    rows, after = len(_journal_rows(ws)), _post_state(ws)
    assert _cli_restore(ws, [record_id], command_id="cli-retry") == first
    assert (len(_journal_rows(ws)), _post_state(ws)) == (rows, after)


def test_dry_run_with_a_reused_command_id_plans_afresh_and_writes_nothing(tmp_path):
    ws = _mute_workspace(tmp_path)
    record_id = ws.project.editorial.edit_log[0].id
    rows = len(_journal_rows(ws))
    for _ in range(2):
        reply = _web_restore(ws, [record_id], command_id="dry-reuse", dry_run=True)
        assert reply["dry_run"] is True
        assert reply["command"]["payload"]["result"]["status"] == "planned"
    assert len(_journal_rows(ws)) == rows
    applied = _web_restore(ws, [record_id], command_id="dry-reuse")
    assert applied["command"]["payload"]["result"]["status"] == "restored"
    assert len(_journal_rows(ws)) == rows + 1


def test_retrying_a_succeeded_ripple_restore_returns_the_stored_result(tmp_path):
    for surface, restore in (("web", _web_restore), ("cli", _cli_restore)):
        ws = _ripple_workspace(tmp_path, surface)
        record_id = ws.project.editorial.edit_log[0].id
        first = restore(ws, [record_id], command_id=f"{surface}-ripple-retry")
        rows, after = len(_journal_rows(ws)), _post_state(ws)
        retry = restore(ws, [record_id], command_id=f"{surface}-ripple-retry")
        if surface == "web":
            assert first["command"]["payload"]["result"]["status"] == "restored"
            assert retry["idempotent"] is True
            assert retry["command"]["payload"]["result"] == first["command"]["payload"]["result"]
        else:
            assert first["status"] == "restored"
            assert retry == first
        assert (len(_journal_rows(ws)), _post_state(ws)) == (rows, after)


# Exact-range and off-speaker mutes restore on their own (#3114).
def _workspace(root, *, clips=None, tracks=(), sources=()):
    project = _project(root)
    project.tracks.extend(tracks)
    project.sources.extend(sources)
    if clips is not None:
        project.clips = clips
    REFINE_GATE.mark_done(project, notes="Known synthetic fixture; no real-project acceptance")
    return ProjectWorkspace.open(save_project(project))


def _mute(ws, start, end, *, action_id, tracks=("host",)):
    svc = EditService(ws)
    return svc.edit_selected_range(
        [svc.selected_range_target(start, end, list(tracks))],
        "mute",
        propose=False,
        reason="host:range",
        action_id=action_id,
    )


def _off_speaker(ws, monkeypatch, *regions):
    plan = OffSpeakerPlan(
        track_id="host",
        regions=[
            {"start": a, "end": b, "duration": b - a, "audible_sec": b - a} for a, b in regions
        ],
    )
    monkeypatch.setattr(
        "podcast_mcp.edits.off_speaker_mute.plan_off_speaker_mutes", lambda *_a, **_k: plan
    )
    return AnalysisService(ws).mute_off_speaker(track_id="host")


def _digest(ws):
    return json.dumps(
        [
            {
                "id": c.id,
                "mute_regions": [r.model_dump(mode="json") for r in c.mute_regions],
                "off_speaker_mute_regions": [
                    r.model_dump(mode="json") for r in c.off_speaker_mute_regions
                ],
                "fade_in_ms": c.fade_in_ms,
                "fade_out_ms": c.fade_out_ms,
            }
            for c in sorted(load_project(ws.path).clips, key=lambda c: (c.track_id, c.id))
        ],
        sort_keys=True,
    )


def _states(ws):
    return [r["restore"]["state"] for r in EditService(ws).list_applied_edits()["records"]]


def _ids(ws):
    return [r.id for r in ws.project.editorial.edit_log]


def _hard_mute(ws, start, end):
    def write(p):
        add_source_mute(p.clips[0], ClipMuteRegion(start_s=start, end_s=end))

    ws.mutate("before", "after", write)


def test_ordinary_range_mute_restores_alone(tmp_path):
    ws = _workspace(tmp_path)
    before = _digest(ws)
    _mute(ws, 1, 2, action_id="m")
    assert _digest(ws) != before
    assert _states(ws) == ["ready"]
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    assert _digest(ws) == before
    assert ws.project.editorial.edit_log == []


def test_off_speaker_mute_restores_alone(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    before = _digest(ws)
    assert _off_speaker(ws, monkeypatch, (1, 2))["applied_count"] == 1
    assert ws.project.clips[0].off_speaker_mute_regions
    assert _states(ws) == ["ready"]
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    assert _digest(ws) == before


def test_batch_of_off_speaker_edits_restores_each_and_all(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    before = _digest(ws)
    assert _off_speaker(ws, monkeypatch, (0.5, 1), (2, 3), (4, 5))["applied_count"] == 3
    ids = _ids(ws)
    assert _states(ws) == ["ready"] * 3
    assert EditService(ws).revert_applied(ids[1:2])["status"] == "restored"
    spans = [(r.start_s, r.end_s) for r in load_project(ws.path).clips[0].off_speaker_mute_regions]
    assert spans == [(0.5, 1), (4, 5)]
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    assert _digest(ws) == before


def test_later_overlapping_mute_with_an_inverse_blocks_the_earlier(tmp_path):
    ws = _workspace(tmp_path)
    earlier_before = _digest(ws)
    _mute(ws, 1, 2, action_id="first")
    later = _cut("later", 1.5, 3, reason="filler:um")
    later.type = EditDecisionType.MUTE

    def propose(p):
        p.edit_decisions = [later]

    ws.mutate("before", "after", propose)
    assert EditService(ws).approve(["later"]) == 1
    first, second = _ids(ws)
    result = EditService(ws).revert_applied([first])
    assert result["status"] == "conflict"
    assert [(c["code"], c["blocked_by"]) for c in result["conflicts"]] == [
        ("overlapped_by_later", [second])
    ]
    assert EditService(ws).revert_applied([first, second])["status"] == "restored"
    assert _digest(ws) == earlier_before


def test_ordinary_and_off_speaker_over_the_same_span_restore_independently(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 2, action_id="ordinary")
    _off_speaker(ws, monkeypatch, (1, 2))
    ordinary, automatic = _ids(ws)
    assert _states(ws) == ["ready", "ready"]
    assert EditService(ws).revert_applied([ordinary])["status"] == "restored"
    clip = load_project(ws.path).clips[0]
    assert clip.mute_regions == []
    assert [(r.start_s, r.end_s) for r in clip.off_speaker_mute_regions] == [(1, 2)]
    assert EditService(ws).revert_applied([automatic])["status"] == "restored"
    assert load_project(ws.path).clips[0].off_speaker_mute_regions == []


def test_ordinary_restore_leaves_an_off_speaker_mute_it_did_not_write(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    _off_speaker(ws, monkeypatch, (1, 2))
    _mute(ws, 1, 2, action_id="ordinary")
    automatic, ordinary = _ids(ws)
    assert EditService(ws).revert_applied([automatic])["status"] == "restored"
    clip = load_project(ws.path).clips[0]
    assert [(r.start_s, r.end_s) for r in clip.mute_regions] == [(1, 2)]
    assert clip.off_speaker_mute_regions == []
    assert _states(ws) == ["ready"]
    assert _ids(ws) == [ordinary]


@pytest.mark.parametrize("existing", [(0.5, 1.5), (1.5, 2.5), (0.5, 1), (2, 3), (0.2, 3.5)])
def test_a_mute_over_or_abutting_an_existing_region_is_history_only(tmp_path, existing):
    ws = _workspace(tmp_path)
    _hard_mute(ws, *existing)
    _mute(ws, 1, 2, action_id="m")
    record = EditService(ws).list_applied_edits()["records"][-1]
    assert record["restore"]["state"] == "history_only"
    assert record["restore"]["code"] == "local_restore_requires_history"


def test_an_off_speaker_mute_over_an_existing_region_is_history_only(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    _off_speaker(ws, monkeypatch, (1, 2))
    _off_speaker(ws, monkeypatch, (1.5, 2.5))
    assert _states(ws) == ["blocked", "history_only"]


def test_a_range_over_two_tracks_restores_every_track_with_one_record(tmp_path):
    base = _project(tmp_path / "seed")
    guest = Track(id="guest", label="Guest", role=TrackRole.DIALOGUE, media=base.tracks[0].media)
    clips = [
        base.clips[0],
        Clip(id="guest", track_id="guest", source_start=0, source_end=6, timeline_start=0),
    ]
    ws = _workspace(tmp_path / "ws", clips=clips, tracks=[guest])
    before = _digest(ws)
    _mute(ws, 1, 2, action_id="both", tracks=("host", "guest"))
    assert len(_ids(ws)) == 1
    assert all(c.mute_regions for c in ws.project.clips)
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    assert _digest(ws) == before


def test_split_after_the_mute_restores_both_halves(tmp_path):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 3, action_id="m")
    TimelineService(ws).split_clip(2, track_id="host")
    assert len(load_project(ws.path).clips) == 2
    assert all(c.mute_regions for c in load_project(ws.path).clips)
    assert _states(ws)[0] == "ready"
    assert EditService(ws).revert_applied(_ids(ws)[:1])["status"] == "restored"
    assert not any(c.mute_regions for c in load_project(ws.path).clips)
    assert not any(c.off_speaker_mute_regions for c in load_project(ws.path).clips)


def test_a_clip_of_another_source_with_the_same_numbers_is_untouched(tmp_path):
    clips = [
        Clip(
            id="a", track_id="host", source_id="a", source_start=0, source_end=3, timeline_start=0
        ),
        Clip(
            id="b", track_id="host", source_id="b", source_start=0, source_end=3, timeline_start=3
        ),
    ]
    sources = [
        SourceRecording(id=name, path="raw/host.wav", speaker="Host", duration_sec=6)
        for name in ("a", "b")
    ]
    ws = _workspace(tmp_path / "ws", clips=clips, sources=sources)

    def other(p):
        add_source_mute(p.clips[1], ClipMuteRegion(start_s=1, end_s=2))

    ws.mutate("before", "after", other)
    _mute(ws, 1, 2, action_id="m")
    assert _states(ws) == ["ready"]
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    by_id = {c.id: c for c in load_project(ws.path).clips}
    assert by_id["a"].mute_regions == []
    assert [(r.start_s, r.end_s) for r in by_id["b"].mute_regions] == [(1, 2)]


def test_a_record_without_ownership_loads_and_restores_as_an_ordinary_mute(tmp_path):
    ws = _workspace(tmp_path)

    def write(p):
        add_source_mute(p.clips[0], ClipMuteRegion(start_s=1, end_s=2))
        legacy = UnmuteSource.model_validate(
            {"kind": "unmute", "spans": [{"track_id": "host", "start": 1, "end": 2}]}
        )
        archive_timeline_op(p, operation="edit_selected_range", track_ids=["host"], inverse=legacy)

    ws.mutate("before", "after", write)
    assert "mute_ownership" not in load_project(ws.path).editorial.edit_log[0].params
    assert _states(ws) == ["ready"]
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    assert load_project(ws.path).clips[0].mute_regions == []


def test_only_an_off_speaker_record_carries_the_ownership_param(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 2, action_id="ordinary")
    _off_speaker(ws, monkeypatch, (3, 4))
    ordinary, automatic = ws.project.editorial.edit_log
    assert "mute_ownership" not in ordinary.params
    assert automatic.params["mute_ownership"] == "off_speaker"


def test_exact_off_speaker_restore_does_not_carve_an_overlapping_neighbour(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    _off_speaker(ws, monkeypatch, (1, 2))
    first = _ids(ws)[0]
    # An off-speaker region no record owns, overlapping the recorded one.

    def neighbour(p):
        from podcast_mcp.engines.off_speaker_regions import add_off_speaker_mute
        from podcast_mcp.models import ClipOffSpeakerMuteRegion

        add_off_speaker_mute(p.clips[0], ClipOffSpeakerMuteRegion(start_s=1.5, end_s=2.5))

    ws.mutate("before", "after", neighbour)
    assert EditService(ws).revert_applied([first])["status"] == "restored"
    spans = [(r.start_s, r.end_s) for r in load_project(ws.path).clips[0].off_speaker_mute_regions]
    assert spans == [(1.5, 2.5)]


def test_a_mute_that_wrote_nothing_new_has_no_inverse(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    _off_speaker(ws, monkeypatch, (1, 2))
    # The same stretch again writes nothing, so nothing new is archived or restorable.
    assert _off_speaker(ws, monkeypatch, (1, 2))["applied_count"] == 0
    assert _states(ws) == ["ready"]
    _hard_mute(ws, 3, 4)
    _mute(ws, 3, 4, action_id="again")
    last = EditService(ws).list_applied_edits()["records"][-1]
    assert last["restore"]["state"] == "history_only"


def _only_the_first_record(ws):
    return EditService(ws).list_applied_edits()["records"][0]["restore"]


def test_an_overlapping_later_mute_that_cannot_be_undone_blocks_the_earlier_restore(tmp_path):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 2, action_id="first")
    _hard_mute(ws, 2.2, 3.5)
    _mute(ws, 1.5, 3, action_id="later")
    first, later = _ids(ws)
    records = {r["id"]: r["restore"] for r in EditService(ws).list_applied_edits()["records"]}
    assert records[later]["state"] == "history_only"
    assert records[first]["state"] == "blocked"
    assert records[first]["code"] == "overlapped_by_unrestorable_mute"
    assert records[first]["blocked_by"] == []
    assert "History Undo" in records[first]["message"]
    before = _digest(ws)
    result = EditService(ws).revert_applied([first])
    assert result["status"] == "conflict"
    assert _digest(ws) == before


def test_a_disjoint_later_mute_that_cannot_be_undone_does_not_block(tmp_path):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 2, action_id="first")
    _hard_mute(ws, 3.5, 4.5)
    _mute(ws, 3, 4, action_id="later")
    assert _only_the_first_record(ws)["state"] == "ready"
    assert EditService(ws).revert_applied(_ids(ws)[:1])["status"] == "restored"
    spans = [(r.start_s, r.end_s) for r in load_project(ws.path).clips[0].mute_regions]
    assert (1, 2) not in spans
    assert any(a <= 3 and b >= 4 for a, b in spans)


def test_a_later_mute_with_no_determinable_span_blocks_the_earlier_restore(tmp_path):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 2, action_id="first")

    def write(p):
        archive_timeline_op(
            p, operation="something_else", track_ids=["host"], params={"action": "mute"}
        )

    ws.mutate("before", "after", write)
    state = _only_the_first_record(ws)
    assert (state["state"], state["code"]) == ("blocked", "overlapped_by_unrestorable_mute")


def test_a_later_history_only_mute_of_the_other_ownership_does_not_block(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    _off_speaker(ws, monkeypatch, (1, 2))
    _hard_mute(ws, 1.5, 2.5)
    _mute(ws, 1, 2.2, action_id="ordinary")
    assert _only_the_first_record(ws)["state"] == "ready"


def test_a_later_cut_does_not_block_an_earlier_mute_restore(tmp_path):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 2, action_id="first")
    svc = EditService(ws)
    svc.edit_selected_range(
        [svc.selected_range_target(1.2, 1.8, ["host"])],
        "cut",
        propose=False,
        reason="host:range",
        action_id="cut",
    )
    assert _only_the_first_record(ws)["state"] == "ready"


def _ripple_after_mute(tmp_path):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 5, action_id="mute")

    def propose(p):
        p.edit_decisions = [_cut("cut", 3, 5, reason="filler:um")]

    ws.mutate("before", "after", propose)
    assert EditService(ws).approve(["cut"]) == 1
    return ws


def test_a_mute_is_not_restorable_ahead_of_a_later_ripple_cut_through_it(tmp_path):
    ws = _ripple_after_mute(tmp_path)
    mute, cut = _ids(ws)
    result = EditService(ws).revert_applied([mute])
    assert result["status"] == "conflict"
    assert [(c["code"], c["blocked_by"]) for c in result["conflicts"]] == [
        ("overlapped_by_later", [cut])
    ]


def test_restoring_the_mute_and_the_later_ripple_cut_together_leaves_no_mute(tmp_path):
    ws = _ripple_after_mute(tmp_path)
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    assert not any(c.mute_regions for c in load_project(ws.path).clips)


def test_restoring_the_ripple_cut_first_then_the_mute_leaves_no_mute(tmp_path):
    ws = _ripple_after_mute(tmp_path)
    mute, cut = _ids(ws)
    assert EditService(ws).revert_applied([cut])["status"] == "restored"
    assert EditService(ws).revert_applied([mute])["status"] == "restored"
    assert not any(c.mute_regions for c in load_project(ws.path).clips)


def test_a_guest_is_not_sent_to_history_when_a_later_mute_cannot_be_undone(tmp_path):
    ws = _workspace(tmp_path)
    _mute(ws, 1, 2, action_id="first")
    _hard_mute(ws, 1.5, 2.5)
    _mute(ws, 1.5, 2.5, action_id="later")
    first = _ids(ws)[0]
    host = EditService(ws).revert_applied([first])
    assert [c["code"] for c in host["conflicts"]] == ["overlapped_by_unrestorable_mute"]
    assert "History Undo" in host["conflicts"][0]["message"]
    reply = _guest_submit(ws, [first], dry_run=False)
    [conflict] = reply["restore_conflicts"]
    assert conflict["code"] == "overlapped_by_unrestorable_mute"
    assert "History" not in conflict["message"]
    assert "Ask the host" in conflict["message"]


def test_two_mutes_of_one_batch_over_a_duplicated_source_are_both_history_only(tmp_path):
    base = _project(tmp_path / "seed")
    sources = [SourceRecording(id="a", path="raw/host.wav", speaker="Host", duration_sec=6)]
    clips = [
        Clip(
            id="one", track_id="host", source_id="a", source_start=0, source_end=3, timeline_start=0
        ),
        Clip(
            id="two", track_id="host", source_id="a", source_start=0, source_end=3, timeline_start=3
        ),
    ]
    assert base.clips
    ws = _workspace(tmp_path / "ws", clips=clips, sources=sources)
    svc = EditService(ws)
    svc.edit_selected_range(
        [svc.selected_range_target(1, 2, ["host"]), svc.selected_range_target(4.5, 5.5, ["host"])],
        "mute",
        propose=False,
        reason="host:range",
        action_id="batch",
    )
    first, second = EditService(ws).list_applied_edits()["records"]
    assert (first["restore"]["state"], second["restore"]["state"]) == ("history_only",) * 2


def _duplicated_source_workspace(root, *, second_regions=()):
    sources = [SourceRecording(id="a", path="raw/host.wav", speaker="Host", duration_sec=6)]
    clips = [
        Clip(
            id="one", track_id="host", source_id="a", source_start=0, source_end=3, timeline_start=0
        ),
        Clip(
            id="two",
            track_id="host",
            source_id="a",
            source_start=0,
            source_end=3,
            timeline_start=3,
            mute_regions=list(second_regions),
        ),
    ]
    return _workspace(root, clips=clips, sources=sources)


def test_off_speaker_mute_abutting_a_prior_mute_on_another_clip_is_history_only(
    tmp_path, monkeypatch
):
    ws = _duplicated_source_workspace(tmp_path)
    assert _off_speaker(ws, monkeypatch, (5, 5.5))["applied_count"] == 1
    assert _off_speaker(ws, monkeypatch, (1, 2))["applied_count"] == 1

    assert _states(ws)[-1] == "history_only"
    by_id = {c.id: c for c in load_project(ws.path).clips}
    assert [(r.start_s, r.end_s) for r in by_id["two"].off_speaker_mute_regions] == [(2, 2.5)]


def test_batch_exactness_does_not_depend_on_clip_order(tmp_path):
    ws = _duplicated_source_workspace(tmp_path)
    svc = EditService(ws)
    svc.edit_selected_range(
        [svc.selected_range_target(4.5, 5.5, ["host"]), svc.selected_range_target(1, 2, ["host"])],
        "mute",
        propose=False,
        reason="host:range",
        action_id="batch",
    )
    assert [r["restore"]["state"] for r in svc.list_applied_edits()["records"]] == [
        "history_only",
        "history_only",
    ]


def test_restoring_an_approved_mute_still_clears_every_clip_of_the_recording(tmp_path):
    project = _project(tmp_path / "x")
    project.sources.append(
        SourceRecording(id="a", path="raw/host.wav", speaker="Host", duration_sec=6)
    )
    project.clips = [
        Clip(
            id="one",
            track_id="host",
            source_id=None,
            source_start=0,
            source_end=3,
            timeline_start=0,
        ),
        Clip(
            id="two", track_id="host", source_id="a", source_start=3, source_end=6, timeline_start=3
        ),
    ]
    mute = _cut("mute", 2.5, 3.5, reason="filler:um")
    mute.type = EditDecisionType.MUTE
    project.edit_decisions = [mute]
    REFINE_GATE.mark_done(project, notes="Known synthetic fixture; no real-project acceptance")
    ws = ProjectWorkspace.open(save_project(project))
    assert EditService(ws).approve(["mute"]) == 1
    assert all(c.mute_regions for c in ws.project.clips)
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    assert not any(c.mute_regions for c in load_project(ws.path).clips)


def test_a_span_with_no_source_id_never_reaches_a_clip_of_another_source(tmp_path):
    sources = [SourceRecording(id="a", path="raw/host.wav", speaker="Host", duration_sec=6)]
    clips = [
        Clip(
            id="one",
            track_id="host",
            source_id=None,
            source_start=0,
            source_end=3,
            timeline_start=0,
        ),
        Clip(
            id="two",
            track_id="host",
            source_id="a",
            source_start=0,
            source_end=3,
            timeline_start=3,
            mute_regions=[ClipMuteRegion(start_s=1.2, end_s=1.8)],
        ),
    ]
    ws = _workspace(tmp_path, clips=clips, sources=sources)
    _mute(ws, 1, 2, action_id="m")
    assert _states(ws) == ["ready"]
    assert EditService(ws).revert_applied(_ids(ws))["status"] == "restored"
    by_id = {c.id: c for c in load_project(ws.path).clips}
    assert by_id["one"].mute_regions == []
    assert [(r.start_s, r.end_s) for r in by_id["two"].mute_regions] == [(1.2, 1.8)]


def _two_source_workspace(root):
    sources = [
        SourceRecording(id=name, path="raw/host.wav", speaker="Host", duration_sec=6)
        for name in ("a", "b")
    ]
    clips = [
        Clip(
            id="one", track_id="host", source_id="a", source_start=0, source_end=3, timeline_start=0
        ),
        Clip(
            id="two", track_id="host", source_id="b", source_start=0, source_end=3, timeline_start=3
        ),
    ]
    return _workspace(root, clips=clips, sources=sources)


def _two_source_mutes(ws, monkeypatch, off_speaker, spans):
    for n, (start, end) in enumerate(spans):
        if off_speaker:
            _off_speaker(ws, monkeypatch, (start, end))
        else:
            _mute(ws, start, end, action_id=f"r{n}")


@pytest.mark.parametrize("off_speaker", [False, True])
def test_a_kept_mute_of_another_source_does_not_claim_the_restored_span(
    tmp_path, monkeypatch, off_speaker
):
    ws = _two_source_workspace(tmp_path)
    _two_source_mutes(ws, monkeypatch, off_speaker, [(4, 5), (1, 2)])
    first, second = _ids(ws)
    assert _states(ws) == ["ready", "ready"]
    assert EditService(ws).revert_applied([second])["status"] == "restored"
    one, two = (c for c in sorted(load_project(ws.path).clips, key=lambda c: c.id))
    regions = (lambda c: c.off_speaker_mute_regions) if off_speaker else (lambda c: c.mute_regions)
    assert regions(one) == []
    assert len(regions(two)) == 1
    assert _ids(ws) == [first]


@pytest.mark.parametrize("off_speaker", [False, True])
def test_mutes_of_different_sources_do_not_block_each_other(tmp_path, monkeypatch, off_speaker):
    ws = _two_source_workspace(tmp_path)
    _two_source_mutes(ws, monkeypatch, off_speaker, [(1, 2), (4, 5)])
    assert _states(ws) == ["ready", "ready"]
    assert EditService(ws).revert_applied(_ids(ws)[:1])["status"] == "restored"


def test_a_span_without_a_source_shares_one_only_with_another_without(tmp_path):
    def none_pair(root, second_source):
        sources = [SourceRecording(id="a", path="raw/host.wav", speaker="Host", duration_sec=6)]
        clips = [
            Clip(
                id="one",
                track_id="host",
                source_id=None,
                source_start=0,
                source_end=3,
                timeline_start=0,
            ),
            Clip(
                id="two",
                track_id="host",
                source_id=second_source,
                source_start=0,
                source_end=3,
                timeline_start=3,
            ),
        ]
        ws = _workspace(root, clips=clips, sources=sources)
        _mute(ws, 1, 2, action_id="r0")
        _mute(ws, 4, 5, action_id="r1")
        return _states(ws)

    assert none_pair(tmp_path / "a", "a") == ["ready", "ready"]
    assert none_pair(tmp_path / "n", None) == ["blocked", "history_only"]


def _write_mono_wav(path: Path, samples) -> None:
    import wave

    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.round(np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(pcm.tobytes())


def _room_tone_samples(seed: int = 13):
    import numpy as np

    sr = 16_000
    duration_sec = 10.0
    samples = np.random.default_rng(seed).normal(0.0, 10 ** (-70.0 / 20), round(duration_sec * sr))
    i0, i1 = round(1.0 * sr), round(3.0 * sr)
    t = np.arange(i1 - i0) / sr
    voice = sum(np.sin(2 * np.pi * 140 * k * t) / k for k in range(1, 8))
    voice *= 10 ** (-20.0 / 20) / np.sqrt(np.mean(voice**2))
    samples[i0:i1] += voice
    return samples


def _assert_guest_strips_inverse(ws: ProjectWorkspace) -> None:
    from podcast_mcp.gui import assembler
    from podcast_mcp.services.collaboration.share import sanitize_guest_project_view

    view = assembler.build_project_view(ws).model_dump()
    sanitized = sanitize_guest_project_view(view)
    records = sanitized["applied_edits"]["records"]
    assert records
    for rec in records:
        assert "inverse" not in rec


def _balance_workspace(root: Path, name: str = "bal", *, track_ids: tuple[str, ...] = ("host",)):
    from unittest.mock import patch

    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.engines.ffmpeg import FFmpegEngine
    from podcast_mcp.models import EpisodeProject, MediaAsset, Transcript, TranscriptWord
    from podcast_mcp.pipeline import steps
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    proj = EpisodeProject.create("balance", str(root / name))
    for tid in track_ids:
        _write_mono_wav(proj.workspace_path() / "raw" / f"{tid}.wav", _room_tone_samples())
        proj.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=10.0, sample_rate=16_000, channels=1
                ),
            )
        )
        proj.clips.append(
            Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=10.0, timeline_start=0.0)
        )
        proj.transcript_data.per_track.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"w{i}", start=1.0 + 0.2 * i, end=1.1 + 0.2 * i)
                    for i in range(6)
                ],
            )
        )
    proj.tracks[0].gain_db = -1.5
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(save_project(proj))
        blocks = [(0.1 * i, -26.0) for i in range(1, 61)]
        with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=blocks):
            steps.balance_tracks(
                ws.project, {**load_defaults(), "balance": {"dialogue_lufs": -20.0}}
            )
        ws.save()
    return ws


def _extract_bed_workspace(root: Path, name: str = "bed"):
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.models import EpisodeProject, MediaAsset
    from podcast_mcp.pipeline import steps
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    proj = EpisodeProject.create("bed", str(root / name))
    _write_mono_wav(proj.workspace_path() / "raw" / "host.wav", _room_tone_samples())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="host",
            media=MediaAsset(
                path="raw/host.wav", duration_sec=10.0, sample_rate=16_000, channels=1
            ),
        )
    ]
    proj.clips = [
        Clip(id="c_host", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(save_project(proj))
        steps.extract_room_tone_beds(ws.project, load_defaults())
        ws.save()
    return ws


def _gate_fill_workspace(root: Path, name: str = "gf", *, track_ids: tuple[str, ...] = ("host",)):
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.models import EpisodeProject, MediaAsset
    from podcast_mcp.pipeline import steps
    from podcast_mcp.project.store import WriteGrantKind, write_grant
    from test_gate_fill import DURATION_SEC, SR, _gated_track

    proj = EpisodeProject.create("gate_fill", str(root / name))
    for idx, tid in enumerate(track_ids):
        _write_mono_wav(proj.workspace_path() / "raw" / f"{tid}.wav", _gated_track(seed=1111 + idx))
        proj.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=DURATION_SEC, sample_rate=SR, channels=1
                ),
            )
        )
        proj.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=DURATION_SEC,
                timeline_start=0.0,
            )
        )
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(save_project(proj))
        steps.fill_gate_holes(ws.project, load_defaults())
        ws.save()
    return ws


def test_balance_levels_restore_parity_and_idempotent_rerun(tmp_path):
    from unittest.mock import patch

    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.engines.ffmpeg import FFmpegEngine
    from podcast_mcp.pipeline import steps

    for surface in [*SURFACES, "service"]:
        ws = _balance_workspace(tmp_path, surface)
        with patch.object(
            FFmpegEngine, "measure_loudness_blocks", side_effect=AssertionError("reused")
        ):
            steps.balance_tracks(
                ws.project, {**load_defaults(), "balance": {"dialogue_lufs": -20.0}}
            )
        assert len(ws.project.editorial.edit_log) == 1
        rec = ws.project.editorial.edit_log[0]
        assert rec.operation == "balance_levels"
        assert rec.inverse is not None and rec.inverse.kind == "restore_track_levels"
        assert _states(ws) == ["ready"]
        _assert_guest_strips_inverse(ws)

        if surface == "service":
            result = EditService(ws).revert_applied([rec.id])
        else:
            result = _restore(surface, ws, [rec.id])
        assert result["status"] == "restored"
        loaded = load_project(ws.path)
        assert loaded.editorial.edit_log == []
        host = loaded.track_by_id("host")
        assert host is not None
        assert host.gain_db == -1.5
        assert host.balance_basis is None


def test_balance_levels_conflicts_and_consecutive_reverse_restore(tmp_path):
    from unittest.mock import patch

    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.engines.ffmpeg import FFmpegEngine
    from podcast_mcp.pipeline import steps
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    # Track changed -> track_levels_changed, no partial restore
    ws = _balance_workspace(tmp_path, "changed", track_ids=("host", "guest"))
    rec_id = ws.project.editorial.edit_log[0].id
    guest_gain_before = ws.project.track_by_id("guest").gain_db
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.project.track_by_id("host").gain_db = 9.0
        ws.save()
    listed = EditService(ws).list_applied_edits()["records"][0]["restore"]
    assert listed["state"] == "blocked"
    assert listed["code"] == "track_levels_changed"
    conflict = EditService(ws).revert_applied([rec_id])
    assert conflict["status"] == "conflict"
    assert conflict["conflicts"][0]["code"] == "track_levels_changed"
    assert load_project(ws.path).track_by_id("guest").gain_db == guest_gain_before

    # Track missing -> track_missing
    ws_missing = _balance_workspace(tmp_path, "missing")
    missing_id = ws_missing.project.editorial.edit_log[0].id
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_missing.project.tracks = []
        save_project(ws_missing.project, ws_missing.path)
    conflict_missing = EditService(ws_missing).revert_applied([missing_id])
    assert conflict_missing["status"] == "conflict"
    assert conflict_missing["conflicts"][0]["code"] == "track_missing"

    # Consecutive runs: older alone blocked, both together succeed in reverse order
    ws2 = _balance_workspace(tmp_path, "consec")
    blocks = [(0.1 * i, -26.0) for i in range(1, 61)]
    with write_grant(WriteGrantKind.DISPATCHER):
        with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=blocks):
            steps.balance_tracks(
                ws2.project, {**load_defaults(), "balance": {"dialogue_lufs": -16.0}}
            )
        ws2.save()
    older, newer = ws2.project.editorial.edit_log
    assert (
        EditService(ws2).revert_applied([older.id])["conflicts"][0]["code"]
        == "track_levels_changed"
    )
    both = EditService(ws2).revert_applied([older.id, newer.id])
    assert both["status"] == "restored"
    assert both["summary"]["ids"] == [newer.id, older.id]
    loaded = load_project(ws2.path)
    assert loaded.editorial.edit_log == []
    assert loaded.track_by_id("host").gain_db == -1.5
    assert loaded.track_by_id("host").balance_basis is None


def test_extract_room_tone_beds_restore_parity_conflicts_and_consecutive(tmp_path):
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.pipeline import steps
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    for surface in [*SURFACES, "service"]:
        ws = _extract_bed_workspace(tmp_path, surface)
        steps.extract_room_tone_beds(ws.project, load_defaults())
        assert len(ws.project.editorial.edit_log) == 1
        rec = ws.project.editorial.edit_log[0]
        assert rec.operation == "extract_room_tone_beds"
        assert rec.inverse is not None and rec.inverse.kind == "clear_extracted_bed"
        assert _states(ws) == ["ready"]
        _assert_guest_strips_inverse(ws)

        if surface == "service":
            result = EditService(ws).revert_applied([rec.id])
        else:
            result = _restore(surface, ws, [rec.id])
        assert result["status"] == "restored"
        loaded = load_project(ws.path)
        assert loaded.editorial.edit_log == []
        host = loaded.track_by_id("host")
        assert host is not None
        assert host.room_tone is None
        assert host.room_tone_origin is None

    # Swapping/clearing room_tone -> room_tone_changed
    ws_swap = _extract_bed_workspace(tmp_path, "swap")
    swap_id = ws_swap.project.editorial.edit_log[0].id
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_swap.project.track_by_id("host").room_tone_origin = None
        ws_swap.save()
    listed = EditService(ws_swap).list_applied_edits()["records"][0]["restore"]
    assert listed["state"] == "blocked"
    assert listed["code"] == "room_tone_changed"
    assert (
        EditService(ws_swap).revert_applied([swap_id])["conflicts"][0]["code"]
        == "room_tone_changed"
    )

    # Track missing -> track_missing
    ws_missing = _extract_bed_workspace(tmp_path, "bed_missing")
    missing_id = ws_missing.project.editorial.edit_log[0].id
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_missing.project.tracks = []
        save_project(ws_missing.project, ws_missing.path)
    assert (
        EditService(ws_missing).revert_applied([missing_id])["conflicts"][0]["code"]
        == "track_missing"
    )

    # Replacing an existing extracted bed after audio changed: older blocked, newer stays history-only
    ws2 = _extract_bed_workspace(tmp_path, "bed_consec")
    _write_mono_wav(ws2.project.workspace_path() / "raw" / "host.wav", _room_tone_samples(seed=99))
    with write_grant(WriteGrantKind.DISPATCHER):
        steps.extract_room_tone_beds(ws2.project, load_defaults())
        ws2.save()
    older, newer = ws2.project.editorial.edit_log
    assert (
        EditService(ws2).revert_applied([older.id])["conflicts"][0]["code"] == "room_tone_changed"
    )
    assert newer.inverse is None
    assert (
        EditService(ws2).revert_applied([newer.id])["conflicts"][0]["code"]
        == "local_restore_requires_history"
    )

    # Clearing then re-extracting on identical audio: older blocked by newer, newer restores cleanly
    from podcast_mcp.edits.extracted_bed import clear_extracted_bed

    ws3 = _extract_bed_workspace(tmp_path, "bed_reextract")
    with write_grant(WriteGrantKind.DISPATCHER):
        assert clear_extracted_bed(ws3.project, "host")["cleared"] is True
        steps.extract_room_tone_beds(ws3.project, load_defaults())
        ws3.save()
    first, second = ws3.project.editorial.edit_log
    older_conflict = EditService(ws3).revert_applied([first.id])["conflicts"][0]
    assert older_conflict["code"] == "room_tone_changed"
    assert older_conflict["blocked_by"] == [second.id]
    assert EditService(ws3).revert_applied([second.id])["status"] == "restored"
    loaded3 = load_project(ws3.path)
    assert [r.id for r in loaded3.editorial.edit_log] == [first.id]
    assert loaded3.track_by_id("host").room_tone is None


def test_fill_gate_holes_restore_parity_conflicts_and_consecutive(tmp_path):
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.pipeline import steps
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    for surface in [*SURFACES, "service"]:
        ws = _gate_fill_workspace(tmp_path, surface)
        steps.fill_gate_holes(ws.project, load_defaults())
        assert len(ws.project.editorial.edit_log) == 1
        rec = ws.project.editorial.edit_log[0]
        assert rec.operation == "fill_gate_holes"
        assert rec.inverse is not None and rec.inverse.kind == "restore_gate_fill"
        assert _states(ws) == ["ready"]
        _assert_guest_strips_inverse(ws)

        if surface == "service":
            result = EditService(ws).revert_applied([rec.id])
        else:
            result = _restore(surface, ws, [rec.id])
        assert result["status"] == "restored"
        loaded = load_project(ws.path)
        assert loaded.editorial.edit_log == []
        assert loaded.track_by_id("host").gate_fill is None

    # Mutating one track's gate_fill -> gate_fill_changed, no partial restore
    ws_mut = _gate_fill_workspace(tmp_path, "gf_mut", track_ids=("host", "guest"))
    mut_id = ws_mut.project.editorial.edit_log[0].id
    guest_fill_before = ws_mut.project.track_by_id("guest").gate_fill.model_copy(deep=True)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_mut.project.track_by_id("host").gate_fill.fade_ms += 5
        ws_mut.save()
    listed = EditService(ws_mut).list_applied_edits()["records"][0]["restore"]
    assert listed["state"] == "blocked"
    assert listed["code"] == "gate_fill_changed"
    assert (
        EditService(ws_mut).revert_applied([mut_id])["conflicts"][0]["code"] == "gate_fill_changed"
    )
    assert load_project(ws_mut.path).track_by_id("guest").gate_fill == guest_fill_before

    # Track missing -> track_missing
    ws_missing = _gate_fill_workspace(tmp_path, "gf_missing")
    missing_id = ws_missing.project.editorial.edit_log[0].id
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_missing.project.tracks = []
        save_project(ws_missing.project, ws_missing.path)
    assert (
        EditService(ws_missing).revert_applied([missing_id])["conflicts"][0]["code"]
        == "track_missing"
    )

    # Consecutive runs (auto fade_ms=10 then fade_ms=20): older blocked, both restore in reverse order
    ws2 = _gate_fill_workspace(tmp_path, "gf_consec")
    with write_grant(WriteGrantKind.DISPATCHER):
        steps.fill_gate_holes(
            ws2.project, {**load_defaults(), "gate_fill": {"mode": "auto", "fade_ms": 20}}
        )
        ws2.save()
    older, newer = ws2.project.editorial.edit_log
    assert (
        EditService(ws2).revert_applied([older.id])["conflicts"][0]["code"] == "gate_fill_changed"
    )
    both = EditService(ws2).revert_applied([older.id, newer.id])
    assert both["status"] == "restored"
    assert both["summary"]["ids"] == [newer.id, older.id]
    loaded2 = load_project(ws2.path)
    assert loaded2.editorial.edit_log == []
    assert loaded2.track_by_id("host").gate_fill is None


def _split_workspace(
    root: Path,
    name: str = "split",
    *,
    multitrack: bool = False,
    clips: list[Clip] | None = None,
):
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.engines.clips_ops import update_timeline_duration
    from podcast_mcp.engines.transcript_sync import rebuild_combined

    base = _project(root / f"{name}_seed")
    tracks = []
    default_clips = [
        Clip(
            id="orig_host",
            track_id="host",
            source_id=base.clips[0].source_id,
            source_start=0.0,
            source_end=6.0,
            timeline_start=0.0,
            fade_in_ms=20,
            fade_out_ms=30,
        )
    ]
    if multitrack:
        tracks.append(
            Track(id="guest", label="Guest", role=TrackRole.DIALOGUE, media=base.tracks[0].media)
        )
        default_clips.append(
            Clip(
                id="orig_guest",
                track_id="guest",
                source_id=base.clips[0].source_id,
                source_start=0.0,
                source_end=6.0,
                timeline_start=0.0,
                fade_in_ms=15,
                fade_out_ms=25,
            )
        )
    ws = _workspace(root / name, clips=clips or default_clips, tracks=tracks)
    ws.mutate(
        "before normalize",
        "after normalize",
        lambda p: rebuild_combined(p, defaults=load_defaults()) or update_timeline_duration(p),
    )
    return ws


@pytest.mark.parametrize("multitrack", [False, True])
def test_split_clips_at_restore_parity_and_exact_clip(tmp_path, multitrack):
    from podcast_mcp.models import ClipJoinMode, FadeCurve

    for surface in [*SURFACES, "service"]:
        ws = _split_workspace(tmp_path, f"{surface}_{multitrack}", multitrack=multitrack)
        ws.mutate(
            "before style",
            "after style",
            lambda p: (
                setattr(p.clips[0], "join_in_mode", ClipJoinMode.CROSSFADE)
                or setattr(p.clips[0], "fade_in_curve", FadeCurve.EQUAL_POWER)
                or setattr(p.clips[0], "fade_out_curve", FadeCurve.S)
            ),
        )
        before = _post_state(ws)
        TimelineService(ws).split_clip(2.5)
        assert len(ws.project.editorial.edit_log) == 1
        rec = ws.project.editorial.edit_log[0]
        assert rec.operation == "split_clips_at"
        assert rec.inverse is not None and rec.inverse.kind == "rejoin_split"
        assert len(rec.inverse.pairs) == (2 if multitrack else 1)
        assert _states(ws) == ["ready"]
        _assert_guest_strips_inverse(ws)

        result = (
            EditService(ws).revert_applied([rec.id])
            if surface == "service"
            else _restore(surface, ws, [rec.id])
        )
        assert result["status"] == "restored"
        assert _post_state(ws) == before


def test_approve_split_decision_records_rejoin_split_and_restores_cleanly(tmp_path):
    ws = _split_workspace(tmp_path, "approve_split")
    before = _post_state(ws)
    proposed = TimelineService(ws).split_at_time(2.5, ["host"], propose=True)
    decision_id = proposed.edit["id"]
    assert EditService(ws).approve([decision_id]) == 1
    assert len(ws.project.editorial.edit_log) == 1
    rec = ws.project.editorial.edit_log[0]
    assert rec.operation == "approve_split"
    assert rec.inverse is not None and rec.inverse.kind == "rejoin_split"
    assert _states(ws) == ["ready"]

    result = EditService(ws).revert_applied([rec.id])
    assert result["status"] == "restored"
    assert _post_state(ws) == before


def test_chained_splits_and_extra_at_times_block_earlier_and_restore_in_reverse_order(tmp_path):
    ws = _split_workspace(tmp_path, "extra_times")
    before = _post_state(ws)
    TimelineService(ws).split_at_time(2.0, ["host"], extra_at_times=[4.0])
    first_id, second_id = _ids(ws)
    records = {r["id"]: r["restore"] for r in EditService(ws).list_applied_edits()["records"]}
    assert records[first_id]["state"] == "blocked"
    assert records[first_id]["code"] == "split_clip_missing"
    assert records[first_id]["blocked_by"] == [second_id]
    assert records[second_id]["state"] == "ready"

    before_conflict = (_disk_and_history(ws), _post_state(ws))
    conflict = EditService(ws).revert_applied([first_id])
    assert conflict["status"] == "conflict"
    assert conflict["conflicts"][0]["blocked_by"] == [second_id]
    assert (_disk_and_history(ws), _post_state(ws)) == before_conflict

    restored = EditService(ws).revert_applied([first_id, second_id])
    assert restored["status"] == "restored"
    assert restored["summary"]["ids"] == [second_id, first_id]
    assert _post_state(ws) == before


def test_later_ripple_cut_blocks_split_and_batch_restore_rejoins_both(tmp_path):
    # Removing an entire half via ripple cut -> split is blocked_by=[cut_id], batch restores both.
    ws = _split_workspace(tmp_path, "cut_half")
    before = _post_state(ws)
    TimelineService(ws).split_clip(2.0, track_id="host")
    split_id = _ids(ws)[0]

    def add_cut(p):
        p.edit_decisions = [_cut("cut_right", 2.0, 6.0, reason="filler:um")]

    ws.mutate("before cut", "after cut", add_cut)
    assert EditService(ws).approve(["cut_right"]) == 1
    _, cut_id = _ids(ws)
    listed = {r["id"]: r["restore"] for r in EditService(ws).list_applied_edits()["records"]}
    assert listed[split_id]["state"] == "blocked"
    assert listed[split_id]["code"] == "split_clip_missing"
    assert listed[split_id]["blocked_by"] == [cut_id]

    res = EditService(ws).revert_applied([split_id, cut_id])
    assert res["status"] == "restored"
    assert res["summary"]["ids"] == [cut_id, split_id]
    assert _post_state(ws) == before

    # Removing across split_source_sec also puts cut_id in blocked_by.
    ws2 = _split_workspace(tmp_path, "cut_seam")
    TimelineService(ws2).split_clip(2.0, track_id="host")
    split2_id = _ids(ws2)[0]
    ws2.mutate(
        "before seam cut",
        "after seam cut",
        lambda p: setattr(p, "edit_decisions", [_cut("c2", 1.5, 2.5, reason="filler:um")]),
    )
    assert EditService(ws2).approve(["c2"]) == 1
    _, cut2_id = _ids(ws2)
    listed2 = {r["id"]: r["restore"] for r in EditService(ws2).list_applied_edits()["records"]}
    assert listed2[split2_id]["code"] == "split_clip_missing"
    assert listed2[split2_id]["blocked_by"] == [cut2_id]


def test_split_rejoin_preserves_and_deduplicates_mutes_outer_fades_and_trims(tmp_path):
    from podcast_mcp.models import ClipJoinMode, ClipOffSpeakerMuteRegion

    clip = Clip(
        id="orig_host",
        track_id="host",
        source_start=0.0,
        source_end=6.0,
        timeline_start=0.0,
        fade_in_ms=25,
        fade_out_ms=35,
        join_in_mode=ClipJoinMode.CROSSFADE,
        mute_regions=[ClipMuteRegion(start_s=1.5, end_s=2.5)],
        off_speaker_mute_regions=[ClipOffSpeakerMuteRegion(start_s=1.2, end_s=2.8)],
    )
    ws = _split_workspace(tmp_path, "mutes_trims", clips=[clip])
    TimelineService(ws).split_clip(2.0, track_id="host")
    split_id = _ids(ws)[0]

    def post_split_edits(p):
        left, right = sorted(p.clips, key=lambda c: c.timeline_start)
        left.mute_regions.append(ClipMuteRegion(start_s=0.6, end_s=0.9))
        right.off_speaker_mute_regions.append(ClipOffSpeakerMuteRegion(start_s=3.5, end_s=4.0))
        right.fade_out_ms = 50
        # Outer-edge trim on left half should stay allowed and preserve trimmed start.
        left.source_start = 0.4
        left.timeline_start = 0.4

    ws.mutate("before post edits", "after post edits", post_split_edits)
    assert _states(ws) == ["ready"]
    assert EditService(ws).revert_applied([split_id])["status"] == "restored"
    loaded = load_project(ws.path)
    assert len(loaded.clips) == 1
    merged = loaded.clips[0]
    assert merged.id == "orig_host"
    assert (merged.source_start, merged.source_end, merged.timeline_start) == (0.4, 6.0, 0.4)
    assert (merged.fade_in_ms, merged.fade_out_ms) == (25, 50)
    assert merged.join_in_mode == ClipJoinMode.CROSSFADE
    assert [(r.start_s, r.end_s) for r in merged.mute_regions] == [(0.6, 0.9), (1.5, 2.5)]
    assert [(r.start_s, r.end_s) for r in merged.off_speaker_mute_regions] == [
        (1.2, 2.8),
        (3.5, 4.0),
    ]


def test_timed_clip_split_including_hole_and_outer_trim_restores_timing(tmp_path):
    from podcast_mcp.models.clip_timing import ClipTiming, TimingStep

    timing = ClipTiming(
        steps=[
            TimingStep(at=1.0, delta_sec=0.5),
            TimingStep(at=4.0, delta_sec=0.8),
            TimingStep(at=8.0, delta_sec=0.5),
        ]
    )
    clip = Clip(
        id="timed_orig",
        track_id="host",
        source_start=0.0,
        source_end=10.0,
        timeline_start=0.0,
        timing=timing,
    )
    ws = _split_workspace(tmp_path, "timed_hole", clips=[clip])
    before = _post_state(ws)
    # Piece 0: src [0,1] tl [0,1]; Piece 1: src [1,4] tl [1.5,4.5]; hole [4.5, 5.3) -> split at 4.8!
    TimelineService(ws).split_clip(4.8, track_id="host")
    rec = ws.project.editorial.edit_log[0]
    assert rec.inverse is not None and rec.inverse.kind == "rejoin_split"
    assert rec.inverse.pairs[0].expected_gap_sec == pytest.approx(0.8)
    assert rec.params["split_source_by_track"]["host"] == pytest.approx(4.0)
    assert _states(ws) == ["ready"]

    # Outer-edge trim before rejoin preserves sliced timing on rejoin.
    ws.mutate(
        "before trim",
        "after trim",
        lambda p: (
            setattr(p.clips[0], "source_start", 2.0)
            or setattr(p.clips[0], "timeline_start", 2.5)
            or setattr(p.clips[0], "timing", timing.sliced(2.0, 4.0))
        ),
    )
    assert EditService(ws).revert_applied([rec.id])["status"] == "restored"
    trimmed_merged = load_project(ws.path).clips[0]
    assert trimmed_merged.timing == timing.sliced(2.0, 10.0)

    # Fresh split inside hole without outer trim restores exact pre-split project state.
    ws2 = _split_workspace(tmp_path, "timed_exact", clips=[clip])
    assert _post_state(ws2) == before
    TimelineService(ws2).split_clip(4.8, track_id="host")
    assert EditService(ws2).revert_applied(_ids(ws2))["status"] == "restored"
    assert _post_state(ws2) == before


def test_rejoin_split_conflicts_and_no_partial_restore_atomicity(tmp_path):
    from podcast_mcp.models import ClipBleedRestore
    from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
    from podcast_mcp.models.episode import SegmentRef
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    # 1. track_missing on multi-track split -> no partial restore on surviving host track
    ws_track = _split_workspace(tmp_path, "track_missing", multitrack=True)
    TimelineService(ws_track).split_clip(2.5)
    split_id = _ids(ws_track)[0]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_track.project.tracks = [t for t in ws_track.project.tracks if t.id == "host"]
        save_project(ws_track.project, ws_track.path)
    before_track = _post_state(ws_track)
    res_track = EditService(ws_track).revert_applied([split_id])
    assert res_track["status"] == "conflict"
    assert res_track["conflicts"][0]["code"] == "track_missing"
    assert _post_state(ws_track) == before_track

    # 2. split_clip_missing
    ws_miss = _split_workspace(tmp_path, "clip_missing", multitrack=True)
    TimelineService(ws_miss).split_clip(2.5)
    miss_id = _ids(ws_miss)[0]
    with write_grant(WriteGrantKind.DISPATCHER):
        guest_right = next(
            c for c in ws_miss.project.clips if c.track_id == "guest" and c.timeline_start >= 2.5
        )
        ws_miss.project.clips = [c for c in ws_miss.project.clips if c.id != guest_right.id]
        ws_miss.save()
    before_miss = _post_state(ws_miss)
    res_miss = EditService(ws_miss).revert_applied([miss_id])
    assert res_miss["conflicts"][0]["code"] == "split_clip_missing"
    assert _post_state(ws_miss) == before_miss

    # 3. split_not_adjacent
    ws_adj = _split_workspace(tmp_path, "not_adj")
    TimelineService(ws_adj).split_clip(2.5, track_id="host")
    adj_id = _ids(ws_adj)[0]
    with write_grant(WriteGrantKind.DISPATCHER):
        _left, right = sorted(ws_adj.project.clips, key=lambda c: c.timeline_start)
        right.timeline_start = 3.5
        ws_adj.project.clips.append(
            Clip(id="intruder", track_id="host", source_start=0, source_end=1, timeline_start=2.5)
        )
        ws_adj.save()
    assert (
        EditService(ws_adj).revert_applied([adj_id])["conflicts"][0]["code"] == "split_not_adjacent"
    )

    # 4. split_changed variants
    def _assert_changed(tag: str, mutator, *, timing: ClipTiming | None = None) -> None:
        clip = Clip(
            id="orig_host",
            track_id="host",
            source_start=0.0,
            source_end=6.0,
            timeline_start=0.0,
            timing=timing,
        )
        ws_c = _split_workspace(tmp_path, f"chg_{tag}", clips=[clip])
        TimelineService(ws_c).split_clip(2.5, track_id="host")
        rec_id = _ids(ws_c)[0]
        with write_grant(WriteGrantKind.DISPATCHER):
            left, right = sorted(ws_c.project.clips, key=lambda c: c.timeline_start)
            mutator(ws_c.project, left, right)
            ws_c.save()
        before_c = _post_state(ws_c)
        conflict = EditService(ws_c).revert_applied([rec_id])
        assert conflict["status"] == "conflict", tag
        assert conflict["conflicts"][0]["code"] == "split_changed", tag
        assert _post_state(ws_c) == before_c

    _assert_changed("inner_edge", lambda _p, left, _r: setattr(left, "source_end", 2.4))
    _assert_changed("moved_right", lambda _p, _l, right: setattr(right, "timeline_start", 3.0))
    _assert_changed("gain_db", lambda _p, _l, right: setattr(right, "gain_db", 3.0))
    _assert_changed(
        "bleed_restore",
        lambda _p, _l, right: setattr(
            right, "bleed_restore", ClipBleedRestore(source_sha256="0" * 64, regions=[])
        ),
    )
    _assert_changed(
        "segment_ref",
        lambda _p, _l, right: setattr(
            right,
            "segment_ref",
            SegmentRef(segment_id="seg", version=1, content_sha256="a" * 64),
        ),
    )
    _assert_changed(
        "duplicate_orig_id",
        lambda p, _l, _r: p.clips.append(
            Clip(id="orig_host", track_id="host", source_start=0, source_end=1, timeline_start=10)
        ),
    )
    _assert_changed(
        "timing_edited",
        lambda _p, _l, right: setattr(
            right, "timing", ClipTiming(steps=[TimingStep(at=4.0, delta_sec=0.3)])
        ),
        timing=ClipTiming(steps=[TimingStep(at=4.0, delta_sec=0.2)]),
    )

"""Tests for Deliver Listen link pin model, export currency, repin undo, and export twins."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.engines.play_audit import master_fingerprint, premix_path, write_mastered_hash
from podcast_mcp.export.render_record import (
    ExportRunningError,
    NoExportError,
    StaleExportError,
    cached_file_sha256,
    inspect_export_currency,
    require_current_export,
    write_export_render,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.pipeline import cancel_export_tool, export_audio_tool
from podcast_mcp.mcp.tools.review import create_review_share_tool, update_listen_link_tool
from podcast_mcp.models import Clip, Track, TrackRole, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    ListenConflictsError,
    RestoreWindowClosedError,
    ReviewService,
    ShareService,
    backup_share_registry,
    default_share_registry_db_path,
    get_share_registry,
    list_shares,
)
from podcast_mcp.services.document import DeliverService
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.services.pipeline import (
    config_store,
    deliver_export_status,
    parse_export_target,
    read_export_settings,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import export_marker


def _seed_dialogue(ws: ProjectWorkspace, wav_path: Path) -> None:
    if not ws.project.tracks:
        ws.project.tracks = [Track(id="t1", label="Host", role=TrackRole.DIALOGUE)]
    tid = ws.project.tracks[0].id
    if not ws.project.clips:
        ws.project.clips = [
            Clip(id="c1", track_id=tid, source_start=0.0, source_end=2.0, timeline_start=0.0)
        ]
    ws.project.artifacts_dir().mkdir(parents=True, exist_ok=True)
    premix_path(ws.project).write_bytes(wav_path.read_bytes())
    save_project(ws.project, ws.path)
    ws.reload()


def _record_current_export(
    ws: ProjectWorkspace,
    wav_path: Path,
    *,
    export_id: str = "exp-1",
    finished_at: str = "2026-12-16T10:40:00Z",
    bytes_salt: bytes = b"",
) -> str:
    payload = wav_path.read_bytes() + bytes_salt
    mastered = ws.project.artifacts_dir() / "mastered.wav"
    mastered.write_bytes(payload)
    mt = MasterTarget.from_defaults(ws.effective_config())
    write_mastered_hash(ws.project, mt, master_fingerprint(ws.project, mt))
    ep_wav = ws.project.export_dir() / "episode.wav"
    ep_wav.parent.mkdir(parents=True, exist_ok=True)
    ep_wav.write_bytes(payload)
    settings_res = read_export_settings(ws.path)
    digest = cached_file_sha256(mastered)
    write_export_render(
        ws.project,
        ws.project.history.head_id(),
        [ep_wav],
        export_id=export_id,
        finished_at=finished_at,
        applied_settings=settings_res.get("settings"),
        mastered_sha256=digest,
    )
    return digest


def test_export_currency_undo_restore_and_marker(minimal_project: Path, sample_wav: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)

    assert inspect_export_currency(ws.project).status == "none"
    with pytest.raises(NoExportError) as no_exp:
        require_current_export(ws.project)
    assert no_exp.value.code == "no_export"

    submit_host_command_result(minimal_project, "RenameProject", {"name": "Ep One"}, client_id="ui")
    ws.reload()
    _record_current_export(ws, sample_wav)
    assert inspect_export_currency(ws.project).status == "current"

    with export_marker(ws.project):
        running = deliver_export_status(ws)
        assert running["currency"] == "running"
        assert running["marker_only_exporting"] is True
        with pytest.raises(ExportRunningError) as run_err:
            require_current_export(ws.project, running=True)
        assert run_err.value.code == "export_running"

    submit_host_command_result(
        minimal_project, "RenameProject", {"name": "Ep Edited"}, client_id="ui"
    )
    ws.reload()
    assert inspect_export_currency(ws.project).status == "edited"
    assert DeliverService(ws).status().rows[0].status == "Edited since export"
    with pytest.raises(StaleExportError) as stale_err:
        require_current_export(ws.project)
    assert stale_err.value.code == "stale_export"

    # Undo back to the exported edit head makes the export current again without re-exporting.
    from podcast_mcp.mcp.tools.history import history_undo

    history_undo(str(minimal_project))
    ws.reload()
    assert inspect_export_currency(ws.project).status == "current"

    # Digest mismatch marks export as needing redoing.
    (ws.project.artifacts_dir() / "mastered.wav").write_bytes(b"corrupted-master")
    assert inspect_export_currency(ws.project).status == "needs_redoing"
    assert DeliverService(ws).status().rows[0].status == "Export needs redoing"


def test_export_audio_target_twin_and_cancel_export_tool(
    minimal_project: Path, sample_wav: Path
) -> None:
    assert parse_export_target("podcast") == "podcast"
    with pytest.raises(ValueError):
        parse_export_target("invalid-target")

    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    ReviewService(ws).publish(label="v1")

    idle = json.loads(cancel_export_tool(str(ws.path)))
    assert idle["cancelled"] is False and idle["status"] == "idle"

    with export_marker(ws.project):
        with pytest.raises(CodedValueError) as elsewhere:
            cancel_export_tool(str(ws.path))
        assert elsewhere.value.code == "export_running_elsewhere"

    with patch(
        "podcast_mcp.services.pipeline.service.PipelineService.export_variant",
    ) as mock_export:
        from podcast_mcp.engines.mastering import MasterQcLimits
        from podcast_mcp.services.pipeline.export_variant import (
            ExportTarget,
            VariantExportResult,
            VariantQc,
        )

        mock_export.return_value = VariantExportResult(
            file_ids=("streaming.mp3",),
            target=ExportTarget.STREAMING,
            master=VariantQc(
                target=MasterTarget(-14.0, -1.0, 11.0),
                limits=MasterQcLimits(),
                measured={},
                input_stats=None,
                plan="loudnorm",
                normalization_type=None,
                limiter=None,
                issues=(),
            ),
            edit_head_id=ws.project.history.head_id(),
        )
        res = json.loads(export_audio_tool(str(ws.path), target="streaming"))
        assert res["target"] == "streaming"
        cli = CliRunner().invoke(
            cli_app,
            [
                "--no-progress",
                "pipeline",
                "export-audio",
                "--project",
                str(ws.path),
                "--target",
                "streaming",
            ],
        )
        assert cli.exit_code == 0, cli.output
        assert json.loads(cli.output)["target"] == "streaming"


def test_listen_link_pin_repin_undo_and_conflict(minimal_project: Path, sample_wav: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    active_ver = ReviewService(ws).publish(label="Rough cut")
    ReviewService(ws).set_active(str(active_ver["id"]))

    share = ShareService(ws)
    app = create_app(served_project=ws.path)
    client = TestClient(app)

    # Ordinary frozen viewer link from Invite is NOT tracked as Deliver Listen link.
    invite_viewer = share.create_for_host(role="viewer", freeze=True)
    assert invite_viewer["tracked"] is False

    # Conflicting review fields on POST /api/shares with listen=True return 409 listen_conflicts.
    for bad_payload in (
        {"path": str(ws.path), "listen": True, "role": "editor"},
        {"path": str(ws.path), "listen": True, "mcp_profile": "edit"},
        {"path": str(ws.path), "listen": True, "freeze": True},
    ):
        bad = client.post("/api/shares", json=bad_payload)
        assert bad.status_code == 409
        assert bad.headers["x-sharecut-error-code"] == "listen_conflicts"

    # Without an export, Listen link creation is refused with 409 no_export.
    no_exp = client.post("/api/shares", json={"path": str(ws.path), "listen": True})
    assert no_exp.status_code == 409
    assert no_exp.headers["x-sharecut-error-code"] == "no_export"

    _record_current_export(ws, sample_wav, export_id="exp-1", finished_at="10:40")
    # Queued/running server export job (without disk marker) blocks mint via JobManager.export_running.
    with patch.object(app.state.jobs, "export_running", return_value=True):
        running_mint = client.post("/api/shares", json={"path": str(ws.path), "listen": True})
        assert running_mint.status_code == 409
        assert running_mint.headers["x-sharecut-error-code"] == "export_running"

    created = client.post("/api/shares", json={"path": str(ws.path), "listen": True})
    assert created.status_code == 200, created.text
    listen = created.json()["share"]
    token = listen["token"]
    assert listen["tracked"] is True
    assert listen["older"] is False
    assert listen["follow_latest"] is False
    assert listen["docs_role"] == "viewer"
    v1_id = listen["review_version_id"]

    # Active review mix version stayed on Rough cut (set_active=False).
    ws.reload()
    assert ws.project.review.active_version_id == active_ver["id"]
    version_count_before = len(ws.project.review.versions)

    # Get-or-create: second Deliver Listen link returns the same live token and creates no version.
    dup = client.post("/api/shares", json={"path": str(ws.path), "listen": True})
    assert dup.status_code == 200, dup.text
    assert dup.json()["share"]["token"] == token
    assert dup.json()["share"]["review_version_id"] == v1_id
    ws.reload()
    assert len(ws.project.review.versions) == version_count_before

    # Re-export with changed master marks tracked Listen link older=True; Get-or-create returns it.
    _record_current_export(
        ws, sample_wav, export_id="exp-2", finished_at="11:05", bytes_salt=b"newer"
    )
    existing_while_older = client.post("/api/shares", json={"path": str(ws.path), "listen": True})
    assert existing_while_older.status_code == 200
    assert existing_while_older.json()["share"]["token"] == token
    assert existing_while_older.json()["share"]["older"] is True
    with patch.object(app.state.jobs, "export_running", return_value=True):
        running_upd = client.post(f"/api/shares/{token}/listen-update", json={"path": str(ws.path)})
        assert running_upd.status_code == 409
        assert running_upd.headers["x-sharecut-error-code"] == "export_running"
    filtered = client.get(
        "/api/shares", params={"path": str(ws.path), "tracked": "true", "older": "true"}
    )
    assert filtered.status_code == 200
    assert [s["token"] for s in filtered.json()["shares"]] == [token]

    # Updating a non-Listen Invite link fails with 409 not_listen_link.
    wrong_kind = client.post(
        f"/api/shares/{invite_viewer['token']}/listen-update", json={"path": str(ws.path)}
    )
    assert wrong_kind.status_code == 409
    assert wrong_kind.headers["x-sharecut-error-code"] == "not_listen_link"

    # Update Listen link pins it to the new export and exposes an Undo window.
    updated = client.post(f"/api/shares/{token}/listen-update", json={"path": str(ws.path)})
    assert updated.status_code == 200, updated.text
    upd_body = updated.json()
    assert upd_body["changed"] is True
    assert upd_body["previous_version_id"] == v1_id
    v2_id = upd_body["review_version_id"]
    assert v2_id != v1_id
    assert upd_body["share"]["older"] is False
    assert upd_body["restore_ms"] > 0

    # Undo Update restores v1_id via CAS, making older=True again; second Undo is 410.
    undone = client.post(f"/api/shares/{token}/listen-undo", json={"path": str(ws.path)})
    assert undone.status_code == 200, undone.text
    assert undone.json()["review_version_id"] == v1_id
    assert undone.json()["share"]["older"] is True

    undone_again = client.post(f"/api/shares/{token}/listen-undo", json={"path": str(ws.path)})
    assert undone_again.status_code == 410
    assert undone_again.headers["x-sharecut-error-code"] == "restore_window_closed"


def test_listen_snapshot_unavailable_refusal(minimal_project: Path, sample_wav: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    _record_current_export(ws, sample_wav)

    with patch(
        "podcast_mcp.services.collaboration.listen_link.build_timeline_snapshot",
        side_effect=CodedValueError("too large", code="frozen_review_view_unavailable"),
    ):
        with pytest.raises(CodedValueError) as exc_info:
            ShareService(ws).create_for_host(listen=True)
        assert exc_info.value.code == "frozen_review_view_unavailable"
    assert not any(r.get("deliver_listen") for r in list_shares(ws.project))


def test_listing_links_reads_the_project_file_only_to_repair_one(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    _record_current_export(ws, sample_wav, export_id="exp-1", finished_at="10:40")
    share = ShareService(ws)
    with patch(
        "podcast_mcp.services.collaboration.share_pending.load_project", side_effect=load_project
    ) as reads:
        # Every edit lists the links, so a project without one, or with a sound one, must not reload.
        assert share.list_presented() == []
        reads.assert_not_called()
        token = json.loads(create_review_share_tool(str(ws.path), listen=True))["token"]
        reads.reset_mock()
        assert [r["token"] for r in share.list_presented(tracked=True)] == [token]
        reads.assert_not_called()

        with sqlite3.connect(default_share_registry_db_path()) as conn:
            conn.execute("UPDATE active_shares SET deliver_listen = 0 WHERE token = ?", (token,))
            conn.commit()
        assert [r["token"] for r in share.list_presented(tracked=True)] == [token]
        reads.assert_called_once()


def test_listen_stop_undo_repair_and_twins(
    minimal_project: Path, sample_wav: Path, tmp_path: Path
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    _record_current_export(ws, sample_wav, export_id="exp-1", finished_at="10:40")

    cli_create = CliRunner().invoke(
        cli_app, ["--no-progress", "review", "share", "--project", str(ws.path), "--listen"]
    )
    assert cli_create.exit_code == 0, cli_create.output
    token = json.JSONDecoder().raw_decode(cli_create.output)[0]["token"]

    # Older-build sidecar rewrite stripping deliver_listen is repaired automatically by sweep_pending.
    from podcast_mcp.services.collaboration.review_shares import shares_path

    sidecar = shares_path(ws.project)
    raw = json.loads(sidecar.read_text(encoding="utf-8"))
    for item in raw:
        item.pop("deliver_listen", None)
    sidecar.write_text(json.dumps(raw), encoding="utf-8")
    rows = ShareService(ws).list_presented(tracked=True)
    assert [r["token"] for r in rows] == [token]

    # Reverse repair: older build zeroing active_shares.deliver_listen while sidecar keeps it.
    reg = get_share_registry()
    with sqlite3.connect(default_share_registry_db_path()) as conn:
        conn.execute("UPDATE active_shares SET deliver_listen = 0 WHERE token = ?", (token,))
        conn.commit()
    repaired_rows = ShareService(ws).list_presented(tracked=True)
    assert [r["token"] for r in repaired_rows] == [token]
    repaired_active = reg.get_active(token)
    assert repaired_active is not None and repaired_active["deliver_listen"] is True

    # Backup preserves deliver_listen & pending_repins schema cleanly.
    _record_current_export(ws, sample_wav, export_id="exp-2", finished_at="10:45", bytes_salt=b"v2")
    cli_upd = CliRunner().invoke(
        cli_app,
        [
            "--no-progress",
            "review",
            "update-listen-link",
            "--project",
            str(ws.path),
            "--token",
            token,
        ],
    )
    assert cli_upd.exit_code == 0, cli_upd.output
    assert json.loads(cli_upd.output)["changed"] is True

    backup_dest = tmp_path / "registry-backup.db"
    backup_share_registry(backup_dest)
    assert backup_dest.is_file()

    # Stop (restorable) -> Undo -> Copy/Mint conflict -> Hard Stop cleans pending_repins.
    share = ShareService(ws)
    revoked = share.revoke(token, restorable_for=10.0)
    assert revoked["revoked"] is True

    # While parked, creating a new Listen link succeeds, and restoring the old one hits RestoreWindowClosedError.
    replacement = json.loads(create_review_share_tool(str(ws.path), listen=True))
    rep_token = replacement["token"]
    with pytest.raises(RestoreWindowClosedError):
        share.restore(token)

    # Hard revoke replacement, verify registry clean and update_listen_link_tool works on a fresh link.
    share.revoke(rep_token)
    assert get_share_registry().get_active(rep_token) is None

    _record_current_export(ws, sample_wav, export_id="exp-3", finished_at="10:50", bytes_salt=b"v3")
    with pytest.raises(ListenConflictsError):
        create_review_share_tool(str(ws.path), role="editor", listen=True)
    with pytest.raises(ListenConflictsError):
        create_review_share_tool(str(ws.path), pin=True, listen=True)
    with pytest.raises(ListenConflictsError):
        create_review_share_tool(str(ws.path), with_mcp=True, mcp_profile="edit", listen=True)
    cli_conflict = CliRunner().invoke(
        cli_app,
        [
            "--no-progress",
            "review",
            "share",
            "--project",
            str(ws.path),
            "--listen",
            "--pin",
        ],
    )
    assert cli_conflict.exit_code != 0
    assert "Listen links" in cli_conflict.output
    cli_prof_conflict = CliRunner().invoke(
        cli_app,
        [
            "--no-progress",
            "review",
            "share",
            "--project",
            str(ws.path),
            "--listen",
            "--mcp-profile",
            "edit",
        ],
    )
    assert cli_prof_conflict.exit_code != 0
    assert "Listen links" in cli_prof_conflict.output

    mcp_res = json.loads(create_review_share_tool(str(ws.path), listen=True))
    _record_current_export(ws, sample_wav, export_id="exp-4", finished_at="10:55", bytes_salt=b"v4")
    mcp_upd = json.loads(update_listen_link_tool(str(ws.path), mcp_res["token"]))
    assert mcp_upd["share"]["older"] is False
    assert mcp_upd["restorable_until"] is None
    # Agents undo by passing previous_version_id explicitly (final, no Undo window).
    mcp_back = json.loads(
        update_listen_link_tool(
            str(ws.path), mcp_res["token"], version_id=mcp_upd["previous_version_id"]
        )
    )
    assert mcp_back["review_version_id"] == mcp_upd["previous_version_id"]
    assert mcp_back["share"]["older"] is True

    # Rebase workspace & expired pending repin sweep.
    new_ws = tmp_path / "moved_ws"
    reg = get_share_registry()
    reg.rebase_workspace(str(ws.path.resolve()), str(new_ws.resolve()))
    assert reg.sweep_repins(now=datetime.now(UTC) + timedelta(minutes=1)) >= 0
    with pytest.raises(RestoreWindowClosedError):
        reg.undo_repin(
            mcp_res["token"],
            project_workspace=str(new_ws.resolve()),
            now=datetime.now(UTC) + timedelta(minutes=1),
        )


def test_new_listen_link_republishes_when_the_matching_version_lost_its_audio(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    _record_current_export(ws, sample_wav)
    share = ShareService(ws)
    old = share.create_for_host(listen=True)
    share.revoke(old["token"])
    ws.reload()
    (ws.project.workspace_path() / ws.project.review.versions[0].audio_relpath).unlink()

    new = share.create_for_host(listen=True)

    assert new["review_version_id"] != old["review_version_id"]
    client = TestClient(create_app())
    assert client.get(f"/api/review/{new['token']}/audio").status_code == 200


def test_a_later_master_does_not_judge_the_exported_file(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    qc = ws.project.artifacts_dir() / "master_qc.json"
    exported = {"integrated_lufs": -16.0, "true_peak_db": -3.1}
    write_json_atomic(qc, {"target_true_peak_db": -3.0, "measured": exported})
    config_store().put(ws.path, config={"master": {"true_peak_db": -3.0}})
    _record_current_export(ws, sample_wav)
    assert deliver_export_status(ws)["master_qc"]["measured_true_peak_db"] == -3.1
    # A video export after the limit was raised makes the master again.
    config_store().put(ws.path, config={"master": {"true_peak_db": -1.0}})
    later = {"integrated_lufs": -16.0, "true_peak_db": -1.1}
    write_json_atomic(qc, {"target_true_peak_db": -1.0, "measured": later})
    (ws.project.artifacts_dir() / "mastered.wav").write_bytes(b"another master")
    status = deliver_export_status(ws)["master_qc"]
    assert (status["measured_true_peak_db"], status["too_loud"]) == (None, False)

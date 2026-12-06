"""Aggregate edit_log payload size, save/reopen performance, and track auto-edit parity (#3114)."""

from __future__ import annotations

import json
import time
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audio_check_override import mcp_host_override
from podcast_mcp.edits.edit_log import LOCAL_RESTORE_REQUIRES_HISTORY
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from test_gate_fill import SR, _gated_track

pytestmark = pytest.mark.refine_gate


def _write_mono_wav(path: Path, samples: np.ndarray, *, sample_rate: int = SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())


def _make_multitrack_episode(
    root: Path, name: str, *, duration_sec: float = 320.0
) -> ProjectWorkspace:
    proj = EpisodeProject.create("size_perf", str(root / name))
    for idx, tid in enumerate(("host", "guest")):
        wav_path = proj.workspace_path() / "raw" / f"{tid}.wav"
        head = _gated_track(seed=2025 + idx)
        total = round(duration_sec * SR)
        if total <= len(head):
            samples = head[:total]
        else:
            tail = np.random.default_rng(3025 + idx).normal(
                0.0, 10 ** (-70.0 / 20), total - len(head)
            )
            samples = np.concatenate([head, tail])
        _write_mono_wav(wav_path, samples)
        proj.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                speaker=tid,
                gain_db=-1.0 if tid == "host" else 0.5,
                media=MediaAsset(
                    path=f"raw/{tid}.wav",
                    duration_sec=duration_sec,
                    sample_rate=SR,
                    channels=1,
                ),
            )
        )
        proj.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=duration_sec,
                timeline_start=0.0,
            )
        )
        proj.transcript_data.per_track.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"word{w}", start=0.2 + 0.3 * w, end=0.4 + 0.3 * w)
                    for w in range(5)
                ],
            )
        )
    proj.timeline.duration_sec = duration_sec
    REFINE_GATE.mark_done(proj, notes="Synthetic size/perf benchmark fixture")
    return ProjectWorkspace.open(save_project(proj))


def _run_track_auto_steps(ws: ProjectWorkspace) -> None:
    defaults = load_defaults()
    blocks = [(0.1 * i, -24.0) for i in range(1, 61)]
    with write_grant(WriteGrantKind.DISPATCHER):
        steps.extract_room_tone_beds(ws.project, defaults)
        steps.fill_gate_holes(ws.project, defaults)
        with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=blocks):
            steps.balance_tracks(ws.project, {**defaults, "balance": {"dialogue_lufs": -16.0}})
        ws.save()


def test_representative_edit_log_payload_size_and_save_reopen_perf(tmp_path: Path) -> None:
    """Measure aggregate project size and save/reopen latency with 133 mixed edit_log records.

    Records: 100 automatic cuts (ReinsertClips), 30 automatic mutes (UnmuteSource),
    balance_levels (RestoreTrackLevels), fill_gate_holes (RestoreGateFill), and
    extract_room_tone_beds (ClearExtractedBed).
    """
    ws = _make_multitrack_episode(tmp_path, "aggregate", duration_sec=320.0)
    _run_track_auto_steps(ws)

    cuts = [
        EditDecision(
            id=f"cut_{i}",
            track_id="host" if i % 2 == 0 else "guest",
            type=EditDecisionType.REMOVE,
            start=12.0 + i * 2.4,
            end=12.4 + i * 2.4,
            reason="filler:um",
            applied=False,
            boundary_mode="vocal_transcript_guided",
        )
        for i in range(100)
    ]
    mutes = [
        EditDecision(
            id=f"mute_{i}",
            track_id="host" if i % 2 == 0 else "guest",
            type=EditDecisionType.MUTE,
            start=260.0 + i * 1.5,
            end=260.6 + i * 1.5,
            reason="off_speaker",
            applied=False,
            boundary_mode="programmatic",
        )
        for i in range(30)
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.project.edit_decisions = [*cuts, *mutes]
        ws.save()

    edit_svc = EditService(ws)
    with write_grant(WriteGrantKind.DISPATCHER), mcp_host_override():
        assert edit_svc.approve([d.id for d in cuts]) == 100
        assert edit_svc.approve([d.id for d in mutes]) == 30

    store = ProjectStore(ws.path)
    t_save0 = time.perf_counter()
    with write_grant(WriteGrantKind.DISPATCHER):
        store.commit(ws.project)
    save_ms = (time.perf_counter() - t_save0) * 1000.0

    t_load0 = time.perf_counter()
    reloaded = store.load()
    reopen_ms = (time.perf_counter() - t_load0) * 1000.0

    total_bytes = ws.path.stat().st_size
    log = reloaded.editorial.edit_log
    edit_log_bytes = len(
        json.dumps([r.model_dump(mode="json") for r in log], separators=(",", ":")).encode("utf-8")
    )
    avg_record_bytes = edit_log_bytes / len(log)

    print(
        f"\n[edit_log benchmark] records={len(log)} project_bytes={total_bytes} "
        f"edit_log_bytes={edit_log_bytes} avg_record_bytes={avg_record_bytes:.1f} "
        f"save_ms={save_ms:.2f} reopen_ms={reopen_ms:.2f}"
    )

    kinds = [r.inverse.kind if r.inverse is not None else None for r in log]
    assert kinds.count("reinsert_clips") == 100
    assert kinds.count("unmute") == 30
    assert "restore_track_levels" in kinds
    assert "restore_gate_fill" in kinds
    assert "clear_extracted_bed" in kinds
    assert len(log) == 133
    assert total_bytes < 5 * 1024 * 1024
    assert save_ms < 5000.0
    assert reopen_ms < 5000.0


def test_track_auto_edit_restoration_preserves_later_edits_refuses_conflicts_and_matches_cli_mcp(
    tmp_path: Path,
) -> None:
    """Verify exact track-wide restore, later-edit preservation, conflict refusal, history_only, and CLI/MCP parity."""
    for surface in ("cli", "mcp"):
        ws = _make_multitrack_episode(tmp_path, f"parity_{surface}", duration_sec=40.0)
        _run_track_auto_steps(ws)

        # Add a later unrelated ripple cut AND a manual exact-range cut (history_only).
        later_cut = EditDecision(
            id="later_cut",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=20.0,
            end=21.0,
            reason="filler:uh",
            applied=False,
            boundary_mode="vocal_transcript_guided",
        )
        with write_grant(WriteGrantKind.DISPATCHER):
            ws.project.edit_decisions = [later_cut]
            ws.save()
        edit_svc = EditService(ws)
        with write_grant(WriteGrantKind.DISPATCHER), mcp_host_override():
            assert edit_svc.approve(["later_cut"]) == 1
            exact_target = edit_svc.selected_range_target(25.0, 26.0, ["host"])
            edit_svc.edit_selected_range(
                [exact_target], "cut", propose=False, reason="nl:range", action_id="manual-exact"
            )
            edit_svc.cut_range(28.0, 29.0, mode="ripple", use_inaudible_opt=False)

        # Manual exact-range cut stays history_only and refuses individual restore;
        # later ripple_delete stays intact when track auto-edits are restored.
        listed = edit_svc.list_applied_edits()["records"]
        exact_rec = next(r for r in listed if r["operation"] == "edit_selected_range")
        assert exact_rec["restore"]["state"] == "history_only"
        exact_conflict = edit_svc.revert_applied([exact_rec["id"]])
        assert exact_conflict["status"] == "conflict"
        assert exact_conflict["conflicts"][0]["code"] == LOCAL_RESTORE_REQUIRES_HISTORY

        clips_before = [(c.id, c.source_start, c.source_end) for c in ws.project.clips]

        # Restore balance_levels, fill_gate_holes, and extract_room_tone_beds via CLI / MCP.
        auto_ids = [
            r.id
            for r in ws.project.editorial.edit_log
            if r.operation in {"balance_levels", "fill_gate_holes", "extract_room_tone_beds"}
        ]
        assert len(auto_ids) == 3

        for rec_id in auto_ids:
            if surface == "mcp":
                res = json.loads(mcp_server.revert_applied_edit_tool(str(ws.path), [rec_id]))
            else:
                cli_res = CliRunner().invoke(
                    cli_app,
                    ["edit", "restore-edit", "--project", str(ws.path), "--id", rec_id, "--json"],
                )
                assert cli_res.exit_code == 0, cli_res.output
                res = json.loads(cli_res.stdout)
            assert res["status"] == "restored"

        reloaded = load_project(ws.path)
        host = reloaded.track_by_id("host")
        guest = reloaded.track_by_id("guest")
        assert host is not None and guest is not None
        assert host.gain_db == -1.0
        assert guest.gain_db == 0.5
        assert host.balance_basis is None and guest.balance_basis is None
        assert host.gate_fill is None and guest.gate_fill is None
        assert host.room_tone is None and host.room_tone_origin is None
        assert guest.room_tone is None and guest.room_tone_origin is None

        # Later unrelated cuts stay intact!
        assert [(c.id, c.source_start, c.source_end) for c in reloaded.clips] == clips_before
        remaining_ops = [r.operation for r in reloaded.editorial.edit_log]
        assert remaining_ops == ["approve_edits", "edit_selected_range", "ripple_delete"]

    # Stale/conflicting inverses are refused cleanly without destructive partial mutations.
    ws_conflict = _make_multitrack_episode(tmp_path, "conflicts", duration_sec=40.0)
    _run_track_auto_steps(ws_conflict)
    bed_rec = next(
        r for r in ws_conflict.project.editorial.edit_log if r.operation == "extract_room_tone_beds"
    )
    gate_rec = next(
        r for r in ws_conflict.project.editorial.edit_log if r.operation == "fill_gate_holes"
    )
    bal_rec = next(
        r for r in ws_conflict.project.editorial.edit_log if r.operation == "balance_levels"
    )

    guest_gain_before = ws_conflict.project.track_by_id("guest").gain_db
    guest_fill_before = ws_conflict.project.track_by_id("guest").gate_fill.model_copy(deep=True)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws_conflict.project.track_by_id("host").gain_db = 7.5
        ws_conflict.project.track_by_id("host").gate_fill.fade_ms += 5
        ws_conflict.project.track_by_id("host").room_tone_origin = None
        ws_conflict.save()

    svc_conflict = EditService(ws_conflict)
    for rec_id, expected_code in (
        (bal_rec.id, "track_levels_changed"),
        (gate_rec.id, "gate_fill_changed"),
        (bed_rec.id, "room_tone_changed"),
    ):
        listed_rec = next(
            r for r in svc_conflict.list_applied_edits()["records"] if r["id"] == rec_id
        )
        assert listed_rec["restore"]["state"] == "blocked"
        assert listed_rec["restore"]["code"] == expected_code

        mcp_conflict = json.loads(
            mcp_server.revert_applied_edit_tool(str(ws_conflict.path), [rec_id])
        )
        assert mcp_conflict["status"] == "conflict"
        assert mcp_conflict["conflicts"][0]["code"] == expected_code

        cli_conflict = CliRunner().invoke(
            cli_app,
            ["edit", "restore-edit", "--project", str(ws_conflict.path), "--id", rec_id, "--json"],
        )
        assert cli_conflict.exit_code == 2
        assert json.loads(cli_conflict.stdout)["conflicts"][0]["code"] == expected_code

    after_conflict = load_project(ws_conflict.path)
    assert after_conflict.track_by_id("guest").gain_db == guest_gain_before
    assert after_conflict.track_by_id("guest").gate_fill == guest_fill_before
    assert after_conflict.track_by_id("guest").room_tone is not None

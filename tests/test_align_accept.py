"""Tests for align accept gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_accept_status import (
    ALIGN_GATE,
    AlignAcceptRequiredError,
    alignment_drift_report,
    large_align_moves,
)
from podcast_mcp.edits.align_artifact import align_artifact_path
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ProjectMeta,
    Track,
    TrackRole,
)


def _proj(tmp_path: Path) -> EpisodeProject:
    p = EpisodeProject(meta=ProjectMeta(name="g", workspace_dir=str(tmp_path)))
    p.tracks.append(
        Track(
            id="a",
            label="A",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/a.wav", duration_sec=10.0),
        )
    )
    p.clips.append(
        Clip(id="c1", track_id="a", source_start=0.0, source_end=10.0, timeline_start=0.0)
    )
    return p


def test_gate_blocks_then_done(tmp_path: Path) -> None:
    p = _proj(tmp_path)
    ALIGN_GATE.mark_pending(p)
    with pytest.raises(AlignAcceptRequiredError):
        ALIGN_GATE.require_or_waive_unattended(
            p, defaults={"align": {"accept": {"mode": "require"}}}
        )
    ALIGN_GATE.mark_done(p, notes="ok")
    assert ALIGN_GATE.is_clear(p)
    summary = ALIGN_GATE.require_or_waive_unattended(
        p, defaults={"align": {"accept": {"mode": "require"}}}
    )
    assert "done" in summary


def test_unattended_waives(tmp_path: Path) -> None:
    p = _proj(tmp_path)
    ALIGN_GATE.mark_pending(p)
    summary = ALIGN_GATE.require_or_waive_unattended(
        p,
        defaults={
            "align": {"accept": {"mode": "waive_unattended"}},
            "_pipeline_unattended": True,
        },
    )
    assert "waived" in summary
    assert ALIGN_GATE.is_clear(p)


def test_fingerprint_stale_after_clip_move(tmp_path: Path) -> None:
    p = _proj(tmp_path)
    ALIGN_GATE.mark_done(p)
    assert ALIGN_GATE.is_clear(p)
    p.clips[0].timeline_start = 5.0
    assert not ALIGN_GATE.is_clear(p)
    ALIGN_GATE.mark_waived(p, reason="recheck")
    assert ALIGN_GATE.is_clear(p)


def test_skip_single_track_clears_require_gate(tmp_path: Path) -> None:
    from podcast_mcp.pipeline import steps

    p = _proj(tmp_path)
    p.ensure_dirs()
    summary = steps.align_tracks(p, {})
    assert "skipped" in (summary or "")
    assert ALIGN_GATE.is_clear(p)
    out = steps.require_align_accept(p, {"align": {"accept": {"mode": "require"}}})
    assert "done" in out


def test_corrupt_status_raises(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _proj(tmp_path)
    p.ensure_dirs()
    path = ALIGN_GATE.path(p)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        ALIGN_GATE.load(p)


def test_status_report_uses_workspace_relative_paths(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _proj(tmp_path)
    p.ensure_dirs()
    ALIGN_GATE.mark_pending(p)
    report = ALIGN_GATE.report(p, defaults=load_defaults())
    assert not Path(report["path"]).is_absolute()
    assert report["path"].replace("\\", "/").startswith("artifacts/")


def test_align_accept_service_reloads_before_stamp(tmp_path: Path) -> None:
    from podcast_mcp.models import save_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import AlignAcceptService

    p = _proj(tmp_path)
    p.ensure_dirs()
    proj_path = tmp_path / "episode.sharecut"
    save_project(p, proj_path)
    ws = ProjectWorkspace.open(proj_path)
    svc = AlignAcceptService(ws)
    payload = svc.mark_done(notes="ok", source="cli")
    assert payload["status"] == "done"
    assert ALIGN_GATE.is_clear(ws.project)


def test_align_mode_off_and_invalid_defaults(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _proj(tmp_path)
    assert ALIGN_GATE.mode({"align": {"accept": {"mode": "nope"}}}) == "waive_unattended"
    assert ALIGN_GATE.require_or_waive_unattended(
        p, defaults={"align": {"accept": {"mode": "off"}}}
    ).startswith("skipped")
    ALIGN_GATE.mark_done(p)
    p.clips[0].timeline_start = 3.0
    report = ALIGN_GATE.report(p, defaults=load_defaults())
    assert report["stale"] is True
    assert report["status"] == "pending"


def test_waive_requires_reason_and_corrupt_artifact(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _proj(tmp_path)
    p.ensure_dirs()
    with pytest.raises(ValueError, match="reason"):
        ALIGN_GATE.mark_waived(p, reason="  ")
    artifact = p.artifacts_dir() / "alignment" / "conversation_align.json"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("{bad", encoding="utf-8")
    report = ALIGN_GATE.report(p, defaults=load_defaults())
    assert report["plans"] == []


def test_align_accept_service_status_brief_waive(tmp_path: Path) -> None:
    from podcast_mcp.models import save_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import AlignAcceptService

    p = _proj(tmp_path)
    p.ensure_dirs()
    proj_path = tmp_path / "episode.sharecut"
    save_project(p, proj_path)
    ws = ProjectWorkspace.open(proj_path)
    svc = AlignAcceptService(ws)
    ALIGN_GATE.mark_pending(ws.project)
    ws.save()
    status = svc.status()
    assert status["status"] == "pending"
    brief = svc.brief()
    assert "clips" in brief
    waived = svc.waive(reason="lab", source="cli")
    assert waived["status"] == "waived"


def test_align_cli_and_mcp_tools(tmp_path: Path) -> None:
    import json

    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app
    from podcast_mcp.mcp import server as mcp_server
    from podcast_mcp.models import load_project, save_project

    p = _proj(tmp_path)
    p.ensure_dirs()
    proj_path = tmp_path / "episode.sharecut"
    ALIGN_GATE.mark_pending(p)
    save_project(p, proj_path)

    runner = CliRunner()
    assert runner.invoke(app, ["align", "status", "--project", str(proj_path)]).exit_code == 0
    assert runner.invoke(app, ["align", "brief", "--project", str(proj_path)]).exit_code == 0
    done = runner.invoke(app, ["align", "done", "--project", str(proj_path), "--notes", "ok"])
    assert done.exit_code == 0

    pending = load_project(proj_path)
    ALIGN_GATE.mark_pending(pending)
    save_project(pending, proj_path)
    waived = runner.invoke(app, ["align", "waive", "--project", str(proj_path), "--reason", "skip"])
    assert waived.exit_code == 0

    pending = load_project(proj_path)
    ALIGN_GATE.mark_pending(pending)
    save_project(pending, proj_path)
    assert json.loads(mcp_server.align_status_tool(str(proj_path)))["status"] == "pending"
    assert "clips" in json.loads(mcp_server.align_brief_tool(str(proj_path)))
    assert json.loads(mcp_server.align_done_tool(str(proj_path), notes="ok"))["status"] == "done"

    pending = load_project(proj_path)
    ALIGN_GATE.mark_pending(pending)
    save_project(pending, proj_path)
    assert (
        json.loads(mcp_server.align_waive_tool(str(proj_path), reason="mcp"))["status"] == "waived"
    )


def test_atomic_json_unreadable_and_workspace_relpath_fallback(tmp_path: Path) -> None:
    from podcast_mcp.util.atomic_json import load_json_object
    from podcast_mcp.util.workspace_paths import workspace_relpath

    p = _proj(tmp_path)
    folder = tmp_path / "not-a-file"
    folder.mkdir()
    with pytest.raises(ValueError, match="unreadable"):
        load_json_object(folder)
    outside = Path("/tmp/podcast-mcp-outside.json")
    assert workspace_relpath(p, outside) == str(outside)


def test_cli_pipeline_run_realign_passes_config(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app
    from podcast_mcp.services.pipeline import PipelineRunResult, PipelineService

    seen: list[dict | None] = []

    def fake_run(self, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(kwargs.get("config"))
        return PipelineRunResult(last_step="done", steps=[])

    monkeypatch.setattr(PipelineService, "run", fake_run)
    proj = _proj(tmp_path)
    path = tmp_path / "episode.sharecut"
    from podcast_mcp.models.episode import save_project

    save_project(proj, path)
    runner = CliRunner()
    assert (
        runner.invoke(app, ["pipeline", "run", "--project", str(path), "--realign"]).exit_code == 0
    )
    assert runner.invoke(app, ["pipeline", "run", "--project", str(path)]).exit_code == 0
    assert seen == [{"align": {"realign": True}}, None]


def _write_plans(p: EpisodeProject, offset: float, method: str = "bleed") -> None:
    from podcast_mcp.edits.align_artifact import write_alignment_artifact
    from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan

    write_alignment_artifact(
        p,
        AlignResult(
            plans=[
                ClipAlignPlan(track_id="host", clip_id="c0", offset_sec=0.0, method="reference"),
                ClipAlignPlan(track_id="guest", clip_id="c1", offset_sec=offset, method=method),
            ],
            reference_track_id="host",
        ),
    )


def test_unattended_refuses_to_waive_large_move(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _proj(tmp_path)
    _write_plans(p, -35.6)
    ALIGN_GATE.mark_pending(p)
    with pytest.raises(AlignAcceptRequiredError, match="will not auto-waive") as exc:
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
    assert "guest" in str(exc.value)
    assert (ALIGN_GATE.load(p) or {})["status"] == "pending"


def test_unattended_waives_small_move(tmp_path: Path) -> None:
    p = _proj(tmp_path)
    _write_plans(p, 0.4)
    ALIGN_GATE.mark_pending(p)
    assert (
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
        == "waived (unattended)"
    )


def test_status_report_lists_large_moves(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _proj(tmp_path)
    _write_plans(p, 7.0)
    report = ALIGN_GATE.report(p, defaults=load_defaults())
    assert report["large_move_sec"] == 1.0
    assert [m["track_id"] for m in report["large_moves"]] == ["guest"]


def _two_track(tmp_path: Path, guest_start: float = 35.6) -> EpisodeProject:
    p = EpisodeProject(meta=ProjectMeta(name="g2", workspace_dir=str(tmp_path)))
    for tid in ("host", "guest"):
        p.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=100.0),
            )
        )
        p.clips.append(
            Clip(
                id=f"clip_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=100.0,
                timeline_start=guest_start if tid == "guest" else 0.0,
            )
        )
    return p


def _write_two_track_plans(p: EpisodeProject, method: str = "bleed", offset: float = 35.6) -> None:
    from podcast_mcp.edits.align_artifact import write_alignment_artifact
    from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan

    write_alignment_artifact(
        p,
        AlignResult(
            plans=[
                ClipAlignPlan(
                    track_id="host", clip_id="clip_host", offset_sec=0.0, method="reference"
                ),
                ClipAlignPlan(
                    track_id="guest", clip_id="clip_guest", offset_sec=offset, method=method
                ),
            ],
            reference_track_id="host",
        ),
    )


def test_drift_report_unchecked_without_artifact(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import alignment_drift_report

    report = alignment_drift_report(_two_track(tmp_path), defaults=load_defaults())
    assert report["checked"] is False
    assert report["issues"] == []


def test_drift_report_issue_when_waived_unattended(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE, alignment_drift_report

    p = _two_track(tmp_path)
    _write_two_track_plans(p)
    ALIGN_GATE.write(p, status="waived", source="unattended")
    report = alignment_drift_report(p, defaults=load_defaults())
    assert report["checked"] is True
    assert len(report["issues"]) == 1
    assert "guest" in report["issues"][0]
    assert "waived by unattended" in report["issues"][0]


def test_drift_report_clear_when_done(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import alignment_drift_report

    p = _two_track(tmp_path)
    _write_two_track_plans(p)
    ALIGN_GATE.mark_done(p)
    report = alignment_drift_report(p, defaults=load_defaults())
    assert report["issues"] == []
    assert report["accepted"] is True
    assert report["tracks"]["guest"] == pytest.approx(35.6, abs=0.01)


@pytest.mark.parametrize("method", ["hold", "manual"])
def test_drift_report_skips_locked_tracks(tmp_path: Path, method: str) -> None:
    from podcast_mcp.edits.align_accept_status import alignment_drift_report

    p = _two_track(tmp_path)
    _write_two_track_plans(p, method=method)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []


def test_drift_report_warning_when_mode_off(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import alignment_drift_report

    p = _two_track(tmp_path)
    _write_two_track_plans(p)
    report = alignment_drift_report(p, defaults={"align": {"accept": {"mode": "off"}}})
    assert report["issues"] == []
    assert len(report["warnings"]) == 1


def test_write_export_qc_reports_alignment_issue(tmp_path: Path) -> None:
    from podcast_mcp.pipeline import steps

    p = _two_track(tmp_path)
    _write_two_track_plans(p)
    ALIGN_GATE.mark_pending(p)
    qc = steps.write_export_qc(p, defaults=load_defaults())
    assert qc["alignment"]["checked"] is True
    assert any("off the reference clock" in i for i in qc["issues"])
    assert qc["ok"] is False


def _write_unconfirmed(p: EpisodeProject, candidate: float, *, clip_id: str = "c1") -> None:
    from podcast_mcp.edits.align_artifact import write_alignment_artifact
    from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan

    write_alignment_artifact(
        p,
        AlignResult(
            plans=[
                ClipAlignPlan(track_id="host", clip_id="c0", offset_sec=0.0, method="reference"),
                ClipAlignPlan(
                    track_id="guest",
                    clip_id=clip_id,
                    offset_sec=0.0,
                    method="unconfirmed_hold",
                    candidate_offset_sec=candidate,
                    acoustic_confirmed=False,
                ),
            ],
            reference_track_id="host",
        ),
    )


def test_unattended_refuses_to_waive_unconfirmed_hold(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _proj(tmp_path)
    _write_unconfirmed(p, 40.0)
    ALIGN_GATE.mark_pending(p)
    with pytest.raises(AlignAcceptRequiredError, match=r"guest \+40\.00s \(unconfirmed_hold\)"):
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
    assert (ALIGN_GATE.load(p) or {})["status"] == "pending"


def test_status_report_lists_unconfirmed_hold(tmp_path: Path) -> None:
    p = _proj(tmp_path)
    _write_unconfirmed(p, 40.0)
    assert [m["method"] for m in ALIGN_GATE.report(p, defaults=load_defaults())["large_moves"]] == [
        "unconfirmed_hold"
    ]


@pytest.mark.parametrize("method", ["hold", "manual"])
def test_large_align_moves_ignores_locked(method: str) -> None:
    assert large_align_moves([{"method": method, "offset_sec": 5.0}], threshold=1.0) == []


def test_unreadable_artifact_blocks_unattended_and_fails_qc(tmp_path: Path) -> None:
    p = _two_track(tmp_path)
    path = align_artifact_path(p)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bad", encoding="utf-8")
    ALIGN_GATE.mark_pending(p)
    with pytest.raises(AlignAcceptRequiredError, match="unreadable"):
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
    report = alignment_drift_report(p, defaults=load_defaults())
    assert report["checked"] is False
    assert any("unreadable" in i for i in report["issues"])
    off = alignment_drift_report(p, defaults={"align": {"accept": {"mode": "off"}}})
    assert off["warnings"]


def test_status_report_uses_artifact_threshold(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_artifact import write_alignment_artifact
    from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan

    p = _proj(tmp_path)
    write_alignment_artifact(
        p,
        AlignResult(
            plans=[
                ClipAlignPlan(track_id="host", clip_id="c0", offset_sec=0.0, method="reference"),
                ClipAlignPlan(track_id="guest", clip_id="c1", offset_sec=2.0, method="bleed"),
            ],
            reference_track_id="host",
            large_move_sec=3.0,
        ),
    )
    report = ALIGN_GATE.report(p, defaults=load_defaults())
    assert report["large_move_sec"] == 3.0
    assert report["large_moves"] == []


def test_drift_report_locked_exemption_is_per_clip(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_artifact import write_alignment_artifact
    from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan

    p = _two_track(tmp_path, guest_start=0.0)
    p.clips = [c for c in p.clips if c.track_id != "guest"] + [
        Clip(id="g1", track_id="guest", source_start=0, source_end=50, timeline_start=0),
        Clip(id="g2", track_id="guest", source_start=50, source_end=100, timeline_start=85.6),
    ]
    write_alignment_artifact(
        p,
        AlignResult(
            plans=[
                ClipAlignPlan(
                    track_id="host", clip_id="clip_host", offset_sec=0.0, method="reference"
                ),
                ClipAlignPlan(track_id="guest", clip_id="g1", offset_sec=0.0, method="hold"),
                ClipAlignPlan(track_id="guest", clip_id="g2", offset_sec=35.6, method="bleed"),
            ],
            reference_track_id="host",
        ),
    )
    ALIGN_GATE.mark_pending(p)
    assert len(alignment_drift_report(p, defaults=load_defaults())["issues"]) == 1


def test_drift_report_flags_held_track_moved_after_align(tmp_path: Path) -> None:
    p = _two_track(tmp_path, guest_start=0.0)
    _write_two_track_plans(p, method="hold", offset=0.0)
    ALIGN_GATE.mark_pending(p)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []
    next(c for c in p.clips if c.track_id == "guest").timeline_start = 35.6
    assert len(alignment_drift_report(p, defaults=load_defaults())["issues"]) == 1


def test_drift_report_flags_manual_track_moved_after_align(tmp_path: Path) -> None:
    p = _two_track(tmp_path, guest_start=3.0)
    _write_two_track_plans(p, method="manual", offset=3.0)
    ALIGN_GATE.mark_pending(p)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []
    next(c for c in p.clips if c.track_id == "guest").timeline_start = 20.0
    assert len(alignment_drift_report(p, defaults=load_defaults())["issues"]) == 1


def test_drift_report_ignores_reference_track_local_punch_hole(tmp_path: Path) -> None:
    """A locked, aligned project with a reference-side punch hole passes export QC (#771).

    ``host`` (reference) cut the same content as ``guest`` but left an extra 1s
    silence hole at the seam (a track-local punch: no ripple). Both tracks land
    on the same post-cut offset, so a person's original 0-offset lock still
    holds; QC must not read the reference's own hole as guest drift.
    """
    from podcast_mcp.edits.align_artifact import write_alignment_artifact
    from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan

    p = _two_track(tmp_path, guest_start=0.0)
    p.clips = [
        Clip(id="h1", track_id="host", source_start=0, source_end=50, timeline_start=0),
        # 1s timeline gap [50, 51): host's own punch hole, no ripple.
        Clip(id="h2", track_id="host", source_start=91, source_end=150, timeline_start=51),
        Clip(id="g1", track_id="guest", source_start=0, source_end=50, timeline_start=0),
        Clip(id="g2", track_id="guest", source_start=90, source_end=150, timeline_start=50),
    ]
    write_alignment_artifact(
        p,
        AlignResult(
            plans=[
                ClipAlignPlan(track_id="host", clip_id="h1", offset_sec=0.0, method="reference"),
                ClipAlignPlan(track_id="guest", clip_id="g1", offset_sec=0.0, method="hold"),
                ClipAlignPlan(track_id="guest", clip_id="g2", offset_sec=0.0, method="hold"),
            ],
            reference_track_id="host",
        ),
    )
    ALIGN_GATE.mark_pending(p)
    report = alignment_drift_report(p, defaults=load_defaults())
    assert report["issues"] == []
    assert report["tracks"]["guest"] == pytest.approx(0.0)


def test_drift_report_says_accept_is_stale(tmp_path: Path) -> None:
    p = _two_track(tmp_path)
    _write_two_track_plans(p)
    ALIGN_GATE.mark_done(p)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []
    next(c for c in p.clips if c.track_id == "guest").timeline_start = 20.0
    issues = alignment_drift_report(p, defaults=load_defaults())["issues"]
    assert len(issues) == 1
    assert "accept is stale" in issues[0]
    assert "was not accepted" not in issues[0]


def test_drift_report_flags_unconfirmed_hold_until_done(tmp_path: Path) -> None:
    from podcast_mcp.pipeline import steps

    p = _two_track(tmp_path, guest_start=0.0)
    _write_unconfirmed(p, 40.0, clip_id="clip_guest")
    ALIGN_GATE.mark_pending(p)
    issues = alignment_drift_report(p, defaults=load_defaults())["issues"]
    assert len(issues) == 1
    assert "unconfirmed +40.0s" in issues[0]
    assert steps.write_export_qc(p, defaults=load_defaults())["ok"] is False
    ALIGN_GATE.mark_done(p)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []


@pytest.mark.parametrize(("status", "source"), [("done", "agent"), ("waived", "unattended")])
def test_unconfirmed_hold_counts_any_accept_but_a_runs_own_waiver(
    tmp_path: Path, status: str, source: str
) -> None:
    p = _two_track(tmp_path, guest_start=0.0)
    if source == "unattended":  # a waiver from before the candidate appeared
        ALIGN_GATE.write(p, status=status, source=source)
        _write_unconfirmed(p, 40.0, clip_id="clip_guest")
    else:
        _write_unconfirmed(p, 40.0, clip_id="clip_guest")
        ALIGN_GATE.write(p, status=status, source=source)

    issues = alignment_drift_report(p, defaults=load_defaults())["issues"]

    assert len(issues) == (0 if status == "done" else 1)
    assert not any("person" in issue for issue in issues)


def test_unattended_small_moves_pass_export_qc(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _two_track(tmp_path, guest_start=0.4)
    _write_two_track_plans(p, offset=0.4)
    ALIGN_GATE.mark_pending(p)
    assert (
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
        == "waived (unattended)"
    )
    status = ALIGN_GATE.load(p) or {}
    assert "accepted_drift" not in status
    assert status.get("accepted_plan_digest")
    assert ALIGN_GATE.is_clear(p)
    assert ALIGN_GATE.report(p, defaults=load_defaults())["status"] == "waived"
    assert (
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
        == "waived (fingerprint ok)"
    )
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []


@pytest.mark.parametrize("corrupt", [False, True])
def test_accepted_artifact_missing_or_unreadable_fails_closed(
    tmp_path: Path, corrupt: bool
) -> None:
    from podcast_mcp.pipeline import steps

    p = _two_track(tmp_path, guest_start=0.0)
    _write_two_track_plans(p, method="weak_hold", offset=0.0)
    ALIGN_GATE.mark_done(p)
    artifact = align_artifact_path(p)
    if corrupt:
        artifact.write_text("{invalid", encoding="utf-8")
    else:
        artifact.unlink()
    assert not ALIGN_GATE.is_clear(p)
    assert ALIGN_GATE.report(p, defaults=load_defaults())["stale"] is True
    with pytest.raises(AlignAcceptRequiredError, match="artifact"):
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
    report = alignment_drift_report(p, defaults=load_defaults())
    assert len(report["issues"]) == 1
    assert "artifact" in report["issues"][0]
    assert steps.write_export_qc(p, defaults=load_defaults())["ok"] is False


def test_unattended_gate_stops_on_kept_placement_drift(tmp_path: Path) -> None:
    p = _two_track(tmp_path, guest_start=3.0)
    _write_two_track_plans(p, method="weak_hold", offset=0.0)
    ALIGN_GATE.mark_pending(p)
    with pytest.raises(AlignAcceptRequiredError, match=r"guest 3\.00s off the reference"):
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())


def test_gui_fail_message_keeps_align_gate_listing(tmp_path: Path) -> None:
    from podcast_mcp.services.jobs.job import short_fail_message

    p = _proj(tmp_path)
    _write_plans(p, -35.6)
    ALIGN_GATE.mark_pending(p)
    with pytest.raises(AlignAcceptRequiredError) as exc:
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
    shown = short_fail_message(str(exc.value)) or ""
    assert "guest -35.60s (bleed)" in shown
    assert shown.startswith("Unattended run will not auto-waive")


def _split_all(p: EpisodeProject, track_id: str, at: float) -> None:
    from podcast_mcp.engines.clips_ops import split_clip_at

    clip = next(c for c in p.clips if c.track_id == track_id)
    p.clips = [c for c in p.clips if c.id != clip.id] + list(
        split_clip_at(clip, at, defaults=load_defaults())
    )


def test_drift_report_locked_exemption_survives_split(tmp_path: Path) -> None:
    p = _two_track(tmp_path)
    _write_two_track_plans(p, method="manual")
    ALIGN_GATE.mark_pending(p)
    _split_all(p, "guest", 60.0)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []
    next(c for c in p.clips if c.track_id == "guest").timeline_start += 10.0
    assert len(alignment_drift_report(p, defaults=load_defaults())["issues"]) == 1


def test_drift_report_manual_exemption_on_later_reference_clip(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_artifact import write_alignment_artifact
    from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan

    p = _two_track(tmp_path, guest_start=120.0)
    p.clips = [c for c in p.clips if c.track_id != "host"] + [
        Clip(id="h1", track_id="host", source_start=0, source_end=100, timeline_start=0),
        Clip(id="h2", track_id="host", source_start=0, source_end=100, timeline_start=100),
    ]
    write_alignment_artifact(
        p,
        AlignResult(
            plans=[
                ClipAlignPlan(track_id="host", clip_id="h1", offset_sec=0.0, method="reference"),
                ClipAlignPlan(track_id="host", clip_id="h2", offset_sec=0.0, method="reference"),
                ClipAlignPlan(
                    track_id="guest", clip_id="clip_guest", offset_sec=20.0, method="manual"
                ),
            ],
            reference_track_id="host",
        ),
    )
    ALIGN_GATE.mark_pending(p)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []
    next(c for c in p.clips if c.track_id == "guest").timeline_start = 140.0
    assert len(alignment_drift_report(p, defaults=load_defaults())["issues"]) == 1


def test_mark_align_done_records_accepted_drift(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE

    p = _two_track(tmp_path)
    _write_two_track_plans(p)
    ALIGN_GATE.mark_done(p)
    rows = (ALIGN_GATE.load(p) or {})["accepted_drift"]
    assert [(r["track_id"], r["clip_id"]) for r in rows] == [("guest", "clip_guest")]
    assert rows[0]["rel_drift_sec"] == pytest.approx(-35.6)
    ALIGN_GATE.mark_waived(p, reason="listened")
    assert len((ALIGN_GATE.load(p) or {})["accepted_drift"]) == 1
    ALIGN_GATE.mark_waived(p, reason="unattended pipeline", source="unattended")
    assert "accepted_drift" not in (ALIGN_GATE.load(p) or {})


def test_drift_report_stale_accept_keeps_unmoved_clips(tmp_path: Path) -> None:
    p = _two_track(tmp_path)
    _write_two_track_plans(p)
    ALIGN_GATE.mark_done(p)
    _split_all(p, "host", 50.0)
    _split_all(p, "guest", 50.0)
    report = alignment_drift_report(p, defaults=load_defaults())
    assert report["accepted"] is False
    assert report["issues"] == []
    next(c for c in p.clips if c.track_id == "guest").timeline_start += 10.0
    issues = alignment_drift_report(p, defaults=load_defaults())["issues"]
    assert len(issues) == 1
    assert "accept is stale" in issues[0]


def test_drift_report_stale_accept_keeps_accepted_unconfirmed_hold(tmp_path: Path) -> None:
    p = _two_track(tmp_path, guest_start=0.0)
    _write_unconfirmed(p, 40.0, clip_id="clip_guest")
    ALIGN_GATE.mark_done(p)
    _split_all(p, "guest", 50.0)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []


def test_new_unconfirmed_candidate_after_stale_accept_blocks_export(tmp_path: Path) -> None:
    from podcast_mcp.pipeline import steps

    p = _two_track(tmp_path, guest_start=0.0)
    _write_two_track_plans(p, method="weak_hold", offset=0.0)
    ALIGN_GATE.mark_done(p)
    _write_unconfirmed(p, 40.0, clip_id="clip_guest")
    assert ALIGN_GATE.is_clear(p) is False
    assert ALIGN_GATE.report(p, defaults=load_defaults())["stale"] is True
    with pytest.raises(AlignAcceptRequiredError, match="unconfirmed_hold"):
        ALIGN_GATE.require_or_waive_unattended(p, unattended=True, defaults=load_defaults())
    issues = alignment_drift_report(p, defaults=load_defaults())["issues"]
    assert len(issues) == 1
    assert "unconfirmed +40.0s" in issues[0]
    assert steps.write_export_qc(p, defaults=load_defaults())["ok"] is False


def test_legacy_clips_do_not_borrow_other_clip_acceptance(tmp_path: Path) -> None:
    p = _two_track(tmp_path, guest_start=20.0)
    first = next(c for c in p.clips if c.track_id == "guest")
    first.id = "first"
    first.source_end = 50.0
    _write_two_track_plans(p, method="manual", offset=20.0)
    ALIGN_GATE.mark_done(p)
    p.clips.append(
        Clip(id="second", track_id="guest", source_start=10.0, source_end=40.0, timeline_start=30.0)
    )
    issues = alignment_drift_report(p, defaults=load_defaults())["issues"]
    assert len(issues) == 1
    assert "accept is stale" in issues[0]


def test_legacy_split_inheritance_requires_unique_missing_parent() -> None:
    from podcast_mcp.edits.align_accept_status import _index_placement_rows, _placement_rows

    child = Clip(
        id="child", track_id="guest", source_start=10.0, source_end=40.0, timeline_start=30.0
    )
    rows = [
        {"clip_id": name, "source_id": None, "source_start": 0.0, "source_end": 50.0}
        for name in ("parent-a", "parent-b")
    ]
    by_id, by_source = _index_placement_rows(rows)
    assert _placement_rows(by_id, by_source, child, set()) == []
    assert _placement_rows(by_id, by_source, child, {"parent-b"}) == [rows[0]]


def test_accepted_many_split_clips_skip_row_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import align_accept_status as status

    p = _two_track(tmp_path, guest_start=20.0)
    p.clips = [c for c in p.clips if c.track_id == "host"] + [
        Clip(
            id=f"g{i}",
            track_id="guest",
            source_start=float(i),
            source_end=float(i + 1),
            timeline_start=float(i + 20),
        )
        for i in range(100)
    ]
    _write_two_track_plans(p)
    ALIGN_GATE.mark_done(p)

    def unexpected(*_args: object) -> None:
        raise AssertionError("accepted alignment should not scan placement rows")

    monkeypatch.setattr(status, "_placement_rows", unexpected)
    assert alignment_drift_report(p, defaults=load_defaults())["issues"] == []

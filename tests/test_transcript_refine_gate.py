"""Transcript refine hard-gate unit tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.review_gate import ReviewSource, ShareSource
from podcast_mcp.edits.transcript_precorrect import run_precorrect_transcript
from podcast_mcp.edits.transcript_refine_status import (
    REFINE_GATE,
    TranscriptRefineRequiredError,
    reviewed_transcript_fingerprint,
)
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    EditMode,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.pipeline.runner import PipelineRunner
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, TranscriptService
from podcast_mcp.services.media.transcript_refine import (
    TranscriptGateMovedError,
    TranscriptRefineService,
)
from podcast_mcp.services.pipeline.service import PipelineService

LAB_CASE = Path(__file__).parent / "fixtures" / "lab_tighten" / "caleb_um_pause"


def _lab_case(tmp_path: Path) -> ProjectWorkspace:
    shutil.copytree(LAB_CASE, tmp_path / "episode")
    return ProjectWorkspace.open(tmp_path / "episode" / "episode.sharecut")


def _with_words(minimal_project: Path) -> object:
    proj = load_project(minimal_project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.2),
                TranscriptWord(text="world", start=0.3, end=0.5),
            ],
        )
    ]
    save_project(proj, minimal_project)
    return load_project(minimal_project)


@pytest.mark.refine_gate
def test_precorrect_apply_resets_refine_pending(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_done(proj, notes="prior")
    assert REFINE_GATE.is_clear(proj)
    run_precorrect_transcript(proj, dry_run=False, defaults=load_defaults())
    report = REFINE_GATE.report(proj, defaults=load_defaults())
    assert report["status"] == "pending"
    assert not report["clear"]
    assert not Path(report["path"]).is_absolute()


@pytest.mark.refine_gate
def test_fingerprint_stale_after_text_change(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_done(proj, notes="done")
    assert REFINE_GATE.is_clear(proj)
    proj.transcripts[0].words[0].text = "hola"
    assert not REFINE_GATE.is_clear(proj)
    report = REFINE_GATE.report(proj, defaults=load_defaults())
    assert report["status"] == "pending"
    assert report["stale"] is True


@pytest.mark.refine_gate
def test_suppression_flag_change_keeps_waiver_clear(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_waived(proj, reason="host accepted", source="user")
    proj.transcripts[0].words[0].suppressed = True
    proj.transcripts[0].words[1].audibility_status = "inaudible"
    assert REFINE_GATE.report(proj, defaults=load_defaults())["clear"] is True


@pytest.mark.refine_gate
def test_waiver_survives_approving_a_tighten_cut(tmp_path):
    ws = _lab_case(tmp_path)
    refine = TranscriptRefineService(ws)
    refine.waive(reason="host accepted the transcript", source="user")
    PipelineService(ws).run(
        only_step="analyze_fillers_pauses", config={"tighten": {"enabled": True}}
    )
    pending = {e.reason.split(":")[0]: e.id for e in ws.project.edit_decisions if not e.applied}
    assert sorted(pending) == ["filler", "pause"]
    edits = EditService(ws)

    assert edits.approve([pending["filler"]]) == 1
    assert "Um." not in [w.text for w in ws.project.transcript_for_track("caleb").words]
    assert refine.status()["clear"] is True
    authored_fades = [
        (clip.track_id, clip.source_start, clip.fade_in_ms)
        for clip in ws.project.clips
        if clip.fade_in_ms > 0
    ]
    assert len(authored_fades) == 3
    assert edits.approve([pending["pause"]]) == 1
    assert refine.status()["clear"] is True
    assert all(
        fade in [(clip.track_id, clip.source_start, clip.fade_in_ms) for clip in ws.project.clips]
        for fade in authored_fades
    )


@pytest.mark.refine_gate
def test_waiver_survives_premix_render(tmp_path):
    ws = _lab_case(tmp_path)
    refine = TranscriptRefineService(ws)
    refine.waive(reason="host accepted the transcript", source="user")

    def suppressed() -> int:
        return sum(w.suppressed for tr in ws.project.transcripts for w in tr.words)

    assert suppressed() == 0
    assert PipelineService(ws).render_preview()["ok"] is True
    assert suppressed() == 4
    assert refine.status()["clear"] is True


@pytest.mark.refine_gate
def test_word_correction_stales_waiver(tmp_path):
    ws = _lab_case(tmp_path)
    refine = TranscriptRefineService(ws)
    refine.waive(reason="host accepted the transcript", source="user")

    TranscriptService(ws).correct_word("caleb", 0, "Its", expected_text="It's")

    status = refine.status()
    assert (status["clear"], status["stale"]) == (False, True)
    with pytest.raises(TranscriptRefineRequiredError):
        EditService(ws).propose_tighten()


@pytest.mark.refine_gate
def test_require_step_fails_interactive_pending(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    defaults = {"analysis": {"transcript_refine": {"mode": "waive_unattended"}}}
    with pytest.raises(TranscriptRefineRequiredError):
        steps.require_transcript_refine(proj, defaults)


@pytest.mark.refine_gate
def test_require_step_auto_waives_unattended(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    defaults = {
        "analysis": {"transcript_refine": {"mode": "waive_unattended"}},
        "_pipeline_unattended": True,
    }
    summary = steps.require_transcript_refine(proj, defaults)
    assert summary == "waived (unattended)"
    assert REFINE_GATE.is_clear(proj)


@pytest.mark.refine_gate
def test_require_step_passes_when_done(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_done(proj, notes="ok")
    defaults = {"analysis": {"transcript_refine": {"mode": "require"}}}
    summary = steps.require_transcript_refine(proj, defaults)
    assert "done" in summary


@pytest.mark.refine_gate
def test_require_mode_always_blocks_even_unattended(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    defaults = {
        "analysis": {"transcript_refine": {"mode": "require"}},
        "_pipeline_unattended": True,
    }
    with pytest.raises(TranscriptRefineRequiredError):
        REFINE_GATE.require_or_waive_unattended(proj, defaults=defaults, unattended=True)


@pytest.mark.refine_gate
def test_mode_off_skips(minimal_project):
    proj = _with_words(minimal_project)
    defaults = {"analysis": {"transcript_refine": {"mode": "off"}}}
    assert steps.require_transcript_refine(proj, defaults).startswith("skipped")
    REFINE_GATE.assert_clear(proj, defaults=defaults)


@pytest.mark.refine_gate
def test_edit_service_blocked_when_pending(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(TranscriptRefineRequiredError):
        EditService(ws).propose_tighten()


@pytest.mark.refine_gate
def test_edit_service_allowed_when_done(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_done(proj)
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    EditService(ws).propose_tighten()


@pytest.mark.refine_gate
def test_focus_step_blocked_when_pending(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    defaults = {
        "analysis": {"transcript_refine": {"mode": "require"}},
        "focus": {"enabled": False},
    }
    with pytest.raises(TranscriptRefineRequiredError):
        steps.analyze_focus_cuts(proj, defaults)


@pytest.mark.refine_gate
def test_runner_unattended_flag_waives(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    runner = PipelineRunner(
        defaults={"analysis": {"transcript_refine": {"mode": "waive_unattended"}}}
    )
    run = runner.run(proj, only_step="require_transcript_refine", unattended=True)
    assert run.steps[0].status == "ok"
    assert "waived" in (run.steps[0].message or "")


@pytest.mark.refine_gate
def test_cli_service_done_waive_brief(minimal_project):
    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = TranscriptRefineService(ws)
    brief = svc.brief()
    assert "status" in brief
    assert brief["word_counts"]["host"] == 2
    done = svc.mark_done(notes="episode pass", source="cli")
    assert done["status"] == "done"
    assert svc.status()["clear"] is True
    REFINE_GATE.mark_pending(ws.project)
    waived = svc.waive(reason="fixture", source="cli")
    assert waived["status"] == "waived"


@pytest.mark.refine_gate
def test_waive_requires_reason(minimal_project):
    proj = _with_words(minimal_project)
    with pytest.raises(ValueError, match="reason"):
        REFINE_GATE.mark_waived(proj, reason="  ")


@pytest.mark.refine_gate
def test_mcp_refine_tools(tmp_path):
    path = mcp_server.episode_create(str(tmp_path / "refine_ws"))
    proj = load_project(Path(path))
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hi", start=0.0, end=0.1)],
        )
    ]
    REFINE_GATE.mark_pending(proj)
    save_project(proj, Path(path))
    status = json.loads(mcp_server.transcript_refine_status_tool(path))
    assert status["status"] == "pending"
    brief = json.loads(mcp_server.transcript_refine_brief_tool(path))
    assert "deferred_queue_count" in brief
    done = json.loads(mcp_server.transcript_refine_done_tool(path, notes="ok"))
    assert done["status"] == "done"
    clear = json.loads(mcp_server.transcript_refine_status_tool(path))
    assert clear["clear"] is True

    proj2 = load_project(Path(path))
    REFINE_GATE.mark_pending(proj2)
    save_project(proj2, Path(path))
    waived = json.loads(mcp_server.transcript_refine_waive_tool(path, reason="test waive"))
    assert waived["status"] == "waived"
    assert reviewed_transcript_fingerprint(load_project(Path(path)))


@pytest.mark.refine_gate
def test_invalid_mode_defaults_to_waive_unattended(minimal_project):
    assert REFINE_GATE.mode({"analysis": {"transcript_refine": {"mode": "nope"}}}) == (
        "waive_unattended"
    )


@pytest.mark.refine_gate
def test_is_unattended_env(monkeypatch, minimal_project):
    from podcast_mcp.edits.pipeline_unattended import is_unattended

    monkeypatch.delenv("PODCAST_BATCH", raising=False)
    assert is_unattended(defaults=load_defaults()) is False
    monkeypatch.setenv("PODCAST_BATCH", "1")
    assert is_unattended(defaults=load_defaults()) is True


@pytest.mark.refine_gate
def test_load_status_corrupt_and_non_dict(minimal_project):
    proj = _with_words(minimal_project)
    path = REFINE_GATE.path(proj)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        REFINE_GATE.load(proj)
    path.write_text("[1,2]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        REFINE_GATE.load(proj)


@pytest.mark.refine_gate
def test_brief_reads_precorrect_report_and_low_conf(minimal_project):
    from podcast_mcp.edits.transcript_refine_status import build_refine_brief

    proj = _with_words(minimal_project)
    proj.transcripts[0].words[0].confidence = 0.2
    proj.transcripts[0].words[1].suppressed = True
    proj.transcripts[0].words[0].suspect_hallucination = True
    proj.transcripts[0].words[1].suspect_hallucination = True
    art = proj.artifacts_dir()
    art.mkdir(parents=True, exist_ok=True)
    (art / "transcript_precorrect_report.json").write_text(
        json.dumps(
            {
                "deferred_queue": [{"kind": "low_similarity"}],
                "garble_hits": [{"text": "x"}],
            }
        ),
        encoding="utf-8",
    )
    (art / "transcript_precorrect_report.json").write_text(
        "{bad",
        encoding="utf-8",
    )
    brief_bad = build_refine_brief(proj, defaults=load_defaults())
    assert brief_bad["deferred_queue_count"] == 0
    (art / "transcript_precorrect_report.json").write_text(
        json.dumps(
            {
                "deferred_queue": [{"kind": "low_similarity"}],
                "garble_hits": [{"text": "x"}],
            }
        ),
        encoding="utf-8",
    )
    brief = build_refine_brief(proj, defaults=load_defaults())
    assert brief["deferred_queue_count"] == 1
    assert brief["garble_hits_count"] == 1
    assert brief["low_confidence_open_words"] == 1
    assert brief["suspect_hallucination_open_words"] == 1
    assert brief["suspect_hallucination_sample"][0]["word_index"] == 0


@pytest.mark.refine_gate
def test_brief_suspect_sample_rows_carry_text_source(minimal_project):
    from podcast_mcp.edits.transcript_refine_status import build_refine_brief
    from podcast_mcp.models import TranscriptWord

    proj = _with_words(minimal_project)
    proj.transcripts[0].words = [
        TranscriptWord(text="a", start=0.0, end=1.0, suspect_hallucination=True),
        TranscriptWord(
            text="b",
            start=1.0,
            end=2.0,
            suspect_hallucination=True,
            text_source="person",
        ),
    ]
    brief = build_refine_brief(proj, defaults=load_defaults())
    assert [row["text_source"] for row in brief["suspect_hallucination_sample"]] == [
        "asr",
        "person",
    ]


@pytest.mark.refine_gate
def test_brief_limits_suspect_record_materialization(minimal_project, monkeypatch):
    from podcast_mcp.edits import transcript_correct
    from podcast_mcp.edits.transcript_refine_status import build_refine_brief
    from podcast_mcp.models import TranscriptWord

    proj = _with_words(minimal_project)
    proj.transcripts[0].words = [
        TranscriptWord(text=str(i), start=float(i), end=float(i + 1), suspect_hallucination=True)
        for i in range(25)
    ]
    original = transcript_correct.transcript_word_record
    called = []

    def record(transcript, index):
        called.append(index)
        return original(transcript, index)

    monkeypatch.setattr(transcript_correct, "transcript_word_record", record)
    brief = build_refine_brief(proj, defaults=load_defaults())
    assert brief["suspect_hallucination_open_words"] == 25
    assert len(brief["suspect_hallucination_sample"]) == 10
    assert called == list(range(10))


@pytest.mark.refine_gate
def test_service_assert_clear_and_cli(minimal_project):
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app

    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(TranscriptRefineRequiredError):
        REFINE_GATE.assert_clear(ws.project, defaults=load_defaults())
    runner = CliRunner()
    assert (
        runner.invoke(
            app, ["transcript", "refine-status", "--project", str(minimal_project)]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app, ["transcript", "refine-brief", "--project", str(minimal_project)]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "transcript",
                "refine-done",
                "--project",
                str(minimal_project),
                "--notes",
                "ok",
            ],
        ).exit_code
        == 0
    )
    p = load_project(minimal_project)
    REFINE_GATE.mark_pending(p)
    save_project(p, minimal_project)
    assert (
        runner.invoke(
            app,
            [
                "transcript",
                "refine-waive",
                "--project",
                str(minimal_project),
                "--reason",
                "batch",
            ],
        ).exit_code
        == 0
    )
    p2 = load_project(minimal_project)
    REFINE_GATE.mark_pending(p2)
    save_project(p2, minimal_project)
    assert (
        runner.invoke(
            app,
            [
                "pipeline",
                "run",
                "--project",
                str(minimal_project),
                "--only",
                "require_transcript_refine",
                "--unattended",
            ],
        ).exit_code
        == 0
    )


@pytest.mark.refine_gate
def test_ripple_delete_pending_refine_prints_clean_error_not_traceback(minimal_project):
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app

    proj = _with_words(minimal_project)
    REFINE_GATE.mark_pending(proj)
    save_project(proj, minimal_project)
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "edit",
            "ripple-delete",
            "--project",
            str(minimal_project),
            "--start",
            "0.0",
            "--end",
            "0.1",
        ],
    )
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert result.stderr.startswith("Error: ")
    assert "Transcript refine is required" in result.stderr
    assert "PODCAST_DEBUG=1" in result.stderr


@pytest.mark.refine_gate
@pytest.mark.parametrize("clearance", ["done", "waived"])
def test_no_word_ripples_preserve_refine_clearance_after_reopen(
    minimal_project, ten_second_silence_wav, clearance
):
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    proj = _with_words(minimal_project)
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10),
        )
    ]
    proj.timeline.clips = [
        Clip(id="c", track_id="host", source_start=0, source_end=10, timeline_start=0)
    ]
    (proj.workspace_path() / "raw" / "host.wav").write_bytes(ten_second_silence_wav.read_bytes())
    if clearance == "done":
        REFINE_GATE.mark_done(proj, notes="reviewed")
    else:
        REFINE_GATE.mark_waived(proj, reason="structural edit")
    for word in proj.transcripts[0].words:
        word.start += 3
        word.end += 3
    fingerprint = reviewed_transcript_fingerprint(proj)
    save_project(proj, minimal_project)
    EditService(ProjectWorkspace.open(minimal_project)).cut_range(
        1, 2, use_inaudible_opt=False, mode=EditMode.RIPPLE, track_ids=["host"]
    )
    reopened = ProjectWorkspace.open(minimal_project)
    assert reviewed_transcript_fingerprint(reopened.project) == fingerprint
    assert REFINE_GATE.report(reopened.project, defaults=load_defaults())["clear"] is True
    assert REFINE_GATE.load(reopened.project)["status"] == clearance
    EditService(reopened).cut_range(
        0.6, 1.6, use_inaudible_opt=False, mode=EditMode.RIPPLE, track_ids=["host"]
    )
    again = load_project(minimal_project)
    assert reviewed_transcript_fingerprint(again) == fingerprint
    assert REFINE_GATE.is_clear(again)
    assert [word.text for word in again.transcripts[0].words] == ["hello", "world"]

    from podcast_mcp.engines.session_timeline import SessionTimeline, word_source_span

    word = again.transcripts[0].words[0]
    mapped = SessionTimeline(again).map_source_span("host", *word_source_span(word.start, word.end))
    assert mapped[0][0] == pytest.approx(1.0)


@pytest.mark.refine_gate
@pytest.mark.parametrize("clearance", ["done", "waived"])
def test_word_removing_ripple_keeps_refine_clearance_after_reopen(
    minimal_project, ten_second_silence_wav, clearance
):
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    proj = _with_words(minimal_project)
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10),
        )
    ]
    proj.timeline.clips = [
        Clip(id="c", track_id="host", source_start=0, source_end=10, timeline_start=0)
    ]
    (proj.workspace_path() / "raw" / "host.wav").write_bytes(ten_second_silence_wav.read_bytes())
    if clearance == "done":
        REFINE_GATE.mark_done(proj, notes="reviewed")
    else:
        REFINE_GATE.mark_waived(proj, reason="structural edit")
    save_project(proj, minimal_project)
    EditService(ProjectWorkspace.open(minimal_project)).cut_range(
        0, 0.25, use_inaudible_opt=False, mode=EditMode.RIPPLE, track_ids=["host"]
    )
    reopened = ProjectWorkspace.open(minimal_project)
    assert [word.text for word in reopened.project.transcripts[0].words] == ["world"]
    assert REFINE_GATE.report(reopened.project, defaults=load_defaults())["clear"] is True
    EditService(reopened).cut_range(
        1, 2, use_inaudible_opt=False, mode=EditMode.RIPPLE, track_ids=["host"]
    )
    assert REFINE_GATE.load(reopened.project)["status"] == clearance


@pytest.mark.refine_gate
def test_one_unsure_line_for_list_brief_and_status(minimal_project):
    from podcast_mcp.edits.transcript_correct import list_low_confidence
    from podcast_mcp.edits.transcript_refine_status import build_refine_brief

    assert load_defaults()["analysis"]["unsure_word_confidence"] == 0.7
    proj = load_project(minimal_project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=0.0, end=0.1, confidence=0.6),
                TranscriptWord(text="b", start=0.1, end=0.2, confidence=0.69),
                TranscriptWord(text="c", start=0.2, end=0.3, confidence=0.7),
                TranscriptWord(text="d", start=0.3, end=0.4),
                TranscriptWord(text="e", start=0.4, end=0.5, confidence=0.1, suppressed=True),
            ],
        )
    ]
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    assert len(list_low_confidence(proj, 0.7)) == 2
    assert build_refine_brief(proj, load_defaults())["low_confidence_open_words"] == 2
    status = TranscriptRefineService(ProjectWorkspace.open(minimal_project)).gate_status()
    assert status["low_confidence_words"] == 2
    assert status["low_confidence_threshold"] == 0.7


@pytest.mark.refine_gate
def test_gate_status_key_order_is_the_gate_report_then_the_unsure_word_pair(minimal_project):
    _with_words(minimal_project)
    svc = TranscriptRefineService(ProjectWorkspace.open(minimal_project))
    gate_keys = list(REFINE_GATE.report(svc.ws.project, defaults=load_defaults()))
    assert list(svc.gate_status()) == [
        *gate_keys,
        "low_confidence_words",
        "low_confidence_threshold",
    ]
    assert list(svc.mark_checked()) == list(svc.gate_status())


@pytest.mark.refine_gate
def test_mark_checked_is_idempotent_and_beats_a_waiver(minimal_project):
    _with_words(minimal_project)
    svc = TranscriptRefineService(ProjectWorkspace.open(minimal_project))
    assert svc.gate_status()["status"] == "pending"

    first = svc.mark_checked()
    assert (first["status"], first["clear"], first["source"]) == ("done", True, "user")
    again = svc.mark_checked(notes="ignored on repeat")
    assert again["updated_at"] == first["updated_at"]
    assert again["notes"] == ""

    svc.waive(reason="Approved after listening in Review", source="user")
    waived = svc.gate_status()
    assert (waived["status"], waived["notes"]) == ("waived", "Approved after listening in Review")
    redone = svc.mark_checked()
    assert redone["status"] == "done"
    assert redone["notes"] == ""


@pytest.mark.refine_gate
def test_mark_checked_after_a_text_change_checks_again(minimal_project):
    _with_words(minimal_project)
    svc = TranscriptRefineService(ProjectWorkspace.open(minimal_project))
    first = svc.mark_checked()
    TranscriptService(ProjectWorkspace.open(minimal_project)).correct_word(
        "host", 0, "hola", expected_text="hello"
    )
    stale = svc.gate_status()
    assert (stale["status"], stale["stale"]) == ("pending", True)
    again = svc.mark_checked()
    assert again["status"] == "done"
    assert again["updated_at"] != first["updated_at"]


_NON_USER_REOPEN_SOURCES: tuple[ReviewSource, ...] = (
    "agent",
    "cli",
    "mcp",
    "unattended",
    ShareSource("share:cool-guest-token"),
)


@pytest.mark.refine_gate
@pytest.mark.parametrize("status", ["done", "waived"])
@pytest.mark.parametrize("source", _NON_USER_REOPEN_SOURCES)
def test_reopen_refuses_non_user_stamps(minimal_project, status: str, source: ReviewSource) -> None:
    _with_words(minimal_project)
    svc = TranscriptRefineService(ProjectWorkspace.open(minimal_project))
    if status == "done":
        svc.mark_done(notes="reviewed", source=source)
    else:
        svc.waive(reason="waived elsewhere", source=source)
    sidecar = REFINE_GATE.path(svc.ws.project)
    before_bytes = sidecar.read_bytes()
    before_record = REFINE_GATE.load(svc.ws.project)
    assert before_record is not None

    with pytest.raises(TranscriptGateMovedError, match="Nothing was undone"):
        svc.reopen(
            expected_status=status,
            expected_updated_at=str(before_record["updated_at"]),
        )

    assert sidecar.read_bytes() == before_bytes
    assert REFINE_GATE.load(svc.ws.project) == before_record
    assert svc.gate_status()["clear"] is True


@pytest.mark.refine_gate
@pytest.mark.parametrize("status", ["done", "waived"])
def test_reopen_accepts_user_stamps(minimal_project, status: str) -> None:
    _with_words(minimal_project)
    svc = TranscriptRefineService(ProjectWorkspace.open(minimal_project))
    if status == "done":
        stamped = svc.mark_checked(source="user")
    else:
        stamped = svc.waive(reason="Cut anyway", source="user")

    reopened = svc.reopen(
        expected_status=status,
        expected_updated_at=str(stamped["updated_at"]),
    )

    assert (reopened["status"], reopened["clear"]) == ("pending", False)


@pytest.mark.refine_gate
def test_reviewed_transcript_fingerprint_memo_parity_and_invalidation(
    minimal_project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models import ArchivedTranscriptWord, Transcript, TranscriptWord
    from podcast_mcp.models.words_revision import set_words

    def naive_fingerprint(project) -> str:
        import json

        from podcast_mcp.util.hashing import short_digest

        tracks = []
        for tr in sorted(project.transcripts, key=lambda t: (t.track_id, t.source_id or "")):
            ordered = [
                *tr.active_words_with_ordinals(),
                *((a.ordinal, a.word) for a in tr.archived_words),
            ]
            ordered.sort(key=lambda item: item[0])
            tracks.append((tr.track_id, tr.source_id, [w.text for _, w in ordered]))
        return short_digest(json.dumps(tracks, ensure_ascii=False, separators=(",", ":")))

    proj = load_project(minimal_project)
    words = [TranscriptWord(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.3) for i in range(8)]
    proj.transcripts = [Transcript(track_id="host", words=words)]

    active_calls = 0
    orig_active = Transcript.active_words_with_ordinals

    def spy_active(self: Transcript):
        nonlocal active_calls
        active_calls += 1
        return orig_active(self)

    monkeypatch.setattr(Transcript, "active_words_with_ordinals", spy_active)

    first = reviewed_transcript_fingerprint(proj)
    assert first == naive_fingerprint(proj)
    assert active_calls == 1  # only naive_fingerprint called it

    # Second call uses O(1) words memo.
    assert reviewed_transcript_fingerprint(proj) == first
    assert active_calls == 1

    # Archiving + set_words keeps digest invariant and avoids active_words_with_ordinals.
    tr = proj.transcripts[0]
    tr.archived_words.extend(
        [
            ArchivedTranscriptWord(ordinal=5, word=words[5]),
            ArchivedTranscriptWord(ordinal=1, word=words[1]),
        ]
    )
    set_words(tr, [w for i, w in enumerate(words) if i not in (1, 5)])
    assert reviewed_transcript_fingerprint(proj) == first
    assert active_calls == 1

    # Word text mutation invalidates cleanly.
    tr.words[0].text = "edited"
    assert reviewed_transcript_fingerprint(proj) != first
    assert reviewed_transcript_fingerprint(proj) == naive_fingerprint(proj)

    # Word reorder invalidates cleanly.
    set_words(tr, list(reversed(tr.words)))
    assert reviewed_transcript_fingerprint(proj) == naive_fingerprint(proj)

    # Adding a track invalidates cleanly.
    proj.transcripts.append(
        Transcript(track_id="guest", words=[TranscriptWord(text="yo", start=0.0, end=0.5)])
    )
    assert reviewed_transcript_fingerprint(proj) == naive_fingerprint(proj)

    # Non-contiguous gapped ordinals match naive digest byte-for-byte.
    proj.transcripts[0].archived_words.append(ArchivedTranscriptWord(ordinal=99, word=words[2]))
    assert reviewed_transcript_fingerprint(proj) == naive_fingerprint(proj)

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import click
import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.history import history_app
from podcast_mcp.cli.main import app
from podcast_mcp.cli.speaker import speaker_app
from podcast_mcp.cli.transcript_cmd import transcript_app
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.merge import ConflictAdvice, ProjectMergeConflict
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.document.history import HistoryRerenderError
from podcast_mcp.services.pipeline import AudioExportResult

runner = CliRunner()


def _init_project(tmp_path):
    ws = tmp_path / "ep"
    runner.invoke(app, ["episode", "init", "--dir", str(ws), "--name", "cli-test"])
    return ws / "episode.sharecut"


def _edit(project, title):
    with write_grant(WriteGrantKind.DISPATCHER):
        TimelineService(ProjectWorkspace.open(project)).add_chapter(
            float(len(load_project(project).chapters) + 1), title
        )


def test_history_snapshot_save_shows_in_list(tmp_path):
    project = _init_project(tmp_path)
    saved = runner.invoke(
        history_app,
        ["snapshot", "save", "--project", str(project), "--name", "Before the cuts"],
    )
    assert saved.exit_code == 0, saved.output
    listing = runner.invoke(history_app, ["list", "--project", str(project)])
    assert listing.exit_code == 0
    assert "Before the cuts" in listing.stdout
    clash = runner.invoke(
        history_app,
        ["snapshot", "save", "--project", str(project), "--name", "before THE cuts"],
    )
    assert clash.exit_code == 1


def test_history_restore_unknown_step(tmp_path):
    project = _init_project(tmp_path)
    result = runner.invoke(
        history_app,
        ["restore", "--project", str(project), "--step", "missing"],
    )
    assert result.exit_code == 1


def test_history_restore_goes_back_and_undo_returns(tmp_path):
    project = _init_project(tmp_path)
    first = load_project(project).history.entries[0].id
    _edit(project, "one")
    went_back = runner.invoke(history_app, ["restore", "--project", str(project), "--step", first])
    assert went_back.exit_code == 0, went_back.output
    assert went_back.stdout.startswith("Went back to ")
    assert load_project(project).chapters == []
    undo = runner.invoke(app, ["undo", "--project", str(project)])
    assert undo.exit_code == 0, undo.output
    assert [c.title for c in load_project(project).chapters] == ["one"]
    again = runner.invoke(history_app, ["restore", "--project", str(project), "--step", first])
    assert again.exit_code == 0
    same = runner.invoke(history_app, ["restore", "--project", str(project), "--step", first])
    assert same.exit_code == 1
    assert "history_already_here" in same.stderr


def test_history_restore_needs_one_target(tmp_path):
    project = _init_project(tmp_path)
    result = runner.invoke(history_app, ["restore", "--project", str(project)])
    assert result.exit_code == 2


def test_history_diff_cli(tmp_path):
    project = _init_project(tmp_path)
    _edit(project, "a")
    result = runner.invoke(history_app, ["diff", "--project", str(project)])
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert "diff" in data


@pytest.mark.parametrize(
    ("cli", "argv", "method"),
    [
        (app, ["undo"], "undo"),
        (app, ["redo"], "redo"),
    ],
)
@pytest.mark.parametrize(
    "error",
    [
        ProjectMergeConflict(
            ["tracks[host].gain_db"],
            advice=ConflictAdvice(retry="re-render the preview instead of repeating it"),
        ),
        HistoryRerenderError("re-render the preview instead of repeating it"),
    ],
)
def test_history_move_rerender_failure_prints_the_advice(tmp_path, cli, argv, method, error):
    project = _init_project(tmp_path)
    with patch("podcast_mcp.services.document_sync.handlers.history.HistoryService") as svc:
        getattr(svc.return_value, method).side_effect = error
        result = runner.invoke(cli, [*argv, "--project", str(project), "--rerender"])
    assert result.exit_code == 1
    assert "re-render the preview instead of repeating it" in result.stderr
    assert "Traceback" not in result.output


def test_history_undo_redo_status(tmp_path):
    project = _init_project(tmp_path)
    _edit(project, "one")
    undo = runner.invoke(app, ["undo", "--project", str(project)])
    assert undo.exit_code == 0
    redo = runner.invoke(app, ["redo", "--project", str(project)])
    assert redo.exit_code == 0
    status = runner.invoke(app, ["history-status", "--project", str(project)])
    assert status.exit_code == 0
    data = json.loads(status.stdout)
    assert "cursor" in data


def test_speaker_doctor_cli():
    result = runner.invoke(speaker_app, ["doctor"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert "available_backends" in data


def test_speaker_profiles_cli(tmp_path):
    project = _init_project(tmp_path)
    result = runner.invoke(speaker_app, ["profiles", "--project", str(project)])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == []


def test_speaker_enroll_score_compare_cli(tmp_path, sample_wav):
    project = _init_project(tmp_path)
    from podcast_mcp.models import (
        Clip,
        MediaAsset,
        Track,
        TrackRole,
        Transcript,
        TranscriptWord,
        load_project,
        save_project,
    )

    proj = load_project(project)
    (proj.workspace_path() / "raw").mkdir(exist_ok=True)
    (proj.workspace_path() / "raw" / "host.wav").write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hi", start=0.1, end=0.4, confidence=0.9)],
        )
    ]
    save_project(proj, project)
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.enroll",
        return_value={"enrolled": [], "backend": "mock"},
    ):
        enroll = runner.invoke(
            speaker_app,
            ["enroll", "--project", str(project), "--track", "host"],
        )
    assert enroll.exit_code == 0
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.score",
        return_value={"best_track_id": "host"},
    ):
        score = runner.invoke(
            speaker_app,
            ["score", "--project", str(project), "--track", "host", "--start", "0", "--end", "1"],
        )
    assert score.exit_code == 0
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.compare_pair",
        return_value={"same_speaker_likely": True},
    ):
        compare = runner.invoke(
            speaker_app,
            [
                "compare",
                "--project",
                str(project),
                "--start",
                "0",
                "--end",
                "1",
                "--track-a",
                "host",
                "--start-a",
                "0",
                "--end-a",
                "1",
                "--track-b",
                "host",
                "--start-b",
                "1",
                "--end-b",
                "2",
            ],
        )
    assert compare.exit_code == 0
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.compare_window",
        return_value={"tracks": []},
    ):
        window_cmp = runner.invoke(
            speaker_app,
            ["compare", "--project", str(project), "--start", "0", "--end", "1"],
        )
    assert window_cmp.exit_code == 0
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.label",
        return_value={"labeled": 0},
    ):
        label = runner.invoke(
            speaker_app,
            [
                "label",
                "--project",
                str(project),
                "--track",
                "host",
                "--start",
                "0",
                "--end",
                "1",
            ],
        )
    assert label.exit_code == 0
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.set_expected_speaker_count",
        return_value={"expected_speaker_count": 2},
    ):
        count = runner.invoke(
            speaker_app,
            ["set-speaker-count", "--project", str(project), "--speakers", "2"],
        )
    assert count.exit_code == 0
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.gate_track",
        return_value={"words_would_suppress": 1, "words_suppressed": 0},
    ):
        gate = runner.invoke(
            speaker_app,
            ["gate-track", "--project", str(project), "--track", "host"],
        )
    assert gate.exit_code == 0
    assert json.loads(gate.stdout)["words_would_suppress"] == 1
    with patch(
        "podcast_mcp.cli.speaker.SpeakerService.attribute",
        return_value={"attributions_would_change": 3, "attributions_changed": 0},
    ):
        attr = runner.invoke(
            speaker_app,
            ["attribute", "--project", str(project)],
        )
    assert attr.exit_code == 0
    assert json.loads(attr.stdout)["attributions_would_change"] == 3


def test_transcript_export_srt_vtt(tmp_path):
    project = _init_project(tmp_path)
    proj = load_project(project)
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="Subtitle line",
            )
        ]
    )
    save_project(proj, project)
    srt = runner.invoke(
        transcript_app,
        ["export", "--format", "srt", "--project", str(project)],
    )
    assert srt.exit_code == 0
    assert srt.stdout.strip().endswith(".srt")
    vtt = runner.invoke(
        transcript_app,
        ["export", "--format", "vtt", "--project", str(project)],
    )
    assert vtt.exit_code == 0


def test_transcript_export_srt_caption_limit_options(tmp_path):
    project = _init_project(tmp_path)
    proj = load_project(project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=w, start=i * 0.5, end=i * 0.5 + 0.4)
                for i, w in enumerate(["one", "two", "three", "four", "five", "six."])
            ],
        )
    ]
    save_project(proj, project)
    result = runner.invoke(
        transcript_app,
        [
            "export",
            "--format",
            "srt",
            "--project",
            str(project),
            "--max-duration-sec",
            "100",
            "--max-chars-per-line",
            "8",
            "--max-lines",
            "1",
        ],
    )
    assert result.exit_code == 0
    from pathlib import Path

    text = Path(result.stdout.strip()).read_text(encoding="utf-8")
    for block in text.strip().split("\n\n"):
        line = block.splitlines()[2]
        assert len(line) <= 8


def test_transcript_export_srt_rejects_non_positive_max_duration_sec(tmp_path):
    project = _init_project(tmp_path)
    result = runner.invoke(
        transcript_app,
        ["export", "--format", "srt", "--project", str(project), "--max-duration-sec", "0"],
    )
    assert result.exit_code == 2
    assert "--max-duration-sec" in click.unstyle(result.output)


def test_transcript_export_rejects_max_lines_below_one(tmp_path):
    project = _init_project(tmp_path)
    result = runner.invoke(
        transcript_app,
        ["export", "--format", "vtt", "--project", str(project), "--max-lines", "0"],
    )
    assert result.exit_code == 2
    assert "--max-lines" in click.unstyle(result.output)


def test_transcript_export_srt_rejects_bad_captions_yaml_as_domain_error(tmp_path, monkeypatch):
    """An invalid ``export.captions`` value in the pipeline defaults yaml (not a CLI
    flag) is a domain error: exit 1, not the CLI usage exit 2 (#790)."""
    project = _init_project(tmp_path)
    cfg = tmp_path / "pipeline.yaml"
    cfg.write_text("export:\n  captions:\n    max_lines: 0\n", encoding="utf-8")
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(cfg))
    result = runner.invoke(
        app, ["transcript", "export", "--format", "srt", "--project", str(project)]
    )
    assert result.exit_code == 1
    assert "export.captions.max_lines must be >= 1" in click.unstyle(result.output)


def test_transcript_export_srt_rejects_max_duration_sec_below_configured_min(tmp_path):
    """``--max-duration-sec`` below the (untouched) default ``min_duration_sec`` is
    still the user's flag being wrong: a CLI usage error (exit 2) naming the flag they
    passed, not a domain error about a yaml key they never set (#816)."""
    project = _init_project(tmp_path)
    result = runner.invoke(
        transcript_app,
        ["export", "--format", "srt", "--project", str(project), "--max-duration-sec", "0.5"],
    )
    assert result.exit_code == 2
    output = click.unstyle(result.output)
    assert "--max-duration-sec" in output
    assert "min_duration_sec" in output


def test_transcript_context_show_and_set(tmp_path):
    project = _init_project(tmp_path)
    show = runner.invoke(
        transcript_app,
        ["context", "show", "--project", str(project)],
    )
    assert show.exit_code == 0
    set_ctx = runner.invoke(
        transcript_app,
        [
            "context",
            "set",
            "--project",
            str(project),
            "--show-title",
            "Demo Show",
            "--term",
            "Puro Pinché",
        ],
    )
    assert set_ctx.exit_code == 0
    assert "transcript_context.yaml" in set_ctx.stdout


def test_transcript_precorrect_dry_run(tmp_path):
    project = _init_project(tmp_path)
    with patch(
        "podcast_mcp.cli.transcript_cmd.TranscriptPrecorrectService.precorrect",
        return_value={"applied": 0, "deferred_queue": []},
    ):
        result = runner.invoke(
            transcript_app,
            ["precorrect", "--project", str(project), "--dry-run"],
        )
    assert result.exit_code == 0
    assert "applied" in result.stdout


def test_pipeline_export_audio_cli(tmp_path, sample_wav):
    project = _init_project(tmp_path)
    with patch("podcast_mcp.cli.pipeline.PipelineService.export_audio") as export:
        export.return_value = AudioExportResult([tmp_path / "out.mp3"], None)
        result = runner.invoke(
            app,
            [
                "pipeline",
                "export-audio",
                "--project",
                str(project),
                "--formats",
                '[{"ext":"mp3"}]',
            ],
        )
    assert result.exit_code == 0
    assert "out.mp3" in result.stdout


def test_e2e_project_path_env_override(tmp_path, monkeypatch):
    from e2e_fixture import e2e_project_path

    ws = tmp_path / "custom"
    ws.mkdir()
    project = ws / "episode.sharecut"
    project.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PODCAST_E2E_PROJECT", str(ws))
    assert e2e_project_path() == project.resolve()

    monkeypatch.setenv("PODCAST_E2E_PROJECT", str(project))
    assert e2e_project_path() == project.resolve()


def _seed_cli_transcript(project):
    from podcast_mcp.models import Transcript, TranscriptWord

    proj = load_project(project)
    proj.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="teh", start=0.0, end=0.5)])
    ]
    save_project(proj, project)


def test_transcript_correct_expected_text_guard(tmp_path):
    project = _init_project(tmp_path)
    _seed_cli_transcript(project)
    base = [
        "correct",
        "--project",
        str(project),
        "--track",
        "host",
        "--word-index",
        "0",
        "--text",
        "the",
    ]
    stale = runner.invoke(transcript_app, [*base, "--expected-text", "tea"])
    assert stale.exit_code == 1
    assert "changed since you read it" in stale.output
    assert load_project(project).transcripts[0].words[0].text == "teh"
    ok = runner.invoke(transcript_app, [*base, "--expected-text", "teh"])
    assert ok.exit_code == 0
    assert "Corrected." in ok.output
    assert load_project(project).transcripts[0].words[0].text == "the"


def test_transcript_context_set_marks_existing_transcript_stale(tmp_path):
    from podcast_mcp.models import Transcript
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    project = _init_project(tmp_path)
    proj = load_project(project)
    proj.transcripts = [Transcript(track_id="host", words=[])]
    save_project(proj, project)
    result = runner.invoke(
        transcript_app,
        ["context", "set", "--project", str(project), "--term", "Kaczynski"],
    )
    assert result.exit_code == 0
    vocabulary = TranscriptPrecorrectService(ProjectWorkspace.open(project)).get_vocabulary()
    assert vocabulary["terms"] == ["Kaczynski"]
    assert vocabulary["needs_retranscription"] is True


def test_transcript_context_set_reports_prompt_limit_without_traceback(tmp_path):
    project = _init_project(tmp_path)
    args = ["context", "set", "--project", str(project)]
    for index in range(5):
        args += ["--term", str(index) + "a" * 99]
    result = runner.invoke(transcript_app, args)
    assert result.exit_code == 2
    assert not isinstance(result.exception, ValueError)


def test_transcript_context_set_reports_busy_lock(tmp_path, monkeypatch):
    from podcast_mcp.services.media.transcript_precorrect import TranscriptContextBusyError

    project = _init_project(tmp_path)

    def busy(self, **_kwargs):
        raise TranscriptContextBusyError("Transcript context is busy; retry")

    monkeypatch.setattr(
        "podcast_mcp.services.media.transcript_precorrect.TranscriptPrecorrectService.update_context",
        busy,
    )
    result = runner.invoke(
        transcript_app, ["context", "set", "--project", str(project), "--term", "A"]
    )
    assert result.exit_code == 1
    assert "busy" in result.output
    assert "/artifacts" not in result.output


def test_pipeline_run_force_sets_run_only_overwrite(tmp_path, sample_wav):
    project = _init_project(tmp_path)
    from podcast_mcp.services.pipeline import PipelineRunResult

    with patch(
        "podcast_mcp.cli.pipeline.PipelineService.run",
        return_value=PipelineRunResult(last_step="done", steps=[]),
    ) as run:
        assert runner.invoke(app, ["pipeline", "run", "--project", str(project)]).exit_code == 0
        assert run.call_args.kwargs["config"] is None
        result = runner.invoke(app, ["pipeline", "run", "--project", str(project), "--force"])
    assert result.exit_code == 0
    assert run.call_args.kwargs["config"]["transcribe"]["overwrite"] is True


def test_pipeline_run_retime_words_sets_run_only_flag(tmp_path, sample_wav):
    project = _init_project(tmp_path)
    from podcast_mcp.services.pipeline import PipelineRunResult

    with patch(
        "podcast_mcp.cli.pipeline.PipelineService.run",
        return_value=PipelineRunResult(last_step="done", steps=[]),
    ) as run:
        result = runner.invoke(
            app, ["pipeline", "run", "--project", str(project), "--retime-words"]
        )
    assert result.exit_code == 0
    assert run.call_args.kwargs["config"]["transcribe"]["retime_words"] is True
    assert run.call_args.kwargs["config"]["transcribe"]["forced_alignment"]["enabled"] is True


def test_pipeline_run_rejects_force_with_retime_words(tmp_path, sample_wav):
    project = _init_project(tmp_path)

    with patch("podcast_mcp.cli.pipeline.PipelineService.run") as run:
        result = runner.invoke(
            app,
            ["pipeline", "run", "--project", str(project), "--force", "--retime-words"],
        )
    assert result.exit_code == 2
    run.assert_not_called()
    assert "force" in result.output


def test_transcript_context_vocabulary_parity_remove_and_file(tmp_path):
    project = _init_project(tmp_path)
    initial = runner.invoke(
        transcript_app,
        ["context", "set", "--project", str(project), "--guest-name", "Ada", "--term", "Old"],
    )
    assert initial.exit_code == 0
    context = tmp_path / "context.yaml"
    context.write_text("terms: [File]\nshow_title: Show\n")
    result = runner.invoke(
        transcript_app,
        [
            "context",
            "set",
            "--project",
            str(project),
            "--file",
            str(context),
            "--term",
            "New",
            "--remove-term",
            "File",
            "--remove-guest-name",
            "Ada",
        ],
    )
    assert result.exit_code == 0, result.output
    shown = runner.invoke(transcript_app, ["context", "show", "--project", str(project)])
    saved = json.loads(shown.stdout)
    assert saved["terms"] == ["New"]
    assert saved["guest_names"] == []
    assert saved["show_title"] == "Show"


@pytest.mark.parametrize("yaml_content", ["- invalid\n", "[]\n", "false\n", "0\n"])
def test_transcript_context_vocabulary_parity_rejects_non_mapping_file(tmp_path, yaml_content):
    project = _init_project(tmp_path)
    context = tmp_path / "context.yaml"
    context.write_text(yaml_content)
    result = runner.invoke(
        transcript_app, ["context", "set", "--project", str(project), "--file", str(context)]
    )
    assert result.exit_code == 2
    assert "mapping" in result.output


def _transcript_project(tmp_path):
    project = _init_project(tmp_path)
    proj = load_project(project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=w, start=3 + i * 0.5, end=3 + i * 0.5 + 0.4)
                for i, w in enumerate(["Reading", "text", "here."])
            ],
        )
    ]
    save_project(proj, project)
    return project


def test_transcript_export_default_formats_and_json(tmp_path):
    project = _transcript_project(tmp_path)
    result = runner.invoke(transcript_app, ["export", "--project", str(project)])
    assert result.exit_code == 0
    assert [line.rsplit(".", 1)[1] for line in result.stdout.split()] == ["md", "srt"]
    as_json = runner.invoke(
        transcript_app,
        ["export", "--project", str(project), "--format", "txt", "--format", "vtt", "--json"],
    )
    data = json.loads(as_json.stdout)
    assert [f["format"] for f in data["files"]] == ["txt", "vtt"]
    assert data["turns"] == 1 and data["language"] == "en"


def test_transcript_export_accepts_readable_format(tmp_path):
    project = _transcript_project(tmp_path)
    result = runner.invoke(
        transcript_app,
        ["export", "--project", str(project), "--format", "readable.txt", "--json"],
    )

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["files"][0]["format"] == "readable.txt"
    assert (
        Path(data["files"][0]["path"])
        .read_text(encoding="utf-8")
        .endswith("host  0:03\nReading text here.\n")
    )


def test_transcript_export_dry_run_and_text(tmp_path):
    project = _transcript_project(tmp_path)
    dry = runner.invoke(transcript_app, ["export", "--project", str(project), "--dry-run"])
    assert dry.exit_code == 0
    assert "Reading text here." in dry.stdout and "0:03" in dry.stdout
    assert not (project.parent / "export").exists() or not any(
        (project.parent / "export").iterdir()
    )
    text = runner.invoke(
        transcript_app, ["export", "--project", str(project), "--dry-run", "--text"]
    )
    assert "Language: en" in text.stdout


def test_transcript_export_rejects_unknown_format_and_empty(tmp_path):
    project = _init_project(tmp_path)
    bad = runner.invoke(transcript_app, ["export", "--project", str(project), "--format", "html"])
    assert bad.exit_code == 2
    empty = runner.invoke(app, ["transcript", "export", "--project", str(project)])
    assert empty.exit_code == 1
    assert "transcript_missing" in click.unstyle(empty.output)


def test_transcript_exports_lists_files(tmp_path):
    project = _transcript_project(tmp_path)
    assert (
        json.loads(
            runner.invoke(transcript_app, ["exports", "--project", str(project), "--json"]).stdout
        )
        == []
    )
    runner.invoke(transcript_app, ["export", "--project", str(project), "--format", "txt"])
    listed = json.loads(
        runner.invoke(transcript_app, ["exports", "--project", str(project), "--json"]).stdout
    )
    assert [(e["format"], e["current"]) for e in listed] == [("txt", True)]
    human = runner.invoke(transcript_app, ["exports", "--project", str(project)])
    assert human.stdout.strip().endswith(".txt")

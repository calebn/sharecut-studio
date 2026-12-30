from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path
from unittest.mock import patch

import click
import pytest
from typer.testing import CliRunner

import join_quality_fixtures
from podcast_mcp.cli.main import app
from podcast_mcp.ingest.consolidate import ConsolidateResult
from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    EditDecision,
    EditDecisionType,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.document import (
    AnalysisService,
    MoveSegmentResult,
    OverlapDuplicateReport,
    StripSilenceResult,
)
from podcast_mcp.services.document.cut_range_results import (
    CutRangeRippleApplied,
    RippleDeleteTextApplied,
)
from podcast_mcp.services.media.ingest import AppliedConsolidation, VerifyResult

runner = CliRunner()


def _ingest_fixture(tmp_path: Path, sample_wav: Path) -> tuple[Path, Path]:
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    ref = audio_dir / "ref.wav"
    guest = audio_dir / "guest.wav"
    shutil.copy(sample_wav, ref)
    shutil.copy(sample_wav, guest)
    manifest = tmp_path / "ingest.yaml"
    manifest.write_text(
        """
session:
  reference_speaker: Ref
speakers:
  - name: Ref
    sources: [ref.wav]
  - name: Guest
    sources: [guest.wav]
""",
        encoding="utf-8",
    )
    return audio_dir, manifest


def _setup_edit_project(minimal_project: Path) -> Path:
    proj = load_project(minimal_project)
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    proj.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.4),
                TranscriptWord(text="world", start=0.5, end=1.0),
            ],
        )
    ]
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="hello world",
            )
        ]
    )
    save_project(proj, minimal_project)
    return minimal_project


def _pending_edit(minimal_project: Path) -> str:
    proj = load_project(minimal_project)
    proj.edit_decisions.append(
        EditDecision(
            id="e1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.0,
            end=0.1,
            reason="filler:um",
            review_required=True,
            applied=False,
        )
    )
    save_project(proj, minimal_project)
    return "e1"


# --- ingest alignment / consolidate ---


def test_ingest_report_cmd(tmp_path, sample_wav):
    audio_dir, manifest = _ingest_fixture(tmp_path, sample_wav)
    out = tmp_path / "report.json"
    result = runner.invoke(
        app,
        [
            "ingest",
            "report",
            "--audio-dir",
            str(audio_dir),
            "--manifest",
            str(manifest),
            "--analysis-start",
            "0",
            "--analysis-duration",
            "1.5",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 0
    assert out.is_file()
    assert "Wrote" in result.stdout


def test_ingest_suggest_cmd(tmp_path, sample_wav):
    audio_dir, manifest = _ingest_fixture(tmp_path, sample_wav)
    result = runner.invoke(
        app,
        [
            "ingest",
            "suggest",
            "--audio-dir",
            str(audio_dir),
            "--manifest",
            str(manifest),
            "--analysis-duration",
            "1.5",
            "--sweep-max",
            "0.5",
            "--sweep-step",
            "0.5",
            "--no-waveforms",
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["reference_speaker"] == "Ref"
    assert f"# Suggested manifest fragment:\n\n{data['yaml_snippet']}" in result.stderr


def test_ingest_suggest_reports_candidate_progress_on_stderr(tmp_path, sample_wav):
    audio_dir, manifest = _ingest_fixture(tmp_path, sample_wav)
    result = runner.invoke(
        app,
        [
            "--json-progress",
            "ingest",
            "suggest",
            "--audio-dir",
            str(audio_dir),
            "--manifest",
            str(manifest),
            "--analysis-duration",
            "1.5",
            "--sweep-max",
            "0.5",
            "--sweep-step",
            "0.5",
            "--no-waveforms",
        ],
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["reference_speaker"] == "Ref"
    events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    candidate_updates = [
        event
        for event in events
        if event.get("kind") == "update" and event.get("phase") == "candidate_scoring"
    ]
    assert candidate_updates
    assert candidate_updates[-1]["current"] == candidate_updates[-1]["total"] == 2
    assert "candidate 2/2" in candidate_updates[-1]["message"]
    candidate_task_id = candidate_updates[-1]["task_id"]
    candidate_starts = [
        event
        for event in events
        if event.get("kind") == "start" and event.get("task_id") == candidate_task_id
    ]
    assert candidate_starts and candidate_starts[0]["total"] == 2

    parent_task_id = candidate_task_id.rsplit(".candidates.", 1)[0]
    parent_events = [event for event in events if event.get("task_id") == parent_task_id]
    parent_start = next(event for event in parent_events if event.get("kind") == "start")
    parent_finalizing = next(
        i
        for i, event in enumerate(events)
        if event.get("task_id") == parent_task_id and event.get("phase") == "finalizing"
    )
    parent_end = next(
        i
        for i, event in enumerate(events)
        if event.get("task_id") == parent_task_id and event.get("kind") == "end"
    )
    assert parent_start["total"] is None
    assert parent_finalizing < parent_end


def test_ingest_verify_cmd(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    ws = Path(proj.workspace_dir)
    guest = ws / "raw" / "guest.wav"
    guest.write_bytes(sample_wav.read_bytes())
    proj.timeline.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=2.0),
        )
    )
    save_project(proj, minimal_project)
    fake = VerifyResult(
        status="pass",
        simultaneous_speech_sec=1.0,
        window_start_sec=0.0,
        window_end_sec=1.5,
        per_track_segments=[],
        warnings=[],
        play_commands=[],
    )
    with patch("podcast_mcp.cli.ingest.IngestService") as svc_cls:
        svc_cls.return_value.verify_alignment.return_value = fake
        result = runner.invoke(
            app,
            [
                "ingest",
                "verify",
                "--project",
                str(minimal_project),
                "--window",
                "0:1.5",
                "--no-waveforms",
            ],
        )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["status"] == "pass"


def test_ingest_verify_fail_on_warn(minimal_project):
    fake = VerifyResult(
        status="warn",
        simultaneous_speech_sec=25.0,
        window_start_sec=0.0,
        window_end_sec=90.0,
        per_track_segments=[],
        warnings=["overlap"],
        play_commands=[],
    )
    with patch("podcast_mcp.cli.ingest.IngestService") as svc_cls:
        svc_cls.return_value.verify_alignment.return_value = fake
        result = runner.invoke(
            app,
            [
                "ingest",
                "verify",
                "--project",
                str(minimal_project),
                "--fail-on-warn",
                "--no-waveforms",
            ],
        )
    assert result.exit_code == 1


def test_ingest_verify_bad_window(minimal_project):
    result = runner.invoke(
        app,
        [
            "ingest",
            "verify",
            "--project",
            str(minimal_project),
            "--window",
            "bad",
        ],
    )
    assert result.exit_code != 0


def test_ingest_suggest_and_verify_out_atomic(minimal_project, tmp_path, sample_wav):
    audio_dir, manifest = _ingest_fixture(tmp_path, sample_wav)
    suggest_out = tmp_path / "nested" / "suggest.json"
    res_suggest = runner.invoke(
        app,
        [
            "ingest",
            "suggest",
            "--audio-dir",
            str(audio_dir),
            "--manifest",
            str(manifest),
            "--analysis-duration",
            "1.5",
            "--sweep-max",
            "0.5",
            "--sweep-step",
            "0.5",
            "--no-waveforms",
            "--out",
            str(suggest_out),
        ],
    )
    assert res_suggest.exit_code == 0
    assert suggest_out.is_file()
    assert json.loads(suggest_out.read_text(encoding="utf-8"))["reference_speaker"] == "Ref"
    assert not list(suggest_out.parent.glob(".*.tmp"))

    verify_out = tmp_path / "nested" / "verify.json"
    fake = VerifyResult(
        status="pass",
        simultaneous_speech_sec=1.0,
        window_start_sec=0.0,
        window_end_sec=1.5,
        per_track_segments=[],
        warnings=[],
        play_commands=[],
    )
    with patch("podcast_mcp.cli.ingest.IngestService") as svc_cls:
        svc_cls.return_value.verify_alignment.return_value = fake
        res_verify = runner.invoke(
            app,
            [
                "ingest",
                "verify",
                "--project",
                str(minimal_project),
                "--window",
                "0:1.5",
                "--no-waveforms",
                "--out",
                str(verify_out),
            ],
        )
    assert res_verify.exit_code == 0
    assert verify_out.is_file()
    assert json.loads(verify_out.read_text(encoding="utf-8"))["status"] == "pass"
    assert not list(verify_out.parent.glob(".*.tmp"))


def test_ingest_consolidate_cmd(minimal_project, tmp_path, sample_wav):
    audio_dir, manifest = _ingest_fixture(tmp_path, sample_wav)
    out_wav = tmp_path / "host_out.wav"
    out_wav.write_bytes(sample_wav.read_bytes())
    fake = ConsolidateResult(
        speaker_tracks={"Host": out_wav},
        alignments=[],
        cross_speaker_offsets={"Guest": 0.5},
        session_start_in_file_sec={"Host": 0.0, "Guest": 5.0},
        cross_speaker_align_method={"Guest": "audio"},
    )
    with patch("podcast_mcp.cli.ingest.IngestService") as svc_cls:
        svc = svc_cls.return_value
        svc.consolidate_to_dialogue_tracks.return_value = fake
        svc.apply_consolidated_tracks.return_value = AppliedConsolidation(
            track_ids=["host"], warnings=["Guest: check"]
        )
        result = runner.invoke(
            app,
            [
                "ingest",
                "consolidate",
                "--audio-dir",
                str(audio_dir),
                "--manifest",
                str(manifest),
                "--project",
                str(minimal_project),
                "--analysis-duration",
                "1.5",
            ],
        )
    assert result.exit_code == 0
    assert "Consolidated 1 speaker track(s)" in result.stdout
    assert "Warning: Guest: check" in result.stderr
    assert "cross_speaker_offsets_sec" in result.stdout
    svc.consolidate_to_dialogue_tracks.assert_called_once()
    svc.apply_consolidated_tracks.assert_called_once_with(fake)


@pytest.mark.parametrize("align_mode", ["auto", "audio"])
def test_ingest_consolidate_places_audio_offsets_on_session_clock(
    minimal_project: Path, tmp_path: Path, align_mode: str
) -> None:
    import numpy as np

    from podcast_mcp.models import load_project

    sample_rate = 8000
    offset_sec = 3
    audio_dir = tmp_path / "offset-audio"
    audio_dir.mkdir()
    reference = (
        np.random.default_rng(1465)
        .integers(-12000, 12000, size=70 * sample_rate, dtype=np.int16)
        .astype("<i2", copy=False)
    )

    def write_wav(path: Path, frames: bytes) -> None:
        with wave.open(str(path), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(sample_rate)
            writer.writeframes(frames)

    ref_path = audio_dir / "ref.wav"
    early_path = audio_dir / "guest_early.wav"
    late_path = audio_dir / "guest_late.wav"
    write_wav(ref_path, reference.tobytes())
    write_wav(early_path, b"\0\0" * offset_sec * sample_rate + reference.tobytes())
    write_wav(late_path, reference[offset_sec * sample_rate :].tobytes())
    manifest = tmp_path / "offset-ingest.yaml"
    manifest.write_text(
        """session:
  reference_speaker: Ref
speakers:
  - name: Ref
    sources: [ref.wav]
    session_start_in_file_sec: 0
  - name: Guest Early
    sources: [guest_early.wav]
    session_start_in_file_sec: 0
  - name: Guest Late
    sources: [guest_late.wav]
    session_start_in_file_sec: 0
""",
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "ingest",
            "consolidate",
            "--audio-dir",
            str(audio_dir),
            "--manifest",
            str(manifest),
            "--project",
            str(minimal_project),
            "--analysis-start",
            "5",
            "--analysis-duration",
            "62",
            "--align-mode",
            align_mode,
        ],
    )

    assert result.exit_code == 0, result.output
    project = load_project(minimal_project)
    clips = {clip.track_id: clip for clip in project.clips}
    early = clips["guest_early"]
    late = clips["guest_late"]
    offsets_start = result.stdout.index("{", result.stdout.index("Consolidated"))
    report = json.loads(result.stdout[offsets_start:])
    assert report["cross_speaker_offsets_sec"]["Guest Early"] == pytest.approx(3.0, abs=0.01)
    assert report["cross_speaker_offsets_sec"]["Guest Late"] == pytest.approx(-3.0, abs=0.01)
    assert (early.source_start, early.source_end, early.timeline_start) == pytest.approx(
        (3.0, 73.0, 0.0), abs=0.01
    )
    assert (late.source_start, late.source_end, late.timeline_start) == pytest.approx(
        (0.0, 67.0, 3.0), abs=0.01
    )
    assert project.meta.ingest_alignment is not None
    assert project.meta.ingest_alignment["Guest Early"].content_align_sec == -3.0
    assert project.meta.ingest_alignment["Guest Late"].content_align_sec == 3.0
    source_offsets = {source.speaker: source.offset_sec for source in project.sources}
    assert source_offsets["Guest Early"] == 3.0
    assert source_offsets["Guest Late"] == -3.0


# --- edit subcommands not covered elsewhere ---


def test_edit_cut_range_and_utterance(minimal_project):
    project = _setup_edit_project(minimal_project)
    r1 = runner.invoke(
        app,
        [
            "edit",
            "cut-range",
            "--project",
            str(project),
            "--track",
            "host",
            "--start",
            "0.1",
            "--end",
            "0.2",
            "--no-review",
        ],
    )
    assert r1.exit_code == 0
    assert r1.stdout.startswith("Suggested cutting 0.1-0.2s of the host recording. Approve with: ")
    r2 = runner.invoke(
        app,
        [
            "edit",
            "cut-utterance",
            "--project",
            str(project),
            "--index",
            "0",
        ],
    )
    assert r2.exit_code == 0
    assert r2.stdout.startswith("Suggested cutting utterance 0. Approve with: ")


def test_edit_approve_reject_list(minimal_project):
    project = _setup_edit_project(minimal_project)
    edit_id = _pending_edit(project)
    approve = runner.invoke(
        app,
        ["edit", "approve", "--project", str(project), "--ids", edit_id],
    )
    assert approve.exit_code == 0
    assert "Approved 1 edit(s)." in approve.stdout
    assert "Warning" not in approve.stderr

    edit_id2 = _pending_edit(project)
    reject = runner.invoke(
        app,
        ["edit", "reject", "--project", str(project), "--ids", edit_id2],
    )
    assert reject.exit_code == 0
    assert "Removed 1 edit(s)" in reject.stdout

    _pending_edit(project)
    listing = runner.invoke(
        app,
        ["edit", "list", "--project", str(project), "--pending"],
    )
    assert listing.exit_code == 0
    data = json.loads(listing.stdout)
    assert len(data) == 1


@pytest.mark.parametrize("command, done", [("approve", "Approved"), ("reject", "Removed")])
def test_an_id_that_names_no_edit_fails_after_the_others_are_done(minimal_project, command, done):
    project = _setup_edit_project(minimal_project)
    cut = ["--track", "host", "--start", "0.1", "--end", "0.2"]
    assert not runner.invoke(app, ["edit", "cut-range", "--project", str(project), *cut]).exit_code
    pending = load_project(project).edit_decisions[0].id
    args = ["edit", command, "--project", str(project), "--ids"]

    unknown = runner.invoke(app, [*args, "nope,nada"])
    assert (unknown.exit_code, unknown.stdout) == (1, "")
    assert "no pending edit has the id nope, nada." in unknown.stderr
    assert [e.id for e in load_project(project).edit_decisions] == [pending]

    both = runner.invoke(app, [*args, f"{pending},nope"])
    assert both.exit_code == 1
    assert f"{done} 1 edit(s)." in both.stdout
    assert "no pending edit has the id nope." in both.stderr
    assert load_project(project).edit_decisions == []


def test_approve_all_with_nothing_waiting_is_no_error(minimal_project):
    result = runner.invoke(app, ["edit", "approve", "--project", str(minimal_project), "--all"])
    assert (result.exit_code, result.stdout) == (0, "Approved 0 edit(s).\n")


@pytest.mark.parametrize("edit_type", [EditDecisionType.MUTE, EditDecisionType.REMOVE])
def test_edit_approve_warns_for_stale_edit(minimal_project, edit_type):
    project = _setup_edit_project(minimal_project)
    proj = load_project(project)
    proj.edit_decisions.append(
        EditDecision(
            id="stale-edit",
            track_id="host",
            type=edit_type,
            start=1000.0,
            end=1001.0,
            applied=False,
        )
    )
    save_project(proj, project)
    before = project.read_bytes()
    result = runner.invoke(
        app,
        ["edit", "approve", "--project", str(project), "--ids", "stale-edit"],
    )

    assert result.exit_code == 1
    assert "Held stale-edit" in result.stderr
    assert "already cut away" in result.stderr
    assert "override" not in result.stderr
    assert project.read_bytes() == before
    assert [decision.id for decision in load_project(project).edit_decisions] == ["stale-edit"]


def test_edit_transcript_and_preview_cut(minimal_project):
    project = _setup_edit_project(minimal_project)
    transcript = runner.invoke(
        app,
        ["edit", "transcript", "--project", str(project)],
    )
    assert transcript.exit_code == 0
    assert "hello" in transcript.stdout

    preview = runner.invoke(
        app,
        [
            "edit",
            "preview-cut",
            "--project",
            str(project),
            "--track",
            "host",
            "--start",
            "0.1",
            "--end",
            "0.3",
        ],
    )
    assert preview.exit_code == 0
    assert "start" in json.loads(preview.stdout)


def test_cli_transcript_mutations_journal_the_named_commands(minimal_project):
    from podcast_mcp.services.document_sync import DocumentSyncService

    project = _setup_edit_project(minimal_project)
    store = DocumentSyncService.open(project).store
    start = len(store.commands_after(0))

    def invoke(command, *args):
        return runner.invoke(
            app, ["transcript", command, "--project", str(project), "--track", "host", *args]
        )

    stale = invoke("correct", "--word-index", "0", "--text", "Hi", "--expected-text", "wrong")
    assert stale.exit_code == 1
    assert "changed since you read it" in stale.stderr
    assert store.commands_after(0)[start:] == []
    assert load_project(project).transcripts[0].words[0].text == "hello"

    before = project.read_bytes()
    empty = invoke("correct", "--word-index", "0", "--text", " ")
    assert empty.exit_code == 1
    assert "correction text must not be empty" in empty.stderr and "empty_text" in empty.stderr
    malformed = invoke(
        "cleanup-batch", "--corrections-json", '{"words":[{"word_index":0,"text":3}]}'
    )
    assert malformed.exit_code == 1
    assert project.read_bytes() == before
    assert store.commands_after(0)[start:] == []

    word = invoke("correct", "--word-index", "0", "--text", "Hi", "--expected-text", "hello")
    assert word.exit_code == 0, word.output
    assert word.stdout == "Corrected.\n"
    phrase = invoke(
        "correct-phrase", "--start-word-index", "0", "--end-word-index", "1", "--text", "Hi there"
    )
    assert phrase.exit_code == 0, phrase.output
    assert phrase.stdout == "Corrected.\n"
    suppressed = invoke("suppress-word", "--word-index", "0")
    assert suppressed.exit_code == 0, suppressed.output
    assert json.loads(suppressed.stdout)["suppressed"] is True
    automatic = invoke("suppress-word", "--word-index", "0", "--automatic")
    assert automatic.exit_code == 0, automatic.output
    assert json.loads(automatic.stdout)["audibility_locked"] is False
    cleanup = invoke(
        "cleanup-batch", "--corrections-json", '{"words":[{"word_index":1,"text":"everyone"}]}'
    )
    assert cleanup.exit_code == 0, cleanup.output
    assert cleanup.stdout == "Applied 1 correction(s).\n"

    words = load_project(project).transcripts[0].words
    assert [w.text for w in words] == ["Hi", "everyone"]
    assert words[0].suppressed and not words[0].audibility_locked

    rows = store.commands_after(0)[start:]
    assert [row["type"] for row in rows] == [
        "CorrectTranscriptWord",
        "CorrectTranscriptPhrase",
        "SetTranscriptWordSuppressed",
        "SetTranscriptWordAutomatic",
        "ApplyTranscriptCleanup",
    ]
    assert all(row["role"] == "cli" for row in rows)
    assert rows[0]["payload"]["expected_text"] == "hello"
    assert rows[2]["payload"]["result"] == json.loads(suppressed.stdout)
    assert rows[3]["payload"]["result"] == json.loads(automatic.stdout)
    assert rows[4]["payload"]["result"] == {"track_id": "host", "applied": 1}


def test_transcript_correct_phrase_cmd(minimal_project):
    project = _setup_edit_project(minimal_project)
    result = runner.invoke(
        app,
        [
            "transcript",
            "correct-phrase",
            "--project",
            str(project),
            "--track",
            "host",
            "--start-word-index",
            "0",
            "--end-word-index",
            "1",
            "--text",
            "hi there",
        ],
    )
    assert result.exit_code == 0
    assert "Corrected." in result.stdout
    words = load_project(project).transcripts[0].words
    assert [w.text for w in words] == ["hi", "there"]


def test_transcript_correct_phrase_cmd_stale_index_prints_clean_error(minimal_project):
    project = _setup_edit_project(minimal_project)
    result = runner.invoke(
        app,
        [
            "transcript",
            "correct-phrase",
            "--project",
            str(project),
            "--track",
            "host",
            "--start-word-index",
            "0",
            "--end-word-index",
            "1",
            "--text",
            "hi there",
            "--expected-text",
            "not the actual words",
        ],
    )
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert click.unstyle(result.stderr.strip()) == (
        "Error: Transcript words 0-1 on track 'host' changed since you read them, "
        "so the edit was not applied. Re-read the transcript and try again. (code transcript_changed) "
        "(set PODCAST_DEBUG=1 for the traceback)"
    )


def test_transcript_suppress_word_cmd(minimal_project):
    project = _setup_edit_project(minimal_project)
    suppress = runner.invoke(
        app,
        [
            "transcript",
            "suppress-word",
            "--project",
            str(project),
            "--track",
            "host",
            "--word-index",
            "0",
        ],
    )
    assert suppress.exit_code == 0
    suppressed_word = load_project(project).transcripts[0].words[0]
    assert suppressed_word.suppressed is True
    assert suppressed_word.audibility_locked is True

    unsuppress = runner.invoke(
        app,
        [
            "transcript",
            "suppress-word",
            "--project",
            str(project),
            "--track",
            "host",
            "--word-index",
            "0",
            "--unsuppressed",
        ],
    )
    assert unsuppress.exit_code == 0
    unsuppressed_word = load_project(project).transcripts[0].words[0]
    assert unsuppressed_word.suppressed is False
    assert unsuppressed_word.audibility_locked is True


def test_transcript_suppress_word_cmd_automatic(minimal_project, monkeypatch):
    """--automatic clears the lock without touching suppressed (#824)."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    project = _setup_edit_project(minimal_project)
    suppress = runner.invoke(
        app,
        [
            "transcript",
            "suppress-word",
            "--project",
            str(project),
            "--track",
            "host",
            "--word-index",
            "0",
        ],
    )
    assert suppress.exit_code == 0
    locked_word = load_project(project).transcripts[0].words[0]
    assert locked_word.suppressed is True
    assert locked_word.audibility_locked is True

    automatic = runner.invoke(
        app,
        [
            "transcript",
            "suppress-word",
            "--project",
            str(project),
            "--track",
            "host",
            "--word-index",
            "0",
            "--automatic",
        ],
    )
    assert automatic.exit_code == 0
    unlocked_word = load_project(project).transcripts[0].words[0]
    # suppressed is untouched by the unlock; only the reconcile pass changes it.
    assert unlocked_word.suppressed is True
    assert unlocked_word.audibility_locked is False
    payload = json.loads(click.unstyle(automatic.output))
    assert payload == {
        "track_id": "host",
        "source_id": None,
        "word_index": 0,
        "suppressed": True,
        "audibility_locked": False,
        "text": unlocked_word.text,
    }


def test_transcript_suppress_word_cmd_default_prints_suppressed_result(minimal_project):
    project = _setup_edit_project(minimal_project)
    result = runner.invoke(
        app,
        [
            "transcript",
            "suppress-word",
            "--project",
            str(project),
            "--track",
            "host",
            "--word-index",
            "0",
        ],
    )
    assert result.exit_code == 0
    word = load_project(project).transcripts[0].words[0]
    output = click.unstyle(result.output)
    assert json.loads(output) == {
        "track_id": "host",
        "source_id": None,
        "word_index": 0,
        "suppressed": True,
        "text": word.text,
    }
    assert list(json.loads(output)) == ["track_id", "source_id", "word_index", "suppressed", "text"]


def test_transcript_suppress_word_cmd_automatic_rejects_suppressed_flag(minimal_project):
    project = _setup_edit_project(minimal_project)
    result = runner.invoke(
        app,
        [
            "transcript",
            "suppress-word",
            "--project",
            str(project),
            "--track",
            "host",
            "--word-index",
            "0",
            "--automatic",
            "--suppressed",
        ],
    )
    assert result.exit_code != 0
    assert "mutually exclusive" in click.unstyle(result.output).lower()


def test_transcript_cleanup_batch_cmd(minimal_project):
    project = _setup_edit_project(minimal_project)
    corrections = json.dumps({"words": [{"word_index": 0, "text": "Hello"}]})
    result = runner.invoke(
        app,
        [
            "transcript",
            "cleanup-batch",
            "--project",
            str(project),
            "--track",
            "host",
            "--corrections-json",
            corrections,
        ],
    )
    assert result.exit_code == 0
    assert "Applied 1 correction(s)." in result.stdout
    assert load_project(project).transcripts[0].words[0].text == "Hello"


def test_transcript_cleanup_batch_cmd_rejects_non_object_json(minimal_project):
    project = _setup_edit_project(minimal_project)
    result = runner.invoke(
        app,
        [
            "transcript",
            "cleanup-batch",
            "--project",
            str(project),
            "--track",
            "host",
            "--corrections-json",
            "[]",
        ],
    )
    assert result.exit_code == 2
    assert "--corrections-json must be a JSON object" in click.unstyle(result.output)


def test_transcript_cleanup_batch_cmd_rejects_invalid_json(minimal_project):
    project = _setup_edit_project(minimal_project)
    result = runner.invoke(
        app,
        [
            "transcript",
            "cleanup-batch",
            "--project",
            str(project),
            "--track",
            "host",
            "--corrections-json",
            "not json",
        ],
    )
    assert result.exit_code == 2
    assert "--corrections-json is not valid JSON" in click.unstyle(result.output)


def test_edit_join_quality_cli(minimal_project, monkeypatch):
    project = _setup_edit_project(minimal_project)

    class _Rep:
        def to_dict(self):
            return join_quality_fixtures.report_dict()

    monkeypatch.setattr(
        "podcast_mcp.services.document.join_analysis.assess_existing_join",
        lambda *a, **k: _Rep(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.document.join_analysis.assess_project_joins",
        lambda *a, **k: join_quality_fixtures.sweep_dict(join_count=1),
    )
    jq = runner.invoke(
        app,
        [
            "edit",
            "join-quality",
            "--project",
            str(project),
            "--track",
            "host",
            "--join",
            "0.5",
        ],
    )
    assert jq.exit_code == 0
    assert json.loads(jq.stdout)["verdict"] == "pass"

    sweep = runner.invoke(
        app,
        ["edit", "join-sweep", "--project", str(project), "--track", "host"],
    )
    assert sweep.exit_code == 0
    assert json.loads(sweep.stdout)["join_count"] == 1

    label = runner.invoke(
        app,
        [
            "edit",
            "join-label",
            "--project",
            str(project),
            "--track",
            "host",
            "--join",
            "0.5",
            "--verdict",
            "fail",
            "--no-play",
        ],
    )
    assert label.exit_code == 0
    assert json.loads(label.stdout)["label"]["verdict"] == "fail"

    train = runner.invoke(
        app,
        ["edit", "join-train", "--project", str(project)],
    )
    assert train.exit_code == 0
    assert "n_labels" in json.loads(train.stdout)


def test_edit_timeline_ops(minimal_project):
    project = _setup_edit_project(minimal_project)
    ripple = runner.invoke(
        app,
        [
            "edit",
            "ripple-delete",
            "--project",
            str(project),
            "--start",
            "0.2",
            "--end",
            "0.3",
            "--track",
            "host",
            "--json",
        ],
    )
    assert ripple.exit_code == 0
    assert json.loads(ripple.stdout)["operation"] == "ripple_delete"

    move = runner.invoke(
        app,
        [
            "edit",
            "move",
            "--project",
            str(project),
            "--from-start",
            "0.0",
            "--from-end",
            "0.1",
            "--to",
            "0.5",
        ],
    )
    assert move.exit_code == 0

    gap = runner.invoke(
        app,
        ["edit", "insert-gap", "--project", str(project), "--at", "0.5", "--duration", "0.25"],
    )
    assert gap.exit_code == 0

    fade_joins = runner.invoke(
        app,
        ["edit", "fade-joins", "--project", str(project), "--dry-run"],
    )
    assert fade_joins.exit_code == 0

    clips = runner.invoke(app, ["edit", "list-clips", "--project", str(project)])
    assert clips.exit_code == 0
    clip_data = json.loads(clips.stdout)
    assert clip_data["clip_count"] >= 1
    assert "host" in clip_data["tracks"]

    added = runner.invoke(
        app,
        [
            "edit",
            "add-chapter",
            "--project",
            str(project),
            "--at-time",
            "0.0",
            "--title",
            "Intro",
        ],
    )
    assert added.exit_code == 0
    listed = runner.invoke(app, ["edit", "list-chapters", "--project", str(project)])
    assert listed.exit_code == 0
    assert any(ch["title"] == "Intro" for ch in json.loads(listed.stdout))
    removed = runner.invoke(
        app,
        ["edit", "remove-chapter", "--project", str(project), "--title", "Intro"],
    )
    assert removed.exit_code == 0
    assert json.loads(removed.stdout)["removed"] is True

    applied = runner.invoke(
        app, ["edit", "list-applied", "--project", str(project), "--track", "host"]
    )
    assert applied.exit_code == 0
    assert "records" in json.loads(applied.stdout)

    render = runner.invoke(app, ["edit", "render-status", "--project", str(project)])
    assert render.exit_code == 0
    assert "needs_rerender" in json.loads(render.stdout)

    gaps = runner.invoke(
        app,
        ["edit", "shorten-gaps", "--project", str(project), "--max-gap", "0.2"],
    )
    assert gaps.exit_code == 0


def test_edit_ripple_delete_and_move_bad_params(minimal_project):
    project = _setup_edit_project(minimal_project)
    ripple = runner.invoke(app, ["edit", "ripple-delete", "--project", str(project)])
    assert ripple.exit_code != 0
    both = runner.invoke(
        app,
        ["edit", "ripple-delete", "--project", str(project), "--query", "hi", "--track", "host"],
    )
    assert both.exit_code == 2
    assert "cut-text" in both.output
    move = runner.invoke(app, ["edit", "move", "--project", str(project)])
    assert move.exit_code != 0


@pytest.mark.parametrize(
    "command,extra,patch_method,return_value",
    [
        (
            "analyze-cleanup",
            [],
            "analyze_cleanup",
            {"summary": {"tracks": 1}},
        ),
        (
            "audio-diagnostics",
            ["--track", "host"],
            "audio_diagnostics",
            {"track_id": "host", "spectrogram_png": "spec.png", "waveform_png": "wave.png"},
        ),
        (
            "recommend-fades",
            [],
            "recommend_fades",
            {"recommendations": []},
        ),
        (
            "low-audibility",
            [],
            "low_audibility_words",
            {"words": []},
        ),
        (
            "suppress-low-audibility",
            [],
            "suppress_low_audibility",
            {"suppressed_count": 0},
        ),
        (
            "gate-overreach",
            [],
            "gate_overreach",
            {"overreach": []},
        ),
        (
            "audibility-map",
            [],
            "audibility_map",
            {"tracks": {}},
        ),
        (
            "flagged-words",
            [],
            "flagged_words",
            {"words": []},
        ),
        (
            "reconciliation-status",
            [],
            "reconciliation_status",
            {"stale": False},
        ),
        (
            "reconcile-transcript",
            ["--dry-run"],
            "preview_reconcile_transcript",
            {"applied": 0},
        ),
        (
            "bleed-words",
            [],
            "list_bleed_words",
            {"words": []},
        ),
        (
            "suppress-bleed",
            ["--dry-run"],
            "suppress_bleed",
            {"suppressed_count": 0},
        ),
        (
            "debleed",
            [],
            "debleed_tracks",
            {
                "applied_count": 0,
                "cached_count": 0,
                "unchanged_count": 0,
                "skipped_count": 0,
                "tracks": [],
            },
        ),
    ],
)
def test_edit_service_wrapped_commands(
    minimal_project,
    command,
    extra,
    patch_method,
    return_value,
):
    project = _setup_edit_project(minimal_project)
    args = ["edit", command, "--project", str(project), *extra]
    from podcast_mcp.services import document

    service = next(
        getattr(document, name)
        for name in ("EditService", "TimelineService", "AnalysisService", "TranscriptService")
        if hasattr(getattr(document, name), patch_method)
    )
    with patch.object(service, patch_method, return_value=return_value):
        result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert json.loads(result.stdout) == return_value


def test_edit_strip_silence_dumps_the_typed_result(minimal_project):
    project = _setup_edit_project(minimal_project)
    result_model = StripSilenceResult(
        track_id="host",
        silence_intervals=1,
        clips_created=2,
        removed_sec=0.5,
        timeline_duration_sec=3.0,
    )
    with patch.object(AnalysisService, "strip_silence", return_value=result_model):
        result = runner.invoke(
            app, ["edit", "strip-silence", "--project", str(project), "--track", "host"]
        )
    assert result.exit_code == 0
    assert json.loads(result.stdout) == result_model.model_dump()
    assert result.stdout.strip() == json.dumps(result_model.model_dump(), indent=2)


def test_edit_overlap_duplicates_dumps_the_typed_result(minimal_project):
    project = _setup_edit_project(minimal_project)
    report = OverlapDuplicateReport(pair_count=0, text_match_count=0, pairs=[])
    with patch.object(AnalysisService, "overlap_duplicates", return_value=report):
        result = runner.invoke(app, ["edit", "overlap-duplicates", "--project", str(project)])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == report.model_dump()
    assert result.stdout.strip() == json.dumps(report.model_dump(), indent=2)


def test_edit_ripple_delete_by_query(minimal_project):
    project = _setup_edit_project(minimal_project)
    payload = RippleDeleteTextApplied(
        operation="ripple_delete_text",
        affected_tracks=["host"],
        clip_count=1,
        timeline_duration_sec=9.5,
        query="hello",
        use_inaudible_opt=True,
        timeline_start=0.0,
        timeline_end=0.5,
        span_count=1,
        per_track_source={"host": [0.0, 0.5]},
    ).model_dump()
    with patch(
        "podcast_mcp.services.document_sync.submit_host_command_result", return_value=payload
    ) as submit:
        result = runner.invoke(
            app,
            [
                "edit",
                "ripple-delete",
                "--project",
                str(project),
                "--query",
                "hello",
                "--json",
            ],
        )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["operation"] == "ripple_delete_text"
    assert submit.call_args.args[1] == "RippleDeleteText"


def test_edit_ripple_delete_default_prints_summary(minimal_project):
    project = _setup_edit_project(minimal_project)
    payload = CutRangeRippleApplied(
        operation="ripple_delete",
        affected_tracks=["host", "guest"],
        clip_count=2,
        timeline_duration_sec=12.5,
        timeline_start=0.2,
        timeline_end=0.4,
        track_ids=[],
        use_inaudible_opt=True,
        span_count=1,
        per_track_source={"host": [0.2, 0.4]},
        join_quality={"verdict": "pass", "risk": 0.12},
    ).model_dump()
    with patch(
        "podcast_mcp.services.document_sync.submit_host_command_result", return_value=payload
    ) as submit:
        result = runner.invoke(
            app,
            [
                "edit",
                "ripple-delete",
                "--project",
                str(project),
                "--start",
                "0.2",
                "--end",
                "0.3",
            ],
        )
    assert result.exit_code == 0
    assert result.stdout.strip() == (
        "Ripple-deleted: timeline now 12.50s, 2 track(s), join pass (risk 0.12)."
    )
    assert submit.call_args.args[1] == "CutRange"


def test_edit_move_by_query(minimal_project):
    project = _setup_edit_project(minimal_project)
    payload = MoveSegmentResult(
        operation="move_segment",
        affected_tracks=[],
        clip_count=0,
        timeline_duration_sec=1.0,
        source_start=0.0,
        source_end=1.0,
        insert_at=2.0,
    ).model_dump()
    with patch(
        "podcast_mcp.services.document_sync.submit_host_command_result", return_value=payload
    ) as submit:
        result = runner.invoke(
            app,
            [
                "edit",
                "move",
                "--project",
                str(project),
                "--from-query",
                "hello",
                "--to-after",
                "world",
            ],
        )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["operation"] == "move_segment"
    assert submit.call_args.args[1] == "MoveByText"


def test_edit_suppress_bleed_bad_words_json(minimal_project):
    project = _setup_edit_project(minimal_project)
    result = runner.invoke(
        app,
        [
            "edit",
            "suppress-bleed",
            "--project",
            str(project),
            "--words-json",
            '{"not": "array"}',
        ],
    )
    assert result.exit_code != 0

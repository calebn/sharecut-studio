from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.engines.ffmpeg.probe import AudioProbe
from podcast_mcp.models.transcript import Transcript, TranscriptWord
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.wer import load_ground_truth_words
from script_loader import load_script

benchmark = load_script("benchmark_transcribe_backends", register=True)
scorecard = sys.modules["scripts.benchmark_transcription_scorecard"]


def _word(text: str, start: float) -> TranscriptWord:
    return TranscriptWord(text=text, start=start, end=start + 0.1)


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(
        scorecard,
        "probe_media",
        lambda path: AudioProbe(3.0, 8000, 1, audio_start_sec=0.0, rebases_audio_reads=False),
    )
    fixture = tmp_path / "fixture"
    (fixture / "raw").mkdir(parents=True)
    wav = fixture / "raw" / "host.wav"
    with wave.open(str(wav), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\0\0" * 24000)
    context = fixture / "transcript_context.yaml"
    context.write_text("terms: [Hello, absent]\nguest_names: [Alice]\n", encoding="utf-8")
    reference = tmp_path / "reference.json"
    words = [_word("Hello!", 0.1), _word("Alice", 0.3)]
    write_json_atomic(
        reference, {"track_id": "host", "words": [w.model_dump(mode="json") for w in words]}
    )
    output = tmp_path / "report.json"
    argv = [
        "benchmark_transcribe_backends.py",
        "--scorecard",
        "--fixture",
        str(fixture),
        "--ground-truth",
        str(reference),
        "--reference-label",
        "Synthetic unit test reference",
        "--output",
        str(output),
    ]
    return fixture, wav, reference, output, argv


def _fake_step(calls, wav: Path, *, aligned: bool = True):
    def step(project, defaults):
        requested = defaults["transcribe"]["forced_alignment"]["enabled"]
        shipped = bundled_defaults()
        shipped["transcribe"]["forced_alignment"]["enabled"] = requested
        assert defaults == shipped
        assert not project.transcripts
        assert project.workspace_path() != wav.parent.parent
        assert (project.raw_dir() / wav.name).read_bytes() == wav.read_bytes()
        calls.append((project.workspace_path(), requested))
        project.transcripts = [
            Transcript(
                track_id="host",
                words=[_word("hello", 0.1), _word("junk", 2.0), _word("more", 2.2)]
                if not requested
                else [_word("hello", 0.1), _word("Alice", 0.3)],
            )
        ]
        jobs = (
            [
                {
                    "track_id": "host",
                    "status": "aligned" if aligned else "failed",
                    "aligned_words": 2 if aligned else 0,
                }
            ]
            if requested
            else []
        )
        write_json_atomic(
            project.artifacts_dir() / "transcript_timing.json",
            {"forced_alignment": {"requested": requested, "enabled": requested, "jobs": jobs}},
        )

    return step


def test_scorecard_two_production_modes_and_metrics(inputs, monkeypatch):
    fixture, wav, _, output, argv = inputs
    prior_files = {
        p.relative_to(fixture): p.read_bytes() for p in fixture.rglob("*") if p.is_file()
    }
    calls = []
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(scorecard, "transcribe_tracks", _fake_step(calls, wav))
    assert benchmark.main() == 0
    report = json.loads(output.read_text())
    assert report["complete"] is True
    assert report["reference_label"] == "Synthetic unit test reference"
    assert report["inputs"][0]["track"] == "host"
    assert len(report["inputs"][0]["audio_sha256"]) == 64
    assert [requested for _, requested in calls] == [False, True]
    assert len({workspace for workspace, _ in calls}) == 2
    assert all(not workspace.exists() for workspace, _ in calls)
    off, on = report["runs"]
    off_track, on_track = off["tracks"][0], on["tracks"][0]
    assert off_track["full_track_wer"]["wer"] == 1.0
    assert off_track["windowed_wer"]["wer"] == 0.5
    assert on_track["full_track_wer"]["wer"] == 0.0
    assert on_track["windowed_wer"]["wer"] == 0.0
    assert on_track["alignment"]["aligned_words"] == 2
    assert {v["term"]: v["status"] for v in off_track["vocabulary"]} == {
        "Hello": "present",
        "absent": "absent_from_reference",
        "Alice": "missed",
    }
    assert on_track["vocabulary"][-1]["reference_occurrences"] == 1
    assert on_track["vocabulary"][-1]["hypothesis_occurrences"] == 1
    assert {
        p.relative_to(fixture): p.read_bytes() for p in fixture.rglob("*") if p.is_file()
    } == prior_files


def test_scorecard_fallback_does_not_pass(inputs, monkeypatch):
    _, wav, _, output, argv = inputs
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(scorecard, "transcribe_tracks", _fake_step([], wav, aligned=False))
    assert benchmark.main() == 1
    report = json.loads(output.read_text())
    assert report["complete"] is False
    off, on = report["runs"]
    assert off["complete"] is True
    assert on["complete"] is False
    assert on["tracks"][0]["full_track_wer"] is None
    assert on["tracks"][0]["alignment"]["status"] == "failed"


@pytest.mark.parametrize(
    "extra,expected",
    [
        (["--reference-label", " "], "nonempty"),
        (["--max-duration", "1"], "whole tracks"),
        (["--ground-truth-from-fixture"], "exactly one"),
        (["--faster-whisper-model", "base"], "bundled defaults"),
    ],
)
def test_scorecard_rejects_ambiguous_inputs(inputs, monkeypatch, capsys, extra, expected):
    _, _, _, output, argv = inputs
    monkeypatch.setattr(sys, "argv", argv + extra)
    with pytest.raises(SystemExit) as exc:
        benchmark.main()
    assert exc.value.code == 2
    assert expected in capsys.readouterr().err
    assert not output.exists()


def test_scorecard_rejects_unmatched_reference(inputs, monkeypatch, capsys):
    _, _, reference, output, argv = inputs
    write_json_atomic(
        reference, {"track_id": "different", "words": [_word("hello", 0.1).model_dump()]}
    )
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        benchmark.main()
    assert exc.value.code == 2
    assert "Reference track IDs" in capsys.readouterr().err
    assert not output.exists()


def test_scorecard_rejects_output_inside_fixture(inputs, monkeypatch, capsys):
    fixture, _, _, _, argv = inputs
    monkeypatch.setattr(sys, "argv", [*argv, "--output", str(fixture / "result.json")])
    with pytest.raises(SystemExit) as exc:
        benchmark.main()
    assert exc.value.code == 2
    assert "outside the fixture" in capsys.readouterr().err


def test_legacy_comparison_defaults_unchanged(inputs, monkeypatch):
    fixture, _, _, output, _ = inputs
    args = [
        "benchmark_transcribe_backends.py",
        "--fixture",
        str(fixture),
        "--output",
        str(output),
        "--skip-whisper-cpp",
        "--skip-accuracy",
    ]
    calls = []

    def backend(audio, **kwargs):
        calls.append(kwargs)
        return benchmark.TrackResult("host", "faster-whisper", elapsed_sec=0.5, word_count=2)

    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(benchmark, "benchmark_faster_whisper", backend)
    monkeypatch.setattr(benchmark, "resolve_whisper_cli", lambda: Path("whisper-cli"))
    monkeypatch.setattr(benchmark, "resolve_model_path", lambda model: Path(model))
    assert benchmark.main() == 0
    report = json.loads(output.read_text())
    assert "runs" not in report
    assert report["environment"]["faster_whisper_model"] == "base"
    assert report["environment"]["whisper_cpp_model"] == "ggml-base.en.bin"
    assert calls == [
        {"model_size": "base", "language": "en", "warmup": False, "ground_truth": None}
    ]


@pytest.mark.unscoped_ok
def test_scorecard_can_explicitly_use_fixture_reference(inputs, monkeypatch):
    fixture, wav, reference, output, argv = inputs
    ws = ProjectWorkspace.create(fixture)
    ws.project.transcripts.extend(
        Transcript(track_id=track_id, words=words)
        for track_id, words in load_ground_truth_words(reference).items()
    )
    ws.save()
    index = argv.index("--ground-truth")
    argv[index : index + 2] = ["--ground-truth-from-fixture"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(scorecard, "transcribe_tracks", _fake_step([], wav))
    assert benchmark.main() == 0
    report = json.loads(output.read_text())
    assert report["reference_source"] == str(ws.path)

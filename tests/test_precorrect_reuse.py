"""Cross-run step reuse for ``precorrect_transcript`` via ``artifacts/precorrect/reuse.json`` (#2890)."""

from __future__ import annotations

import errno
import json
import logging
import os
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import precorrect_reuse, reuse_common, transcript_precorrect
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import write_stem_hash
from podcast_mcp.engines.speaker_id import MOCK_BACKEND_ENV
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    AutomationEnvelope,
    AutomationPoint,
    EditDecision,
    EpisodeProject,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.project.transcript_context import LearnedReplacement, write_learned_replacements
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from test_transcript_reconcile import _echo_stem_project, _voice, _write_stem


def _untimed(project: EpisodeProject) -> dict:
    """The project without the time each run stamped its pending sign-off."""
    data = project.model_dump(mode="json")
    for record in data.get("setup", {}).get("sign_offs", {}).values():
        record.pop("updated_at")
    return data


def _defaults(**heuristics: Any) -> dict[str, Any]:
    defaults = load_defaults()
    if heuristics:
        analysis = dict(defaults.get("analysis") or {})
        heur = dict(analysis.get("heuristics") or {})
        heur.update(heuristics)
        analysis["heuristics"] = heur
        defaults["analysis"] = analysis
    return defaults


def _project_with_fresh_stems(tmp_path: Path, defaults: dict[str, Any]) -> EpisodeProject:
    project = _echo_stem_project(tmp_path)
    for tid in ("host", "guest"):
        write_stem_hash(project, tid, defaults=defaults)
    return project


def _run_spy(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    real = transcript_precorrect.run_precorrect_transcript

    def wrapped(project: EpisodeProject, **kwargs: Any) -> transcript_precorrect.PrecorrectResult:
        calls.append({"dry_run": kwargs.get("dry_run"), "policy": kwargs.get("policy")})
        return real(project, **kwargs)

    monkeypatch.setattr(transcript_precorrect, "run_precorrect_transcript", wrapped)
    return calls


@pytest.fixture
def decoded_files(monkeypatch: pytest.MonkeyPatch) -> Counter[Path]:
    counts: Counter[Path] = Counter()
    real = FFmpegEngine.decode_full_f32

    def tracked(engine: FFmpegEngine, path: Path, **kwargs: Any) -> Any:
        counts[path] += 1
        return real(engine, path, **kwargs)

    monkeypatch.setattr(FFmpegEngine, "decode_full_f32", tracked)
    return counts


def _setup_armed_project(tmp_path: Path) -> tuple[EpisodeProject, dict[str, Any]]:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    steps.precorrect_transcript(project, defaults)
    assert precorrect_reuse.reuse_sidecar_path(project).is_file()
    return project, defaults


def test_clean_run_save_reload_reuses_byte_identical_and_marks_refine_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_files: Counter[Path],
) -> None:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    project_file = tmp_path / "episode.sharecut"
    calls = _run_spy(monkeypatch)

    first_summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert (
        first_summary
        == "0 glossary, 0 cross-track, speaker skipped (bleed below thresholds (0 words, 0.000 ratio))"
    )
    assert not first_summary.startswith(precorrect_reuse.REUSE_PREFIX)

    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    report_path = precorrect_reuse.report_artifact_path(project)
    assert sidecar.is_file()
    assert report_path.is_file()
    sidecar_data = json.loads(sidecar.read_text(encoding="utf-8"))
    assert sidecar_data["moved"] is False
    report_bytes_run1 = report_path.read_bytes()

    # Even if refine gate was marked done before rerun, reuse hit marks REFINE_GATE pending.
    REFINE_GATE.mark_done(project, notes="reviewed before rerun")
    assert REFINE_GATE.report(project, defaults)["status"] == "done"

    save_project(project, project_file)
    reloaded = load_project(project_file)
    decoded_files.clear()
    calls.clear()

    second_summary = steps.precorrect_transcript(reloaded, defaults)
    assert calls == []
    assert sum(decoded_files.values()) == 0
    assert second_summary == f"{precorrect_reuse.REUSE_PREFIX}{first_summary}"
    assert report_path.read_bytes() == report_bytes_run1
    assert REFINE_GATE.report(reloaded, defaults)["status"] == "pending"

    # Compare against a fresh uncached rerun on an identical reloaded project.
    uncached = load_project(project_file)
    precorrect_reuse.forget_precorrect_reuse(uncached)
    uncached_summary = steps.precorrect_transcript(uncached, defaults)
    assert uncached_summary == first_summary
    assert _untimed(reloaded) == _untimed(uncached)


def test_paired_timing_reuse_is_faster_than_cold(tmp_path: Path) -> None:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    steps.precorrect_transcript(project, defaults)

    cold_times: list[float] = []
    reused_times: list[float] = []
    for _ in range(3):
        precorrect_reuse.forget_precorrect_reuse(project)
        t0 = time.perf_counter()
        cold = steps.precorrect_transcript(project, defaults)
        cold_times.append(time.perf_counter() - t0)
        assert not cold.startswith(precorrect_reuse.REUSE_PREFIX)

        t1 = time.perf_counter()
        reused = steps.precorrect_transcript(project, defaults)
        reused_times.append(time.perf_counter() - t1)
        assert reused.startswith(precorrect_reuse.REUSE_PREFIX)

    assert statistics.median(reused_times) < statistics.median(cold_times) / 2.0


def test_glossary_edit_convergence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_files: Counter[Path],
) -> None:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    guest = project.transcript_for_track("guest")
    assert guest is not None
    guest.words[0] = guest.words[0].model_copy(update={"text": "teh"})
    (tmp_path / "transcript_context.yaml").write_text(
        "replacements:\n  - match: teh\n    replace: the\n    match_type: word\n",
        encoding="utf-8",
    )

    calls = _run_spy(monkeypatch)
    summary1 = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert summary1.startswith("1 glossary, 0 cross-track")
    assert guest.words[0].text == "the"
    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["moved"] is True

    # Run 2 recomputes (moved=True), converges with 0 glossary, and arms reuse.
    calls.clear()
    summary2 = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert summary2.startswith("0 glossary, 0 cross-track")
    assert not summary2.startswith(precorrect_reuse.REUSE_PREFIX)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["moved"] is False
    report_bytes_run2 = precorrect_reuse.report_artifact_path(project).read_bytes()

    # Run 3 reuses with 0 calls and byte-identical report.
    calls.clear()
    decoded_files.clear()
    summary3 = steps.precorrect_transcript(project, defaults)
    assert calls == []
    assert sum(decoded_files.values()) == 0
    assert summary3 == f"{precorrect_reuse.REUSE_PREFIX}{summary2}"
    assert precorrect_reuse.report_artifact_path(project).read_bytes() == report_bytes_run2


def test_cross_track_sync_convergence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_files: Counter[Path],
) -> None:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    (tmp_path / "transcript_context.yaml").write_text(
        "analysis:\n  speaker_id:\n    mode: never\n",
        encoding="utf-8",
    )
    # Give guest higher audibility ("audible") and host ("bleed") a close garble ("throe" vs "three")
    # with >= 0.2s overlap (CrossTrackConfig.min_overlap_sec).
    guest = project.transcript_for_track("guest")
    host = project.transcript_for_track("host")
    assert guest is not None and host is not None
    guest.words[2] = guest.words[2].model_copy(
        update={"text": "three", "confidence": 0.99, "audibility_status": "audible"}
    )
    host.words[2] = host.words[2].model_copy(
        update={
            "text": "throe",
            "start": 13.0,
            "end": 13.3,
            "confidence": 0.4,
            "audibility_status": "bleed",
            "suppressed": False,
        }
    )

    calls = _run_spy(monkeypatch)
    summary1 = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert summary1.startswith("0 glossary, 1 cross-track")
    assert host.words[2].text == "three"
    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["moved"] is True

    calls.clear()
    summary2 = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert summary2.startswith("0 glossary, 0 cross-track")
    assert not summary2.startswith(precorrect_reuse.REUSE_PREFIX)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["moved"] is False
    report_bytes_run2 = precorrect_reuse.report_artifact_path(project).read_bytes()

    calls.clear()
    decoded_files.clear()
    summary3 = steps.precorrect_transcript(project, defaults)
    assert calls == []
    assert sum(decoded_files.values()) == 0
    assert summary3 == f"{precorrect_reuse.REUSE_PREFIX}{summary2}"
    assert precorrect_reuse.report_artifact_path(project).read_bytes() == report_bytes_run2


@pytest.mark.parametrize("ctx_file", ["transcript_context.yaml", "show_glossary.yaml"])
def test_invalidation_context_or_show_glossary_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ctx_file: str,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_spy(monkeypatch)
    (tmp_path / ctx_file).write_text("terms:\n  - ShareCut\n", encoding="utf-8")

    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


def test_invalidation_raw_media_atomic_replace_same_size_and_mtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_spy(monkeypatch)

    raw_host = tmp_path / "raw" / "host.wav"
    orig_stat = raw_host.stat()
    orig_bytes = raw_host.read_bytes()
    replacement = tmp_path / "raw" / "host.tmp.wav"
    replacement.write_bytes(orig_bytes)
    os.utime(replacement, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    os.replace(replacement, raw_host)
    assert raw_host.stat().st_size == orig_stat.st_size
    assert raw_host.stat().st_mtime_ns == orig_stat.st_mtime_ns

    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


@pytest.mark.parametrize("stem_mutation", ["modified", "removed", "newly_rendered"])
def test_invalidation_fresh_stem_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stem_mutation: str,
) -> None:
    defaults = _defaults()
    if stem_mutation == "newly_rendered":
        project = _echo_stem_project(tmp_path)
        for tid in ("host", "guest"):
            stem = project.artifacts_dir() / "tracks" / f"{tid}.wav"
            if stem.exists():
                stem.unlink()
        steps.precorrect_transcript(project, defaults)
        assert precorrect_reuse.reuse_sidecar_path(project).is_file()
        _write_stem(project.artifacts_dir() / "tracks" / "host.wav", _voice(20.0, seed=9))
        write_stem_hash(project, "host", defaults=defaults)
    else:
        project, defaults = _setup_armed_project(tmp_path)
        stem = project.artifacts_dir() / "tracks" / "host.wav"
        if stem_mutation == "modified":
            _write_stem(stem, _voice(20.0, seed=11))
            write_stem_hash(project, "host", defaults=defaults)
        else:
            stem.unlink()

    calls = _run_spy(monkeypatch)
    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


def test_invalidation_analysis_policy_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _ = _setup_armed_project(tmp_path)
    calls = _run_spy(monkeypatch)
    changed_defaults = _defaults(bleed_dominance_db=9.0)

    summary = steps.precorrect_transcript(project, changed_defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


@pytest.mark.parametrize(
    "word_field",
    [
        "text",
        "timing",
        "confidence",
        "suppressed",
        "audibility_status",
        "dominant_track",
        "overlong",
        "alignment_score",
        "suspect_hallucination",
        "speaker_match_track",
        "speaker_match_score",
        "ignored",
        "audibility_locked",
        "archived_words",
    ],
)
def test_invalidation_transcript_word_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    word_field: str,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_spy(monkeypatch)
    tr = project.transcripts[1]
    w = tr.words[0]
    if word_field == "text":
        w.text = "changed"
    elif word_field == "timing":
        w.start += 0.05
        w.end += 0.05
    elif word_field == "confidence":
        w.confidence = 0.55
    elif word_field == "suppressed":
        w.suppressed = not w.suppressed
    elif word_field == "audibility_status":
        w.audibility_status = "bleed"
    elif word_field == "dominant_track":
        w.dominant_track = "guest"
    elif word_field == "overlong":
        w.overlong = True
    elif word_field == "alignment_score":
        w.alignment_score = 0.42
    elif word_field == "suspect_hallucination":
        w.suspect_hallucination = True
    elif word_field == "speaker_match_track":
        w.speaker_match_track = "guest"
    elif word_field == "speaker_match_score":
        w.speaker_match_score = 0.88
    elif word_field == "ignored":
        w.ignored = True
    elif word_field == "audibility_locked":
        w.audibility_locked = True
    elif word_field == "archived_words":
        tr.archived_words.append(
            ArchivedTranscriptWord(
                ordinal=99,
                word=TranscriptWord(text="cut", start=19.0, end=19.3),
            )
        )

    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


@pytest.mark.parametrize("report_mutation", ["deleted", "modified"])
def test_invalidation_report_deleted_or_modified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    report_mutation: str,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_spy(monkeypatch)
    report = precorrect_reuse.report_artifact_path(project)
    if report_mutation == "deleted":
        report.unlink()
    else:
        report.write_text('{"tampered": true}', encoding="utf-8")

    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


def test_speaker_id_always_with_mock_backend_converges_and_invalidates_on_profile_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_files: Counter[Path],
) -> None:
    # Ensure mock backend is active even if local ecapa ONNX model exists on this host.
    monkeypatch.setenv(MOCK_BACKEND_ENV, "mock")
    monkeypatch.setattr(
        "podcast_mcp.engines.models.speaker_ecapa.speaker_ecapa_problem",
        lambda **_kw: "not downloaded",
    )
    monkeypatch.setattr(
        "podcast_mcp.engines.models.speaker_ecapa.speaker_ecapa_path",
        lambda: tmp_path / "nonexistent_ecapa.onnx",
    )

    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    (tmp_path / "transcript_context.yaml").write_text(
        "analysis:\n  speaker_id:\n    mode: always\n    min_enrollment_sec: 0.5\n",
        encoding="utf-8",
    )

    calls = _run_spy(monkeypatch)
    # Run 1 enrolls profiles into artifacts/speaker_profiles -> moved=True.
    summary1 = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert "speaker attrs" in summary1
    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["moved"] is True
    profiles = sorted((project.artifacts_dir() / "speaker_profiles").glob("*.json"))
    assert len(profiles) == 2

    # Run 2 uses enrolled profiles and converges -> moved=False.
    calls.clear()
    summary2 = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary2.startswith(precorrect_reuse.REUSE_PREFIX)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["moved"] is False

    # Run 3 reuses cleanly with 0 calls and 0 decodes.
    calls.clear()
    decoded_files.clear()
    summary3 = steps.precorrect_transcript(project, defaults)
    assert calls == []
    assert sum(decoded_files.values()) == 0
    assert summary3 == f"{precorrect_reuse.REUSE_PREFIX}{summary2}"

    # Modifying a profile JSON under speaker_profiles/ invalidates and recomputes.
    prof_data = json.loads(profiles[0].read_text(encoding="utf-8"))
    prof_data["confidence"] = 0.42
    profiles[0].write_text(json.dumps(prof_data), encoding="utf-8")

    calls.clear()
    summary4 = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary4.startswith(precorrect_reuse.REUSE_PREFIX)


def test_invalidation_timeline_and_project_mutations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_spy(monkeypatch)

    project.processing_chains.append(
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"frequency_hz": 80})],
        )
    )
    assert not steps.precorrect_transcript(project, defaults).startswith(
        precorrect_reuse.REUSE_PREFIX
    )
    assert len(calls) == 1

    calls.clear()
    project.automation_envelopes.append(
        AutomationEnvelope(
            track_id="host",
            points=[AutomationPoint(id="p1", time=0.0, value=0.5)],
        )
    )
    assert not steps.precorrect_transcript(project, defaults).startswith(
        precorrect_reuse.REUSE_PREFIX
    )
    assert len(calls) == 1

    calls.clear()
    project.clips[0].timeline_start += 0.25
    assert not steps.precorrect_transcript(project, defaults).startswith(
        precorrect_reuse.REUSE_PREFIX
    )
    assert len(calls) == 1

    calls.clear()
    project.timeline.duration_sec = (project.timeline.duration_sec or 20.0) + 1.0
    assert not steps.precorrect_transcript(project, defaults).startswith(
        precorrect_reuse.REUSE_PREFIX
    )
    assert len(calls) == 1

    calls.clear()
    project.edit_decisions.append(
        EditDecision(
            id="ed1",
            track_id="host",
            start=0.5,
            end=0.8,
            reason="filler",
            applied=True,
        )
    )
    assert not steps.precorrect_transcript(project, defaults).startswith(
        precorrect_reuse.REUSE_PREFIX
    )
    assert len(calls) == 1


@pytest.mark.parametrize(
    "bad_payload",
    [
        "not-json{",
        "[]",
        json.dumps({"version": 999}),
        json.dumps(
            {
                "version": True,
                "key": "k",
                "moved": False,
                "report_sha256": "abc",
                "summary": "0 glossary, 0 cross-track",
            }
        ),
        json.dumps(
            {"version": 1, "key": "k", "moved": False, "report_sha256": "abc", "summary": "ok"}
        ),
        json.dumps(
            {
                "version": precorrect_reuse.ALGO_VERSION,
                "key": "k",
                "moved": 0,
                "report_sha256": "abc",
                "summary": "0 glossary, 0 cross-track",
            }
        ),
        json.dumps(
            {
                "version": precorrect_reuse.ALGO_VERSION,
                "key": "k",
                "moved": True,
                "report_sha256": "abc",
                "summary": "0 glossary, 0 cross-track",
            }
        ),
        json.dumps(
            {
                "version": precorrect_reuse.ALGO_VERSION,
                "key": "k",
                "moved": False,
                "report_sha256": "abc",
                "summary": "",
            }
        ),
        json.dumps(
            {
                "version": precorrect_reuse.ALGO_VERSION,
                "key": "k",
                "moved": False,
                "report_sha256": "abc",
                "summary": 123,
            }
        ),
    ],
)
def test_fail_closed_invalid_sidecar_payloads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_payload: str,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    pol = AnalysisPolicy.from_defaults(defaults)
    key_info = precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=defaults)
    assert key_info is not None

    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    report_sha = json.loads(sidecar.read_text(encoding="utf-8"))["report_sha256"]
    payload_text = bad_payload.replace('"key": "k"', f'"key": "{key_info[0]}"').replace(
        '"report_sha256": "abc"', f'"report_sha256": "{report_sha}"'
    )
    sidecar.write_text(payload_text, encoding="utf-8")

    calls = _run_spy(monkeypatch)
    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


def test_a_sidecar_from_the_previous_algorithm_version_recomputes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    data["version"] = precorrect_reuse.ALGO_VERSION - 1
    sidecar.write_text(json.dumps(data), encoding="utf-8")

    calls = _run_spy(monkeypatch)
    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)


def test_fail_closed_symlinks_traversal_and_outside_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    pol = AnalysisPolicy.from_defaults(defaults)
    outside = tmp_path.parent / f"{tmp_path.name}_outside.wav"
    outside.write_bytes((tmp_path / "raw" / "host.wav").read_bytes())

    # 1. Symlinked reuse.json is ignored and recomputes (and replaced with regular file).
    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    real_sidecar = tmp_path / "real_reuse.json"
    real_sidecar.write_text(sidecar.read_text(encoding="utf-8"), encoding="utf-8")
    sidecar.unlink()
    sidecar.symlink_to(real_sidecar)
    calls = _run_spy(monkeypatch)
    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)
    assert not sidecar.is_symlink()

    # 2. Symlinked transcript_precorrect_report.json fails closed and recomputes.
    report = precorrect_reuse.report_artifact_path(project)
    real_report = tmp_path / "real_report.json"
    real_report.write_text(report.read_text(encoding="utf-8"), encoding="utf-8")
    report.unlink()
    report.symlink_to(real_report)
    calls.clear()
    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)
    assert not report.is_symlink()

    # 3. Symlinked media / ..-traversal through symlink / outside-workspace fail closed.
    linked_dir = tmp_path / "raw" / "link_dir"
    linked_dir.symlink_to(tmp_path / "raw")
    assert precorrect_reuse.resolve_regular_file(project, "raw/link_dir/../raw/host.wav") is None
    assert precorrect_reuse.resolve_regular_file(project, f"../{outside.name}") is None
    assert precorrect_reuse.resolve_regular_file(project, outside) is None

    # Valid .. inside workspace without symlinks still resolves.
    (tmp_path / "raw" / "sub").mkdir(exist_ok=True)
    assert precorrect_reuse.resolve_regular_file(project, "raw/sub/../host.wav") is not None

    media_link = tmp_path / "raw" / "linked_source.wav"
    media_link.symlink_to(tmp_path / "raw" / "host.wav")
    project.sources.append(SourceRecording(id="linked", path="raw/linked_source.wav"))
    assert precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=defaults) is None

    project.sources[-1].path = f"../{outside.name}"
    assert precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=defaults) is None
    project.sources.pop()

    # 4. Symlink or non-regular entry inside speaker_profiles fails closed when speaker_id runs.
    monkeypatch.setenv(MOCK_BACKEND_ENV, "mock")
    (tmp_path / "transcript_context.yaml").write_text(
        "analysis:\n  speaker_id:\n    mode: always\n",
        encoding="utf-8",
    )
    profiles_dir = project.artifacts_dir() / "speaker_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    nested_dir = profiles_dir / "not_a_file"
    nested_dir.mkdir()
    assert precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=defaults) is None
    nested_dir.rmdir()
    link_prof = profiles_dir / "evil.json"
    link_prof.symlink_to(real_report)
    assert precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=defaults) is None
    link_prof.unlink()
    profiles_dir.rmdir()
    profiles_dir.symlink_to(tmp_path / "raw")
    assert precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=defaults) is None


def test_mid_run_audio_stamp_drift_prevents_writing_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    pol = AnalysisPolicy.from_defaults(defaults)
    real_run = transcript_precorrect.run_precorrect_transcript

    def run_and_drift(
        proj: EpisodeProject, **kwargs: Any
    ) -> transcript_precorrect.PrecorrectResult:
        out = real_run(proj, **kwargs)
        _write_stem(tmp_path / "raw" / "host.wav", _voice(20.0, seed=42))
        return out

    monkeypatch.setattr(transcript_precorrect, "run_precorrect_transcript", run_and_drift)
    precorrect_reuse.precorrect_with_reuse(project, policy=pol, defaults=defaults)
    assert not precorrect_reuse.reuse_sidecar_path(project).exists()


def test_exception_inside_run_precorrect_deletes_prior_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    assert sidecar.is_file()
    # Invalidate key so miss path calls forget_precorrect_reuse before run_precorrect_transcript.
    (tmp_path / "transcript_context.yaml").write_text("terms:\n  - invalidate\n", encoding="utf-8")

    def boom(*args: Any, **kwargs: Any) -> transcript_precorrect.PrecorrectResult:
        raise RuntimeError("boom during precorrect")

    monkeypatch.setattr(transcript_precorrect, "run_precorrect_transcript", boom)
    with pytest.raises(RuntimeError, match="boom during precorrect"):
        steps.precorrect_transcript(project, defaults)
    assert not sidecar.exists()


def test_sidecar_write_oserror_logs_warning_without_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)

    def fail_write(*args: Any, **kwargs: Any) -> Path:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(precorrect_reuse, "write_json_atomic", fail_write)
    with caplog.at_level(logging.WARNING, logger=precorrect_reuse.__name__):
        summary = steps.precorrect_transcript(project, defaults)
    assert "0 glossary, 0 cross-track" in summary
    assert "could not write precorrect reuse sidecar" in caplog.text
    assert not precorrect_reuse.reuse_sidecar_path(project).exists()


@pytest.mark.parametrize(
    "exc",
    [FFmpegPairResolutionError("no ffmpeg"), OSError("missing")],
)
def test_unknown_decoder_fails_closed_never_reads_or_writes_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    sidecar = precorrect_reuse.reuse_sidecar_path(project)
    assert sidecar.is_file()

    def no_decoder() -> tuple[object, ...]:
        raise exc

    monkeypatch.setattr(reuse_common, "ffmpeg_build_id", no_decoder)
    pol = AnalysisPolicy.from_defaults(defaults)
    assert precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=defaults) is None

    calls = _run_spy(monkeypatch)
    summary = steps.precorrect_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith(precorrect_reuse.REUSE_PREFIX)
    assert not sidecar.exists()


@pytest.mark.parametrize(
    "bad_render",
    [
        {"bad": object()},
        {"nan_val": float("nan")},
        {"inf_val": float("inf")},
    ],
)
def test_non_finite_or_unserializable_config_fails_closed(
    tmp_path: Path,
    bad_render: dict[str, Any],
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    pol = AnalysisPolicy.from_defaults(defaults)
    bad_defaults = {**defaults, "render": bad_render}
    assert precorrect_reuse.precorrect_input_key(project, policy=pol, defaults=bad_defaults) is None


def test_real_ffmpeg_pipeline_runner_step_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_files: Counter[Path],
) -> None:
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    calls = _run_spy(monkeypatch)

    # Use PipelineService/steps via PipelineRunner.
    from podcast_mcp.pipeline import PipelineRunner

    runner = PipelineRunner(defaults=defaults)
    run1 = runner.run(project, only_step="precorrect_transcript")
    assert run1.steps[-1].status == "ok"
    assert len(calls) == 1

    calls.clear()
    decoded_files.clear()
    run2 = runner.run(project, only_step="precorrect_transcript")
    assert run2.steps[-1].status == "ok"
    assert calls == []
    assert sum(decoded_files.values()) == 0
    assert (run2.steps[-1].message or "").startswith(precorrect_reuse.REUSE_PREFIX)


def test_algo_version_covers_glossary_edge_punctuation() -> None:
    assert precorrect_reuse.ALGO_VERSION == 6


def _input_digest(project: EpisodeProject, defaults: dict[str, Any]) -> str:
    key = precorrect_reuse.precorrect_input_key(
        project, policy=AnalysisPolicy.from_defaults(defaults), defaults=defaults
    )
    assert key is not None
    return key[0]


def test_learned_add_and_remove_change_the_input_key(tmp_path: Path) -> None:
    defaults = _defaults()
    project = _project_with_fresh_stems(tmp_path, defaults)
    workspace = project.workspace_path()
    empty = _input_digest(project, defaults)
    row = LearnedReplacement("a1b2c3d4e5f6", "wazoo", "Wazzu", "word", "2026-01-01")

    write_learned_replacements(workspace, [row])
    added = _input_digest(project, defaults)
    assert added != empty

    write_learned_replacements(workspace, [])
    assert _input_digest(project, defaults) == empty


def test_learned_add_and_remove_invalidate_an_armed_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_spy(monkeypatch)
    row = LearnedReplacement("a1b2c3d4e5f6", "wazoo", "Wazzu", "word", "2026-01-01")

    write_learned_replacements(project.workspace_path(), [row])
    assert not steps.precorrect_transcript(project, defaults).startswith(
        precorrect_reuse.REUSE_PREFIX
    )
    assert len(calls) == 1
    assert steps.precorrect_transcript(project, defaults).startswith(precorrect_reuse.REUSE_PREFIX)
    assert len(calls) == 1

    calls.clear()
    write_learned_replacements(project.workspace_path(), [])
    assert not steps.precorrect_transcript(project, defaults).startswith(
        precorrect_reuse.REUSE_PREFIX
    )
    assert len(calls) == 1

"""Cross-run and post-assemble pass-2 reuse for ``reconcile_transcript`` (#2890)."""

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
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import reconcile_reuse, reuse_common, transcript_reconcile
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import write_stem_hash
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    ClipMuteRegion,
    EditDecision,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import PipelineRunner, steps
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from test_transcript_reconcile import _echo_stem_project, _voice, _write_stem


def _defaults(mode: str = "reconcile", **heuristics: Any) -> dict[str, Any]:
    defaults = load_defaults()
    analysis = dict(defaults.get("analysis") or {})
    analysis["transcript_mode"] = mode
    if heuristics:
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


def _run_step_spy(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    real = transcript_reconcile.run_reconciliation

    def wrapped(project: EpisodeProject, **kwargs: Any) -> dict[str, Any]:
        calls.append({"track_id": kwargs.get("track_id"), "policy": kwargs.get("policy")})
        return real(project, **kwargs)

    monkeypatch.setattr(transcript_reconcile, "run_reconciliation", wrapped)
    return calls


@pytest.fixture
def decoded_files(monkeypatch: pytest.MonkeyPatch) -> Counter[Path]:
    counts: Counter[Path] = Counter()
    real = FFmpegEngine.decode_full_f32

    def tracked(engine: FFmpegEngine, path: Path, **kwargs: Any) -> np.ndarray:
        counts[path] += 1
        return real(engine, path, **kwargs)

    monkeypatch.setattr(FFmpegEngine, "decode_full_f32", tracked)
    return counts


def test_cold_run_then_reload_reuses_byte_identical_with_zero_decodes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_files: Counter[Path],
) -> None:
    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)
    project_file = tmp_path / "episode.sharecut"
    calls = _run_step_spy(monkeypatch)

    t0 = time.perf_counter()
    first_summary = steps.reconcile_transcript(project, defaults)
    cold_sec = time.perf_counter() - t0
    assert len(calls) == 1
    assert "6 suppressed, 0 unsuppressed, 6 reattributed" in first_summary
    assert not first_summary.startswith("reused reconciliation:")
    assert reconcile_reuse.reuse_sidecar_path(project).is_file()

    save_project(project, project_file)
    reloaded = load_project(project_file)
    decoded_files.clear()
    calls.clear()

    t1 = time.perf_counter()
    second_summary = steps.reconcile_transcript(reloaded, defaults)
    reused_sec = time.perf_counter() - t1
    assert calls == []
    assert sum(decoded_files.values()) == 0
    assert (
        second_summary
        == "reused reconciliation: 0 suppressed, 0 unsuppressed, 0 reattributed, 0 status updates"
    )

    # Compare against a fresh uncached rerun on an identical reloaded project.
    uncached = load_project(project_file)
    reconcile_reuse.forget_reconcile_reuse(uncached)
    uncached_summary = steps.reconcile_transcript(uncached, defaults)
    assert uncached_summary == "0 suppressed, 0 unsuppressed, 0 reattributed, 0 status updates"
    assert reloaded.model_dump(mode="json") == uncached.model_dump(mode="json")
    assert reused_sec < cold_sec


def test_paired_timing_reuse_is_substantially_faster_than_cold(tmp_path: Path) -> None:
    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)
    steps.reconcile_transcript(project, defaults)

    cold_times: list[float] = []
    reused_times: list[float] = []
    for _ in range(3):
        reconcile_reuse.forget_reconcile_reuse(project)
        t0 = time.perf_counter()
        summary_cold = steps.reconcile_transcript(project, defaults)
        cold_times.append(time.perf_counter() - t0)
        assert not summary_cold.startswith("reused reconciliation:")

        t1 = time.perf_counter()
        summary_reused = steps.reconcile_transcript(project, defaults)
        reused_times.append(time.perf_counter() - t1)
        assert summary_reused.startswith("reused reconciliation:")

    assert statistics.median(reused_times) < statistics.median(cold_times) / 2.0


def test_pipeline_runner_pass2_reuses_when_assemble_is_noop_and_recomputes_when_rendered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    monkeypatch.setattr(steps, "schedule_stem_waveforms", lambda *_a, **_k: None)

    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)
    calls = _run_step_spy(monkeypatch)
    runner = PipelineRunner(defaults=defaults)

    # Pass 1 populates reuse.json.
    run1 = runner.run(project, only_step="reconcile_transcript")
    assert run1.steps[-1].status == "ok"
    assert len(calls) == 1

    # No-op assemble_timeline leaves stems and reconciliation fresh -> pass 2 reuses cleanly.
    calls.clear()
    run_assemble = runner.run(project, only_step="assemble_timeline")
    assert run_assemble.steps[-1].message == "0 rendered, 2 cached (2 total)"
    assert project.reconciliation_stale is False

    run2 = runner.run(project, only_step="reconcile_transcript")
    assert calls == []
    assert (run2.steps[-1].message or "").startswith("reused reconciliation:")

    # When assemble_timeline renders a stem (stale/missing stem), pass 2 must recompute.
    (project.artifacts_dir() / "tracks" / "host.wav").unlink()
    run_assemble_render = runner.run(project, only_step="assemble_timeline")
    assert "rendered" in (run_assemble_render.steps[-1].message or "")
    assert not (run_assemble_render.steps[-1].message or "").startswith("0 rendered")
    assert project.reconciliation_stale is True

    calls.clear()
    run3 = runner.run(project, only_step="reconcile_transcript")
    assert len(calls) == 1
    assert not (run3.steps[-1].message or "").startswith("reused reconciliation:")


@pytest.mark.parametrize("mode", ["flag", "suggest"])
def test_flag_and_suggest_modes_reuse_exact_would_be_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decoded_files: Counter[Path],
    mode: str,
) -> None:
    defaults = _defaults(mode)
    project = _project_with_fresh_stems(tmp_path, defaults)
    calls = _run_step_spy(monkeypatch)

    first = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert "6 suppressed, 0 unsuppressed, 6 reattributed" in first
    # Non-reconcile modes tag audibility_status without suppressing words.
    host = project.transcript_for_track("host")
    assert host is not None
    assert all(w.suppressed is False for w in host.words)
    assert [w.audibility_status for w in host.words[:6]] == ["bleed"] * 6

    decoded_files.clear()
    calls.clear()
    second = steps.reconcile_transcript(project, defaults)
    assert calls == []
    assert sum(decoded_files.values()) == 0
    assert (
        second
        == "reused reconciliation: 6 suppressed, 0 unsuppressed, 6 reattributed, 0 status updates"
    )

    # Compare against an uncached rerun in the same mode.
    uncached = project.model_copy(deep=True)
    reconcile_reuse.forget_reconcile_reuse(uncached)
    uncached_summary = steps.reconcile_transcript(uncached, defaults)
    assert uncached_summary == "6 suppressed, 0 unsuppressed, 6 reattributed, 0 status updates"
    assert project.model_dump(mode="json") == uncached.model_dump(mode="json")


def test_off_mode_removes_sidecar_and_switching_back_recomputes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)
    calls = _run_step_spy(monkeypatch)

    steps.reconcile_transcript(project, defaults)
    sidecar = reconcile_reuse.reuse_sidecar_path(project)
    assert sidecar.is_file()

    off_defaults = _defaults("off")
    off_summary = steps.reconcile_transcript(project, off_defaults)
    assert off_summary == "skipped (transcript_mode=off)"
    assert not sidecar.exists()

    # Switching back to reconcile must recompute (sidecar was deleted) and re-arm reuse.
    calls.clear()
    back = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not back.startswith("reused reconciliation:")
    assert sidecar.is_file()

    # Also verify reconcile_with_reuse directly in off mode deletes sidecar.
    res = reconcile_reuse.reconcile_with_reuse(
        project, policy=AnalysisPolicy(transcript_mode="off"), defaults=off_defaults
    )
    assert res == {
        "suppress_count": 0,
        "unsuppress_count": 0,
        "reattribute_count": 0,
        "status_updates": 0,
        "applied": False,
        "reused": False,
    }
    assert not sidecar.exists()


def _setup_armed_project(tmp_path: Path) -> tuple[EpisodeProject, dict[str, Any]]:
    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)
    steps.reconcile_transcript(project, defaults)
    assert reconcile_reuse.reuse_sidecar_path(project).is_file()
    return project, defaults


def test_invalidation_raw_media_atomic_replace_with_restored_mtime_and_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_step_spy(monkeypatch)

    raw_host = tmp_path / "raw" / "host.wav"
    orig_stat = raw_host.stat()
    orig_bytes = raw_host.read_bytes()
    replacement = tmp_path / "raw" / "host.tmp.wav"
    replacement.write_bytes(orig_bytes)
    os.utime(replacement, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    os.replace(replacement, raw_host)
    assert raw_host.stat().st_size == orig_stat.st_size
    assert raw_host.stat().st_mtime_ns == orig_stat.st_mtime_ns

    summary = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")


@pytest.mark.parametrize(
    "stem_mutation",
    ["modified", "removed", "newly_rendered"],
)
def test_invalidation_fresh_stem_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stem_mutation: str,
) -> None:
    defaults = _defaults("reconcile")
    if stem_mutation == "newly_rendered":
        # Start without stems so pass 1 records [tid, None], then render stem.
        project = _echo_stem_project(tmp_path)
        for tid in ("host", "guest"):
            stem = project.artifacts_dir() / "tracks" / f"{tid}.wav"
            if stem.exists():
                stem.unlink()
        steps.reconcile_transcript(project, defaults)
        assert reconcile_reuse.reuse_sidecar_path(project).is_file()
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

    calls = _run_step_spy(monkeypatch)
    summary = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")


@pytest.mark.parametrize(
    "policy_kwargs",
    [
        {"bleed_dominance_db": 9.0},
        {"bleed_text_match_enabled": False},
        {"mode": "flag"},
    ],
)
def test_invalidation_analysis_policy_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policy_kwargs: dict[str, Any],
) -> None:
    project, _ = _setup_armed_project(tmp_path)
    calls = _run_step_spy(monkeypatch)
    changed_defaults = _defaults(**policy_kwargs)
    summary = steps.reconcile_transcript(project, changed_defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")


@pytest.mark.parametrize(
    "word_field",
    [
        "text",
        "timing",
        "suppressed",
        "audibility_locked",
        "ignored",
        "suspect_hallucination",
    ],
)
def test_invalidation_word_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    word_field: str,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_step_spy(monkeypatch)
    w = project.transcripts[1].words[0]
    if word_field == "text":
        w.text = "changed"
    elif word_field == "timing":
        w.start += 0.05
        w.end += 0.05
    elif word_field == "suppressed":
        w.suppressed = not w.suppressed
    elif word_field == "audibility_locked":
        w.audibility_locked = True
    elif word_field == "ignored":
        w.ignored = True
    elif word_field == "suspect_hallucination":
        w.suspect_hallucination = True

    summary = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")


@pytest.mark.parametrize(
    "project_mutation",
    [
        "reconciliation_stale",
        "hash_changed",
        "hash_cleared",
        "combined_none",
        "track_speaker",
        "clip_changed",
        "mute_region",
        "gain_db",
        "processing_chain",
        "automation_envelope",
        "applied_edit",
    ],
)
def test_invalidation_project_and_timeline_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    project_mutation: str,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    calls = _run_step_spy(monkeypatch)

    if project_mutation == "reconciliation_stale":
        project.reconciliation_stale = True
    elif project_mutation == "hash_changed":
        project.last_reconciliation_hash = "deadbeef"
    elif project_mutation == "hash_cleared":
        project.last_reconciliation_hash = None
    elif project_mutation == "combined_none":
        project.combined_transcript = None
    elif project_mutation == "track_speaker":
        project.tracks[0].speaker = "Renamed Speaker"
    elif project_mutation == "clip_changed":
        project.clips[0].timeline_start += 0.25
    elif project_mutation == "mute_region":
        project.clips[0].mute_regions.append(ClipMuteRegion(start_s=1.0, end_s=2.0))
    elif project_mutation == "gain_db":
        project.tracks[0].gain_db = 3.0
    elif project_mutation == "processing_chain":
        project.processing_chains.append(
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="highpass", params={"frequency_hz": 80})],
            )
        )
    elif project_mutation == "automation_envelope":
        project.automation_envelopes.append(
            AutomationEnvelope(
                track_id="host",
                points=[AutomationPoint(id="p1", time=0.0, value=0.5)],
            )
        )
    elif project_mutation == "applied_edit":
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

    summary = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")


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
                "mode": "reconcile",
                "suppress_count": 0,
                "unsuppress_count": 0,
                "reattribute_count": 0,
            }
        ),
        json.dumps(
            {
                "version": 1,
                "key": "k",
                "mode": "reconcile",
                "suppress_count": True,
                "unsuppress_count": 0,
                "reattribute_count": 0,
            }
        ),
        json.dumps(
            {
                "version": 1,
                "key": "k",
                "mode": "reconcile",
                "suppress_count": -1,
                "unsuppress_count": 0,
                "reattribute_count": 0,
            }
        ),
        json.dumps(
            {
                "version": 1,
                "key": "k",
                "mode": "reconcile",
                "suppress_count": 1,
                "unsuppress_count": 0,
                "reattribute_count": 0,
            }
        ),
    ],
)
def test_fail_closed_invalid_or_bool_sidecar_recomputes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_payload: str,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    sidecar = reconcile_reuse.reuse_sidecar_path(project)
    # Match exact key when testing bool/negative/nonzero counts so those checks are hit directly.
    pol = AnalysisPolicy.from_defaults(defaults)
    key_info = reconcile_reuse.reconcile_input_key(project, policy=pol, defaults=defaults)
    assert key_info is not None
    payload_text = bad_payload.replace('"key": "k"', f'"key": "{key_info[0]}"')
    sidecar.write_text(payload_text, encoding="utf-8")

    calls = _run_step_spy(monkeypatch)
    summary = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")


def test_fail_closed_symlinks_and_outside_workspace_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    pol = AnalysisPolicy.from_defaults(defaults)
    outside = tmp_path.parent / f"{tmp_path.name}_outside.wav"
    outside.write_bytes((tmp_path / "raw" / "host.wav").read_bytes())

    # 1. Symlinked reuse.json is ignored and recomputes.
    sidecar = reconcile_reuse.reuse_sidecar_path(project)
    real_sidecar = tmp_path / "real_reuse.json"
    real_sidecar.write_text(sidecar.read_text(encoding="utf-8"), encoding="utf-8")
    sidecar.unlink()
    sidecar.symlink_to(real_sidecar)
    calls = _run_step_spy(monkeypatch)
    summary = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")
    # Write replaced symlink with real file.
    assert not sidecar.is_symlink()

    # 2. Symlinked media file fails reconcile_input_key closed.
    media_link = tmp_path / "raw" / "linked_source.wav"
    media_link.symlink_to(tmp_path / "raw" / "host.wav")
    project.sources.append(SourceRecording(id="linked", path="raw/linked_source.wav"))
    assert reconcile_reuse.reconcile_input_key(project, policy=pol, defaults=defaults) is None

    # 3. Path escaping workspace fails resolve_regular_file and reconcile_input_key closed.
    assert reconcile_reuse.resolve_regular_file(project, f"../{outside.name}") is None
    assert reconcile_reuse.resolve_regular_file(project, outside) is None
    project.sources[-1].path = f"../{outside.name}"
    assert reconcile_reuse.reconcile_input_key(project, policy=pol, defaults=defaults) is None


def test_mid_run_audio_stamp_drift_prevents_writing_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)
    pol = AnalysisPolicy.from_defaults(defaults)
    real_run = transcript_reconcile.run_reconciliation

    def run_and_drift(proj: EpisodeProject, **kwargs: Any) -> dict[str, Any]:
        out = real_run(proj, **kwargs)
        raw_host = tmp_path / "raw" / "host.wav"
        _write_stem(raw_host, _voice(20.0, seed=42))
        return out

    monkeypatch.setattr(transcript_reconcile, "run_reconciliation", run_and_drift)
    reconcile_reuse.reconcile_with_reuse(project, policy=pol, defaults=defaults)
    assert not reconcile_reuse.reuse_sidecar_path(project).exists()


def test_exception_inside_run_reconciliation_deletes_prior_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    sidecar = reconcile_reuse.reuse_sidecar_path(project)
    assert sidecar.is_file()
    # Invalidate key so miss path triggers forget_reconcile_reuse then run_reconciliation.
    project.reconciliation_stale = True

    def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("boom during reconciliation")

    monkeypatch.setattr(transcript_reconcile, "run_reconciliation", boom)
    with pytest.raises(RuntimeError, match="boom during reconciliation"):
        steps.reconcile_transcript(project, defaults)
    assert not sidecar.exists()


def test_sidecar_write_oserror_logs_warning_without_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)

    def fail_write(*args: Any, **kwargs: Any) -> Path:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(reconcile_reuse, "write_json_atomic", fail_write)
    with caplog.at_level(logging.WARNING, logger=reconcile_reuse.__name__):
        summary = steps.reconcile_transcript(project, defaults)
    assert "6 suppressed" in summary
    assert "could not write reconcile reuse sidecar" in caplog.text
    assert not reconcile_reuse.reuse_sidecar_path(project).exists()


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
    sidecar = reconcile_reuse.reuse_sidecar_path(project)
    assert sidecar.is_file()

    def no_decoder() -> tuple[object, ...]:
        raise exc

    monkeypatch.setattr(reuse_common, "ffmpeg_build_id", no_decoder)
    pol = AnalysisPolicy.from_defaults(defaults)
    assert reconcile_reuse.reconcile_input_key(project, policy=pol, defaults=defaults) is None

    calls = _run_step_spy(monkeypatch)
    summary = steps.reconcile_transcript(project, defaults)
    assert len(calls) == 1
    assert not summary.startswith("reused reconciliation:")
    assert not sidecar.exists()


def test_unserializable_render_config_fails_closed(tmp_path: Path) -> None:
    project, defaults = _setup_armed_project(tmp_path)
    pol = AnalysisPolicy.from_defaults(defaults)
    bad_defaults = {**defaults, "render": {"bad": object()}}
    assert reconcile_reuse.reconcile_input_key(project, policy=pol, defaults=bad_defaults) is None


def test_missing_media_or_evidence_skipped_prevents_recording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = _defaults("reconcile")
    project = _project_with_fresh_stems(tmp_path, defaults)
    pol = AnalysisPolicy.from_defaults(defaults)

    # allow_record=False (evidence_skipped non-empty) must not write reuse.json.
    reconcile_reuse.reconcile_with_reuse(project, policy=pol, defaults=defaults, allow_record=False)
    assert not reconcile_reuse.reuse_sidecar_path(project).exists()

    # Non-dialogue track without transcripts is ignored, while dialogue missing media fails closed.
    project.tracks.append(
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/missing_music.wav"),
        )
    )
    assert reconcile_reuse.reconcile_input_key(project, policy=pol, defaults=defaults) is not None

    with patch.object(
        reconcile_reuse, "resolve_regular_file", wraps=reconcile_reuse.resolve_regular_file
    ):
        project.tracks[0].room_tone = MediaAsset(path="raw/missing_bed.wav")
        assert reconcile_reuse.reconcile_input_key(project, policy=pol, defaults=defaults) is None

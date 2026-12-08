"""Tests for batch audition_context, token deduplication, top-level verdict, and compare echo skip (#5604)."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import numpy as np
import pytest
from pydantic import TypeAdapter

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import audition_context as audition_mod
from podcast_mcp.edits.audition_batch import (
    BATCH_SCHEMA_ID,
    MAX_BATCH_WINDOWS,
    build_audition_batch,
    compute_audition_verdict,
)
from podcast_mcp.mcp.tools.play import audition_context_tool
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document.play_compose_results import AuditionBatchReport
from podcast_mcp.util.coded_error import CodedValueError

_BATCH_ADAPTER = TypeAdapter(AuditionBatchReport)


def _write_wav(path: Path, samples: np.ndarray, sr: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _seed_project(
    minimal_project: Path, tmp_workspace: Path, *, duration: float = 12.0
) -> EpisodeProject:
    sr = 16_000
    t = np.arange(int(duration * sr), dtype=np.float64) / sr
    host_sig = 0.15 * np.sin(2 * np.pi * 200.0 * t)
    guest_sig = 0.12 * np.sin(2 * np.pi * 310.0 * t)
    _write_wav(tmp_workspace / "raw" / "host.wav", host_sig, sr=sr)
    _write_wav(tmp_workspace / "raw" / "guest.wav", guest_sig, sr=sr)

    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=duration),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=duration),
        ),
    ]
    project.clips = [
        Clip(id="c-h", track_id="host", source_start=0.0, source_end=duration, timeline_start=0.0),
        Clip(id="c-g", track_id="guest", source_start=0.0, source_end=duration, timeline_start=0.0),
    ]
    project.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"cutoff_hz": 80})],
        ),
        ProcessingChain(
            track_id="guest",
            effects=[ProcessingEffect(effect="highpass", params={"cutoff_hz": 80})],
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            word_aligner="forced",
            words=[
                TranscriptWord(text=f"word{i}", start=i * 2.0 + 0.2, end=i * 2.0 + 0.6)
                for i in range(5)
            ],
        ),
        Transcript(
            track_id="guest",
            word_aligner="forced",
            words=[
                TranscriptWord(text=f"reply{i}", start=i * 2.0 + 0.8, end=i * 2.0 + 1.2)
                for i in range(5)
            ],
        ),
    ]
    save_project(project, minimal_project)
    return project


def test_batch_five_windows_deduplicates_shared_metadata_and_cuts_payload_bytes(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    _seed_project(minimal_project, tmp_workspace)
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)
    windows = [(i * 2.0, i * 2.0 + 1.8) for i in range(5)]

    singles = [svc.audition_context(a, b, detail="summary", include_dsp=False) for a, b in windows]
    batch = svc.audition_context_batch(windows=windows, detail="summary", include_dsp=False)
    _BATCH_ADAPTER.validate_python(batch)

    assert batch["schema"] == BATCH_SCHEMA_ID
    assert batch["window_count"] == 5
    assert len(batch["windows"]) == 5
    # Stale/missing stems with no non-staleness issues -> stale_blind
    assert batch["verdict"] == "stale_blind"
    assert batch["actionable_issues"] == []

    # Episode-level shared metadata emitted once
    shared = batch["shared"]
    assert shared["render_status"] == singles[0]["render_status"]
    assert set(shared["effects_by_track"]) == {"host", "guest"}
    assert len(shared["effects_by_track"]["host"]) == 1
    assert "cannot_hear" in shared["limits"]
    # Repeated 183-char prosody.hint is deduplicated into shared.prosody_hints (1 unique hint)
    assert len(shared["prosody_hints"]) == 1
    hint_id = next(iter(shared["prosody_hints"]))

    for idx, win_row in enumerate(batch["windows"]):
        assert win_row["index"] == idx
        assert win_row["verdict"] == "stale_blind"
        assert "render_status" not in win_row
        assert "limits" not in win_row
        assert "warnings" not in win_row
        assert "timeline_start" not in win_row
        for tr in win_row["tracks"]:
            assert "effects" not in tr
            assert "hint" not in tr["prosody"]
            assert tr["prosody"]["hint_ref"] == hint_id
        for hyp in win_row["hypotheses"]:
            # Window-matching hypothesis window is omitted
            assert "window" not in hyp

    # Total serialized JSON size is substantially smaller than 5 individual calls
    singles_bytes = sum(len(json.dumps(s, separators=(",", ":"))) for s in singles)
    batch_bytes = len(json.dumps(batch, separators=(",", ":")))
    assert batch_bytes < singles_bytes * 0.75


def test_batch_edit_ids_and_mcp_windows_surface_verdict_and_single_hold_check(
    minimal_project: Path, tmp_workspace: Path, monkeypatch
) -> None:
    project = _seed_project(minimal_project, tmp_workspace)
    project.edit_decisions = [
        EditDecision(
            id="e1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=1.4,
            applied=False,
            reason="filler",
        ),
        EditDecision(
            id="e2",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=5.0,
            end=5.4,
            applied=False,
            reason="filler",
        ),
    ]
    save_project(project, minimal_project)

    check_calls = 0
    from podcast_mcp.services.document.edit import EditService

    orig_check = EditService.check_proposed

    def _counting_check(self, ids):
        nonlocal check_calls
        check_calls += 1
        return orig_check(self, ids)

    monkeypatch.setattr(EditService, "check_proposed", _counting_check)

    raw = audition_context_tool(
        str(minimal_project),
        detail="summary",
        windows=[{"edit_id": "e1", "pad_sec": 0.4}, {"edit_id": "e2", "pad_sec": 0.4}],
    )
    assert isinstance(raw, str)
    parsed = json.loads(raw)
    _BATCH_ADAPTER.validate_python(parsed)
    assert check_calls == 1
    assert [w["edit_id"] for w in parsed["windows"]] == ["e1", "e2"]
    assert parsed["windows"][0]["window"]["start"] == pytest.approx(0.6)
    assert parsed["windows"][0]["window"]["end"] == pytest.approx(1.8)

    with pytest.raises(CodedValueError) as exc_info:
        audition_context_tool(
            str(minimal_project),
            windows=[{"start_sec": 0.0, "end_sec": 1.0}],
            include_audio=True,
        )
    assert exc_info.value.code == "invalid_batch_options"


def test_compute_audition_verdict_distinguishes_clean_stale_blind_and_needs_attention() -> None:
    clean_report = {
        "hypotheses": [],
        "render_status": {"needs_rerender": False, "reconciliation_stale": False},
        "limits": ["cannot_hear"],
        "tracks": [{"track_id": "host", "speech_activity": {"status": "measured"}}],
        "join_continuity": [{"track_id": "host", "join_sec": 1.0, "verdict": "pass", "risk": 0.1}],
    }
    assert compute_audition_verdict(clean_report) == ("clean", [])

    stale_report = {
        **clean_report,
        "render_status": {"needs_rerender": True, "reconciliation_stale": False},
    }
    assert compute_audition_verdict(stale_report) == ("stale_blind", [])

    attention_report = {
        **stale_report,
        "hypotheses": [
            {
                "code": "speech_crosses_cut",
                "severity": "warn",
                "tracks": ["host"],
                "meaning": "Voiced speech crosses cut",
                "next": {"tools": ["trim_clip_edge_tool"]},
            }
        ],
    }
    verdict, issues = compute_audition_verdict(attention_report)
    assert verdict == "needs_attention"
    assert [i["code"] for i in issues] == ["speech_crosses_cut"]

    join_fail_report = {
        **clean_report,
        "join_continuity": [{"track_id": "host", "join_sec": 2.0, "verdict": "fail", "risk": 0.8}],
    }
    jverdict, jissues = compute_audition_verdict(join_fail_report)
    assert jverdict == "needs_attention"
    assert jissues[0]["code"] == "join_continuity_fail"
    assert jissues[0]["severity"] == "error"


def test_batch_rejects_empty_and_oversized_window_lists(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    project = _seed_project(minimal_project, tmp_workspace)
    with pytest.raises(CodedValueError) as empty_exc:
        build_audition_batch(project, windows=[], defaults=load_defaults())
    assert empty_exc.value.code == "batch_windows_empty"

    too_many = [(0.0, 1.0)] * (MAX_BATCH_WINDOWS + 1)
    with pytest.raises(CodedValueError) as big_exc:
        build_audition_batch(project, windows=too_many, defaults=load_defaults())
    assert big_exc.value.code == "batch_too_large"


def test_compare_edit_id_skips_duplicate_echo_scan_on_suggested_side(
    minimal_project: Path, tmp_workspace: Path, monkeypatch
) -> None:
    project = _seed_project(minimal_project, tmp_workspace, duration=3.0)
    # Keep guest silent during [1.3, 1.7] so the session remove previews cleanly without peer-speech hold.
    project.transcripts[1].words = []
    project.edit_decisions = [
        EditDecision(
            id="cut-1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.3,
            end=1.7,
            applied=False,
            reason="filler",
        )
    ]
    save_project(project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    echo_calls = 0
    orig_profiles = audition_mod.echo_profiles

    def _counting_echo_profiles(*args, **kwargs):
        nonlocal echo_calls
        echo_calls += 1
        return orig_profiles(*args, **kwargs)

    monkeypatch.setattr(audition_mod, "echo_profiles", _counting_echo_profiles)

    PlayService(ws).audition_context(0.0, 2.5, fresh=True)
    single_side_calls = echo_calls
    assert single_side_calls > 0

    echo_calls = 0
    report = PlayService(ws).audition_context(0.0, 2.5, fresh=True, compare_edit_id="cut-1")
    assert "comparison" in report
    # Only the Current side ran _echo_hypotheses; Suggested skipped the duplicate stem echo scan.
    assert echo_calls == single_side_calls


def test_batch_edit_id_resolves_multi_recording_source_id_and_duplicate_placements(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    project = _seed_project(minimal_project, tmp_workspace, duration=10.0)
    sr = 16_000
    t = np.arange(int(10.0 * sr), dtype=np.float64) / sr
    _write_wav(tmp_workspace / "raw" / "host_r2.wav", 0.14 * np.sin(2 * np.pi * 260.0 * t), sr=sr)
    project.sources = [SourceRecording(id="r2", path="raw/host_r2.wav", duration_sec=10.0)]
    project.clips = [
        Clip(id="c-r1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(
            id="c-r2",
            track_id="host",
            source_id="r2",
            source_start=0.0,
            source_end=10.0,
            timeline_start=10.0,
        ),
        Clip(id="c-g", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
    ]
    project.edit_decisions = [
        EditDecision(
            id="rm-r2",
            track_id="host",
            source_id="r2",
            type=EditDecisionType.REMOVE,
            start=2.0,
            end=3.0,
            applied=False,
        ),
        EditDecision(
            id="mute-r2",
            track_id="host",
            source_id="r2",
            type=EditDecisionType.MUTE,
            start=4.0,
            end=5.0,
            applied=False,
        ),
    ]
    save_project(project, minimal_project)

    batch = build_audition_batch(
        project,
        edit_ids=["rm-r2", "mute-r2"],
        pad_sec=0.5,
        include_dsp=False,
        defaults=load_defaults(),
    )
    assert batch["windows"][0]["window"]["start"] == pytest.approx(11.5)
    assert batch["windows"][0]["window"]["end"] == pytest.approx(13.5)
    assert batch["windows"][1]["window"]["start"] == pytest.approx(13.5)
    assert batch["windows"][1]["window"]["end"] == pytest.approx(15.5)


def test_batch_applied_edit_id_resolves_shifted_current_seam_and_long_tangent_cut(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    from podcast_mcp.edits.cut_application import approve_edits

    # 80s project with silence on guest so cuts apply cleanly
    project = _seed_project(minimal_project, tmp_workspace, duration=80.0)
    project.transcripts = [
        Transcript(track_id="host", word_aligner="forced", words=[]),
        Transcript(track_id="guest", word_aligner="forced", words=[]),
    ]
    # Use low-amplitude room tone so cuts have no voiced-speech holds
    sr = 16_000
    quiet = np.zeros(int(80.0 * sr), dtype=np.float64)
    _write_wav(tmp_workspace / "raw" / "host.wav", quiet, sr=sr)
    _write_wav(tmp_workspace / "raw" / "guest.wav", quiet, sr=sr)
    project.edit_decisions = [
        EditDecision(
            id="cut-late",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=10.0,
            end=10.5,
            applied=False,
            reason="filler",
        ),
        EditDecision(
            id="cut-early",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=5.0,
            applied=False,
            reason="tangent",
        ),
        EditDecision(
            id="cut-long",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=12.0,
            end=77.0,
            applied=False,
            reason="long_tangent",
        ),
    ]
    defaults = load_defaults()
    # Apply cut-late first (at 10.0s), then cut-early (removes 4.0s -> shifts cut-late seam left to 6.0s),
    # then cut-long (65s cut whose post-cut seam is a point at 7.5s, NOT a 66s window!).
    assert approve_edits(project, ["cut-late"], defaults=defaults) == 1
    assert approve_edits(project, ["cut-early"], defaults=defaults) == 1
    assert approve_edits(project, ["cut-long"], defaults=defaults) == 1
    save_project(project, minimal_project)

    batch = build_audition_batch(
        project,
        edit_ids=["cut-late", "cut-long"],
        pad_sec=0.5,
        detail="full",
        defaults=defaults,
    )
    _BATCH_ADAPTER.validate_python(batch)

    # cut-late shifted from 10.0s -> 6.0s; window is [5.5, 6.5] and catches the join at 6.0s
    w0 = batch["windows"][0]
    assert w0["window"]["start"] == pytest.approx(5.5)
    assert w0["window"]["end"] == pytest.approx(6.5)
    assert any(
        j["track_id"] == "host" and j["join_sec"] == pytest.approx(6.0, abs=0.05)
        for j in w0["join_continuity"]
    )

    # cut-long removed 65s; post-cut seam is a point at ~7.5s, so window is ~1.0s (never window_too_long!)
    w1 = batch["windows"][1]
    assert w1["window"]["end"] - w1["window"]["start"] <= 2.0
    assert not any("window_too_long" in str(h.get("evidence", "")) for h in w1["hypotheses"])
    assert any(j["track_id"] == "host" for j in w1["join_continuity"])


def test_batch_point_split_tiny_pad_and_bare_string_guards(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    project = _seed_project(minimal_project, tmp_workspace, duration=6.0)
    project.edit_decisions = [
        EditDecision(
            id="sp-1",
            track_id="host",
            type=EditDecisionType.SPLIT,
            timebase="timeline",
            start=2.0,
            end=2.0,
            applied=False,
        )
    ]
    save_project(project, minimal_project)

    # A1: sub-50us pad on a point split must not round to empty (2.0, 2.0)
    batch = build_audition_batch(
        project,
        edit_ids=["sp-1"],
        pad_sec=1e-5,
        include_dsp=False,
        defaults=load_defaults(),
    )
    win = batch["windows"][0]["window"]
    assert win["end"] > win["start"]

    # A2: bare string/mapping for edit_ids or windows rejected cleanly
    with pytest.raises(CodedValueError) as exc1:
        build_audition_batch(project, edit_ids="sp-1", defaults=load_defaults())
    assert exc1.value.code == "invalid_batch_window"

    bad_windows: object = {"start_sec": 0.0, "end_sec": 1.0}
    with pytest.raises(CodedValueError) as exc2:
        build_audition_batch(
            project,
            windows=bad_windows,
            defaults=load_defaults(),
        )
    assert exc2.value.code == "invalid_batch_window"

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.util.wav import pcm_wav_header
from script_loader import load_script

proof = load_script("record_session_proof", register=True)
cli = load_script("benchmark_record_session", register=True)
ROOT = Path(__file__).resolve().parents[1]


def test_two_hour_plan_uses_normal_keeper_limits_and_recording_clock():
    plans = proof.segments(3600)
    frames_per_part = proof.KEEPER_SAMPLE_RATE * 30
    proof._validate_parts(plans, frames_per_part)
    assert len(plans) == 4
    host0, host1, guest0, guest1 = plans
    assert host0.frames == host1.frames == 3600 * 48000
    assert guest0.clock_ppm == guest1.clock_ppm == 50
    assert guest0.physical_origin_ms == 125 and guest1.physical_origin_ms == 3_600_225
    assert host1.join_offset_ms == 3_600_000 and guest1.join_offset_ms == 3_600_200
    assert host0.marker_physical_ms == guest0.marker_physical_ms == (1000, 1_800_000, 3_599_000)
    assert (
        host1.marker_physical_ms == guest1.marker_physical_ms == (3_601_000, 5_400_000, 7_199_000)
    )
    assert all(plan.frames * 2 + 44 < proof.RECORD_UPLOAD_MAX_ASSEMBLED for plan in plans)
    # The nominal 48 kHz WAV header represents the actual fast guest clock as
    # a longer file, independent of declared join metadata.
    guest_end = guest1.marker_frames[-1] / 48 + guest1.join_offset_ms
    assert guest_end - host1.marker_physical_ms[-1] == pytest.approx(154.938, abs=0.03)


@pytest.mark.parametrize("duration", [0, 1, 3601])
def test_bad_segment_duration_rejected(duration):
    with pytest.raises(ValueError, match="segment duration"):
        proof.segments(duration)


def test_part_count_and_size_limits_are_enforced():
    plans = proof.segments(4)
    with pytest.raises(ValueError, match="Part size"):
        proof._validate_parts(plans, proof.record_upload_max_part_bytes())
    with pytest.raises(ValueError, match="at least two parts"):
        proof._validate_parts(plans, 4 * 48000)
    with pytest.raises(ValueError, match="segment limit"):
        proof._validate_parts(plans, 1)


def test_chunk_boundaries_do_not_change_pcm_or_marker_positions(tmp_path):
    plan = proof.segments(4)[-1]
    # Straddle odd sample boundaries and ensure the hash is independent of chunk size.
    a, b = 48_001, 39_997
    pcm = b"".join(plan.parts(a))
    assert pcm == b"".join(plan.parts(b))
    wav = pcm_wav_header(len(pcm)) + pcm
    assert hashlib.sha256(wav).hexdigest() == plan.wav_hash(a) == plan.wav_hash(b)
    path = tmp_path / "keeper.wav"
    path.write_bytes(wav)
    detected = proof._scan_markers(path, plan.frames, b)
    assert detected == plan.marker_frames
    # Verification scans the persisted PCM, not just the independent marker plan.
    damaged = np.frombuffer(pcm, dtype="<i2").copy()
    damaged[detected[0]] = 0
    path.write_bytes(pcm_wav_header(len(pcm)) + damaged.tobytes())
    with pytest.raises(ValueError, match="Missing or duplicate"):
        proof._scan_markers(path, plan.frames, b)


def test_marker_difference_reports_unknown_when_played_marker_missing():
    rows = [
        {
            "role": "guest",
            "markers": [
                {"physical_recording_ms": 1000, "timeline_ms": 1030},
                {"physical_recording_ms": 500, "timeline_ms": None},
            ],
        },
        {
            "role": "host",
            "markers": [
                {"physical_recording_ms": 500, "timeline_ms": 500},
                {"physical_recording_ms": 1000, "timeline_ms": 1000},
            ],
        },
    ]
    report = proof.marker_residuals(rows)
    assert report["end_marker_ms"] == 30
    assert report["max_abs_ms"] == 30
    assert not report["all_markers_mapped"]
    assert report["markers"][0]["guest_minus_host_ms"] is None


def test_isolated_state_redirects_private_storage_and_restores_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "original.sqlite"))
    monkeypatch.setenv("PODCAST_RELAY_URL", "https://example.invalid")
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with cli.isolated_state(scratch):
        for name in (
            "HOME",
            "USERPROFILE",
            "PODCAST_CONFIG_DIR",
            "PODCAST_MCP_CACHE",
            "PODCAST_SHARE_REGISTRY",
            "PODCAST_SHARE_IDENTITY",
            "PODCAST_WORKSPACE_ROOT",
            "PODCAST_RELAY_CONFIG",
            "HF_HOME",
        ):
            assert Path(os.environ[name]).is_relative_to(scratch)
        assert "PODCAST_RELAY_URL" not in os.environ
        assert os.environ["PODCAST_RATE_LIMIT"] == "1"
    assert os.environ["PODCAST_SHARE_REGISTRY"] == str(tmp_path / "original.sqlite")
    assert os.environ["PODCAST_RELAY_URL"] == "https://example.invalid"
    assert not (tmp_path / "original.sqlite").exists()


def test_short_local_recording_recovery_uses_production_services(tmp_path):
    output = tmp_path / "report.json"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "benchmark_record_session.py"),
            "--output",
            str(output),
            "--scratch-parent",
            str(scratch),
            "--segment-seconds",
            "4",
            "--part-seconds",
            "1",
        ],
        capture_output=True,
        env={**os.environ, "PODCAST_RATE_LIMIT": "1"},
        text=True,
        check=False,
        timeout=45,
    )
    assert result.returncode == 0, output.read_text() if output.exists() else result.stderr
    assert "HTTP Request:" not in result.stdout + result.stderr
    assert "/api/rec/" not in result.stdout + result.stderr
    report = json.loads(output.read_text())
    assert report["complete"] and report["local_synthetic_only"] and not report["owner_acceptance"]
    assert report["recording_seconds"] == 8
    assert report["registered_keepers"] == 4
    assert report["guest_before_recovery"]["recovery_status"] == "sending"
    assert report["guest_before_recovery"]["missing_takes"] == [0]
    assert report["recovery"]["before"] == {
        "acked_parts": 2,
        "expected_parts": 4,
        "file_ack": False,
        "landed": False,
    }
    assert report["recovery"]["final"] == {"file_ack": True, "landed": True, "land_failed": False}
    assert report["guest_after_recovery"] == {
        "recovery_status": "received",
        "missing_takes": [],
        "landed_takes": [0],
    }
    assert report["initial_marker_residuals"]["all_markers_mapped"]
    assert report["initial_marker_residuals"]["end_marker_ms"] == pytest.approx(-24.85417, abs=0.03)
    assert report["duration_drift_hint_ms"] > abs(
        report["initial_marker_residuals"]["end_marker_ms"]
    )
    assert report["alignment"]["ran"] and report["alignment"]["artifact_available"]
    assert report["alignment"]["transcript_free"]
    assert not report["alignment"]["end_within_proposed_ceiling"]
    assert list(scratch.iterdir()) == []

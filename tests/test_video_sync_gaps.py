"""Gap-closing tests for GCC-PHAT guards, low-rate audio, window rounding, and waterfall skips."""

from __future__ import annotations

import numpy as np
import pytest
from tests.test_video_sync import _make_shifted_pair

from podcast_mcp.engines import video_sync
from podcast_mcp.engines.video_sync import (
    LedgerAnchor,
    TimecodeInfo,
    estimate_drift_and_steps,
    measure_camera_sync,
    sync_from_audio_gcc_phat,
)


def test_gcc_phat_search_returns_zero_for_empty_flat_or_inverted_inputs() -> None:
    rng = np.random.default_rng(3)
    noise = rng.standard_normal(256)
    empty = np.zeros(0)
    flat = np.full(256, 0.5)
    assert video_sync._gcc_phat_lag_search(empty, noise, 16000, -8, 8) == (0.0, 0.0)
    assert video_sync._gcc_phat_lag_search(noise, empty, 16000, -8, 8) == (0.0, 0.0)
    assert video_sync._gcc_phat_lag_search(noise, flat, 16000, -8, 8) == (0.0, 0.0)
    assert video_sync._gcc_phat_lag_search(noise, noise, 16000, 8, -8) == (0.0, 0.0)


def test_gcc_phat_search_returns_zero_when_window_is_narrower_than_guard() -> None:
    rng = np.random.default_rng(4)
    noise = rng.standard_normal(512)
    assert video_sync._gcc_phat_lag_search(noise, noise, 16000, -2, 2) == (0.0, 0.0)


def test_gcc_phat_peak_on_search_window_edge_still_reports_that_lag() -> None:
    rng = np.random.default_rng(5)
    base = rng.standard_normal(2048)
    lead = base[40:1000]
    cam = base[:960]
    first_lag, first_ratio = video_sync._gcc_phat_lag_search(lead, cam, 16000, -40, 400)
    assert first_lag == -40.0
    assert first_ratio > 3.0
    last_lag, last_ratio = video_sync._gcc_phat_lag_search(lead, cam, 16000, -440, -40)
    assert last_lag == -40.0
    assert last_ratio > 3.0


def test_audio_sync_at_telephone_rate_skips_band_limit_and_recovers_offset() -> None:
    lead, cam = _make_shifted_pair(0.35, duration_sec=6.0, sample_rate=8000)
    res = sync_from_audio_gcc_phat(
        lead, cam, 8000, media_id="cam", lead_source_id="lead", max_offset_sec=2.0
    )
    assert res.status == "synced"
    assert res.method == "audio"
    assert res.offset_sec == pytest.approx(0.35, abs=0.001)


def test_drift_estimation_stops_when_rounded_window_would_overrun_the_camera_clip() -> None:
    rng = np.random.default_rng(6)
    lead = rng.standard_normal(35)
    cam = lead.copy()
    result = estimate_drift_and_steps(
        lead, cam, 100, initial_offset_sec=0.0, window_sec=0.175, hop_sec=0.175
    )
    assert result == (0.0, 0.0, ())


def test_waterfall_skips_methods_without_evidence_and_falls_to_timecode() -> None:
    res = measure_camera_sync(
        media_id="cam",
        lead_source_id="lead",
        ledger_anchors=[],
        timecode=TimecodeInfo(lead_tc="01:00:00:00", cam_tc="01:00:02:12", fps=24.0),
    )
    assert res.method == "timecode"
    assert res.offset_sec == pytest.approx(2.5)
    assert res.status == "synced"

    anchored = measure_camera_sync(
        media_id="cam",
        lead_source_id="lead",
        ledger_anchors=[LedgerAnchor(media_pts_sec=1.0, lead_sec=3.0)],
    )
    assert anchored.method == "ledger"
    assert anchored.offset_sec == pytest.approx(2.0)

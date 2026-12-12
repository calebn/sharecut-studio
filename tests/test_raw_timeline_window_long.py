"""A raw timeline window longer than one bounded WAV read comes back whole (#5841)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from tests.test_bleed_diagnose import _make_two_track_project

from podcast_mcp.engines import align
from podcast_mcp.engines.ungated_audio import raw_timeline_window
from podcast_mcp.models.episode import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.track_topology import TrackTopologyService

RATE = 8000
SECONDS = 20
# One read holds 4 s of 8 kHz mono PCM16, so a 20 s window takes five reads.
READ_BYTES = 4 * RATE * 2


def _signal() -> np.ndarray:
    rng = np.random.default_rng(5801)
    talk = np.sin(np.arange(SECONDS * RATE) / RATE * 2.0) > 0.0
    return (rng.standard_normal(SECONDS * RATE) * 0.2 * talk).astype(np.float32)


@pytest.fixture
def small_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(align, "_MAX_WAV_WINDOW_BYTES", READ_BYTES)


def test_a_window_over_the_read_bound_is_returned_whole(tmp_path: Path, small_reads: None) -> None:
    signal = _signal()
    project = load_project(_make_two_track_project(tmp_path, signal, signal, sample_rate=RATE))

    window = raw_timeline_window(project, "victim", 0.0, float(SECONDS), sample_rate=RATE)

    assert window.shape == (SECONDS * RATE,)
    np.testing.assert_allclose(window, signal, atol=1e-4)


def test_a_window_that_starts_inside_a_later_read_matches_the_file(
    tmp_path: Path, small_reads: None
) -> None:
    signal = _signal()
    project = load_project(_make_two_track_project(tmp_path, signal, signal, sample_rate=RATE))

    window = raw_timeline_window(project, "peer", 3.0, 17.5, sample_rate=RATE)

    np.testing.assert_allclose(window, signal[3 * RATE : round(17.5 * RATE)], atol=1e-4)


def test_the_topology_report_reads_a_track_longer_than_one_read(
    tmp_path: Path, small_reads: None
) -> None:
    signal = _signal()
    path = _make_two_track_project(tmp_path, signal, signal, sample_rate=RATE)

    report = TrackTopologyService(ProjectWorkspace.open(path)).report()

    assert report["window"]["end"] == pytest.approx(float(SECONDS))
    assert {p["kind"] for p in report["pairs"]} == {"duplicate"}


def test_a_track_with_no_clips_reads_a_window_over_the_read_bound_whole(
    tmp_path: Path, small_reads: None
) -> None:
    signal = _signal()
    project = load_project(_make_two_track_project(tmp_path, signal, signal, sample_rate=RATE))
    project.timeline.clips = []

    window = raw_timeline_window(project, "victim", 0.0, float(SECONDS), sample_rate=RATE)

    assert window.shape == (SECONDS * RATE,)
    np.testing.assert_allclose(window, signal, atol=1e-4)


def test_a_44k_file_read_at_8k_keeps_its_length_and_a_low_tone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file_rate, out_rate = 44100, 8000
    tone = (0.5 * np.sin(2 * np.pi * 50.0 * np.arange(SECONDS * file_rate) / file_rate)).astype(
        np.float32
    )
    project = load_project(_make_two_track_project(tmp_path, tone, tone, sample_rate=file_rate))
    whole = raw_timeline_window(project, "victim", 0.0, float(SECONDS), sample_rate=out_rate)

    monkeypatch.setattr(align, "_MAX_WAV_WINDOW_BYTES", 4 * file_rate * 2)
    pieced = raw_timeline_window(project, "victim", 0.0, float(SECONDS), sample_rate=out_rate)

    assert pieced.shape == whole.shape == (SECONDS * out_rate,)
    # Each read resamples on its own, so a boundary may sit up to half an output sample off.
    np.testing.assert_allclose(pieced, whole, atol=0.05)

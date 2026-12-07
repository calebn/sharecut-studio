"""Short and multichannel input to the speaker embedding (#2034)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.engines.models.ecapa_features import ecapa_features
from podcast_mcp.engines.models.speaker_ecapa import EcapaOnnx
from podcast_mcp.engines.speaker_id import enroll_track
from podcast_mcp.models import Transcript, TranscriptWord
from podcast_mcp.project.transcript_context import SpeakerIdConfig
from test_speaker_extended import _speaker_project

# The pinned network's reflect-padded convolutions reject fewer than about 700 samples.
_NETWORK_MIN_SAMPLES = 700


class _StrictBackend:
    """Embeds like the real network: refuses audio it cannot pad."""

    def __init__(self) -> None:
        self.lengths: list[int] = []

    def name(self) -> str:
        return "strict"

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray:
        self.lengths.append(int(samples.size))
        if samples.size < _NETWORK_MIN_SAMPLES:
            raise RuntimeError("Pad reflect: input too short")
        return np.ones(8, dtype=np.float32)


def test_enrollment_does_not_embed_a_sliver_left_to_reach_the_target(
    tmp_path: Path, sample_wav: Path
) -> None:
    _, project = _speaker_project(tmp_path, sample_wav)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="one", start=0.0, end=0.5, confidence=0.95),
                TranscriptWord(text="two", start=0.6, end=1.09, confidence=0.95),
                TranscriptWord(text="three", start=1.2, end=1.8, confidence=0.95),
            ],
        )
    ]
    cfg = SpeakerIdConfig(min_enrollment_sec=1.0, min_enrollment_confidence=0.5)
    backend = _StrictBackend()

    def read(path, start, dur, rate, reader=None):
        return np.zeros(int(dur * rate), dtype=np.float32)

    with patch("podcast_mcp.engines.speaker_id._read_window", side_effect=read):
        profile = enroll_track(project, "host", cfg, backend)

    assert profile is not None
    assert backend.lengths == [8000 + 7840]


def test_embed_refuses_audio_too_short_with_a_plain_error() -> None:
    with pytest.raises(ValueError, match="too short") as short:
        EcapaOnnx(model_path=Path("/nonexistent/model.onnx")).embed(np.zeros(399, dtype=np.float32))
    assert short.value.code == "audio_too_short"


def test_features_refuse_true_multichannel_audio() -> None:
    stereo = np.zeros((16000, 2), dtype=np.float32)
    with pytest.raises(ValueError, match="mono") as refused:
        ecapa_features(stereo)
    assert refused.value.code == "audio_not_mono"


def test_features_accept_a_single_row_or_column_like_a_flat_signal() -> None:
    x = np.random.RandomState(0).randn(16000).astype(np.float32) * 0.1
    flat = ecapa_features(x)
    np.testing.assert_array_equal(ecapa_features(x[None, :]), flat)
    np.testing.assert_array_equal(ecapa_features(x[:, None]), flat)


def test_embed_boundary_pins_the_production_minimum():
    from podcast_mcp.engines.models.speaker_ecapa import MIN_SAMPLES, EcapaOnnx

    assert MIN_SAMPLES == 800
    model = EcapaOnnx(model_path=Path("/nonexistent/model.onnx"))
    with pytest.raises(ValueError, match="too short"):
        model.embed(np.zeros(MIN_SAMPLES - 1, dtype=np.float32))
    with pytest.raises(Exception) as exc:  # reaches the model load, so not "too short"
        model.embed(np.zeros(MIN_SAMPLES, dtype=np.float32))
    assert "too short" not in str(exc.value)


class _FakeBackend:
    """Embeds a window by its first sample; later windows finish first when concurrent."""

    def __init__(self, concurrent: bool | None, fail_at: float | None = None) -> None:
        import threading

        if concurrent is not None:
            self.concurrent_embed = concurrent
        self.fail_at = fail_at
        self.threads: list[int] = []
        self.calls = 0
        self._threading = threading

    def name(self) -> str:
        return "fake"

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray:
        self.calls += 1
        self.threads.append(self._threading.get_ident())
        value = float(samples[0])
        if self.fail_at is not None and value == self.fail_at:
            from podcast_mcp.util.coded_error import CodedValueError

            raise CodedValueError("too short", code="audio_too_short")
        return np.array([value + 1.0, 1.0, 0.5], dtype=np.float32)


def _embed_inputs():
    samples = np.arange(16000 * 12, dtype=np.float32) / 16000
    centers = np.arange(1.0, 11.0, 0.5)
    return samples, centers


def test_embed_concurrent_matches_serial_and_reports_in_order_from_the_caller() -> None:
    import threading

    from podcast_mcp.engines.speaker_split import _embed

    samples, centers = _embed_inputs()
    serial = _embed(samples, centers, 1.0, _FakeBackend(None))
    backend = _FakeBackend(True)
    reported: list[int] = []
    caller = threading.get_ident()
    result = _embed(samples, centers, 1.0, backend, lambda: reported.append(threading.get_ident()))
    assert np.array_equal(result, serial)
    assert reported == [caller] * len(centers)
    assert set(backend.threads) != {caller}


@pytest.mark.parametrize("flag", [None, False])
def test_embed_without_the_concurrent_flag_stays_on_the_calling_thread(flag) -> None:
    import threading

    from podcast_mcp.engines.speaker_split import _embed

    samples, centers = _embed_inputs()
    backend = _FakeBackend(flag)
    _embed(samples, centers, 1.0, backend)
    assert set(backend.threads) == {threading.get_ident()}


def test_embed_cancel_from_after_window_cancels_queued_windows(monkeypatch) -> None:
    import threading

    from podcast_mcp.engines import speaker_split
    from podcast_mcp.engines.speaker_split import _embed

    class Cancelled(Exception):
        pass

    workers = 3
    monkeypatch.setattr(speaker_split, "cpu_budget", lambda: workers)
    samples, centers = _embed_inputs()
    release = threading.Event()
    all_running = threading.Event()
    lock = threading.Lock()
    started: list[float] = []
    first = float(samples[round((centers[0] - 0.5) * 16000)])

    class Gated(_FakeBackend):
        def embed(self, window: np.ndarray, sample_rate: int) -> np.ndarray:
            value = float(window[0])
            with lock:
                started.append(value)
                if len(started) == workers + 1:
                    all_running.set()
            if value != first:
                release.wait(5)
            return np.array([value + 1.0, 1.0, 0.5], dtype=np.float32)

    def after() -> None:
        assert all_running.wait(5)
        raise Cancelled

    releaser = threading.Timer(0.3, release.set)
    releaser.start()
    with pytest.raises(Cancelled):
        _embed(samples, centers, 1.0, Gated(True), after)
    releaser.join()
    # The first window raised; the other busy workers finished; queued windows never started.
    assert sorted(started) == [float(c) - 0.5 for c in centers[: workers + 1]]


@pytest.mark.parametrize(("cpus", "expected"), [(2, 2), (32, 8)])
def test_embed_pool_is_capped_at_min_8_and_cpu_budget(monkeypatch, cpus, expected) -> None:
    import threading

    from podcast_mcp.engines import speaker_split
    from podcast_mcp.engines.speaker_split import _embed

    monkeypatch.setattr(speaker_split, "cpu_budget", lambda: cpus)
    samples, centers = _embed_inputs()
    lock = threading.Lock()
    live = peak = arrived = 0
    # The first `expected` windows wait for each other, so the pool shows its real width.
    meet = threading.Barrier(expected)

    class Counting(_FakeBackend):
        def embed(self, window: np.ndarray, sample_rate: int) -> np.ndarray:
            nonlocal live, peak, arrived
            with lock:
                live += 1
                peak = max(peak, live)
                arrived += 1
                joins = arrived <= expected
            if joins:
                meet.wait(timeout=10)
            with lock:
                live -= 1
            return np.array([float(window[0]) + 1.0, 1.0, 0.5], dtype=np.float32)

    _embed(samples, centers, 1.0, Counting(True))
    assert peak == expected


def test_embed_failing_window_propagates_its_coded_error_when_concurrent() -> None:
    from podcast_mcp.engines.speaker_split import _embed
    from podcast_mcp.util.coded_error import CodedValueError

    samples, centers = _embed_inputs()
    with pytest.raises(CodedValueError):
        _embed(samples, centers, 1.0, _FakeBackend(True, fail_at=4.5))


def test_onnx_backend_declares_concurrent_embed_and_the_mock_does_not() -> None:
    from podcast_mcp.engines.speaker_id import MockSpeakerBackend, OnnxEcapaBackend

    assert OnnxEcapaBackend.concurrent_embed is True
    assert not getattr(MockSpeakerBackend(), "concurrent_embed", False)

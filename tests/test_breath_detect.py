from __future__ import annotations

from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.breath_detect import (
    BreathSearchBounds,
    LevelBand,
    PauseAirSkip,
    _find_breath_in_window,
    _find_breath_in_window_silero,
    _frame_levels,
    _frame_rms,
    breath_level_band,
    pause_air_span,
)


def _span(air):
    """The span of a :class:`PauseAir`, or the skip that stands for it."""
    return getattr(air, "span", air)


def test_find_breath_trailing_active_cluster():
    samples = np.concatenate(
        [
            np.full(100, 0.001, dtype=np.float32),
            np.full(200, 0.03, dtype=np.float32),
        ]
    )
    hit = _find_breath_in_window(
        samples,
        0.0,
        sample_rate=100,
        band=LevelBand(lo=0.006, hi=0.09),
        bounds=BreathSearchBounds(min_duration_sec=0.5, max_duration_sec=3.0),
    )
    assert hit is not None


def test_frame_rms_empty_chunk():
    assert _frame_rms(np.zeros(5, dtype=np.float32), 10, 10) == 0.0


def test_find_breath_rejects_tiny_buffers():
    hit = _find_breath_in_window(
        np.zeros(2, dtype=np.float32),
        0.0,
        sample_rate=100,
        band=LevelBand(lo=0.006, hi=0.09),
        bounds=BreathSearchBounds(min_duration_sec=0.08, max_duration_sec=0.45),
    )
    assert hit is None


def test_detect_adjacent_breath_missing_track():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath
    from podcast_mcp.models import EpisodeProject

    project = EpisodeProject.create("empty", "/tmp/ws")
    assert detect_adjacent_breath(project, "host", 1.0, 1.2, defaults=load_defaults()) == []


def test_extend_cut_reverts_when_extension_invalid():
    from podcast_mcp.edits.breath_detect import BreathSpan, extend_cut_for_breaths

    start, end = extend_cut_for_breaths(
        5.0,
        5.001,
        [BreathSpan(start=5.0, end=5.0005, side="detected")],
    )
    assert start == 5.0
    assert end == 5.001


def test_find_breath_in_window_detects_mid_energy_blob():
    sample_rate = 100
    duration = 1.0
    n = int(sample_rate * duration)
    samples = np.full(n, 0.001, dtype=np.float32)
    breath_start = int(0.2 * sample_rate)
    breath_end = int(0.35 * sample_rate)
    samples[breath_start:breath_end] = 0.04

    hit = _find_breath_in_window(
        samples,
        0.0,
        sample_rate=sample_rate,
        band=LevelBand(lo=0.006, hi=0.09),
        bounds=BreathSearchBounds(min_duration_sec=0.08, max_duration_sec=0.45),
    )
    assert hit is not None
    assert hit.start < 0.25
    assert hit.end > 0.3


def test_find_breath_in_window_rejects_silence_only():
    samples = np.full(200, 0.0005, dtype=np.float32)
    hit = _find_breath_in_window(
        samples,
        0.0,
        sample_rate=100,
        band=LevelBand(lo=0.006, hi=0.09),
        bounds=BreathSearchBounds(min_duration_sec=0.08, max_duration_sec=0.45),
    )
    assert hit is None


def test_find_breath_in_window_returns_first_qualifying_run():
    samples = np.full(30, 0.001, dtype=np.float32)
    samples[2:3] = 0.03  # Too short.
    samples[5:8] = 0.03
    samples[11:15] = 0.03
    hit = _find_breath_in_window(
        samples,
        4.0,
        sample_rate=100,
        band=LevelBand(lo=0.006, hi=0.09),
        bounds=BreathSearchBounds(min_duration_sec=0.02, max_duration_sec=0.04),
    )
    assert hit is not None
    assert (hit.start, hit.end) == pytest.approx((4.05, 4.08))


def test_detect_adjacent_breath_finds_before_and_after():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(
            before=_shaped_noise(2560, 0.026), after=_shaped_noise(2560, 0.026)
        ),
    ):
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())

    assert spans == [
        BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.86), side="before"),
        BreathSpan(start=pytest.approx(5.23), end=pytest.approx(5.39), side="after"),
    ]


def test_extend_cut_overlapping_inside_range():
    from podcast_mcp.edits.breath_detect import BreathSpan, extend_cut_for_breaths

    start, end = extend_cut_for_breaths(
        1.0,
        1.5,
        [BreathSpan(start=1.1, end=1.2, side="detected")],
    )
    assert start == 1.0
    assert end == 1.5


def test_extend_cut_for_after_breath():
    from podcast_mcp.edits.breath_detect import BreathSpan, extend_cut_for_breaths

    _start, end = extend_cut_for_breaths(
        1.0,
        1.2,
        [BreathSpan(start=1.2, end=1.35, side="after")],
    )
    assert end == pytest.approx(1.35)


def test_extend_cut_overlapping_breath():
    from podcast_mcp.edits.breath_detect import BreathSpan, extend_cut_for_breaths

    start, end = extend_cut_for_breaths(
        1.0,
        1.3,
        [BreathSpan(start=1.1, end=1.25, side="detected")],
    )
    assert start == pytest.approx(1.0)
    assert end == pytest.approx(1.3)


def _fake_silero_vad(probs: list[float]) -> MagicMock:
    vad = MagicMock()
    vad.speech_probs.return_value = np.array(probs, dtype=np.float32)
    vad.WINDOW_SAMPLES = 512
    vad.SAMPLE_RATE = 16000
    return vad


def test_find_breath_in_window_silero_detects_mid_probability_dip():
    # 32ms/window: 0.9 (speech), 0.2/0.2 (breath, 64ms), 0.9 (speech)
    probs = [0.9, 0.2, 0.2, 0.9]
    vad = _fake_silero_vad(probs)
    with patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=vad):
        hit = _find_breath_in_window_silero(
            np.zeros(2048, dtype=np.float32),
            10.0,
            bounds=BreathSearchBounds(min_duration_sec=0.05, max_duration_sec=0.2),
        )
    assert hit is not None
    assert hit.start == pytest.approx(10.0 + 512 / 16000)
    assert hit.end == pytest.approx(10.0 + 3 * 512 / 16000)


def test_find_breath_in_window_silero_returns_none_without_shared_vad():
    with patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=None):
        hit = _find_breath_in_window_silero(
            np.zeros(2048, dtype=np.float32),
            0.0,
            bounds=BreathSearchBounds(min_duration_sec=0.05, max_duration_sec=0.2),
        )
    assert hit is None


def test_find_breath_in_window_silero_returns_none_for_empty_probs():
    vad = _fake_silero_vad([])
    with patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=vad):
        hit = _find_breath_in_window_silero(
            np.zeros(2048, dtype=np.float32),
            0.0,
            bounds=BreathSearchBounds(min_duration_sec=0.05, max_duration_sec=0.2),
        )
    assert hit is None


def test_find_breath_in_window_silero_rejects_dip_outside_duration_bounds():
    # Dip is only one 32ms window -- too short for a 50-200ms breath window.
    probs = [0.9, 0.2, 0.9]
    vad = _fake_silero_vad(probs)
    with patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=vad):
        hit = _find_breath_in_window_silero(
            np.zeros(1536, dtype=np.float32),
            0.0,
            bounds=BreathSearchBounds(min_duration_sec=0.05, max_duration_sec=0.2),
        )
    assert hit is None


def test_find_breath_in_window_silero_returns_first_qualifying_run():
    vad = _fake_silero_vad([0.2, 0.9, 0.2, 0.2, 0.9, 0.2, 0.2])
    with patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=vad):
        hit = _find_breath_in_window_silero(
            np.zeros(3584, dtype=np.float32),
            4.0,
            bounds=BreathSearchBounds(min_duration_sec=0.05, max_duration_sec=0.08),
        )
    assert hit is not None
    assert (hit.start, hit.end) == pytest.approx((4.064, 4.128))


def test_detect_adjacent_breath_uses_silero_backend_when_configured():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath
    from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole

    project = EpisodeProject.create("breath", "/tmp/ws")
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="/tmp/ws/raw/host.wav", duration_sec=30.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0)
    ]
    defaults = {"tighten": {"breath_handling": {"vad_backend": "silero"}}}

    with (
        patch(
            "podcast_mcp.edits.breath_detect.load_mono_window",
            side_effect=_fake_windows(),
        ),
        patch("podcast_mcp.engines.vad_silero.is_available", return_value=True),
        patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=MagicMock()),
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window_silero") as mock_silero,
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window") as mock_heuristic,
    ):
        mock_silero.return_value = None
        detect_adjacent_breath(project, "host", 5.0, 5.2, defaults=defaults)

    assert mock_silero.called
    mock_heuristic.assert_not_called()


def test_sample_classifier_falls_back_when_shared_silero_model_fails() -> None:
    from podcast_mcp.edits.breath_detect import classify_breath_samples

    with (
        patch("podcast_mcp.engines.vad_silero.is_available", return_value=True),
        patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=None),
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window_silero") as silero,
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window") as heuristic,
    ):
        classify_breath_samples(
            np.zeros(1600, dtype=np.float32),
            1.0,
            sample_rate=16000,
            vad_backend="silero",
            speech_reference_rms=0.1,
            noise_floor_rms=0.001,
            defaults=load_defaults(),
        )

    silero.assert_not_called()
    heuristic.assert_called_once()


def test_sample_classifier_does_not_fallback_after_valid_silero_no_breath() -> None:
    from podcast_mcp.edits.breath_detect import classify_breath_samples

    with (
        patch("podcast_mcp.engines.vad_silero.is_available", return_value=True),
        patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=MagicMock()),
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window_silero", return_value=None),
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window") as heuristic,
    ):
        result = classify_breath_samples(
            np.zeros(1600, dtype=np.float32),
            1.0,
            sample_rate=16000,
            vad_backend="silero",
            defaults=load_defaults(),
        )

    assert result is None
    heuristic.assert_not_called()


def test_adjacent_silero_abstains_when_level_band_cannot_be_formed() -> None:
    from podcast_mcp.edits.breath_detect import BreathSpan, classify_breath_samples

    with (
        patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=MagicMock()),
        patch(
            "podcast_mcp.edits.breath_detect._find_breath_in_window_silero",
            return_value=BreathSpan(start=1.0, end=1.1, side="detected"),
        ) as silero,
    ):
        result = classify_breath_samples(
            np.zeros(1600, dtype=np.float32),
            1.0,
            sample_rate=16000,
            vad_backend="silero",
            speech_reference_rms=0.001,
            noise_floor_rms=0.001,
            bounds=BreathSearchBounds(cut_edge="end"),
            defaults=load_defaults(),
        )

    assert result is None
    silero.assert_not_called()


def test_sample_classifier_looks_up_silero_once_and_falls_back_on_inference_error() -> None:
    from podcast_mcp.edits.breath_detect import classify_breath_samples

    vad = _fake_silero_vad([])
    vad.speech_probs.side_effect = RuntimeError("inference failed")
    with (
        patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=vad) as lookup,
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window") as heuristic,
    ):
        classify_breath_samples(
            np.zeros(1600, dtype=np.float32),
            1.0,
            sample_rate=16000,
            vad_backend="silero",
            speech_reference_rms=0.1,
            noise_floor_rms=0.001,
            defaults=load_defaults(),
        )

    lookup.assert_called_once()
    heuristic.assert_called_once()


def test_detect_adjacent_breath_falls_back_to_heuristic_when_silero_unavailable():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath
    from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole

    project = EpisodeProject.create("breath", "/tmp/ws")
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="/tmp/ws/raw/host.wav", duration_sec=30.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0)
    ]
    defaults = {"tighten": {"breath_handling": {"vad_backend": "silero"}}}

    with (
        patch(
            "podcast_mcp.edits.breath_detect.load_mono_window",
            side_effect=_fake_windows(),
        ),
        patch("podcast_mcp.engines.vad_silero.is_available", return_value=False),
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window_silero") as mock_silero,
        patch(
            "podcast_mcp.edits.breath_detect._find_breath_in_window",
            return_value=None,
        ) as mock_heuristic,
    ):
        detect_adjacent_breath(project, "host", 5.0, 5.2, defaults=defaults)

    mock_silero.assert_not_called()
    assert mock_heuristic.called


def test_detect_adjacent_breath_falls_back_to_heuristic_for_non_16k_sample_rate():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath
    from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole

    project = EpisodeProject.create("breath", "/tmp/ws")
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="/tmp/ws/raw/host.wav", duration_sec=30.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0)
    ]
    defaults = {"tighten": {"breath_handling": {"vad_backend": "silero"}}}

    with (
        patch(
            "podcast_mcp.edits.breath_detect.load_mono_window",
            side_effect=_fake_windows(),
        ),
        patch("podcast_mcp.engines.vad_silero.is_available", return_value=True),
        patch("podcast_mcp.edits.breath_detect._find_breath_in_window_silero") as mock_silero,
        patch(
            "podcast_mcp.edits.breath_detect._find_breath_in_window",
            return_value=None,
        ) as mock_heuristic,
    ):
        detect_adjacent_breath(project, "host", 5.0, 5.2, defaults=defaults, sample_rate=8000)

    mock_silero.assert_not_called()
    assert mock_heuristic.called


def _host_project(words: list[tuple[str, float, float]] = ()):
    from podcast_mcp.models import (
        Clip,
        EpisodeProject,
        MediaAsset,
        Track,
        TrackRole,
        Transcript,
        TranscriptWord,
    )

    project = EpisodeProject.create("breath", "/tmp/ws")
    if words:
        project.transcripts = [
            Transcript(
                track_id="host",
                words=[
                    TranscriptWord(text=text, start=start, end=end) for text, start, end in words
                ],
            )
        ]
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="/tmp/ws/raw/host.wav", duration_sec=30.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0)
    ]
    return project


def _dbfs(level_db: float) -> float:
    return float(10 ** (level_db / 20))


# The fixture track: -70 dBFS room tone between -15 dBFS words, like caleb's lab tape.
_FLOOR_RMS = _dbfs(-70.0)
_SPEECH_RMS = _dbfs(-15.0)


def _constant_envelope(x: np.ndarray, rms: float, frame: int = 160) -> np.ndarray:
    """Scale each 10 ms frame to exactly ``rms`` so the detector's level band sees a flat run."""
    out = np.empty(x.size, dtype=np.float32)
    for start in range(0, x.size, frame):
        chunk = x[start : start + frame]
        out[start : start + frame] = rms * chunk / np.sqrt(np.mean(chunk**2))
    return out


def _harmonic_tone(n: int, rms: float, hz: float = 140.0, sample_rate: int = 16000) -> np.ndarray:
    t = np.arange(n) / sample_rate
    tone = sum(np.sin(2 * np.pi * hz * k * t) / k for k in (1, 2, 3))
    return _constant_envelope(tone, rms, sample_rate // 100)


def _shaped_noise(n: int, rms: float, sample_rate: int = 16000) -> np.ndarray:
    """Low-passed noise (8-tap moving average): breath-like, energy below 4 kHz."""
    x = np.random.default_rng(798).normal(0.0, 1.0, n + 7)
    return _constant_envelope(np.convolve(x, np.ones(8) / 8, mode="valid"), rms, sample_rate // 100)


def _sibilant_noise(n: int, rms: float) -> np.ndarray:
    """High-passed noise (first difference): an `s`, energy above 4 kHz."""
    x = np.random.default_rng(798).normal(0.0, 1.0, n + 1)
    return _constant_envelope(np.diff(x), rms)


def _bandpass_noise(n: int, rms: float, lo_hz: float, hi_hz: float) -> np.ndarray:
    """Noise confined to ``[lo_hz, hi_hz]``: a `sh` at 2-3.5 kHz sits under the 4 kHz split."""
    spectrum = np.fft.rfft(np.random.default_rng(814).normal(0.0, 1.0, n))
    freqs = np.fft.rfftfreq(n, d=1 / 16000)
    spectrum[(freqs < lo_hz) | (freqs > hi_hz)] = 0.0
    return _constant_envelope(np.fft.irfft(spectrum, n), rms)


def _vocal_fry(n: int, rms: float, pulse_hz: float = 45.0) -> np.ndarray:
    """Glottal pulses every 22 ms, the loudest 10 ms frame at ``rms``: creaky speech the
    70-350 Hz pitch probe scores below 0.4, with in-band frames between the pulses."""
    pulses = np.zeros(n)
    pulses[:: round(16000 / pulse_hz)] = 1.0
    burst = np.exp(-np.arange(48) / 8.0) * np.sin(2 * np.pi * 900.0 * np.arange(48) / 16000)
    fry = np.convolve(pulses, burst)[:n]
    frames = fry[: n - n % 160].reshape(-1, 160)
    return (fry * rms / np.sqrt(np.mean(frames**2, axis=1)).max()).astype(np.float32)


def _track_signal(gap_floor: float, sample_rate: int) -> np.ndarray:
    """10.2 s around a 5.0-5.2 cut: 300 ms tone words every 500 ms over room tone at
    ``gap_floor`` (0 for a noise-gated track), with only room tone in the 400 ms before
    and the 250 ms after the cut."""
    n = int(10.2 * sample_rate)
    if gap_floor > 0:
        signal = _shaped_noise(n, gap_floor, sample_rate)
    else:
        signal = np.zeros(n, dtype=np.float32)
    word = int(0.3 * sample_rate)
    tone = _harmonic_tone(word, _SPEECH_RMS, sample_rate=sample_rate)
    for start in list(np.arange(0.0, 4.3, 0.5)) + list(np.arange(5.45, 9.9, 0.5)):
        i = round(start * sample_rate)
        signal[i : i + word] = tone
    return signal


def _fake_windows(
    before: np.ndarray | None = None,
    after: np.ndarray | None = None,
    before_tail: np.ndarray | None = None,
    *,
    gap_floor: float = _FLOOR_RMS,
    placed: tuple[tuple[np.ndarray, float], ...] = (),
):
    """load_mono_window stand-in over :func:`_track_signal` with frame-aligned blobs.

    ``before`` lands at 4.7 (100 ms into the 400 ms window before the cut) and
    ``before_tail`` ends at the cut; ``after`` lands at 5.23 (30 ms into the 250 ms
    window after it); ``placed`` blobs land at their own times. Blob levels of 0.026
    (-31.7 dBFS) sit inside the level band the fixture track yields (-55 to -22 dBFS).
    """

    def fake_window(path, start_sec, duration_sec, sample_rate=16000, antialias=False):
        signal = _track_signal(gap_floor, sample_rate)

        def place(blob: np.ndarray, at: float) -> None:
            i = round(at * sample_rate)
            signal[i : i + blob.size] = blob

        if before is not None:
            place(before, 4.7)
        if before_tail is not None:
            place(before_tail, 5.0 - before_tail.size / sample_rate)
        if after is not None:
            place(after, 5.23)
        for blob, at in placed:
            place(blob, at)
        i = round(start_sec * sample_rate)
        return signal[i : i + round(duration_sec * sample_rate)]

    return fake_window


def test_voiced_tone_after_cut_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(after=_harmonic_tone(2560, 0.026)),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )


def test_sibilant_noise_after_cut_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(after=_sibilant_noise(2560, 0.026)),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )


def test_breath_before_cut_needs_unvoiced_audio_up_to_the_cut():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    breath = _shaped_noise(1600, 0.026)
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=breath, before_tail=_harmonic_tone(1600, 0.026)),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=breath),
    ):
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.8), side="before")]


def test_breath_before_cut_is_not_extended_across_a_sibilant():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    breath = _shaped_noise(1600, 0.026)
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=breath, before_tail=_sibilant_noise(1600, 0.026)),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=breath, before_tail=_shaped_noise(1600, 0.026)),
    ):
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.8), side="before")]


def test_find_breath_in_window_skips_voiced_run_for_later_unvoiced_run():
    samples = np.full(8000, 0.001, dtype=np.float32)
    samples[800:2400] = _harmonic_tone(1600, 0.035)
    samples[3200:4800] = _shaped_noise(1600, 0.035)

    hit = _find_breath_in_window(
        samples,
        2.0,
        sample_rate=16000,
        band=LevelBand(lo=0.006, hi=0.09),
        bounds=BreathSearchBounds(min_duration_sec=0.08, max_duration_sec=0.45),
    )

    assert hit is not None
    assert (hit.start, hit.end) == pytest.approx((2.2, 2.3))


def test_breath_level_band_sits_between_room_tone_and_speech():
    band = breath_level_band(0.001, 0.1)

    assert band is not None
    assert (band.lo, band.hi) == pytest.approx((0.002985, 0.04467), rel=1e-3)
    assert breath_level_band(0.02, 0.1) is None


def test_quiet_breath_relative_to_the_track_floor_is_found():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=_shaped_noise(2560, _dbfs(-48.0))),
    ):
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.86), side="before")]


def test_loud_breath_below_the_speech_level_is_found():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(after=_shaped_noise(2560, _dbfs(-26.0))),
    ):
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())

    assert spans == [BreathSpan(start=pytest.approx(5.23), end=pytest.approx(5.39), side="after")]


def test_noise_at_speech_level_next_to_the_cut_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(after=_shaped_noise(2560, _dbfs(-18.0))),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )


def test_gated_digital_silence_around_the_cut_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(gap_floor=0.0),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )


def test_no_breath_without_live_audio_around_the_cut():
    from podcast_mcp.edits.breath_detect import detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        return_value=np.zeros(16000, dtype=np.float32),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )


def test_kept_word_next_to_the_cut_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    tail = _shaped_noise(4800, _dbfs(-30.0))
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before_tail=tail),
    ):
        assert (
            detect_adjacent_breath(
                _host_project([("she", 4.7, 5.0)]), "host", 5.0, 5.2, defaults=load_defaults()
            )
            == []
        )
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(5.0), side="before")]


def test_word_the_cut_removes_does_not_block_its_breath():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=_shaped_noise(2560, 0.026)),
    ):
        spans = detect_adjacent_breath(
            _host_project([("um", 4.98, 5.2)]), "host", 5.0, 5.2, defaults=load_defaults()
        )

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.86), side="before")]


def test_vocal_fry_between_breath_and_cut_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    breath = _shaped_noise(1600, 0.026)
    fry = _vocal_fry(3200, _dbfs(-17.0))
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=breath, before_tail=fry),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(before=breath),
    ):
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.8), side="before")]


def test_kept_word_decay_tail_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    word = _harmonic_tone(3200, _SPEECH_RMS)
    decay = _shaped_noise(2400, _dbfs(-35.0))
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(placed=((word, 4.5), (decay, 4.7))),
    ):
        assert (
            detect_adjacent_breath(
                _host_project([("she", 4.5, 4.7)]), "host", 5.0, 5.2, defaults=load_defaults()
            )
            == []
        )
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(placed=((word[:1600], 4.5), (decay, 4.7))),
    ):
        spans = detect_adjacent_breath(
            _host_project([("she", 4.5, 4.6)]), "host", 5.0, 5.2, defaults=load_defaults()
        )

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.85), side="before")]


def test_fricative_onset_of_the_next_kept_word_is_not_a_breath():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    onset = _bandpass_noise(2240, _dbfs(-30.0), 2000.0, 3500.0)
    word = _harmonic_tone(3200, _SPEECH_RMS)
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(placed=((onset, 5.23), (word, 5.37))),
    ):
        assert (
            detect_adjacent_breath(
                _host_project([("she", 5.37, 5.57)]), "host", 5.0, 5.2, defaults=load_defaults()
            )
            == []
        )
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(placed=((onset, 5.23), (word, 5.57))),
    ):
        spans = detect_adjacent_breath(
            _host_project([("she", 5.57, 5.77)]), "host", 5.0, 5.2, defaults=load_defaults()
        )

    assert spans == [BreathSpan(start=pytest.approx(5.23), end=pytest.approx(5.37), side="after")]


_SILERO_WINDOW = 512
_SILERO_FRAME_SEC = _SILERO_WINDOW / 16000


def _silero_band() -> LevelBand:
    band = breath_level_band(_FLOOR_RMS, _SPEECH_RMS)
    assert band is not None
    return band


def test_silero_vocal_fry_between_breath_and_cut_is_not_a_breath():
    band = _silero_band()
    breath = _shaped_noise(_SILERO_WINDOW * 3, 0.026)
    fry = _vocal_fry(_SILERO_WINDOW * 6, _dbfs(-17.0))
    vad = _fake_silero_vad([0.3] * 3 + [0.9] * 6)
    hit = _find_breath_in_window_silero(
        np.concatenate([breath, fry]),
        4.7,
        vad=vad,
        band=band,
        bounds=BreathSearchBounds(min_duration_sec=0.05, max_duration_sec=0.15, cut_edge="end"),
    )
    assert hit is None

    quiet_gap = _shaped_noise(_SILERO_WINDOW * 6, _FLOOR_RMS)
    vad = _fake_silero_vad([0.3] * 3 + [0.9] * 6)
    hit = _find_breath_in_window_silero(
        np.concatenate([breath, quiet_gap]),
        4.7,
        vad=vad,
        band=band,
        bounds=BreathSearchBounds(min_duration_sec=0.05, max_duration_sec=0.15, cut_edge="end"),
    )
    assert (hit.start, hit.end) == pytest.approx((4.7, 4.7 + 3 * _SILERO_FRAME_SEC))


def test_silero_kept_word_decay_tail_is_not_a_breath():
    band = _silero_band()
    word = _harmonic_tone(_SILERO_WINDOW * 6, _SPEECH_RMS)
    decay = _shaped_noise(_SILERO_WINDOW * 3, _dbfs(-35.0))
    trail = _shaped_noise(_SILERO_WINDOW, _FLOOR_RMS)
    window_start = 4.4
    keep_out = [(window_start, window_start + 6 * _SILERO_FRAME_SEC)]

    vad = _fake_silero_vad([0.9] * 6 + [0.3] * 3 + [0.9])
    hit = _find_breath_in_window_silero(
        np.concatenate([word, decay, trail]),
        window_start,
        vad=vad,
        band=band,
        bounds=BreathSearchBounds(
            min_duration_sec=0.05, max_duration_sec=0.15, cut_edge="end", keep_out=keep_out
        ),
    )
    assert hit is None

    floor_gap = _shaped_noise(_SILERO_WINDOW, _FLOOR_RMS)
    vad = _fake_silero_vad([0.9] * 6 + [0.9] + [0.3] * 3 + [0.9])
    hit = _find_breath_in_window_silero(
        np.concatenate([word, floor_gap, decay, trail]),
        window_start,
        vad=vad,
        band=band,
        bounds=BreathSearchBounds(
            min_duration_sec=0.05, max_duration_sec=0.15, cut_edge="end", keep_out=keep_out
        ),
    )
    assert (hit.start, hit.end) == pytest.approx(
        (window_start + 7 * _SILERO_FRAME_SEC, window_start + 10 * _SILERO_FRAME_SEC)
    )


def test_silero_fricative_onset_of_the_next_kept_word_is_not_a_breath():
    band = _silero_band()
    lead_gap = _shaped_noise(_SILERO_WINDOW, _FLOOR_RMS)
    onset = _bandpass_noise(_SILERO_WINDOW * 3, _dbfs(-30.0), 2000.0, 3500.0)
    word = _harmonic_tone(_SILERO_WINDOW * 6, _SPEECH_RMS)
    window_start = 5.23
    keep_out = [(window_start + 4 * _SILERO_FRAME_SEC, window_start + 10 * _SILERO_FRAME_SEC)]

    vad = _fake_silero_vad([0.9] + [0.3] * 3 + [0.9] * 6)
    hit = _find_breath_in_window_silero(
        np.concatenate([lead_gap, onset, word]),
        window_start,
        vad=vad,
        band=band,
        bounds=BreathSearchBounds(
            min_duration_sec=0.05, max_duration_sec=0.15, cut_edge="start", keep_out=keep_out
        ),
    )
    assert hit is None

    floor_gap = _shaped_noise(_SILERO_WINDOW, _FLOOR_RMS)
    keep_out = [(window_start + 5 * _SILERO_FRAME_SEC, window_start + 11 * _SILERO_FRAME_SEC)]
    vad = _fake_silero_vad([0.9] + [0.3] * 3 + [0.9] + [0.9] * 6)
    hit = _find_breath_in_window_silero(
        np.concatenate([lead_gap, onset, floor_gap, word]),
        window_start,
        vad=vad,
        band=band,
        bounds=BreathSearchBounds(
            min_duration_sec=0.05, max_duration_sec=0.15, cut_edge="start", keep_out=keep_out
        ),
    )
    assert (hit.start, hit.end) == pytest.approx(
        (window_start + 1 * _SILERO_FRAME_SEC, window_start + 4 * _SILERO_FRAME_SEC)
    )


def test_voicing_is_assessed_only_where_the_level_could_be_speech():
    from podcast_mcp.edits.breath_detect import BreathSpan, detect_adjacent_breath

    breath = _shaped_noise(1600, 0.026)
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(
            before=breath, before_tail=_harmonic_tone(3200, _dbfs(-60.0), hz=120.0)
        ),
    ):
        spans = detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(
            before=breath, before_tail=_harmonic_tone(3200, _dbfs(-30.0), hz=120.0)
        ),
    ):
        assert (
            detect_adjacent_breath(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
            == []
        )

    assert spans == [BreathSpan(start=pytest.approx(4.7), end=pytest.approx(4.8), side="before")]


@pytest.mark.parametrize("backend", ["heuristic", "silero"])
def test_complete_breath_crossing_cut_end_keeps_its_onset(backend: str) -> None:
    from podcast_mcp.edits.breath_detect import classify_breath_samples

    samples = _shaped_noise(16000, _FLOOR_RMS)
    samples[3200:7040] = _shaped_noise(3840, 0.026)
    vad = _fake_silero_vad([0.0] * 6 + [0.2] * 8 + [0.0] * 18)
    with patch("podcast_mcp.engines.vad_silero.get_shared_vad", return_value=vad):
        hit = classify_breath_samples(
            samples,
            4.8,
            sample_rate=16000,
            vad_backend=backend,
            speech_reference_rms=_SPEECH_RMS,
            noise_floor_rms=_FLOOR_RMS,
            bounds=BreathSearchBounds(cut_edge="start", search_sec=(5.15, 5.3)),
            defaults=load_defaults(),
        )

    assert hit is not None
    assert hit.start == pytest.approx(5.0, abs=0.01)
    assert hit.end == pytest.approx(5.24, abs=0.01)


def test_final_end_protection_reads_before_boundary() -> None:
    from podcast_mcp.edits.cut_safety import protect_cut_breaths

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(placed=((_shaped_noise(3840, 0.026), 5.1),)),
    ):
        protected = protect_cut_breaths(_host_project(), "host", 5.0, 5.2, defaults=load_defaults())
    assert protected == pytest.approx((5.0, 5.1))


@pytest.mark.parametrize("backend", ["heuristic", "silero"])
@pytest.mark.parametrize("protected", ["voiced", "sibilant", "onset", "decay", "long"])
def test_crossing_breath_keeps_speech_protection(backend: str, protected: str) -> None:
    from podcast_mcp.edits.breath_detect import classify_breath_samples

    samples = _shaped_noise(16000, _FLOOR_RMS)
    samples[3200:7040] = _shaped_noise(3840, 0.026)
    keep_out = []
    probs = [0.0] * 6 + [0.2] * 8 + [0.0] * 18
    if protected == "voiced":
        samples[3200:7040] = _harmonic_tone(3840, 0.026)
    elif protected == "sibilant":
        samples[3200:7040] = _sibilant_noise(3840, 0.026)
    elif protected == "onset":
        samples[7040:10240] = _harmonic_tone(3200, _SPEECH_RMS)
        keep_out = [(5.24, 5.44)]
    elif protected == "decay":
        samples[0:3200] = _harmonic_tone(3200, _SPEECH_RMS)
        keep_out = [(4.8, 5.0)]
    else:
        samples[3200:12800] = _shaped_noise(9600, 0.026)
        probs = [0.0] * 6 + [0.2] * 19 + [0.0] * 7

    with patch(
        "podcast_mcp.engines.vad_silero.get_shared_vad", return_value=_fake_silero_vad(probs)
    ):
        hit = classify_breath_samples(
            samples,
            4.8,
            sample_rate=16000,
            vad_backend=backend,
            speech_reference_rms=_SPEECH_RMS,
            noise_floor_rms=_FLOOR_RMS,
            bounds=BreathSearchBounds(
                cut_edge="start",
                search_sec=(4.8, 5.3),
                crossing_sec=5.2,
                keep_out=keep_out,
            ),
            defaults=load_defaults(),
        )

    assert hit is None
    control = _shaped_noise(16000, _FLOOR_RMS)
    control[3200:7040] = _shaped_noise(3840, 0.026)
    with patch(
        "podcast_mcp.engines.vad_silero.get_shared_vad",
        return_value=_fake_silero_vad([0.0] * 6 + [0.2] * 8 + [0.0] * 18),
    ):
        valid = classify_breath_samples(
            control,
            4.8,
            sample_rate=16000,
            vad_backend=backend,
            speech_reference_rms=_SPEECH_RMS,
            noise_floor_rms=_FLOOR_RMS,
            bounds=BreathSearchBounds(
                cut_edge="start",
                search_sec=(4.8, 5.3),
                crossing_sec=5.2,
            ),
            defaults=load_defaults(),
        )
    assert valid is not None
    assert valid.start == pytest.approx(5.0, abs=0.01)


def test_final_protection_is_unchanged_when_disabled() -> None:
    from podcast_mcp.edits.cut_safety import protect_cut_breaths

    with patch("podcast_mcp.edits.breath_detect.load_mono_window") as read:
        disabled = protect_cut_breaths(
            _host_project(),
            "host",
            5.0,
            5.2,
            defaults={"tighten": {"breath_handling": {"enabled": False}}},
        )
    assert disabled == (5.0, 5.2)
    read.assert_not_called()


@pytest.mark.parametrize("backend", ["heuristic", "silero"])
@pytest.mark.parametrize(
    "protection", ["quiet", "voiced", "onset", "decay", "noise_floor", "window", "search", "long"]
)
def test_crossing_breath_refines_only_a_safe_quiet_onset(backend: str, protection: str) -> None:
    from podcast_mcp.edits.breath_detect import classify_breath_samples

    samples = _shaped_noise(16000, _FLOOR_RMS)
    samples[3200:4800] = _shaped_noise(1600, 0.0008)
    samples[4800:7040] = _shaped_noise(2240, 0.026)
    keep_out = []
    search = (4.8, 5.6)
    window_start = 4.8
    probs = [0.0] * 9 + [0.2] * 5 + [0.0] * 18
    if protection == "voiced":
        samples[3200:4800] = _harmonic_tone(1600, 0.0008)
    elif protection == "onset":
        samples[7040:8640] = _shaped_noise(1600, 0.0008)
        samples[8640:10240] = _harmonic_tone(1600, _SPEECH_RMS)
        keep_out = [(5.34, 5.44)]
    elif protection == "decay":
        samples[1600:3200] = _harmonic_tone(1600, _SPEECH_RMS)
        keep_out = [(4.9, 5.0)]
    elif protection == "noise_floor":
        samples[:4800] = _shaped_noise(4800, 0.0008)
    elif protection == "window":
        samples = samples[3200:]
        window_start = 5.0
        probs = [0.0] * 3 + [0.2] * 5 + [0.0] * 18
    elif protection == "search":
        search = (5.05, 5.6)
    elif protection == "long":
        samples[160:4800] = _shaped_noise(4640, 0.0008)

    def classify(crossing):
        with patch(
            "podcast_mcp.engines.vad_silero.get_shared_vad",
            return_value=_fake_silero_vad(probs),
        ):
            return classify_breath_samples(
                samples,
                window_start,
                sample_rate=16000,
                vad_backend=backend,
                speech_reference_rms=_SPEECH_RMS,
                noise_floor_rms=_FLOOR_RMS,
                bounds=BreathSearchBounds(
                    max_duration_sec=0.4,
                    cut_edge="start",
                    keep_out=keep_out,
                    search_sec=search,
                    crossing_sec=crossing,
                ),
                defaults=load_defaults(),
            )

    seed = classify(None)
    if protection != "decay":
        assert seed is not None
        assert seed.start == pytest.approx(5.1, abs=0.015)
    refined = classify(5.2)
    if protection == "quiet":
        assert refined is not None
        assert refined.start == pytest.approx(5.0)
        assert refined.end == pytest.approx(5.24)
    else:
        assert refined is None


# Pause trims (#1055). A pause trim removes only the air inside it. A track's air is its
# room tone, read between its own words; the pause's quiet is the 20th percentile of the
# pause's own 10 ms frames (digital silence included) held to that room, and a sound is a
# run more than 3 dB over that quiet, dips of up to 50 ms bridged, that peaks at least
# 10 dB over it. No edge may sit inside a sound. A sound that reaches 40 dB under the
# track's speech level stays whole and the trim is the longest run between such sounds; a
# quieter sound is removed whole or left whole. The same rule runs on every dialogue
# track a session ripple removes. The fixture track's room tone is -70 dBFS and its speech
# -15 dBFS, so that ceiling is -55 dBFS; its words sit at 4.0-4.3 and 5.45-5.75 around
# the pause.


def _protect(cut: tuple[float, float], *, placed=(), gap_floor=_FLOOR_RMS, **kw):
    from podcast_mcp.edits.cut_safety import protect_cut_breaths

    with patch(
        "podcast_mcp.edits.breath_detect.load_mono_window",
        side_effect=_fake_windows(placed=placed, gap_floor=gap_floor),
    ):
        return protect_cut_breaths(_host_project(), "host", *cut, **kw, defaults=load_defaults())


def _with_guest(project):
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="/tmp/ws/raw/guest.wav", duration_sec=30.0),
        )
    )
    project.clips.append(
        Clip(id="c2", track_id="guest", source_start=0.0, source_end=30.0, timeline_start=0.0)
    )
    return project


# An edge sits some frames off a sound: the 50 ms average that finds it spreads it two frames
# each way, a guard frame keeps the edge out of it, the low band's levels (which see a tonal
# tail the speech band cannot) ring on for a frame or two more, and a stretch that stays over
# the room is a sound out to where it is within a spread of it. Position tests allow six
# frames; ``test_room_model.py`` pins the guard exactly.
_EDGE_TOL = 0.06


def _air(cut, *, placed=(), gap_floor=_FLOOR_RMS, guest=None, words=None, guest_words=()):
    """``pause_air_span`` over the fixture track and its words; ``guest`` is a second
    dialogue track's window fake, the peer a session ripple also cuts, and ``guest_words``
    the ``(text, start, end)`` words it says (a peer with none has no speech level, and
    every sound on it stays whole)."""
    from podcast_mcp.edits.breath_detect import pause_air_span
    from podcast_mcp.models import Transcript, TranscriptWord

    host = _fake_windows(placed=placed, gap_floor=gap_floor)
    project = _host_project(_fixture_words() if words is None else words)
    if guest is not None:
        project = _with_guest(project)
        if guest_words:
            project.transcripts.append(
                Transcript(
                    track_id="guest",
                    words=[TranscriptWord(text=t, start=a, end=b) for t, a, b in guest_words],
                )
            )

    def windows(path, start_sec, duration_sec, sample_rate=16000, antialias=False):
        reader = guest if guest is not None and "guest" in str(path) else host
        return reader(path, start_sec, duration_sec, sample_rate)

    with patch("podcast_mcp.edits.session_air.load_mono_window", side_effect=windows):
        return _span(pause_air_span(project, "host", *cut, defaults=load_defaults()))


def _frames_at(levels_db, *, voiced: bool = False) -> np.ndarray:
    """One 10 ms frame per entry at exactly that dBFS: a sound and its fade."""
    n = 160 * len(levels_db)
    source = _harmonic_tone(n, 1.0) if voiced else _shaped_noise(n, 1.0)
    out = np.empty(n, dtype=np.float32)
    for i, level in enumerate(levels_db):
        chunk = source[i * 160 : (i + 1) * 160]
        out[i * 160 : (i + 1) * 160] = _dbfs(level) * chunk / np.sqrt(np.mean(chunk**2))
    return out


def _jittery_room_tone(n: int) -> np.ndarray:
    """Room tone around -71 dBFS whose 10 ms level jitters from frame to frame with a
    standard deviation of 3 dB (a noisy codec, the noise-suppressed air on the lab tape):
    a seventh of its frames sit 3 dB or more over its median, its peaks 9 dB."""
    levels = -71.0 + 3.0 * np.random.default_rng(1008).standard_normal(n // 160 + 1)
    out = _shaped_noise(n, 1.0)
    for i, start in enumerate(range(0, n, 160)):
        chunk = out[start : start + 160]
        out[start : start + 160] = _dbfs(levels[i]) * chunk / np.sqrt(np.mean(chunk**2))
    return out


def _jittery_track(*placed: tuple[np.ndarray, float]) -> tuple[tuple[np.ndarray, float], ...]:
    """``placed`` blobs for :func:`_fake_windows`: jittery room tone throughout, under
    the fixture's words from 3.0 s; the first 3 s hold only room tone."""
    room = _jittery_room_tone(round(10.2 * 16000))
    tone = _harmonic_tone(4800, _SPEECH_RMS)
    words = [(tone, at) for at in [*np.arange(3.0, 4.3, 0.5), *np.arange(5.45, 9.9, 0.5)]]
    return ((room, 0.0), *words, *placed)


def _room_frame() -> np.ndarray:
    """One 10 ms frame at the fixture's room tone: a dip to air inside a sound."""
    return _shaped_noise(160, _FLOOR_RMS)


def test_a_pause_trim_in_its_own_quiet_keeps_its_edges() -> None:
    breath = _shaped_noise(3840, 0.026)

    assert _air((5.0, 5.2)) == pytest.approx((5.0, 5.2), abs=_EDGE_TOL)
    # The same trim with a breath across its end does not keep them.
    assert _air((5.0, 5.2), placed=((breath, 5.1),))[1] < 5.1


def test_room_tone_jittering_over_its_median_is_air_not_sound() -> None:
    # Frame levels 3 dB apart read as the room's own spread: the line sits that far over
    # its median and no frame of it is a sound. A fixed 3 dB over the quietest frames
    # would call a seventh of the air sound. A breath 40 dB over it is still a sound.
    breath = _shaped_noise(2400, 0.026)

    assert _air((5.0, 5.2), placed=_jittery_track()) == pytest.approx((5.0, 5.2), abs=_EDGE_TOL)
    assert _air((5.0, 5.2), placed=_jittery_track((breath, 5.1)))[1] < 5.1


def test_the_air_a_gate_lets_through_is_sound_against_a_gated_pause() -> None:
    # The gate is closed from 4.3 to 5.0 and opens onto room tone that runs into the
    # next word. Against the pause's own digital silence that stretch is one sound
    # that reaches the speech level, so the trim ends before the gate opens.
    gated = np.zeros(11200, dtype=np.float32)

    assert _air((4.8, 5.2), placed=_jittery_track((gated, 4.3))) == pytest.approx(
        (4.8, 4.97), abs=_EDGE_TOL
    )


def test_a_breath_whose_fade_crosses_an_edge_stays_whole() -> None:
    # A breath at 5.0: a 100 ms body 17 dB under the speech, then a fade of 2 dB per
    # frame into the room tone, over the pause's quiet until 5.26. It reaches the
    # ceiling, so it stays whole whether the trim's end falls in its fade or past it.
    breath = _frames_at([-32.0] * 10 + [-33.0 - 2.0 * k for k in range(19)])

    assert _air((4.4, 5.1), placed=((breath, 5.0),)) == pytest.approx((4.4, 4.97), abs=_EDGE_TOL)
    assert _air((4.4, 5.4), placed=((breath, 5.0),)) == pytest.approx((4.4, 4.97), abs=_EDGE_TOL)


def test_a_quiet_breath_goes_whole_or_stays_whole_never_cut_through() -> None:
    # A breath 43 dB under the speech may be removed, but only whole: it goes when the
    # trim holds all of it and stays when its fade crosses the trim's end.
    breath = _frames_at([-58.0] * 10 + [-59.0, -61.0, -63.0, -65.0, -67.0])

    assert _air((4.4, 5.3), placed=((breath, 5.0),)) == pytest.approx((4.4, 5.3), abs=_EDGE_TOL)
    assert _air((4.4, 5.1), placed=((breath, 5.0),)) == pytest.approx((4.4, 4.97), abs=_EDGE_TOL)


def test_a_word_tail_next_to_a_louder_stretch_is_not_cut_partway() -> None:
    # The word at 4.0-4.3 decays 1 dB per frame to the room tone over 4.3-4.85, and the
    # room is 12 dB louder for 3 s on each side of the pause. Measured against the
    # surrounding 10 s that fade's last 60 ms read as air; against the pause's own
    # quiet the trim starts after the fade down to 3 dB over the room, plus a guard frame.
    # The fade is a 140 Hz voice, which the speech band reads 1.7 dB low (its fundamental
    # 2.5 dB down), against the room within half a second of it, a steady -70 dBFS.
    tail = _frames_at([-15.5 - k for k in range(55)], voiced=True)
    louder = _shaped_noise(round(3.0 * 16000), _dbfs(-58.0))

    assert _air((4.5, 5.3), placed=((louder, 0.0), (louder, 6.5), (tail, 4.3))) == pytest.approx(
        (4.85, 5.3), abs=_EDGE_TOL
    )


def test_a_pause_trim_starts_after_the_previous_words_audible_tail() -> None:
    # The word at 4.0-4.3 rings on at -35 dBFS until 5.08, past the trim's start.
    tail = _harmonic_tone(12480, _dbfs(-35.0))

    assert _protect((5.0, 5.4), placed=((tail, 4.3),)) is None
    assert _air((5.0, 5.4), placed=((tail, 4.3),)) == pytest.approx((5.11, 5.4), abs=_EDGE_TOL)


def test_a_breath_into_the_next_word_stays_whole_before_a_pause_trim() -> None:
    # A breath at 5.25 runs straight into the word at 5.45 without falling to air.
    breath = _shaped_noise(3200, 0.026)

    assert _protect((4.4, 5.3), placed=((breath, 5.25),)) is None
    assert _air((4.4, 5.3), placed=((breath, 5.25),)) == pytest.approx((4.4, 5.21), abs=_EDGE_TOL)


def test_a_complete_breath_at_a_pause_trim_end_stays_whole() -> None:
    breath = _shaped_noise(3200, 0.026)

    assert _protect((4.4, 5.3), placed=((breath, 5.2),)) == pytest.approx((4.4, 5.2))
    assert _air((4.4, 5.3), placed=((breath, 5.2),)) == pytest.approx((4.4, 5.17), abs=_EDGE_TOL)


def test_a_breath_in_jittery_room_tone_stays_whole_after_a_pause_trim() -> None:
    breath = _shaped_noise(2400, 0.026)

    start, end = _air((4.4, 5.3), placed=_jittery_track((breath, 5.2)))
    # The breath is 40 dB over the room: the end stops 30 ms before it however far the
    # room's own frames jitter.
    assert (start, end) == pytest.approx((4.4, 5.17), abs=_EDGE_TOL)


def test_bleed_at_a_pause_trim_end_is_sound_not_a_breath() -> None:
    # A peer's voice on this track at -45 dBFS: in the breath band, but voiced.
    bleed = _harmonic_tone(4000, _dbfs(-45.0))

    assert _protect((4.4, 5.2), placed=((bleed, 5.1),)) is None
    assert _air((4.4, 5.2), placed=((bleed, 5.1),)) == pytest.approx((4.4, 5.07), abs=_EDGE_TOL)
    # A mute's edge moves only out of a breath, so the bleed leaves it in place.
    assert _protect((4.4, 5.2), placed=((bleed, 5.1),), strict=False) == pytest.approx((4.4, 5.2))


@pytest.mark.parametrize(
    ("cut", "placed", "kept"),
    [
        pytest.param(
            (4.4, 5.28),
            ((_shaped_noise(4800, 0.026), 5.0), (_room_frame(), 5.25)),
            (4.4, 4.97),
            id="breath-body-end",
        ),
        pytest.param(
            (4.405, 5.2),
            ((_harmonic_tone(4800, _dbfs(-45.0)), 4.3), (_room_frame(), 4.4)),
            (4.63, 5.2),
            id="voiced-decay-start",
        ),
        pytest.param(
            (4.4, 5.2),
            (
                (_shaped_noise(1280, _dbfs(-40.0)), 4.9),
                (_room_frame(), 4.98),
                (_room_frame(), 4.99),
                (_shaped_noise(4800, 0.026), 5.0),
            ),
            (4.4, 4.87),
            id="bump-before-breath",
        ),
    ],
)
def test_a_dip_of_up_to_30_ms_does_not_end_a_sound(cut, placed, kept) -> None:
    # A breath or a voiced decay flutters across the quiet for 10-20 ms; the sound
    # goes on after the dip, so no edge may sit in it.
    assert _air(cut, placed=placed) == pytest.approx(kept, abs=_EDGE_TOL)


def test_a_gated_track_keeps_its_word_tails_and_breaths_from_a_pause_trim() -> None:
    # A tight gate: digital silence except each word, its 40 ms tail and a breath, both
    # 25 dB under the speech. The gate holds the track at zero for most of its quiet, so that
    # silence is its room and every live run is a sound.
    tail = _harmonic_tone(640, _dbfs(-40.0))
    tails = [(tail, at + 0.3) for at in [*np.arange(0.0, 4.3, 0.5), *np.arange(5.45, 9.9, 0.5)]]
    breath = _shaped_noise(4800, _dbfs(-40.0))

    assert _air((4.35, 5.1), placed=(*tails, (breath, 5.0)), gap_floor=0.0) == pytest.approx(
        (4.37, 4.97), abs=_EDGE_TOL
    )


def test_a_pause_trim_keeps_an_untranscribed_voiced_sound_whole() -> None:
    # A hum at the speech level in the middle of the pause that no transcript word covers.
    hum = _harmonic_tone(1600, _SPEECH_RMS)

    start, end = _air((4.4, 5.3), placed=((hum, 4.7),))

    # It ends at 4.8; the trim starts after it, once its low-band ring has died into the room.
    assert 4.83 <= start <= 4.95 and end == pytest.approx(5.3)


def test_a_pause_trim_with_no_air_left_is_dropped() -> None:
    breath = _shaped_noise(6400, 0.026)

    assert _air((5.0, 5.2), placed=((breath, 4.9),)) == PauseAirSkip.NO_AIR


def test_a_peers_onset_at_a_ripple_edge_shrinks_the_trim() -> None:
    # A session ripple removes the same window from every dialogue track. The gated
    # guest's word at 5.2 starts inside the trim's end, so the trim ends before it.
    guest = _fake_windows(gap_floor=0.0, placed=((_harmonic_tone(3200, _SPEECH_RMS), 5.2),))

    assert _air((4.4, 5.3), guest=guest) == pytest.approx((4.4, 5.17), abs=_EDGE_TOL)


def test_a_peers_word_inside_the_trim_splits_the_air_as_the_trims_own_would() -> None:
    # A session ripple removes the span from the peer too, and one rule judges every
    # track: the peer's word at 4.6-4.7 splits the air as a word of the trim's own does,
    # and the longer stretch after it (4.73 to 5.3) is the trim. A quiet peer sound
    # inside, 43 dB under the peer's speech, goes whole with the air.
    # The guest's gated track says the fixture's words, which are its speech level.
    guest_words = _fixture_words()
    word = _fake_windows(gap_floor=0.0, placed=((_harmonic_tone(1600, _SPEECH_RMS), 4.6),))
    quiet = _fake_windows(gap_floor=0.0, placed=((_shaped_noise(1600, _dbfs(-58.0)), 4.6),))

    assert _air((4.4, 5.3), guest=word, guest_words=guest_words) == pytest.approx(
        (4.73, 5.3), abs=_EDGE_TOL
    )
    assert _air((4.4, 5.3), guest=quiet, guest_words=guest_words) == pytest.approx(
        (4.4, 5.3), abs=_EDGE_TOL
    )


def test_a_pause_a_peer_talks_through_is_skipped() -> None:
    guest = _fake_windows(gap_floor=0.0, placed=((_harmonic_tone(16000, _SPEECH_RMS), 4.35),))

    assert _air((4.4, 5.3), guest=guest) == PauseAirSkip.NO_AIR


def test_a_peers_quiet_sound_over_the_whole_trim_leaves_no_air() -> None:
    # Gate-passed noise 43 dB under the guest's speech from 4.4 to 5.05 covers the trim.
    noise = _fake_windows(gap_floor=0.0, placed=((_shaped_noise(10400, _dbfs(-58.0)), 4.4),))

    assert _air((4.45, 4.9), guest=noise) == PauseAirSkip.NO_AIR


def test_a_silent_peer_track_never_blocks_a_pause_trim() -> None:
    def silent(path, start_sec, duration_sec, sample_rate=16000, antialias=False):
        return np.zeros(
            round(max(0.0, min(duration_sec, 30.0 - start_sec)) * sample_rate), dtype=np.float32
        )

    word = _fake_windows(gap_floor=0.0, placed=((_harmonic_tone(1600, _SPEECH_RMS), 4.7),))

    assert _air((4.4, 5.3), guest=silent) == pytest.approx((4.4, 5.3), abs=_EDGE_TOL)
    # A peer that does speak there is not silent.
    assert _air((4.4, 5.3), guest=word)[0] > 4.7


def _fixture_words() -> list[tuple[str, float, float]]:
    """The fixture track's words (300 ms every 500 ms around the 4.3-5.45 pause)."""
    starts = [*np.arange(0.0, 4.3, 0.5), *np.arange(5.45, 9.9, 0.5)]
    return [(f"w{i}", float(at), float(at) + 0.3) for i, at in enumerate(starts)]


def test_a_pause_mostly_its_own_sound_is_not_its_own_air() -> None:
    # A breath 42 dB under the speech fills 87% of the pause (4.36-5.34): the pause's
    # 20th percentile sits inside it. Against the track's room tone (-70 dBFS, 13 dB
    # under the breath) it is a sound, so a trim keeps its edges out of it.
    breath = _frames_at([-72.0] + [-57.0] * 98 + [-72.0])

    assert _air((4.5, 5.3), placed=((breath, 4.35),)) == PauseAirSkip.NO_AIR
    assert _air((4.4, 5.44), placed=((breath, 4.35),)) == pytest.approx((5.37, 5.42), abs=_EDGE_TOL)


def test_a_sound_under_the_ceiling_goes_whole_with_the_air_around_it() -> None:
    # The same breath, 42 dB under the speech, with air 120 ms either side of it: a sound
    # that quiet may be removed whole, so it does not split the trim. The trim stops at
    # the words' own sounds (the fade out of the word at 4.0-4.3 and into the one at 5.45).
    breath = _frames_at([-72.0] + [-57.0] * 83 + [-72.0])

    assert _air((4.31, 5.44), placed=((breath, 4.45),)) == pytest.approx(
        (4.33, 5.42), abs=_EDGE_TOL
    )


def test_a_peer_breathing_through_the_pause_leaves_no_air_on_its_track() -> None:
    # The guest's room is -70 dBFS and it breathes at -57 from 4.36 to 5.5, past both
    # edges of the trim. The guest's own 20th percentile of the pause is the breath.
    breath = _frames_at([-57.0] * 114)
    guest = _fake_windows(placed=((breath, 4.36),))

    assert _air((4.45, 5.3), guest=guest) == PauseAirSkip.NO_AIR
    assert _air((4.4, 5.44), guest=guest) == PauseAirSkip.NO_AIR


def test_a_peer_breath_that_ends_inside_the_pause_moves_the_end_edge_out_of_it() -> None:
    # The same breath ends at 5.0 with a 60 ms fade, and the trim's start sits inside it:
    # the start moves to the end of the breath's sound (the fade down to 3 dB over the room),
    # a guard frame past it.
    breath = _frames_at([-57.0] * 60 + [-60.0, -63.0, -66.0, -68.0, -69.0, -70.0])
    guest = _fake_windows(placed=((breath, 4.36),))

    assert _air((4.45, 5.3), guest=guest) == pytest.approx((5.03, 5.3), abs=_EDGE_TOL)


def test_a_track_that_sounds_all_through_the_window_has_no_room_to_read() -> None:
    # Words back to back from 0 to 9.9 s leave under half a second between them outside the
    # pause, and there is no more of the track to widen to: its room cannot be measured,
    # which is no air to find but not the same skip.
    words = [(f"w{i}", i * 0.5, i * 0.5 + 0.5) for i in range(20)]
    host = _fake_windows()
    project = _host_project(words)

    with patch("podcast_mcp.edits.session_air.load_mono_window", side_effect=host):
        assert (
            _span(pause_air_span(project, "host", 4.4, 5.3, defaults=load_defaults()))
            == PauseAirSkip.NO_ROOM
        )


def test_a_silent_peer_mic_with_only_room_tone_never_blocks_a_pause_trim() -> None:
    # An ungated second mic that carries -70 dBFS room tone and never speaks nearby:
    # its room tone is its air.
    def room_only(path, start_sec, duration_sec, sample_rate=16000, antialias=False):
        left = max(0.0, min(duration_sec, 30.0 - start_sec))
        return _shaped_noise(round(left * sample_rate), _FLOOR_RMS, sample_rate)

    word = _fake_windows(gap_floor=0.0, placed=((_harmonic_tone(1600, _SPEECH_RMS), 4.7),))

    assert _air((4.4, 5.3), guest=room_only) == pytest.approx((4.4, 5.3), abs=_EDGE_TOL)
    assert _air((4.4, 5.3), guest=word)[0] > 4.7


def _rumbling_room(*breaths: tuple[np.ndarray, float]) -> tuple[tuple[np.ndarray, float], ...]:
    """``placed`` blobs for :func:`_fake_windows`: a 40 Hz rumble at -58 dBFS over -78 dBFS
    room tone throughout, ``breaths`` mixed onto it, under the fixture's words."""
    n = round(10.2 * 16000)
    rumble = np.sin(2 * np.pi * 40.0 * np.arange(n) / 16000) * _dbfs(-58.0) * np.sqrt(2.0)
    room = (rumble + _shaped_noise(n, _dbfs(-78.0))).astype(np.float32)
    for breath, at in breaths:
        i = round(at * 16000)
        room[i : i + breath.size] += breath
    tone = _harmonic_tone(4800, _SPEECH_RMS)
    words = [(tone, at) for at in [*np.arange(0.0, 4.3, 0.5), *np.arange(5.45, 9.9, 0.5)]]
    return ((room, 0.0), *words)


def test_a_room_rumble_does_not_hide_a_breath_from_a_pause_trim() -> None:
    # The room is 40 Hz rumble at -58 dBFS over -78 dBFS of tone. A broadband breath at
    # -60 dBFS adds only 4 dB to the rumble but is 18 dB over the room in the speech band, so
    # a trim whose start sits in it moves to its end.
    breath = _frames_at([-60.0] * 60)

    assert _air((4.5, 5.3), placed=_rumbling_room((breath, 4.4))) == pytest.approx((5.03, 5.3))
    # With no breath in the pause the rumble is no sound, and the trim stands.
    assert _air((4.5, 5.3), placed=_rumbling_room()) == pytest.approx((4.5, 5.3), abs=_EDGE_TOL)


def _rumble_up_to(hi_hz: float, rms_db: float, seconds: float = 10.2) -> np.ndarray:
    """Noise from 25 Hz to ``hi_hz`` at ``rms_db`` rms: a room's rumble, reaching ``hi_hz``."""
    n = round(seconds * 16000)
    spectrum = np.fft.rfft(np.random.default_rng(55).standard_normal(n))
    freqs = np.fft.rfftfreq(n, d=1 / 16000)
    spectrum[(freqs < 25.0) | (freqs > hi_hz)] = 0.0
    rumble = np.fft.irfft(spectrum, n)
    return (rumble * _dbfs(rms_db) / np.sqrt(np.mean(rumble**2))).astype(np.float32)


def test_a_rumble_reaching_110_hz_does_not_hide_a_breath_from_a_pause_trim() -> None:
    # A 25 to 110 Hz rumble at -60 dBFS over a -74 dBFS room, and a breath 12 dB over that
    # room from 5.10 to 5.45 across the trim's end. A band that passes from 120 Hz lets the
    # rumble's top through, reads the room 7 dB high and ends the trim at 5.18, 7 dB up the
    # breath; the band from 160 Hz leaves the rumble out, and the trim ends where the breath
    # starts.
    track = _natural_track(
        -74.0, 7, (_rumble_up_to(110.0, -60.0), 0.0), (_breath_over(-74.0, 12.0), 5.1)
    )

    assert _air((4.4, 5.3), placed=track) == pytest.approx((4.4, 5.11), abs=_EDGE_TOL)


def _hum_tail(hz: float, rms_db: float, seconds: float = 0.4) -> np.ndarray:
    """A tone at ``hz`` under a raised-cosine envelope: the low note a word dies away on."""
    n = round(seconds * 16000)
    t = np.arange(n) / 16000
    envelope = np.sin(np.linspace(0.0, np.pi, n)) ** 2
    return (np.sin(2 * np.pi * hz * t) * envelope * _dbfs(rms_db) * np.sqrt(2.0)).astype(np.float32)


def test_a_tail_in_the_low_band_the_speech_band_stops_is_still_a_sound_to_a_pause_trim() -> None:
    # A 120 Hz hum at -76 dBFS from 5.10 to 5.50 crosses the trim's end, in a -74 dBFS room.
    # The speech band passes 120 Hz 12 dB down, 14 dB under the room, so only the low band's
    # levels, where the hum stands far over the room's thin slice of it, know it is there: they
    # end the trim where the hum rises out of the room, 5.12. With the speech band alone the
    # trim would end at 5.3, inside the hum.
    track = _natural_track(-74.0, 7, (_hum_tail(120.0, -76.0), 5.1))

    assert _air((4.4, 5.3), placed=track) == pytest.approx((4.4, 5.12), abs=_EDGE_TOL)


def _wandering_room(room_db: float, seed: int, trough_at: float, periods=(0.9, 2.1)) -> np.ndarray:
    """A natural room whose level wanders 6 dB either side of ``room_db`` (two slow
    swings, of 3.6 and 2.4 dB, over ``periods``), both at their lowest at ``trough_at``:
    pumping, an HVAC cycle, a compressor's release."""
    n = round(10.2 * 16000)
    since = np.arange(n) / 16000 - trough_at
    swing_db = -3.6 * np.cos(2 * np.pi * since / periods[0]) - 2.4 * np.cos(
        2 * np.pi * since / periods[1]
    )
    return (_natural_room(room_db, seed) * 10 ** (swing_db / 20)).astype(np.float32)


@pytest.mark.parametrize(
    ("seed", "breath_at", "trough_at", "cut", "expected"),
    [(8, 5.275, 5.35, (4.4, 5.38), (4.4, 5.32)), (7, 5.15, 5.3, (4.4, 5.3), (4.4, 5.21))],
    ids=["rising-into-the-word", "peaking-before-the-word"],
)
def test_a_breath_over_a_dip_in_a_wandering_room_stays_whole(
    seed: int, breath_at: float, trough_at: float, cut, expected
) -> None:
    # The room wanders 6 dB either side of -73 dBFS and is at its lowest, -79, under a
    # breath 9 dB over that low room (350 ms from ``breath_at``) that crosses the trim's
    # end. Read over the whole recording the room's line and reach sit over the breath: the
    # trim ended 5 dB up a breath that rises into the next word, and 8 dB up one that
    # peaks and falls back before it. Read within a quarter of a second of each frame, the
    # room under the breath is its own, and the trim ends before the breath.
    room = _mixed_onto(
        _wandering_room(-73.0, seed, trough_at), (_breath_over(-79.0, 9.0), breath_at)
    )
    tone = _harmonic_tone(4800, _SPEECH_RMS)
    words = [(tone, at) for at in [*np.arange(0.0, 4.3, 0.5), *np.arange(5.45, 9.9, 0.5)]]

    assert _air(cut, placed=((room, 0.0), *words)) == pytest.approx(expected, abs=_EDGE_TOL)


def test_a_room_swinging_so_far_that_its_line_reaches_the_speech_gives_up_its_air() -> None:
    # The same swing around -70 dBFS puts the recording's line within 40 dB of the speech, a
    # room that cannot tell air from sound however its dips are followed: no trim, and no edge
    # in a breath either.
    room = _mixed_onto(_wandering_room(-70.0, 8, 5.35), (_breath_over(-76.0, 9.0), 5.275))
    tone = _harmonic_tone(4800, _SPEECH_RMS)
    words = [(tone, at) for at in [*np.arange(0.0, 4.3, 0.5), *np.arange(5.45, 9.9, 0.5)]]

    assert _air((4.4, 5.38), placed=((room, 0.0), *words)) == PauseAirSkip.NO_AIR


def test_a_decay_within_four_db_of_the_room_is_still_its_sound() -> None:
    # A word's tail steps down into a -70 dBFS room and rests 4 dB over it for 60 ms
    # (4.39-4.45). This room is as steady as a room reads (its spread is the 0.22 dB of
    # stationary noise), so its line is 1 dB over its median and 4 dB is far over it: a
    # trim starting at 4.42 moves to the end of the sound. A line 6 dB over the room would
    # have called it air.
    tail = _frames_at([-50.0, -56.0, -62.0] + [-66.0] * 6)

    assert _air((4.42, 5.44), placed=((tail, 4.36),)) == pytest.approx((4.48, 5.42), abs=_EDGE_TOL)


# --- rooms read from their own levels (#1055): a steady room draws a tight line ----------


def _natural_room(room_db: float, seed: int, seconds: float = 10.2) -> np.ndarray:
    """Stationary noise at ``room_db`` rms: its 10 ms levels wander by themselves, as a real
    room's do (the ``_shaped_noise`` fixtures hold every frame at exactly one level)."""
    n = round(seconds * 16000)
    return (np.random.default_rng(seed).standard_normal(n) * _dbfs(room_db)).astype(np.float32)


def _breath_over(room_db: float, over_db: float, seconds: float = 0.35) -> np.ndarray:
    """A breath whose loudest 10 ms frame is ``over_db`` over a room at ``room_db``: lowpassed
    noise under a raised-cosine envelope, so it fades in and out through the room."""
    n = round(seconds * 16000)
    breath = _shaped_noise(n, 1.0) * np.sin(np.linspace(0.0, np.pi, n)) ** 1.5
    frames = breath[: n - n % 160].reshape(-1, 160)
    loudest = np.sqrt(np.mean(frames**2, axis=1)).max()
    return (breath * _dbfs(room_db + over_db) / loudest).astype(np.float32)


def _mixed_onto(room: np.ndarray, *blobs: tuple[np.ndarray, float]) -> np.ndarray:
    for blob, at in blobs:
        i = round(at * 16000)
        room[i : i + blob.size] += blob
    return room


def _natural_track(
    room_db: float = -70.0, seed: int = 7, *blobs: tuple[np.ndarray, float]
) -> tuple[tuple[np.ndarray, float], ...]:
    """``placed`` blobs for :func:`_fake_windows`: a natural room with ``blobs`` mixed onto
    it, under the fixture's words."""
    room = _mixed_onto(_natural_room(room_db, seed), *blobs)
    tone = _harmonic_tone(4800, _SPEECH_RMS)
    words = [(tone, at) for at in [*np.arange(0.0, 4.3, 0.5), *np.arange(5.45, 9.9, 0.5)]]
    return ((room, 0.0), *words)


def test_a_steady_room_without_a_breath_keeps_the_whole_trim() -> None:
    breath = _breath_over(-70.0, 9.0)

    assert _air((4.4, 5.3), placed=_natural_track()) == pytest.approx((4.4, 5.3), abs=_EDGE_TOL)
    # The same room with a breath 9 dB over it across the trim's end does not: it ends where
    # the breath's fade-in rises out of the room.
    assert _air((4.4, 5.3), placed=_natural_track(-70.0, 7, (breath, 5.2)))[1] < 5.25


@pytest.mark.parametrize("over_db", [5.0, 7.0, 8.0, 9.0])
def test_a_quiet_breath_over_a_steady_room_is_sound_not_air(over_db: float) -> None:
    # The breath, 5 to 9 dB over a room whose frames stay within a dB of its median, runs
    # from 5.10 to 5.45 and crosses the trim's end. It is a sound whatever its height: a
    # trim may not end in it, and no fixed 10 dB peak makes it air. The trim ends 30 ms
    # before the stretch of the breath that rises out of the room.
    track = _natural_track(-70.0, 7, (_breath_over(-70.0, over_db), 5.1))

    assert _air((4.4, 5.3), placed=track) == pytest.approx((4.4, 5.12), abs=_EDGE_TOL)


def test_a_breath_over_a_steady_rooms_trim_start_stays_whole_too() -> None:
    track = _natural_track(-70.0, 7, (_breath_over(-70.0, 5.0), 4.35))

    assert _air((4.4, 5.3), placed=track) == pytest.approx((4.69, 5.3), abs=_EDGE_TOL)


def test_a_quiet_breath_apart_from_the_words_that_the_trim_starts_in_stays_whole() -> None:
    # The breath runs from 4.55 to 4.9, 0.25 s clear of the word before it, so it is a
    # sound of its own that a trim may remove whole but not cut through: starting at 4.6
    # the trim starts after it, and ending in it (the same breath, a trim to 4.7) before it.
    track = _natural_track(-70.0, 7, (_breath_over(-70.0, 9.0), 4.55))

    assert _air((4.6, 5.3), placed=track) == pytest.approx((4.89, 5.3), abs=_EDGE_TOL)
    assert _air((4.45, 4.7), placed=track) == pytest.approx((4.45, 4.55), abs=_EDGE_TOL)


@pytest.mark.parametrize("over_db", [5.0, 7.0])
def test_a_peers_quiet_breath_over_its_steady_room_is_sound_not_air(over_db: float) -> None:
    guest = _fake_windows(
        placed=_natural_track(-72.0, 13, (_breath_over(-72.0, over_db), 5.1)), gap_floor=0.0
    )

    assert _air((4.4, 5.3), guest=guest) == pytest.approx((4.4, 5.12), abs=_EDGE_TOL)


@pytest.mark.parametrize(
    ("db_per_frame", "expected"),
    [(1.0, (4.94, 5.42)), (0.5, PauseAirSkip.NO_AIR)],
)
def test_a_slow_decay_into_a_steady_room_is_sound_until_it_reaches_the_room(
    db_per_frame: float, expected
) -> None:
    # The word at 4.0-4.3 decays at 1 dB (or half a dB) per 10 ms from -15 dBFS into a
    # -70 dBFS room. At 1 dB it is 3 dB over the room at 4.85 and gone at 4.92: the trim
    # starts there. At half a dB it is still 3 dB over the room at 5.40, 40 ms before the
    # trim's end: no air is left.
    tail = _frames_at(
        [-15.0 - db_per_frame * k for k in range(round(62 / db_per_frame))], voiced=True
    )
    track = _natural_track(-70.0, 7, (tail, 4.3))

    assert _air((4.35, 5.42), placed=track) == (
        pytest.approx(expected, abs=_EDGE_TOL) if isinstance(expected, tuple) else expected
    )


def test_percussion_in_the_pause_splits_the_air() -> None:
    # Two kicks 25 dB under the speech, at 4.50 and 5.00, each fading 2 dB a frame for
    # 120 ms. They reach the ceiling, so they stay whole and the trim keeps the longest
    # air between them.
    kick = _frames_at([-40.0 - 2.0 * k for k in range(12)])
    track = _natural_track(-70.0, 7, (kick, 4.5), (kick, 5.0))

    assert _air((4.4, 5.3), placed=track) == pytest.approx((4.65, 4.97), abs=_EDGE_TOL)


def _reader_of(signal: np.ndarray):
    """A ``load_mono_window`` stand-in over one fixed signal."""

    def read(path, start_sec, duration_sec, sample_rate=16000, antialias=False):
        i = round(start_sec * sample_rate)
        return signal[i : i + round(duration_sec * sample_rate)]

    return read


def test_a_silent_peer_mic_carrying_rumble_never_blocks_a_pause_trim() -> None:
    # A second mic that never speaks: -74 dBFS of room tone under a 40 Hz rumble at
    # -50 dBFS. Read in one band the rumble makes it "speak" 24 dB over its room and its
    # whole window one sound; read in the speech band on both sides it is a room and
    # nothing more, and the trim is the host's alone.
    n = round(10.2 * 16000)
    rumble = np.sin(2 * np.pi * 40.0 * np.arange(n) / 16000) * _dbfs(-50.0) * np.sqrt(2.0)
    guest = _reader_of((rumble + _natural_room(-74.0, 31)).astype(np.float32))
    word = _fake_windows(gap_floor=0.0, placed=((_harmonic_tone(1600, _SPEECH_RMS), 4.7),))

    assert _air((4.4, 5.3), guest=guest) == pytest.approx((4.4, 5.3), abs=_EDGE_TOL)
    assert _air((4.4, 5.3), guest=word)[0] > 4.7


def _sparse_after(fluent_until: float, seconds: float, seed: int = 21):
    """A ``seconds`` long natural room under tone words every 400 ms (80 ms apart) to
    ``fluent_until``, and one a second (700 ms apart) after it: words and their signal."""
    starts = [
        *np.arange(0.0, 4.0, 0.4),
        *np.arange(5.5, fluent_until, 0.4),
        *np.arange(fluent_until, seconds, 1.0),
    ]
    starts = [at for at in starts if at + 0.32 < seconds]
    tone = _harmonic_tone(round(0.32 * 16000), _SPEECH_RMS)
    signal = _natural_room(-70.0, seed, seconds)
    for at in starts:
        i = round(at * 16000)
        signal[i : i + tone.size] = tone
    return [(f"w{i}", float(at), float(at) + 0.32) for i, at in enumerate(starts)], signal


def _air_over(words, signal, cut):
    project = _host_project(words)
    with patch("podcast_mcp.edits.session_air.load_mono_window", side_effect=_reader_of(signal)):
        return _span(pause_air_span(project, "host", *cut, defaults=load_defaults()))


def test_a_fluent_stretch_around_the_pause_does_not_take_the_recordings_room_from_it() -> None:
    # Words 80 ms apart for 10 s around the pause leave no frame between them once each is
    # padded 50 ms. The room is the recording's: its pause and the 700 ms gaps of the 30 s
    # after, so the trim stands.
    words, signal = _sparse_after(10.0, 40.0)
    with_breath = signal.copy()
    with_breath[round(5.0 * 16000) : round(5.0 * 16000) + 3200] += _breath_over(-70.0, 30.0, 0.2)

    assert _air_over(words, signal, (4.4, 5.4)) == pytest.approx((4.4, 5.4), abs=_EDGE_TOL)
    # A breath in it is still a sound, whatever the recording around it was.
    assert _air_over(words, with_breath, (4.4, 5.4))[1] < 5.0


def test_a_track_fluent_throughout_has_no_room_to_read_and_is_not_no_air() -> None:
    # Words 80 ms apart for the whole recording: no frame of it lies outside a padded word,
    # whoever else is speaking, so there is no room to read and nothing to say about air.
    starts = [float(at) for at in np.arange(0.0, 39.7, 0.4)]
    tone = _harmonic_tone(round(0.32 * 16000), _SPEECH_RMS)
    signal = _natural_room(-70.0, 21, 40.0)
    for at in starts:
        i = round(at * 16000)
        signal[i : i + tone.size] = tone
    words = [(f"w{i}", at, at + 0.32) for i, at in enumerate(starts)]

    assert _air_over(words, signal, (4.33, 4.39)) == PauseAirSkip.NO_ROOM


@pytest.mark.parametrize("over_db", [5.0, 7.0, 8.0, 9.0])
def test_a_quiet_breath_over_the_fixture_room_is_sound_not_air(over_db: float) -> None:
    # The fixture's room holds every frame at exactly -70 dBFS, so its spread is the
    # least a room can have. A breath straddling the trim's end at 5 to 9 dB over it,
    # faded in and out over two frames, is a sound: the trim ends 20 to 30 ms before it.
    # With the peak rule of rounds 1 to 4 (10 dB over the quiet) it was cut through.
    level = -70.0 + over_db
    breath = _frames_at([level - 6.0, level - 3.0] + [level] * 20 + [level - 3.0, level - 6.0])

    start, end = _air((4.4, 5.3), placed=((breath, 5.15),))

    assert start == pytest.approx(4.4)
    assert 5.12 <= end <= 5.14


def _chord(rms: float) -> np.ndarray:
    """A sustained four-note chord at ``rms`` for the length of the fixture."""
    t = np.arange(round(10.2 * 16000)) / 16000
    notes = ((220.0, 0.1), (277.2, 1.3), (329.6, 2.1), (440.0, 0.7))
    chord = sum(np.sin(2 * np.pi * hz * t + phase) for hz, phase in notes)
    return (chord * rms / np.sqrt(np.mean(chord**2))).astype(np.float32)


def test_a_steady_bed_within_40_db_of_the_speech_leaves_no_air() -> None:
    # A chord 38 dB under the speech: the bed is the room, and a room within 40 dB of the
    # speech cannot tell air from the breaths that sit down to there.
    track = _natural_track(-70.0, 3, (_chord(_dbfs(-53.0)), 0.0))

    assert _air((4.4, 5.3), placed=track) == PauseAirSkip.NO_AIR


@pytest.mark.parametrize("bed_db", [-58.0, -65.0])
def test_a_steady_bed_further_down_is_the_room_and_the_limit_the_decision_names(
    bed_db: float,
) -> None:
    # 43 and 50 dB under the speech, 12 and 5 dB over the true room tone. Nothing in the
    # window's levels tells a bed that is steady everywhere from a steady room, so the
    # bed is read as the room and the trim stands (decision limits).
    track = _natural_track(-70.0, 3, (_chord(_dbfs(bed_db)), 0.0))
    nearer = _natural_track(-70.0, 3, (_chord(_dbfs(-53.0)), 0.0))

    assert _air((4.4, 5.3), placed=track) == pytest.approx((4.4, 5.3), abs=_EDGE_TOL)
    # The same bed 38 dB under the speech is not: that leaves no air at all.
    assert _air((4.4, 5.3), placed=nearer) == PauseAirSkip.NO_AIR


def test_disabled_breath_handling_returns_the_trim_without_reading_audio() -> None:
    def unreadable(path, start_sec, duration_sec, sample_rate=16000, antialias=False):
        raise AssertionError("audio was read")

    off = {"tighten": {"breath_handling": {"enabled": False}}}
    with patch("podcast_mcp.edits.session_air.load_mono_window", side_effect=unreadable):
        got = pause_air_span(_host_project(), "host", 4.4, 5.3, defaults=off)

    assert _span(got) == (4.4, 5.3)


@pytest.mark.parametrize("cut", [(5.3, 5.3), (5.3, 4.4), (4.4, float("nan")), (float("inf"), 5.3)])
def test_an_empty_or_non_finite_span_has_no_air(cut) -> None:
    assert (
        _span(pause_air_span(_host_project(), "host", *cut, defaults=load_defaults()))
        == PauseAirSkip.NO_AIR
    )


def _failing_for(name: str):
    """A ``load_mono_window`` stand-in that cannot read ``name``'s audio and reads the
    fixture track for any other."""
    fixture = _fake_windows()

    def read(path, start_sec, duration_sec, sample_rate=16000, antialias=False):
        if name in str(path):
            raise OSError("no such file")
        return fixture(path, start_sec, duration_sec, sample_rate)

    return read


@pytest.mark.parametrize("unreadable", ["host", "guest"])
def test_audio_that_cannot_be_read_is_no_room_on_any_track_the_ripple_cuts(unreadable) -> None:
    # An edge on a track that cannot be read cannot be checked, the trim's own or a peer's.
    project = _with_guest(_host_project(_fixture_words()))

    with patch(
        "podcast_mcp.edits.session_air.load_mono_window", side_effect=_failing_for(unreadable)
    ):
        got = pause_air_span(project, "host", 4.4, 5.3, defaults=load_defaults())

    assert got == PauseAirSkip.NO_ROOM


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_frame_levels_match_framewise_rms_including_partial_and_missing_frames(dtype):
    rng = np.random.default_rng(5)
    for size, frame_size, count in (
        (0, 10, 3),
        (95, 10, 12),
        (100, 10, 10),
        (37, 400, 2),
        (50, 1, 50),
    ):
        x = rng.normal(0.0, 0.1, size).astype(dtype)
        expected = [_frame_rms(x, f, frame_size) for f in range(count)]
        assert _frame_levels(x, frame_size, count).tolist() == expected

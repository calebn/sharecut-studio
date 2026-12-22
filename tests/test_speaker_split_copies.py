"""Speaker split hands its 16 kHz array on without extra copies and never writes to it (#6502)."""

from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.engines import speaker_split, vad_silero
from podcast_mcp.engines.speaker_hand_overs import frame_levels
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db


def _speechlike(n: int, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 16_000
    out = (0.2 * np.sin(2 * np.pi * 140.0 * t) * (np.sin(2 * np.pi * 3.0 * t) > 0)).astype(
        np.float32
    )
    return out + (0.003 * rng.standard_normal(n)).astype(np.float32)


@pytest.mark.parametrize("size", [0, 5, 319, 320, 321, 320 * 4096, 320 * 4096 * 2 + 777])
def test_frame_levels_equal_the_whole_array_levels(size: int) -> None:
    samples = _speechlike(size)
    samples[: min(size, 640)] = 0.0
    expected = frame_rms_db(samples[: size // 320 * 320], 320, 320, floor_db=DIGITAL_SILENCE_DB)
    assert np.array_equal(frame_levels(samples, 320), expected)


def test_frame_levels_leave_a_read_only_input_alone() -> None:
    samples = _speechlike(20_000)
    samples.flags.writeable = False
    frame_levels(samples, 320)
    assert not samples.flags.writeable


class _Spy:
    WINDOW_SAMPLES = 512

    def __init__(self) -> None:
        self.seen: np.ndarray | None = None

    def speech_probs(self, samples: np.ndarray) -> np.ndarray:
        self.seen = samples
        return np.ones(samples.size // self.WINDOW_SAMPLES, dtype=np.float32)


def test_voiced_frames_pass_a_float32_array_without_copying_it() -> None:
    samples = _speechlike(16_000)
    spy = _Spy()
    with patch.object(vad_silero, "get_shared_vad", return_value=spy):
        voiced = speaker_split.voiced_frames(samples)
    assert spy.seen is samples
    assert voiced is not None and voiced.all()


def test_voiced_frames_convert_float64_input_once() -> None:
    samples = _speechlike(16_000).astype(np.float64)
    before = samples.copy()
    spy = _Spy()
    with patch.object(vad_silero, "get_shared_vad", return_value=spy):
        speaker_split.voiced_frames(samples)
    assert spy.seen is not None and spy.seen.dtype == np.float32
    assert np.array_equal(samples, before)


@pytest.mark.parametrize("extra", [0, 10])
@pytest.mark.parametrize("read_only", [False, True])
def test_speech_probs_do_not_write_to_the_input(extra: int, read_only: bool) -> None:
    vad = vad_silero.SileroVAD()
    samples = _speechlike(vad_silero.SileroVAD.WINDOW_SAMPLES * 40 + extra)
    expected = vad.speech_probs(samples.copy())
    before = samples.copy()
    samples.flags.writeable = not read_only
    probs = vad.speech_probs(samples)
    assert np.array_equal(probs, expected)
    assert np.array_equal(samples, before)


def test_speech_probs_give_the_model_its_own_buffer() -> None:
    vad = vad_silero.SileroVAD()
    samples = _speechlike(vad_silero.SileroVAD.WINDOW_SAMPLES * 4)
    seen: list[np.ndarray] = []
    run = vad._model.session.run

    class Session:
        def run(self, names: None, feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
            seen.append(feeds["input"])
            return run(names, feeds)

    with patch.object(vad._model, "session", Session()):
        vad.speech_probs(samples)
    assert len(seen) == 1
    assert not np.shares_memory(seen[0], samples)

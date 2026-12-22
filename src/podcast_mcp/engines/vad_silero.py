"""Silero VAD speech-probability wrapper, reused from faster-whisper's bundled model.

`faster-whisper` already ships a Silero VAD ONNX model (`silero_vad_v6.onnx`) and
depends unconditionally on `onnxruntime` to run it (for its own `vad_filter`
transcription option). Since faster-whisper is a core, non-optional dependency
of this project, Silero VAD is effectively free here: no extra download, no
extra optional dependency, no bootstrap step required.

This module is a thin adapter exposing a per-window speech-probability API on
top of `faster_whisper.vad.SileroVADModel`, for callers (breath detection)
that want a probability curve rather than faster-whisper's speech-segment
timestamps. It reuses faster-whisper's model loading, but runs the session
itself: faster-whisper's wrapper copies the whole recording twice first. The
input and state contract is undocumented, so `tests/test_vad_silero.py` pins
the result to the installed wrapper's.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

import numpy as np

from podcast_mcp.engines.debleed_samples import Samples

SPEECH_THRESHOLD = 0.5

log = logging.getLogger(__name__)


def model_path() -> Path:
    """Path to the Silero VAD ONNX model bundled inside faster-whisper."""
    from faster_whisper.utils import get_assets_path

    path = Path(get_assets_path()) / "silero_vad_v6.onnx"
    if not path.is_file():
        raise FileNotFoundError(f"Silero VAD model not found at {path}")
    return path


def is_available() -> bool:
    """Whether Silero VAD can be used (onnxruntime + bundled model present)."""
    import importlib.util

    if importlib.util.find_spec("onnxruntime") is None:
        return False
    try:
        model_path()
    except Exception:
        log.debug("Bundled Silero VAD model unavailable", exc_info=True)
        return False
    return True


class SileroVAD:
    """Per-window speech-probability inference over the bundled Silero VAD model."""

    SAMPLE_RATE = 16000
    WINDOW_SAMPLES = 512
    CONTEXT_SAMPLES = 64
    BATCH_WINDOWS = 10_000  # faster-whisper's own batch: 320 s of audio
    _STATE_SHAPE = (1, 1, 128)

    def __init__(self, model_path_override: Path | None = None) -> None:
        from faster_whisper.vad import SileroVADModel

        self._model = SileroVADModel(str(model_path_override or model_path()))

    def speech_probs(self, samples: Samples) -> np.ndarray:
        """Per-window (32ms @16kHz) speech probability for mono float32 samples.

        Equal to ``SileroVADModel.__call__`` over the whole array, which first copies all of it
        twice. This runs the same session on the same batches and carries the model's state
        between them, so only one batch is ever copied.
        """
        window, context = self.WINDOW_SAMPLES, self.CONTEXT_SAMPLES
        windows = -(-samples.size // window)
        h = c = np.zeros(self._STATE_SHAPE, dtype=np.float32)
        probs = [np.zeros(0, dtype=np.float32)]
        for first in range(0, windows, self.BATCH_WINDOWS):
            count = min(self.BATCH_WINDOWS, windows - first)
            start = first * window
            audio = np.zeros(count * window, dtype=np.float32)
            part = samples[start : start + audio.size]
            audio[: part.size] = part
            batch = np.zeros((count, context + window), dtype=np.float32)
            batch[:, context:] = audio.reshape(count, window)
            batch[1:, :context] = batch[:-1, -context:]
            if first:
                batch[0, :context] = samples[start - context : start]
            if first + count == windows:
                batch[-1, -context:] = 0  # as faster-whisper does to the recording's last window
            out, h, c = self._model.session.run(None, {"input": batch, "h": h, "c": c})
            probs.append(np.asarray(out, dtype=np.float32).reshape(-1))
        return np.concatenate(probs)


@lru_cache(maxsize=1)
def _cached_vad() -> SileroVAD | None:
    """Process-wide singleton, shared across parallel analysis threads.

    `onnxruntime.InferenceSession.run` is safe to call concurrently from
    multiple threads on a single session, so one cached instance is enough.
    """
    if not is_available():
        return None
    try:
        return SileroVAD()
    except Exception:
        log.debug("Could not initialize Silero VAD", exc_info=True)
        return None


def get_shared_vad() -> SileroVAD | None:
    """Shared `SileroVAD` instance, or None if unavailable (caller should fall back)."""
    return _cached_vad()

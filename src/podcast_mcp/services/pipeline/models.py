"""Model catalog names the CLI and GUI adapters use, re-exported from the engines.

Adapters do not import ``engines/``; they reach the Whisper and forced-aligner
catalogs through the ``services.pipeline`` facade instead.
"""

from __future__ import annotations

from podcast_mcp.engines.models.registry import (
    MODELS,
    VIDEO_MODELS,
    ModelSpec,
    model_spec,
    models_for,
    video_models,
)
from podcast_mcp.engines.models.whisper import (
    DEFAULT_WHISPER_MODEL,
    WHISPER_MODEL_IDS,
    WhisperWeightsMissingError,
    persist_whisper_model,
    resolve_whisper_model,
    validate_whisper_model,
)
from podcast_mcp.engines.models.word_aligner import WordAlignerMissingError
from podcast_mcp.engines.onnx_session import OnnxOverrideUnsupportedError

__all__ = [
    "DEFAULT_WHISPER_MODEL",
    "MODELS",
    "VIDEO_MODELS",
    "WHISPER_MODEL_IDS",
    "ModelSpec",
    "OnnxOverrideUnsupportedError",
    "WhisperWeightsMissingError",
    "WordAlignerMissingError",
    "model_spec",
    "models_for",
    "persist_whisper_model",
    "resolve_whisper_model",
    "validate_whisper_model",
    "video_models",
]

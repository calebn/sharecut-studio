"""ASR decode / VAD options for faster-whisper (issue #521).

Whisper hallucinates text over silence (typically low-volume bleed tracks).
Defaults run faster-whisper's built-in Silero VAD (the same bundled model as
``engines/vad_silero.py``) and hallucination-safe decode settings. The single
source of truth for defaults is ``.agents/defaults/pipeline.yaml`` ``transcribe``;
engines built without options read it via ``AsrOptions.from_defaults()``. The dataclass
values below are only the fallback for missing or invalid keys (a test keeps them equal
to the yaml).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, bounded_float
from podcast_mcp.engines.models.word_aligner import (
    DEFAULT_WORD_ALIGNER,
    WORD_ALIGNER_BOOTSTRAP,
    word_aligner_installed,
    word_aligner_override_restriction,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dicts import get_by_path

DEFAULT_TEMPERATURE: tuple[float, ...] = (0.0, 0.2, 0.4)


def normalize_language(language: object) -> str | None:
    """Lowercase primary subtag of an ASR language code.

    None for unset, empty, ``auto`` and any non-string (YAML reads an unquoted ``no``, the
    Norwegian code, as ``false``; quote it as ``"no"``).
    """
    if not isinstance(language, str):
        return None
    code = language.strip().lower().replace("_", "-").split("-")[0]
    return None if code in ("", "auto") else code


@dataclass(frozen=True)
class ForcedAlignment:
    """``transcribe.forced_alignment.enabled`` resolved against the installed word aligner (#780).

    ``requested`` is the config value: ``None`` (unset) follows the model, ``False`` keeps
    Whisper's times, ``True`` requires the aligner. ``installed`` is ``word_aligner_installed``
    at resolve time. Everything else derives from those two, so every reader (engine, step
    report, Studio toggle) sees one decision.
    """

    requested: bool | None
    installed: bool
    model: str = DEFAULT_WORD_ALIGNER

    @classmethod
    def resolve(cls, requested: object) -> ForcedAlignment:
        return cls(
            requested=None if requested is None else bool(requested),
            installed=word_aligner_installed(DEFAULT_WORD_ALIGNER),
        )

    @property
    def enabled(self) -> bool:
        return self.installed and self.requested is not False

    @property
    def blocked(self) -> bool:
        """Explicitly turned on without the model: a run must fail, never fall back silently."""
        return self.requested is True and not self.installed

    @property
    def reason(self) -> str:
        missing = f"word aligner {self.model!r} is not downloaded ({WORD_ALIGNER_BOOTSTRAP})"
        if self.requested is False:
            return "off: transcribe.forced_alignment.enabled is false"
        if not self.installed and (restriction := word_aligner_override_restriction()) is not None:
            return restriction
        if self.requested is True:
            if self.installed:
                return "on: transcribe.forced_alignment.enabled is true"
            return f"blocked: transcribe.forced_alignment.enabled is true but {missing}"
        if self.installed:
            return f"on by default: word aligner {self.model!r} is installed"
        return f"unavailable: {missing}"

    def require(self) -> None:
        """An explicit ``true`` needs a verified model: raise ``ModelMissing`` (download or ``--upgrade``).

        Only the explicit flag pays for the pin hash (seconds on the 360 MB ONNX); the default
        keeps the presence check and lets a corrupt snapshot fail at load, reported per job.
        """
        if self.requested is not True:
            return
        from podcast_mcp.engines.models.registry import require_model
        from podcast_mcp.engines.models.word_aligner import (
            WORD_ALIGNER_ENV,
            WordAlignerMissingError,
            WordAlignerOverrideError,
            word_aligner_override_dir,
            word_aligner_problem,
        )

        override = word_aligner_override_dir()
        # A download cannot fix a bad override (it still wins), so name the variable instead.
        if override is not None and (problem := word_aligner_problem(self.model)) is not None:
            if isinstance(problem, WordAlignerOverrideError):
                raise problem
            raise WordAlignerMissingError(
                self.model,
                f"{WORD_ALIGNER_ENV}={override} has no vocab.json or the model file",
                problem="override is unusable",
                fix=f"point {WORD_ALIGNER_ENV} at a complete snapshot, or unset it",
            )
        require_model("word-aligner", self.model, memoize=False)

    def report(self) -> dict[str, Any]:
        """The ``forced_alignment`` block of ``artifacts/transcript_timing.json`` and the config payload."""
        return {
            "enabled": self.enabled,
            "model": self.model if self.enabled else None,
            "requested": self.requested,
            "installed": self.installed,
            "blocked": self.blocked,
            "reason": self.reason,
        }


def _section(
    defaults: Mapping[str, Any], path: str, *, strict_inputs: bool = False
) -> Mapping[str, Any]:
    node = get_by_path(defaults, path)
    if strict_inputs and node is not None and not isinstance(node, Mapping):
        raise CodedValueError(
            f"{path} must be a mapping or null", code="pipeline_config_value_invalid"
        )
    return node if isinstance(node, Mapping) else {}


def _temperatures(
    value: Any, default: tuple[float, ...], *, strict_inputs: bool = False
) -> tuple[float, ...]:
    if strict_inputs:
        values = value if isinstance(value, (list, tuple)) else (value,)
        if any(isinstance(item, (Mapping, list, tuple, set, frozenset)) for item in values):
            raise CodedValueError(
                "transcribe.decode.temperature must contain scalar values",
                code="pipeline_config_value_invalid",
            )
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, (list, tuple)) or not value:
        return default
    return tuple(bounded_float(v, 0.0, 0.0, 1.0) for v in value)


@dataclass(frozen=True)
class AsrOptions:
    language: str | None = "en"
    vad_enabled: bool = True
    vad_threshold: float = 0.25
    vad_min_silence_ms: int = 500
    vad_speech_pad_ms: int = 300
    temperature: tuple[float, ...] = DEFAULT_TEMPERATURE
    no_speech_threshold: float = 0.6
    log_prob_threshold: float = -1.0
    compression_ratio_threshold: float = 2.4
    condition_on_previous_text: bool = True
    hallucination_silence_threshold: float | None = 2.0
    silence_filter_enabled: bool = True
    # Not part of decode_key(): alignment has its own cache beside the ASR cache,
    # so toggling it never re-runs Whisper. The default follows the installed model.
    forced_alignment: ForcedAlignment = field(default_factory=lambda: ForcedAlignment.resolve(None))
    # Flag-only threshold on TranscriptWord.alignment_score; not a decode_key input. A low
    # score flags a word only when its own track carries no speech over the aligned span
    # (the silence filter's test against its own audibility floor, #1382) or another dialogue
    # track is louder there by the bleed margin (#780).
    forced_alignment_min_word_score: float = 0.01
    forced_alignment_bleed_margin_db: float = 3.0

    @property
    def forced_alignment_enabled(self) -> bool:
        return self.forced_alignment.enabled

    @classmethod
    def from_defaults(cls, defaults: EffectiveConfig, *, strict_inputs: bool = False) -> AsrOptions:
        def scalar(value: Any) -> Any:
            if strict_inputs and isinstance(value, (Mapping, list, tuple, set, frozenset)):
                raise CodedValueError(
                    "ASR scalar inputs cannot be containers", code="pipeline_config_value_invalid"
                )
            return value

        base = cls(forced_alignment=ForcedAlignment(requested=None, installed=False))
        transcribe = _section(defaults, "transcribe", strict_inputs=strict_inputs)
        vad = _section(defaults, "transcribe.vad", strict_inputs=strict_inputs)
        dec = _section(defaults, "transcribe.decode", strict_inputs=strict_inputs)
        sil = _section(defaults, "transcribe.silence_filter", strict_inputs=strict_inputs)
        fa = _section(defaults, "transcribe.forced_alignment", strict_inputs=strict_inputs)
        hst = scalar(
            dec.get("hallucination_silence_threshold", base.hallucination_silence_threshold)
        )
        return cls(
            language=scalar(transcribe.get("language", base.language)),
            vad_enabled=bool(scalar(vad.get("enabled", base.vad_enabled))),
            vad_threshold=bounded_float(scalar(vad.get("threshold")), base.vad_threshold, 0.0, 1.0),
            vad_min_silence_ms=int(
                bounded_float(
                    scalar(vad.get("min_silence_duration_ms")), base.vad_min_silence_ms, 0, 60_000
                )
            ),
            vad_speech_pad_ms=int(
                bounded_float(scalar(vad.get("speech_pad_ms")), base.vad_speech_pad_ms, 0, 10_000)
            ),
            temperature=_temperatures(
                dec.get("temperature"), base.temperature, strict_inputs=strict_inputs
            ),
            no_speech_threshold=bounded_float(
                scalar(dec.get("no_speech_threshold")), base.no_speech_threshold, 0.0, 1.0
            ),
            log_prob_threshold=bounded_float(
                scalar(dec.get("log_prob_threshold")), base.log_prob_threshold, -10.0, 0.0
            ),
            compression_ratio_threshold=bounded_float(
                scalar(dec.get("compression_ratio_threshold")),
                base.compression_ratio_threshold,
                0.0,
                20.0,
            ),
            condition_on_previous_text=bool(
                scalar(dec.get("condition_on_previous_text", base.condition_on_previous_text))
            ),
            # None or 0 disables the hallucination skip.
            hallucination_silence_threshold=(
                None if hst is None else bounded_float(hst, 2.0, 0.0, 60.0) or None
            ),
            silence_filter_enabled=bool(scalar(sil.get("enabled", base.silence_filter_enabled))),
            forced_alignment=ForcedAlignment.resolve(scalar(fa.get("enabled"))),
            forced_alignment_min_word_score=bounded_float(
                scalar(fa.get("min_word_score")), base.forced_alignment_min_word_score, 0.0, 1.0
            ),
            forced_alignment_bleed_margin_db=bounded_float(
                scalar(fa.get("evidence_bleed_margin_db")),
                base.forced_alignment_bleed_margin_db,
                0.0,
                60.0,
            ),
        )

    def _vad_parameters(self) -> dict[str, Any]:
        return {
            "threshold": self.vad_threshold,
            "min_silence_duration_ms": self.vad_min_silence_ms,
            "speech_pad_ms": self.vad_speech_pad_ms,
        }

    def _decode_kwargs(self) -> dict[str, Any]:
        return {
            "temperature": list(self.temperature),
            "no_speech_threshold": self.no_speech_threshold,
            "log_prob_threshold": self.log_prob_threshold,
            "compression_ratio_threshold": self.compression_ratio_threshold,
            "condition_on_previous_text": self.condition_on_previous_text,
            "hallucination_silence_threshold": self.hallucination_silence_threshold,
        }

    def decode_key(self) -> dict[str, Any]:
        """JSON-safe cache-key input; VAD params only count when VAD is on."""
        return {
            "vad": self._vad_parameters() if self.vad_enabled else None,
            **self._decode_kwargs(),
        }

    def transcribe_kwargs(self, initial_prompt: str | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"vad_filter": self.vad_enabled, **self._decode_kwargs()}
        if self.vad_enabled:
            kwargs["vad_parameters"] = self._vad_parameters()
        if initial_prompt:
            # Without conditioning, initial_prompt only reaches the first window;
            # hotwords is applied to every window.
            kwargs["initial_prompt" if self.condition_on_previous_text else "hotwords"] = (
                initial_prompt
            )
        return kwargs

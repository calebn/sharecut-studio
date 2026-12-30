"""The settings that a run can finish with, checked before it starts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, bundled_defaults
from podcast_mcp.config.setting_kinds import with_shipped_kinds
from podcast_mcp.export.audio import AUDIO_EXPORT_MEDIA
from podcast_mcp.export.transcript import resolve_caption_limits
from podcast_mcp.pipeline.runner import EXPORT_STEP, select_pipeline_steps
from podcast_mcp.services.pipeline.staged_limits import validate_review_settings
from podcast_mcp.util.coded_error import CodedValueError

_WHOLE_NUMBERS = ("bitrate_kbps", "sample_rate", "channels")
_FORMAT_KEYS = ("ext", "extension", "codec", "format", *_WHOLE_NUMBERS, "extra_args")


def runnable_config(
    config: Mapping[str, Any],
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> EffectiveConfig:
    """*config* with every value of its kind, or a refusal that names the one that isn't.

    When the steps include the export, formats and caption limits that would stop the run at its last step are
    refused too, and a format given by name alone, such as ``mp3``, becomes one.
    """
    ready: EffectiveConfig = with_shipped_kinds(config, bundled_defaults())
    validate_review_settings(ready)
    steps = select_pipeline_steps(from_step, only_step, set(skip_steps or ()))
    if (export := ready.get("export")) and EXPORT_STEP in {name for name, _ in steps}:
        ready["export"] = _usable_export(export)
    return ready


def _usable_export(given: Mapping[str, Any]) -> Mapping[str, Any]:
    export: EffectiveConfig = dict(given)
    if formats := export.get("formats"):
        export["formats"] = [_usable_format(row) for row in formats]
    try:
        resolve_caption_limits(export)
    except ValueError as exc:
        raise _invalid(str(exc)) from exc
    return export


def _usable_format(row: object) -> Mapping[str, Any]:
    made = dict(row) if isinstance(row, Mapping) else {"ext": row}
    ext = str(made.get("ext") or made.get("extension") or "").lstrip(".").lower()
    if not ext or (ext not in AUDIO_EXPORT_MEDIA and not (made.get("codec") or made.get("format"))):
        raise _invalid(
            f"export.formats needs an ext that is one of {', '.join(AUDIO_EXPORT_MEDIA)}, or "
            f"another one with its codec, not {ext or row!r}"
        )
    for key, value in tuple(made.items()):
        if key not in _FORMAT_KEYS:
            raise _invalid(f"export.formats has no setting {key!r}: use {', '.join(_FORMAT_KEYS)}")
        if key not in _WHOLE_NUMBERS or value is None:
            continue
        if isinstance(value, bool) or not str(value).isdecimal():
            raise _invalid(f"{key} in export.formats must be a whole number, not {value!r}")
        made[key] = int(str(value))
    return made


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="pipeline_config_value_invalid")

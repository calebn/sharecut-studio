"""Shared pipeline step selection and validation for owner and guest run callers."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.pipeline.runner import STEP_NAMES
from podcast_mcp.services.pipeline.config import skip_steps_from_enabled
from podcast_mcp.util.coded_error import CodedValueError


def check_steps(
    from_step: str | None, only_step: str | None, skip_steps: Sequence[str] | None
) -> None:
    """Validate step names against ``STEP_NAMES``, raising ``CodedValueError`` on unknown names."""
    if from_step and from_step not in STEP_NAMES:
        raise CodedValueError(f"Unknown from_step: {from_step}", code="pipeline_from_step_unknown")
    if only_step and only_step not in STEP_NAMES:
        raise CodedValueError(f"Unknown only_step: {only_step}", code="pipeline_only_step_unknown")
    if skip_steps:
        bad = [s for s in skip_steps if s not in STEP_NAMES]
        if bad:
            raise CodedValueError(f"Unknown skip_steps: {bad}", code="pipeline_skip_steps_unknown")


def resolve_skip_steps(
    explicit: list[str] | None, *enabled_options: list[str] | None
) -> list[str] | None:
    """Return explicit ``skip_steps`` if given, else convert the first non-None ``enabled`` list."""
    if explicit is not None:
        return explicit
    for enabled in enabled_options:
        if enabled is not None:
            return skip_steps_from_enabled(enabled)
    return None

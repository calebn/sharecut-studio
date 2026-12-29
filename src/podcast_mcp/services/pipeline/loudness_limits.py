"""The loudness that a run can be asked for at all."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dicts import get_by_path

# What loudness normalizing can do, wider than the ranges Settings offers.
_LIMITS = {
    "master.integrated_lufs": (-70.0, -5.0, "LUFS"),
    "master.true_peak_db": (-9.0, 0.0, "dBTP"),
    "master.lra": (1.0, 50.0, "LU"),
    "balance.dialogue_lufs": (-70.0, -5.0, "LUFS"),
}


def require_possible_loudness(config: Mapping[str, Any]) -> None:
    """Refuse a target no episode can have, such as 16 LUFS for a forgotten minus sign."""
    for path, (low, high, unit) in _LIMITS.items():
        value = get_by_path(config, path)
        if value is None:
            continue
        try:
            possible = not isinstance(value, bool) and low <= float(value) <= high
        except (TypeError, ValueError):
            possible = False
        if not possible:
            raise CodedValueError(
                f"{path} cannot be {value!r}: use a number from {low:g} to {high:g} {unit}",
                code="pipeline_config_value_invalid",
            )

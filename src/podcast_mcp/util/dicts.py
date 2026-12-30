"""Small dict helpers shared across layers."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any


def deep_merge(
    base: dict[str, Any], override: dict[str, Any], *, skip_private: bool = True
) -> dict[str, Any]:
    """Deep-copy `base` with `override` merged in (nested dicts merge).

    With ``skip_private`` (default), `_`-prefixed override keys are ignored at every
    level (pipeline config semantics). Pass ``False`` to keep them (transcript context).
    """
    out = copy.deepcopy(base)
    for key, val in override.items():
        if skip_private and key.startswith("_"):
            continue
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val, skip_private=skip_private)
        else:
            out[key] = copy.deepcopy(val)
    return out


def config_diff(run: Mapping[str, Any], base: Mapping[str, Any]) -> dict[str, Any]:
    """What *run* has that *base* doesn't, for :func:`deep_merge` onto another base."""
    out: dict[str, Any] = {}
    for key, value in run.items():
        was = base.get(key)
        if isinstance(value, Mapping) and isinstance(was, Mapping):
            if nested := config_diff(value, was):
                out[key] = nested
        elif key not in base or value != was:
            out[key] = value
    return out


def get_by_path(data: Mapping[str, Any], path: str) -> Any:
    """Value at dotted ``path`` in nested mappings; ``None`` when any part is missing."""
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur

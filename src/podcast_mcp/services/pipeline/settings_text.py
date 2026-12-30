"""Settings as ``path=value``: what ``--set`` takes, and what Analyze prints for it."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import yaml

from podcast_mcp.config.defaults import bundled_defaults, load_defaults
from podcast_mcp.config.setting_kinds import with_shipped_kinds
from podcast_mcp.effects.presets import resolve_presets
from podcast_mcp.pipeline.meta import ALLOWED_CONFIG_TOP_KEYS, set_by_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dicts import get_by_path


def _defaults_have_path(defaults: Mapping[str, Any], path: str) -> bool:
    """True when the dotted ``path`` exists (as a key, not just a non-None value) in ``defaults``."""
    cur: Any = defaults
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return False
        cur = cur[part]
    return True


def _require_known_presets(
    names: Sequence[str], known_presets: Mapping[str, Any], assignment: str
) -> None:
    """Raise ``ValueError`` naming the first of ``names`` that is not a known effect preset."""
    for name in names:
        if name not in known_presets:
            raise CodedValueError(
                f"unknown effect preset: {name!r} (in {assignment!r}); "
                f"known: {', '.join(sorted(known_presets))}",
                code="pipeline_effect_preset_unknown",
            )


def _require_known_mapping_leaves(
    defaults: Mapping[str, Any], path: str, value: Mapping[str, Any], assignment: str
) -> None:
    """Raise ``ValueError`` naming the first leaf of a ``path={...}`` value missing from ``defaults``."""
    for leaf_path, _leaf in _config_leaves(value, path):
        if not _defaults_have_path(defaults, leaf_path):
            raise CodedValueError(
                f"unknown pipeline config key: {leaf_path!r} (in {assignment!r})",
                code="pipeline_config_key_unknown",
            )


def parse_config_assignments(assignments: Sequence[str]) -> Mapping[str, Any]:
    """Parse ``path=value`` CLI/agent overrides (``--set``) into a nested override dict.

    ``value`` is parsed as a YAML scalar or flow value (``true``, ``-36``, ``[0.0, 0.2]``,
    ``null``, JSON arrays/objects all parse as YAML). The top-level key must be one of
    ``ALLOWED_CONFIG_TOP_KEYS``; the dotted path, and every leaf key of a mapping value
    (``focus={...}``), must already exist in the shipped defaults, and under ``effects``
    every preset name (dotted ``effects.<preset>`` or the keys of an ``effects={...}``
    mapping) must be a known preset (builtin or the defaults ``effects:`` overlay), so a
    typo raises instead of silently doing nothing.
    """
    defaults = load_defaults()
    known_presets = resolve_presets(defaults)
    out: dict[str, Any] = {}
    for assignment in assignments:
        if "=" not in assignment:
            raise CodedValueError(
                f"expected path=value, got {assignment!r}", code="pipeline_assignment_malformed"
            )
        path, _, raw_value = assignment.partition("=")
        path = path.strip()
        if not path:
            raise CodedValueError(
                f"empty config key in {assignment!r}", code="pipeline_config_key_empty"
            )
        parts = path.split(".")
        if not all(parts):
            raise CodedValueError(
                f"empty path segment in {assignment!r}", code="pipeline_config_path_empty_segment"
            )
        top = parts[0]
        if top not in ALLOWED_CONFIG_TOP_KEYS:
            raise CodedValueError(
                f"unknown pipeline config key: {top!r} (in {assignment!r})",
                code="pipeline_config_key_unknown",
            )
        if top != "effects" and not _defaults_have_path(defaults, path):
            raise CodedValueError(
                f"unknown pipeline config key: {path!r}", code="pipeline_config_key_unknown"
            )
        if top == "effects" and len(parts) > 1:
            _require_known_presets([parts[1]], known_presets, assignment)
        try:
            value = yaml.safe_load(raw_value) if raw_value else None
            if isinstance(value, bool) and isinstance(get_by_path(bundled_defaults(), path), str):
                value = raw_value.strip()
        except yaml.YAMLError as exc:
            raise CodedValueError(
                f"invalid value for {path!r}: {raw_value!r}",
                code="pipeline_config_value_invalid",
            ) from exc
        if top == "effects" and len(parts) == 1:
            if not isinstance(value, Mapping):
                raise CodedValueError(
                    f"effects must be a mapping of preset names (in {assignment!r})",
                    code="pipeline_effects_not_mapping",
                )
            _require_known_presets([str(k) for k in value], known_presets, assignment)
        if top != "effects" and isinstance(value, Mapping):
            _require_known_mapping_leaves(defaults, path, value, assignment)
        set_by_path(out, path, value)
    return with_shipped_kinds(out, bundled_defaults())


def _config_leaves(patches: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Yield ``(dotted_path, value)`` for each leaf of a nested patch dict."""
    for key, value in patches.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, Mapping) and value:
            yield from _config_leaves(value, path)
        else:
            yield path, value


def config_assignments(patches: Mapping[str, Any]) -> list[str]:
    """Flatten a nested patch dict into ``path=json_value`` assignments (inverse of parsing)."""
    return [f"{path}={json.dumps(value)}" for path, value in _config_leaves(patches)]


def config_assignment_paths(patches: Mapping[str, Any]) -> list[str]:
    """Dotted leaf paths of a nested patch dict (the keys ``config_assignments`` would emit)."""
    return [path for path, _value in _config_leaves(patches)]

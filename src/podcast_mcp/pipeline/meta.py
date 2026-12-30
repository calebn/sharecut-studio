"""Pipeline step graph metadata and curated param field schema for GUI/MCP."""

from __future__ import annotations

from typing import Any

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.pipeline.param_specs_mix import EDIT_MIX_PARAM_SPECS
from podcast_mcp.pipeline.param_specs_prepare import PREPARE_PARAM_SPECS
from podcast_mcp.pipeline.param_specs_prepare import ParamField as ParamField
from podcast_mcp.pipeline.param_specs_prepare import ParamSpec as _ParamSpec
from podcast_mcp.pipeline.param_specs_prepare import ParamType as ParamType
from podcast_mcp.pipeline.runner import ORDERED_STEP_NAMES
from podcast_mcp.pipeline.step_defs import STEP_DEFS as _STEP_DEFS
from podcast_mcp.pipeline.step_defs import StepMeta as StepMeta
from podcast_mcp.util.dicts import get_by_path


def _inferred_type(spec: _ParamSpec, value: Any) -> ParamType:
    if spec.type is not None:
        return spec.type
    if spec.enum is not None:
        return "enum"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "object"


def _resolve_param_fields(
    specs: tuple[_ParamSpec, ...], defaults: dict[str, Any]
) -> tuple[ParamField, ...]:
    fields: list[ParamField] = []
    for spec in specs:
        value = get_by_path(defaults, spec.path)
        kind = _inferred_type(spec, value)
        fields.append(
            ParamField(
                path=spec.path,
                label=spec.label,
                description=spec.description,
                type=kind,
                default=value,
                minimum=spec.minimum,
                maximum=spec.maximum,
                unit=spec.unit,
                enum=spec.enum,
                group=spec.group,
                affects=spec.affects,
                section=spec.section,
            )
        )
    return tuple(fields)


_PARAM_SPECS: tuple[_ParamSpec, ...] = (*PREPARE_PARAM_SPECS, *EDIT_MIX_PARAM_SPECS)

#: The settings the UI and ``podcast pipeline config`` expose, with each one's type and default read
#: from the bundled pipeline YAML so the two cannot drift. ``scripts/export_pipeline_params.py``
#: pins the result, and every YAML key it leaves unexposed, in ``contracts/pipeline-params.json``.
PARAM_FIELDS: tuple[ParamField, ...] = _resolve_param_fields(_PARAM_SPECS, bundled_defaults())

ALLOWED_CONFIG_TOP_KEYS = frozenset(
    {
        "performance",
        "master",
        "balance",
        "compression",
        "debleed",
        "gate_fill",
        "room_tone",
        "prosody",
        "focus",
        "tighten",
        "render",
        "mix",
        "transcribe",
        "analysis",
        "inaudible_cuts",
        "export",
        "effects",
        "social_clips",
        "join_continuity",
        "align",
    }
)

GROUP_ORDER = ("transcript", "editorial", "mix", "global")


def step_meta(step_id: str) -> StepMeta:
    if step_id not in _STEP_DEFS:
        raise KeyError(step_id)
    return _STEP_DEFS[step_id]


def step_noop_reason(step_id: str, config: dict[str, Any]) -> str | None:
    """Why ``step_id`` is a no-op under ``config``, or None when it actually runs work."""
    meta = step_meta(step_id)
    path = meta.noop_unless
    if path is None:
        return None
    if not get_by_path(config, path):
        return f"{path}=false"
    return None


def ordered_step_metas() -> list[dict[str, Any]]:
    """One entry per occurrence in ORDERED_STEP_NAMES (reconcile and debleed appear twice)."""
    out: list[dict[str, Any]] = []
    for i, name in enumerate(ORDERED_STEP_NAMES):
        meta = _STEP_DEFS[name]
        out.append(
            {
                "id": name,
                "index": i,
                "group": meta.group,
                "title": meta.title,
                "summary": meta.summary,
                "kind": meta.kind,
                "depends_on": list(meta.depends_on),
                "requires_components": list(meta.requires_components),
                "param_sections": list(meta.param_sections),
                "enabled_by_default": meta.enabled_by_default,
            }
        )
    return out


def param_fields_payload() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in PARAM_FIELDS:
        row: dict[str, Any] = {
            "path": p.path,
            "label": p.label,
            "description": p.description,
            "type": p.type,
            "default": p.default,
            "group": p.group,
            "section": p.section,
            "affects": list(p.affects),
        }
        if p.minimum is not None:
            row["minimum"] = p.minimum
        if p.maximum is not None:
            row["maximum"] = p.maximum
        if p.unit:
            row["unit"] = p.unit
        if p.enum:
            row["enum"] = list(p.enum)
        rows.append(row)
    return rows


def transitive_depends_on(step_id: str, *, seen: set[str] | None = None) -> set[str]:
    if seen is None:
        seen = set()
    if step_id in seen:
        return seen
    seen.add(step_id)
    meta = _STEP_DEFS.get(step_id)
    if not meta:
        return seen
    for dep in meta.depends_on:
        transitive_depends_on(dep, seen=seen)
    return seen


def dependents_of(step_id: str) -> set[str]:
    """Steps that list ``step_id`` in depends_on (direct + transitive via closure)."""
    direct = {sid for sid, m in _STEP_DEFS.items() if step_id in m.depends_on}
    out = set(direct)
    for d in list(direct):
        out |= dependents_of(d)
    return out


def expand_enable(step_ids: set[str]) -> set[str]:
    out = set(step_ids)
    for sid in list(step_ids):
        out |= transitive_depends_on(sid)
    return {s for s in out if s in _STEP_DEFS}


def cascade_disable(enabled: set[str], disabled_id: str) -> set[str]:
    drop = {disabled_id} | dependents_of(disabled_id)
    return {s for s in enabled if s not in drop}


def set_by_path(data: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = data
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value

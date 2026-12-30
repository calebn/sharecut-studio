"""What an assistant may not leave staged for the host's next run.

``PipelineConfigStore`` asks here before it keeps any write, so every writer is covered.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from typing import Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.edits.align_plan import large_move_sec_from_defaults
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.dicts import get_by_path

GATES = {"require_align_accept": ALIGN_GATE, "require_transcript_refine": REFINE_GATE}
#: Strictest first.
_STRICTNESS = ("require", "waive_unattended", "off")


def refuse(message: str) -> CodedPermissionError:
    return CodedPermissionError(message, code="actor_not_permitted")


def _invalid(path: str, value: object, wanted: str) -> CodedValueError:
    return CodedValueError(
        f"{path} must be {wanted}, not {value!r}", code="pipeline_config_value_invalid"
    )


def validate_review_settings(config: Mapping[str, Any]) -> None:
    """Raise unless the review settings in ``config`` can be compared.

    ``merge_pipeline_config`` calls this, so no writer or run takes a gate section that is not a
    mapping, or a threshold that no move can be measured against (NaN, infinity, a string).
    """
    for name in ("align", "analysis"):
        if name in config and not isinstance(config[name], Mapping):
            raise _invalid(name, config[name], "a mapping")
    for gate in GATES.values():
        section = get_by_path(config, gate.mode_key)
        if section is not None and not isinstance(section, Mapping):
            raise _invalid(gate.mode_key, section, "a mapping")
        mode = (section or {}).get("mode")
        if mode is not None and str(mode).strip().lower() not in _STRICTNESS:
            wanted = f"one of {', '.join(_STRICTNESS)}"
            raise _invalid(f"{gate.mode_key}.mode", mode, wanted)
    align = config.get("align", {})
    if "large_move_sec" in align:
        value = align["large_move_sec"]
        number = isinstance(value, int | float) and not isinstance(value, bool)
        if not (number and math.isfinite(value) and value >= 0):
            raise _invalid("align.large_move_sec", value, "a number of seconds, 0 or more")


def extra_args(config: Mapping[str, Any]) -> list[Any]:
    formats = get_by_path(config, "export.formats")
    rows = formats if isinstance(formats, list) else []
    return [r["extra_args"] for r in rows if isinstance(r, Mapping) and r.get("extra_args")]


def refuse_agent_extra_args(config: Mapping[str, Any]) -> None:
    """Refuse an export with raw FFmpeg arguments: they can name, and replace, any file."""
    if extra_args(config):
        raise refuse(
            "extra_args in export formats is the host's to use: it can write any file. "
            "Export with formats that have no extra_args"
        )


def weakened_settings(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """The dotted paths where ``after`` lets more past a review than ``before`` does."""
    weaker = [
        f"{gate.mode_key}.mode"
        for gate in GATES.values()
        if _STRICTNESS.index(gate.mode(dict(after))) > _STRICTNESS.index(gate.mode(dict(before)))
    ]
    # Not ``after > before``: that is false for NaN, and would let it through.
    if not large_move_sec_from_defaults(dict(after)) <= large_move_sec_from_defaults(dict(before)):
        weaker.append("align.large_move_sec")
    return weaker


def refuse_agent_staged(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    steps: tuple[Collection[str], Collection[str]],
    unattended: tuple[bool, bool],
) -> None:
    """Refuse an assistant's write of the staged settings, given each side of it.

    The staged settings have no History, so the host would not see the change before the run.
    """
    if extra_args(after) != extra_args(before):
        refuse_agent_extra_args(after)
        raise refuse(
            "The staged export formats carry extra_args, which only the host can put back. "
            "Leave export.formats out"
        )
    dropped = sorted(GATES.keys() & (set(steps[0]) - set(steps[1])))
    if dropped:
        raise refuse(f"{', '.join(dropped)} is a review gate; only the host can turn it off")
    weaker = weakened_settings(before, after)
    if unattended[1] and not unattended[0]:
        weaker += [
            f"{gate.mode_key}.mode"
            for gate in GATES.values()
            if gate.mode(dict(after)) == "waive_unattended"
        ]
    if weaker:
        raise refuse(
            f"{', '.join(sorted(set(weaker)))}: this would let the host's next run skip or waive "
            "a review, which only the host can allow"
        )
    path = "transcribe.overwrite_edited"
    if get_by_path(after, path) and not get_by_path(before, path):
        raise refuse(f"{path} is the host's to set: it replaces hand-edited transcripts")

"""Optional fields on a decision or an applied-edit record that stay out of the file when unset."""

from __future__ import annotations

from typing import Any

OMITTED_WHEN_NONE = (
    "triage_rationale",
    "triage_source",
    "command_proposal",
    "queued_under",
    "applied_by",
)


def omit_unset(record: object, data: dict[str, Any]) -> None:
    for name in OMITTED_WHEN_NONE:
        if getattr(record, name, False) is None:
            data.pop(name, None)

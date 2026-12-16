"""Deliver optional-output skip vocabulary and serialization helpers."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import SerializerFunctionWrapHandler

DeliverSkipOutput = Literal["chapters", "listen", "feed", "clips"]
DELIVER_SKIP_OUTPUTS: tuple[DeliverSkipOutput, ...] = ("chapters", "listen", "feed", "clips")
_DELIVER_SKIP_SET = frozenset(DELIVER_SKIP_OUTPUTS)


def clean_deliver_skip(value: Any) -> Any:
    """Normalize editorial.deliver_skip: preserve order, drop unknown/duplicate entries."""
    if value is None:
        return []
    if not isinstance(value, list | tuple):
        return value
    seen: set[str] = set()
    kept: list[str] = []
    for item in value:
        if isinstance(item, str) and item in _DELIVER_SKIP_SET and item not in seen:
            seen.add(item)
            kept.append(item)
    return kept


def omit_empty_deliver_skip(section: Any, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
    data: dict[str, Any] = handler(section)
    if not section.deliver_skip:
        data.pop("deliver_skip", None)
    return data


def omit_none_edit_head(version: Any, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
    data: dict[str, Any] = handler(version)
    if version.edit_head_id is None:
        data.pop("edit_head_id", None)
    return data

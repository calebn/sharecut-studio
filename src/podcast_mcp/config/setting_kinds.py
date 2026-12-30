"""Gives a hand-written setting the kind of value that the shipped one has, or refuses it."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from podcast_mcp.util.coded_error import CodedValueError


def with_shipped_kinds(settings: Any, shipped: Any, path: str = "", *, strict: bool = True) -> Any:
    """A copy of *settings* where each value is of the kind it has in *shipped*.

    YAML reads ``off`` and ``no`` as false, one word is no list, and a group whose lines are all
    comments is null. Those are what they were meant to be. Anything else of the wrong kind
    raises, or stays as it is unless *strict*. So do settings that *shipped* leaves empty or
    doesn't have.
    """
    if isinstance(shipped, Mapping) and isinstance(settings, Mapping):
        return {
            key: with_shipped_kinds(
                value, shipped[key], f"{path}.{key}" if path else str(key), strict=strict
            )
            if key in shipped
            else value
            for key, value in settings.items()
        }
    if isinstance(shipped, Mapping) and settings is None:
        return {}
    if settings is None or shipped is None:
        return settings
    try:
        return _of_kind(settings, shipped, path)
    except CodedValueError:
        if strict:
            raise
        return settings


def _of_kind(value: Any, shipped: Any, path: str) -> Any:
    if isinstance(shipped, Mapping):
        raise _wrong(path, "a group of settings", value)
    if isinstance(shipped, list):
        items = list(value) if isinstance(value, list | tuple) else [value]
        words = all(isinstance(one, str) for one in shipped)
        return ["no" if words and one is False else one for one in items]
    if isinstance(shipped, bool):
        return _switch(path, value)
    if isinstance(shipped, int | float):
        return _number(path, value)
    if value is False:
        return "no" if path.endswith("language") else "off"
    if not isinstance(value, str):
        raise _wrong(path, f'text, in quotes, such as "{shipped}"', value)
    return value


def _switch(path: str, value: Any) -> bool:
    if isinstance(value, bool | int) and value in (0, 1):
        return bool(value)
    raise _wrong(path, "true or false", value)


def _number(path: str, value: Any) -> int | float:
    number = value
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            raise _wrong(path, "a number", value) from None
        number = int(number) if number.is_integer() else number
    if isinstance(number, bool) or not isinstance(number, int | float) or math.isnan(number):
        raise _wrong(path, "a number", value)
    return number


def _wrong(path: str, wanted: str, value: Any) -> CodedValueError:
    return CodedValueError(
        f"{path} must be {wanted}, not {value!r}", code="pipeline_config_value_invalid"
    )

"""Keep a lookup's answer for the life of an object whose inputs do not change."""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable
from typing import Any, Concatenate, ParamSpec, TypeVar, cast

_S = TypeVar("_S", bound="FrozenLookups")
_P = ParamSpec("_P")
_T = TypeVar("_T")


class FrozenLookups:
    """Holds what :func:`frozen_cached` methods answered, when ``frozen``."""

    def __init__(self, *, frozen: bool) -> None:
        self._frozen = frozen
        self._lock = threading.Lock()
        self._cache: dict[tuple[Hashable, ...], Any] = {}


def frozen_cached(
    method: Callable[Concatenate[_S, _P], _T],
) -> Callable[Concatenate[_S, _P], _T]:
    """Answer each set of (hashable, positional) arguments once while the object is frozen."""
    name = method.__name__

    def wrapped(self: _S, /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
        if not self._frozen or kwargs:
            return method(self, *args, **kwargs)
        key = (name, *args)
        with self._lock:
            if key in self._cache:
                return cast(_T, self._cache[key])
        value = method(self, *args, **kwargs)
        with self._lock:
            return cast(_T, self._cache.setdefault(key, value))

    return wrapped

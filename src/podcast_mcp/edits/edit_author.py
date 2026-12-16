from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_AUTHOR: ContextVar[str | None] = ContextVar("edit_author", default=None)


def current_edit_author() -> str | None:
    return _AUTHOR.get()


@contextmanager
def authoring_edits(author: str | None) -> Iterator[None]:
    token = _AUTHOR.set(author)
    try:
        yield
    finally:
        _AUTHOR.reset(token)

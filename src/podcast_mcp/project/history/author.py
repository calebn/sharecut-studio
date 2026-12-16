"""Who is writing the history step being recorded.

Every entry carries the writer's name so a guest's Undo can be limited to what they
wrote. The value rides a ContextVar read once where an entry is built, so no mutation
call site passes it down. ``"host"`` is the default (the app's own person and the CLI).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from podcast_mcp.models.actor import (
    HOST_AUTHOR,
    SHARE_AUTHOR_PREFIX,
    SYSTEM_AUTHOR,
    System,
    acting_as,
    author_of,
    peek_actor,
)


def is_guest_author(author: str | None) -> bool:
    return author is not None and author.startswith(SHARE_AUTHOR_PREFIX)


def current_history_author() -> str:
    actor = peek_actor()
    return HOST_AUTHOR if actor is None else author_of(actor)


@contextmanager
def history_author(author: str) -> Iterator[None]:
    with acting_as(System(author=author)):
        yield


@contextmanager
def share_history_author(author: str | None) -> Iterator[None]:
    """Stamp a guest workspace's writes with its share, except a job's own ``system`` steps."""
    if author is None or current_history_author() == SYSTEM_AUTHOR:
        yield
        return
    with history_author(author):
        yield

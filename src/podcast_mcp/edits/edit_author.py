from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from podcast_mcp.models.agent_policy import AgentReview

_AUTHOR: ContextVar[str | None] = ContextVar("edit_author", default=None)
_QUEUED_UNDER: ContextVar[AgentReview | None] = ContextVar("edit_queued_under", default=None)


def current_edit_author() -> str | None:
    return _AUTHOR.get()


def current_queued_under() -> AgentReview | None:
    return _QUEUED_UNDER.get()


@contextmanager
def authoring_edits(author: str | None, queued_under: AgentReview | None = None) -> Iterator[None]:
    author_token = _AUTHOR.set(author)
    queued_token = _QUEUED_UNDER.set(queued_under)
    try:
        yield
    finally:
        _QUEUED_UNDER.reset(queued_token)
        _AUTHOR.reset(author_token)

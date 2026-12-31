from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NewType, TypeVar

from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.models.episode import EpisodeProject
    from podcast_mcp.models.irreversible import Effect

HOST_AUTHOR = "host"
AGENT_AUTHOR: Literal["agent"] = "agent"
AGENT_AUTHOR_PREFIX = "agent:"
SYSTEM_AUTHOR = "system"
SHARE_AUTHOR_PREFIX = "share:"
ACTOR_ENV_VAR = "PODCAST_ACTOR"
CLI_CLIENT_ID = "cli"

Intent = Literal["apply", "propose"]
AgentSlug = NewType("AgentSlug", str)
DEFAULT_AGENT_SLUG = AgentSlug("agent")
HTTP_AGENT_SLUG = AgentSlug("http")
_SLUG_JUNK = re.compile(r"[^a-z0-9._-]+")
_SLUG_MAX = 40


@dataclass(frozen=True)
class HostPerson:
    surface: Literal["studio", "cli"]
    client_id: str


@dataclass(frozen=True)
class HostAgent:
    slug: AgentSlug
    client_id: str


@dataclass(frozen=True)
class Guest:
    share_id: str
    client_id: str
    capabilities: frozenset[str]
    display_name: str | None = None
    #: An assistant made the link, so the assistant's limits hold for whoever uses it.
    assistant_made: bool = False
    #: The name presence shows for them now, for a command that carries none.
    seen_as: str | None = None
    #: Their AI assistant is writing, over the link's MCP address.
    through_assistant: bool = False

    def __post_init__(self) -> None:
        if not self.capabilities:
            raise CodedPermissionError(
                "a guest actor needs the capabilities of its share",
                code="actor_capabilities_required",
            )


@dataclass(frozen=True)
class System:
    client_id: str = SYSTEM_AUTHOR
    author: str | None = None


SubmitActor = HostPerson | HostAgent | Guest
Actor = SubmitActor | System

_actor: ContextVar[Actor | None] = ContextVar("actor", default=None)


_through_assistant: ContextVar[bool] = ContextVar("through_assistant", default=False)


@contextmanager
def through_link_assistant() -> Iterator[None]:
    """What a share link writes meanwhile, its AI assistant writes."""
    token = _through_assistant.set(True)
    try:
        yield
    finally:
        _through_assistant.reset(token)


def is_through_link_assistant() -> bool:
    return _through_assistant.get()


def link_writer() -> dict[str, str | bool] | None:
    """What History keeps of the guest who is writing, beside their link."""
    actor = peek_actor()
    if not isinstance(actor, Guest):
        return None
    if actor.through_assistant:
        return {"assistant": True}
    name = actor.display_name or actor.seen_as
    return {"name": name} if name else None


def is_guest_author(author: str | None) -> bool:
    return author is not None and author.startswith(SHARE_AUTHOR_PREFIX)


def agent_slug_of(author: str | None) -> str | None:
    if author == AGENT_AUTHOR:
        return DEFAULT_AGENT_SLUG
    if author is not None and author.startswith(AGENT_AUTHOR_PREFIX):
        return author.removeprefix(AGENT_AUTHOR_PREFIX)
    return None


def author_of(actor: Actor) -> str:
    match actor:
        case HostPerson():
            return HOST_AUTHOR
        case HostAgent():
            return f"{AGENT_AUTHOR_PREFIX}{actor.slug}"
        case Guest():
            return f"{SHARE_AUTHOR_PREFIX}{actor.share_id}"
        case System():
            return actor.author or SYSTEM_AUTHOR


@contextmanager
def acting_as(actor: Actor) -> Iterator[None]:
    token = _actor.set(actor)
    try:
        yield
    finally:
        _actor.reset(token)


@contextmanager
def without_actor() -> Iterator[None]:
    token = _actor.set(None)
    try:
        yield
    finally:
        _actor.reset(token)


def peek_actor() -> Actor | None:
    return _actor.get()


_Label = TypeVar("_Label", bound=str)


def writer_label(person: _Label) -> _Label | Literal["agent"]:
    """What a write records about who made it: ``person``, or ``"agent"`` for an assistant."""
    return AGENT_AUTHOR if isinstance(peek_actor(), HostAgent) else person


def agent_is_held(project: EpisodeProject) -> bool:
    return isinstance(peek_actor(), HostAgent) and project.meta.agent_review == "required"


def must_ask(effect: Effect) -> bool:
    """Whether the caller has to ask before ``effect``, whatever the project's review setting."""
    return isinstance(peek_actor(), HostAgent)


def current_history_author() -> str:
    actor = peek_actor()
    return HOST_AUTHOR if actor is None else author_of(actor)


def current_actor() -> Actor:
    actor = _actor.get()
    if actor is None:
        raise CodedPermissionError(
            "no actor is set for this call; fix it at the entry point with acting_as",
            code="actor_missing",
        )
    return actor


def current_host_actor() -> HostPerson | HostAgent:
    actor = current_actor()
    if not isinstance(actor, (HostPerson, HostAgent)):
        raise CodedPermissionError(
            "a host submit needs a host actor; a system job writes through submit_system",
            code="actor_missing",
        )
    return actor


def parse_agent_slug(raw: str | None) -> AgentSlug:
    text = _SLUG_JUNK.sub("-", (raw or "").strip().lower())[:_SLUG_MAX].strip("-")
    return AgentSlug(text) if text else DEFAULT_AGENT_SLUG


def cli_actor_from_wire(raw: str, *, client_id: str) -> HostPerson | HostAgent:
    if raw == HOST_AUTHOR:
        return HostPerson("cli", client_id)
    head, _, slug = raw.partition(":")
    if head == AGENT_AUTHOR:
        return HostAgent(parse_agent_slug(slug), client_id)
    raise CodedValueError(f"unknown actor: {raw!r}", code="actor_unknown")

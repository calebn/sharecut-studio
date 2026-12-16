from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal, NewType

from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

HOST_AUTHOR = "host"
AGENT_AUTHOR = "agent"
SYSTEM_AUTHOR = "system"
SHARE_AUTHOR_PREFIX = "share:"
ACTOR_ENV_VAR = "PODCAST_ACTOR"
CLI_CLIENT_ID = "cli"

Intent = Literal["apply", "propose"]
AgentSlug = NewType("AgentSlug", str)
DEFAULT_AGENT_SLUG = AgentSlug("agent")
HTTP_AGENT_SLUG = AgentSlug("http")
_SLUG = re.compile(r"[a-z0-9._-]{1,40}")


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


def author_of(actor: Actor) -> str:
    match actor:
        case HostPerson():
            return HOST_AUTHOR
        case HostAgent():
            return AGENT_AUTHOR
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
    text = (raw or "").strip().lower()
    return AgentSlug(text) if _SLUG.fullmatch(text) else DEFAULT_AGENT_SLUG


def actor_to_wire(actor: HostPerson | HostAgent) -> str:
    return HOST_AUTHOR if isinstance(actor, HostPerson) else f"{AGENT_AUTHOR}:{actor.slug}"


def cli_actor_from_wire(raw: str, *, client_id: str) -> HostPerson | HostAgent:
    if raw == HOST_AUTHOR:
        return HostPerson("cli", client_id)
    head, _, slug = raw.partition(":")
    if head == AGENT_AUTHOR:
        return HostAgent(parse_agent_slug(slug), client_id)
    raise CodedValueError(f"unknown actor: {raw!r}", code="actor_unknown")

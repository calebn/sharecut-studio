from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from podcast_mcp import settings
from podcast_mcp.models.actor import (
    ACTOR_ENV_VAR,
    CLI_CLIENT_ID,
    HOST_AUTHOR,
    HostAgent,
    HostPerson,
    acting_as,
    cli_actor_from_wire,
)


def resolve_cli_actor() -> HostPerson | HostAgent:
    raw = settings.text(ACTOR_ENV_VAR) or HOST_AUTHOR
    return cli_actor_from_wire(raw, client_id=CLI_CLIENT_ID)


@contextmanager
def cli_actor_scope(*, handed_off: bool) -> Iterator[None]:
    if handed_off:
        yield
        return
    with acting_as(resolve_cli_actor()):
        yield

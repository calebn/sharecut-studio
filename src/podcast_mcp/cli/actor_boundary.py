from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from podcast_mcp import settings
from podcast_mcp.models.actor import (
    ACTOR_ENV_VAR,
    CLI_CLIENT_ID,
    HostAgent,
    HostPerson,
    acting_as,
    cli_actor_from_wire,
    parse_agent_slug,
)

AGENT_MARKERS: Mapping[str, str | None] = {
    "CLAUDECODE": "claude-code",
    "CODEX_THREAD_ID": "codex",
    "CODEX_CI": "codex",
    "CODEX_SANDBOX": "codex",
    "CODEX_SANDBOX_NETWORK_DISABLED": "codex",
    "CURSOR_AGENT": "cursor",
    "GEMINI_CLI": "gemini-cli",
    "COPILOT_CLI": "copilot",
    "COPILOT_AGENT": "copilot",
    "COPILOT_AGENT_SESSION_ID": "copilot",
    "GOOSE_TERMINAL": "goose",
    "CLINE_ACTIVE": "cline",
    "OPENCODE": "opencode",
    "AUGMENT_AGENT": "augment",
    "ANTIGRAVITY_AGENT": "antigravity",
    "AI_AGENT": None,
}


def _detected_agent(environ: Mapping[str, str]) -> HostAgent | None:
    for name, slug in AGENT_MARKERS.items():
        value = environ.get(name, "").strip()
        if value and value.lower() not in {"0", "false"}:
            return HostAgent(parse_agent_slug(slug or value), CLI_CLIENT_ID)
    return None


def resolve_cli_actor() -> HostPerson | HostAgent:
    named = settings.text(ACTOR_ENV_VAR)
    if named:
        return cli_actor_from_wire(named, client_id=CLI_CLIENT_ID)
    return _detected_agent(settings.environ()) or HostPerson("cli", CLI_CLIENT_ID)


@contextmanager
def cli_actor_scope(*, handed_off: bool) -> Iterator[None]:
    if handed_off:
        yield
        return
    with acting_as(resolve_cli_actor()):
        yield

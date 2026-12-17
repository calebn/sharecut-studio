from __future__ import annotations

from podcast_mcp.models.agent_policy import Refuse
from podcast_mcp.services.document_sync import payloads_proposals as p
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_CLI,
    GENERIC_MCP,
    NO_GUI_SENDER,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.handlers import proposals

INTERNAL = "written only by the gate when it holds an agent command for the host"

PROPOSAL_COMMAND_SPECS: dict[str, CommandSpec] = {
    "ProposeCommand": CommandSpec(
        payload=p.ProposeCommandPayload,
        handler=proposals.propose_command,
        host_only_reason=INTERNAL,
        gui=NO_GUI_SENDER,
        mcp=named(GENERIC_MCP),
        cli=named(GENERIC_CLI),
        agent=Refuse(INTERNAL),
    ),
}

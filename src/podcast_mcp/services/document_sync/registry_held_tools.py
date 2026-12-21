from __future__ import annotations

from podcast_mcp.services.document_sync import payloads_held_tools as p
from podcast_mcp.services.document_sync.command_spec import (
    HOLD,
    NO_GUI_SENDER,
    NO_HISTORY_AT_OFF,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.command_summary import describe_stamp_review_gate
from podcast_mcp.services.document_sync.handlers import gates

HELD_TOOL_COMMAND_SPECS: dict[str, CommandSpec] = {
    "StampReviewGate": CommandSpec(
        payload=p.StampReviewGatePayload,
        handler=gates.stamp_review_gate,
        host_only_reason="a review gate is the host's sign-off; an Editor link marks the transcript only through its own guest route",
        gui=NO_GUI_SENDER,
        mcp=named(
            "transcript_refine_done_tool",
            "transcript_refine_waive_tool",
            "align_done_tool",
            "align_waive_tool",
        ),
        cli=named(
            "podcast transcript refine-done",
            "podcast transcript refine-waive",
            "podcast align done",
            "podcast align waive",
        ),
        agent=HOLD,
        agent_off=NO_HISTORY_AT_OFF,
        describe=describe_stamp_review_gate,
    ),
}

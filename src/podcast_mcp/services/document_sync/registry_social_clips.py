from __future__ import annotations

from podcast_mcp.models.agent_policy import Allow, HoldIf
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync import payloads as p
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_CLI,
    GENERIC_MCP,
    GUI_SENT,
    HOLD,
    HOST_DECIDES,
    NO_GUI_SENDER,
    OWN_SOCIAL_CLIP,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.handlers import markers

SOCIAL_CLIP_COMMAND_SPECS: dict[str, CommandSpec] = {
    "AddSocialClip": CommandSpec(
        payload=p.AddSocialClipPayload,
        handler=markers.add_social_clip,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named(GENERIC_MCP),
        cli=named(GENERIC_CLI),
        agent=Allow("an unapproved candidate; approval and export are the host's"),
    ),
    "UpdateSocialClip": CommandSpec(
        payload=p.UpdateSocialClipPayload,
        handler=markers.update_social_clip,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named(GENERIC_MCP),
        cli=named("podcast clips list", GENERIC_CLI),
        agent=HOLD,
        agent_off=OWN_SOCIAL_CLIP,
    ),
    "ProposeSocialClips": CommandSpec(
        payload=p.ProposeSocialClipsPayload,
        handler=markers.propose_social_clips,
        host_only_reason="a rerun recomputes the whole candidate list and holds the project lock, so a share link never starts one",
        gui=GUI_SENT,
        mcp=named("propose_social_clips_tool", GENERIC_MCP),
        cli=named("podcast clips propose", GENERIC_CLI),
        agent=HoldIf(
            "replaces_social_clips",
            "rerunning drops unapproved clip candidates; allowed when replacing nothing",
        ),
    ),
    "ApproveSocialClips": CommandSpec(
        payload=p.ApproveSocialClipsPayload,
        handler=markers.approve_social_clips,
        host_only_reason="approving clips decides what exports, so a share link never approves them",
        gui=NO_GUI_SENDER,
        mcp=named("approve_social_clips_tool", GENERIC_MCP),
        cli=named("podcast clips approve", GENERIC_CLI),
        agent=HOST_DECIDES,
    ),
    "RejectSocialClips": CommandSpec(
        payload=p.RejectSocialClipsPayload,
        handler=markers.reject_social_clips,
        guest=ReviewRole.EDITOR,
        gui=NO_GUI_SENDER,
        mcp=named("reject_social_clips_tool", GENERIC_MCP),
        cli=named(GENERIC_CLI),
        agent=HOLD,
        agent_off=OWN_SOCIAL_CLIP,
    ),
    "UpdateSocialClipDetails": CommandSpec(
        payload=p.UpdateSocialClipDetailsPayload,
        handler=markers.update_social_clip_details,
        host_only_reason="approving a clip decides what exports, so a share link never retitles or approves one",
        gui=GUI_SENT,
        mcp=named("approve_social_clips_tool", GENERIC_MCP),
        cli=named("podcast clips approve", "podcast clips list", GENERIC_CLI),
        agent=HOLD,
        agent_off=OWN_SOCIAL_CLIP,
    ),
    "DeleteSocialClip": CommandSpec(
        payload=p.DeleteSocialClipPayload,
        handler=markers.delete_social_clip,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named("reject_social_clips_tool", GENERIC_MCP),
        cli=named("podcast clips list", GENERIC_CLI),
        agent=HOLD,
        agent_off=OWN_SOCIAL_CLIP,
    ),
}

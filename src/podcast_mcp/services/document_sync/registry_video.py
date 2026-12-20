from __future__ import annotations

from podcast_mcp.models.agent_policy import Refuse
from podcast_mcp.services.document_sync import payloads_video as p
from podcast_mcp.services.document_sync.command_spec import (
    HOLD,
    NO_GUI_SENDER,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.handlers import video

_HOST_ONLY = "changes the episode's camera Program, which share roles do not direct"

VIDEO_COMMAND_SPECS: dict[str, CommandSpec] = {
    "SetProgramMode": CommandSpec(
        payload=p.SetProgramModePayload,
        handler=video.set_program_mode,
        host_only_reason=_HOST_ONLY,
        gui=NO_GUI_SENDER,
        mcp=named("video_program_tool"),
        cli=named("podcast video program mode"),
        agent=HOLD,
    ),
    "SetDirectorParams": CommandSpec(
        payload=p.SetDirectorParamsPayload,
        handler=video.set_director_params,
        host_only_reason=_HOST_ONLY,
        gui=NO_GUI_SENDER,
        mcp=named("video_program_tool"),
        cli=named("podcast video program params"),
        agent=HOLD,
    ),
    "PinShot": CommandSpec(
        payload=p.PinShotPayload,
        handler=video.pin_shot,
        host_only_reason=_HOST_ONLY,
        gui=NO_GUI_SENDER,
        mcp=named("video_program_tool"),
        cli=named("podcast video program pin"),
        agent=HOLD,
    ),
    "UnpinShots": CommandSpec(
        payload=p.UnpinShotsPayload,
        handler=video.unpin_shots,
        host_only_reason=_HOST_ONLY,
        gui=NO_GUI_SENDER,
        mcp=named("video_program_tool"),
        cli=named("podcast video program unpin"),
        agent=HOLD,
    ),
    "SetShotAngle": CommandSpec(
        payload=p.SetShotAnglePayload,
        handler=video.set_shot_angle,
        host_only_reason=_HOST_ONLY,
        gui=NO_GUI_SENDER,
        mcp=named("video_program_tool"),
        cli=named("podcast video program angle"),
        agent=HOLD,
    ),
    "MarkShotsReviewed": CommandSpec(
        payload=p.MarkShotsReviewedPayload,
        handler=video.mark_shots_reviewed,
        host_only_reason=_HOST_ONLY,
        gui=NO_GUI_SENDER,
        mcp=named("video_program_tool"),
        cli=named("podcast video program review"),
        agent=Refuse("reviewed means a person watched the shot"),
    ),
}

from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline import agent_is_held
from podcast_mcp.services.record import RecordControlService


def _ctrl(project_path: str) -> RecordControlService:
    """Open a RecordControlService for the project (internal helper, not an MCP tool)."""
    return RecordControlService(ProjectWorkspace.open(project_path))


def _ctrl_refusing_held_agent(project_path: str, tool: str, instead: str) -> RecordControlService:
    ws = ProjectWorkspace.open(project_path)
    if agent_is_held(ws.project):
        refuse_host_agent(tool, instead)
    return RecordControlService(ws)


def record_state_tool(project_path: str) -> str:
    """Read the live recording-room snapshot (roster, take clock, consent, and the mint preflight: unlanded_take / unlanded_takes = stopped takes not yet saved to the episode, unlanded_saving = how many of those are still uploading or not started, unlanded_stalled = recordings that never finished uploading, land_first_possible = a prediction: true when a land could save a finished recording, nothing is saving and the room's session was not already accepted or skipped; false in such a decided room)."""
    try:
        snap = _ctrl(project_path).snapshot()
    except FileNotFoundError:
        return to_json(
            {
                "available": False,
                "hint": "No record room yet. The host makes one in Studio's Invite sheet.",
            }
        )
    return to_json({"available": True, **snap})


def record_start_tool(
    project_path: str, quiet_please: bool = False, without: list[str] | None = None
) -> str:
    """Host Start for the current record room (a solo take works; refused while a guest in the room has not accepted recording, unless you name them in without). It starts at once; with quiet_please=true the first take first runs the 3-second "Quiet please" countdown shown to the whole room (when the room's setting is on), and the call returns after it. A refusal names each guest who has not accepted with an id. To start without them, pass those ids as without; they are not recorded, but can still join during the take and are recorded from that moment. Ask the host before skipping someone. At agent review `required` (the default) an assistant is refused (`actor_not_permitted`); the host does this in Studio."""
    ctrl = _ctrl_refusing_held_agent(
        project_path, "record_start_tool", "ask the host to start the take on Studio's Record stage"
    )
    return to_json(ctrl.start(quiet_please=quiet_please, without=without or [], surface="mcp"))


def record_pause_tool(project_path: str) -> str:
    """Host Pause for the current take. At the default `record_resume_tool` refuses an assistant, so ask the host first."""
    return to_json(_ctrl(project_path).pause())


def record_resume_tool(project_path: str) -> str:
    """Host Resume for a paused take. At agent review `required` (the default) an assistant is refused (`actor_not_permitted`); the host does this in Studio."""
    ctrl = _ctrl_refusing_held_agent(
        project_path,
        "record_resume_tool",
        "ask the host to use Resume recording on Studio's Record stage",
    )
    return to_json(ctrl.resume())


def record_stop_tool(project_path: str) -> str:
    """Host Stop for the current take. At the default `record_start_tool` refuses an assistant, so ask the host first."""
    return to_json(_ctrl(project_path).stop())


def record_room_tone_tool(project_path: str) -> str:
    """Host Room tone: tell every recorded device to capture one minute of room tone now (lobby or stopped only). At agent review `required` (the default) an assistant is refused (`actor_not_permitted`); the host does this in Studio."""
    ctrl = _ctrl_refusing_held_agent(
        project_path,
        "record_room_tone_tool",
        "ask the host to use Room tone under More on Studio's Record stage",
    )
    return to_json(ctrl.room_tone_countdown())


def record_pre_roll_tool(project_path: str, enabled: bool) -> str:
    """Host setting: turn the 3-second "Quiet please" countdown before the first take on or off for this room (new rooms in the project inherit it; on by default). Read it as pre_roll_enabled in record_state_tool."""
    return to_json(_ctrl(project_path).set_pre_roll(enabled))


def record_guests_see_notes_tool(project_path: str, enabled: bool) -> str:
    """Host setting: turn on or off whether guests see other people's live comments in this recording room (plain `Marker` markers and each guest's own comments always stay visible; off by default). Read it as guests_see_notes in record_state_tool. At agent review `required` (the default) an assistant is refused `enabled=true` (`actor_not_permitted`); the host does this in Studio, and turning it off is allowed."""
    ctrl = (
        _ctrl_refusing_held_agent(
            project_path,
            "record_guests_see_notes_tool with enabled=true",
            "ask the host to turn on Guests see comments under More on Studio's Record stage",
        )
        if enabled
        else _ctrl(project_path)
    )
    return to_json(ctrl.set_guests_see_notes(enabled))


def record_target_tool(project_path: str, target: str = "end") -> str:
    """Host Target: set where this room's session lands (``end``, ``start``, or an ``insert``/``replace`` JSON object that stages the session as a suggestion; refused once a take exists)."""
    return to_json(_ctrl(project_path).set_target(target))


def record_marker_tool(project_path: str, body: str = "Marker") -> str:
    """Host Marker: stamp the open take now; record_land_tool lands it as a comment."""
    return to_json(_ctrl(project_path).marker(body))


def record_land_tool(project_path: str) -> str:
    """Land saved full-quality recordings and live comments on the timeline."""
    return to_json(_ctrl(project_path).land())


def record_discard_take_tool(project_path: str, take_index: int) -> str:
    """Delete a terminal take (refused while its full-quality recordings are still saving to the project). At agent review `required` (the default) an assistant is refused (`actor_not_permitted`)."""
    ctrl = _ctrl_refusing_held_agent(
        project_path,
        "record_discard_take_tool",
        "ask the host to discard the take; Studio has no button for it yet, so the host does it "
        "from the command line",
    )
    return to_json(ctrl.discard_take(take_index))


def record_tracks_tool(project_path: str) -> str:
    """Show which track each recorded person lands on (matched by name to an existing track, new, or ambiguous, which also covers a track already used by someone else: reason track_in_use), with a plain-words reason. Read-only; never sent to guests."""
    return to_json(_ctrl(project_path).tracks())


def record_assign_track_tool(project_path: str, participant_id: str, track: str) -> str:
    """Correct a person's track: put their recordings on an existing track id, or pass track="new" for a new one. At agent review `required` (the default) an assistant's call waits for the host: the reply is `pending_host_approval` and nothing changes until the host approves, so stop and do not retry. Allowed until the session is accepted; one undo step when takes are already staged; a replace follows the person and returns to their old track once no staged take or bed of theirs is left, unless a staged take or bed sits on either track or another person holds it by choice or by an acknowledged, non-tombstoned take (the moved person's own pin or take does not block). Refusal codes: unknown_participant, unknown_track, track_taken, replace_target_track, person_removed, session_already_accepted, session_skipped."""
    from dataclasses import asdict

    from podcast_mcp.services.document_sync import submit_host_command_result

    service = _ctrl(project_path).track_service()
    plan = service.plan(participant_id, track)
    if service.already_set(plan):
        match = next(m for m in service.matches() if m["participant_id"] == participant_id)
        return to_json({**match, "changed": False})
    return to_json(
        submit_host_command_result(
            project_path, "AssignRecordTrack", asdict(plan), client_id="mcp:host"
        )
    )


def register(mcp: MCPServer) -> None:
    """Register recording-room tools on the MCP server."""
    mcp.tool()(record_state_tool)
    mcp.tool()(record_start_tool)
    mcp.tool()(record_pause_tool)
    mcp.tool()(record_resume_tool)
    mcp.tool()(record_stop_tool)
    mcp.tool()(record_room_tone_tool)
    mcp.tool()(record_pre_roll_tool)
    mcp.tool()(record_guests_see_notes_tool)
    mcp.tool()(record_target_tool)
    mcp.tool()(record_marker_tool)
    mcp.tool()(record_land_tool)
    mcp.tool()(record_discard_take_tool)
    mcp.tool()(record_tracks_tool)
    mcp.tool()(record_assign_track_tool)

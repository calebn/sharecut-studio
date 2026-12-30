from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import agent_is_held, must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import (
    RecordControlService,
    add_unused_video,
    delete_unused_video,
    record_video_status,
    refuse_removed_audio,
)
from podcast_mcp.util.coded_error import CodedValueError


def _ctrl(project_path: str) -> RecordControlService:
    """Open a RecordControlService for the project (internal helper, not an MCP tool)."""
    return RecordControlService(ProjectWorkspace.open(project_path))


def _ctrl_refusing_agent(
    project_path: str, effect: Effect, tool: str, instead: str
) -> RecordControlService:
    ws = ProjectWorkspace.open(project_path)
    if must_ask(effect):
        refuse_host_agent(tool, instead)
    return RecordControlService(ws)


def record_state_tool(project_path: str) -> str:
    """Read the live recording-room snapshot (roster, take clock, consent, and the mint preflight: unlanded_take / unlanded_takes = stopped takes not yet saved to the episode, unlanded_saving = how many of those are still uploading or not started, unlanded_stalled = recordings that never finished uploading, land_first_possible = a prediction: true when a land could save a finished recording, nothing is saving and the room's session was not already accepted or skipped; false in such a decided room)."""
    try:
        snap = _ctrl(project_path).snapshot()
    except FileNotFoundError:
        return to_json({"available": False, "hint": "Mint a record room first."})
    return to_json({"available": True, **snap})


def record_start_tool(
    project_path: str, quiet_please: bool = False, without: list[str] | None = None
) -> str:
    """Host Start for the current record room (a solo take works; refused while a guest in the room has not accepted recording, unless you name them in without). It starts at once; with quiet_please=true the first take first runs the 3-second "Quiet please" countdown shown to the whole room (when the room's setting is on), and the call returns after it. A refusal names each guest who has not accepted with an id. To start without them, pass those ids as without; they are not recorded, but can still join during the take and are recorded from that moment. Ask the host before skipping someone."""
    return to_json(
        _ctrl(project_path).start(quiet_please=quiet_please, without=without or [], surface="mcp")
    )


def record_pause_tool(project_path: str) -> str:
    """Host Pause for the current take."""
    return to_json(_ctrl(project_path).pause())


def record_resume_tool(project_path: str) -> str:
    """Host Resume for a paused take."""
    return to_json(_ctrl(project_path).resume())


def record_stop_tool(project_path: str) -> str:
    """Host Stop for the current take."""
    return to_json(_ctrl(project_path).stop())


def record_room_tone_tool(project_path: str) -> str:
    """Host Room tone: tell every recorded device to capture one minute of room tone now (lobby or stopped only)."""
    return to_json(_ctrl(project_path).room_tone_countdown())


def record_pre_roll_tool(project_path: str, enabled: bool) -> str:
    """Host setting: turn the 3-second "Quiet please" countdown before the first take on or off for this room (new rooms in the project inherit it; on by default). Read it as pre_roll_enabled in record_state_tool."""
    return to_json(_ctrl(project_path).set_pre_roll(enabled))


def record_guests_see_notes_tool(project_path: str, enabled: bool) -> str:
    """Host setting: turn on or off whether guests see other people's live comments in this recording room (plain `Marker` markers and each guest's own comments always stay visible; off by default). Read it as guests_see_notes in record_state_tool. At either agent review setting an assistant is refused `enabled=true` (`actor_not_permitted`); the host does this in Studio, and turning it off is allowed."""
    ctrl = (
        _ctrl_refusing_agent(
            project_path,
            Effect.GUESTS_READ,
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
    """Delete a terminal take (refused while its full-quality recordings are still saving to the project). Camera video already saved on the host computer is kept until record_video_delete_tool removes it. At either agent review setting an assistant is refused (`actor_not_permitted`)."""
    ctrl = _ctrl_refusing_agent(
        project_path,
        Effect.TAKE,
        "record_discard_take_tool",
        "ask the host to discard the take; Studio has no button for it yet, so the host does it "
        "from the command line",
    )
    return to_json(ctrl.discard_take(take_index))


def record_refuse_removed_audio_tool(
    project_path: str, session_id: str, participant_id: str
) -> str:
    """Accept no more audio from a guest the host removed, for one recording session, open or ended. What is already in the episode stays; audio still uploading or in temporary storage is never added. A complete take file their page already sent to this computer can still land, as can camera video already sent. It can't be undone. At either agent review setting an assistant is refused (`actor_not_permitted`)."""
    ws = ProjectWorkspace.open(project_path)
    if must_ask(Effect.HELD_AUDIO):
        refuse_host_agent(
            "record_refuse_removed_audio_tool",
            "ask the host to run `podcast record refuse-removed-audio` for this session and participant",
        )
    return to_json(refuse_removed_audio(ws.project, session_id, participant_id))


def record_tracks_tool(project_path: str) -> str:
    """Show which track each recorded person lands on (matched by name to an existing track, new, or ambiguous, which also covers a track already used by someone else: reason track_in_use), with a plain-words reason. Read-only; never sent to guests."""
    return to_json(_ctrl(project_path).tracks())


def record_video_tool(project_path: str) -> str:
    """Show each person's camera video per record session, in seconds: saved (in one of the project's video sources), unused (files held on this computer that the project does not use, one entry a segment: not_added, discarded, damaged or unreadable (the host's own), with its size and path in the project folder), arriving (sending_sec of it not fully uploaded), held, not agreed, unfinished, failed, and refused before it was sent. Take numbers here count from 0 (the page's "take 1" is 0). video_status is off, ok or unreadable. A refused reason is host_away (no usable bucket, and the host's page was not in the live room to take it from the guest's page), store_unreachable, pending_full (too much earlier video still waiting), session_full (a session video limit), too_large, or rejected; may_arrive: a later try by their page may get through; never for session_full, too_large or rejected, nor once the room has ended or the host stopped adding that person's recordings, nor for host_away once the host removed them. For host_away and store_unreachable, sec is only what was offered, so more may be missing. Video a device has not offered is not counted. The host's own (participant_id p_host) is written into the project on this computer, never sent, so its sending_sec is 0; it is counted only once Studio has taken it up after a take, and its refused list is empty. Read-only; never sent to guests."""
    return to_json(record_video_status(ProjectWorkspace.open(project_path).project))


def _segments(take_index: int | None, segment_index: int | None) -> list[tuple[int, int]] | None:
    if segment_index is None:
        return None
    if take_index is None:
        raise CodedValueError("segment_index needs take_index.", code="invalid_record_request")
    return [(take_index, segment_index)]


def record_video_add_tool(
    project_path: str,
    session_id: str,
    participant_id: str,
    take_index: int | None = None,
    segment_index: int | None = None,
) -> str:
    """Put held camera video (a guest's or the host's own) on the timeline: segments record_video_tool lists under unused with kind not_added. Without take_index, all of them. Each result is added, waiting (not on the timeline yet; Studio finishes it while the project is open) or failed, which leaves the video listed; failed with reason waiting_audio means the person's audio is not on the timeline, so add it first. Refusal codes: unused_video_changed, unused_video_not_addable (discarded take, or a damaged or unreadable file), unused_video_not_confirmed, record_take_open (stop the take first), video_disabled. At agent review `required` (the default) an assistant is refused (`actor_not_permitted`)."""
    ws = ProjectWorkspace.open(project_path)
    if agent_is_held(ws.project):
        refuse_host_agent(
            "record_video_add_tool",
            "ask the host to add the video on the session card, or with `podcast record video-add`",
        )
    return to_json(
        add_unused_video(
            ws,
            session_id,
            participant_id,
            segments=_segments(take_index, segment_index),
            take_index=take_index,
        )
    )


def record_video_delete_tool(
    project_path: str,
    session_id: str,
    participant_id: str,
    take_index: int | None = None,
    segment_index: int | None = None,
) -> str:
    """Delete camera video (a guest's or the host's own) that the project does not use (record_video_tool's unused list). Without take_index, all of it for that person in the session. It may be the only copy and it can't be undone, so ask the host. At either agent review setting an assistant is refused (`actor_not_permitted`)."""
    ws = ProjectWorkspace.open(project_path)
    if must_ask(Effect.HELD_VIDEO):
        refuse_host_agent(
            "record_video_delete_tool",
            "ask the host to delete the video on the session card, or with "
            "`podcast record video-delete`",
        )
    return to_json(
        delete_unused_video(
            ws,
            session_id,
            participant_id,
            segments=_segments(take_index, segment_index),
            take_index=take_index,
        )
    )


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
    mcp.tool()(record_refuse_removed_audio_tool)
    mcp.tool()(record_tracks_tool)
    mcp.tool()(record_video_tool)
    mcp.tool()(record_video_add_tool)
    mcp.tool()(record_video_delete_tool)
    mcp.tool()(record_assign_track_tool)

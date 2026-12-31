from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.services.app import ProjectWorkspace, resolve_workspace_dir
from podcast_mcp.services.document import EpisodeService
from podcast_mcp.services.document_sync import submit_host_command_result


def episode_create(workspace_dir: str, name: str = "episode") -> str:
    """Create a new episode project in a workspace folder and return its path.

    ``workspace_dir`` must be a full path (``~`` is allowed); a relative one is refused. So is a
    folder that still holds another episode's ``history/`` or ``artifacts/session/``.
    """
    ws = ProjectWorkspace.create_new(resolve_workspace_dir(workspace_dir), name=name)
    return str(ws.path)


def track_add(
    project_path: str,
    track_id: str,
    file_path: str,
    role: str = "dialogue",
    speaker: str | None = None,
    label: str | None = None,
) -> str:
    """Host only: add a track to the project from an audio file, or from the sound of a video file."""
    refuse_host_agent("track_add")
    ws = ProjectWorkspace.open(project_path)
    return EpisodeService(ws).add_track(
        track_id, file_path, role=role, speaker=speaker, label=label
    )


def track_add_empty_tool(
    project_path: str,
    track_id: str,
    role: str = "dialogue",
    speaker: str | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """Add an empty (silent placeholder) track to the project."""
    return dict(
        submit_host_command_result(
            project_path,
            "AddTrack",
            {"track_id": track_id, "role": role, "speaker": speaker, "label": label},
        )
    )


def track_set_media_tool(project_path: str, track_id: str, file_path: str) -> dict[str, Any]:
    """Host only: replace an existing track's audio with a file, or with the sound of a video file."""
    refuse_host_agent("track_set_media_tool")
    ws = ProjectWorkspace.open(project_path)
    return EpisodeService(ws).set_track_media(track_id, file_path).model_dump()


def track_set_meta_tool(
    project_path: str,
    track_id: str,
    label: str | None = None,
    role: str | None = None,
    speaker: str | None = None,
) -> dict[str, Any]:
    """Update a track's label, role, or speaker metadata.

    On a lane of a speaker split, a new speaker name also becomes the label, unless the label
    was changed by hand or you pass one.
    """
    return dict(
        submit_host_command_result(
            project_path,
            "SetTrackMeta",
            {"track_id": track_id, "label": label, "role": role, "speaker": speaker},
        )
    )


def track_set_volume_tool(project_path: str, track_id: str, fader_db: float) -> dict[str, Any]:
    """Set a track's saved volume in dB (-60 to +12), on top of its staging gain.

    The mix plays the track at ``gain_db + fader_db``; the pipeline's balance
    step never changes the fader. Undoable; stales the premix until re-mixed.
    """
    return dict(
        submit_host_command_result(
            project_path,
            "SetTrackFader",
            {"track_id": track_id, "fader_db": fader_db},
        )
    )


def track_set_mute_tool(project_path: str, track_id: str, muted: bool) -> dict[str, Any]:
    """Mute or unmute a track in the saved mix.

    Play and bounce leave a muted track out at once, and the premix after the
    next re-mix (Refresh). The track stays on the timeline: edits and analysis
    still cover it. Undoable. Solo is a per-listener GUI control, not saved.
    """
    return dict(
        submit_host_command_result(
            project_path,
            "SetTrackMute",
            {"track_id": track_id, "muted": muted},
        )
    )


def track_remove_tool(project_path: str, track_id: str) -> dict[str, Any]:
    """Remove a track from the project."""
    return dict(
        submit_host_command_result(
            project_path,
            "RemoveTrack",
            {"track_id": track_id},
        )
    )


def track_reorder_tool(project_path: str, track_id: str, index: int) -> dict[str, Any]:
    """Move a track to a new position in the track order."""
    return dict(
        submit_host_command_result(
            project_path,
            "ReorderTrack",
            {"track_id": track_id, "index": index},
        )
    )


def register(mcp: MCPServer) -> None:
    """Register episode and track tools on the MCP server."""
    for fn in (
        episode_create,
        track_add,
        track_add_empty_tool,
        track_set_media_tool,
        track_set_meta_tool,
        track_set_volume_tool,
        track_set_mute_tool,
        track_remove_tool,
        track_reorder_tool,
    ):
        mcp.tool()(fn)

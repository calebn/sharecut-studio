"""State every landing step shares: workspace, room, uploads and the land guard."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record.landing_lock import room_land_lock
from podcast_mcp.services.record.live_comments import (
    RecordLiveCommentStore,
    live_comment_store_for,
)
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.state import (
    RecordSnapshot,
)
from podcast_mcp.services.record.track_match import TrackMatch
from podcast_mcp.services.record.upload import (
    RecordUploadService,
    parse_session_id,
)
from podcast_mcp.util.workspace_admission import operation, project_ref

STAGED_TARGET_KINDS = ("insert", "replace")


class LandingBase:
    release: str | None = None  # the held guest inbox file this land may take

    def __init__(self, workspace: ProjectWorkspace, *, session_id: str | None = None) -> None:
        self.workspace = workspace
        resolved_session_id = (
            session_id
            if session_id is not None
            else RecordSessionService.active_session_id(workspace.project)
        )
        if not resolved_session_id:
            raise FileNotFoundError("no active record room")
        self.session_id = parse_session_id(resolved_session_id)
        self._bound_project: EpisodeProject | None = None
        self._bound_room: RecordSessionService | None = None
        self._bound_upload: RecordUploadService | None = None
        self._plan: Mapping[str, TrackMatch] | None = None

    # Bound to the current ``workspace.project``: ``reload()``
    # replaces that object during a land (#503); ``mutate()`` adopts a newer saved project in
    # place. The services are rebuilt only when the project object changes.
    def _rebind(self) -> EpisodeProject:
        project = self.workspace.project
        if project is not self._bound_project:
            self._bound_project = project
            self._bound_room = None
            self._bound_upload = None
        return project

    @property
    def _room(self) -> RecordSessionService:
        project = self._rebind()
        if self._bound_room is None:
            self._bound_room = RecordSessionService(project, session_id=self.session_id)
        return self._bound_room

    @property
    def _upload(self) -> RecordUploadService:
        project = self._rebind()
        if self._bound_upload is None:
            self._bound_upload = RecordUploadService(project, release=self.release)
        return self._bound_upload

    @property
    def _comments(self) -> RecordLiveCommentStore:
        return live_comment_store_for(self.workspace.project)

    @contextmanager
    def _land_guard(self) -> Iterator[None]:
        """Serialize land and discard for this room across threads and processes.

        Workspace admission pins the episode first. The session lock orders threads; the
        room file lock orders processes (ACK auto-land vs. CLI or MCP ``record land``), so
        each land re-reads the previous land's commit and landed marks (#503).
        Waits at most ``RECORD_LAND_LOCK_TIMEOUT_SEC``, then raises ``LandBusyError`` to retry.
        Network or synced filesystems may not honour the OS advisory file locks
        (recording-session.md § Timeline landing).
        """
        project = self.workspace.project
        with (
            operation(project_ref(project)),
            room_land_lock(project.workspace_path(), self.session_id),
        ):
            yield

    def _snapshot_and_choices(self) -> tuple[RecordSnapshot, Mapping[str, str]]:
        from podcast_mcp.services.record.sessions import load_session_recovery_state

        recovered = load_session_recovery_state(self.workspace.project, self.session_id)
        if recovered is not None:
            return recovered
        return RecordSnapshot.model_validate(self._room.snapshot()), self._room.track_choices()

    def _snapshot(self) -> RecordSnapshot:
        return self._snapshot_and_choices()[0]

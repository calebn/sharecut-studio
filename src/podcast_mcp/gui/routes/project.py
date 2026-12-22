from __future__ import annotations

import logging
import math
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from filelock import Timeout
from pydantic import BaseModel

from podcast_mcp.gui.assembler import dump_project_projection
from podcast_mcp.gui.audio import (
    audio_file_response,
    resolve_viewer_transport,
)
from podcast_mcp.gui.host_file_dialog import HOST_PICK_LOCK, pick_episode_project_path, pick_folder
from podcast_mcp.gui.host_reveal import REVEAL_UNAVAILABLE, reveal_in_file_manager
from podcast_mcp.gui.poll_meta import project_meta
from podcast_mcp.gui.response_schemas_host import (
    FolderPickResponse,
    ProjectCloseResponse,
    ProjectMetaResponse,
    ProjectMoveResponse,
    ProjectPathNameResponse,
    ProjectPickResponse,
    ProjectRevealResponse,
    ProsodyOverlayReport,
    RecentProjectForgetResponse,
    RecentProjectsResponse,
)
from podcast_mcp.gui.response_schemas_media import WaveformSnapWindow
from podcast_mcp.gui.response_schemas_ops import HealthResponse
from podcast_mcp.gui.response_schemas_review import (
    HistoryPreviewViewResponse,
    ProjectProjectionPatchResponse,
    ProjectView,
)
from podcast_mcp.gui.routes.deps import (
    NO_STORE,
    PROJECT_NOT_FOUND_CODE,
    attachment_disposition,
    bad_request_error,
    coded_exception_error,
    coded_http_error,
    host_gate,
    media_host_gate,
    peer_host,
    require_loopback_peer,
    resolve_project,
)
from podcast_mcp.gui.routes.handoff import finalize_served_project, set_served_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.project.io import (
    ensure_utf8_path,
    require_episode_project_file,
)
from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.services.app import (
    MovePartial,
    MoveRefused,
    ProjectWorkspace,
    default_workspace_reservation,
    duplicate_project,
    forget_recent,
    move_episode_folder,
    recent_project_cards,
    record_recent,
    resolve_workspace_dir,
)
from podcast_mcp.services.document import (
    HistoryDiffResult,
    HistoryService,
    PlayService,
    TrackTopologyReport,
    TrackTopologyService,
)
from podcast_mcp.services.document_sync import (
    VIEW_PROJECTION_QUERY_DESCRIPTION,
    parse_view_projection,
)
from podcast_mcp.services.media import restore_freed
from podcast_mcp.services.session_sync import is_loopback_host
from podcast_mcp.util.coded_error import CodedError, GuardRefusal
from podcast_mcp.util.process import SPAWN_ERRORS
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.workspace_admission import (
    StaleWorkspaceError,
    WorkspaceAuthorityError,
    WorkspaceRef,
    operation,
    project_ref,
)

log = logging.getLogger(__name__)

router = APIRouter()
_HOST_GATE = [Depends(host_gate)]
_MEDIA_HOST_GATE = [Depends(media_host_gate)]


class CreateProjectBody(BaseModel):
    # Blank: the server picks <workspace root>/<name>, numbered when taken (Home's tiles).
    workspace_dir: str = ""
    name: str = "episode"


class OpenProjectBody(BaseModel):
    path: str


class MoveProjectBody(BaseModel):
    path: str
    dest_parent: str
    # The caller's session client id: its own presence row does not count as another window.
    client_id: str | None = None


def _peer_may_switch_project(request: Request) -> bool:
    """Loopback peers may create/open and retarget served_project."""
    host = peer_host(request)
    return host is None or is_loopback_host(host)


def pin_served_if_allowed(request: Request, project_path: Path) -> None:
    if not _peer_may_switch_project(request):
        return
    served = project_path.resolve()
    if request.app.state.served_project != served:
        set_served_project(request.app, served)
        record_recent(served)


def _unpin_served_if_allowed(request: Request) -> None:
    if not _peer_may_switch_project(request):
        return
    set_served_project(request.app, None)


def _require_episode_path(path_raw: str) -> Path:
    try:
        return require_episode_project_file(path_raw, require_utf8=True)
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="project_path_invalid") from exc
    except FileNotFoundError as exc:
        raise coded_exception_error(404, exc, code="project_file_missing") from exc


def _open_validated(path_raw: str) -> ProjectWorkspace:
    """Resolve workspace/file path, require episode.sharecut, load project."""
    path = _require_episode_path(path_raw)
    try:
        return ProjectWorkspace.open(path)
    except Exception as exc:
        raise coded_exception_error(400, exc, code="project_open_failed") from exc


@router.post("/api/project/create", dependencies=_HOST_GATE, response_model=ProjectPathNameResponse)
def create_project(
    body: CreateProjectBody,
    request: Request,
) -> dict[str, str]:
    """Create a new episode workspace (host / loopback only)."""
    if not _peer_may_switch_project(request):
        raise coded_http_error(
            403, "project create not allowed from this client", code="project_create_not_allowed"
        )
    name = body.name.strip() or "episode"
    requested = body.workspace_dir.strip()
    target = None
    try:
        if requested:
            ensure_utf8_path(name)
            target = resolve_workspace_dir(requested)
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="project_path_invalid") from exc

    try:
        reservation = None
        if target is None:
            target, reservation = default_workspace_reservation(name)
        ws = ProjectWorkspace.create_new(target, name=name, reservation=reservation)
    except Exception as exc:
        raise coded_exception_error(400, exc, code="project_create_failed") from exc
    pin_served_if_allowed(request, ws.path)
    record_recent(ws.path)
    return {"project_path": str(ws.path), "name": ws.project.name}


@router.post(
    "/api/project/pick",
    dependencies=_HOST_GATE,
    response_model=ProjectPickResponse,
    response_model_exclude_unset=True,
)
def pick_project_path(
    request: Request,
) -> dict[str, Any]:
    """Show a host OS file dialog; return a path without pinning served_project."""
    if not _peer_may_switch_project(request):
        raise coded_http_error(
            403, "project pick not allowed from this client", code="project_pick_not_allowed"
        )
    if not HOST_PICK_LOCK.acquire(blocking=False):
        raise coded_http_error(409, "A file dialog is already open", code="file_dialog_open")
    try:
        try:
            result = pick_episode_project_path()
        except ValueError as exc:
            raise coded_exception_error(400, exc, code="project_path_invalid") from exc
        if result.unavailable:
            return {"unavailable": True, "detail": result.detail}
        if result.cancelled:
            body: dict[str, object] = {"cancelled": True}
            if result.detail:
                body["detail"] = result.detail
            return body
        if not result.path:
            raise coded_http_error(
                400,
                result.detail or "No project path selected",
                code="project_path_required",
            )
        # Basename gate only — full schema validation happens on open.
        path = _require_episode_path(result.path)
        return {"project_path": str(path)}
    finally:
        HOST_PICK_LOCK.release()


@router.post(
    "/api/project/pick-folder",
    dependencies=_HOST_GATE,
    response_model=FolderPickResponse,
    response_model_exclude_unset=True,
)
def pick_project_folder(
    request: Request,
) -> dict[str, Any]:
    """Show a host OS choose-folder dialog; return the folder without touching any project."""
    require_loopback_peer(request)
    if not HOST_PICK_LOCK.acquire(blocking=False):
        raise coded_http_error(409, "A file dialog is already open", code="file_dialog_open")
    try:
        result = pick_folder()
    finally:
        HOST_PICK_LOCK.release()
    if result.unavailable:
        return {"unavailable": True, "detail": result.detail}
    if result.cancelled or not result.path:
        body: dict[str, object] = {"cancelled": True}
        if result.detail:
            body["detail"] = result.detail
        return body
    return {"folder": result.path}


@router.post("/api/project/open", dependencies=_HOST_GATE, response_model=ProjectPathNameResponse)
def open_project_path(
    body: OpenProjectBody,
    request: Request,
) -> dict[str, str]:
    """Validate an existing project and retarget served_project on loopback."""
    if not _peer_may_switch_project(request):
        raise coded_http_error(
            403,
            "project open/switch not allowed from this client",
            code="project_open_not_allowed",
        )
    ws = _open_validated(body.path)
    pin_served_if_allowed(request, ws.path)
    record_recent(ws.path)
    return {"project_path": str(ws.path), "name": ws.project.name}


@router.post("/api/project/close", dependencies=_HOST_GATE, response_model=ProjectCloseResponse)
def close_project_path(
    request: Request,
) -> dict[str, bool]:
    """Unpin served_project on loopback (host home / New project)."""
    if not _peer_may_switch_project(request):
        raise coded_http_error(
            403, "project close not allowed from this client", code="project_close_not_allowed"
        )
    _unpin_served_if_allowed(request)
    return {"ok": True}


def _require_recent_access(request: Request) -> None:
    if not _peer_may_switch_project(request):
        raise coded_http_error(
            403,
            "recent projects not available from this client",
            code="project_recent_not_allowed",
        )


@router.get("/api/projects/recent", dependencies=_HOST_GATE, response_model=RecentProjectsResponse)
def list_recent_projects(
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """The last opened episodes on this machine as Home cards (host / loopback only)."""
    _require_recent_access(request)
    cards = recent_project_cards(
        getattr(request.app.state, "jobs", None),
        waiting_for_setup=(
            request.app.state.setup_runs.waiting if request.app.state.setup_runs_enabled else None
        ),
    )
    response.headers["Cache-Control"] = "no-store"
    return {"projects": cards}


@router.delete(
    "/api/projects/recent",
    dependencies=_HOST_GATE,
    response_model=RecentProjectForgetResponse,
)
def forget_recent_project(
    request: Request,
    path: str = Query(..., description="Path of the entry to drop from the list"),
) -> dict[str, bool]:
    """Remove one entry from the recent list; the project itself is never touched."""
    _require_recent_access(request)
    return {"removed": forget_recent(path)}


@router.post(
    "/api/projects/recent/reveal",
    dependencies=_HOST_GATE,
    response_model=ProjectRevealResponse,
)
def reveal_recent_project(
    body: OpenProjectBody,
    request: Request,
) -> dict[str, bool]:
    """Show one episode's folder in this computer's file manager (Home's card menu)."""
    _require_recent_access(request)
    require_loopback_peer(request)
    path = _require_episode_path(body.path)
    if not reveal_in_file_manager(path):
        raise coded_http_error(
            409, "This computer couldn't open its file manager.", code="reveal_unavailable"
        )
    return {"revealed": True}


@router.post("/api/project/reveal", dependencies=_HOST_GATE, response_model=ProjectRevealResponse)
def reveal_project(
    body: OpenProjectBody,
    request: Request,
) -> dict[str, bool]:
    """Show the served episode's project file in this computer's file manager (Settings' "Saved in")."""
    require_loopback_peer(request)
    path = _require_episode_path(str(resolve_project(body.path, request)))
    if not reveal_in_file_manager(path):
        raise coded_http_error(409, REVEAL_UNAVAILABLE, code="reveal_unavailable")
    return {"revealed": True}


_MOVE_STATUS = {"move_dest_invalid": 400, "move_failed": 500}


@router.post("/api/project/move", dependencies=_HOST_GATE, response_model=ProjectMoveResponse)
def move_project_folder(
    body: MoveProjectBody,
    request: Request,
) -> dict[str, str]:
    """Move the served episode's folder into ``dest_parent`` (Settings' "Saved in" > Move)."""
    require_loopback_peer(request)
    path = _require_episode_path(str(resolve_project(body.path, request)))
    app = request.app
    pinned = getattr(app.state, "served_project", None) is not None

    def _verify_served(expected: Path) -> None:
        if not pinned:
            return
        current = getattr(app.state, "served_project", None)
        if current is None or Path(current).resolve() != expected:
            raise MoveRefused(
                "This episode is no longer the open project.",
                code="project_path_not_allowed",
            )

    try:
        moved = move_episode_folder(
            path,
            body.dest_parent,
            jobs=getattr(app.state, "jobs", None),
            caller_client_id=body.client_id,
            serve=(lambda target: set_served_project(app, target)) if pinned else (lambda _t: None),
            on_moved=lambda old, new, source: _follow_setup_runs(app, old, new, source),
            verify_served=_verify_served if pinned else None,
            finalize_served=(lambda _t: finalize_served_project(app)) if pinned else None,
        )
    except MovePartial as exc:
        detail = {"detail": str(exc), "project_path": str(exc.project_path)}
        raise coded_http_error(409, detail, code=exc.code) from exc
    except MoveRefused as exc:
        raise coded_http_error(_MOVE_STATUS.get(exc.code, 409), str(exc), code=exc.code) from exc
    return {"project_path": str(moved.project_path), "previous_path": str(moved.previous_path)}


def _follow_setup_runs(app: Any, old: Path, new: Path, source: WorkspaceRef | None) -> None:
    """Point a queued first run at the moved episode (#4088); the move itself already stands."""
    queue = getattr(app.state, "setup_runs", None)
    if queue is None:
        return
    try:
        queue.moved(old, new, source=source)
    except Exception:
        log.warning("Could not move the queued setup run of %s", old, exc_info=True)


@router.post(
    "/api/projects/recent/duplicate",
    dependencies=_HOST_GATE,
    response_model=ProjectPathNameResponse,
)
def duplicate_recent_project(
    body: OpenProjectBody,
    request: Request,
) -> dict[str, str]:
    """Copy one episode into a new folder and list it; the original is untouched."""
    _require_recent_access(request)
    source = _require_episode_path(body.path)
    try:
        copied, name = duplicate_project(source)
    except Exception as exc:
        raise coded_exception_error(400, exc, code="project_duplicate_failed") from exc
    return {"project_path": str(copied), "name": name}


@router.get("/api/health", response_model=HealthResponse)
def health(request: Request) -> dict[str, bool]:
    from podcast_mcp.gui.bind import BOOT_TOKEN_HEADER, boot_token_accepted

    if not boot_token_accepted(request.headers.get(BOOT_TOKEN_HEADER)):
        raise coded_http_error(401, "invalid boot token", code="invalid_boot_token")
    return {"ok": True}


@router.get(
    "/api/project",
    dependencies=_HOST_GATE,
    response_model=ProjectView | ProjectProjectionPatchResponse,
    response_model_exclude_unset=True,
)
def get_project(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    phase: str | None = Query(
        None,
        description=VIEW_PROJECTION_QUERY_DESCRIPTION,
    ),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    pin_served_if_allowed(request, project_path)
    try:
        projection = parse_view_projection(phase)
    except ValueError as exc:
        raise bad_request_error(exc) from exc
    ws = ProjectWorkspace.open(project_path)
    return dump_project_projection(ws, projection=projection)


def _project_file_download_name(project_path: Path, saved_at: float) -> str:
    folder = re.sub(r"[^A-Za-z0-9._-]+", "-", project_path.parent.name).strip("-.") or "episode"
    stamp = datetime.fromtimestamp(saved_at).strftime("%Y-%m-%d-%H%M")
    return f"{folder}-{stamp}.sharecut"


@router.get(
    "/api/project/file",
    dependencies=_HOST_GATE,
    response_class=Response,
    responses={200: {"content": {"application/json": {}}}},
)
def get_project_file(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> Response:
    project_path = resolve_project(path, request)
    if project_path.name != EPISODE_PROJECT_FILENAME:
        raise coded_http_error(
            400, f"not an {EPISODE_PROJECT_FILENAME} file", code="project_path_invalid"
        )
    try:
        with project_path.open("rb") as handle:
            data = handle.read()
            saved_at = os.fstat(handle.fileno()).st_mtime
    except FileNotFoundError as exc:
        raise coded_http_error(
            404, f"Project not found: {project_path}", code=PROJECT_NOT_FOUND_CODE
        ) from exc
    except OSError as exc:
        raise coded_http_error(
            500,
            f"The project file could not be read: {exc.strerror or 'unreadable'}",
            code="project_file_unreadable",
        ) from exc
    return Response(
        data,
        media_type="application/json",
        headers={
            **NO_STORE,
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": attachment_disposition(
                _project_file_download_name(project_path, saved_at)
            ),
        },
    )


@router.get(
    "/api/project/meta",
    dependencies=_HOST_GATE,
    response_model=ProjectMetaResponse,
    response_model_exclude_unset=True,
)
def get_project_meta(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    return project_meta(project_path)


@router.get("/api/waveform-snap", dependencies=_HOST_GATE, response_model=WaveformSnapWindow)
def get_waveform_snap(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    track_id: str = Query(...),
    start: float = Query(...),
    end: float = Query(...),
    timeline: bool = Query(False),
    focus: float | None = Query(None),
) -> WaveformSnapWindow:
    """Windowed inaudible-cut preview + silence-island ticks for the snap overlay."""
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    from podcast_mcp.services.document import AnalysisService

    try:
        return AnalysisService(ws).waveform_snap_window(
            track_id=track_id,
            start=start,
            end=end,
            timeline=timeline,
            focus=focus,
        )
    except (KeyError, ValueError) as exc:
        raise coded_exception_error(400, exc, code="waveform_snap_invalid") from exc


@router.get("/api/project/prosody", dependencies=_HOST_GATE, response_model=ProsodyOverlayReport)
def get_project_prosody(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> ProsodyOverlayReport:
    """Cached prosody profile per dialogue track, timeline-mapped, for the DAW overlay (#719)."""
    project_path = resolve_project(path, request)
    return PlayService(ProjectWorkspace.open(project_path)).prosody_overlay()


@router.get(
    "/api/project/topology",
    dependencies=_HOST_GATE,
    response_model=TrackTopologyReport,
)
def get_project_topology(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    start: float | None = Query(None, description="Optional timeline window start in seconds"),
    end: float | None = Query(None, description="Optional timeline window end in seconds"),
) -> TrackTopologyReport:
    """Read-only track topology report over dialogue track pairs (#5839)."""
    project_path = resolve_project(path, request)
    if (start is not None and not math.isfinite(start)) or (
        end is not None and not math.isfinite(end)
    ):
        raise coded_http_error(
            400, "start and end must be finite numbers", code="invalid_arguments"
        )
    ws = ProjectWorkspace.open(project_path)
    try:
        return TrackTopologyService(ws).report(start=start, end=end)
    except (Timeout, GuardRefusal, StaleWorkspaceError, WorkspaceAuthorityError):
        raise
    except FileNotFoundError as exc:
        raise coded_http_error(404, "Audio file is missing.", code="audio_file_missing") from exc
    except (*SPAWN_ERRORS, OSError) as exc:
        raise coded_http_error(400, "Audio could not be decoded.", code="invalid_audio") from exc
    except ValueError as exc:
        code = exc.code if isinstance(exc, CodedError) else "topology_invalid"
        detail = "Audio could not be decoded." if mentions_host_path(str(exc)) else str(exc)
        raise coded_http_error(400, detail, code=code) from exc


@router.get("/api/audio", dependencies=_MEDIA_HOST_GATE)
def get_audio(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    kind: str = Query(
        "premix",
        description=(
            "premix | review | review:<id> | stem | processed | raw | track "
            "(via PlayService; for review, track_id may be the version id)"
        ),
    ),
    track_id: str | None = Query(None),
    source_id: str | None = Query(None),
    review_version_id: str | None = Query(
        None,
        description="Frozen review mix id (alias for kind=review + track_id)",
    ),
    rerender: bool = Query(
        False,
        description="Rebuild premix/stem before serving (same as podcast play --rerender)",
    ),
) -> Response:
    """Stream a WAV for browser transport via PlayService (supports HTTP Range)."""
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    transport_kind = kind
    transport_track = track_id
    if review_version_id:
        transport_kind = f"review:{review_version_id}"
        transport_track = None
    if rerender or transport_kind.strip().lower() in ("raw", "track"):
        restore_freed(ws, wait=False)
    with operation(project_ref(ws.project)) as workspace:
        try:
            transport = resolve_viewer_transport(
                ws,
                kind=transport_kind,
                track_id=transport_track,
                source_id=source_id,
                rerender=rerender,
            )
        except ValueError as exc:
            raise bad_request_error(exc) from exc
        except KeyError as exc:
            raise coded_exception_error(404, exc, code="audio_source_unknown") from exc
        except FileNotFoundError as exc:
            raise coded_exception_error(404, exc, code="audio_file_missing") from exc
        except ProjectMergeConflict as exc:
            # The premix re-render's save collided with a concurrent edit; nothing was saved.
            raise coded_exception_error(409, exc, code="project_merge_conflict") from exc
        response = audio_file_response(transport.path, request=request, workspace=workspace)
    if transport.render_busy:
        # Refresh lost the render-lock race; this is the file already on disk.
        response.headers["X-Sharecut-Render-Busy"] = "1"
    return response


@router.get("/api/history/diff", dependencies=_HOST_GATE, response_model=HistoryDiffResult)
def history_diff(
    request: Request,
    path: str = Query(...),
    from_index: int | None = Query(None, alias="from_index"),
    to_index: int | None = Query(None, alias="to_index"),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        result = HistoryService(ws).diff(from_index=from_index, to_index=to_index)
        return result.model_dump()
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.get(
    "/api/history/preview", dependencies=_HOST_GATE, response_model=HistoryPreviewViewResponse
)
def history_preview(
    request: Request,
    path: str = Query(...),
    entry_id: str | None = Query(None, min_length=1, max_length=64),
    snapshot_id: str | None = Query(None, min_length=1, max_length=64),
) -> dict[str, Any]:
    if (entry_id is None) == (snapshot_id is None):
        raise coded_http_error(
            400, "Pass entry_id or snapshot_id.", code="history_preview_target_required"
        )
    ws = ProjectWorkspace.open(resolve_project(path, request))
    service = HistoryService(ws)
    try:
        preview = service.preview(entry_id=entry_id, snapshot_id=snapshot_id)
        shown = service.preview_project(entry_id=entry_id, snapshot_id=snapshot_id)
    except ValueError as exc:
        raise bad_request_error(exc) from exc
    view = dump_project_projection(ProjectWorkspace(ws.path, shown), projection="full")
    return {**preview.model_dump(), "view": view}

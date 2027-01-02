from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from podcast_mcp.gui.audio import audio_file_response, resolve_viewer_transport
from podcast_mcp.gui.host_file_dialog import HOST_PICK_LOCK, pick_episode_project_path, pick_folder
from podcast_mcp.gui.host_reveal import REVEAL_UNAVAILABLE, reveal_in_file_manager
from podcast_mcp.gui.poll_meta import project_meta
from podcast_mcp.gui.response_schemas_host import (
    DamagedFileResponse,
    FolderPickResponse,
    OtherVersionResponse,
    ProjectCloseResponse,
    ProjectMetaResponse,
    ProjectMoveResponse,
    ProjectPathNameResponse,
    ProjectPickResponse,
    ProjectRevealResponse,
    ProsodyOverlayReport,
    RecentProjectForgetResponse,
    RecentProjectsResponse,
    RestoredFileResponse,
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
    host_pick,
    media_host_gate,
    peer_host,
    require_loopback_peer,
    resolve_project,
)
from podcast_mcp.gui.routes.handoff import finalize_served_project, set_served_project
from podcast_mcp.services.app import (
    ProjectOperationError,
    ProjectOperationHooks,
    ProjectWorkspace,
    create_episode_project,
    damaged_file_restore_point,
    default_workspace_reservation,
    duplicate_episode_project,
    fetch_track_topology,
    hide_recent,
    load_history_diff,
    load_history_preview,
    load_project_archive_bundle,
    move_served_project_folder,
    open_episode_project,
    other_saved_versions,
    prepare_audio_transport_inputs,
    recent_project_cards,
    record_recent,
    require_episode_path,
    resolve_viewer_audio_stream,
    restore_damaged_project_file,
)
from podcast_mcp.services.document import (
    AnalysisService,
    HistoryDiffResult,
    PlayService,
    TrackTopologyReport,
)
from podcast_mcp.services.document_sync import (
    VIEW_PROJECTION_QUERY_DESCRIPTION,
    dump_project_projection,
    parse_view_projection,
)
from podcast_mcp.services.session_sync import is_loopback_host

router = APIRouter()
_HOST_GATE = [Depends(host_gate)]
_MEDIA_HOST_GATE = [Depends(media_host_gate)]


class CreateProjectBody(BaseModel):
    # Blank: the server picks <workspace root>/<name>, numbered when taken (Home's tiles).
    workspace_dir: str = ""
    name: str = "episode"


class OpenProjectBody(BaseModel):
    path: str
    # Where this episode was before its folder moved: its share links come along (Home's Find…).
    replaces: str | None = None


class MoveProjectBody(BaseModel):
    path: str
    dest_parent: str
    # The caller's session client id: its own presence row does not count as another window.
    client_id: str | None = None


def _hooks() -> ProjectOperationHooks:
    return ProjectOperationHooks(
        default_workspace_reservation=default_workspace_reservation,
        record_recent=record_recent,
    )


def _operation_http_error(exc: ProjectOperationError) -> HTTPException:
    if exc.cause is not None:
        return coded_exception_error(exc.status_code, exc.cause, code=exc.code)
    return coded_http_error(exc.status_code, exc.detail, code=exc.code)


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
        return require_episode_path(path_raw)
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc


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
    try:
        created = create_episode_project(
            name=body.name,
            workspace_dir=body.workspace_dir,
            allow_pin=True,
            pin_served=lambda p: pin_served_if_allowed(request, p),
            hooks=_hooks(),
        )
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    return {"project_path": created.project_path, "name": created.name}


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
        return {"project_path": str(_require_episode_path(result.path))}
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
    return host_pick(request, lambda: pick_folder(), lambda result: {"folder": result.path})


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
    try:
        opened = open_episode_project(
            path_raw=body.path,
            replaces=body.replaces,
            pin_served=lambda p: pin_served_if_allowed(request, p),
            hooks=_hooks(),
        )
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    return {"project_path": opened.project_path, "name": opened.name}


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
    path: str = Query(..., description="Path of the entry to take off the list"),
) -> dict[str, bool]:
    """Remove one entry from the recent list; the project itself is never touched."""
    _require_recent_access(request)
    return {"removed": hide_recent(path)}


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


@router.get(
    "/api/project/other-versions",
    dependencies=_HOST_GATE,
    response_model=list[OtherVersionResponse],
)
def list_other_versions(path: str, request: Request) -> list[dict[str, Any]]:
    """The other project files in the episode's folder, such as a synced folder's conflicted copy."""
    return other_saved_versions(_require_episode_path(str(resolve_project(path, request))))


@router.get(
    "/api/project/damaged-file", dependencies=_HOST_GATE, response_model=DamagedFileResponse
)
def damaged_file(path: str, request: Request) -> dict[str, str | None]:
    """Which step of its history a damaged project file can go back to."""
    project_path = _require_episode_path(str(resolve_project(path, request)))
    return {"restorable_at": damaged_file_restore_point(project_path)}


@router.post(
    "/api/project/restore-file", dependencies=_HOST_GATE, response_model=RestoredFileResponse
)
def restore_file(body: OpenProjectBody, request: Request) -> dict[str, Any]:
    """Write a damaged project file again from its history, and keep the damaged one beside it."""
    project_path = _require_episode_path(str(resolve_project(body.path, request)))
    try:
        restored = restore_damaged_project_file(project_path)
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    return asdict(restored)


@router.post("/api/project/move", dependencies=_HOST_GATE, response_model=ProjectMoveResponse)
def move_project_folder(
    body: MoveProjectBody,
    request: Request,
) -> dict[str, str]:
    """Move the served episode's folder into ``dest_parent`` (Settings' "Saved in" > Move)."""
    require_loopback_peer(request)
    path = _require_episode_path(str(resolve_project(body.path, request)))
    app = request.app
    try:
        moved = move_served_project_folder(
            path=path,
            dest_parent=body.dest_parent,
            client_id=body.client_id,
            jobs=getattr(app.state, "jobs", None),
            setup_runs=getattr(app.state, "setup_runs", None),
            get_served=lambda: getattr(app.state, "served_project", None),
            set_served=lambda target: set_served_project(app, target),
            finalize_served=lambda: finalize_served_project(app),
        )
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    return {"project_path": moved.project_path, "previous_path": moved.previous_path}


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
    try:
        duplicated = duplicate_episode_project(body.path)
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    return {"project_path": duplicated.project_path, "name": duplicated.name}


@router.get("/api/health", response_model=HealthResponse)
def health(request: Request) -> dict[str, bool]:
    from podcast_mcp.services.app import BOOT_TOKEN_HEADER, boot_token_accepted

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
    phase: str | None = Query(None, description=VIEW_PROJECTION_QUERY_DESCRIPTION),
) -> Mapping[str, Any]:
    project_path = resolve_project(path, request)
    pin_served_if_allowed(request, project_path)
    try:
        projection = parse_view_projection(phase)
    except ValueError as exc:
        raise bad_request_error(exc) from exc
    return dump_project_projection(ProjectWorkspace.open(project_path), projection=projection)


@router.get(
    "/api/project/file",
    dependencies=_HOST_GATE,
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}}},
)
def get_project_file(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> Response:
    project_path = resolve_project(path, request)
    try:
        bundle = load_project_archive_bundle(project_path, not_found_code=PROJECT_NOT_FOUND_CODE)
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    return Response(
        bundle.data,
        media_type="application/zip",
        headers={
            **NO_STORE,
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": attachment_disposition(bundle.download_name),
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
    return project_meta(resolve_project(path, request))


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
    ws = ProjectWorkspace.open(resolve_project(path, request))
    try:
        return AnalysisService(ws).waveform_snap_window(
            track_id=track_id, start=start, end=end, timeline=timeline, focus=focus
        )
    except (KeyError, ValueError) as exc:
        raise coded_exception_error(400, exc, code="waveform_snap_invalid") from exc


@router.get("/api/project/prosody", dependencies=_HOST_GATE, response_model=ProsodyOverlayReport)
def get_project_prosody(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> ProsodyOverlayReport:
    """Cached prosody profile per dialogue track, timeline-mapped, for the DAW overlay (#719)."""
    return PlayService(ProjectWorkspace.open(resolve_project(path, request))).prosody_overlay()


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
    try:
        return fetch_track_topology(project_path, start=start, end=end)
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc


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
    ws = ProjectWorkspace.open(resolve_project(path, request))
    target = prepare_audio_transport_inputs(
        ws, kind=kind, track_id=track_id, review_version_id=review_version_id, rerender=rerender
    )
    try:
        streamed = resolve_viewer_audio_stream(
            ws,
            target,
            source_id=source_id,
            rerender=rerender,
            resolve_transport=resolve_viewer_transport,
            build_response=lambda audio_path, workspace: audio_file_response(
                audio_path, request=request, workspace=workspace
            ),
        )
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    if streamed.render_busy:
        # Refresh lost the render-lock race; this is the file already on disk.
        streamed.response.headers["X-Sharecut-Render-Busy"] = "1"
    return streamed.response


@router.get("/api/history/diff", dependencies=_HOST_GATE, response_model=HistoryDiffResult)
def history_diff(
    request: Request,
    path: str = Query(...),
    from_index: int | None = Query(None, alias="from_index"),
    to_index: int | None = Query(None, alias="to_index"),
) -> dict[str, Any]:
    try:
        result = load_history_diff(
            resolve_project(path, request), from_index=from_index, to_index=to_index
        )
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    return result.model_dump()


@router.get(
    "/api/history/preview", dependencies=_HOST_GATE, response_model=HistoryPreviewViewResponse
)
def history_preview(
    request: Request,
    path: str = Query(...),
    entry_id: str | None = Query(None, min_length=1, max_length=64),
    snapshot_id: str | None = Query(None, min_length=1, max_length=64),
) -> dict[str, Any]:
    try:
        payload = load_history_preview(
            resolve_project(path, request), entry_id=entry_id, snapshot_id=snapshot_id
        )
    except ProjectOperationError as exc:
        raise _operation_http_error(exc) from exc
    view = dump_project_projection(payload.shown_workspace, projection="full")
    return {**payload.preview.model_dump(), "view": view}

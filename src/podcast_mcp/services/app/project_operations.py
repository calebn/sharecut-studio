"""Application-layer project lifecycle, relocation, archive, and inspector orchestration."""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Generic, TypeVar

from filelock import Timeout

from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.project.archive import project_archive
from podcast_mcp.project.damaged_file import RestoredFile, restorable_step, restore_damaged_file
from podcast_mcp.project.io import ensure_utf8_path, require_episode_project_file
from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.project.object_sweep import other_project_files
from podcast_mcp.services.app.move_project import (
    MovePartial,
    MoveRefused,
    move_episode_folder,
    rebase_media,
)
from podcast_mcp.services.app.recent_projects import (
    default_workspace_reservation,
    duplicate_project,
    record_recent,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace, resolve_workspace_dir
from podcast_mcp.services.collaboration import follow_moved_episode
from podcast_mcp.services.document import (
    HistoryDiffResult,
    HistoryPreviewResult,
    HistoryService,
    TrackTopologyReport,
    TrackTopologyService,
)
from podcast_mcp.services.media import restore_freed, storage_in_ledger
from podcast_mcp.services.pipeline import config_store
from podcast_mcp.util.coded_error import CodedError, CodedValueError, GuardRefusal
from podcast_mcp.util.process import SPAWN_ERRORS
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.workspace_admission import (
    StaleWorkspaceError,
    WorkspaceAuthorityError,
    WorkspaceRef,
    operation,
    project_ref,
)
from podcast_mcp.util.write_failure import ProjectWriteFailedError

log = logging.getLogger(__name__)
_T = TypeVar("_T")

_MOVE_STATUS = {"move_dest_invalid": 400, "move_failed": 500}


class ProjectOperationError(Exception):
    """Typed service refusal mapped by HTTP routes to status code, error code, and detail."""

    def __init__(
        self,
        status_code: int,
        detail: Any,
        *,
        code: str,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail
        self.code = code
        self.cause = cause


@dataclass(frozen=True)
class ProjectOperationHooks:
    """Injectable boundaries for project workspace creation and recent-list recording."""

    default_workspace_reservation: Callable[[str], tuple[Path, WorkspaceRef | None]] = (
        default_workspace_reservation
    )
    record_recent: Callable[[Path], Any] = record_recent


@dataclass(frozen=True)
class CreatedProjectResult:
    """Result of creating, opening, or duplicating an episode project."""

    project_path: str
    name: str


@dataclass(frozen=True)
class MovedProjectResult:
    """Result of relocating a served or unpinned episode folder."""

    project_path: str
    previous_path: str


@dataclass(frozen=True)
class ProjectArchiveBundle:
    """Compressed project snapshot bytes paired with its download filename."""

    data: bytes
    download_name: str


@dataclass(frozen=True)
class AudioTransportTarget:
    """Normalized viewer transport target for ``/api/audio``."""

    kind: str
    track_id: str | None


@dataclass(frozen=True)
class AudioStreamResult(Generic[_T]):
    """Constructed audio response paired with the render-lock busy flag."""

    response: _T
    render_busy: bool


@dataclass(frozen=True)
class HistoryPreviewPayload:
    """Resolved history preview metadata paired with a workspace at the target revision."""

    preview: HistoryPreviewResult
    shown_workspace: ProjectWorkspace


def require_episode_path(path_raw: str) -> Path:
    """Validate and resolve a project path pointing to an existing ``episode.sharecut``."""
    try:
        return require_episode_project_file(path_raw, require_utf8=True)
    except ValueError as exc:
        raise ProjectOperationError(400, str(exc), code="project_path_invalid", cause=exc) from exc
    except FileNotFoundError as exc:
        raise ProjectOperationError(404, str(exc), code="project_file_missing", cause=exc) from exc


def open_validated_project(path_raw: str) -> ProjectWorkspace:
    """Resolve workspace/file path, require ``episode.sharecut``, and open the workspace."""
    path = require_episode_path(path_raw)
    try:
        return ProjectWorkspace.open(path)
    except Exception as exc:
        raise ProjectOperationError(400, str(exc), code="project_open_failed", cause=exc) from exc


def create_episode_project(
    *,
    name: str,
    workspace_dir: str,
    allow_pin: bool,
    pin_served: Callable[[Path], None] | None = None,
    hooks: ProjectOperationHooks = ProjectOperationHooks(),
) -> CreatedProjectResult:
    """Create a new episode workspace, optionally pinning it as the active served project."""
    clean_name = name.strip() or "episode"
    requested = workspace_dir.strip()
    target: Path | None = None
    try:
        if requested:
            ensure_utf8_path(clean_name)
            target = resolve_workspace_dir(requested)
    except ValueError as exc:
        raise ProjectOperationError(400, str(exc), code="project_path_invalid", cause=exc) from exc

    try:
        reservation = None
        if target is None:
            target, reservation = hooks.default_workspace_reservation(clean_name)
        ws = ProjectWorkspace.create_new(target, name=clean_name, reservation=reservation)
    except Exception as exc:
        raise ProjectOperationError(400, str(exc), code="project_create_failed", cause=exc) from exc
    if allow_pin and pin_served is not None:
        pin_served(ws.path)
    hooks.record_recent(ws.path)
    return CreatedProjectResult(project_path=str(ws.path), name=ws.project.name)


def _take_settings_along(old: Path, new: Path, *, same_episode: bool) -> None:
    """Keep what was set in Prepare for an episode that was moved by hand and then found.

    Its links show that it is the same episode. One without links counts when its folder still
    has its name. What was changed at its new place already stays.
    """
    store = config_store()
    at_new = store.peek(new)
    if old.exists() or not (same_episode or old.parent.name == new.parent.name):
        return
    if at_new is None or not at_new.edited:
        store.moved(old, new)


def open_episode_project(
    *,
    path_raw: str,
    replaces: str | None = None,
    pin_served: Callable[[Path], None] | None = None,
    hooks: ProjectOperationHooks = ProjectOperationHooks(),
) -> CreatedProjectResult:
    """Validate an existing episode project, pin it when allowed, and record recent.

    ``replaces`` is the project file of the same episode before its folder was moved by hand.
    A damaged project file opens too when its history can bring it back: Studio then says so in
    place of the episode, and offers it.
    """
    try:
        ws = open_validated_project(path_raw)
    except ProjectOperationError as exc:
        damaged = require_episode_path(path_raw)
        if (
            replaces
            or not isinstance(exc.cause, ProjectUnreadableError)
            or restorable_step(damaged) is None
        ):
            raise
        if pin_served is not None:
            pin_served(damaged)
        hooks.record_recent(damaged)
        return CreatedProjectResult(project_path=str(damaged), name=damaged.parent.name)
    if replaces:
        shared = follow_moved_episode(Path(replaces), ws.path)
        if shared:
            rebase_media(Path(replaces).parent, ws.path.parent)
        _take_settings_along(Path(replaces), ws.path, same_episode=shared)
    if pin_served is not None:
        pin_served(ws.path)
    hooks.record_recent(ws.path)
    return CreatedProjectResult(project_path=str(ws.path), name=ws.project.name)


def duplicate_episode_project(path_raw: str) -> CreatedProjectResult:
    """Copy an episode into a new folder and record it while leaving the source untouched."""
    source = require_episode_path(path_raw)
    try:
        copied, name = duplicate_project(source)
    except Exception as exc:
        raise ProjectOperationError(
            400, str(exc), code="project_duplicate_failed", cause=exc
        ) from exc
    return CreatedProjectResult(project_path=str(copied), name=name)


def follow_setup_runs(setup_runs: Any, old: Path, new: Path, source: WorkspaceRef | None) -> None:
    """Take the episode's settings for Prepare, and its queued first run (#4088), to its new place.

    The move itself already stands.
    """
    config_store().moved(old, new)
    if setup_runs is None:
        return
    try:
        setup_runs.moved(old, new, source=source)
    except Exception:
        log.warning("Could not move the queued setup run of %s", old, exc_info=True)


def move_served_project_folder(
    *,
    path: Path,
    dest_parent: str,
    client_id: str | None,
    jobs: Any,
    setup_runs: Any,
    get_served: Callable[[], Path | None],
    set_served: Callable[[Path], None],
    finalize_served: Callable[[], None],
) -> MovedProjectResult:
    """Move an episode folder into ``dest_parent`` while fencing served state and auto-copy."""
    pinned = get_served() is not None

    def _verify_served(expected: Path) -> None:
        if not pinned:
            return
        current = get_served()
        if current is None or Path(current).resolve() != expected:
            raise MoveRefused(
                "This episode is no longer the open project.",
                code="project_path_not_allowed",
            )

    try:
        with jobs.auto_copy.yielding(path) if jobs is not None else nullcontext():
            moved = move_episode_folder(
                path,
                dest_parent,
                jobs=jobs,
                caller_client_id=client_id,
                serve=(lambda target: set_served(target)) if pinned else (lambda _t: None),
                on_moved=lambda old, new, source: follow_setup_runs(setup_runs, old, new, source),
                verify_served=_verify_served if pinned else None,
                finalize_served=(lambda _t: finalize_served()) if pinned else None,
            )
    except MovePartial as exc:
        detail = {"detail": str(exc), "project_path": str(exc.project_path)}
        raise ProjectOperationError(409, detail, code=exc.code) from exc
    except MoveRefused as exc:
        raise ProjectOperationError(
            _MOVE_STATUS.get(exc.code, 409), str(exc), code=exc.code
        ) from exc
    return MovedProjectResult(
        project_path=str(moved.project_path),
        previous_path=str(moved.previous_path),
    )


def project_file_download_name(project_path: Path, saved_at: float) -> str:
    """Format a safe ``<folder>-<YYYY-MM-DD-HHMM>.zip`` archive filename."""
    folder = sanitize_export_stem(project_path.parent.name, replacement="-")
    stamp = datetime.fromtimestamp(saved_at).strftime("%Y-%m-%d-%H%M")
    return f"{folder}-{stamp}.zip"


def load_project_archive_bundle(project_path: Path, *, not_found_code: str) -> ProjectArchiveBundle:
    """Build a downloadable zip archive for ``episode.sharecut`` with safe error codes."""
    if project_path.name != EPISODE_PROJECT_FILENAME:
        raise ProjectOperationError(
            400,
            f"not an {EPISODE_PROJECT_FILENAME} file",
            code="project_path_invalid",
        )
    try:
        data, saved_at = project_archive(project_path)
    except FileNotFoundError as exc:
        raise ProjectOperationError(
            404,
            f"Project not found: {project_path}",
            code=not_found_code,
        ) from exc
    except OSError as exc:
        raise ProjectOperationError(
            500,
            f"The project file could not be read: {exc.strerror or 'unreadable'}",
            code="project_file_unreadable",
        ) from exc
    return ProjectArchiveBundle(
        data=data,
        download_name=project_file_download_name(project_path, saved_at),
    )


def prepare_audio_transport_inputs(
    ws: ProjectWorkspace,
    *,
    kind: str,
    track_id: str | None,
    review_version_id: str | None,
    rerender: bool,
) -> AudioTransportTarget:
    """Normalize review-version transport kind and trigger non-blocking source restore if needed."""
    transport_kind = kind
    transport_track = track_id
    if review_version_id:
        transport_kind = f"review:{review_version_id}"
        transport_track = None
    if rerender or transport_kind.strip().lower() in ("raw", "track"):
        restore_freed(ws, wait=False)
    return AudioTransportTarget(kind=transport_kind, track_id=transport_track)


def resolve_viewer_audio_stream(
    ws: ProjectWorkspace,
    target: AudioTransportTarget,
    *,
    source_id: str | None,
    rerender: bool,
    resolve_transport: Callable[..., Any],
    build_response: Callable[[Path, WorkspaceRef], _T],
) -> AudioStreamResult[_T]:
    """Resolve and build an audio stream inside a workspace admission operation."""
    with operation(project_ref(ws.project)) as workspace:
        try:
            transport = resolve_transport(
                ws,
                kind=target.kind,
                track_id=target.track_id,
                source_id=source_id,
                rerender=rerender,
            )
        except ValueError as exc:
            raise ProjectOperationError(400, str(exc), code="invalid_request", cause=exc) from exc
        except KeyError as exc:
            raise ProjectOperationError(
                404, str(exc), code="audio_source_unknown", cause=exc
            ) from exc
        except FileNotFoundError as exc:
            raise ProjectOperationError(
                404, str(exc), code="audio_file_missing", cause=exc
            ) from exc
        except ProjectMergeConflict as exc:
            # The premix re-render's save collided with a concurrent edit; nothing was saved.
            raise ProjectOperationError(
                409, str(exc), code="project_merge_conflict", cause=exc
            ) from exc
        response = build_response(transport.path, workspace)
    return AudioStreamResult(response=response, render_busy=bool(transport.render_busy))


def fetch_track_topology(
    project_path: Path,
    *,
    start: float | None,
    end: float | None,
) -> TrackTopologyReport:
    """Validate optional window bounds and compute read-only track topology (#5839)."""
    if (start is not None and not math.isfinite(start)) or (
        end is not None and not math.isfinite(end)
    ):
        raise ProjectOperationError(
            400,
            "start and end must be finite numbers",
            code="invalid_arguments",
        )
    ws = ProjectWorkspace.open(project_path)
    try:
        return TrackTopologyService(ws).report(start=start, end=end)
    except (Timeout, GuardRefusal, StaleWorkspaceError, WorkspaceAuthorityError):
        raise
    except FileNotFoundError as exc:
        raise ProjectOperationError(
            404, "Audio file is missing.", code="audio_file_missing"
        ) from exc
    except (*SPAWN_ERRORS, OSError) as exc:
        raise ProjectOperationError(
            400, "Audio could not be decoded.", code="invalid_audio"
        ) from exc
    except ValueError as exc:
        code = exc.code if isinstance(exc, CodedError) else "topology_invalid"
        detail = "Audio could not be decoded." if mentions_host_path(str(exc)) else str(exc)
        raise ProjectOperationError(400, detail, code=code) from exc


def load_history_diff(
    project_path: Path,
    *,
    from_index: int | None,
    to_index: int | None,
) -> HistoryDiffResult:
    """Compute a structural diff between two history positions."""
    ws = ProjectWorkspace.open(project_path)
    try:
        return HistoryService(ws).diff(from_index=from_index, to_index=to_index)
    except ValueError as exc:
        raise ProjectOperationError(400, str(exc), code="invalid_request", cause=exc) from exc


def other_saved_versions(project_path: Path) -> list[dict[str, str]]:
    """The other project files in the episode's folder, newest first, with when each was saved.

    Sync apps make one when two computers saved at once. Studio never opens it by itself.
    """
    rows = []
    for path in other_project_files(project_path):
        name = os.fsencode(path.name).decode("utf-8", "replace")
        if name.startswith("."):
            name = name[1:].removesuffix(".icloud")
        try:
            saved = datetime.fromtimestamp(path.lstat().st_mtime, UTC)
        except OSError:
            continue  # taken away since the folder was read
        rows.append({"name": name, "saved_at": saved.isoformat(timespec="seconds")})
    return sorted(rows, key=lambda row: row["saved_at"], reverse=True)


def damaged_file_restore_point(project_path: Path) -> str | None:
    """When the step was made that the damaged project file can go back to (``None``: no step)."""
    step = restorable_step(project_path)
    return None if step is None else step.created_at


def restore_damaged_project_file(project_path: Path) -> RestoredFile:
    """Write the damaged project file again from its history; the damaged one stays beside it."""
    try:
        return restore_damaged_file(project_path, storage_in_ledger)
    except CodedValueError as exc:
        raise ProjectOperationError(409, str(exc), code=exc.code, cause=exc) from exc
    except ProjectWriteFailedError as exc:
        raise ProjectOperationError(exc.status, str(exc), code=exc.code, cause=exc) from exc


def load_history_preview(
    project_path: Path,
    *,
    entry_id: str | None,
    snapshot_id: str | None,
) -> HistoryPreviewPayload:
    """Validate target and build a non-mutating workspace view at the requested history entry."""
    if (entry_id is None) == (snapshot_id is None):
        raise ProjectOperationError(
            400,
            "Pass entry_id or snapshot_id.",
            code="history_preview_target_required",
        )
    ws = ProjectWorkspace.open(project_path)
    service = HistoryService(ws)
    try:
        preview = service.preview(entry_id=entry_id, snapshot_id=snapshot_id)
        shown = service.preview_project(entry_id=entry_id, snapshot_id=snapshot_id)
    except ValueError as exc:
        raise ProjectOperationError(400, str(exc), code="invalid_request", cause=exc) from exc
    return HistoryPreviewPayload(preview=preview, shown_workspace=ProjectWorkspace(ws.path, shown))

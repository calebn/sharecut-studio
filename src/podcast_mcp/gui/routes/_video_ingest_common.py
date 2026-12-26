"""What the video camera routes share: the gate, the open project, errors and typed paths."""

from __future__ import annotations

import re
import stat
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TypeVar

from fastapi import HTTPException, Request

from podcast_mcp.gui.response_schemas_media import ExportJobStartedResponse
from podcast_mcp.gui.routes.deps import coded_exception_error, coded_http_error, resolve_project
from podcast_mcp.services.jobs import Job, JobSlotBusyError
from podcast_mcp.services.media import VideoImportOptions
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_paths import resolve_within
from podcast_mcp.util.write_failure import ProjectWriteFailedError

_T = TypeVar("_T")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_CONFLICT_CODES = frozenset({"no_video", "relink_ambiguous", "insufficient_disk_space"})
_NOT_FOUND_CODES = frozenset({"relink_missing"})


def require_video_enabled() -> None:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")


def base_options(request: Request) -> VideoImportOptions:
    """What tests put in the place of ffprobe and the disk, or nothing."""
    opts = getattr(request.app.state, "video_ingest_options", None)
    return opts if isinstance(opts, VideoImportOptions) else VideoImportOptions()


def video_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = "Request failed" if mentions_host_path(raw) else raw
    status = 404 if exc.code in _NOT_FOUND_CODES else 409 if exc.code in _CONFLICT_CODES else 400
    return coded_http_error(status, detail, code=exc.code)


def answered(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except ProjectWriteFailedError as exc:
        raise coded_exception_error(exc.status, exc, code=exc.code) from exc
    except CodedValueError as exc:
        raise video_error(exc) from exc


def job_started(start: Callable[[], Job]) -> ExportJobStartedResponse:
    try:
        job = answered(start)
    except JobSlotBusyError as exc:
        raise coded_exception_error(409, exc, code="export_job_conflict") from exc
    return ExportJobStartedResponse.model_validate({"job_id": job.id, "job": job.snapshot()})


def active_project_path(request: Request, path: str | None) -> Path | None:
    if path is not None:
        return resolve_project(path, request)
    served = getattr(request.app.state, "served_project", None)
    return resolve_project(str(served), request) if served is not None else None


def require_project(request: Request, path: str | None) -> Path:
    project_path = active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    return project_path


def resolve_input_path(raw: str, workspace: Path, *, field_name: str) -> Path:
    if not raw.strip():
        raise CodedValueError(
            f"{field_name} entries must be non-empty paths.", code="invalid_arguments"
        )
    if _CONTROL_RE.search(raw):
        raise CodedValueError(
            f"{field_name} entries must not contain control characters.",
            code="invalid_arguments",
        )
    raw_path = Path(raw)
    try:
        expanded = raw_path.expanduser()
    except RuntimeError as exc:  # ~name, for an account this computer doesn't have
        raise CodedValueError(
            f"{field_name} entries must not start with an unknown account.",
            code="invalid_arguments",
        ) from exc
    posix_parts = PurePosixPath(raw.replace("\\", "/")).parts
    if ".." in raw_path.parts or ".." in expanded.parts or ".." in posix_parts:
        raise CodedValueError(
            f"{field_name} entries must not contain '..' segments.", code="invalid_arguments"
        )
    if not expanded.is_absolute():
        try:
            # Not is_symlink: from Python 3.14 on it says no to a path it can't read.
            linked = stat.S_ISLNK((workspace / expanded).lstat().st_mode)
        except (FileNotFoundError, NotADirectoryError):
            linked = False
        except OSError as exc:  # such as a name longer than a disk allows
            raise CodedValueError(
                f"{field_name} entries must be paths that can be read.", code="invalid_arguments"
            ) from exc
        if linked:
            raise CodedValueError(
                f"{field_name} entries must not be symbolic links.", code="invalid_arguments"
            )
        try:
            return resolve_within(workspace, raw)
        except ValueError as exc:
            raise CodedValueError(
                f"{field_name} entries must stay inside the project workspace.",
                code="invalid_arguments",
            ) from exc
    return expanded


def resolve_input_paths(raw_paths: list[str], workspace: Path, *, field_name: str) -> list[Path]:
    return [resolve_input_path(item, workspace, field_name=field_name) for item in raw_paths]

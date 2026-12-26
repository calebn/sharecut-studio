"""Listing and downloading a project's exported files, shared by the host and Editor routes."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import Any

import anyio
from fastapi import Request
from starlette.responses import Response, StreamingResponse

from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.gui.audio import pinned_audio_response
from podcast_mcp.gui.host_file_dialog import HOST_PICK_LOCK, pick_save_path
from podcast_mcp.gui.host_reveal import REVEAL_UNAVAILABLE, reveal_in_file_manager
from podcast_mcp.gui.routes import export_ticket
from podcast_mcp.gui.routes.deps import (
    attachment_disposition,
    coded_http_error,
    require_loopback_peer,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.services.document import (
    CLIPS_DIRNAME,
    ArchivePlan,
    ExportCopyInExportDirError,
    ExportFilesService,
    ListedFiles,
    ServedFile,
    plan_archive,
)
from podcast_mcp.util.coded_error import CodedFileNotFoundError, guest_message_for_code
from podcast_mcp.util.workspace_admission import operation, project_ref, retain_operation
from podcast_mcp.util.zip_stream import stored_zip_chunks

EXPORT_RUNNING = guest_message_for_code("export_running")
EXPORT_FILE_GONE = guest_message_for_code("export_file_gone")
EXPORT_OUT_OF_DATE = guest_message_for_code("export_out_of_date")

_DOWNLOAD_HEADERS = {"X-Content-Type-Options": "nosniff"}


def _open_listed(ws: ProjectWorkspace, file_id: str, *, host_files: bool) -> ServedFile:
    try:
        return ExportFilesService(ws, host_files=host_files).open(file_id)
    except CodedFileNotFoundError as exc:
        if exc.code != "export_file_gone":
            raise
        raise coded_http_error(404, EXPORT_FILE_GONE, code="export_file_gone") from exc


def _require_shared_audio(
    ws: ProjectWorkspace, guest_row: Mapping[str, Any], found: ServedFile
) -> None:
    listed = [entry for entry in ExportFilesService(ws).listed() if entry[1].id == found.id]
    if not ShareService(ws).shared_export_files(guest_row, listed):
        raise coded_http_error(409, EXPORT_OUT_OF_DATE, code="export_out_of_date")


def _archivable(
    ws: ProjectWorkspace, guest_row: Mapping[str, Any] | None, listed: ListedFiles
) -> ListedFiles:
    return listed if guest_row is None else ShareService(ws).shared_export_files(guest_row, listed)


def _plan(ws: ProjectWorkspace, listed: ListedFiles) -> ArchivePlan | None:
    return plan_archive(listed, stem=sanitize_export_stem(ws.project.name))


def export_folder_label(ws: ProjectWorkspace) -> str | None:
    """The export folder as people know it: its parent folder's name, then its own, joined with ``/``.

    Never a full path; ``None`` when the parent has no name (a workspace at the filesystem root).
    """
    folder = ws.project.export_dir()
    if not folder.parent.name:
        return None
    return PurePath(folder.parent.name, folder.name).as_posix()


def list_exported_files(
    ws: ProjectWorkspace,
    *,
    ticketed: bool = False,
    host_files: bool = False,
    guest_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """``{files: [...], archive: {name, count, bytes, ticket?} | None, last_exported_at}``; names only, never a host path.

    With *ticketed* each entry also carries a ``ticket`` that downloads that file as listed,
    and the archive one for the whole archive. *host_files* includes range exports and editable
    DAW packages. ``last_exported_at`` is the ISO-8601 UTC timestamp of the newest canonical
    episode audio file, or ``None`` when no canonical episode audio file exists.
    """
    listed = ExportFilesService(ws, host_files=host_files).listed()
    servable = _archivable(ws, guest_row, listed)
    shared_ids = {entry.id for entry, _ in servable}
    files = []
    for entry, served in listed:
        row = asdict(entry)
        if guest_row is not None:
            row["downloadable"] = entry.id in shared_ids
        if ticketed:
            row["ticket"] = export_ticket.mint(ws.path, entry.id, served.version)
        files.append(row)
    plan = _plan(ws, servable)
    archive = None
    if plan is not None:
        archive = {"name": plan.name, "count": len(plan.members), "bytes": plan.bytes}
        if ticketed:
            archive["ticket"] = export_ticket.mint(
                ws.path, export_ticket.ARCHIVE_SUBJECT, plan.digest
            )
    audio_mtimes = [
        served.mtime_ns
        for entry, served in listed
        if entry.kind == "audio" and not entry.id.startswith(f"{CLIPS_DIRNAME}/")
    ]
    last_exported_at = (
        datetime.fromtimestamp(max(audio_mtimes) / 1_000_000_000, UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
        if audio_mtimes
        else None
    )
    return {"files": files, "archive": archive, "last_exported_at": last_exported_at}


def download_exported_file(
    request: Request,
    ws: ProjectWorkspace,
    file_id: str,
    *,
    ticket_version: str | None = None,
    host_files: bool = False,
    acquire_slot: Callable[[], Callable[[], None] | None] | None = None,
    guest_row: Mapping[str, Any] | None = None,
) -> Response:
    """Stream the listed file *file_id* as an attachment, with Range and ETag.

    The id is looked up in the listing and never joined to a path. It is refused with 409
    while an export of this project is writing, and with 404 when it is not listed. A *ticket_version*
    must match the file as it is now. For an audio file *acquire_slot* takes the caller's stream slot (it
    raises when none is free; a HEAD takes none) and the slot is released when the download ends.
    """
    with operation(project_ref(ws.project)) as workspace:
        if request.app.state.jobs.export_running(ws):
            raise coded_http_error(409, EXPORT_RUNNING, code="export_running")
        found = _open_listed(ws, file_id, host_files=host_files)
        if guest_row is not None:
            _require_shared_audio(ws, guest_row, found)
        if ticket_version is not None:
            export_ticket.require_unchanged(ticket_version, found.version)
        slot = (
            acquire_slot()
            if acquire_slot is not None and found.kind == "audio" and request.method != "HEAD"
            else None
        )
        try:
            return pinned_audio_response(
                found.path,
                request=request,
                media_type=found.media_type,
                filename=found.path.name,
                content_disposition_type="attachment",
                headers=_DOWNLOAD_HEADERS,
                on_release=slot,
                workspace=workspace,
            )
        except FileNotFoundError as exc:
            raise coded_http_error(404, EXPORT_FILE_GONE, code="export_file_gone") from exc


def reveal_exported_file(request: Request, ws: ProjectWorkspace, file_id: str) -> dict[str, bool]:
    """Show the listed file *file_id* in this computer's file manager; loopback peers only."""
    require_loopback_peer(request)
    found = _open_listed(ws, file_id, host_files=True)
    if not reveal_in_file_manager(found.path):
        raise coded_http_error(409, REVEAL_UNAVAILABLE, code="reveal_unavailable")
    return {"revealed": True}


def save_exported_file_copy(
    request: Request, ws: ProjectWorkspace, file_id: str
) -> dict[str, bool]:
    require_loopback_peer(request)
    if request.app.state.jobs.export_running(ws):
        raise coded_http_error(409, EXPORT_RUNNING, code="export_running")
    original = _open_listed(ws, file_id, host_files=True)
    if not HOST_PICK_LOCK.acquire(blocking=False):
        raise coded_http_error(409, "A file dialog is already open", code="file_dialog_open")
    try:
        picked = pick_save_path(original.path.name)
    finally:
        HOST_PICK_LOCK.release()
    if picked.unavailable:
        raise coded_http_error(
            409, "This computer couldn't open a save dialog.", code="export_copy_no_picker"
        )
    if picked.cancelled or not picked.path:
        return {"saved": False}
    with operation(project_ref(ws.project)):
        if request.app.state.jobs.export_running(ws):
            raise coded_http_error(409, EXPORT_RUNNING, code="export_running")
        found = _open_listed(ws, file_id, host_files=True)
        if original.version != found.version or original.path != found.path:
            raise coded_http_error(
                409, "The export changed. Refresh and try again.", code="export_copy_changed"
            )
        try:
            ExportFilesService(ws, host_files=True).save_copy(found, Path(picked.path))
        except CodedFileNotFoundError as exc:
            raise coded_http_error(
                409, "The export changed. Refresh and try again.", code=exc.code
            ) from exc
        except ExportCopyInExportDirError as exc:
            raise coded_http_error(
                409,
                "Choose a folder outside this episode's export folder.",
                code=exc.code,
            ) from exc
        except (OSError, ValueError) as exc:
            raise coded_http_error(
                409,
                "Studio could not save that copy. Choose another location and try again.",
                code="export_copy_failed",
            ) from exc
    return {"saved": True}


class _ArchiveResponse(StreamingResponse):
    """Streams the chunks, then closes them and runs *release* once, however the response ends.

    Starlette skips ``background`` when the client disconnects and never closes a sync
    iterator, so both happen here.
    """

    def __init__(
        self,
        chunks: Generator[bytes],
        *,
        headers: Mapping[str, str],
        release: Callable[[], None] | None,
    ) -> None:
        super().__init__(chunks, headers=headers)
        self._chunks = chunks
        self._release = release

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self._finish)

    def _finish(self) -> None:
        try:
            self._chunks.close()
        finally:
            if self._release is not None:
                self._release()


def download_export_archive(
    request: Request,
    ws: ProjectWorkspace,
    *,
    ticket_version: str | None = None,
    acquire_slot: Callable[[], Callable[[], None] | None] | None = None,
    guest_row: Mapping[str, Any] | None = None,
) -> Response:
    """Stream every current file of the listing as one stored zip, with its exact length.

    Refused with 409 while an export of this project is writing and with 404 when nothing
    current can be packed. A *ticket_version* must equal the plan's digest. *acquire_slot*
    takes the caller's stream slot (it raises when none is free) and the slot is released
    when the download ends. A member that changes mid-stream ends the connection short of
    its ``Content-Length``.
    """
    with operation(project_ref(ws.project)) as workspace:
        if request.app.state.jobs.export_running(ws):
            raise coded_http_error(409, EXPORT_RUNNING, code="export_running")
        plan = _plan(ws, _archivable(ws, guest_row, ExportFilesService(ws).listed()))
        if plan is None:
            raise coded_http_error(404, EXPORT_FILE_GONE, code="export_file_gone")
        if ticket_version is not None:
            export_ticket.require_unchanged(ticket_version, plan.digest)
        headers = {
            **_DOWNLOAD_HEADERS,
            "Content-Type": "application/zip",
            "Content-Length": str(plan.bytes),
            "Content-Disposition": attachment_disposition(plan.name),
            "Cache-Control": "no-store",
        }
        if request.method == "HEAD":
            return Response(headers=headers)
        release_workspace = retain_operation(workspace)
        try:
            slot = acquire_slot() if acquire_slot is not None else None
        except BaseException:
            release_workspace()
            raise

        def release() -> None:
            try:
                release_workspace()
            finally:
                if slot is not None:
                    slot()

        try:
            return _ArchiveResponse(
                stored_zip_chunks(plan.members), headers=headers, release=release
            )
        except BaseException:
            release()
            raise

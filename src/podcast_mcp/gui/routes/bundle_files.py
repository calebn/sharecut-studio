"""What the segment and kit file routes share: the streamed upload and the file download."""

from __future__ import annotations

import errno
import functools
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any, TypeVar

import anyio
from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from podcast_mcp.gui.routes.deps import NO_STORE
from podcast_mcp.services.document import (
    ImportStaging,
    Upload,
    bundle_too_large,
    os_write_code,
)
from podcast_mcp.util.coded_error import CodedValueError

_WRITE_BLOCK = 1 << 20

# The MIME types `ios/project.yml` declares for the two file kinds, so a shared or
# downloaded file names its own kind and the iPhone app is offered for it.
SEGMENT_FILE_TYPE = "application/vnd.sharecut.segment+zip"
KIT_FILE_TYPE = "application/vnd.sharecut.kit+zip"
BUNDLE_FILE_TYPES = (SEGMENT_FILE_TYPE, KIT_FILE_TYPE)

T = TypeVar("T")


def too_large(staging: ImportStaging, max_bytes: int) -> CodedValueError:
    return bundle_too_large(staging.kind, max_bytes)


def declared_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    return int(raw) if raw is not None and raw.isascii() and raw.isdigit() else None


async def receive(
    request: Request, staging: ImportStaging, upload: Upload, *, max_bytes: int
) -> None:
    """Stream the request body into the partial file, never holding more than a block."""
    received = 0
    block = bytearray()
    with staging.open_partial(upload) as target:
        async for chunk in request.stream():
            received += len(chunk)
            if received > max_bytes:
                raise too_large(staging, max_bytes)
            block += chunk
            if len(block) >= _WRITE_BLOCK:
                await run_in_threadpool(staging.ensure_room, received)
                await anyio.to_thread.run_sync(target.write, bytes(block))
                block.clear()
        await run_in_threadpool(staging.ensure_room, received)
        await anyio.to_thread.run_sync(target.write, bytes(block))


async def stage_upload(
    request: Request,
    staging: ImportStaging,
    *,
    max_bytes: int,
    check: Callable[[Path], T],
) -> tuple[str, T]:
    """Stream the body into staging, run ``check`` on it and keep it; return its token and what ``check`` found.

    A refusal or a failed write leaves nothing staged. Raises ``CodedValueError`` only.
    """
    declared = declared_length(request)
    upload: Upload | None = None
    finished = False
    try:
        if declared is not None and declared > max_bytes:
            raise too_large(staging, max_bytes)
        upload = await run_in_threadpool(staging.begin, declared, max_bytes=max_bytes)
        await receive(request, staging, upload, max_bytes=max_bytes)
        found = await run_in_threadpool(check, upload.partial)
        if await request.is_disconnected():
            raise CodedValueError(
                "The upload was cancelled.", code=staging.kind.code("upload_cancelled")
            )
        staging.finish(upload)
        finished = True
        return upload.token, found
    except OSError as exc:
        stem = "no_room" if exc.errno == errno.ENOSPC else "write_failed"
        raise CodedValueError(
            f"The file could not be stored: {exc.strerror or exc}.",
            code=staging.kind.code(stem),
        ) from exc
    finally:
        if upload is not None and not finished:
            staging.drop_partial(upload)


def export_stem(item_id: str, fallback: str) -> str:
    """The id without its trailing hash, limited to file-name-safe characters.

    A fallback id (``segment-`` or ``kit-`` and eight hex digits, for a name with no Latin
    letter) is all hash, so it stays whole: two such names must not share a file name.
    """
    stem = item_id
    if not re.fullmatch(rf"{re.escape(fallback)}-[0-9a-f]{{8}}", item_id):
        stem = re.sub(r"-[0-9a-f]{8}$", "", item_id)
    return re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.") or fallback


class _TempDirFileResponse(FileResponse):
    """Stream a file from a private temp folder and remove the folder however the response ends.

    Starlette skips ``background`` when the client disconnects, and ASGI ``pathsend``
    would hand the path off before the folder can be deleted.
    """

    def __init__(self, path: Path, *, folder: Path, **kwargs: Any) -> None:
        self._folder = folder
        super().__init__(path, **kwargs)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        extensions = dict(scope.get("extensions") or {})
        extensions.pop("http.response.pathsend", None)
        try:
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(
                    functools.partial(shutil.rmtree, self._folder, ignore_errors=True)
                )


def export_response(
    filename: str, build: Callable[[Path], Path], *, media_type: str
) -> FileResponse:
    """``build`` writes the file in a private folder, removed once the response is sent or the build refused."""
    folder = Path(tempfile.mkdtemp(prefix="sharecut-export-"))
    try:
        path = build(folder / filename)
        return _TempDirFileResponse(
            path,
            folder=folder,
            media_type=media_type,
            filename=path.name,
            headers=NO_STORE,
        )
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def clip_audio_response(source: IO[bytes], *, clip: int) -> FileResponse:
    """Copy an opened clip stream to a private temp file and serve it with cleanup."""
    folder: Path | None = None
    try:
        with source:
            tmp = tempfile.mkdtemp(prefix="sharecut-clip-")
            folder = Path(tmp)
            served = folder / f"clip-{clip}.flac"
            with served.open("wb") as target:
                shutil.copyfileobj(source, target)
        return _TempDirFileResponse(
            served,
            folder=folder,
            media_type="audio/flac",
            headers=NO_STORE,
        )
    except OSError as exc:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
        raise CodedValueError(
            f"The clip could not be prepared: {exc.strerror or exc}.",
            code=os_write_code(exc),
        ) from exc
    except BaseException:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
        raise

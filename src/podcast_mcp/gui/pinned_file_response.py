"""Starlette-compatible ranged response backed by a pinned regular-file descriptor."""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
from starlette.background import BackgroundTask
from starlette.responses import FileResponse

from podcast_mcp.util.pinned_media import open_pinned_media


class PinnedFileResponse(FileResponse):
    """Keep FileResponse's range, conditional range, and HEAD logic without path reads."""

    def __init__(
        self, path: Path, *, background: BackgroundTask | None = None, **kwargs: Any
    ) -> None:
        self._source = open_pinned_media(path)
        self._read_lock = threading.Lock()
        self.bytes_read = 0
        self._on_close = background
        try:
            super().__init__(path, stat_result=os.fstat(self._source.fileno()), **kwargs)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Release the pinned descriptor once any in-flight read finishes; safe to call twice.

        It does not run ``background``: when no response will stream (a 304 or a setup
        failure), :func:`podcast_mcp.gui.audio.pinned_audio_response` releases it.
        """
        with self._read_lock:
            self._source.close()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # Never hand a pathname to the ASGI server.
        extensions = dict(scope.get("extensions") or {})
        extensions.pop("http.response.pathsend", None)
        try:
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            self.close()
            if self._on_close is not None:
                with anyio.CancelScope(shield=True):
                    await self._on_close()

    def _read_at(self, offset: int, length: int) -> bytes:
        # One lock covers both branches so close() never releases the descriptor mid-read.
        with self._read_lock:
            if hasattr(os, "pread"):
                return os.pread(self._source.fileno(), length, offset)
            self._source.seek(offset)  # Windows has no pread
            return self._source.read(length)

    @asynccontextmanager
    async def _open_file(self) -> AsyncIterator[tuple[Any, os.stat_result]]:
        """Serve FileResponse's reads from the pinned descriptor instead of reopening the path."""
        assert self.stat_result is not None  # set from the pinned fstat in __init__
        size = os.fstat(self._source.fileno()).st_size
        yield _PinnedReader(self, size), self.stat_result


class _PinnedReader:
    """The part of ``anyio.AsyncFile`` that FileResponse streams from."""

    def __init__(self, response: PinnedFileResponse, size: int) -> None:
        self._response = response
        self._size = size
        self._offset = 0

    async def seek(self, offset: int) -> None:
        self._offset = offset

    async def read(self, length: int) -> bytes:
        wanted = max(0, min(length, self._size - self._offset))
        data = bytearray()
        while len(data) < wanted:
            chunk = await asyncio.to_thread(
                self._response._read_at, self._offset + len(data), wanted - len(data)
            )
            if not chunk:
                raise OSError("pinned media changed during response")
            data += chunk
        self._offset += len(data)
        self._response.bytes_read += len(data)
        return bytes(data)

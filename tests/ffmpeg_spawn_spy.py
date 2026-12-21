"""Record the ffmpeg processes a streamed decode starts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from podcast_mcp.engines.ffmpeg import runtime


@contextmanager
def spawned_ffmpeg() -> Iterator[list[Any]]:
    procs: list[Any] = []
    real = runtime.popen

    def spy(*args: Any, **kwargs: Any) -> Any:
        proc = real(*args, **kwargs)
        procs.append(proc)
        return proc

    with patch.object(runtime, "popen", spy):
        yield procs

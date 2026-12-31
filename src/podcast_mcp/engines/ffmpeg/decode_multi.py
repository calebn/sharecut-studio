"""Single-pass multi-rate FFmpeg decode over POSIX pipes."""

from __future__ import annotations

import logging
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from threading import Event, Lock, Thread
from typing import IO

import numpy as np

from podcast_mcp.engines.ffmpeg import runtime
from podcast_mcp.engines.ffmpeg.decode import (
    PCM_STREAM_CHUNK_FRAMES,
    PCM_STREAM_TIMEOUT_SEC,
    _read_exact,
)
from podcast_mcp.engines.ffmpeg.runtime import _UNTRUSTED_PROTOCOLS
from podcast_mcp.engines.mono_downmix import ffmpeg_mono_mean_layout
from podcast_mcp.util.dsp import frame_rms_db_stream
from podcast_mcp.util.pcm_stream import PcmDecodeError
from podcast_mcp.util.process import DEVNULL, Child, popen_with_pass_fds

log = logging.getLogger(__name__)


def _build_multi_rate_argv(
    resolved: Path,
    rates: tuple[int, ...],
    pipe_fds: dict[int, int],
) -> list[str]:
    layout = ffmpeg_mono_mean_layout(resolved)
    split_labels = "".join(f"[a{i}]" for i in range(len(rates)))
    if layout[0] == "-af":
        graph_head = f"[0:a:0]{layout[1]},asplit={len(rates)}{split_labels}"
        out_layout: list[str] = []
    else:
        graph_head = f"[0:a:0]asplit={len(rates)}{split_labels}"
        out_layout = ["-ac", "1"]
    resamples = ";".join(f"[a{i}]aresample={rate}[o{i}]" for i, rate in enumerate(rates))
    argv = [
        runtime.resolve_ffmpeg_pair().ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-protocol_whitelist",
        _UNTRUSTED_PROTOCOLS,
        "-threads",
        "1",
        "-i",
        str(resolved),
        "-filter_complex",
        f"{graph_head};{resamples}",
    ]
    for i, rate in enumerate(rates):
        argv += ["-map", f"[o{i}]", "-f", "f32le", *out_layout, f"pipe:{pipe_fds[rate]}"]
    return argv


def _consume_pipe(
    reader: IO[bytes],
    rate: int,
    *,
    frame_sec: float,
    floor_db: float,
    levels_by_rate: dict[int, np.ndarray],
    errors: list[BaseException],
    error_lock: Lock,
    touch_progress: Callable[[], None],
) -> None:
    chunk_bytes = PCM_STREAM_CHUNK_FRAMES * 4

    def chunks() -> Iterator[np.ndarray]:
        while True:
            buf = _read_exact(reader, chunk_bytes)
            if not buf:
                break
            touch_progress()
            frames = len(buf) // 4
            if frames:
                yield np.frombuffer(buf, dtype="<f4", count=frames)

    try:
        with reader:
            frame = max(1, round(rate * frame_sec))
            levels_by_rate[rate] = frame_rms_db_stream(chunks(), frame, frame, floor_db=floor_db)
    except BaseException as exc:
        log.debug("multi-rate pipe consumer failed at %d Hz", rate, exc_info=True)
        with error_lock:
            errors.append(exc)


def _open_pipes(rates: tuple[int, ...]) -> tuple[dict[int, tuple[int, int]], set[int], set[int]]:
    pipe_map: dict[int, tuple[int, int]] = {}
    open_r_fds: set[int] = set()
    open_w_fds: set[int] = set()
    for rate in rates:
        r_fd, w_fd = os.pipe()
        open_r_fds.add(r_fd)
        open_w_fds.add(w_fd)
        pipe_map[rate] = (r_fd, w_fd)
    return pipe_map, open_r_fds, open_w_fds


def decode_levels_multi_pass(
    resolved: Path,
    rates: tuple[int, ...],
    *,
    frame_sec: float,
    floor_db: float,
    timeout_sec: float | None = None,
    popen_fn: Callable[..., Child] = popen_with_pass_fds,
) -> dict[int, np.ndarray]:
    """Decode ``resolved`` once in FFmpeg and stream frame RMS levels per rate via OS pipes."""
    open_r_fds: set[int] = set()
    open_w_fds: set[int] = set()
    readers: dict[int, IO[bytes]] = {}
    try:
        pipe_map, open_r_fds, open_w_fds = _open_pipes(rates)
        write_fds = {rate: fds[1] for rate, fds in pipe_map.items()}
        argv = _build_multi_rate_argv(resolved, rates, write_fds)
        limit_sec = PCM_STREAM_TIMEOUT_SEC if timeout_sec is None else timeout_sec

        with tempfile.TemporaryFile() as err:
            proc = popen_fn(
                argv,
                stdin=DEVNULL,
                stdout=DEVNULL,
                stderr=err,
                pass_fds=tuple(write_fds.values()),
            )
            # Close parent write ends immediately so FFmpeg exit sends EOF to every reader.
            for w_fd in list(open_w_fds):
                open_w_fds.discard(w_fd)
                os.close(w_fd)

            for rate, (r_fd, _w_fd) in pipe_map.items():
                open_r_fds.discard(r_fd)
                readers[rate] = os.fdopen(r_fd, "rb")

            levels_by_rate: dict[int, np.ndarray] = {}
            errors: list[BaseException] = []
            error_lock, progress_lock = Lock(), Lock()
            last_progress = time.monotonic()
            stop_watch, timed_out = Event(), Event()

            def touch_progress() -> None:
                nonlocal last_progress
                with progress_lock:
                    last_progress = time.monotonic()

            def watch_stall() -> None:
                poll = min(5.0, max(0.01, limit_sec / 4.0))
                while not stop_watch.wait(poll):
                    with progress_lock:
                        idle = time.monotonic() - last_progress
                    if idle >= limit_sec:
                        timed_out.set()
                        with suppress(OSError):
                            proc.kill()
                        return

            watcher = Thread(target=watch_stall, daemon=True)
            threads = [
                Thread(
                    target=_consume_pipe,
                    args=(readers[rate], rate),
                    kwargs={
                        "frame_sec": frame_sec,
                        "floor_db": floor_db,
                        "levels_by_rate": levels_by_rate,
                        "errors": errors,
                        "error_lock": error_lock,
                        "touch_progress": touch_progress,
                    },
                    daemon=True,
                )
                for rate in rates
            ]
            watcher.start()
            for thread in threads:
                thread.start()
            try:
                for thread in threads:
                    thread.join()
                code = proc.wait()
            finally:
                stop_watch.set()
                watcher.join(timeout=1.0)
                if proc.poll() is None:
                    with suppress(OSError):
                        proc.kill()
                    proc.wait()

            if timed_out.is_set() or code != 0:
                raise PcmDecodeError(
                    runtime._pcm_decode_error(code, timed_out.is_set(), limit_sec, err),
                    returncode=code,
                    cmd=argv,
                    stderr=runtime._pcm_stderr_tail(err),
                )
            if errors:
                raise errors[0]
            return levels_by_rate
    finally:
        for fd in list(open_w_fds):
            open_w_fds.discard(fd)
            with suppress(OSError):
                os.close(fd)
        for fd in list(open_r_fds):
            open_r_fds.discard(fd)
            with suppress(OSError):
                os.close(fd)
        for reader in readers.values():
            with suppress(OSError):
                reader.close()

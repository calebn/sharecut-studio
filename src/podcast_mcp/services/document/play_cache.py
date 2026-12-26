"""The play cache: where windows live, how they are evicted, and the external player command."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Concatenate, ParamSpec, TypeVar

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import WINDOW_RENDER_SEMANTICS_REV
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util import host_platform
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedFileNotFoundError
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.fingerprint import file_stamp, mtime_ns_if_file
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.project_state import (
    play_cache_lock_path,
)
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.workspace_admission import operation, project_ref

_PLAY_CACHE_MAX_AGE_SEC = 7 * 24 * 60 * 60
_PLAY_CACHE_MIN_EVICT_AGE_SEC = 60 * 60
_PLAY_CACHE_MAX_FILES = 512
_PLAY_CACHE_HARD_MAX_FILES = 4096
_PLAY_CACHE_LOCK_TIMEOUT_SEC = 30.0
_PLAY_CACHE_SCAN_INTERVAL_SEC = 60.0
_PLAY_CACHE_SCAN_MTIME_GUARD_SEC = 10.0
_monotonic = time.monotonic

_SEGMENT_NAME = re.compile(
    r"seg_(?P<tid>.+)_(?P<window>-?\d+\.\d{3}_-?\d+\.\d{3}_[0-9a-f]{8})_(?P<hash>[0-9a-f]+)\.wav"
)


def _cache_label(label: str) -> str:
    """The filename stem a ``_cache_path`` label becomes (case kept: ``A`` and ``a`` never share one)."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", label)[:40]


def _segment_window(start: float, end: float) -> str:
    """The window part of a segment name: 1 ms decimals plus a digest of the exact floats."""
    key = f"{float(start)!r}:{float(end)!r}:{WINDOW_RENDER_SEMANTICS_REV}"
    return f"{start:.3f}_{end:.3f}_{short_digest(key, 8)}"


@dataclass(frozen=True)
class _ScanMemo:
    dir_mtime_ns: int
    started: float
    limits: tuple[float, float, int, int]


_SCAN_MEMO: BoundedCache[tuple[int, int], _ScanMemo] = BoundedCache(256)


def _cache_last_used(path: Path) -> float:
    """Last-use time of a play-cache WAV: its filesystem ``st_atime``.

    ``_refresh_cache_access`` renews this lease whenever PlayService serves or
    reuses the WAV, and eviction reads it only through this function. The seam
    lets tests pin last-use times (#735); it does not make production LRU
    exact. External readers (Spotlight, backup or sync agents) also bump atime,
    so a WAV PlayService has not served can look recently used and outlive
    files it served more recently. ``_PLAY_CACHE_MAX_FILES`` and
    ``_PLAY_CACHE_HARD_MAX_FILES`` still bound the cache.
    Raises ``FileNotFoundError`` when the file is gone.
    """
    return path.stat().st_atime


_PlayService = TypeVar("_PlayService", bound="_PlayCache")
_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


def _with_workspace(
    method: Callable[Concatenate[_PlayService, _Params], _Result],
) -> Callable[Concatenate[_PlayService, _Params], _Result]:
    """Keep playback cache, media reads, and synchronous child work on the loaded workspace."""

    @wraps(method)
    def run(self: _PlayService, /, *args: _Params.args, **kwargs: _Params.kwargs) -> _Result:
        with operation(project_ref(self.project)):
            return method(self, *args, **kwargs)

    return run


class _PlayCache:
    def __init__(self, workspace: ProjectWorkspace, *, records_renders: bool = True) -> None:
        self._records_renders = records_renders
        self.ws = workspace
        self.project = workspace.project
        self._defaults = workspace.effective_config()

    def _play_cache_dir(self, *protected: Path, prune_existing: bool = True) -> Path:
        """Keep old generated auditions bounded without touching active outputs.

        A scan that evicted nothing is skipped while the directory mtime is unchanged and it
        ran under 60 s of process uptime ago, so eviction after age, count-cap and protection
        changes can lag by up to 60 s of process uptime.
        """
        out_dir = self.project.artifacts_dir() / "play_cache"
        out_dir.mkdir(parents=True, exist_ok=True)
        with hold_shared_file_lock(
            play_cache_lock_path(out_dir), timeout=_PLAY_CACHE_LOCK_TIMEOUT_SEC
        ):
            for path in protected:
                self._refresh_cache_access(path, out_dir)
            if (
                not prune_existing
                and protected
                and all(not path.is_symlink() and path.is_file() for path in protected)
            ):
                return out_dir
            memo_key: tuple[int, int] | None = None
            dir_mtime_ns = 0
            with suppress(OSError):
                dir_stat = out_dir.stat()
                memo_key = (dir_stat.st_dev, dir_stat.st_ino)
                dir_mtime_ns = dir_stat.st_mtime_ns
            limits = (
                _PLAY_CACHE_MAX_AGE_SEC,
                _PLAY_CACHE_MIN_EVICT_AGE_SEC,
                _PLAY_CACHE_MAX_FILES,
                _PLAY_CACHE_HARD_MAX_FILES,
            )
            scan_started = _monotonic()
            if memo_key is not None:
                memo = _SCAN_MEMO.pop(memo_key)
                if (
                    memo is not None
                    and memo.dir_mtime_ns == dir_mtime_ns
                    and memo.limits == limits
                    and 0 <= scan_started - memo.started < _PLAY_CACHE_SCAN_INTERVAL_SEC
                ):
                    _SCAN_MEMO.put(memo_key, memo)
                    return out_dir
            now = time.time()
            removed = False
            candidates: list[tuple[float, Path]] = []
            for path in out_dir.glob("*.wav"):
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    accessed = _cache_last_used(path)
                except FileNotFoundError:
                    continue
                candidates.append((accessed, path))
            candidates.sort(key=lambda item: item[0], reverse=True)
            protected_paths = {path.resolve() for path in protected}
            unprotected_index = 0
            for index, (_, path) in enumerate(candidates):
                if path.resolve() in protected_paths:
                    continue
                # Re-stat under the lock: a concurrent serve may have refreshed it.
                try:
                    age = now - _cache_last_used(path)
                except FileNotFoundError:
                    continue
                if age <= _PLAY_CACHE_MIN_EVICT_AGE_SEC:
                    continue
                if (
                    age > _PLAY_CACHE_MAX_AGE_SEC
                    or unprotected_index >= _PLAY_CACHE_HARD_MAX_FILES
                    or index >= _PLAY_CACHE_MAX_FILES
                ):
                    removed = True
                    path.unlink(missing_ok=True)
                    if path.name.startswith("session_"):
                        path.with_suffix(".json").unlink(missing_ok=True)
                unprotected_index += 1
            if (
                memo_key is not None
                and not removed
                and now - dir_mtime_ns / 1e9 >= _PLAY_CACHE_SCAN_MTIME_GUARD_SEC
            ):
                _SCAN_MEMO.put(memo_key, _ScanMemo(dir_mtime_ns, scan_started, limits))
        return out_dir

    @staticmethod
    def _refresh_cache_access(path: Path, out_dir: Path) -> None:
        if path.parent != out_dir or path.is_symlink():
            return
        with suppress(FileNotFoundError):
            stat = path.stat()
            os.utime(path, ns=(time.time_ns(), stat.st_mtime_ns), follow_symlinks=False)

    def _mark_play_cache_used(self, path: Path) -> None:
        """Refresh an audition lease before returning a cached WAV to a caller."""
        out_dir = self.project.artifacts_dir() / "play_cache"
        with hold_shared_file_lock(
            play_cache_lock_path(out_dir), timeout=_PLAY_CACHE_LOCK_TIMEOUT_SEC
        ):
            self._refresh_cache_access(path, out_dir)

    def _segment_cache_path(
        self,
        track_id: str,
        start: float,
        end: float,
        edit_hash: str,
        *,
        rerender: bool = False,
    ) -> Path:
        path = self._segment_file(track_id, start, end, edit_hash)
        self._play_cache_dir(path, prune_existing=rerender)
        return path

    def _segment_file(self, track_id: str, start: float, end: float, edit_hash: str) -> Path:
        name = f"seg_{track_id}_{_segment_window(start, end)}_{edit_hash}.wav"
        return self.project.artifacts_dir() / "play_cache" / name

    def _latest_export_wav(self) -> Path:
        export = self.project.export_dir()
        wavs = sorted(export.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not wavs:
            raise CodedFileNotFoundError(f"no WAV files in {export}", code="file_not_found")
        return wavs[0]

    def _cache_path(self, label: str, start: float, end: float, src: Path, extra: str = "") -> Path:
        # Include mtime so re-rendered stems invalidate prior extracts even when
        # the path and edit hash are unchanged.
        mtime = mtime_ns_if_file(src)
        key = f"{src}:{mtime}:{label}:{start:.3f}:{end:.3f}:{extra}"
        digest = short_digest(key)
        out_dir = self.project.artifacts_dir() / "play_cache"
        path = out_dir / f"{_cache_label(label)}_{digest}.wav"
        self._play_cache_dir(src, path)
        return path

    def _ab_concat_path(self, wav_a: Path, wav_b: Path, gap: float) -> Path:
        key = (
            f"{wav_a.resolve()}:{file_stamp(wav_a).mtime_ns}:"
            f"{wav_b.resolve()}:{file_stamp(wav_b).mtime_ns}:{gap:.3f}"
        )
        digest = short_digest(key)
        out_dir = self.project.artifacts_dir() / "play_cache"
        path = out_dir / f"ab_concat_{digest}.wav"
        self._play_cache_dir(wav_a, wav_b, path)
        return path

    def _write_ab_concat(self, wav_a: Path, wav_b: Path, out: Path, *, gap_sec: float) -> Path:
        """Write A + optional silence + B into ``out`` (pcm_s16le)."""
        eng = FFmpegEngine()
        if gap_sec <= 1e-9:
            return eng.join_audio_parts([wav_a, wav_b], out)

        with open_wav(wav_a) as w:
            rate = w.getframerate() or 48000
            channels = w.getnchannels() or 1
        return eng.concat_with_gap(wav_a, wav_b, out, gap_sec=gap_sec, rate=rate, channels=channels)

    def _player_command(self, player: str | None, wav: Path) -> list[str]:
        if player:
            return [player, str(wav)]
        if host_platform.current().audition_player == "afplay":
            return ["afplay", str(wav)]
        return ["ffplay", "-nodisp", "-autoexit", str(wav)]

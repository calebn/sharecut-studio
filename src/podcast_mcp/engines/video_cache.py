"""Pure derived video proxy/sprite/still LRU cache, budget, and cloud-sync redirect engine.

Implements VID-07 (#6034) cache layout and safety invariants without touching
UI or session services:
- Redirects derived video caches out of cloud-sync folders into a non-synced
  local cache directory under ``host_platform.current().data_roots(...).cache``.
- Enforces strict ``quick_fp`` key validation and symlink-safe path containment.
- Tracks per-bucket sizes (540p, 360p, host-local-only 1080p, sprites, stills)
  and atomic ``manifest.json`` metadata via ``util.atomic_json``.
- Evicts least-recently-used non-active entries under a ``min(20 GiB, 10%)``
  volume budget and never touches raw media, exports, staging, review, or
  session artifacts.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
from collections.abc import Callable, Collection, Iterable
from contextlib import suppress
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.models import workspace_artifacts_dir
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_within

CacheBucket = Literal["proxies_540p", "proxies_360p", "proxies_1080p", "sprites", "stills"]

MAX_CACHE_BUDGET_BYTES = 20 * 1024 * 1024 * 1024
MIN_FREE_BYTES = 5 * 1024**3
CACHE_BUDGET_VOLUME_FRACTION = 0.10
CACHE_MANIFEST_SCHEMA_VERSION = 1
#: Set in the manifest of an entry whose playback files are made with a limit on their frame rate.
_PLAYBACK_LIMITED = "playback_limited"
#: A crash can leave a "part-" file behind. A build is stopped long before this.
_STALE_PART_SEC = 60 * 60.0

QUICK_FP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")

CACHE_BUCKET_RELPATHS: dict[CacheBucket, tuple[str, ...]] = {
    "proxies_540p": ("proxies", "540p"),
    "proxies_360p": ("proxies", "360p"),
    "proxies_1080p": ("proxies", "1080p"),
    "sprites": ("sprites",),
    "stills": ("stills",),
}

HOST_LOCAL_ONLY_BUCKETS: frozenset[CacheBucket] = frozenset({"proxies_1080p"})

PROTECTED_WORKSPACE_SUBPATHS: tuple[tuple[str, ...], ...] = (
    ("raw",),
    ("export",),
    ("exports",),
    ("staging",),
    ("artifacts", "review"),
    ("artifacts", "session"),
)

_EXACT_CLOUD_SEGMENTS: dict[str, str] = {
    "dropbox": "Dropbox",
    "icloud drive": "iCloud Drive",
    "mobile documents": "iCloud Drive",
    "onedrive": "OneDrive",
    "google drive": "Google Drive",
    "my drive": "Google Drive",
    "shared drives": "Google Drive",
    "box": "Box",
    "box sync": "Box",
    "pcloud": "pCloud",
    "pcloud drive": "pCloud",
    "nextcloud": "Nextcloud",
    "syncthing": "Syncthing",
}

_PREFIX_CLOUD_LABELS: tuple[tuple[str, str], ...] = (
    ("dropbox", "Dropbox"),
    ("onedrive", "OneDrive"),
    ("google drive", "Google Drive"),
    ("pcloud", "pCloud"),
    ("nextcloud", "Nextcloud"),
    ("syncthing", "Syncthing"),
)
_CLOUD_DELIMITERS = frozenset({" ", "-", "("})


DiskUsageFn = Callable[[Path], Any]


def _serialize_value(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, tuple):
        return [_serialize_value(item) for item in value]
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, dict):
        return {k: _serialize_value(v) for k, v in value.items()}
    return value


class _DictMixin:
    def to_dict(self) -> dict[str, Any]:
        if not is_dataclass(self) or isinstance(self, type):
            raise TypeError("expected dataclass instance")
        return {f.name: _serialize_value(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class VideoCacheLocation(_DictMixin):
    workspace_root: Path
    cache_root: Path
    redirected_for_cloud_sync: bool
    cloud_sync_provider: str | None
    workspace_key: str


@dataclass(frozen=True)
class VideoCacheBucketStats(_DictMixin):
    proxies_540p_bytes: int
    proxies_360p_bytes: int
    proxies_1080p_bytes: int
    sprites_bytes: int
    stills_bytes: int
    other_bytes: int

    @property
    def total_bytes(self) -> int:
        return (
            self.proxies_540p_bytes
            + self.proxies_360p_bytes
            + self.proxies_1080p_bytes
            + self.sprites_bytes
            + self.stills_bytes
            + self.other_bytes
        )

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), "total_bytes": self.total_bytes}


@dataclass(frozen=True)
class VideoCacheEntryInfo(_DictMixin):
    quick_fp: str
    path: Path
    last_accessed_ms: int
    created_ms: int
    buckets: VideoCacheBucketStats
    pinned: bool


@dataclass(frozen=True)
class EvictionResult(_DictMixin):
    evicted_quick_fps: tuple[str, ...]
    skipped_active_quick_fps: tuple[str, ...]
    skipped_unsafe_entries: tuple[str, ...]
    bytes_freed: int
    bytes_before: int
    bytes_after: int
    budget_bytes: int


@dataclass(frozen=True)
class VideoCacheStorageSummary(_DictMixin):
    cache_root: Path
    redirected_for_cloud_sync: bool
    cloud_sync_provider: str | None
    budget_bytes: int
    volume_total_bytes: int
    volume_free_bytes: int
    total_used_bytes: int
    reclaimable_bytes: int
    pinned_bytes: int
    over_budget: bool
    entry_count: int
    buckets: VideoCacheBucketStats


def validate_quick_fp(quick_fp: str) -> str:
    """Validate *quick_fp* as a safe single directory component."""
    if not isinstance(quick_fp, str) or not QUICK_FP_RE.fullmatch(quick_fp):
        raise CodedValueError(
            f"invalid quick_fp cache key: {quick_fp!r}", code="invalid_video_cache_key"
        )
    return quick_fp


def validate_cache_filename(filename: str) -> str:
    """Validate a leaf cache filename so it cannot traverse directories."""
    if (
        not isinstance(filename, str)
        or filename in {".", ".."}
        or not SAFE_FILENAME_RE.fullmatch(filename)
    ):
        raise CodedValueError(
            f"invalid cache filename: {filename!r}", code="invalid_video_cache_filename"
        )
    return filename


def _cloud_provider_for_segment(segment: str, next_segment: str | None) -> str | None:
    lowered = segment.strip().lower()
    if not lowered:
        return None
    if lowered == "cloudstorage":
        if next_segment:
            child_compact = next_segment.strip().lower().replace(" ", "")
            for key, label in _EXACT_CLOUD_SEGMENTS.items():
                if key.replace(" ", "") in child_compact:
                    return label
        return "CloudStorage"
    if lowered in _EXACT_CLOUD_SEGMENTS:
        return _EXACT_CLOUD_SEGMENTS[lowered]
    for prefix, label in _PREFIX_CLOUD_LABELS:
        if (
            lowered.startswith(prefix)
            and len(lowered) > len(prefix)
            and lowered[len(prefix)] in _CLOUD_DELIMITERS
        ):
            return label
    return None


def detect_cloud_sync_provider(workspace: Path) -> str | None:
    """Return the cloud-sync provider name if *workspace* sits inside a synced folder."""
    parts = workspace.expanduser().resolve().parts
    for idx, segment in enumerate(parts):
        next_segment = parts[idx + 1] if idx + 1 < len(parts) else None
        provider = _cloud_provider_for_segment(segment, next_segment)
        if provider is not None:
            return provider
    return None


def workspace_cache_key(workspace: Path) -> str:
    """Return a deterministic short hex key for a resolved workspace path."""
    return hashlib.sha256(str(workspace.expanduser().resolve()).encode("utf-8")).hexdigest()[:16]


def cache_in_project(workspace_root: Path) -> Path:
    return workspace_artifacts_dir(workspace_root) / "video"


def resolve_video_cache_location(
    workspace: Path, *, home: Path | None = None, local_cache_base: Path | None = None
) -> VideoCacheLocation:
    """Resolve the video cache root, redirecting cloud-synced workspaces to local cache."""
    ws_resolved = workspace.expanduser().resolve()
    ws_key = workspace_cache_key(ws_resolved)
    provider = detect_cloud_sync_provider(ws_resolved)
    if provider is None:
        return VideoCacheLocation(ws_resolved, cache_in_project(ws_resolved), False, None, ws_key)
    base = (
        local_cache_base.expanduser().resolve()
        if local_cache_base is not None
        else (host_platform.current().data_roots(home or Path.home()).cache / "video").resolve()
    )
    return VideoCacheLocation(ws_resolved, base / ws_key, True, provider, ws_key)


def compute_cache_budget_bytes(
    probe_path: Path, *, disk_usage: DiskUsageFn = shutil.disk_usage
) -> tuple[int, int, int]:
    """Return ``(budget_bytes, volume_total_bytes, volume_free_bytes)`` (``min(20 GiB, 10%)``)."""
    existing = probe_path.expanduser()
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    usage = disk_usage(existing)
    total, free = max(0, int(usage.total)), max(0, int(usage.free))
    return min(MAX_CACHE_BUDGET_BYTES, int(CACHE_BUDGET_VOLUME_FRACTION * total)), total, free


def missing_free_bytes(probe_path: Path, *, disk_usage: DiskUsageFn = shutil.disk_usage) -> int:
    """How far the disk is below the free space that previews leave on it (5% of a small one)."""
    _budget, total, free = compute_cache_budget_bytes(probe_path, disk_usage=disk_usage)
    return min(MIN_FREE_BYTES, total // 20) - free


def _default_now_ms() -> int:
    return int(time.time() * 1000)


def _is_protected_target(path: Path, workspace_root: Path | None) -> bool:
    if workspace_root is None:
        return False
    ws_resolved = workspace_root.expanduser().resolve()
    path_resolved = path.expanduser().resolve()
    for rel_parts in PROTECTED_WORKSPACE_SUBPATHS:
        protected = ws_resolved.joinpath(*rel_parts)
        if path_resolved == protected or path_resolved.is_relative_to(protected):
            return True
    return False


def _lexical_rel_to_workspace(
    expanded_path: Path, workspace_root: Path
) -> tuple[Path, tuple[str, ...]] | None:
    ws_expanded = workspace_root.expanduser()
    ws_resolved = ws_expanded.resolve()
    for base in (ws_expanded, ws_resolved):
        try:
            rel = expanded_path.relative_to(base)
        except ValueError:
            continue
        return ws_resolved, rel.parts
    return None


def validate_cache_root(
    cache_root: Path, workspace_root: Path | None, *, create: bool = False
) -> Path:
    """Validate *cache_root* before resolving, rejecting symlinks and workspace escapes."""
    expanded = cache_root.expanduser()
    if expanded.is_symlink():
        raise CodedValueError("refusing symlinked video cache root", code="unsafe_video_cache_path")

    if workspace_root is not None:
        ws_rel = _lexical_rel_to_workspace(expanded, workspace_root)
        if ws_rel is not None:
            ws_resolved, rel_parts = ws_rel
            cur = ws_resolved
            for part in rel_parts:
                cur = cur / part
                if cur.is_symlink():
                    raise CodedValueError(
                        f"refusing symlinked cache path segment: {part}",
                        code="unsafe_video_cache_path",
                    )
                if create and not cur.exists():
                    cur.mkdir()
                if cur.exists() and not cur.resolve().is_relative_to(ws_resolved):
                    raise CodedValueError(
                        f"cache path escapes workspace: {part}",
                        code="unsafe_video_cache_path",
                    )

    if expanded.parent.exists() and expanded.parent.is_symlink():
        parent_real = expanded.parent.resolve()
        if parent_real not in {Path("/private/tmp"), Path("/private/var")}:
            raise CodedValueError(
                "refusing symlinked video cache parent directory",
                code="unsafe_video_cache_path",
            )

    if create and not expanded.exists():
        expanded.mkdir(parents=True, exist_ok=True)
    if expanded.is_symlink():
        raise CodedValueError("refusing symlinked video cache root", code="unsafe_video_cache_path")

    resolved = expanded.resolve()
    if _is_protected_target(resolved, workspace_root):
        raise CodedValueError(
            "refusing protected workspace directory as cache root",
            code="unsafe_video_cache_path",
        )
    return resolved


def _assert_safe_rel_segments(
    base_resolved: Path, rel_parts: tuple[str, ...], *, create_dirs: bool = False
) -> Path:
    cur = base_resolved
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise CodedValueError(
                f"refusing symlinked cache path: {part}", code="unsafe_video_cache_path"
            )
        if create_dirs and not cur.exists():
            cur.mkdir()
        if cur.exists() and not cur.resolve().is_relative_to(base_resolved):
            raise CodedValueError(
                f"cache path escaped root: {part}", code="unsafe_video_cache_path"
            )
    return resolve_within(base_resolved, "/".join(rel_parts))


def _assert_entry_under_cache_root(
    cache_root: Path, quick_fp: str, *, workspace_root: Path | None = None
) -> Path:
    validate_quick_fp(quick_fp)
    root_resolved = validate_cache_root(cache_root, workspace_root, create=False)
    if (root_resolved / quick_fp).is_symlink():
        raise CodedValueError(
            f"refusing symlinked cache entry: {quick_fp}", code="unsafe_video_cache_path"
        )
    return resolve_within(root_resolved, quick_fp)


def _read_manifest(entry_dir: Path) -> dict[str, Any] | None:
    """The manifest of *entry_dir*, or None where there is none that can be read."""
    path = entry_dir / "manifest.json"
    with suppress(ValueError):
        return None if path.is_symlink() else load_json_object(path)
    return None


def is_entry(path: Path) -> bool:
    """Whether ShareCut made this folder: its manifest has the folder's name."""
    return (
        QUICK_FP_RE.fullmatch(path.name) is not None
        and not path.is_symlink()
        and (_read_manifest(path) or {}).get("quick_fp") == path.name
    )


def _default_manifest_payload(quick_fp: str, now_ms: int) -> dict[str, Any]:
    return {
        "schema_version": CACHE_MANIFEST_SCHEMA_VERSION,
        "quick_fp": quick_fp,
        "created_ms": now_ms,
        "last_accessed_ms": now_ms,
        "buckets": {
            bucket: {
                "path": "/".join(CACHE_BUCKET_RELPATHS[bucket]),
                "local_only": bucket in HOST_LOCAL_ONLY_BUCKETS,
            }
            for bucket in CACHE_BUCKET_RELPATHS
        },
    }


def ensure_cache_entry(
    cache_root: Path,
    quick_fp: str,
    *,
    now_ms: int | None = None,
    workspace_root: Path | None = None,
) -> Path:
    """Create the validated ``{quick_fp}`` directory tree and atomic ``manifest.json``."""
    validate_quick_fp(quick_fp)
    ts = now_ms if now_ms is not None else _default_now_ms()
    root_resolved = validate_cache_root(cache_root, workspace_root, create=True)
    entry_dir = _assert_safe_rel_segments(root_resolved, (quick_fp,), create_dirs=True)
    for rel_parts in CACHE_BUCKET_RELPATHS.values():
        _assert_safe_rel_segments(entry_dir, rel_parts, create_dirs=True)

    manifest_path = _assert_safe_rel_segments(entry_dir, ("manifest.json",))
    if _read_manifest(entry_dir) is None:
        write_json_atomic(manifest_path, _default_manifest_payload(quick_fp, ts))
    return entry_dir


def touch_entry(
    cache_root: Path,
    quick_fp: str,
    *,
    now_ms: int | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Update ``last_accessed_ms`` atomically for LRU ordering."""
    ts = now_ms if now_ms is not None else _default_now_ms()
    entry_dir = ensure_cache_entry(cache_root, quick_fp, now_ms=ts, workspace_root=workspace_root)
    manifest_path = _assert_safe_rel_segments(entry_dir, ("manifest.json",))
    payload = _read_manifest(entry_dir) or _default_manifest_payload(quick_fp, ts)
    payload["last_accessed_ms"] = ts
    payload.setdefault("created_ms", ts)
    payload["quick_fp"] = quick_fp
    payload.setdefault("schema_version", CACHE_MANIFEST_SCHEMA_VERSION)
    payload.setdefault("buckets", _default_manifest_payload(quick_fp, ts)["buckets"])
    write_json_atomic(manifest_path, payload)
    return payload


def resolve_cache_bucket_path(
    cache_root: Path,
    quick_fp: str,
    bucket: CacheBucket,
    filename: str | None = None,
    *,
    workspace_root: Path | None = None,
) -> Path:
    """Resolve a bucket directory or leaf file strictly inside ``{cache_root}/{quick_fp}``."""
    entry_dir = _assert_entry_under_cache_root(cache_root, quick_fp, workspace_root=workspace_root)
    rel_parts = CACHE_BUCKET_RELPATHS[bucket]
    parts = (*rel_parts, validate_cache_filename(filename)) if filename is not None else rel_parts
    return _assert_safe_rel_segments(entry_dir, parts)


def _dir_bytes_no_symlinks(root_dir: Path, *, but: Collection[Path] = ()) -> int:
    """Sum file sizes inside *root_dir* but not in *but*, never following symlinks."""
    if not root_dir.exists() or root_dir.is_symlink() or not root_dir.is_dir():
        return 0
    total = 0
    stack = [root_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
                    elif entry.is_dir(follow_symlinks=False) and (d := Path(entry.path)) not in but:
                        stack.append(d)
        except OSError:
            continue
    return total


def _measure_entry_buckets(entry_dir: Path) -> VideoCacheBucketStats:
    folders = {b: entry_dir.joinpath(*rel) for b, rel in CACHE_BUCKET_RELPATHS.items()}
    by_bucket = {b: _dir_bytes_no_symlinks(folder) for b, folder in folders.items()}
    return VideoCacheBucketStats(
        proxies_540p_bytes=by_bucket["proxies_540p"],
        proxies_360p_bytes=by_bucket["proxies_360p"],
        proxies_1080p_bytes=by_bucket["proxies_1080p"],
        sprites_bytes=by_bucket["sprites"],
        stills_bytes=by_bucket["stills"],
        other_bytes=_dir_bytes_no_symlinks(entry_dir, but=folders.values()),
    )


def read_entry_timestamps(entry_dir: Path) -> tuple[int, int]:
    manifest = _read_manifest(entry_dir) or {}
    raw_access, raw_created = manifest.get("last_accessed_ms"), manifest.get("created_ms")
    return (
        int(raw_access) if isinstance(raw_access, (int, float)) else 0,
        int(raw_created) if isinstance(raw_created, (int, float)) else 0,
    )


def _is_contained_non_protected(
    root_resolved: Path, entry_resolved: Path, workspace_root: Path | None
) -> bool:
    return (
        entry_resolved.parent == root_resolved
        and entry_resolved.is_relative_to(root_resolved)
        and not _is_protected_target(entry_resolved, workspace_root)
    )


def scan_cache_entries(
    cache_root: Path,
    *,
    active_quick_fps: Iterable[str] = (),
    workspace_root: Path | None = None,
) -> tuple[Path | None, list[VideoCacheEntryInfo], list[str]]:
    active_set = {fp for fp in active_quick_fps if isinstance(fp, str)}
    expanded = cache_root.expanduser()
    if not expanded.exists() and not expanded.is_symlink():
        return None, [], []
    try:
        root_resolved = validate_cache_root(cache_root, workspace_root, create=False)
    except CodedValueError:
        return None, [], [str(expanded)]

    entries: list[VideoCacheEntryInfo] = []
    skipped_unsafe: list[str] = []
    with os.scandir(root_resolved) as it:
        for dirent in sorted(it, key=lambda d: d.name):
            entry_path = Path(dirent.path)
            if (
                dirent.is_symlink()
                or not dirent.is_dir(follow_symlinks=False)
                or not is_entry(entry_path)
                or not _is_contained_non_protected(
                    root_resolved, entry_path.resolve(), workspace_root
                )
            ):
                skipped_unsafe.append(dirent.name)
                continue
            access_ms, created_ms = read_entry_timestamps(entry_path)
            entries.append(
                VideoCacheEntryInfo(
                    dirent.name,
                    entry_path,
                    access_ms,
                    created_ms,
                    _measure_entry_buckets(entry_path),
                    dirent.name in active_set,
                )
            )
    return root_resolved, entries, skipped_unsafe


def _safe_delete_cache_entry(
    cache_root_resolved: Path, entry_dir: Path, workspace_root: Path | None
) -> bool:
    """Delete a validated cache entry without following symlinks or escaping *cache_root_resolved*."""
    if entry_dir.is_symlink() or not entry_dir.is_dir():
        return False
    validate_quick_fp(entry_dir.name)
    entry_resolved = entry_dir.resolve()
    if not _is_contained_non_protected(cache_root_resolved, entry_resolved, workspace_root):
        return False

    subdirs_postorder: list[Path] = []
    stack: list[tuple[Path, bool]] = [(entry_resolved, False)]
    while stack:
        current, visited = stack.pop()
        if current.is_symlink():
            continue
        if not current.resolve().is_relative_to(cache_root_resolved):
            return False
        if visited:
            subdirs_postorder.append(current)
            continue
        stack.append((current, True))
        with os.scandir(current) as it:
            for item in it:
                item_path = Path(item.path)
                if item_path == entry_resolved / "manifest.json":
                    continue  # last, so that what can't go now still counts as an entry
                if item.is_symlink() or not item.is_dir(follow_symlinks=False):
                    item_path.unlink(missing_ok=True)  # a build may just have published it
                else:
                    stack.append((item_path, False))

    for directory in subdirs_postorder:
        if directory.resolve().is_relative_to(cache_root_resolved):
            if directory == entry_resolved:
                (directory / "manifest.json").unlink(missing_ok=True)
            directory.rmdir()
    return True


def bucket_files(
    cache_root_resolved: Path, entry_dir: Path, bucket: CacheBucket, pattern: str
) -> list[Path]:
    folder = entry_dir.joinpath(*CACHE_BUCKET_RELPATHS[bucket])
    if folder.resolve() != cache_root_resolved / folder.relative_to(entry_dir.parent):
        return []  # a symlink somewhere on the way
    return list(folder.glob(pattern))


def _delete_1080p_files(cache_root_resolved: Path, entry_dir: Path) -> None:
    # A "part-" file is one that a build is writing.
    for file in bucket_files(cache_root_resolved, entry_dir, "proxies_1080p", "seg_*"):
        with suppress(OSError):  # a player is using it; the next eviction tries again
            file.unlink()


def _drop_stale_parts(cache_root: Path, workspace_root: Path | None) -> None:
    """Remove what a killed build left half made."""
    before = time.time() - _STALE_PART_SEC
    with suppress(OSError, CodedValueError):
        root = validate_cache_root(cache_root, workspace_root)
        for entry_dir in [path for path in root.iterdir() if is_entry(path)]:
            for bucket in CACHE_BUCKET_RELPATHS:
                for part in bucket_files(root, entry_dir, bucket, "part-*"):
                    with suppress(OSError):
                        if part.lstat().st_mtime < before:
                            part.unlink()


def limits_playback(cache_root: Path, quick_fp: str, *, workspace_root: Path | None = None) -> bool:
    """Whether new playback files of the entry get the limit on their frame rate.

    An entry with files from before there was a limit goes on without it, so that it never plays
    a mix. Any other is marked before its first file.
    """
    entry_dir = ensure_cache_entry(cache_root, quick_fp, workspace_root=workspace_root)
    payload = _read_manifest(entry_dir) or _default_manifest_payload(quick_fp, _default_now_ms())
    if payload.get(_PLAYBACK_LIMITED) is True:
        return True
    playback: tuple[CacheBucket, ...] = ("proxies_540p", "proxies_360p", "proxies_1080p")
    if any(bucket_files(entry_dir.parent, entry_dir, bucket, "seg_*") for bucket in playback):
        return False
    write_json_atomic(entry_dir / "manifest.json", {**payload, _PLAYBACK_LIMITED: True})
    return True


def drop_entry(cache_root: Path, quick_fp: str, *, workspace_root: Path | None = None) -> None:
    """Remove the entry of *quick_fp* where that can be done; Windows keeps a file in use."""
    with suppress(OSError, CodedValueError):
        entry = _assert_entry_under_cache_root(cache_root, quick_fp, workspace_root=workspace_root)
        if is_entry(entry):
            _safe_delete_cache_entry(entry.parent, entry, workspace_root)


def evict_lru(
    cache_root: Path,
    *,
    target_bytes: int | None = None,
    active_quick_fps: Iterable[str] = (),
    disk_usage: DiskUsageFn = shutil.disk_usage,
    workspace_root: Path | None = None,
    keep_1080p: bool = True,
) -> EvictionResult:
    """Evict least-recently-used non-active cache entries down to budget or *target_bytes*.

    Without *keep_1080p*, the 1080p files of active entries follow when that is not enough.
    """
    _drop_stale_parts(cache_root, workspace_root)
    pinned_tuple = tuple(active_quick_fps)
    root_resolved, entries, skipped_unsafe = scan_cache_entries(
        cache_root,
        active_quick_fps=pinned_tuple,
        workspace_root=workspace_root,
    )
    budget_probe = root_resolved if root_resolved is not None else cache_root
    budget_bytes, _, _ = compute_cache_budget_bytes(budget_probe, disk_usage=disk_usage)
    limit = budget_bytes if target_bytes is None else max(0, int(target_bytes))
    bytes_before = sum(e.buckets.total_bytes for e in entries)
    skipped_active = tuple(sorted(e.quick_fp for e in entries if e.pinned))

    remaining = bytes_before
    evicted: list[str] = []
    freed = 0
    if root_resolved is not None and bytes_before > limit:
        oldest_first = sorted(entries, key=lambda e: (e.last_accessed_ms, e.created_ms, e.quick_fp))
        for entry in (e for e in oldest_first if not e.pinned):
            if remaining <= limit:
                break
            try:
                deleted = _safe_delete_cache_entry(root_resolved, entry.path, workspace_root)
            except OSError:
                deleted = False  # a build or a player is using it; the next eviction tries again
            left = 0 if deleted else _dir_bytes_no_symlinks(entry.path)
            entry_freed = max(0, entry.buckets.total_bytes - left)
            remaining = max(0, remaining - entry_freed)
            freed += entry_freed
            (evicted if deleted else skipped_unsafe).append(entry.quick_fp)
        for entry in (e for e in oldest_first if e.pinned and not keep_1080p):
            if remaining <= limit:
                break
            _delete_1080p_files(root_resolved, entry.path)
            left = _dir_bytes_no_symlinks(entry.path)
            entry_freed = max(0, entry.buckets.total_bytes - left)
            remaining = max(0, remaining - entry_freed)
            freed += entry_freed

    return EvictionResult(
        evicted_quick_fps=tuple(evicted),
        skipped_active_quick_fps=skipped_active,
        skipped_unsafe_entries=tuple(skipped_unsafe),
        bytes_freed=freed,
        bytes_before=bytes_before,
        bytes_after=remaining,
        budget_bytes=budget_bytes,
    )


def inspect_cache_storage(
    location: VideoCacheLocation,
    *,
    active_quick_fps: Iterable[str] = (),
    left_in_project: tuple[Path, tuple[str, ...]] | None = None,
    disk_usage: DiskUsageFn = shutil.disk_usage,
    keep_1080p: bool = True,
) -> VideoCacheStorageSummary:
    """Compute per-bucket cache usage and budget metrics for the Storage panel.

    Without *keep_1080p*, the 1080p files of active entries count as reclaimable.
    What `previews_left_in_project` tells of counts too.
    """
    pinned_tuple = tuple(active_quick_fps)
    budget_bytes, vol_total, vol_free = compute_cache_budget_bytes(
        location.cache_root, disk_usage=disk_usage
    )
    _, entries, _ = scan_cache_entries(
        location.cache_root,
        active_quick_fps=pinned_tuple,
        workspace_root=location.workspace_root,
    )
    if left_in_project is not None:
        root, spared = left_in_project
        entries += scan_cache_entries(
            root, active_quick_fps=spared, workspace_root=location.workspace_root
        )[1]
    buckets = VideoCacheBucketStats(
        proxies_540p_bytes=sum(e.buckets.proxies_540p_bytes for e in entries),
        proxies_360p_bytes=sum(e.buckets.proxies_360p_bytes for e in entries),
        proxies_1080p_bytes=sum(e.buckets.proxies_1080p_bytes for e in entries),
        sprites_bytes=sum(e.buckets.sprites_bytes for e in entries),
        stills_bytes=sum(e.buckets.stills_bytes for e in entries),
        other_bytes=sum(e.buckets.other_bytes for e in entries),
    )
    pinned_bytes = sum(
        e.buckets.total_bytes - (0 if keep_1080p else e.buckets.proxies_1080p_bytes)
        for e in entries
        if e.pinned
    )
    reclaimable_bytes = buckets.total_bytes - pinned_bytes
    return VideoCacheStorageSummary(
        location.cache_root,
        location.redirected_for_cloud_sync,
        location.cloud_sync_provider,
        budget_bytes,
        vol_total,
        vol_free,
        buckets.total_bytes,
        reclaimable_bytes,
        pinned_bytes,
        buckets.total_bytes > budget_bytes,
        len(entries),
        buckets,
    )

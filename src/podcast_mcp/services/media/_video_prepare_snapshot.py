"""Lightweight stat-validated cache of ``EpisodeProject`` data for ``/api/video/prepare`` (#6854)."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import podcast_mcp.services.collaboration as _collab
from podcast_mcp.engines.video_preview_room import PreviewPlace
from podcast_mcp.models import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_proxies_build import CameraVideoSource
from podcast_mcp.services.media.camera_timeline import CameraTimeline, camera_timelines
from podcast_mcp.services.media.video_clip_previews import (
    BrollPreviewEntry,
    broll_watch_paths,
    collect_preview_inputs,
    places_from_preview_inputs,
)
from podcast_mcp.services.media.video_project_cameras import project_has_cameras
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.workspace_admission import WorkspaceRef, project_ref

FileRev = FileRevision
WatchRev = tuple[Path, FileRev | None]
LoadProjectFn = Callable[[Path], EpisodeProject]

_DEFAULT_MAX_ENTRIES = 16


def _rev_or_none(path: Path) -> FileRev | None:
    try:
        return file_revision(path)
    except OSError:
        return None


def _parse_iso_ts(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)).timestamp()


def _earliest_future_deadline(rows: list[Mapping[str, Any]], now_ts: float) -> float | None:
    earliest: float | None = None
    for row in rows:
        for key in ("expires_at", "restorable_until"):
            ts = _parse_iso_ts(row.get(key))
            if ts is not None and ts > now_ts and (earliest is None or ts < earliest):
                earliest = ts
    return earliest


def _discover_review_watch_paths(workspace: Path, db_path: Path) -> tuple[Path, ...]:
    review_dir = workspace_artifacts_dir(workspace) / "review"
    shares_file = review_dir / "shares.json"
    paused_dir = review_dir / "paused"
    watch_paths: list[Path] = [
        shares_file,
        db_path,
        db_path.with_name(db_path.name + "-wal"),
        review_dir,
        paused_dir,
    ]
    if review_dir.is_dir():
        for pattern in (
            "*/timeline.json",
            "paused/*/meta.json",
            "paused/*/timeline.json",
        ):
            watch_paths.extend(sorted(review_dir.glob(pattern)))
    return tuple(dict.fromkeys(watch_paths))


def _capture_share_state(
    project: EpisodeProject, project_path: Path
) -> tuple[frozenset[str], tuple[WatchRev, ...], float | None, Path, Path]:
    workspace = project_path.parent
    resolved_ws = str(workspace.resolve())
    default_db_path = _collab.default_share_registry_db_path()
    reg = _collab.get_share_registry()
    reg_db = getattr(reg, "db_path", None)
    active_db_path = reg_db if isinstance(reg_db, Path) else default_db_path

    # Capture pre-read timestamps & disk revisions BEFORE reading shares so concurrent writes trip _still_matches_disk.
    probe_started_ts = time.time()
    pre_watch_paths = _discover_review_watch_paths(workspace, active_db_path)
    pre_revs = tuple((path, _rev_or_none(path)) for path in pre_watch_paths)

    shared = _collab.ReviewService(ProjectWorkspace(project_path, project)).shared_picture_files()
    deadlines: list[Mapping[str, Any]] = []
    shares_file = workspace_artifacts_dir(workspace) / "review" / "shares.json"
    if shares_file.is_file():
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(shares_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                deadlines.extend(row for row in raw if isinstance(row, Mapping))
    if active_db_path.is_file():
        deadlines.extend(reg.list_active_for_workspace(resolved_ws))
    return (
        shared,
        pre_revs,
        _earliest_future_deadline(deadlines, probe_started_ts),
        default_db_path,
        active_db_path,
    )


@dataclass(frozen=True, slots=True)
class VideoPrepareSnapshot:
    """Compact project snapshot for fast repeated playhead reports without retaining ``EpisodeProject``."""

    project_path: Path
    project_rev: FileRev
    has_cameras: bool
    workspace_ref: WorkspaceRef | Path
    sources: tuple[CameraVideoSource, ...]
    camera_timelines: tuple[CameraTimeline, ...]
    broll_entries: tuple[BrollPreviewEntry, ...]
    shared_quick_fps: frozenset[str]
    watch_revs: tuple[WatchRev, ...]
    review_watch_paths: tuple[Path, ...]
    earliest_expiry_ts: float | None
    default_registry_db_path: Path
    active_registry_db_path: Path
    loader_id: int
    shared_fn_id: int
    registry_fn_id: int
    default_db_fn_id: int

    def places(self, playhead_sec: float) -> Mapping[str, PreviewPlace]:
        """Where each camera and b-roll preview file sits relative to *playhead_sec*."""
        return places_from_preview_inputs(self.broll_entries, self.camera_timelines, playhead_sec)


class VideoPrepareSnapshotCache:
    """Thread-safe app-scoped LRU cache of :class:`VideoPrepareSnapshot` entries."""

    def __init__(self, *, max_entries: int = _DEFAULT_MAX_ENTRIES) -> None:
        self._max_entries = max(1, max_entries)
        self._lock = threading.Lock()
        self._entries: OrderedDict[Path, VideoPrepareSnapshot] = OrderedDict()

    def get_or_load(
        self,
        project_path: Path,
        *,
        load_project_fn: LoadProjectFn,
    ) -> VideoPrepareSnapshot:
        """Return a fresh snapshot or reload when project, media, share state, or helpers change."""
        resolved = project_path.resolve()
        before_rev = _rev_or_none(resolved)
        if before_rev is not None:
            with self._lock:
                cached = self._entries.get(resolved)
            if cached is not None and self._is_fresh(
                cached,
                project_rev=before_rev,
                loader_id=id(load_project_fn),
            ):
                with self._lock:
                    if self._entries.get(resolved) is cached:
                        self._entries.move_to_end(resolved)
                return cached
        else:
            with self._lock:
                self._entries.pop(resolved, None)

        snapshot = self._build(
            resolved,
            expected_rev=before_rev,
            load_project_fn=load_project_fn,
        )
        if before_rev is not None and self._still_matches_disk(snapshot):
            with self._lock:
                self._entries[resolved] = snapshot
                self._entries.move_to_end(resolved)
                while len(self._entries) > self._max_entries:
                    self._entries.popitem(last=False)
        return snapshot

    def clear(self) -> None:
        """Drop all cached snapshots (used by cache unit tests)."""
        with self._lock:
            self._entries.clear()

    @staticmethod
    def _is_fresh(
        entry: VideoPrepareSnapshot,
        *,
        project_rev: FileRev,
        loader_id: int,
    ) -> bool:
        if entry.project_rev != project_rev:
            return False
        if (
            entry.loader_id != loader_id
            or entry.shared_fn_id != id(_collab.ReviewService.shared_picture_files)
            or entry.registry_fn_id != id(_collab.get_share_registry)
            or entry.default_db_fn_id != id(_collab.default_share_registry_db_path)
        ):
            return False
        if entry.default_registry_db_path != _collab.default_share_registry_db_path():
            return False
        if entry.earliest_expiry_ts is not None and time.time() >= entry.earliest_expiry_ts:
            return False
        return all(_rev_or_none(path) == rev for path, rev in entry.watch_revs)

    @staticmethod
    def _still_matches_disk(entry: VideoPrepareSnapshot) -> bool:
        if _rev_or_none(entry.project_path) != entry.project_rev:
            return False
        if entry.has_cameras:
            current_review_paths = _discover_review_watch_paths(
                entry.project_path.parent, entry.active_registry_db_path
            )
            if current_review_paths != entry.review_watch_paths:
                return False
        return all(_rev_or_none(path) == rev for path, rev in entry.watch_revs)

    @staticmethod
    def _build(
        resolved: Path,
        *,
        expected_rev: FileRev | None,
        load_project_fn: LoadProjectFn,
    ) -> VideoPrepareSnapshot:
        shared_fn_id = id(_collab.ReviewService.shared_picture_files)
        registry_fn_id = id(_collab.get_share_registry)
        default_db_fn_id = id(_collab.default_share_registry_db_path)

        project = load_project_fn(resolved)
        actual_rev = (
            expected_rev if expected_rev is not None else (_rev_or_none(resolved) or (0, 0, 0, 0))
        )
        workspace = resolved.parent
        has_cameras = project_has_cameras(project)
        sources: tuple[CameraVideoSource, ...] = ()
        broll_entries: tuple[BrollPreviewEntry, ...] = ()
        broll_revs: tuple[WatchRev, ...] = ()
        timelines: tuple[CameraTimeline, ...] = ()
        if has_cameras:
            broll_revs = tuple(
                (path, _rev_or_none(path)) for path in broll_watch_paths(project, workspace)
            )
            sources, broll_entries, _watch = collect_preview_inputs(project, workspace)
            timelines = camera_timelines(project)

        if has_cameras:
            (
                shared_fps,
                share_revs,
                earliest_expiry_ts,
                default_db_path,
                active_db_path,
            ) = _capture_share_state(project, resolved)
            review_paths = tuple(path for path, _rev in share_revs)
        else:
            shared_fps = frozenset()
            share_revs = ()
            earliest_expiry_ts = None
            default_db_path = _collab.default_share_registry_db_path()
            active_db_path = default_db_path
            review_paths = ()

        merged_revs: dict[Path, FileRev | None] = {}
        for path, rev in (*broll_revs, *share_revs):
            merged_revs.setdefault(path, rev)

        return VideoPrepareSnapshot(
            project_path=resolved,
            project_rev=actual_rev,
            has_cameras=has_cameras,
            workspace_ref=project_ref(project),
            sources=sources,
            camera_timelines=timelines,
            broll_entries=broll_entries,
            shared_quick_fps=shared_fps,
            watch_revs=tuple(merged_revs.items()),
            review_watch_paths=review_paths,
            earliest_expiry_ts=earliest_expiry_ts,
            default_registry_db_path=default_db_path,
            active_registry_db_path=active_db_path,
            loader_id=id(load_project_fn),
            shared_fn_id=shared_fn_id,
            registry_fn_id=registry_fn_id,
            default_db_fn_id=default_db_fn_id,
        )

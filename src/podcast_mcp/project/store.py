from __future__ import annotations

import logging
import os
import re
import sys
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import FrameType
from typing import Any, Literal, NamedTuple

from podcast_mcp.models import (
    EpisodeProject,
    load_project,
    project_file_path,
    save_project,
)
from podcast_mcp.models.episode import project_not_found
from podcast_mcp.models.episode_setup import ContextLeaf
from podcast_mcp.models.history import (
    HISTORY_ENTRY_LIMIT,
    HistoryEntry,
    ProjectHistory,
    ProjectStateSnapshot,
    SavedSnapshot,
)
from podcast_mcp.models.project_format import history_json_dict, snapshot_editable_state
from podcast_mcp.models.storage_carry import without_rows_no_edit_made
from podcast_mcp.project.invariants import validate_project_invariants
from podcast_mcp.project.newer_history import FOUND_IN_HISTORY, list_lost_version
from podcast_mcp.project.object_sweep import remove_pruned_snapshots, sweep_if_due
from podcast_mcp.project.snapshot_objects import (
    attach_workspace_objects,
    read_snapshot_document,
    read_snapshot_file,
    snapshot_json_dict,
)
from podcast_mcp.project.workspace_folders import SAVED_DIR, SNAPSHOTS_DIR, owned_folder
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.project_state import FileRevision, project_commit_lock, project_file_revision
from podcast_mcp.util.workspace_admission import operation

log = logging.getLogger(__name__)
_GENERATED_SNAPSHOT_ID = re.compile(r"[0-9a-f]{12}\Z")


@dataclass(frozen=True)
class TranscriptVocabularyRow:
    track_id: str
    vocabulary_revision: str | None
    user_edited: bool


@dataclass(frozen=True)
class TranscriptVocabularyState:
    workspace: Path
    transcripts: tuple[TranscriptVocabularyRow, ...]
    context: Mapping[str, ContextLeaf]

    @classmethod
    def from_project(cls, project: EpisodeProject) -> TranscriptVocabularyState:
        return cls(
            workspace=project.workspace_path(),
            context=project.setup.context,
            transcripts=tuple(
                TranscriptVocabularyRow(t.track_id, t.vocabulary_revision, t.user_edited)
                for t in project.transcripts
            ),
        )


_FileSignature = tuple[int, int, int, int, int]
_VocabularyCacheKey = tuple[Path, _FileSignature, _FileSignature | None]
_VOCABULARY_CACHE: BoundedCache[_VocabularyCacheKey, TranscriptVocabularyState] = BoundedCache(16)


class _CachedIndex(NamedTuple):
    payload: dict[str, Any]
    history: ProjectHistory | None = None


class _CachedSnapshot(NamedTuple):
    normalized: dict[str, Any]
    sources: list[Any]


_INDEX_CACHE: BoundedCache[tuple[Path, _FileSignature], _CachedIndex] = BoundedCache(8)
_SNAPSHOT_MATCH_CACHE: BoundedCache[tuple[Path, _FileSignature, Path], _CachedSnapshot] = (
    BoundedCache(4)
)


def clone_history_shallow(history: ProjectHistory) -> ProjectHistory:
    """Shallow-copy ``history`` so list/entry edits in memory never alias cached entries."""
    return history.model_copy(
        update={
            "entries": [entry.model_copy() for entry in history.entries],
            "snapshots": [saved.model_copy() for saved in history.snapshots],
        }
    )


def _index_cache_key(index_path: Path) -> tuple[Path, _FileSignature]:
    return (index_path.resolve(), _file_signature(index_path))


def _load_index_dict_cached(index_path: Path) -> dict[str, Any] | None:
    try:
        key = _index_cache_key(index_path)
    except OSError:
        return load_json_object(index_path)
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        return cached.payload
    data = load_json_object(index_path)
    if data is None:
        return None
    _INDEX_CACHE.put(key, _CachedIndex(payload=data))
    return data


def write_history_index(
    index_path: Path, payload: dict[str, Any], history: ProjectHistory | None = None
) -> None:
    """Write ``history/index.json`` atomically and memoize it by file signature."""
    index_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(index_path, payload)
    try:
        key = _index_cache_key(index_path)
    except OSError:
        return
    cached_history = clone_history_shallow(history) if history is not None else None
    _INDEX_CACHE.put(key, _CachedIndex(payload=payload, history=cached_history))


def _file_signature(path: Path) -> _FileSignature:
    return file_stamp(path)


def history_index_path(project: EpisodeProject) -> Path:
    """``history/index.json`` in ``project``'s workspace."""
    return project.history_dir() / "index.json"


def history_snapshots_dir(index_path: Path) -> Path:
    """Directory holding the history snapshot files beside ``index_path``."""
    return index_path.parent / "snapshots"


def history_snapshot_path(index_path: Path, entry_id: str) -> Path:
    """Snapshot file of history entry ``entry_id`` (``snapshots/<id>.json``)."""
    return history_snapshots_dir(index_path) / f"{entry_id}.json"


def history_saved_dir(index_path: Path) -> Path:
    return index_path.parent / "saved"


def saved_snapshot_path(index_path: Path, snapshot_id: str) -> Path:
    return history_saved_dir(index_path) / f"{snapshot_id}.json"


def read_saved_snapshot(project: EpisodeProject, saved: SavedSnapshot) -> ProjectStateSnapshot:
    if _GENERATED_SNAPSHOT_ID.fullmatch(saved.id) is None:
        raise ValueError(f"unsafe saved snapshot id {saved.id!r}")
    place = history_snapshot_path if saved.author == FOUND_IN_HISTORY else saved_snapshot_path
    path = place(history_index_path(project), saved.id)
    return read_snapshot_file(path, project.workspace_path(), saved.snapshot_file)


def remove_saved_snapshot(project: EpisodeProject, snapshot_id: str) -> None:
    if _GENERATED_SNAPSHOT_ID.fullmatch(snapshot_id) is None:
        log.warning("Skipping unsafe saved snapshot id %r", snapshot_id)
        return
    if owned_folder(project.workspace_path(), SAVED_DIR) is None:
        log.warning("Leaving saved snapshot %s behind a linked history folder", snapshot_id)
        return
    saved_snapshot_path(history_index_path(project), snapshot_id).unlink(missing_ok=True)


def stored_snapshot_document(project_file: Path, snapshot_id: str) -> Any:
    """The JSON of a history step or saved snapshot, as stored: no blob is read.

    ``snapshot_id`` is looked up in the project file's ``history`` and then in the index, which
    can have more (``newer_history``). It is never used as a path.
    ``OSError`` / ``ValueError`` when the id is unknown or a file cannot be read.
    """
    data = load_json_object(project_file) or {}
    own = ProjectHistory.model_validate(data.get("history") or {})
    index = None
    with suppress(OSError, ValueError):
        index = read_history_index(project_file.parent / "history" / "index.json")
    files: dict[str, str] = {}
    for history in (index or own, own):
        files.update((entry.id, entry.snapshot_file) for entry in history.entries)
        files.update((saved.id, saved.snapshot_file) for saved in history.snapshots)
    if snapshot_id not in files:
        raise ValueError("no history entry or saved snapshot has that id")
    return read_snapshot_document(project_file.parent / files[snapshot_id])


def snapshot_from_project(project: EpisodeProject) -> ProjectStateSnapshot:
    """``project``'s editable state as a history snapshot (what undo/redo restores)."""
    state, blobs = snapshot_editable_state(project)
    snap = ProjectStateSnapshot.model_construct(**state)
    snap._json_normalized = True
    return attach_workspace_objects(snap, project.workspace_path(), blobs)


def read_history_index(index_path: Path) -> ProjectHistory | None:
    """``history/index.json`` parsed (``None``: it does not exist).

    The one parser of the index. A present but unreadable or invalid index raises
    ``ValueError`` (incl. ``pydantic.ValidationError``); each caller picks its fallback.
    """
    try:
        key = _index_cache_key(index_path)
    except OSError:
        data = load_json_object(index_path)
        return None if data is None else ProjectHistory.model_validate(data)
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        if cached.history is not None:
            return clone_history_shallow(cached.history)
        history = ProjectHistory.model_validate(cached.payload)
        _INDEX_CACHE.put(key, _CachedIndex(payload=cached.payload, history=history))
        return clone_history_shallow(history)
    data = load_json_object(index_path)
    if data is None:
        return None
    history = ProjectHistory.model_validate(data)
    _INDEX_CACHE.put(key, _CachedIndex(payload=data, history=history))
    return clone_history_shallow(history)


def restore_history_index(index_path: Path, payload: dict[str, Any] | None) -> None:
    """Put ``history/index.json`` back to ``payload`` read earlier (``None``: it did not exist)."""
    if payload is None:
        index_path.unlink(missing_ok=True)
    else:
        write_history_index(index_path, payload)


def history_snapshot_ids(index_path: Path) -> set[str]:
    """Entry ids that have a snapshot file beside ``index_path``."""
    return {p.stem for p in history_snapshots_dir(index_path).glob("*.json")}


def rollback_history(
    index_path: Path, index_before: dict[str, Any] | None, new_entry_ids: Iterable[str]
) -> None:
    """Undo an uncommitted history write: restore the index, then delete the new snapshots.

    Snapshots are removed only once the index no longer lists them, so a failed restore
    raises and leaves them in place. Behind a linked history folder they are left in place
    too: an orphaned snapshot is harmless, and another project may use that folder.
    """
    restore_history_index(index_path, index_before)
    if owned_folder(index_path.parent.parent, SNAPSHOTS_DIR) is None:
        log.warning("Leaving new history snapshots behind a linked history folder")
        return
    for entry_id in new_entry_ids:
        history_snapshot_path(index_path, entry_id).unlink(missing_ok=True)


def history_index_to_restore(index_path: Path, fallback: ProjectHistory) -> dict[str, Any] | None:
    """``history/index.json`` as a rollback puts it back (``None``: it does not exist).

    An unreadable index falls back to ``fallback``, which the next commit writes anyway,
    so a corrupt index does not stop every mutation or long job.
    """
    try:
        return _load_index_dict_cached(index_path)
    except ValueError:
        log.warning(
            "Unreadable %s; a rollback restores it from the project's history",
            index_path,
            exc_info=True,
        )
        return history_json_dict(fallback)


def rollback_own_history(
    index_path: Path,
    index_before: dict[str, Any] | None,
    own_indexes: Collection[dict[str, Any] | None],
    own_entry_ids: Iterable[str],
) -> bool:
    """Undo this caller's history writes unless another writer recorded on top.

    Call under ``project_commit_lock``. The index is rolled back only if it still equals
    ``index_before`` or one of ``own_indexes`` (payloads this caller wrote); otherwise
    nothing is touched and ``False`` is returned.

    Ownership is decided by payload equality, not identity. That assumes distinct writers
    never produce an identical payload, which holds because every recorded entry gets a
    fresh uuid id: an undo keeps entries in the index, and dropping the redo branch takes
    a record that adds a new id, so another writer's work never reads as ours.
    """
    current = _load_index_dict_cached(index_path)
    if current != index_before and current not in own_indexes:
        return False
    ids = set(own_entry_ids)
    if current != index_before or ids:
        rollback_history(index_path, index_before, ids)
    return True


def commit_landed(project: EpisodeProject, revision_before: FileRevision | None) -> bool | None:
    """Whether the project file was replaced since ``revision_before`` (``None``: unknown).

    For cleanup after a failed commit; call under ``project_commit_lock``. ``None`` when the
    file cannot be stat'ed: callers then restore only the in-memory history and leave
    ``history/index.json`` and its snapshots on disk (an orphaned snapshot is harmless; a
    deleted one that the saved file references breaks undo).
    """
    try:
        return project_file_revision(project) != revision_before
    except OSError:
        log.warning("Could not stat the project file after a failed commit", exc_info=True)
        return None


class HistoryMatch(StrEnum):
    """How an index's current entry compares to a project (``match_history_to_project``)."""

    MATCHES = "matches"
    NO_CURRENT_ENTRY = "it has no current entry"
    SNAPSHOT_UNREADABLE = "its current entry's snapshot is missing or unreadable"
    STATE_DIFFERS = "its current entry holds other state (a commit that never landed)"


def _normalize_track_dict(track: Any) -> Any:
    if not isinstance(track, dict) or "proxy" not in track:
        return track
    proxy = track["proxy"]
    normalized = {k: v for k, v in track.items() if k != "proxy"}
    if isinstance(proxy, dict):
        remote = {
            k: proxy[k]
            for k in ("object_store_prefix", "object_store_uploaded_at")
            if proxy.get(k) is not None
        }
        if remote:
            normalized["proxy"] = remote
    return normalized


_BUCKET_ONLY_STORAGE_KEYS = frozenset({"mode", "sha256", "size_bytes"})


def _without_remote_copy(source: Any) -> Any:
    storage = source.get("storage") if isinstance(source, dict) else None
    if not isinstance(storage, dict) or storage.get("remote") is None:
        return source
    copied = {"remote"} if source.get("video") else {"remote", "sha256", "size_bytes"}
    kept = {k: v for k, v in storage.items() if k not in copied and v is not None}
    if kept.get("mode") == "copy" and kept.keys() <= _BUCKET_ONLY_STORAGE_KEYS:
        return {k: v for k, v in source.items() if k != "storage"}
    return {**source, "storage": kept}


def _normalize_snapshot_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip non-undoable fields (pipeline step, review versions, local proxy cache, bucket copies) without mutating ``raw``."""
    state = dict(raw)
    state.pop("version", None)
    state.pop("render_last_completed_step", None)
    review = state.get("review")
    if isinstance(review, dict):
        state["review"] = {
            k: v for k, v in review.items() if k not in ("versions", "active_version_id")
        }
    sources = state.get("sources")
    if isinstance(sources, list):
        state["sources"] = [_without_remote_copy(source) for source in sources]
    timeline = state.get("timeline")
    if isinstance(timeline, dict) and isinstance(timeline.get("tracks"), list):
        state["timeline"] = {
            **timeline,
            "tracks": [_normalize_track_dict(track) for track in timeline["tracks"]],
        }
    return state


def drop_orphaned_history(project: EpisodeProject) -> bool:
    """Reset ``project.history`` in memory when its ``history/`` folder is gone (#6580).

    A workspace copied without ``history/`` keeps an index pointing at missing files,
    so undo and the next edit would fail; the next edit starts a new history instead. A
    dangling ``history`` link (an unmounted drive) still counts as present. Returns
    whether the history was dropped.
    """
    history = project.history
    if (history.is_empty() and not history.snapshots) or os.path.lexists(project.history_dir()):
        return False
    workspace = str(project.workspace_path())
    with _ORPHANED_HISTORY_LOCK:
        first = workspace not in _ORPHANED_HISTORY_LOGGED
        _ORPHANED_HISTORY_LOGGED.add(workspace)
    if first:
        log.warning("History folder missing for %s; starting a new history", workspace)
    project.history = ProjectHistory()
    return True


# Workspaces already warned about, so a GUI poll does not repeat the warning.
_ORPHANED_HISTORY_LOGGED: set[str] = set()
_ORPHANED_HISTORY_LOCK = threading.Lock()


def read_history_snapshot(project: EpisodeProject, entry: HistoryEntry) -> ProjectStateSnapshot:
    """``entry``'s snapshot file parsed (the one reader of history snapshots).

    A missing file raises ``FileNotFoundError``; an unreadable, non-v2 or invalid one raises
    ``ValueError`` (incl. ``pydantic.ValidationError``). ``entry.snapshot_file`` is joined
    onto the workspace unchecked: ``history/index.json`` is written only by local writers
    under ``project_commit_lock``, and no share or guest path writes history. If one ever
    does, confine the resolved path to ``history/snapshots/`` here, as
    ``remove_pruned_snapshots`` does.
    """
    path = project.workspace_path() / entry.snapshot_file
    return read_snapshot_file(path, project.workspace_path(), entry.snapshot_file)


def _build_cached_snapshot(raw: dict[str, Any]) -> _CachedSnapshot:
    return _CachedSnapshot(
        normalized=_normalize_snapshot_dict(raw),
        sources=list(raw.get("sources") or ()),
    )


def remember_history_snapshot(
    project: EpisodeProject, snapshot_file: str, snapshot: ProjectStateSnapshot
) -> None:
    """Memoize a newly published snapshot by file signature for fast head matching."""
    workspace = project.workspace_path()
    path = workspace / snapshot_file
    try:
        key = (path.resolve(), file_stamp(path), workspace.resolve())
    except OSError:
        return
    _SNAPSHOT_MATCH_CACHE.put(key, _build_cached_snapshot(snapshot_json_dict(snapshot)))


def _cached_history_snapshot(project: EpisodeProject, entry: HistoryEntry) -> _CachedSnapshot:
    workspace = project.workspace_path()
    path = workspace / entry.snapshot_file
    key = (path.resolve(), file_stamp(path), workspace.resolve())
    cached = _SNAPSHOT_MATCH_CACHE.get(key)
    if cached is not None:
        return cached
    raw = snapshot_json_dict(read_history_snapshot(project, entry))
    cached = _build_cached_snapshot(raw)
    _SNAPSHOT_MATCH_CACHE.put(key, cached)
    return cached


def _same_as_cached(cached: _CachedSnapshot, live: dict[str, Any]) -> bool:
    if not cached.sources and live.get("sources") == []:
        live_filtered = live
    else:
        live_filtered = without_rows_no_edit_made({"sources": cached.sources}, live)
    return cached.normalized == _normalize_snapshot_dict(live_filtered)


def history_snapshot_matches(
    project: EpisodeProject, entry: HistoryEntry, snapshot: ProjectStateSnapshot
) -> bool:
    """Whether ``entry``'s snapshot file on disk holds the same undoable state as ``snapshot``."""
    return _same_as_cached(_cached_history_snapshot(project, entry), snapshot_json_dict(snapshot))


def _same_as_live(saved: dict[str, Any], live: dict[str, Any]) -> bool:
    return _normalize_snapshot_dict(saved) == _normalize_snapshot_dict(
        without_rows_no_edit_made(saved, live)
    )


def snapshot_matches_live(saved: ProjectStateSnapshot, live: ProjectStateSnapshot) -> bool:
    """Whether the project's state ``live`` holds no edit since ``saved``."""
    return _same_as_live(snapshot_json_dict(saved), snapshot_json_dict(live))


def snapshots_equal(a: ProjectStateSnapshot, b: ProjectStateSnapshot) -> bool:
    """Whether two snapshots hold the same undoable state, compared as saved JSON.

    One side is usually parsed back from a snapshot file; comparing the JSON forms keeps a
    field whose Python type drifts on a JSON round trip (datetime, tuple, Decimal) from
    reading as a difference. ``render_last_completed_step`` is kept in each snapshot so
    undo can restore it, but changing pipeline progress alone is not an undoable edit.
    Review versions and the active choice are not undoable state either: history moves
    keep them, so a change to only them (publishing, encoding or uploading a review mix)
    is not a step.
    """
    return _normalize_snapshot_dict(snapshot_json_dict(a)) == _normalize_snapshot_dict(
        snapshot_json_dict(b)
    )


def match_history_to_project(project: EpisodeProject, history: ProjectHistory) -> HistoryMatch:
    """How ``history``'s current entry compares to ``project``'s editable state.

    Every commit that records history saves the state its current entry snapshots (review
    versions aside, which ``snapshots_equal`` ignores), so an index whose current entry
    holds other state (``STATE_DIFFERS``) was written by a commit
    that never landed, for example a process killed between ``record(after)`` and
    ``save_project`` (#576). A missing or unreadable snapshot points at damage or an
    out-of-band delete instead.

    Takes no lock of its own. Callers hold ``project_commit_lock``, or read unlocked
    (``ProjectWorkspace.open``, ``HistoryManager.status`` and ``list_entries``) and rely on
    the publication order: a snapshot is written before the atomic
    ``index.json`` replace that lists it, and only a locked commit prunes one. An unlocked
    caller outside that order can see a pruned current snapshot as unreadable.
    """
    if not 0 <= history.cursor < len(history.entries):
        return HistoryMatch.NO_CURRENT_ENTRY
    entry = history.entries[history.cursor]
    try:
        cached = _cached_history_snapshot(project, entry)
    except (OSError, ValueError):  # ValueError includes pydantic.ValidationError
        log.warning(
            "History snapshot %s is missing or unreadable", entry.snapshot_file, exc_info=True
        )
        return HistoryMatch.SNAPSHOT_UNREADABLE
    if _same_as_cached(cached, snapshot_editable_state(project)[0]):
        return HistoryMatch.MATCHES
    return HistoryMatch.STATE_DIFFERS


def history_index_adoptable(
    project: EpisodeProject, history: ProjectHistory, index_path: Path
) -> bool:
    """Whether an empty in-memory history may adopt ``history``, read from ``index_path``.

    Only when its current entry matches ``project`` (``match_history_to_project``); otherwise
    the reason is logged and the next commit rewrites the index.
    """
    match = match_history_to_project(project, history)
    if match is HistoryMatch.MATCHES:
        return True
    log.warning("Not adopting %s: %s; the next commit rewrites it", index_path, match.value)
    return False


class WriteGrantKind(StrEnum):
    DISPATCHER = "dispatcher"


class UnscopedProjectWriteError(RuntimeError):
    pass


@dataclass(frozen=True)
class WriteGrant:
    kind: WriteGrantKind


_WRITE_GRANT: ContextVar[WriteGrant | None] = ContextVar("project_write_grant", default=None)
_guard_mode: Literal["warn", "strict"] = "warn"
_UNSCOPED = "unscoped"
_COUNTS_LOCK = threading.Lock()
_write_counts: Counter[str] = Counter()
_warned_callers: set[str] = set()


@contextmanager
def write_grant(kind: WriteGrantKind) -> Iterator[WriteGrant]:
    grant = WriteGrant(kind)
    token = _WRITE_GRANT.set(grant)
    try:
        yield grant
    finally:
        _WRITE_GRANT.reset(token)


def active_write_grant() -> WriteGrant | None:
    return _WRITE_GRANT.get()


def write_guard_mode() -> str:
    return _guard_mode


def write_counts() -> dict[str, int]:
    with _COUNTS_LOCK:
        return dict(_write_counts)


def reset_write_counts_for_tests() -> None:
    with _COUNTS_LOCK:
        _write_counts.clear()
        _warned_callers.clear()


def _commit_caller() -> str:
    frame: FrameType | None = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    if frame is None:
        return "unknown"
    return f"{frame.f_globals.get('__name__', '?')}:{frame.f_code.co_name}:{frame.f_lineno}"


def _check_write_grant(project_path: Path) -> None:
    grant = _WRITE_GRANT.get()
    if grant is not None:
        with _COUNTS_LOCK:
            _write_counts[grant.kind.value] += 1
        return
    caller = _commit_caller()
    with _COUNTS_LOCK:
        _write_counts[_UNSCOPED] += 1
        first = caller not in _warned_callers
        _warned_callers.add(caller)
    if write_guard_mode() == "strict":
        raise UnscopedProjectWriteError(
            f"unscoped project write to {project_path} from {caller}: wrap it in the document "
            "dispatcher"
        )
    if first:
        log.warning("unscoped_project_write caller=%s path=%s", caller, project_path)


class ProjectStore:
    """Single API for loading and committing episode.sharecut."""

    def __init__(self, project_path: Path | str) -> None:
        self.project_path = Path(project_path).expanduser().resolve()
        if self.project_path.is_dir():
            self.project_path = project_file_path(self.project_path)
        self._deferred_index_depth = 0

    @property
    def index_writes_deferred(self) -> bool:
        return self._deferred_index_depth > 0

    def is_native_commit(self, commit: Callable[[EpisodeProject], Any]) -> bool:
        """Whether ``commit`` is this store's unpatched ``ProjectStore.commit``."""
        return (
            getattr(commit, "__self__", None) is self
            and getattr(commit, "__func__", None) is _UNPATCHED_STORE_COMMIT
        )

    @contextmanager
    def defer_history_index_writes(self) -> Iterator[None]:
        """Defer intermediate ``history/index.json`` writes within a locked commit block."""
        self._deferred_index_depth += 1
        try:
            yield
        finally:
            self._deferred_index_depth -= 1

    def load(self) -> EpisodeProject:
        if not self.project_path.is_file():
            raise project_not_found(self.project_path)
        with operation(self.project_path.parent):
            project = load_project(self.project_path)
            self.adopt_history_index(project)
            index_path = history_index_path(project)
            list_lost_version(project, self.project_path, lambda: read_history_index(index_path))
            return project

    def transcript_vocabulary_state(self) -> TranscriptVocabularyState:
        """Validated transcript metadata, cached for at most 16 saved file revisions.

        Context YAML is deliberately outside this cache. A changed file still goes
        through the complete project/history loader, so validation errors are preserved.
        """
        try:
            before = self._vocabulary_cache_key()
        except OSError:
            return TranscriptVocabularyState.from_project(self.load())
        hit = _VOCABULARY_CACHE.get(before)
        if hit is not None:
            return hit
        state = TranscriptVocabularyState.from_project(self.load())
        try:
            after = self._vocabulary_cache_key()
        except OSError:
            return state
        if after == before:
            _VOCABULARY_CACHE.put(before, state)
        return state

    def _vocabulary_cache_key(self) -> _VocabularyCacheKey:
        project_signature = _file_signature(self.project_path)
        try:
            history_signature = _file_signature(self.project_path.parent / "history" / "index.json")
        except FileNotFoundError:
            history_signature = None
        return self.project_path, project_signature, history_signature

    def commit(self, project: EpisodeProject) -> Path:
        _check_write_grant(self.project_path)
        if (
            project.workspace_ref is not None
            and self.project_path.parent != project.workspace_path()
        ):
            raise project_not_found(self.project_path)
        with project_commit_lock(project):
            validate_project_invariants(project)
            try:
                self.adopt_history_index(project)
            except ValueError:
                log.warning("Repairing invalid history index from canonical project history")
            pruned_ids = self._trim_history(project)
            self._sync_history_index_to_project(project)
            path = save_project(project, self.project_path)
            self._remove_pruned_snapshots(project, pruned_ids)
            if self.project_path == project_file_path(project.workspace_path()):
                sweep_if_due(self.project_path, project.history)
            return path

    def _trim_history(self, project: EpisodeProject) -> set[str]:
        """Trim only old undo entries; retain all redo and complete edit pairs."""
        history = project.history
        excess = len(history.entries) - HISTORY_ENTRY_LIMIT
        if excess <= 0:
            return set()
        max_remove = min(excess, history.cursor)
        start = 0
        while start < max_remove:
            next_start = start + 1
            if (
                history.entries[start].label.startswith("before ")
                and next_start < len(history.entries)
                and history.entries[next_start].label == f"after {history.entries[start].label[7:]}"
            ):
                next_start += 1
            if next_start > max_remove:
                break
            start = next_start
        if start:
            pruned = {entry.id for entry in history.entries[:start]}
            history.entries = history.entries[start:]
            history.cursor -= start
            return pruned
        return set()

    def _remove_pruned_snapshots(self, project: EpisodeProject, pruned_ids: set[str]) -> None:
        """Only collect snapshots after the canonical project replacement has landed."""
        remove_pruned_snapshots(
            self.project_path, project.workspace_path(), project.history, pruned_ids
        )

    def reload(self, project: EpisodeProject) -> EpisodeProject:
        loaded = self.load()
        project.__dict__.update(loaded.model_dump())
        return project

    def adopt_history_index(self, project: EpisodeProject) -> bool:
        """Fill an empty in-memory history from ``history/index.json`` when it matches.

        The index is adopted only when its current entry snapshots ``project``'s editable
        state (``match_history_to_project``). An index a commit left ahead of the saved
        project before dying is ignored with a warning, and the next commit rewrites it
        from the project's history (#576). A corrupt index raises ``ValueError``.

        A history whose ``history/`` folder is missing is dropped first (#6580).
        """
        drop_orphaned_history(project)
        if not project.history.is_empty():
            return False
        index_path = history_index_path(project)
        history = read_history_index(index_path)
        if history is None or history.is_empty():
            return False
        if not history_index_adoptable(project, history, index_path):
            return False
        project.history = history
        return True

    def _sync_history_index_to_project(self, project: EpisodeProject) -> None:
        """Mirror ``project.history`` to ``history/index.json`` when they differ.

        ``commit`` runs ``adopt_history_index`` first, so an empty history has already
        adopted a matching index; this only writes.
        """
        index_path = history_index_path(project)
        if index_path.parent.exists() or not project.history.is_empty():
            desired = history_json_dict(project.history)
            try:
                current = _load_index_dict_cached(index_path)
            except ValueError:
                current = None
            if current != desired:
                write_history_index(index_path, desired, project.history)


_UNPATCHED_STORE_COMMIT = ProjectStore.commit

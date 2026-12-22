from __future__ import annotations

import copy
import json
import logging
import os
import re
import sys
import threading
from collections import Counter
from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from itertools import chain, compress, repeat
from pathlib import Path
from types import FrameType
from typing import Any, Literal

from podcast_mcp.models import (
    CombinedTranscript,
    EpisodeProject,
    Transcript,
    load_project,
    project_file_path,
    save_project,
)
from podcast_mcp.models.episode import project_not_found
from podcast_mcp.models.history import (
    HISTORY_ENTRY_LIMIT,
    HistoryEntry,
    ProjectHistory,
    ProjectStateSnapshot,
    SavedSnapshot,
)
from podcast_mcp.models.project_format import (
    serialize_normalized_snapshot_chunks,
    snapshot_editable_state,
    snapshot_editable_state_with_hint,
)
from podcast_mcp.project.invariants import validate_project_invariants
from podcast_mcp.util.atomic_file import atomic_write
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

    @classmethod
    def from_project(cls, project: EpisodeProject) -> TranscriptVocabularyState:
        return cls(
            workspace=project.workspace_path(),
            transcripts=tuple(
                TranscriptVocabularyRow(t.track_id, t.vocabulary_revision, t.user_edited)
                for t in project.transcripts
            ),
        )


_FileSignature = tuple[int, int, int, int, int]
_CACHE_BULK_FIELDS = frozenset({"words", "utterances"})


@dataclass(frozen=True, slots=True)
class _CacheMirror:
    """What a transcript cache file was last checked against: the model state it was dumped from."""

    state: dict[str, Any]
    signature: _FileSignature | None


_SCALAR_TYPE_IDS: dict[type, int] = {type(None): 0, bool: 1, int: 2, float: 3, str: 4}
_NON_SCALAR_TYPE_ID = 255


def _bulk_signature(dicts: list[dict[str, Any]]) -> tuple[bytes, str]:
    """Type tags of every field value, plus the repr of the non-scalar ones.

    ``==`` alone treats ``0`` / ``0.0`` / ``False`` as equal though they dump differently.
    """
    values = chain.from_iterable(map(dict.values, dicts))
    tags = bytes(map(_SCALAR_TYPE_IDS.get, map(type, values), repeat(_NON_SCALAR_TYPE_ID)))
    if _NON_SCALAR_TYPE_ID not in tags:
        return tags, ""
    values = chain.from_iterable(map(dict.values, dicts))
    return tags, repr(list(compress(values, map(_NON_SCALAR_TYPE_ID.__eq__, tags))))


def _cache_state(model: Transcript | CombinedTranscript, *, detach: bool) -> dict[str, Any]:
    """Comparable view of a cached model; ``detach`` copies it so later edits cannot alias it.

    A word or utterance is snapshotted as one dict copy whose non-scalar field values are
    deep-copied, so an in-place edit of a nested value is seen. Equality is type-strict for
    scalars (``0``, ``0.0``, ``False`` differ) via ``_bulk_signature``; ``-0.0`` against
    ``0.0`` is the one pair it cannot tell apart, as ``==`` cannot. Other fields
    (``archived_words``, scalars) are deep-copied.
    """
    state: dict[str, Any] = {}
    for name, value in model.__dict__.items():
        if name in _CACHE_BULK_FIELDS:
            dicts = [dict(item.__dict__) if detach else item.__dict__ for item in value]
            signature = _bulk_signature(dicts)
            if detach and _NON_SCALAR_TYPE_ID in signature[0]:
                for fields in dicts:
                    for key, item_value in fields.items():
                        if type(item_value) not in _SCALAR_TYPE_IDS:
                            fields[key] = copy.deepcopy(item_value)
            state[name] = (dicts, signature)
        else:
            state[name] = copy.deepcopy(value) if detach else value
    return state


_VocabularyCacheKey = tuple[Path, _FileSignature, _FileSignature | None]
_VOCABULARY_CACHE: BoundedCache[_VocabularyCacheKey, TranscriptVocabularyState] = BoundedCache(16)
_SnapshotCacheKey = tuple[str, _FileSignature]
_SNAPSHOT_NORM_CACHE: BoundedCache[_SnapshotCacheKey, dict[str, Any]] = BoundedCache(4)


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
    path = saved_snapshot_path(history_index_path(project), saved.id)
    return _load_history_snapshot_validated(path, saved.snapshot_file)


def remove_saved_snapshot(project: EpisodeProject, snapshot_id: str) -> None:
    if _GENERATED_SNAPSHOT_ID.fullmatch(snapshot_id) is None:
        log.warning("Skipping unsafe saved snapshot id %r", snapshot_id)
        return
    saved_snapshot_path(history_index_path(project), snapshot_id).unlink(missing_ok=True)


def snapshot_from_project(project: EpisodeProject) -> ProjectStateSnapshot:
    """``project``'s editable state as a history snapshot (what undo/redo restores)."""
    state, transcript_hint = snapshot_editable_state_with_hint(project)
    snap = ProjectStateSnapshot.model_construct(**state)
    snap._json_normalized = True
    snap._transcript_hint = transcript_hint
    return snap


def read_history_index(index_path: Path) -> ProjectHistory | None:
    """``history/index.json`` parsed (``None``: it does not exist).

    The one parser of the index. A present but unreadable or invalid index raises
    ``ValueError`` (incl. ``pydantic.ValidationError``); each caller picks its fallback.
    """
    data = load_json_object(index_path)
    return None if data is None else ProjectHistory.model_validate(data)


def restore_history_index(index_path: Path, payload: dict[str, Any] | None) -> None:
    """Put ``history/index.json`` back to ``payload`` read earlier (``None``: it did not exist)."""
    if payload is None:
        index_path.unlink(missing_ok=True)
    else:
        write_json_atomic(index_path, payload)


def history_snapshot_ids(index_path: Path) -> set[str]:
    """Entry ids that have a snapshot file beside ``index_path``."""
    return {p.stem for p in history_snapshots_dir(index_path).glob("*.json")}


def rollback_history(
    index_path: Path, index_before: dict[str, Any] | None, new_entry_ids: Iterable[str]
) -> None:
    """Undo an uncommitted history write: restore the index, then delete the new snapshots.

    Snapshots are removed only once the index no longer lists them, so a failed restore
    raises and leaves them in place.
    """
    restore_history_index(index_path, index_before)
    for entry_id in new_entry_ids:
        history_snapshot_path(index_path, entry_id).unlink(missing_ok=True)


def history_index_to_restore(index_path: Path, fallback: ProjectHistory) -> dict[str, Any] | None:
    """``history/index.json`` as a rollback puts it back (``None``: it does not exist).

    An unreadable index falls back to ``fallback``, which the next commit writes anyway,
    so a corrupt index does not stop every mutation or long job.
    """
    try:
        return load_json_object(index_path)
    except ValueError:
        log.warning(
            "Unreadable %s; a rollback restores it from the project's history",
            index_path,
            exc_info=True,
        )
        return fallback.model_dump(mode="json")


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
    current = load_json_object(index_path)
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
    kept = {k: v for k, v in storage.items() if k != "remote" and v is not None}
    if kept.get("mode") == "copy" and kept.keys() <= _BUCKET_ONLY_STORAGE_KEYS:
        return {k: v for k, v in source.items() if k != "storage"}
    return {**source, "storage": kept}


def _normalize_snapshot_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip non-undoable fields (pipeline step, review versions, local proxy cache, bucket copies) without mutating ``raw``."""
    state = dict(raw)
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


def snapshot_json_dict(snap: ProjectStateSnapshot) -> dict[str, Any]:
    """JSON-mode dict of ``snap``; avoids re-dumping snapshots already built in JSON mode."""
    if snap._json_normalized:
        return {name: getattr(snap, name) for name in ProjectStateSnapshot.model_fields}
    return snap.model_dump(mode="json", by_alias=True)


def snapshot_json_chunks(snap: ProjectStateSnapshot) -> tuple[bytes, ...]:
    """UTF-8 JSON byte chunks for ``snap`` matching ``model_dump_json(indent=2, by_alias=True)``."""
    if not snap._json_normalized:
        return (snap.model_dump_json(indent=2, by_alias=True).encode("utf-8"),)
    return serialize_normalized_snapshot_chunks(snapshot_json_dict(snap), snap._transcript_hint)


def _load_history_snapshot_validated(path: Path, snapshot_file: str) -> ProjectStateSnapshot:
    from podcast_mcp.models.project_steps import migrate_snapshot_dict

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "timeline" not in data:
        raise ValueError(
            f"History snapshot {snapshot_file} is not v2 format (missing timeline section)."
        )
    migrate_snapshot_dict(data)
    snap = ProjectStateSnapshot.model_validate(data)
    snap._json_normalized = True
    return snap


def drop_orphaned_history(project: EpisodeProject) -> bool:
    """Reset ``project.history`` in memory when its ``history/`` folder is gone.

    Every recorded step and saved snapshot lives in files under ``history/``. When that
    folder is missing, as in a duplicate or a project file copied on its own (#6580), the
    index points at nothing, so undo and the next edit would fail on a missing file.
    Resetting to an empty history lets the next edit start a new one; nothing on disk
    changes until that edit is saved. A ``history`` link to a drive that is not mounted
    still counts as present, so a history that is only out of reach is kept. Returns
    whether the history was dropped.
    """
    history = project.history
    history_dir = project.history_dir()
    if (history.is_empty() and not history.snapshots) or os.path.lexists(history_dir):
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
    ``ProjectStore._remove_pruned_snapshots`` does.
    """
    path = project.workspace_path() / entry.snapshot_file
    return _load_history_snapshot_validated(path, entry.snapshot_file)


def read_history_snapshot_normalized(
    project: EpisodeProject, entry: HistoryEntry
) -> dict[str, Any]:
    """Normalized comparison dict for ``entry``'s snapshot on disk, cached by file stamp.

    A missing, modified, or corrupt file misses the cache and raises the same
    ``OSError`` / ``ValueError`` as :func:`read_history_snapshot`.
    """
    path = project.workspace_path() / entry.snapshot_file
    stamp = _file_signature(path)
    cache_key = (str(path.resolve()), stamp)
    cached = _SNAPSHOT_NORM_CACHE.get(cache_key)
    if cached is not None:
        return cached
    snap = _load_history_snapshot_validated(path, entry.snapshot_file)
    normalized = _normalize_snapshot_dict(snapshot_json_dict(snap))
    try:
        if _file_signature(path) == stamp:
            _SNAPSHOT_NORM_CACHE.put(cache_key, normalized)
    except OSError:
        pass
    return normalized


def cache_written_history_snapshot(path: Path, snapshot: ProjectStateSnapshot) -> None:
    """Remember a freshly written snapshot file's normalized state under its disk stamp."""
    try:
        stamp = _file_signature(path)
    except OSError:
        return
    _SNAPSHOT_NORM_CACHE.put(
        (str(path.resolve()), stamp),
        _normalize_snapshot_dict(snapshot_json_dict(snapshot)),
    )


def history_snapshot_matches(
    project: EpisodeProject, entry: HistoryEntry, snapshot: ProjectStateSnapshot
) -> bool:
    """Whether ``entry``'s snapshot file on disk holds the same undoable state as ``snapshot``."""
    return read_history_snapshot_normalized(project, entry) == _normalize_snapshot_dict(
        snapshot_json_dict(snapshot)
    )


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
    the publication order in docs/history.md: a snapshot is written before the atomic
    ``index.json`` replace that lists it, and only a locked commit prunes one. An unlocked
    caller outside that order can see a pruned current snapshot as unreadable.
    """
    if not 0 <= history.cursor < len(history.entries):
        return HistoryMatch.NO_CURRENT_ENTRY
    entry = history.entries[history.cursor]
    try:
        saved = read_history_snapshot_normalized(project, entry)
    except (OSError, ValueError):  # ValueError includes pydantic.ValidationError
        log.warning(
            "History snapshot %s is missing or unreadable", entry.snapshot_file, exc_info=True
        )
        return HistoryMatch.SNAPSHOT_UNREADABLE
    if saved == _normalize_snapshot_dict(snapshot_editable_state(project, mode="json")):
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
        self._cache_mirror: dict[Path, _CacheMirror] = {}

    def load(self) -> EpisodeProject:
        if not self.project_path.is_file():
            raise project_not_found(self.project_path)
        with operation(self.project_path.parent):
            project = load_project(self.project_path)
            self.adopt_history_index(project)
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
            self._mirror_transcript_cache(project)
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
        index_path = history_index_path(project)
        snapshots_dir = history_snapshots_dir(index_path).resolve()
        if snapshots_dir != project.workspace_path() / "history" / "snapshots":
            log.warning(
                "Skipping pruned history snapshots outside project workspace: %s", snapshots_dir
            )
            return
        for entry_id in pruned_ids:
            if _GENERATED_SNAPSHOT_ID.fullmatch(entry_id) is None:
                log.warning("Skipping unsafe pruned history snapshot id %r", entry_id)
                continue
            path = history_snapshot_path(index_path, entry_id)
            if path.resolve().parent != snapshots_dir:
                log.warning("Skipping pruned history snapshot outside %s: %s", snapshots_dir, path)
                continue
            path.unlink(missing_ok=True)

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

        A history whose ``history/`` folder is missing (a duplicate or a project file
        moved without it, #6580) is dropped first, so the next edit starts a new one.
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
            index_path.parent.mkdir(parents=True, exist_ok=True)
            desired = project.history.model_dump(mode="json")
            try:
                current = load_json_object(index_path)
            except ValueError:
                current = None
            if current != desired:
                write_json_atomic(index_path, desired)

    @staticmethod
    def _write_cache_if_changed(path: Path, content: bytes) -> None:
        try:
            if path.read_bytes() == content:
                return
        except FileNotFoundError:
            pass
        # creation_mode 0o666 keeps the umask-governed mode Path.write_bytes created.
        atomic_write(path, lambda handle: handle.write(content), creation_mode=0o666)

    @staticmethod
    def _transcript_cache_sources(
        project: EpisodeProject,
    ) -> dict[Path, Transcript | CombinedTranscript]:
        directory = project.transcripts_dir()
        sources: dict[Path, Transcript | CombinedTranscript] = {}
        combined = project.transcript_data.combined
        if combined is not None:
            sources[directory / "combined.json"] = combined
        for transcript in project.transcript_data.per_track:
            if transcript.words:
                sources[directory / f"{transcript.track_id}.json"] = transcript
        return sources

    @staticmethod
    def _cache_signature(path: Path) -> _FileSignature | None:
        try:
            return _file_signature(path)
        except OSError:
            return None

    def _mirror_transcript_cache(self, project: EpisodeProject) -> None:
        """Write-through optional caches; canonical data lives in episode.sharecut."""
        mirrored: dict[Path, _CacheMirror] = {}
        for path, model in self._transcript_cache_sources(project).items():
            entry = self._cache_mirror.get(path)
            if (
                entry is not None
                and entry.signature is not None
                and entry.signature == self._cache_signature(path)
                and _cache_state(model, detach=False) == entry.state
            ):
                mirrored[path] = entry
                continue
            state = _cache_state(model, detach=True)
            self._write_cache_if_changed(
                path, model.model_dump_json(indent=2, by_alias=True).encode("utf-8")
            )
            mirrored[path] = _CacheMirror(state, self._cache_signature(path))
        self._cache_mirror = mirrored

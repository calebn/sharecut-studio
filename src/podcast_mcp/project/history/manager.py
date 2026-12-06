from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal

from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.history import (
    HistoryEntry,
    HistoryNavigation,
    ProjectHistory,
    ProjectStateSnapshot,
    StepOwners,
)
from podcast_mcp.models.project_format import apply_editable_snapshot, write_json_chunks_atomic
from podcast_mcp.project.history.author import current_history_author
from podcast_mcp.project.store import (
    ProjectStore,
    cache_written_history_snapshot,
    history_index_path,
    history_snapshot_matches,
    history_snapshot_path,
    read_history_snapshot,
    snapshot_from_project,
    snapshot_json_chunks,
    snapshots_equal,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.project_state import project_commit_lock

EDITABLE_FIELDS: tuple[str, ...] = tuple(ProjectStateSnapshot.model_fields.keys())


def apply_snapshot_to_project(
    project: EpisodeProject,
    snapshot: ProjectStateSnapshot,
    *,
    keep_review_versions: bool = False,
) -> None:
    apply_editable_snapshot(
        project, snapshot.model_dump(), keep_review_versions=keep_review_versions
    )


def write_snapshot(project: EpisodeProject, snapshot: ProjectStateSnapshot, entry_id: str) -> str:
    """Write ``snapshot`` as history entry ``entry_id``; return its workspace-relative path."""
    path = history_snapshot_path(history_index_path(project), entry_id)
    rel = path.relative_to(project.workspace_path()).as_posix()
    # creation_mode 0o666 keeps the umask-governed mode Path.write_text created.
    write_json_chunks_atomic(path, snapshot_json_chunks(snapshot), creation_mode=0o666)
    return rel


HISTORY_STALE_CODE = "history_stale"


class StaleHistoryError(CodedError, ValueError):
    """An undo or redo named the head entry it expected, and history has moved since."""

    code = HISTORY_STALE_CODE

    def __init__(self, action: Literal["undo", "redo"]) -> None:
        done = {"undo": "undone", "redo": "redone"}[action]
        super().__init__(
            f"Did not {action}: the project changed after this {action} was requested, "
            f"so nothing was {done}. Review the latest change, then {action} again "
            "if you still mean to."
        )


def _require_head(
    history: ProjectHistory, action: Literal["undo", "redo"], expected_head_id: str | None
) -> None:
    """Refuse unless the head is ``expected_head_id``. ``None`` means the caller asked for
    an unguarded move (MCP/CLI "undo the latest"); a caller that saw an empty history sends
    ``HISTORY_ROOT_ID``, which is checked like any entry id."""
    if expected_head_id is not None and history.head_id() != expected_head_id:
        raise StaleHistoryError(action)


def _behind_render_only(history: ProjectHistory, expected_head_id: str | None) -> bool:
    """Whether only preview renders were recorded after ``expected_head_id``.

    A preview render lands in history a while after the edit that caused it, so an undo
    that targets the edit (a toast's Undo) would otherwise refuse as "the project changed".
    A render adds no edit of its own, so stepping back from the edit is what the caller meant."""
    if expected_head_id is None or history.head_id() == expected_head_id:
        return False
    ids = [entry.id for entry in history.entries]
    if expected_head_id not in ids:
        return False
    index = ids.index(expected_head_id)
    if history.cursor != len(ids) - 1:
        return False
    return all(entry.operation == "render_preview" for entry in history.entries[index + 1 :])


@dataclass
class HistoryStatus:
    cursor: int
    total: int
    can_undo: bool
    can_redo: bool
    current_label: str | None
    head_id: str


class HistoryManager:
    def __init__(self, store: ProjectStore) -> None:
        self._store = store
        self.project_path = store.project_path

    def _load_index(self, project: EpisodeProject) -> ProjectHistory:
        self._store.adopt_history_index(project)
        return project.history

    def _save_index(self, project: EpisodeProject) -> None:
        history = self._load_index(project)
        index_path = history_index_path(project)
        index_path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(index_path, history.model_dump(mode="json"))

    def _read_snapshot(
        self,
        project: EpisodeProject,
        entry: HistoryEntry,
    ) -> ProjectStateSnapshot:
        return read_history_snapshot(project, entry)

    def _navigation(self, project: EpisodeProject, history: ProjectHistory) -> HistoryNavigation:
        snapshots: dict[int, ProjectStateSnapshot] = {}

        def snapshot(index: int) -> ProjectStateSnapshot:
            if index not in snapshots:
                snapshots[index] = self._read_snapshot(project, history.entries[index])
            return snapshots[index]

        def legacy_publication(index: int) -> bool:
            entry = history.entries[index]
            if entry.operation is not None or entry.label != "after publish review version":
                return False
            # Old publications used this label. Only skip one whose saved edit state
            # matches its predecessor; keep unverified rows reachable as normal steps.
            try:
                return snapshots_equal(snapshot(index - 1), snapshot(index))
            except (OSError, ValueError):
                return False

        return history.navigation(legacy_publication)

    def record(
        self,
        project: EpisodeProject,
        label: str,
        *,
        force: bool = False,
        operation: str | None = None,
        params: dict[str, Any] | None = None,
        snapshot: ProjectStateSnapshot | None = None,
    ) -> HistoryEntry:
        with project_commit_lock(project):
            return self._record_locked(
                project, label, force=force, operation=operation, params=params, snapshot=snapshot
            )

    def apply_undo(
        self,
        project: EpisodeProject,
        *,
        expected_head_id: str | None = None,
        guest: str | None = None,
    ) -> HistoryStatus:
        """Step back one edit in memory and the history index; with ``expected_head_id``, only
        while that entry is the head. A ``guest`` (their ``share:<id>``) may take back only a
        step they wrote (``nothing_of_yours_to_undo``). Does not commit:
        ``ProjectWorkspace.undo`` or the caller does."""
        with project_commit_lock(project):
            return self._undo_locked(project, expected_head_id, guest)

    def apply_redo(
        self,
        project: EpisodeProject,
        *,
        expected_head_id: str | None = None,
        guest: str | None = None,
    ) -> HistoryStatus:
        """Step forward past legacy publish-only entries; with ``expected_head_id``, only
        while that entry is the head. A ``guest`` may bring back only a step they undid
        (``nothing_of_yours_to_redo``). Does not commit."""
        with project_commit_lock(project):
            return self._redo_locked(project, expected_head_id, guest)

    def apply_goto(self, project: EpisodeProject, index: int) -> HistoryStatus:
        """Move the cursor to ``index`` in memory and the history index. Does not commit."""
        with project_commit_lock(project):
            return self._goto_locked(project, index)

    # record/apply_undo/apply_redo/apply_goto above take project_commit_lock; each ``_X_locked``
    # body runs while that lock is held. Call the public methods, not these. The apply_* moves
    # never commit the project file: ProjectWorkspace.undo/redo/goto (or the caller) does.
    def _record_locked(
        self,
        project: EpisodeProject,
        label: str,
        *,
        force: bool = False,
        operation: str | None = None,
        params: dict[str, Any] | None = None,
        snapshot: ProjectStateSnapshot | None = None,
    ) -> HistoryEntry:
        history = self._load_index(project)
        snap = snapshot if snapshot is not None else snapshot_from_project(project)

        if (
            not force
            and history.cursor >= 0
            and history.entries
            and history_snapshot_matches(project, history.entries[history.cursor], snap)
        ):
            return history.entries[history.cursor]

        entry_id = uuid.uuid4().hex[:12]
        rel = write_snapshot(project, snap, entry_id)
        cache_written_history_snapshot(
            history_snapshot_path(history_index_path(project), entry_id), snap
        )
        entry = HistoryEntry(
            id=entry_id,
            label=label,
            snapshot_file=rel,
            operation=operation,
            params=params,
            author=current_history_author(),
        )

        if history.cursor < len(history.entries) - 1:
            history.entries = history.entries[: history.cursor + 1]

        history.entries.append(entry)
        history.cursor = len(history.entries) - 1
        project.history = history
        self._save_index(project)
        return entry

    def _undo_locked(
        self, project: EpisodeProject, expected_head_id: str | None, guest: str | None
    ) -> HistoryStatus:
        history = self._load_index(project)
        if not _behind_render_only(history, expected_head_id):
            _require_head(history, "undo", expected_head_id)
        origin = self._navigation(project, history).undo_origin
        if origin is None:
            raise CodedValueError("Nothing to undo", code="nothing_to_undo")
        taken_back = history.entries[origin]
        if guest is not None and taken_back.author != guest:
            raise CodedValueError("Nothing of yours to undo", code="nothing_of_yours_to_undo")
        entry = history.entries[origin - 1]
        apply_snapshot_to_project(
            project, self._read_snapshot(project, entry), keep_review_versions=True
        )
        taken_back.undone_by = guest or current_history_author()
        history.cursor = origin - 1
        project.history = history
        self._save_index(project)
        return self.status(project)

    def _redo_locked(
        self, project: EpisodeProject, expected_head_id: str | None, guest: str | None
    ) -> HistoryStatus:
        history = self._load_index(project)
        _require_head(history, "redo", expected_head_id)
        navigation = self._navigation(project, history)
        if navigation.redo_index is None:
            raise CodedValueError("Nothing to redo", code="nothing_to_redo")
        if guest is not None and history.step_owners(navigation).redo != guest:
            raise CodedValueError("Nothing of yours to redo", code="nothing_of_yours_to_redo")
        entry = history.entries[navigation.redo_index]
        apply_snapshot_to_project(
            project, self._read_snapshot(project, entry), keep_review_versions=True
        )
        history.cursor = navigation.redo_index
        project.history = history
        self._save_index(project)
        return self.status(project)

    def _goto_locked(self, project: EpisodeProject, index: int) -> HistoryStatus:
        history = self._load_index(project)
        if index < 0 or index >= len(history.entries):
            raise ValueError(f"History index out of range: {index}")
        history.cursor = index
        entry = history.entries[history.cursor]
        apply_snapshot_to_project(
            project, self._read_snapshot(project, entry), keep_review_versions=True
        )
        project.history = history
        self._save_index(project)
        return self.status(project)

    def entry_moved(
        self, project: EpisodeProject, action: Literal["undo", "redo", "goto"]
    ) -> HistoryEntry | None:
        """The entry the next ``action`` takes back or brings back; a goto names none."""
        if action == "goto":
            return None
        history = self._load_index(project)
        navigation = self._navigation(project, history)
        index = navigation.undo_origin if action == "undo" else navigation.redo_index
        return history.entries[index] if index is not None else None

    def step_owners(self, project: EpisodeProject) -> StepOwners:
        """Guest ownership for the next moves in the already loaded history."""
        history = project.history
        return history.step_owners(self._navigation(project, history))

    def tip_entry_index(self, project: EpisodeProject, operation: str) -> int | None:
        """Index of the newest ``operation`` entry when the cursor sits at the tip and only
        preview renders follow it, else None (the caller's change is not the latest edit)."""
        history = self._load_index(project)
        if history.cursor != len(history.entries) - 1:
            return None
        for index in range(len(history.entries) - 1, -1, -1):
            entry = history.entries[index]
            if entry.operation == operation:
                return index
            if entry.operation != "render_preview":
                return None
        return None

    def entry(self, project: EpisodeProject, index: int) -> HistoryEntry:
        return self._load_index(project).entries[index]

    def status(self, project: EpisodeProject) -> HistoryStatus:
        history = self._load_index(project)
        navigation = self._navigation(project, history)
        label = None
        if 0 <= history.cursor < len(history.entries):
            label = history.entries[history.cursor].label
        return HistoryStatus(
            cursor=history.cursor,
            total=len(history.entries),
            can_undo=navigation.undo_origin is not None,
            can_redo=navigation.redo_index is not None,
            current_label=label,
            head_id=history.head_id(),
        )

    def list_entries(self, project: EpisodeProject) -> list[HistoryEntry]:
        return list(self._load_index(project).entries)

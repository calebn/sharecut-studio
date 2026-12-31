from __future__ import annotations

import logging
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from podcast_mcp.edits.camera_drop import leave_out_gone_video
from podcast_mcp.edits.timeline_moves import take_for_history
from podcast_mcp.models.actor import link_writer
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.history import (
    LEFT_OUT_PARAM,
    LINK_WRITER_PARAM,
    MERGED_HISTORY_LABEL,
    OWN_STEPS,
    RUN_REVIEW_OPERATION,
    HistoryEntry,
    HistoryNavigation,
    ProjectHistory,
    ProjectStateSnapshot,
    SavedSnapshot,
    StepOwners,
)
from podcast_mcp.models.project_format import apply_editable_snapshot, history_json_dict
from podcast_mcp.project.history.author import current_history_author
from podcast_mcp.project.history.moves import with_moves
from podcast_mcp.project.history.setup_steps import setup_operation
from podcast_mcp.project.history.unstepped_facts import (
    bring_back_exported_clips,
    carry_exported_clips,
    exported_clips,
    keeping_unstepped_facts,
    note_exported_clips,
    only_kept_facts,
    operation_of_unrecorded_state,
)
from podcast_mcp.project.object_store import MemoryObjects, ObjectUnavailableError
from podcast_mcp.project.snapshot_objects import publish_snapshot
from podcast_mcp.project.store import (
    HISTORY_ENTRY_LIMIT,
    ProjectStore,
    history_index_path,
    history_snapshot_matches,
    history_snapshot_path,
    read_history_snapshot,
    read_saved_snapshot,
    remember_history_snapshot,
    remove_saved_snapshot,
    saved_snapshot_path,
    snapshot_from_project,
    snapshots_equal,
    write_history_index,
)
from podcast_mcp.project.transcript_objects import referenced_objects
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.project_state import project_commit_lock

log = logging.getLogger(__name__)

EDITABLE_FIELDS: tuple[str, ...] = tuple(ProjectStateSnapshot.model_fields.keys())


# A history entry's param: the gone camera files the last move to it left out.


def apply_snapshot_to_project(
    project: EpisodeProject,
    snapshot: ProjectStateSnapshot,
    *,
    keep_review_versions: bool = False,
    only_leave_out: set[str] | None = None,
) -> set[str]:
    """Restore *snapshot* onto *project*.

    ``keep_review_versions`` marks a history move, which keeps the facts saved without a
    step and leaves out guest camera files that are gone.
    """
    held = {source.path for source in project.sources}
    with keeping_unstepped_facts(project) if keep_review_versions else nullcontext():
        apply_editable_snapshot(
            project,
            snapshot.model_dump(),
            snapshot.object_reader() or MemoryObjects(),
            keep_review_versions=keep_review_versions,
        )
    if not keep_review_versions:
        return set()
    return leave_out_gone_video(project, held, only_leave_out)


def write_snapshot(project: EpisodeProject, snapshot: ProjectStateSnapshot, entry_id: str) -> str:
    """Write ``snapshot`` as history entry ``entry_id``; return its workspace-relative path."""
    path = history_snapshot_path(history_index_path(project), entry_id)
    rel = path.relative_to(project.workspace_path()).as_posix()
    publish_snapshot(project.workspace_path(), path, snapshot)
    return rel


HISTORY_STALE_CODE = "history_stale"
RESTORE_OPERATION = "restore_history"
START_TITLE = "the start of the episode"
SNAPSHOT_NAME_MAX = 80
SNAPSHOT_UNDELETE_WINDOW = timedelta(minutes=10)

HistoryAction = Literal["undo", "redo", "go back"]


class StaleHistoryError(CodedError, ValueError):
    """An undo or redo named the head entry it expected, and history has moved since."""

    code = HISTORY_STALE_CODE

    def __init__(self, action: HistoryAction) -> None:
        done = {"undo": "undone", "redo": "redone", "go back": "changed"}[action]
        super().__init__(
            f"Did not {action}: the project changed after this {action} was requested, "
            f"so nothing was {done}. Review the latest change, then {action} again "
            "if you still mean to."
        )


@dataclass(frozen=True)
class HistoryTarget:
    snapshot: ProjectStateSnapshot
    label: str
    operation: str | None
    params: dict[str, Any]
    created_at: str
    entry_id: str | None = None
    saved: SavedSnapshot | None = None


def snapshot_name(name: str) -> str:
    trimmed = " ".join(name.split())
    if not trimmed or len(trimmed) > SNAPSHOT_NAME_MAX:
        raise CodedValueError(
            f"A snapshot name needs 1 to {SNAPSHOT_NAME_MAX} characters.",
            code="snapshot_name_invalid",
        )
    return trimmed


def _live_snapshots(history: ProjectHistory) -> list[SavedSnapshot]:
    return [saved for saved in history.snapshots if saved.deleted_at is None]


def _require_unique_name(history: ProjectHistory, name: str, *, keep: str | None = None) -> None:
    folded = name.casefold()
    if any(s.name.casefold() == folded and s.id != keep for s in _live_snapshots(history)):
        raise CodedValueError(
            f'A snapshot is already named "{name}". Choose another name.',
            code="snapshot_name_taken",
        )


def require_head(
    history: ProjectHistory, action: HistoryAction, expected_head_id: str | None
) -> None:
    """Refuse unless the head is ``expected_head_id``. ``None`` means the caller asked for
    an unguarded move (MCP/CLI "undo the latest"); a caller that saw an empty history sends
    ``HISTORY_ROOT_ID``, which is checked like any entry id."""
    if expected_head_id is not None and history.head_id() != expected_head_id:
        raise StaleHistoryError(action)


def require_edit_head(
    history: ProjectHistory, action: HistoryAction, expected_head_id: str | None
) -> None:
    if not _behind_render_only(history, expected_head_id):
        require_head(history, action, expected_head_id)


def _behind_render_only(history: ProjectHistory, expected_head_id: str | None) -> bool:
    """Whether only the app's own steps were recorded after ``expected_head_id``.

    A preview render lands in history a while after the edit that caused it, so an undo
    that targets the edit (a toast's Undo) would otherwise refuse as "the project changed".
    It adds no edit of its own, and neither does what an export noted down, so stepping back from the edit is what the caller meant."""
    if expected_head_id is None or history.head_id() == expected_head_id:
        return False
    ids = [entry.id for entry in history.entries]
    if expected_head_id not in ids:
        return False
    index = ids.index(expected_head_id)
    if history.cursor != len(ids) - 1:
        return False
    return all(entry.operation in OWN_STEPS for entry in history.entries[index + 1 :])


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
        if self._store.index_writes_deferred:
            return
        history = self._load_index(project)
        index_path = history_index_path(project)
        write_history_index(index_path, history_json_dict(history), history)

    def _write_snapshot(
        self, project: EpisodeProject, snapshot: ProjectStateSnapshot, entry_id: str
    ) -> str:
        return write_snapshot(project, snapshot, entry_id)

    def _read_snapshot(
        self,
        project: EpisodeProject,
        entry: HistoryEntry,
    ) -> ProjectStateSnapshot:
        return read_history_snapshot(project, entry)

    def _read_step(self, project: EpisodeProject, entry: HistoryEntry) -> ProjectStateSnapshot:
        """``entry``'s snapshot for an undo, redo or jump, refused in words when it is gone.

        A copied or synced ``history/`` folder can lack some snapshot files (#6580). The move
        is refused with ``history_step_missing`` and nothing changes.
        """
        try:
            return self._read_snapshot(project, entry)
        except (OSError, ValueError) as exc:  # ValueError includes pydantic.ValidationError
            raise _step_missing(entry) from exc

    def require_step(self, project: EpisodeProject, entry: HistoryEntry) -> None:
        """Refuse, before anything moves, a step whose snapshot file or words are gone."""
        snapshot = self._read_step(project, entry)
        reader = snapshot.object_reader() or MemoryObjects()
        try:
            for sha256 in referenced_objects({"transcripts": snapshot.transcripts}):
                reader.get(sha256)
        except ObjectUnavailableError as exc:
            raise _step_missing(entry) from exc

    def _head_matches(
        self, project: EpisodeProject, history: ProjectHistory, snap: ProjectStateSnapshot
    ) -> bool:
        """Whether ``snap`` repeats the current step; a missing head file never does (#6580).

        A step also repeats when it differs only by camera files a move left out as gone.
        """
        if history.cursor < 0 or not history.entries:
            return False
        head = history.entries[history.cursor]
        try:
            if history_snapshot_matches(project, head, snap):
                return True
            left_out = (head.params or {}).get(LEFT_OUT_PARAM)
            if not left_out:
                return False
            restored = project.model_copy(deep=True)
            apply_snapshot_to_project(
                restored,
                read_history_snapshot(project, head),
                keep_review_versions=True,
                only_leave_out=set(left_out),
            )
        except (OSError, ValueError):
            return False
        return snapshots_equal(snapshot_from_project(restored), snap)

    def _move_to(
        self,
        project: EpisodeProject,
        history: ProjectHistory,
        index: int,
        *,
        left_from: int | None = None,
    ) -> None:
        """Put step ``index`` in ``project`` and the cursor on it. The steps from ``left_from``
        (else the cursor) up to the cursor keep the files of their exported clips."""
        entries = history.entries
        clips = exported_clips(project)
        start = history.cursor if left_from is None else left_from
        self._restore(project, entries[index])
        note_exported_clips(entries, entries[max(0, start) : history.cursor + 1], clips)
        bring_back_exported_clips(project, entries, entries[index])
        history.cursor = index
        project.history = history

    def _restore(self, project: EpisodeProject, entry: HistoryEntry) -> None:
        """Apply ``entry``'s snapshot. A blob that vanished since the read gets one fresh read.

        A step whose words are gone from ``objects/`` is refused like a missing snapshot file.
        The step notes the gone camera files the move left out of it (see ``_head_matches``).
        """
        try:
            out = apply_snapshot_to_project(
                project, self._read_step(project, entry), keep_review_versions=True
            )
        except ObjectUnavailableError:
            try:
                out = apply_snapshot_to_project(
                    project, self._read_step(project, entry), keep_review_versions=True
                )
            except ObjectUnavailableError as exc:
                raise _step_missing(entry) from exc
        params = dict(entry.params or {})
        if params.pop(LEFT_OUT_PARAM, None) is None and not out:
            return
        if out:
            params[LEFT_OUT_PARAM] = sorted(out)
        entry.params = params or None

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
        ``ProjectWorkspace.undo`` or the caller does.

        The head is compared against ``project``'s own history, so a head another writer moved
        is refused only when the caller reloaded under the commit lock, as
        ``ProjectWorkspace.undo`` does."""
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

        moves = take_for_history(project)
        if not force and self._head_matches(project, history, snap):
            return history.entries[history.cursor]
        found = label.startswith("before ") or label == MERGED_HISTORY_LABEL
        if history.cursor >= 0:
            head = history.entries[history.cursor]
            undone = history.cursor < len(history.entries) - 1
            if operation is None and found:
                operation = operation_of_unrecorded_state(project, head, snap)
            operation = setup_operation(project, head, snap, operation)
            if (
                undone
                and not force
                and (operation == RUN_REVIEW_OPERATION or only_kept_facts(project, head, snap))
            ):
                return head  # so what was undone can still be redone

        entry_id = uuid.uuid4().hex[:12]
        if (writer := link_writer()) is not None:
            params = {**(params or {}), LINK_WRITER_PARAM: writer}
        rel = self._write_snapshot(project, snap, entry_id)
        remember_history_snapshot(project, rel, snap)
        entry = HistoryEntry(
            id=entry_id,
            label=label,
            snapshot_file=rel,
            operation=operation,
            params=with_moves(params, moves, history.entries[history.cursor + 1 :]),
            author=current_history_author(),
        )

        if history.cursor < len(history.entries) - 1:
            if history.cursor >= 0:
                carry_exported_clips(history.entries, history.entries[history.cursor])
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
        require_edit_head(history, "undo", expected_head_id)
        origin = self._navigation(project, history).undo_origin
        if origin is None:
            raise CodedValueError("Nothing to undo", code="nothing_to_undo")
        taken_back = history.entries[origin]
        if guest is not None and taken_back.author != guest:
            raise CodedValueError("Nothing of yours to undo", code="nothing_of_yours_to_undo")
        self._move_to(project, history, origin - 1, left_from=origin)
        taken_back.undone_by = guest or current_history_author()
        self._save_index(project)
        return self.status(project)

    def _redo_locked(
        self, project: EpisodeProject, expected_head_id: str | None, guest: str | None
    ) -> HistoryStatus:
        history = self._load_index(project)
        require_head(history, "redo", expected_head_id)
        navigation = self._navigation(project, history)
        if navigation.redo_index is None:
            raise CodedValueError("Nothing to redo", code="nothing_to_redo")
        if guest is not None and history.step_owners(navigation).redo != guest:
            raise CodedValueError("Nothing of yours to redo", code="nothing_of_yours_to_redo")
        self._move_to(project, history, navigation.redo_index)
        self._save_index(project)
        return self.status(project)

    def _goto_locked(self, project: EpisodeProject, index: int) -> HistoryStatus:
        history = self._load_index(project)
        if index < 0 or index >= len(history.entries):
            raise ValueError(f"History index out of range: {index}")
        # Restore first: a refused jump leaves the cursor where it was (#6580).
        self._move_to(project, history, index)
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

    def list_snapshots(self, project: EpisodeProject) -> list[SavedSnapshot]:
        return _live_snapshots(self._load_index(project))

    def find_snapshot(self, project: EpisodeProject, snapshot_id: str) -> SavedSnapshot:
        for saved in self._load_index(project).snapshots:
            if saved.id == snapshot_id:
                return saved
        raise CodedValueError("That snapshot is gone.", code="snapshot_not_found")

    def snapshot_named(self, project: EpisodeProject, name: str) -> SavedSnapshot:
        folded = " ".join(name.split()).casefold()
        for saved in _live_snapshots(self._load_index(project)):
            if saved.name.casefold() == folded:
                return saved
        raise CodedValueError(f'No snapshot is named "{name}".', code="snapshot_not_found")

    def target(
        self, project: EpisodeProject, *, entry_id: str | None, snapshot_id: str | None
    ) -> HistoryTarget:
        if snapshot_id is not None:
            saved = self._live(project, snapshot_id)
            try:
                snapshot = read_saved_snapshot(project, saved)
            except (OSError, ValueError) as exc:
                raise CodedValueError(
                    f'The file of snapshot "{saved.name}" is missing or unreadable.',
                    code="snapshot_not_found",
                ) from exc
            return HistoryTarget(
                snapshot=snapshot,
                label=saved.name,
                operation=None,
                params={},
                created_at=saved.created_at,
                saved=saved,
            )
        entries = self._load_index(project).entries
        for index, entry in enumerate(entries):
            if entry.id == entry_id:
                try:
                    snapshot = self._read_snapshot(project, entry)
                except (OSError, ValueError) as exc:
                    raise CodedValueError(
                        "That step's saved state is missing or unreadable.",
                        code="history_entry_not_found",
                    ) from exc
                return HistoryTarget(
                    snapshot=snapshot,
                    label=_target_label(entries, index),
                    operation=entry.operation,
                    params=dict(entry.asked or {}),
                    created_at=entry.created_at,
                    entry_id=entry.id,
                )
        raise CodedValueError("That step is no longer in History.", code="history_entry_not_found")

    def undone_steps(self, project: EpisodeProject) -> int:
        history = self._load_index(project)
        return sum(
            1
            for entry in history.entries[history.cursor + 1 :]
            if entry.operation not in OWN_STEPS and not entry.label.startswith("before ")
        )

    def save_snapshot(
        self,
        project: EpisodeProject,
        name: str,
        snapshot: ProjectStateSnapshot,
        entry_id: str | None = None,
    ) -> tuple[SavedSnapshot, list[str]]:
        with project_commit_lock(project):
            history = self._load_index(project)
            clean = snapshot_name(name)
            expired = self._purge_deleted(history)
            _require_unique_name(history, clean)
            snapshot_id = uuid.uuid4().hex[:12]
            path = saved_snapshot_path(history_index_path(project), snapshot_id)
            publish_snapshot(project.workspace_path(), path, snapshot)
            saved = SavedSnapshot(
                id=snapshot_id,
                name=clean,
                author=current_history_author(),
                entry_id=entry_id or history.head_id(),
                snapshot_file=path.relative_to(project.workspace_path()).as_posix(),
            )
            history.snapshots.append(saved)
            project.history = history
            self._save_index(project)
            return saved, expired

    def remove_saved_files(self, project: EpisodeProject, snapshot_ids: list[str]) -> None:
        for gone in snapshot_ids:
            remove_saved_snapshot(project, gone)

    def rename_snapshot(
        self, project: EpisodeProject, snapshot_id: str, name: str
    ) -> SavedSnapshot:
        with project_commit_lock(project):
            history = self._load_index(project)
            clean = snapshot_name(name)
            saved = self._live(project, snapshot_id)
            _require_unique_name(history, clean, keep=saved.id)
            saved.name = clean
            self._save_index(project)
            return saved

    def delete_snapshot(self, project: EpisodeProject, snapshot_id: str) -> SavedSnapshot:
        with project_commit_lock(project):
            saved = self._live(project, snapshot_id)
            saved.deleted_at = datetime.now(UTC).isoformat()
            self._save_index(project)
            return saved

    def undelete_snapshot(self, project: EpisodeProject, snapshot_id: str) -> SavedSnapshot:
        with project_commit_lock(project):
            history = self._load_index(project)
            saved = self.find_snapshot(project, snapshot_id)
            if saved.deleted_at is not None:
                if _expired(saved.deleted_at):
                    raise CodedValueError("That snapshot is gone.", code="snapshot_not_found")
                _require_unique_name(history, saved.name, keep=saved.id)
                saved.deleted_at = None
                self._save_index(project)
            return saved

    def _live(self, project: EpisodeProject, snapshot_id: str) -> SavedSnapshot:
        saved = self.find_snapshot(project, snapshot_id)
        if saved.deleted_at is not None:
            raise CodedValueError("That snapshot is gone.", code="snapshot_not_found")
        return saved

    def _purge_deleted(self, history: ProjectHistory) -> list[str]:
        expired = [
            saved.id
            for saved in history.snapshots
            if saved.deleted_at is not None and _expired(saved.deleted_at)
        ]
        history.snapshots = [saved for saved in history.snapshots if saved.id not in expired]
        return expired


def _step_missing(entry: HistoryEntry) -> CodedValueError:
    log.warning("History snapshot %s is missing or unreadable", entry.snapshot_file)
    return CodedValueError(
        "History can't use that step because its saved state is missing.",
        code="history_step_missing",
    )


def _expired(deleted_at: str) -> bool:
    return datetime.fromisoformat(deleted_at) < datetime.now(UTC) - SNAPSHOT_UNDELETE_WINDOW


def _target_label(entries: list[HistoryEntry], index: int) -> str:
    label = entries[index].label
    if not label.startswith("before "):
        return label.removeprefix("after ")
    if index == 0 and len(entries) < HISTORY_ENTRY_LIMIT:
        return START_TITLE
    return label

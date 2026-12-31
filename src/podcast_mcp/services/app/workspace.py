from __future__ import annotations

import errno
import logging
import os
import threading
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, TypeVar

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.timeline_moves import keep_for_history, take_for_history
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.document_sync import SavedDocumentCommand
from podcast_mcp.models.episode import (
    EPISODE_PROJECT_FILENAME,
    EpisodeProject,
    project_file_path,
    project_not_found,
)
from podcast_mcp.models.history import HISTORY_ROOT_ID, MERGED_HISTORY_LABEL, ProjectHistory
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.pipeline.run_dependencies import DependencyFacet, changed_project_facets
from podcast_mcp.project.history import HistoryManager, HistoryStatus, run_mutation
from podcast_mcp.project.history.author import (
    SYSTEM_AUTHOR,
    history_author,
    share_history_author,
)
from podcast_mcp.project.history.moves import joined_moves
from podcast_mcp.project.history.rollback import (
    HistoryRollbackPolicy,
    RollbackOutcome,
    rolled_back_on_failure,
    take_history_checkpoint,
)
from podcast_mcp.project.io import (
    RETIRED_PROJECT_FILENAME,
    adopt_retired_entry_file,
    ensure_utf8_path,
    open_project,
    resolve_project_path,
)
from podcast_mcp.project.merge import (
    HISTORY_LINEAGE_CONFLICT,
    RERUN_ADVICE,
    ConflictAdvice,
    ProjectMergeConflict,
    adopt_project_state,
    descends_from_base,
    history_moved_by_undo_or_redo,
    merged_project,
    project_merge_data,
)
from podcast_mcp.project.store import (
    ProjectStore,
)
from podcast_mcp.services.app.workspace_quiescence import get_quiescence_coordinator
from podcast_mcp.util.atomic_file import holds_episode_files
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.keyed_lock import KeyedLocks
from podcast_mcp.util.project_state import (
    FileRevision,
    file_revision,
    project_commit_lock,
    project_state_lock,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef, creation, operation, project_ref

T = TypeVar("T")

log = logging.getLogger(__name__)


def _read_in_place(project_path: Path | str) -> Path:
    """The file that holds the project: the entry file, else the retired one. Never renames."""
    entry = resolve_project_path(project_path)
    if entry.name == EPISODE_PROJECT_FILENAME and not entry.exists():
        retired = entry.with_name(RETIRED_PROJECT_FILENAME)
        if retired.is_file():
            return retired
    return entry


def resolve_workspace_dir(requested: Path | str) -> Path:
    """The absolute, resolved folder for a requested workspace, or ``project_path_invalid``.

    ``~`` is expanded first. A relative folder is refused rather than read against the
    working directory, and each way the expansion or resolution can fail has its own message.
    """
    text = str(requested)
    try:
        expanded = Path(text).expanduser()
    except ValueError as exc:
        raise CodedValueError(
            f"{text!a} is not a usable folder path: it contains a character a path cannot hold.",
            code="project_path_invalid",
        ) from exc
    except RuntimeError as exc:
        user = text[1:].replace("\\", "/").split("/", 1)[0] if text.startswith("~") else ""
        reason = f"there is no user named {user!a}" if user else "no home folder was found for it"
        raise CodedValueError(
            f"Could not expand {text!a}: {reason}. Use a full path such as ~/episodes.",
            code="project_path_invalid",
        ) from exc
    if not expanded.is_absolute():
        raise CodedValueError(
            f"{text!a} is not an absolute folder path. Use a full path such as ~/episodes.",
            code="project_path_invalid",
        )
    loop = CodedValueError(
        f"{text!a} loops back on itself through a symbolic link. Use a full path that does not.",
        code="project_path_invalid",
    )
    try:
        target = expanded.resolve()
    except RuntimeError as exc:
        raise loop from exc
    except ValueError as exc:
        raise CodedValueError(
            f"{text!a} is not a usable folder path: it contains a character a path cannot hold.",
            code="project_path_invalid",
        ) from exc
    try:
        os.stat(target)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise loop from exc
    try:
        ensure_utf8_path(target)
    except ValueError as exc:
        raise CodedValueError(str(exc), code="project_path_invalid") from exc
    return target


#: By file, the folder's generation and the file's stamp. Two episodes: a long one takes tens of
#: megabytes.
_READING: BoundedCache[tuple[Path, str, FileStamp], EpisodeProject] = BoundedCache(2)
#: One guest reads an episode while its other guests wait.
_READING_LOCKS: KeyedLocks[Path, threading.Lock] = KeyedLocks(threading.Lock)


class ProjectWorkspace:
    def __init__(
        self, path: Path, project: EpisodeProject, *, share_author: str | None = None
    ) -> None:
        self.path = path
        self.project = project
        self.share_author = share_author
        self._store = ProjectStore(path)
        self._loaded_file_signature: FileRevision | None = None
        self._loaded_file_stamp: FileStamp | None = None
        self._merge_base: dict[str, Any] | None = None
        self._transaction_depth = 0
        #: Others read ``project`` too (``open_to_read``): it is replaced, never changed.
        self._shares_project = False

    @classmethod
    def open(
        cls, project_path: Path | str, *, adopt: bool = True, share_author: str | None = None
    ) -> ProjectWorkspace:
        """Open the project at ``project_path``.

        ``adopt=False`` is for read-only callers: a workspace still holding the retired
        entry file is read where it is, not renamed to ``episode.sharecut``.
        ``share_author`` is a guest's ``share:<id>``: every history step this workspace
        writes is stamped with it, except a job's own ``system`` steps.
        """
        resolved = resolve_project_path(project_path)
        if not resolved.parent.is_dir():
            raise project_not_found(resolved)
        with operation(resolved.parent):
            path = adopt_retired_entry_file(resolved) if adopt else _read_in_place(resolved)
            try:
                before = file_stamp(path)
            except FileNotFoundError as exc:
                raise project_not_found(path) from exc
            project = open_project(path)[1] if adopt else ProjectStore(path).load()
            ws = cls(path, project, share_author=share_author)
            stamp = file_stamp(path)
            if stamp == before:
                ws._record_loaded_stamp(stamp)
            get_quiescence_coordinator().reactivate_vacated(resolved.parent)
            return ws

    @classmethod
    def open_to_read(
        cls, project_path: Path | str, *, share_author: str | None = None
    ) -> ProjectWorkspace:
        """Like ``open``, for a request that changes nothing in ``project`` and commits nothing.

        Such requests share the parsed project while the file stays as it is, so a guest's poll
        or seek doesn't read a long episode again. Whoever changes it needs ``open``.
        """
        resolved = resolve_project_path(project_path)
        if not resolved.parent.is_dir():
            raise project_not_found(resolved)
        with operation(resolved.parent) as folder:
            path = adopt_retired_entry_file(resolved)
            with _READING_LOCKS.get(path):
                try:
                    stamp = file_stamp(path)
                except FileNotFoundError as exc:
                    raise project_not_found(path) from exc
                key = path, folder.generation, stamp
                project = _READING.get(key)
                if project is None:
                    ws = cls.open(path, share_author=share_author)
                    if ws.loaded_file_revision == stamp.revision:
                        _READING.put(key, ws.project)
                else:
                    ws = cls(path, project, share_author=share_author)
                    ws._record_loaded_stamp(stamp)
            ws._shares_project = True
            return ws

    def reload(self) -> EpisodeProject:
        with operation(project_ref(self.project)), project_state_lock(self.project):
            stamp = file_stamp(self.path)
            if stamp.revision == self._loaded_file_signature:
                return self.project
            self.project = self._store.load()
            after = file_stamp(self.path)
            if after == stamp:
                self._record_loaded_stamp(stamp)
            else:
                self._loaded_file_signature = (
                    stamp.revision if after.revision == stamp.revision else None
                )
                self._loaded_file_stamp = None
            return self.project

    def effective_config(self) -> EffectiveConfig:
        """The config one request runs against: this project's staged working set, else shipped defaults."""
        from podcast_mcp.services.pipeline import run_defaults_for

        return dict(run_defaults_for(self.path))

    @property
    def loaded_file_revision(self) -> FileRevision | None:
        """Identity of the saved file ``self.project`` matches; ``None`` when unknown."""
        return self._loaded_file_signature

    @property
    def loaded_file_stamp(self) -> FileStamp | None:
        """Full stat stamp (including ``ctime_ns``) of the saved file ``self.project`` matches."""
        return self._loaded_file_stamp

    def _record_loaded_stamp(self, stamp: FileStamp | None) -> None:
        self._loaded_file_signature = None if stamp is None else stamp.revision
        self._loaded_file_stamp = stamp

    def _refresh_project_stamp(self) -> None:
        try:
            stamp = file_stamp(project_file_path(self.project.workspace_path()))
        except FileNotFoundError:
            stamp = None
        self._record_loaded_stamp(stamp)

    @contextmanager
    def transaction(
        self, *, force_reload_if: Callable[[], bool] | None = None
    ) -> Iterator[EpisodeProject]:
        """Serialize reload -> mutate -> commit on this workspace across threads and processes (#213).

        Holds ``project_commit_lock`` (in-process state lock, then the per-workspace file
        lock). The outermost transaction first adopts the saved project in place when the
        file changed since this workspace loaded or committed it (unsaved edits are then
        dropped); nested ones reuse the state already read. Commit only through this
        workspace inside it. Other processes' commits wait up to
        ``PROJECT_COMMIT_LOCK_TIMEOUT_SEC``, then raise ``ProjectBusyError`` (a
        ``filelock.Timeout`` subclass, #488).

        Adopting replaces whole sections of ``self.project`` in place (as ``save_merged``
        does): re-fetch sub-objects inside the transaction instead of keeping references
        taken before it, and read ``self.project`` from other threads only under
        ``project_state_lock``.
        """
        with project_commit_lock(self.project), share_history_author(self.share_author):
            if self._transaction_depth == 0:
                if force_reload_if is not None and force_reload_if():
                    self._adopt_saved_if_changed_locked(force=True)
                else:
                    self._adopt_saved_if_changed_locked()
            self._transaction_depth += 1
            try:
                yield self.project
            finally:
                self._transaction_depth -= 1

    def _adopt_saved_if_changed_locked(self, *, force: bool = False) -> None:
        """Under ``project_commit_lock``: adopt the saved file in place if another writer moved it."""
        try:
            stamp = file_stamp(self.path)
        except FileNotFoundError as exc:
            raise project_not_found(self.path) from exc
        if not force and stamp.revision == self._loaded_file_signature:
            return
        if self._shares_project:
            self.project = self._store.load()
        else:
            adopt_project_state(self.project, self._store.load())
        # Writers are excluded by the lock, so this stamp is exact.
        self._record_loaded_stamp(stamp)

    def save(self) -> None:
        """Commit ``self.project`` as is. Read-modify-save callers wrap this in ``transaction()``."""
        self._require_own_project()
        with project_commit_lock(self.project):
            try:
                self._store.commit(self.project)
            except BaseException:
                self._record_loaded_stamp(None)
                raise
            # Inside the lock no other writer can replace the file: this stamp is exact.
            self._refresh_project_stamp()

    def _require_own_project(self) -> None:
        if self._shares_project:
            raise RuntimeError("This workspace was opened to read; open the project to change it.")

    def checkpoint(self) -> EpisodeProject:
        """Reload the saved project and remember it as the base ``save_merged`` merges onto.

        Long jobs (pipeline run, export) call this before their slow work so a
        change another request commits meanwhile is merged in, not overwritten.
        Unsaved edits already on ``self.project`` count as this job's changes only
        while the file is unchanged since this workspace loaded it. If the file
        changed since then (another writer committed, or this workspace saved),
        ``self.project`` is replaced by the saved file and those unsaved edits are
        dropped.
        """
        self._require_own_project()
        with operation(project_ref(self.project)), project_state_lock(self.project):
            before = file_stamp(self.path)
            saved = self._store.load()
            after = file_stamp(self.path)
            if not (
                after.revision == before.revision and before.revision == self._loaded_file_signature
            ):
                # The file changed since load (or while being read): adopt it.
                self.project = saved
                if after == before:
                    self._record_loaded_stamp(before)
                else:
                    self._loaded_file_signature = (
                        before.revision if after.revision == before.revision else None
                    )
                    self._loaded_file_stamp = None
            # Otherwise keep the in-memory copy: unsaved edits on it are this job's
            # changes. Either way the base is this one read of the saved file.
            self._merge_base = project_merge_data(saved)
            return self.project

    def discard_changes(self) -> EpisodeProject:
        """Drop unsaved in-memory changes and any checkpoint; re-read the saved project.

        For a job whose slow work failed after ``checkpoint()``: the workspace then
        matches the file again, so a later ``save()`` / ``save_merged()`` cannot persist
        the failed work's partial state. ``save_merged()`` needs a new ``checkpoint()``.
        """
        with operation(project_ref(self.project)), project_state_lock(self.project):
            self._record_loaded_stamp(None)
            self._merge_base = None
            return self.reload()

    def save_merged(
        self,
        history_label: str | None = None,
        *,
        advice: ConflictAdvice = RERUN_ADVICE,
        last_command: SavedDocumentCommand | None = None,
        required_facets: Collection[DependencyFacet] | None = None,
    ) -> FileRevision | None:
        """Commit this workspace's changes since ``checkpoint`` on top of the saved file.

        Returns the committed file revision under the same lock, or ``None`` if its
        stamp cannot be read. This receipt does not certify a later reload cache.

        ``history_label`` first records this job's state as an undo entry (a pipeline
        step's ``after <step>``) in the same locked commit. Another writer's change since
        checkpoint is merged in, recorded as ``after merging concurrent edits`` and adopted
        in place (later steps see it). Raises ``ProjectMergeConflict``, saving nothing,
        when both changed one value, or (``history.lineage``) when one side undid/redid
        past the checkpoint state while the other recorded history. ``advice`` ends that message
        (what the caller should do next).

        Nothing is adopted until the commit lands: on a conflict or a failed commit,
        ``history/index.json`` and ``self.project.history`` are put back and snapshot files
        written during this call are removed, so ``self.project`` keeps only the job's own
        unsaved changes. If the project file was written but a later cache write failed,
        the saved state is adopted. If the file cannot be stat'ed afterwards, only ``self.project.history`` is put back; the index and snapshots are left as they are. Cleanup failures are logged; the original error is the
        one raised. An unreadable index is restored from the saved project's history.

        Assumes every writer of ``episode.sharecut`` and ``history/`` holds
        ``project_commit_lock``, as every in-tree writer does in every process
        (``transaction()``, ``save()``, ``HistoryManager``): the "file replaced, so
        adopt" check and the snapshot cleanup would misread a writer outside it.

        The merge replaces whole sections (``tracks``, ``pipeline_runs``, ``render``, ...)
        on ``self.project`` in place: re-fetch sub-objects after this call instead of
        keeping references taken before it.
        """
        with (
            operation(project_ref(self.project)),
            project_state_lock(self.project),
            share_history_author(self.share_author),
        ):
            if self._merge_base is None:
                raise RuntimeError("save_merged() needs checkpoint() first")
            with project_commit_lock(self.project):
                saved_project = self._store.load()
                saved = project_merge_data(saved_project)
                checkpoint = take_history_checkpoint(
                    self._store,
                    self.project,
                    policy=HistoryRollbackPolicy.LOCKED_CALL,
                    index_fallback=saved_project.history,
                )
                to_save: EpisodeProject | None = None
                previous_last_command = self.project.document_sync.last_command

                def adopt_if_landed(outcome: RollbackOutcome) -> None:
                    if outcome is RollbackOutcome.LANDED and to_save is not None:
                        self._adopt_saved(to_save)
                    elif last_command is not None and to_save is self.project:
                        self.project.document_sync.last_command = previous_last_command

                try:
                    with rolled_back_on_failure(
                        self.project,
                        checkpoint,
                        on_failure=adopt_if_landed,
                    ):
                        to_save = self._merged_with(
                            saved, history_label, advice, required_facets=required_facets
                        )
                        if last_command is not None:
                            to_save.document_sync.last_command = last_command
                        checkpoint.start_commit(to_save)
                        self._store.commit(to_save)
                finally:
                    self._record_loaded_stamp(None)
                self._adopt_saved(to_save)
                try:
                    return file_revision(self.path)
                except OSError:
                    return None

    def _merged_with(
        self,
        saved: dict[str, Any],
        history_label: str | None,
        advice: ConflictAdvice,
        *,
        required_facets: Collection[DependencyFacet] | None = None,
    ) -> EpisodeProject:
        """The project to commit: ``self.project`` or, when the file moved, a merged copy.

        Records history on it but never adopts a merge into ``self.project``;
        ``save_merged`` does that after the commit.
        """
        assert self._merge_base is not None
        base = ProjectHistory.model_validate(self._merge_base["history"])
        theirs = ProjectHistory.model_validate(saved["history"])
        base_id = base.head_id()
        if base_id != HISTORY_ROOT_ID and base_id not in {entry.id for entry in theirs.entries}:
            raise ProjectMergeConflict([HISTORY_LINEAGE_CONFLICT], advice=advice)
        if saved != self._merge_base:
            theirs_undid_or_redid = history_moved_by_undo_or_redo(
                self._merge_base["history"], saved["history"]
            )
            if (
                theirs_undid_or_redid
                and required_facets
                and (changed_project_facets(self._merge_base, saved) & set(required_facets))
            ):
                raise ProjectMergeConflict([HISTORY_LINEAGE_CONFLICT], advice=advice)
        mgr = self.history()
        if saved != self._merge_base and (
            not descends_from_base(self._merge_base["history"], saved["history"])
            or history_moved_by_undo_or_redo(self._merge_base["history"], saved["history"])
        ):
            unrecorded = take_for_history(self.project)
            adopted = merged_project(
                self._merge_base, project_merge_data(self.project), saved, advice=advice
            )
            keep_for_history(
                adopted,
                joined_moves(adopted.history, base_id, self.project.history, theirs, unrecorded),
            )
            if history_label is not None:
                mgr.record(adopted, history_label)
            else:
                with history_author(SYSTEM_AUTHOR):
                    mgr.record(adopted, MERGED_HISTORY_LABEL)
            return adopted
        if history_label is not None:
            mgr.record(self.project, history_label)
        if saved == self._merge_base:
            return self.project
        adopted = merged_project(
            self._merge_base, project_merge_data(self.project), saved, advice=advice
        )
        unrecorded = take_for_history(self.project)
        keep_for_history(
            adopted,
            joined_moves(adopted.history, base_id, self.project.history, theirs, unrecorded),
        )
        with history_author(SYSTEM_AUTHOR):
            mgr.record(adopted, MERGED_HISTORY_LABEL)
        return adopted

    def history(self) -> HistoryManager:
        return HistoryManager(self._store)

    def undo(self, *, expected_head_id: str | None = None) -> HistoryStatus:
        """Step back one history entry and commit it (``expected_head_id`` as ``apply_undo``)."""
        return self._move_history(
            lambda mgr, project: mgr.apply_undo(
                project, expected_head_id=expected_head_id, guest=self.share_author
            )
        )

    def redo(self, *, expected_head_id: str | None = None) -> HistoryStatus:
        """Step forward one history entry and commit it."""
        return self._move_history(
            lambda mgr, project: mgr.apply_redo(
                project, expected_head_id=expected_head_id, guest=self.share_author
            )
        )

    def goto(self, index: int) -> HistoryStatus:
        """Move to history entry ``index`` and commit it."""
        return self._move_history(lambda mgr, project: mgr.apply_goto(project, index))

    def _move_history(
        self, apply: Callable[[HistoryManager, EpisodeProject], HistoryStatus]
    ) -> HistoryStatus:
        with self.transaction() as project:
            status = apply(self.history(), project)
            self.save()
            return status

    def _adopt_saved(self, project: EpisodeProject) -> None:
        if project is not self.project:
            adopt_project_state(self.project, project)
        self._merge_base = project_merge_data(self.project)

    def mutate(
        self,
        label_before: str,
        label_after: str,
        fn: Callable[[EpisodeProject], T],
        *,
        operation: str | None = None,
        params: dict[str, Any] | None = None,
        on_failure: Callable[[RollbackOutcome], None] | None = None,
    ) -> T:
        """Run ``fn`` on the saved project as an undoable mutation and commit it, inside ``transaction()``.

        The file lock is held from the reload through the commit, so no writer in any
        process commits in between (#213). A slow ``fn`` holds it for its whole run.
        ``transaction()`` may first adopt the saved project in place: ``fn`` receives the
        current project, so do not keep sub-object references from before the call.
        """
        with self.transaction():
            sig_before = self._loaded_file_signature
            failure_outcome: RollbackOutcome | None = None

            def track_failure(outcome: RollbackOutcome) -> None:
                nonlocal failure_outcome
                failure_outcome = outcome
                if on_failure is not None:
                    on_failure(outcome)

            try:
                result = run_mutation(
                    self._store,
                    self.project,
                    label_before,
                    label_after,
                    fn,
                    commit=self._store.commit,
                    defaults=self.effective_config(),
                    operation=operation,
                    params=params,
                    on_failure=track_failure,
                )
            except BaseException:
                # Preserve the stamp when rollback verified the commit did not land and
                # restored memory cleanly, while still checking the file did not move.
                self._restore_stamp_if_clean(sig_before, failure_outcome)
                raise
            self._refresh_project_stamp()
            return result

    def _restore_stamp_if_clean(
        self, sig_before: FileRevision | None, failure_outcome: RollbackOutcome | None
    ) -> None:
        if failure_outcome is RollbackOutcome.RESTORED and sig_before is not None:
            try:
                stamp = file_stamp(project_file_path(self.project.workspace_path()))
            except FileNotFoundError:
                stamp = None
            if stamp is not None and stamp.revision == sig_before:
                self._record_loaded_stamp(stamp)
                return
        self._record_loaded_stamp(None)

    def record_snapshot(self, label: str, *, force: bool = False) -> str:
        """Record ``label`` as a history entry and commit it; a failure rolls the entry back."""
        with self.transaction():
            try:
                # record() and the store's commit take project_commit_lock again inside this
                # hold; that nests only because both locks are re-entrant per thread
                # (tests/test_project_commit_lock.py::test_lock_is_reentrant_and_shared_per_workspace).
                defer = (
                    self._store.defer_history_index_writes()
                    if self._store.is_native_commit(self._store.commit)
                    else nullcontext()
                )
                with project_commit_lock(self.project):
                    checkpoint = take_history_checkpoint(self._store, self.project)
                    with rolled_back_on_failure(self.project, checkpoint), defer:
                        entry = HistoryManager(self._store).record(self.project, label, force=force)
                        checkpoint.start_commit(self.project)
                        self._store.commit(self.project)
            except BaseException:
                # A failed commit may still have replaced the file; re-read before trusting it.
                self._record_loaded_stamp(None)
                raise
            self._refresh_project_stamp()
        return f"{entry.id}: {entry.label}"

    @staticmethod
    def create_new(
        workspace_dir: Path | str, name: str = "episode", *, reservation: WorkspaceRef | None = None
    ) -> ProjectWorkspace:
        """Create an episode in a folder without a saved project."""
        workspace = Path(workspace_dir).expanduser().resolve()
        if must_ask(Effect.REPLACE_FILE) and holds_episode_files(workspace):
            raise CodedPermissionError(
                f"{workspace} already holds an episode's history/ or artifacts/session/: name a "
                "new or empty folder. Nothing was changed",
                code="actor_not_permitted",
            )
        try:
            with creation(
                workspace,
                require_absent=reservation is None and not workspace.exists(),
                unoccupied_entries=(EPISODE_PROJECT_FILENAME, RETIRED_PROJECT_FILENAME),
                reservation=reservation,
                cleanup_on_failure=True,
            ):
                return ProjectWorkspace.create(workspace, name=name)
        except FileExistsError as exc:
            raise CodedValueError(
                "That folder is already in use. Choose another folder.",
                code="project_create_failed",
            ) from exc

    @staticmethod
    def create(workspace_dir: Path | str, name: str = "episode") -> ProjectWorkspace:
        from podcast_mcp.services.pipeline import config_store

        workspace = Path(workspace_dir).expanduser().resolve()
        with creation(workspace) as ref:
            project = EpisodeProject.create(name, str(workspace))
            project.bind_workspace(ref)
            project.ensure_dirs()
            path = workspace / EPISODE_PROJECT_FILENAME
            store = ProjectStore(path)
            store.commit(project)
            loaded = store.load()
            HistoryManager(store).record(loaded, "initial", force=True)
            store.commit(loaded)
            get_quiescence_coordinator().reactivate_vacated(workspace)
            config_store().forget(path)
            return ProjectWorkspace(path, loaded)

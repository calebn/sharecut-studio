"""Move the open episode's folder to another folder on the same drive.

In-process resource owners are drained first via ``WorkspaceQuiescenceCoordinator``, then
cross-process readers and writers on both ``source`` and ``target`` are fenced via
``exclusive_relocation`` (never holding in-tree lock files across the directory rename).
A durable relocation intent in the workspace authority store records phase transitions so
any crash between preparation and repointing reconciles idempotently on restart or next move.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from filelock import Timeout

from podcast_mcp.engines.video_cache_project import move_previews
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.project.io import ensure_utf8_path
from podcast_mcp.services.app.recent_projects import (
    RecentEntry,
    forget_recent,
    read_recent,
    record_recent,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.app.workspace_quiescence import (
    QuiesceOutcome,
    QuiesceRefused,
    WorkspaceQuiescingError,
    get_quiescence_coordinator,
)
from podcast_mcp.services.collaboration import get_share_registry
from podcast_mcp.services.jobs import LIVE_JOB_STATUSES
from podcast_mcp.services.record import RecordSessionService
from podcast_mcp.services.session_sync import (
    cached_sync_store_if_exists,
    connect_session_db,
    sync_db_path,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.relocation_intent import (
    RelocationIntent,
    cleanup_empty_reservation,
    clear_relocation_intent,
    find_ambiguous_relocation,
    list_relocation_intents,
    reconcile_relocation_authority,
    record_relocation_intent,
    release_empty_reservation,
    update_relocation_phase,
    verify_empty_reservation,
)
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import (
    RelocationOwnership,
    WorkspaceAuthorityError,
    WorkspaceBusyError,
    WorkspaceCrossVolumeError,
    WorkspaceRef,
    capture_workspace,
    exclusive_relocation,
    reserve_workspace_directory,
)

log = logging.getLogger(__name__)

LOCK_WAIT_SEC = 2.0
"""How long a move waits for quiescence and admission gates before it answers ``project_busy``."""

PRESENCE_MAX_AGE_NS = 30_000_000_000
"""A window counts as connected when its presence row was refreshed within this long."""


class MoveRefused(CodedError):
    """A move that was refused, or that failed and left the episode where it was."""


class MovePartial(MoveRefused):
    """The folder moved but could not be put back after a later step failed."""

    code = "project_moved_partial"

    def __init__(self, message: str, *, project_path: Path) -> None:
        super().__init__(message)
        self.project_path = project_path


@dataclass(frozen=True)
class MoveResult:
    project_path: Path
    previous_path: Path


@dataclass
class _RepointProgress:
    did_rebase: bool = False
    did_serve: bool = False
    did_recent: bool = False
    did_on_moved: bool = False
    prev_recent: RecentEntry | None = None


@dataclass(frozen=True)
class _MoveContext:
    source: Path
    target: Path
    source_file: Path
    target_file: Path
    ws: ProjectWorkspace
    source_ref: WorkspaceRef
    reservation: WorkspaceRef
    deadline: float
    jobs: Any
    caller_client_id: str | None
    serve: Callable[[Path], None]
    on_moved: Callable[[Path, Path, WorkspaceRef | None], None] | None
    verify_served: Callable[[Path], None] | None
    cancel_check: Callable[[], bool] | None


@dataclass
class _FencedRunState:
    outcome_action: Literal["commit", "resume"] = "resume"
    entered_exclusive: bool = False
    moved_result: MoveResult | None = None
    post_exit_error: BaseException | None = None


def _remaining(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _device_of(path: Path) -> int:
    return os.stat(path).st_dev


def _invalid(message: str) -> MoveRefused:
    return MoveRefused(message, code="move_dest_invalid")


def _checked_dest_parent(raw: str, source: Path) -> Path:
    if not raw or not Path(raw).is_absolute():
        raise _invalid("Choose the folder by its full path.")
    try:
        ensure_utf8_path(raw)
        root = Path(raw).resolve(strict=True)
    except (OSError, ValueError):
        raise _invalid("That folder isn't available. Choose an existing folder.") from None
    if not root.is_dir():
        raise _invalid("That isn't a folder. Choose an existing folder.")
    if root == source or source in root.parents:
        raise _invalid("A folder can't be moved into itself. Choose another folder.")
    if not os.access(root, os.W_OK | os.X_OK):
        raise _invalid("This computer can't write to that folder. Choose another folder.")
    return root


def _refuse_if_busy(
    project_file: Path, ws: ProjectWorkspace, *, jobs: Any, caller_client_id: str | None
) -> None:
    if jobs is not None and any(
        job["status"] in LIVE_JOB_STATUSES for job in jobs.status(str(project_file))["jobs"]
    ):
        raise MoveRefused("A run or export is working on this episode.", code="move_busy_jobs")
    if RecordSessionService.active_session_id(ws.project, bypass_cache=True):
        raise MoveRefused("A recording room is open for this episode.", code="move_room_open")
    try:
        store = cached_sync_store_if_exists(
            sync_db_path(ws.project), table_prefix="", enforce_command_ids=True
        )
    except (WorkspaceQuiescingError, WorkspaceBusyError):
        raise MoveRefused("This project is busy; try again.", code="project_busy") from None
    if store is not None and any(
        row["client_id"] != caller_client_id
        for row in store.list_clients(max_age_ns=PRESENCE_MAX_AGE_NS)
    ):
        raise MoveRefused(
            "Someone else has this episode open in another window.", code="move_others_connected"
        )


def _revalidate_and_clear_presence_closed(db_path: Path, *, caller_client_id: str | None) -> None:
    """Revalidate live presence directly against ``sync.db`` and close the handle before rename."""
    if not db_path.is_file():
        return
    cutoff = time.time_ns() - PRESENCE_MAX_AGE_NS
    try:
        with contextlib.closing(connect_session_db(db_path, create=False)) as conn:
            rows = conn.execute(
                "SELECT client_id FROM clients WHERE last_seen_ns >= ?",
                (cutoff,),
            ).fetchall()
            live_ids = [str(row[0]) for row in rows]
            if any(client_id != caller_client_id for client_id in live_ids):
                raise MoveRefused(
                    "Someone else has this episode open in another window.",
                    code="move_others_connected",
                )
            if caller_client_id is not None and caller_client_id in live_ids:
                with immediate_transaction(conn):
                    conn.execute(
                        "DELETE FROM clients WHERE client_id = ?",
                        (caller_client_id,),
                    )
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        return


def _revalidate_busy_fenced(
    project_file: Path,
    ws: ProjectWorkspace,
    *,
    jobs: Any,
    caller_client_id: str | None,
) -> None:
    if jobs is not None and any(
        job["status"] in LIVE_JOB_STATUSES for job in jobs.status(str(project_file))["jobs"]
    ):
        raise MoveRefused("A run or export is working on this episode.", code="move_busy_jobs")
    if RecordSessionService.active_session_id(ws.project, bypass_cache=True):
        raise MoveRefused("A recording room is open for this episode.", code="move_room_open")
    _revalidate_and_clear_presence_closed(
        sync_db_path(ws.project), caller_client_id=caller_client_id
    )


def _reserve_owned(parent: Path, name: str, *, deadline: float) -> tuple[Path, WorkspaceRef]:
    """Reserve ``parent/name``, numbered " 2", " 3"... when taken, under workspace admission."""
    n = 1
    while True:
        candidate = parent / (name if n == 1 else f"{name} {n}")
        if os.path.lexists(candidate):
            n += 1
            continue
        try:
            reservation = reserve_workspace_directory(candidate, timeout=_remaining(deadline))
        except FileExistsError:
            n += 1
            continue
        except WorkspaceBusyError:
            raise MoveRefused("This project is busy; try again.", code="project_busy") from None
        return candidate, reservation


def _rename(
    source: Path,
    target: Path,
    *,
    ownership: RelocationOwnership,
    reservation: WorkspaceRef,
) -> None:
    """Rename ``source`` onto the verified empty reserved ``target``."""
    try:
        if host_platform.current().is_nt:
            verify_empty_reservation(ownership, reservation)
            # Windows will not rename onto an existing folder; a squatter that appears in the
            # gap makes the rename fail instead.
            os.rmdir(target)
        os.rename(source, target)
    except PermissionError as exc:
        raise MoveRefused(
            "Another program is using this episode's files.", code="move_in_use"
        ) from exc
    except OSError as exc:
        if isinstance(exc, FileExistsError) or exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
            raise MoveRefused(
                "That folder already has this episode's name.", code="move_dest_exists"
            ) from exc
        if exc.errno == errno.EXDEV:
            raise MoveRefused(
                "That folder is on a different drive.", code="move_cross_volume"
            ) from exc
        log.warning("Cannot rename %s to %s", source, target, exc_info=exc)
        raise MoveRefused(
            "The move didn't finish, so the episode stays where it was.", code="move_failed"
        ) from exc


def _snapshot_recent_entry(project_file: Path) -> RecentEntry | None:
    resolved = str(project_file.resolve())
    return next((entry for entry in read_recent() if entry.path == resolved), None)


def _parse_recent_time(opened_at: str) -> datetime | None:
    if not opened_at:
        return None
    try:
        return datetime.fromisoformat(opened_at)
    except ValueError:
        return None


def _restore_recent(target_file: Path, source_file: Path, prev_recent: RecentEntry | None) -> None:
    forget_recent(target_file)
    if prev_recent is not None:
        record_recent(source_file, now=_parse_recent_time(prev_recent.opened_at))


def _rebase_media(old_dir: Path, new_dir: Path) -> None:
    """Carry bucket holds (a stale one only blocks removal) and previews along, so only log."""
    from podcast_mcp.services.media import ByoProfileStore

    try:
        ByoProfileStore().rebase_holds(old_dir, new_dir)
        move_previews(old_dir, new_dir)
    except Exception:
        log.warning("Could not carry media along %s -> %s", old_dir, new_dir, exc_info=True)


def _repoint_external(
    source: Path,
    target: Path,
    source_file: Path,
    target_file: Path,
    *,
    ownership: RelocationOwnership,
    serve: Callable[[Path], None],
    on_moved: Callable[[Path, Path, WorkspaceRef | None], None] | None,
    progress: _RepointProgress,
) -> None:
    get_share_registry().rebase_workspace(str(source), str(target))
    progress.did_rebase = True
    _rebase_media(source, target)

    serve(target_file)
    progress.did_serve = True

    progress.prev_recent = _snapshot_recent_entry(source_file)
    progress.did_recent = True
    forget_recent(source_file)
    record_recent(target_file)

    if on_moved is not None:
        with ownership.episode_at(target):
            on_moved(source_file, target_file, ownership.source_ref)
        progress.did_on_moved = True


def _compensate_rollback(
    source: Path,
    target: Path,
    source_file: Path,
    target_file: Path,
    *,
    ownership: RelocationOwnership,
    serve: Callable[[Path], None],
    on_moved: Callable[[Path, Path, WorkspaceRef | None], None] | None,
    verify_served: Callable[[Path], None] | None,
    progress: _RepointProgress,
) -> bool:
    all_ok = True
    if progress.did_on_moved and on_moved is not None:
        try:
            with ownership.episode_at(source):
                on_moved(target_file, source_file, ownership.target_ref)
        except Exception:
            all_ok = False
            log.warning("Could not roll back post-move hook for %s", source, exc_info=True)
    if progress.did_recent:
        try:
            _restore_recent(target_file, source_file, progress.prev_recent)
        except Exception:
            all_ok = False
            log.warning("Could not restore recent list entry for %s", source_file, exc_info=True)
    if progress.did_serve:
        try:
            serve(source_file)
        except Exception:
            all_ok = False
            log.warning("Could not restore served project to %s", source_file, exc_info=True)
    if progress.did_rebase:
        _rebase_media(target, source)
        try:
            get_share_registry().rebase_workspace(str(target), str(source))
        except Exception:
            all_ok = False
            log.warning("Could not restore share registry workspace %s", source, exc_info=True)
    if not source_file.is_file():
        all_ok = False
    elif verify_served is not None:
        try:
            verify_served(source_file)
        except Exception:
            all_ok = False
            log.warning("Restored served project check failed for %s", source_file, exc_info=True)
    return all_ok


def _best_effort_reconcile_target(
    source: Path,
    target: Path,
    source_file: Path,
    target_file: Path,
    *,
    ownership: RelocationOwnership,
    serve: Callable[[Path], None],
    on_moved: Callable[[Path, Path, WorkspaceRef | None], None] | None,
    progress: _RepointProgress,
) -> None:
    if not progress.did_rebase:
        try:
            get_share_registry().rebase_workspace(str(source), str(target))
        except Exception:
            log.warning("Could not rebase share registry to %s", target, exc_info=True)
    _rebase_media(source, target)
    if not progress.did_serve:
        try:
            serve(target_file)
        except Exception:
            log.warning("Could not point served project at %s", target_file, exc_info=True)
    if not progress.did_recent:
        try:
            forget_recent(source_file)
            record_recent(target_file)
        except Exception:
            log.warning("Could not update recent list to %s", target_file, exc_info=True)
    if not progress.did_on_moved and on_moved is not None:
        try:
            with ownership.episode_at(target):
                on_moved(source_file, target_file, ownership.source_ref)
        except Exception:
            log.warning("Could not run post-move hook for %s", target, exc_info=True)


def _reconcile_external_links(
    *,
    old_dir: Path,
    new_dir: Path,
    old_file: Path,
    new_file: Path,
    source_generation: str,
    setup_runs: Any,
) -> None:
    try:
        get_share_registry().rebase_workspace(str(old_dir), str(new_dir))
    except Exception:
        log.warning("Could not reconcile share registry %s -> %s", old_dir, new_dir, exc_info=True)
    _rebase_media(old_dir, new_dir)
    try:
        resolved_old = str(old_file.resolve())
        if any(entry.path == resolved_old for entry in read_recent()):
            forget_recent(old_file)
            record_recent(new_file)
    except Exception:
        log.warning(
            "Could not reconcile recent projects %s -> %s", old_file, new_file, exc_info=True
        )
    if setup_runs is not None:
        try:
            source_ref = WorkspaceRef(
                Path(os.path.normcase(old_dir.resolve())),
                source_generation,
                EPISODE_PROJECT_FILENAME,
            )
            setup_runs.moved(old_file, new_file, source=source_ref)
        except Exception:
            log.warning(
                "Could not reconcile queued setup runs %s -> %s",
                old_file,
                new_file,
                exc_info=True,
            )


def reconcile_pending_relocations(
    *,
    setup_runs: Any = None,
    timeout: float = 5.0,
) -> list[RelocationIntent]:
    """Idempotently reconcile unfinished relocation intents left by a prior crash.

    Returns any intents that remain in ``ambiguous`` state (fail-closed, never deleting files).
    """
    ambiguous: list[RelocationIntent] = []
    for intent in list_relocation_intents():
        if intent.phase == "ambiguous":
            ambiguous.append(intent)
            continue
        try:
            outcome = reconcile_relocation_authority(intent, timeout=timeout)
        except (WorkspaceBusyError, WorkspaceAuthorityError) as exc:
            log.warning(
                "Could not reconcile relocation intent %s (%s -> %s): %s",
                intent.intent_id,
                intent.source_path,
                intent.target_path,
                exc,
            )
            continue
        source_file = intent.source_path / EPISODE_PROJECT_FILENAME
        target_file = intent.target_path / EPISODE_PROJECT_FILENAME
        if outcome == "at_target":
            _reconcile_external_links(
                old_dir=intent.source_path,
                new_dir=intent.target_path,
                old_file=source_file,
                new_file=target_file,
                source_generation=intent.source_generation,
                setup_runs=setup_runs,
            )
            clear_relocation_intent(intent.intent_id)
        elif outcome == "at_source":
            _reconcile_external_links(
                old_dir=intent.target_path,
                new_dir=intent.source_path,
                old_file=target_file,
                new_file=source_file,
                source_generation=intent.target_generation,
                setup_runs=setup_runs,
            )
            clear_relocation_intent(intent.intent_id)
        else:
            ambiguous.append(replace(intent, phase="ambiguous"))
    return ambiguous


def _rollback_after_rename(
    ctx: _MoveContext,
    *,
    ownership: RelocationOwnership,
    intent: RelocationIntent,
    progress: _RepointProgress,
    exc: Exception,
    state: _FencedRunState,
) -> None:
    log.warning("Move of %s failed after the rename", ctx.source, exc_info=exc)
    with contextlib.suppress(Exception):
        update_relocation_phase(intent.intent_id, "rolling_back")
    rollback_deadline = time.monotonic() + max(LOCK_WAIT_SEC, _remaining(ctx.deadline))
    dest_drained = get_quiescence_coordinator().drain_destination(
        ctx.target, deadline=rollback_deadline
    )
    source_occupied = os.path.lexists(ctx.source)
    reversed_ok = False
    if dest_drained and not source_occupied:
        try:
            os.rename(ctx.target, ctx.source)
            reversed_ok = True
        except OSError:
            log.warning("Cannot rename %s back to %s", ctx.target, ctx.source, exc_info=True)
    if reversed_ok:
        compensated_ok = _compensate_rollback(
            ctx.source,
            ctx.target,
            ctx.source_file,
            ctx.target_file,
            ownership=ownership,
            serve=ctx.serve,
            on_moved=ctx.on_moved,
            verify_served=ctx.verify_served,
            progress=progress,
        )
        with contextlib.suppress(Exception):
            clear_relocation_intent(intent.intent_id)
        state.outcome_action = "resume"
        if compensated_ok:
            err: MoveRefused = MoveRefused(
                "The move didn't finish, so the episode stays where it was.",
                code="move_failed",
            )
        else:
            err = MovePartial(
                "The episode stayed at its original folder, but some links could not be restored.",
                project_path=ctx.source_file,
            )
        err.__cause__ = exc
        state.post_exit_error = err
        return

    _best_effort_reconcile_target(
        ctx.source,
        ctx.target,
        ctx.source_file,
        ctx.target_file,
        ownership=ownership,
        serve=ctx.serve,
        on_moved=ctx.on_moved,
        progress=progress,
    )
    with contextlib.suppress(Exception):
        if source_occupied:
            update_relocation_phase(intent.intent_id, "ambiguous")
        else:
            clear_relocation_intent(intent.intent_id)
    state.outcome_action = "commit"
    partial = MovePartial(
        "The episode moved, but some links could not be updated.",
        project_path=ctx.target_file,
    )
    partial.__cause__ = exc
    state.post_exit_error = partial


def _run_fenced_relocation(ctx: _MoveContext, state: _FencedRunState) -> None:
    try:
        with exclusive_relocation(
            ctx.source_ref,
            ctx.target,
            timeout=_remaining(ctx.deadline),
            cancel_check=ctx.cancel_check,
        ) as ownership:
            state.entered_exclusive = True
            res_identity: str | None = None
            intent: RelocationIntent | None = None
            renamed = False
            progress = _RepointProgress()
            try:
                if ctx.verify_served is not None:
                    ctx.verify_served(ctx.source_file)
                try:
                    res_identity = verify_empty_reservation(ownership, ctx.reservation)
                except FileExistsError as exc:
                    raise MoveRefused(
                        "That folder already has this episode's name.",
                        code="move_dest_exists",
                    ) from exc
                _revalidate_busy_fenced(
                    ctx.source_file, ctx.ws, jobs=ctx.jobs, caller_client_id=ctx.caller_client_id
                )
                intent = record_relocation_intent(
                    source_path=ctx.source,
                    target_path=ctx.target,
                    directory_identity=ownership.source_identity,
                    source_generation=ownership.source_ref.generation,
                    target_generation=ownership.target_ref.generation,
                    reservation_identity=res_identity,
                    phase="prepared",
                )
                _rename(ctx.source, ctx.target, ownership=ownership, reservation=ctx.reservation)
                renamed = True
                update_relocation_phase(intent.intent_id, "renamed")
                update_relocation_phase(intent.intent_id, "repointing")
                _repoint_external(
                    ctx.source,
                    ctx.target,
                    ctx.source_file,
                    ctx.target_file,
                    ownership=ownership,
                    serve=ctx.serve,
                    on_moved=ctx.on_moved,
                    progress=progress,
                )
                clear_relocation_intent(intent.intent_id)
                state.moved_result = MoveResult(
                    project_path=ctx.target_file, previous_path=ctx.source_file
                )
                state.outcome_action = "commit"
            except BaseException as exc:
                if not renamed:
                    if intent is not None:
                        with contextlib.suppress(Exception):
                            clear_relocation_intent(intent.intent_id)
                    cleanup_empty_reservation(
                        ownership, ctx.reservation, reservation_identity=res_identity
                    )
                    raise
                if not isinstance(exc, Exception):
                    raise
                assert intent is not None
                _rollback_after_rename(
                    ctx,
                    ownership=ownership,
                    intent=intent,
                    progress=progress,
                    exc=exc,
                    state=state,
                )
    except (WorkspaceBusyError, Timeout, CancelledProgress):
        raise MoveRefused("This project is busy; try again.", code="project_busy") from None
    except WorkspaceCrossVolumeError as exc:
        raise MoveRefused("That folder is on a different drive.", code="move_cross_volume") from exc


def move_episode_folder(
    project_file: Path,
    dest_parent: str,
    *,
    jobs: Any,
    caller_client_id: str | None,
    serve: Callable[[Path], None],
    on_moved: Callable[[Path, Path, WorkspaceRef | None], None] | None = None,
    verify_served: Callable[[Path], None] | None = None,
    finalize_served: Callable[[Path], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> MoveResult:
    """Move the folder holding ``project_file`` into ``dest_parent`` and repoint what names it.

    ``serve`` retargets the served project to a project file path; it runs after the rename
    and again, with the old path, if the move is rolled back. ``finalize_served`` runs once
    the authoritative path is committed (or restored on rollback) to publish announcements
    and schedule warmups.
    """
    reconcile_pending_relocations()

    source_file = project_file.resolve()
    source = source_file.parent
    dest_root = _checked_dest_parent(dest_parent, source)
    if find_ambiguous_relocation(source, dest_root, dest_root / source.name) is not None:
        raise MoveRefused(
            "A previous move of this episode needs attention before moving it again.",
            code="move_failed",
        )
    if dest_root == source.parent:
        raise MoveRefused("This episode is already in that folder.", code="move_dest_exists")
    if _device_of(source) != _device_of(dest_root):
        raise MoveRefused("That folder is on a different drive.", code="move_cross_volume")

    try:
        ws = ProjectWorkspace.open(source_file)
        source_ref = ws.project.workspace_ref or capture_workspace(source)
    except (WorkspaceBusyError, WorkspaceQuiescingError):
        raise MoveRefused("This project is busy; try again.", code="project_busy") from None
    _refuse_if_busy(source_file, ws, jobs=jobs, caller_client_id=caller_client_id)

    deadline = time.monotonic() + LOCK_WAIT_SEC
    target, reservation = _reserve_owned(dest_root, source.name, deadline=deadline)
    if find_ambiguous_relocation(source, target) is not None:
        with contextlib.suppress(Exception):
            release_empty_reservation(reservation, timeout=max(0.5, _remaining(deadline)))
        raise MoveRefused(
            "A previous move of this episode needs attention before moving it again.",
            code="move_failed",
        )

    coordinator = get_quiescence_coordinator()
    try:
        quiesced = coordinator.prepare_and_drain(
            source,
            timeout_sec=_remaining(deadline),
            cancel_check=cancel_check,
            busy_check=lambda: _refuse_if_busy(
                source_file, ws, jobs=jobs, caller_client_id=caller_client_id
            ),
        )
    except QuiesceRefused as exc:
        with contextlib.suppress(Exception):
            release_empty_reservation(reservation, timeout=max(0.5, LOCK_WAIT_SEC))
        code = (
            "project_busy"
            if exc.outcome in (QuiesceOutcome.TIMED_OUT, QuiesceOutcome.CANCELLED)
            else exc.code
        )
        raise MoveRefused(str(exc), code=code) from exc
    except BaseException:
        with contextlib.suppress(Exception):
            release_empty_reservation(reservation, timeout=max(0.5, LOCK_WAIT_SEC))
        raise

    coordinator.suspend_target(target)
    ctx = _MoveContext(
        source=source,
        target=target,
        source_file=source_file,
        target_file=target / EPISODE_PROJECT_FILENAME,
        ws=ws,
        source_ref=source_ref,
        reservation=reservation,
        deadline=deadline,
        jobs=jobs,
        caller_client_id=caller_client_id,
        serve=serve,
        on_moved=on_moved,
        verify_served=verify_served,
        cancel_check=cancel_check,
    )
    state = _FencedRunState()
    try:
        _run_fenced_relocation(ctx, state)
    finally:
        if state.outcome_action == "commit":
            quiesced.rebind(target)
            if finalize_served is not None:
                finalize_served(ctx.target_file)
        else:
            if not state.entered_exclusive:
                with contextlib.suppress(Exception):
                    release_empty_reservation(reservation, timeout=max(0.5, LOCK_WAIT_SEC))
            quiesced.resume_original()
            coordinator.release_target(target)
            if finalize_served is not None:
                finalize_served(source_file)

    if state.post_exit_error is not None:
        raise state.post_exit_error
    assert state.moved_result is not None
    return state.moved_result

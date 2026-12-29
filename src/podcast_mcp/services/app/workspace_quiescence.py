"""Generation-aware workspace quiescence coordinator for safe relocation (#5246).

Coordinates admission fencing, participant drain acknowledgement, and clean
teardown of in-process workspace resource owners (background warmers,
cross-process watcher, idle record runtime, SQLite store cache/pins, and
room-tone pools) using a single monotonic deadline and explicit lifecycle
handles (``resume_original``, ``rebind``, ``abort``).

Locking invariant: the coordinator's internal lock protects only its in-memory
slot table and is never held while running ``busy_check``, waiting on
participants, draining worker threads, or closing SQLite stores.
"""

from __future__ import annotations

import os
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.progress import CancelledProgress

DEFAULT_QUIESCE_TIMEOUT_SEC = 5.0
"""Default monotonic budget for draining all workspace resource owners."""

_CANCEL_POLL_STEP_SEC = 0.05
"""Maximum wait slice when a ``cancel_check`` callback is provided."""


class QuiesceState(StrEnum):
    """Lifecycle state of one workspace within this process."""

    ACTIVE = "active"
    DRAINING = "draining"
    DRAINED = "drained"


class QuiesceOutcome(StrEnum):
    """Terminal result of a ``prepare_and_drain`` attempt."""

    DRAINED = "drained"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    REFUSED = "refused"


@dataclass(frozen=True)
class WorkspaceGeneration:
    """Authoritative in-process generation token for one resolved workspace."""

    workspace: Path
    generation: int


class WorkspaceQuiescingError(CodedError, RuntimeError):
    """Admission refused because the workspace is draining, drained, or stale."""

    code = "project_busy"

    def __init__(
        self,
        message: str = "This project is busy; try again.",
        *,
        workspace: Path | None = None,
        generation: int | None = None,
        expected_generation: int | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message, code="project_busy")
        self.workspace = workspace
        self.generation = generation
        self.expected_generation = expected_generation
        self.retryable = retryable


class QuiesceRefused(CodedError):
    """Structured refusal when a workspace cannot be quiesced."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "project_busy",
        outcome: QuiesceOutcome = QuiesceOutcome.REFUSED,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message, code=code)
        self.outcome = outcome
        self.retryable = (
            outcome in (QuiesceOutcome.TIMED_OUT, QuiesceOutcome.CANCELLED)
            or code == "project_busy"
            if retryable is None
            else retryable
        )


@runtime_checkable
class QuiesceParticipant(Protocol):
    """Hook implemented by workspace resource owners (services or GUI sockets)."""

    @property
    def participant_id(self) -> str: ...

    def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None: ...

    def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool: ...


@dataclass
class _RegisteredParticipant:
    reg_id: int
    participant: QuiesceParticipant
    generation: int


@dataclass
class _WorkspaceSlot:
    workspace: Path
    state: QuiesceState = QuiesceState.ACTIVE
    generation: int = 1
    retired: bool = False
    warmup_suspended: bool = False
    participants: dict[int, _RegisteredParticipant] = field(default_factory=dict)


def normalize_workspace_path(workspace: Path | str) -> Path:
    """Resolve and normalize a workspace directory path for coordinator keys."""
    return Path(os.path.normcase(Path(workspace).resolve()))


class ParticipantRegistration:
    """Live registration handle for one ``QuiesceParticipant``; ``unregister`` is idempotent."""

    def __init__(
        self,
        coordinator: WorkspaceQuiescenceCoordinator,
        *,
        token: WorkspaceGeneration,
        participant_id: str,
        reg_id: int,
    ) -> None:
        self._coordinator = coordinator
        self.token = token
        self.participant_id = participant_id
        self._reg_id = reg_id
        self._released = False
        self._lock = threading.Lock()

    def unregister(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._coordinator._unregister_participant(self.token.workspace, self._reg_id)

    def __enter__(self) -> ParticipantRegistration:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.unregister()


class QuiescedWorkspace:
    """Handle to a drained workspace with idempotent ``resume_original``, ``rebind``, and ``abort``."""

    def __init__(
        self,
        coordinator: WorkspaceQuiescenceCoordinator,
        *,
        source: Path,
        generation: int,
    ) -> None:
        self._coordinator = coordinator
        self._source = source
        self._generation = generation
        self._lock = threading.Lock()
        self._state = QuiesceState.DRAINED
        self._rebound_to: Path | None = None
        self._resumed_generation: int | None = None

    @property
    def state(self) -> QuiesceState:
        with self._lock:
            return self._state

    @property
    def source(self) -> Path:
        return self._source

    @property
    def generation(self) -> int:
        return self._generation

    def resume_original(self) -> int:
        """Reopen admission on ``source`` at ``G + 1`` and re-enable warmup/announcements."""
        with self._lock:
            if self._rebound_to is not None:
                raise RuntimeError("cannot resume original workspace after rebind")
            if self._resumed_generation is not None:
                return self._resumed_generation
            new_gen = self._coordinator._resume_drained(self._source, self._generation)
            self._resumed_generation = new_gen
            self._state = QuiesceState.ACTIVE
            return new_gen

    def rebind(self, destination: Path) -> int:
        """Retire ``source`` permanently at ``G`` and open ``destination`` at a fresh generation."""
        target = normalize_workspace_path(destination)
        with self._lock:
            if self._rebound_to is not None:
                if self._rebound_to == target and self._resumed_generation is not None:
                    return self._resumed_generation
                raise RuntimeError("quiesced workspace already rebound to a different destination")
            if self._resumed_generation is not None:
                raise RuntimeError("cannot rebind workspace after resume_original")
            new_gen = self._coordinator._rebind_drained(self._source, self._generation, target)
            self._rebound_to = target
            self._resumed_generation = new_gen
            self._state = QuiesceState.ACTIVE
            return new_gen

    def abort(self) -> int:
        """Idempotently restore the original workspace if still drained (no-op once finished)."""
        with self._lock:
            if self._resumed_generation is not None:
                return self._resumed_generation
            new_gen = self._coordinator._resume_drained(self._source, self._generation)
            self._resumed_generation = new_gen
            self._state = QuiesceState.ACTIVE
            return new_gen

    def __enter__(self) -> QuiescedWorkspace:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.abort()


def _check_cancelled(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise QuiesceRefused(
            "Workspace quiescence was cancelled.",
            code="project_busy",
            outcome=QuiesceOutcome.CANCELLED,
            retryable=True,
        )


def _timed_out(what: str) -> QuiesceRefused:
    return QuiesceRefused(
        f"This project is busy while waiting for {what}; try again.",
        code="project_busy",
        outcome=QuiesceOutcome.TIMED_OUT,
        retryable=True,
    )


def _wait_participant(
    participant: QuiesceParticipant,
    token: WorkspaceGeneration,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None,
) -> bool:
    if cancel_check is None:
        return bool(participant.wait_drained(token, deadline))
    while True:
        _check_cancelled(cancel_check)
        now = time.monotonic()
        if now >= deadline:
            return bool(participant.wait_drained(token, deadline))
        step_deadline = min(deadline, now + _CANCEL_POLL_STEP_SEC)
        if participant.wait_drained(token, step_deadline):
            return True
        if step_deadline >= deadline:
            return False


def _cleanup_room_tone_owner(owner_id: int) -> None:
    from podcast_mcp.engines.room_tone_pool import clear_room_tone_pause_owner

    clear_room_tone_pause_owner(owner_id)


class WorkspaceQuiescenceCoordinator:
    """In-process generation-aware admission fence and drain coordinator."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: dict[Path, _WorkspaceSlot] = {}
        self._next_reg_id = 1
        self._owner_id = id(self)
        with _REGISTRY_LOCK:
            _ACTIVE_COORDINATORS.add(self)
        self._finalizer = weakref.finalize(self, _cleanup_room_tone_owner, self._owner_id)
        self._finalizer.atexit = False

    def state_of(self, workspace: Path | str) -> QuiesceState:
        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            return QuiesceState.ACTIVE if slot is None else slot.state

    def current_generation(self, workspace: Path | str) -> int:
        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            return 1 if slot is None else slot.generation

    def current_token(self, workspace: Path | str) -> WorkspaceGeneration:
        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            gen = 1 if slot is None else slot.generation
            return WorkspaceGeneration(key, gen)

    def is_admitting(self, workspace: Path | str, *, generation: int | None = None) -> bool:
        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                return generation is None or generation == 1
            if slot.state != QuiesceState.ACTIVE or slot.retired:
                return False
            return generation is None or generation == slot.generation

    def is_warmup_suspended(self, workspace: Path | str) -> bool:
        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                return False
            return slot.warmup_suspended or slot.state != QuiesceState.ACTIVE or slot.retired

    def assert_admitted(
        self, workspace: Path | str, *, generation: int | None = None
    ) -> WorkspaceGeneration:
        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                if generation is not None and generation != 1:
                    raise WorkspaceQuiescingError(
                        workspace=key,
                        generation=generation,
                        expected_generation=1,
                    )
                return WorkspaceGeneration(key, 1)
            if slot.state != QuiesceState.ACTIVE or slot.retired:
                raise WorkspaceQuiescingError(
                    workspace=key,
                    generation=generation,
                    expected_generation=slot.generation,
                )
            if generation is not None and generation != slot.generation:
                raise WorkspaceQuiescingError(
                    workspace=key,
                    generation=generation,
                    expected_generation=slot.generation,
                )
            return WorkspaceGeneration(key, slot.generation)

    def register_participant(
        self, workspace: Path | str, participant: QuiesceParticipant
    ) -> ParticipantRegistration:
        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                slot = _WorkspaceSlot(workspace=key)
                self._slots[key] = slot
            if slot.state != QuiesceState.ACTIVE or slot.retired:
                raise WorkspaceQuiescingError(
                    workspace=key,
                    expected_generation=slot.generation,
                )
            reg_id = self._next_reg_id
            self._next_reg_id += 1
            slot.participants[reg_id] = _RegisteredParticipant(
                reg_id=reg_id,
                participant=participant,
                generation=slot.generation,
            )
            token = WorkspaceGeneration(key, slot.generation)
        return ParticipantRegistration(
            self,
            token=token,
            participant_id=participant.participant_id,
            reg_id=reg_id,
        )

    def _unregister_participant(self, key: Path, reg_id: int) -> None:
        with self._lock:
            slot = self._slots.get(key)
            if slot is not None:
                slot.participants.pop(reg_id, None)

    def prepare_and_drain(
        self,
        workspace: Path | str,
        *,
        timeout_sec: float = DEFAULT_QUIESCE_TIMEOUT_SEC,
        cancel_check: Callable[[], bool] | None = None,
        busy_check: Callable[[], None] | None = None,
        drain_local_owners: bool = True,
    ) -> QuiescedWorkspace:
        """Close admission on ``workspace``, drain all owners before one deadline, and return a handle.

        Any refusal, cancellation, timeout, or error before ``DRAINED`` cleanly restores
        admission at generation ``G + 1`` so the original workspace remains immediately usable.
        """
        from podcast_mcp.engines.room_tone_pool import (
            pause_workspace_room_tone,
            resume_workspace_room_tone,
        )
        from podcast_mcp.services.app.workspace_release import drain_workspace_resources

        key = normalize_workspace_path(workspace)
        deadline = time.monotonic() + max(0.0, timeout_sec)
        _check_cancelled(cancel_check)

        if busy_check is not None:
            try:
                busy_check()
            except QuiesceRefused:
                raise
            except CodedError as exc:
                raise QuiesceRefused(
                    str(exc),
                    code=exc.code,
                    outcome=QuiesceOutcome.REFUSED,
                    retryable=exc.code == "project_busy",
                ) from exc

        _check_cancelled(cancel_check)
        with self._lock:
            pre_slot = self._slots.get(key)
            pre_participants = (
                [entry.participant for entry in pre_slot.participants.values()]
                if pre_slot is not None
                else []
            )
        for participant in pre_participants:
            _check_cancelled(cancel_check)
            check_allowed = getattr(participant, "check_drain_allowed", None)
            if check_allowed is not None:
                check_allowed(key)

        _check_cancelled(cancel_check)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                slot = _WorkspaceSlot(workspace=key)
                self._slots[key] = slot
            if slot.state != QuiesceState.ACTIVE or slot.retired:
                raise QuiesceRefused(
                    "This project is busy; try again.",
                    code="project_busy",
                    outcome=QuiesceOutcome.REFUSED,
                    retryable=True,
                )
            slot.state = QuiesceState.DRAINING
            slot.warmup_suspended = True
            token = WorkspaceGeneration(key, slot.generation)
            participants = [entry.participant for entry in slot.participants.values()]

        pause_workspace_room_tone(key, owner=self._owner_id)
        try:
            for participant in participants:
                _check_cancelled(cancel_check)
                participant.request_drain(token, deadline)

            for participant in participants:
                _check_cancelled(cancel_check)
                if not _wait_participant(
                    participant, token, deadline=deadline, cancel_check=cancel_check
                ):
                    raise _timed_out(f"participant {participant.participant_id}")

            if drain_local_owners:
                timed_out = drain_workspace_resources(
                    key,
                    deadline=deadline,
                    cancel_check=cancel_check,
                    check_cancelled=lambda: _check_cancelled(cancel_check),
                )
                if timed_out is not None:
                    raise _timed_out(timed_out)

            _check_cancelled(cancel_check)
            with self._lock:
                slot = self._slots[key]
                slot.state = QuiesceState.DRAINED
        except CancelledProgress as exc:
            self._rollback_draining(key, token.generation)
            resume_workspace_room_tone(key, owner=self._owner_id)
            raise QuiesceRefused(
                str(exc) or "Workspace quiescence was cancelled.",
                code="project_busy",
                outcome=QuiesceOutcome.CANCELLED,
                retryable=True,
            ) from exc
        except BaseException:
            self._rollback_draining(key, token.generation)
            resume_workspace_room_tone(key, owner=self._owner_id)
            raise

        return QuiescedWorkspace(self, source=key, generation=token.generation)

    def _rollback_draining(self, key: Path, generation: int) -> None:
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                return
            if slot.state == QuiesceState.DRAINING and slot.generation == generation:
                slot.generation += 1
                slot.state = QuiesceState.ACTIVE
                slot.warmup_suspended = False

    def _resume_drained(self, key: Path, generation: int) -> int:
        from podcast_mcp.engines.room_tone_pool import resume_workspace_room_tone

        with self._lock:
            slot = self._slots.get(key)
            if slot is None or slot.generation != generation or slot.state != QuiesceState.DRAINED:
                raise RuntimeError("workspace is not drained at the expected generation")
            slot.generation += 1
            slot.state = QuiesceState.ACTIVE
            slot.retired = False
            slot.warmup_suspended = False
            new_gen = slot.generation
        resume_workspace_room_tone(key, owner=self._owner_id)
        return new_gen

    def _rebind_drained(self, source: Path, generation: int, destination: Path) -> int:
        from podcast_mcp.engines.room_tone_pool import resume_workspace_room_tone

        if source == destination:
            raise CodedValueError(
                "rebind destination must differ from source", code="move_dest_invalid"
            )
        with self._lock:
            src = self._slots.get(source)
            if src is None or src.generation != generation or src.state != QuiesceState.DRAINED:
                raise RuntimeError("workspace is not drained at the expected generation")
            src.retired = True
            src.state = QuiesceState.DRAINED
            src.warmup_suspended = True
            src.participants.clear()
            dest = self._slots.get(destination)
            if dest is None:
                new_gen = generation + 1
                self._slots[destination] = _WorkspaceSlot(
                    workspace=destination,
                    state=QuiesceState.ACTIVE,
                    generation=new_gen,
                    retired=False,
                    warmup_suspended=False,
                )
            else:
                new_gen = max(dest.generation, generation) + 1
                dest.generation = new_gen
                dest.state = QuiesceState.ACTIVE
                dest.retired = False
                dest.warmup_suspended = False
        resume_workspace_room_tone(source, owner=self._owner_id)
        resume_workspace_room_tone(destination, owner=self._owner_id)
        return new_gen

    def reactivate_vacated(self, workspace: Path | str) -> int | None:
        """Reopen a retired workspace slot at ``G + 1`` when a fresh episode occupies the path."""
        from podcast_mcp.engines.room_tone_pool import resume_workspace_room_tone

        key = normalize_workspace_path(workspace)
        new_gen: int | None = None
        with self._lock:
            slot = self._slots.get(key)
            if slot is not None and slot.retired and slot.state == QuiesceState.DRAINED:
                slot.generation += 1
                slot.state = QuiesceState.ACTIVE
                slot.retired = False
                slot.warmup_suspended = False
                new_gen = slot.generation
        if new_gen is not None:
            resume_workspace_room_tone(key, owner=self._owner_id)
        return new_gen

    def suspend_target(self, workspace: Path | str) -> None:
        """Suspend warmups and announcements on a relocation target until commit or rollback."""
        from podcast_mcp.engines.room_tone_pool import pause_workspace_room_tone

        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                slot = _WorkspaceSlot(workspace=key, warmup_suspended=True)
                self._slots[key] = slot
            else:
                slot.warmup_suspended = True
        pause_workspace_room_tone(key, owner=self._owner_id)

    def release_target(self, workspace: Path | str) -> None:
        """Release target warmup suspension after a cancelled or rolled-back relocation."""
        from podcast_mcp.engines.room_tone_pool import resume_workspace_room_tone

        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            if slot is not None:
                if slot.state != QuiesceState.ACTIVE and not slot.retired:
                    slot.generation += 1
                    slot.state = QuiesceState.ACTIVE
                slot.warmup_suspended = False
        resume_workspace_room_tone(key, owner=self._owner_id)

    def drain_destination(
        self,
        workspace: Path | str,
        *,
        deadline: float,
        cancel_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Drain any resources opened under ``workspace`` before reverse rename on rollback."""
        from podcast_mcp.engines.room_tone_pool import pause_workspace_room_tone
        from podcast_mcp.services.app.workspace_release import drain_workspace_resources

        key = normalize_workspace_path(workspace)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                slot = _WorkspaceSlot(
                    workspace=key, state=QuiesceState.DRAINING, warmup_suspended=True
                )
                self._slots[key] = slot
            else:
                slot.state = QuiesceState.DRAINING
                slot.warmup_suspended = True
            token = WorkspaceGeneration(key, slot.generation)
            participants = [entry.participant for entry in slot.participants.values()]
        pause_workspace_room_tone(key, owner=self._owner_id)
        for participant in participants:
            participant.request_drain(token, deadline)
        for participant in participants:
            if not _wait_participant(
                participant, token, deadline=deadline, cancel_check=cancel_check
            ):
                return False
        try:
            timed_out = drain_workspace_resources(key, deadline=deadline, cancel_check=cancel_check)
        except (QuiesceRefused, CancelledProgress):
            return False
        return timed_out is None

    def tracks_workspace(self, workspace: Path | str) -> bool:
        key = normalize_workspace_path(workspace)
        with self._lock:
            return key in self._slots

    def reset_for_tests(self) -> None:
        from podcast_mcp.engines.room_tone_pool import clear_room_tone_pause_owner

        with self._lock:
            self._slots.clear()
        clear_room_tone_pause_owner(self._owner_id)


_REGISTRY_LOCK = threading.Lock()
_ACTIVE_COORDINATORS: weakref.WeakSet[WorkspaceQuiescenceCoordinator] = weakref.WeakSet()
_COORDINATOR = WorkspaceQuiescenceCoordinator()


def get_quiescence_coordinator() -> WorkspaceQuiescenceCoordinator:
    """Return the process-wide ``WorkspaceQuiescenceCoordinator`` singleton."""
    return _COORDINATOR


def _coordinators_snapshot() -> tuple[WorkspaceQuiescenceCoordinator, ...]:
    with _REGISTRY_LOCK:
        return tuple(_ACTIVE_COORDINATORS)


def current_workspace_generation(workspace: Path | str) -> int:
    """Return the highest active generation tracked for ``workspace`` across live coordinators."""
    coords = _coordinators_snapshot()
    tracked = [
        coord.current_generation(workspace) for coord in coords if coord.tracks_workspace(workspace)
    ]
    if tracked:
        return max(tracked)
    return _COORDINATOR.current_generation(workspace)


def is_workspace_admitting(workspace: Path | str, *, generation: int | None = None) -> bool:
    """True when every live coordinator in this process admits ``workspace``."""
    coords = _coordinators_snapshot()
    if not all(coord.is_admitting(workspace) for coord in coords):
        return False
    if generation is None:
        return True
    return generation == current_workspace_generation(workspace)


def assert_workspace_admitted(
    workspace: Path | str, *, generation: int | None = None
) -> WorkspaceGeneration:
    """Assert every live coordinator admits ``workspace``; return the current generation token."""
    coords = _coordinators_snapshot()
    for coord in coords:
        coord.assert_admitted(workspace)
    key = normalize_workspace_path(workspace)
    current = current_workspace_generation(key)
    if generation is not None and generation != current:
        raise WorkspaceQuiescingError(
            workspace=key,
            generation=generation,
            expected_generation=current,
        )
    return WorkspaceGeneration(key, current)


def is_workspace_warmup_suspended(workspace: Path | str) -> bool:
    """True when any live coordinator has suspended warmups/announcements on ``workspace``."""
    return any(coord.is_warmup_suspended(workspace) for coord in _coordinators_snapshot())


@contextmanager
def quiesce_workspace(
    workspace: Path | str,
    *,
    timeout_sec: float = DEFAULT_QUIESCE_TIMEOUT_SEC,
    cancel_check: Callable[[], bool] | None = None,
    busy_check: Callable[[], None] | None = None,
    drain_local_owners: bool = True,
) -> Iterator[QuiescedWorkspace]:
    """Context manager wrapper around ``get_quiescence_coordinator().prepare_and_drain``."""
    quiesced = _COORDINATOR.prepare_and_drain(
        workspace,
        timeout_sec=timeout_sec,
        cancel_check=cancel_check,
        busy_check=busy_check,
        drain_local_owners=drain_local_owners,
    )
    try:
        yield quiesced
    finally:
        quiesced.abort()

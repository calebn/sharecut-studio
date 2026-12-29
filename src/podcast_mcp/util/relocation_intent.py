"""Durable crash-recovery intents and empty-reservation helpers for workspace relocation."""

from __future__ import annotations

import os
import sqlite3
import uuid
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from podcast_mcp.util import workspace_admission
from podcast_mcp.util.sqlite_open import open_lock_sqlite
from podcast_mcp.util.workspace_admission import (
    _DEFAULT_TIMEOUT,
    RelocationOwnership,
    WorkspaceAuthorityError,
    WorkspaceRef,
)

RelocationPhase = Literal["prepared", "renamed", "repointing", "rolling_back", "ambiguous"]
_VALID_RELOCATION_PHASES = frozenset(
    {"prepared", "renamed", "repointing", "rolling_back", "ambiguous"}
)
_RELOCATIONS_DB_NAME = "relocations.sqlite"


@dataclass(frozen=True)
class RelocationIntent:
    """Durable crash-recovery intent for one in-flight workspace relocation."""

    intent_id: str
    source_path: Path
    target_path: Path
    directory_identity: str
    source_generation: str
    target_generation: str
    reservation_identity: str | None
    phase: RelocationPhase
    created_at: str
    updated_at: str


def _dir_has_entries(path: Path) -> bool:
    return any(path.iterdir())


def _remove_owned_empty_reservation(
    location: Path,
    conn: sqlite3.Connection,
    reservation: WorkspaceRef,
    *,
    reservation_identity: str | None = None,
) -> bool:
    if reservation.path != location or location.is_symlink() or not location.is_dir():
        return False
    live_id = workspace_admission._safe_directory_identity(location)
    if live_id is None:
        return False
    if reservation_identity is not None:
        if live_id != reservation_identity:
            return False
    elif workspace_admission._read_identity(conn) != (live_id, reservation.generation):
        return False
    try:
        if _dir_has_entries(location):
            return False
        os.rmdir(location)
    except OSError:
        return False
    workspace_admission._clear_identity(conn)
    return True


def release_empty_reservation(
    reservation: WorkspaceRef,
    *,
    reservation_identity: str | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> bool:
    """Remove ``reservation.path`` only when it still holds this exact empty reservation."""
    location = workspace_admission._location(reservation.path)
    if location != reservation.path:
        return False
    with workspace_admission._exclusive_paths((location,), timeout=timeout) as connections:
        return _remove_owned_empty_reservation(
            location,
            connections[location],
            reservation,
            reservation_identity=reservation_identity,
        )


def verify_empty_reservation(ownership: RelocationOwnership, reservation: WorkspaceRef) -> str:
    """Confirm ``ownership.target_ref.path`` still holds our exact empty reservation."""
    if not ownership.is_active:
        raise RuntimeError("relocation ownership is no longer available to this caller")
    target_path = ownership.target_ref.path
    if reservation.path != target_path or target_path.is_symlink() or not target_path.is_dir():
        raise FileExistsError(f"{target_path} no longer holds the empty reservation")
    res_identity = workspace_admission._directory_identity(target_path, require_birth=True)
    try:
        non_empty = _dir_has_entries(target_path)
    except OSError as exc:
        raise FileExistsError(f"{target_path} no longer holds the empty reservation") from exc
    if (
        res_identity is None
        or workspace_admission._read_identity(ownership._target_connection())
        != (res_identity, reservation.generation)
        or non_empty
    ):
        raise FileExistsError(f"{target_path} no longer holds the empty reservation")
    return res_identity


def cleanup_empty_reservation(
    ownership: RelocationOwnership,
    reservation: WorkspaceRef,
    *,
    reservation_identity: str | None = None,
) -> bool:
    """Remove ``ownership.target_ref.path`` only if it is still our exact empty reservation."""
    if not ownership.is_active:
        return False
    return _remove_owned_empty_reservation(
        ownership.target_ref.path,
        ownership._target_connection(),
        reservation,
        reservation_identity=reservation_identity,
    )


def _relocations_db_path() -> Path:
    return workspace_admission._authority_root() / _RELOCATIONS_DB_NAME


def _connect_relocations(*, timeout: float = _DEFAULT_TIMEOUT) -> sqlite3.Connection:
    db = _relocations_db_path()
    conn = open_lock_sqlite(db, timeout=timeout)
    try:
        if (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'relocation_intents'"
            ).fetchone()
            is None
        ):
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS relocation_intents ("
                "intent_id TEXT PRIMARY KEY, "
                "source_path TEXT NOT NULL, "
                "target_path TEXT NOT NULL, "
                "directory_identity TEXT NOT NULL, "
                "source_generation TEXT NOT NULL, "
                "target_generation TEXT NOT NULL, "
                "reservation_identity TEXT, "
                "phase TEXT NOT NULL, "
                "created_at TEXT NOT NULL, "
                "updated_at TEXT NOT NULL)"
            )
            conn.commit()
    except BaseException:
        with suppress(sqlite3.Error):
            conn.rollback()
        conn.close()
        raise
    return conn


def _validate_phase(phase: str) -> RelocationPhase:
    if phase not in _VALID_RELOCATION_PHASES:
        raise ValueError(f"invalid relocation phase: {phase!r}")
    return cast("RelocationPhase", phase)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def record_relocation_intent(
    *,
    source_path: Path,
    target_path: Path,
    directory_identity: str,
    source_generation: str,
    target_generation: str,
    reservation_identity: str | None = None,
    phase: RelocationPhase = "prepared",
    intent_id: str | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> RelocationIntent:
    """Persist a durable relocation intent under the workspace authority store."""
    validated = _validate_phase(phase)
    resolved_source = source_path.resolve()
    resolved_target = target_path.resolve()
    now = _now_iso()
    intent = RelocationIntent(
        intent_id=intent_id or uuid.uuid4().hex,
        source_path=resolved_source,
        target_path=resolved_target,
        directory_identity=directory_identity,
        source_generation=source_generation,
        target_generation=target_generation,
        reservation_identity=reservation_identity,
        phase=validated,
        created_at=now,
        updated_at=now,
    )
    try:
        with closing(_connect_relocations(timeout=timeout)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO relocation_intents ("
                "intent_id, source_path, target_path, directory_identity, "
                "source_generation, target_generation, reservation_identity, "
                "phase, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    intent.intent_id,
                    str(intent.source_path),
                    str(intent.target_path),
                    intent.directory_identity,
                    intent.source_generation,
                    intent.target_generation,
                    intent.reservation_identity,
                    intent.phase,
                    intent.created_at,
                    intent.updated_at,
                ),
            )
            conn.commit()
    except sqlite3.Error as exc:
        raise workspace_admission._busy_or_unavailable(exc) from exc
    return intent


def update_relocation_phase(
    intent_id: str,
    phase: RelocationPhase,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
) -> None:
    """Advance or mark the phase of one persisted relocation intent."""
    validated = _validate_phase(phase)
    now = _now_iso()
    try:
        with closing(_connect_relocations(timeout=timeout)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE relocation_intents SET phase = ?, updated_at = ? WHERE intent_id = ?",
                (validated, now, intent_id),
            )
            conn.commit()
    except sqlite3.Error as exc:
        raise workspace_admission._busy_or_unavailable(exc) from exc


def clear_relocation_intent(intent_id: str, *, timeout: float = _DEFAULT_TIMEOUT) -> None:
    """Delete one completed or rolled-back relocation intent."""
    if not _relocations_db_path().is_file():
        return
    try:
        with closing(_connect_relocations(timeout=timeout)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM relocation_intents WHERE intent_id = ?", (intent_id,))
            conn.commit()
    except sqlite3.Error as exc:
        raise workspace_admission._busy_or_unavailable(exc) from exc


def list_relocation_intents(*, timeout: float = _DEFAULT_TIMEOUT) -> list[RelocationIntent]:
    """Return every persisted relocation intent, oldest first. Never creates the DB on empty read."""
    if not _relocations_db_path().is_file():
        return []
    try:
        with closing(_connect_relocations(timeout=timeout)) as conn:
            rows = conn.execute(
                "SELECT intent_id, source_path, target_path, directory_identity, "
                "source_generation, target_generation, reservation_identity, "
                "phase, created_at, updated_at "
                "FROM relocation_intents ORDER BY created_at ASC, intent_id ASC"
            ).fetchall()
    except sqlite3.Error as exc:
        raise workspace_admission._busy_or_unavailable(exc) from exc
    return [
        RelocationIntent(
            intent_id=str(row[0]),
            source_path=Path(row[1]),
            target_path=Path(row[2]),
            directory_identity=str(row[3]),
            source_generation=str(row[4]),
            target_generation=str(row[5]),
            reservation_identity=None if row[6] is None else str(row[6]),
            phase=_validate_phase(str(row[7])),
            created_at=str(row[8]),
            updated_at=str(row[9]),
        )
        for row in rows
    ]


def find_ambiguous_relocation(*paths: Path) -> RelocationIntent | None:
    """Return the first ``ambiguous`` relocation intent matching any normalized path in ``paths``."""
    if not paths or not _relocations_db_path().is_file():
        return None
    wanted = {workspace_admission._location(path) for path in paths}
    for intent in list_relocation_intents():
        if intent.phase != "ambiguous":
            continue
        if (
            workspace_admission._location(intent.source_path) in wanted
            or workspace_admission._location(intent.target_path) in wanted
        ):
            return intent
    return None


def is_relocating(path: Path) -> bool:
    """Whether a move from or to *path* isn't finished, also one that a crash cut off.

    It doesn't wait: while the list of moves is written, it raises ``WorkspaceBusyError``.
    """
    wanted = workspace_admission._location(path)
    return any(
        wanted == workspace_admission._location(place)
        for intent in list_relocation_intents(timeout=0)
        for place in (intent.source_path, intent.target_path)
    )


def _probe_directory_state(path: Path) -> tuple[bool, str | None]:
    if not os.path.lexists(path):
        return False, None
    if path.is_symlink() or not path.is_dir():
        return True, None
    try:
        return True, workspace_admission._directory_identity(path, require_birth=True)
    except (OSError, WorkspaceAuthorityError):
        return True, None


def reconcile_relocation_authority(
    intent: RelocationIntent, *, timeout: float = 5.0
) -> Literal["at_target", "at_source", "ambiguous"]:
    """Reconcile lease authority for one unfinished relocation intent under both path gates."""
    source_loc = workspace_admission._location(intent.source_path)
    target_loc = workspace_admission._location(intent.target_path)
    if source_loc == target_loc:
        update_relocation_phase(intent.intent_id, "ambiguous", timeout=timeout)
        return "ambiguous"
    with workspace_admission._exclusive_paths(
        tuple(sorted((source_loc, target_loc))), timeout=timeout
    ) as connections:
        source_exists, source_id = _probe_directory_state(source_loc)
        target_exists, target_id = _probe_directory_state(target_loc)
        source_conn = connections[source_loc]
        target_conn = connections[target_loc]

        if target_id == intent.directory_identity and not source_exists:
            workspace_admission._clear_identity(source_conn)
            workspace_admission._set_identity(
                target_conn, intent.directory_identity, intent.target_generation
            )
            target_conn.commit()
            return "at_target"

        if source_id == intent.directory_identity:
            if not target_exists:
                if workspace_admission._read_identity(target_conn) is not None:
                    workspace_admission._clear_identity(target_conn)
                workspace_admission._set_identity(
                    source_conn, intent.directory_identity, intent.source_generation
                )
                source_conn.commit()
                return "at_source"
            if (
                intent.reservation_identity is not None
                and target_id == intent.reservation_identity
                and not _dir_has_entries(target_loc)
            ):
                try:
                    os.rmdir(target_loc)
                except OSError:
                    update_relocation_phase(intent.intent_id, "ambiguous", timeout=timeout)
                    return "ambiguous"
                workspace_admission._clear_identity(target_conn)
                workspace_admission._set_identity(
                    source_conn, intent.directory_identity, intent.source_generation
                )
                source_conn.commit()
                return "at_source"

        update_relocation_phase(intent.intent_id, "ambiguous", timeout=timeout)
        return "ambiguous"

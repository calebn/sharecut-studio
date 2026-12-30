"""Host-local sqlite registry for unique public share tokens.

``share_token`` values are **globally unique** while present in either the
**active** or **cooldown** pool. Multi-host deployments must eventually claim
tokens via the relay; until then this per-host DB is the UNIQUE authority.

Call sites depend on :class:`ShareRegistryProtocol` so a future relay/HTTP
backend can plug in without rewriting ``ShareService``.

See docs/share-tokens.md and docs/persistence.md.
"""

from __future__ import annotations

import contextlib
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from coolname import generate_slug

from podcast_mcp import settings
from podcast_mcp.services.collaboration import share_registry_listen as _srl
from podcast_mcp.services.collaboration import share_registry_pause as _srp
from podcast_mcp.services.collaboration import share_registry_revoke as _srr
from podcast_mcp.services.collaboration.share_registry_listen import RepinOutcome
from podcast_mcp.services.collaboration.share_registry_schema import _SCHEMA as _SCHEMA
from podcast_mcp.services.collaboration.share_registry_schema import (
    FINALIZE_LEASE as FINALIZE_LEASE,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    LAST_USED_TOUCH_MIN_INTERVAL as LAST_USED_TOUCH_MIN_INTERVAL,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    MAX_RESTORABLE_WINDOW as MAX_RESTORABLE_WINDOW,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    RECORD_REVIEW_VERSION_SENTINEL as RECORD_REVIEW_VERSION_SENTINEL,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    SHARE_COOLDOWN_DAYS as SHARE_COOLDOWN_DAYS,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    SHARE_KIND_RECORD as SHARE_KIND_RECORD,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    SHARE_KIND_REVIEW as SHARE_KIND_REVIEW,
)
from podcast_mcp.services.collaboration.share_registry_schema import SHARE_KINDS as SHARE_KINDS
from podcast_mcp.services.collaboration.share_registry_schema import (
    SHARE_TOKEN_IS_GLOBALLY_UNIQUE as SHARE_TOKEN_IS_GLOBALLY_UNIQUE,
)
from podcast_mcp.services.collaboration.share_registry_schema import PendingRevoke as PendingRevoke
from podcast_mcp.services.collaboration.share_registry_schema import (
    RecordRoomConflictError as RecordRoomConflictError,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    RestoreWindowClosedError as RestoreWindowClosedError,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    ShareExpiredError as ShareExpiredError,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    ShareRegistryProtocol as ShareRegistryProtocol,
)
from podcast_mcp.services.collaboration.share_registry_schema import _apply_schema as _apply_schema
from podcast_mcp.services.collaboration.share_registry_schema import (
    _decode_workspace as _decode_workspace,
)
from podcast_mcp.services.collaboration.share_registry_schema import _iso as _iso
from podcast_mcp.services.collaboration.share_registry_schema import (
    _recording_secret as _recording_secret,
)
from podcast_mcp.services.collaboration.share_registry_schema import lease_held as lease_held
from podcast_mcp.services.collaboration.share_registry_schema import parse_iso as parse_iso
from podcast_mcp.services.collaboration.share_registry_schema import (
    share_hard_expired as share_hard_expired,
)
from podcast_mcp.services.collaboration.share_registry_schema import (
    share_is_usable as share_is_usable,
)
from podcast_mcp.services.collaboration.share_registry_schema import utc_now as utc_now
from podcast_mcp.services.collaboration.share_registry_schema import window_ended as window_ended
from podcast_mcp.services.collaboration.share_results import ShareRegistryRow
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.registry_backup import _anchor_path, publish_registry_backup
from podcast_mcp.util.registry_cleanup import cleanup
from podcast_mcp.util.registry_privacy import registry_privacy
from podcast_mcp.util.sqlite_open import (
    close_sqlite_connection,
    open_sqlite,
    sqlite_connection_finalizer,
)
from podcast_mcp.util.sqlite_tx import SQLITE_SIDECARS, immediate_transaction


def _resolve_registry_path(path: str | Path) -> Path:
    return _anchor_path(Path(path).expanduser())


def default_share_registry_db_path() -> Path:
    """Path to the host share registry sqlite DB.

    Prefer pinning with ``PODCAST_SHARE_REGISTRY``; the override is used
    verbatim (whatever its suffix) so every caller opens the same file.
    """
    override = settings.value("PODCAST_SHARE_REGISTRY")
    if override:
        return _resolve_registry_path(override)
    return _resolve_registry_path(host_platform.data_roots().state / "share_registry.sqlite")


class SqliteShareRegistry:
    """Sqlite active + cooldown pools for public share tokens.

    Callers pass and receive absolute resolved workspace paths. The table stores the form
    :func:`host_platform.to_stored` gives, so a row survives the app container moving. Every
    argument that names a workspace is encoded here, and a stored value is decoded only where a
    row leaves the registry: :meth:`get_active`, :meth:`list_active_for_workspace`,
    :meth:`restore_group`, :meth:`list_pending` and :meth:`claim_due`. A row whose value cannot
    be decoded is unresolvable: an active one is invisible to those readers and keeps its slug
    reserved until revoked or demoted by :meth:`demote_expired_unresolvable_active`, and a pending
    one is dropped by :meth:`finalize_unresolvable_pending`.
    """

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = (
            _anchor_path(db_path) if db_path is not None else default_share_registry_db_path()
        )
        self._lock = threading.RLock()
        self._conn = self._open_connection()
        self._connection_finalizer = sqlite_connection_finalizer(self, self._conn, lock=self._lock)
        self._connection_failed = False

    @contextlib.contextmanager
    def _private_files(self, *, create: bool = False) -> Iterator[Callable[[], None]]:
        names = tuple(self.db_path.name + suffix for suffix in ("", *SQLITE_SIDECARS))
        with registry_privacy(self.db_path.parent, names, create=create) as verify:
            yield verify

    def _open_connection(self) -> sqlite3.Connection:
        connection = None
        try:
            with self._private_files(create=True) as verify:
                connection = open_sqlite(
                    self.db_path, row_factory=sqlite3.Row, verify=verify, setup=_apply_schema
                )
            return connection
        except BaseException:
            if connection is not None:
                with contextlib.suppress(BaseException):
                    connection.close()
            raise

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    @contextlib.contextmanager
    def _ready_connection(self) -> Iterator[None]:
        with self._lock:
            if self._connection_failed:
                connection = self._open_connection()
                cleanup = sqlite_connection_finalizer(self, connection, lock=self._lock)
                self._conn = connection
                self._connection_finalizer = cleanup
                self._connection_failed = False
            with self._private_files():
                yield

    @contextlib.contextmanager
    def _write_transaction(self) -> Iterator[None]:
        try:
            with immediate_transaction(self._conn):
                yield
        except BaseException:
            self._connection_failed = True
            with contextlib.suppress(BaseException):
                close_sqlite_connection(self._conn, self._connection_finalizer)
            raise

    def recording_key_secret(self) -> bytes:
        """Return the host-local key secret, initializing the singleton atomically."""
        with self._ready_connection():
            row = self._conn.execute(
                "SELECT secret FROM recording_key_secret WHERE singleton = 1"
            ).fetchone()
            if row is not None:
                return _recording_secret(row)
            with self._write_transaction():
                row = self._conn.execute(
                    "SELECT secret FROM recording_key_secret WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    secret = secrets.token_bytes(32)
                    self._conn.execute(
                        "INSERT INTO recording_key_secret (singleton, secret) VALUES (1, ?)",
                        (secret,),
                    )
                else:
                    secret = _recording_secret(row)
            return secret

    def purge_expired_cooldown(self, *, now: datetime | None = None) -> int:
        """Drop cooldown rows whose reserved_until has passed. Returns count."""
        moment = now or utc_now()
        with self._ready_connection(), self._write_transaction():
            return _srr.purge_expired_cooldown_rows(self._conn, moment)

    def is_reserved(self, token: str, *, now: datetime | None = None) -> bool:
        """True if token is active or still in cooldown."""
        moment = now or utc_now()
        with self._ready_connection(), self._write_transaction():
            _srr.purge_expired_cooldown_rows(self._conn, moment)
            return _srr.is_token_reserved(self._conn, token, moment)

    def get_active(self, token: str) -> ShareRegistryRow | None:
        with self._ready_connection():
            row = self._conn.execute(
                "SELECT * FROM active_shares WHERE token = ?", (token,)
            ).fetchone()
            workspace = None if row is None else _decode_workspace(row["project_workspace"])
            return None if workspace is None else self._active_row_to_dict(row, workspace)

    def list_active_for_workspace(self, project_workspace: str) -> list[ShareRegistryRow]:
        """Active rows minted for one episode workspace (the host's share list)."""
        with self._ready_connection():
            rows = self._conn.execute(
                "SELECT * FROM active_shares WHERE project_workspace = ?",
                (host_platform.to_stored(project_workspace),),
            ).fetchall()
            return [
                self._active_row_to_dict(row, workspace)
                for row in rows
                if (workspace := _decode_workspace(row["project_workspace"])) is not None
            ]

    def claim_active(self, share: Mapping[str, Any]) -> None:
        """Insert an active share with its ``id``. Raises ``ValueError`` if token is reserved."""
        now = utc_now()
        with self._ready_connection(), self._write_transaction():
            _srr.claim_active_row(self._conn, share, now=now)

    def rebase_workspace(self, old: str, new: str) -> int:
        """Point every row of workspace ``old`` at ``new`` in one transaction."""
        old_stored, new_stored = host_platform.to_stored(old), host_platform.to_stored(new)
        with self._ready_connection(), self._write_transaction():
            return _srl.rebase_workspace_rows(self._conn, old_stored, new_stored)

    def release_claim(self, token: str) -> bool:
        """Drop an active claim without cooldown (create rollback)."""
        with self._ready_connection(), self._write_transaction():
            self._conn.execute("DELETE FROM pending_repins WHERE token = ?", (token,))
            cur = self._conn.execute("DELETE FROM active_shares WHERE token = ?", (token,))
            return int(cur.rowcount or 0) > 0

    def upsert_active_metadata(self, row: Mapping[str, Any]) -> None:
        """Overwrite the active row's fields from ``row`` (no-op if the token is not active)."""
        token = str(row.get("token") or "")
        if not token:
            return
        kind = str(row.get("kind") or SHARE_KIND_REVIEW)
        if kind not in SHARE_KINDS:
            raise CodedValueError(
                f"unknown share kind {kind!r}. Use a supported share kind.",
                code="share_kind_invalid",
            )
        stored = host_platform.to_stored(str(row["project_workspace"]))
        with self._ready_connection(), self._write_transaction():
            _srl.upsert_active_share_row(
                self._conn, token=token, stored_workspace=stored, row=row, kind=kind
            )

    def touch_last_used(
        self,
        token: str,
        *,
        now: datetime | None = None,
        min_interval: timedelta = LAST_USED_TOUCH_MIN_INTERVAL,
    ) -> str | None:
        """Update last_used_at if older than *min_interval*. Returns new ISO or None."""
        moment = now or utc_now()
        with self._ready_connection(), self._write_transaction():
            return _srr.touch_last_used_row(
                self._conn, token, moment=moment, min_interval=min_interval
            )

    def demote_to_cooldown(
        self,
        token: str,
        *,
        reason: str,
        now: datetime | None = None,
        cooldown_days: int = SHARE_COOLDOWN_DAYS,
    ) -> bool:
        """Move active → cooldown. Returns False if token was not active."""
        moment = now or utc_now()
        with self._ready_connection(), self._write_transaction():
            return _srr.demote_to_cooldown_row(
                self._conn, token, reason=reason, moment=moment, cooldown_days=cooldown_days
            )

    def begin_pending_revoke(
        self,
        tokens: Sequence[str],
        *,
        project_workspace: str,
        group_id: str,
        window: timedelta,
        now: datetime | None = None,
    ) -> list[PendingRevoke]:
        """Kill active links of one workspace at once but keep a snapshot so they can return.

        One transaction: each active row is snapshotted into ``pending_revokes``, deleted, and
        replaced by the usual ``revoked`` cooldown row, so the token stays reserved. The group
        shares one ``restorable_until``: ``now + window`` capped at the earliest ``expires_at``.
        Tokens that are not active in that workspace are skipped.
        """
        with self._ready_connection(), self._write_transaction():
            return _srr.begin_pending_revoke_rows(
                self._conn,
                tokens,
                project_workspace=project_workspace,
                group_id=group_id,
                window=window,
                moment=now or utc_now(),
            )

    def restore_group(
        self,
        group_id: str,
        *,
        project_workspace: str | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Put every token of a pending group back, or raise; ``[]`` when nothing is pending.

        Compare-and-set in one transaction: the pending rows are deleted only while the window
        is open and no finalize holds a lease, so a concurrent finalize and restore cannot both
        win. The snapshot returns with its original token and id.
        """
        with self._ready_connection(), self._write_transaction():
            return _srr.restore_group_rows(
                self._conn,
                group_id,
                project_workspace=project_workspace,
                moment=now or utc_now(),
            )

    def claim_due(
        self,
        *,
        now: datetime | None = None,
        lease: timedelta = FINALIZE_LEASE,
        project_workspace: str | None = None,
        group_id: str | None = None,
        force: bool = False,
    ) -> list[PendingRevoke]:
        """Lease the pending rows whose window ended (or any of ``group_id`` when ``force``).

        A row whose lease is still running is skipped; one whose lease lapsed is claimed again,
        so a finalize that crashed is retried (effects are at-least-once).
        """
        with self._ready_connection(), self._write_transaction():
            return _srr.claim_due_rows(
                self._conn,
                moment=now or utc_now(),
                lease=lease,
                project_workspace=project_workspace,
                group_id=group_id,
                force=force,
            )

    def complete_finalize(self, tokens: Sequence[str]) -> None:
        """Drop leased pending rows after their effects ran."""
        with self._ready_connection(), self._write_transaction():
            _srr.complete_finalize_tokens(self._conn, tokens)

    def list_pending(self, project_workspace: str | None = None) -> list[PendingRevoke]:
        with self._ready_connection():
            return _srr.list_pending_rows(self._conn, project_workspace)

    def finalize_unresolvable_pending(self) -> int:
        """Drop pending rows whose workspace cannot be decoded; their slugs stay in cooldown.

        Such a row cannot be restored to a folder that does not exist, and its effects (media,
        room end) have no workspace to run in, so the sweep finishes it here. Returns the count.
        """
        with self._ready_connection(), self._write_transaction():
            return _srr.finalize_unresolvable_rows(self._conn)

    def demote_expired_unresolvable_active(self, *, now: datetime | None = None) -> int:
        """Demote active rows past their expiry whose workspace cannot be decoded.

        Only a lookup demotes an expired link, and an unresolvable row is invisible to lookups,
        so the sweep does it here. The slug then follows the normal cooldown. Returns the count.
        """
        moment = now or utc_now()
        with self._ready_connection(), self._write_transaction():
            return _srr.demote_expired_unresolvable_rows(self._conn, moment)

    def known_tokens(self) -> frozenset[str]:
        """Every token the registry holds: active, cooldown, pending revoke, and pending repin."""
        with self._ready_connection():
            return _srr.known_tokens_set(self._conn)

    def repin_active_share(
        self,
        token: str,
        *,
        project_workspace: str,
        new_version_id: str,
        window: timedelta,
        now: datetime | None = None,
    ) -> RepinOutcome:
        moment, stored = now or utc_now(), host_platform.to_stored(project_workspace)
        with self._ready_connection(), self._write_transaction():
            return _srl.repin_active_share(
                self._conn,
                token=token,
                stored_workspace=stored,
                new_version_id=new_version_id,
                window=window,
                moment=moment,
                parse_iso_fn=parse_iso,
                iso_fn=_iso,
                expired_error_factory=lambda: ShareExpiredError(
                    "this link has expired and cannot be updated."
                ),
            )

    def undo_repin(
        self, token: str, *, project_workspace: str, now: datetime | None = None
    ) -> tuple[str, str]:
        moment, stored = now or utc_now(), host_platform.to_stored(project_workspace)
        with self._ready_connection(), self._write_transaction():
            return _srl.undo_repin(
                self._conn,
                token=token,
                stored_workspace=stored,
                moment=moment,
                lease_held_fn=lease_held,
                window_ended_fn=window_ended,
                closed_error_factory=RestoreWindowClosedError,
                is_reserved_fn=lambda tok, dt: _srr.is_token_reserved(self._conn, tok, dt),
            )

    def sweep_repins(
        self, *, project_workspace: str | None = None, now: datetime | None = None
    ) -> int:
        moment = now or utc_now()
        stored = None if project_workspace is None else host_platform.to_stored(project_workspace)
        with self._ready_connection(), self._write_transaction():
            return _srl.sweep_due_repins(
                self._conn,
                stored_workspace=stored,
                moment=moment,
                lease_held_fn=lease_held,
                window_ended_fn=window_ended,
                decode_workspace_fn=_decode_workspace,
            )

    def mark_deliver_listen(self, token: str, *, project_workspace: str) -> bool:
        """Copy ``deliver_listen = 1`` onto an active row repaired from sidecar."""
        stored = host_platform.to_stored(project_workspace)
        with self._ready_connection(), self._write_transaction():
            return _srl.mark_deliver_listen_row(self._conn, token=token, stored_workspace=stored)

    def set_paused(
        self, token: str, *, project_workspace: str, paused: bool, paused_at: str | None = None
    ) -> ShareRegistryRow:
        stored = host_platform.to_stored(project_workspace)
        with self._ready_connection(), self._write_transaction():
            row = _srp.set_active_share_paused(self._conn, token, stored, paused, paused_at)
            return self._active_row_to_dict(row, project_workspace)

    def backup_to_new(self, dest: Path) -> Path:
        """Publish a standalone SQLite backup at a new name in a trusted private directory."""
        with self._ready_connection():
            return publish_registry_backup(self.db_path, Path(dest), self._snapshot)

    def _snapshot(self, path: Path) -> None:
        connection = sqlite3.connect(str(path), isolation_level=None)
        try:
            self._conn.backup(connection)
            mode = connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if str(mode).lower() != "delete":
                raise OSError("registry snapshot cannot be made standalone")
        finally:
            cleanup([connection.close])

    @staticmethod
    def _active_row_to_dict(row: sqlite3.Row, workspace: str) -> ShareRegistryRow:
        return _srl.row_to_share_dict(row, workspace, default_kind=SHARE_KIND_REVIEW)


_registry_singleton: SqliteShareRegistry | None = None
_registry_lock = threading.Lock()


def reset_share_registry_for_tests() -> None:
    """Close the process singleton (tests that change env paths)."""
    global _registry_singleton
    with _registry_lock:
        if _registry_singleton is not None:
            _registry_singleton.close()
            _registry_singleton = None


def get_share_registry(db_path: Path | None = None) -> ShareRegistryProtocol:
    """Process-wide registry for the default path; ephemeral for any other *db_path*.

    *db_path* is used verbatim (no suffix rewrite). When its anchored spelling matches
    :func:`default_share_registry_db_path` the process singleton is returned so
    lookups do not open a second connection to the same file.
    """
    global _registry_singleton
    path = default_share_registry_db_path()
    if db_path is not None:
        requested = _resolve_registry_path(db_path)
        if requested != path:
            return SqliteShareRegistry(requested)
    with _registry_lock:
        if _registry_singleton is None or _registry_singleton.db_path != path:
            current = _registry_singleton
            candidate = SqliteShareRegistry(path)
            try:
                if current is not None:
                    current.close()
                _registry_singleton = candidate
            except BaseException:
                _registry_singleton = current
                cleanup([candidate.close])
                raise
        with _registry_singleton._ready_connection():
            return _registry_singleton


def claim_with_mint_retry(
    share_template: Mapping[str, Any],
    *,
    max_attempts: int = 32,
    registry: ShareRegistryProtocol | None = None,
) -> Mapping[str, Any]:
    """Assign a coolname token and claim it, retrying on reservation races."""
    reg = registry or get_share_registry()
    last_err: Exception | None = None
    for _ in range(max_attempts):
        row = dict(share_template)
        row["token"] = generate_slug(3)
        try:
            reg.claim_active(row)
            return row
        except ValueError as exc:
            last_err = exc
            continue
    raise RuntimeError("could not allocate unique share token") from last_err


def backup_share_registry(
    dest: Path | None = None,
    *,
    registry: ShareRegistryProtocol | None = None,
) -> Path:
    """Backup the host registry to *dest* (default: sibling timestamp and random suffix)."""
    reg = registry or get_share_registry()
    if dest is None:
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        dest = reg.db_path.with_name(
            f"{reg.db_path.stem}.{stamp}.{secrets.token_hex(8)}.bak.sqlite"
        )
    return reg.backup_to_new(Path(dest))

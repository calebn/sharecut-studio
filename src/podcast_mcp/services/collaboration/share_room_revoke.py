"""Revoke, restore and roll back the links of a record room."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from filelock import Timeout
from typing_extensions import TypedDict

from podcast_mcp.models.actor import HostAgent, peek_actor
from podcast_mcp.services.collaboration import share_pending
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.delegated_sharing import (
    record_delegated_sharing_activity,
    require_delegated_sharing_allowed,
    suppress_nested_sharing_activity,
)
from podcast_mcp.services.collaboration.review_shares import (
    drop_share,
    end_registry_only_share,
    list_room_shares,
    list_shares,
    registry_only_shares,
)
from podcast_mcp.services.collaboration.share_access import _row_kind
from podcast_mcp.services.collaboration.share_capabilities import (
    is_live_record_role,
    share_log_id,
)
from podcast_mcp.services.collaboration.share_registry import (
    SHARE_KIND_RECORD,
    RestoreWindowClosedError,
    get_share_registry,
    share_hard_expired,
)
from podcast_mcp.services.collaboration.share_revoke import ShareRevocation
from podcast_mcp.util.coded_error import (
    CodedKeyError,
)

log = logging.getLogger("podcast_mcp.services.collaboration.share")


def _row_live(row: dict[str, Any]) -> bool:
    return bool(row.get("token")) and not share_hard_expired(row)


class RestoredRoom(TypedDict):
    session_id: str
    restored: list[str]


class ShareRoomRevocation(ShareRevocation):
    def _live_other_record_rooms(self, session_id: str) -> Sequence[str]:
        rooms: dict[str, None] = {}
        for row in list_shares(self.ws.project):
            sid = str(row.get("session_id") or "")
            if (
                row.get("kind") == SHARE_KIND_RECORD
                and is_live_record_role(row.get("role"))
                and sid
                and sid != session_id
                and _row_live(row)
            ):
                rooms[sid] = None
        rooms |= {sid: None for sid, _ in self._registry_only_record_links() if sid != session_id}
        return list(rooms)

    def _registry_only_record_links(self) -> Sequence[tuple[str, str]]:
        """(session id, token) of live record links with no row in ``shares.json``."""
        links: list[tuple[str, str]] = []
        for row in registry_only_shares(self.ws.project.workspace_path()):
            sid = str(row.get("session_id") or "")
            if (
                _row_kind(row) == SHARE_KIND_RECORD
                and is_live_record_role(row.get("role"))
                and sid
                and row.get("token")
            ):
                links.append((sid, str(row["token"])))
        return links

    def _room_fully_revoked(self, session_id: str) -> bool:
        """Revoke the room's links; True only when each link live beforehand was revoked."""
        live = {
            str(row["token"])
            for row in list_room_shares(self.ws.project, session_id)
            if row.get("token")
        }
        live.update(token for sid, token in self._registry_only_record_links() if sid == session_id)
        return live <= set(self._revoke_room_tokens(session_id))

    def _rollback_room(self, session_id: str) -> None:
        from podcast_mcp.services.record import invalidate_record_session_cache

        # From the registry, which answers when ``shares.json`` is what failed the room.
        key = share_pending.workspace_key(self.ws)
        for row in get_share_registry().list_active_for_workspace(key):
            if row.get("session_id") != session_id or not is_live_record_role(row.get("role")):
                continue
            try:
                drop_share(self.ws.project, str(row["token"]))
            except Exception:
                log.exception("failed to roll back record share %s", share_log_id(row))
        invalidate_record_session_cache(self.ws.project)

    def _end_registry_only_room_links(self, session_id: str) -> Sequence[str]:
        """End the room's links that have no ``shares.json`` row; the tokens ended.

        No host listing shows such a link and it has no sidecar row to restore it from, so
        it is ended for good, even by a restorable revoke (#2329).
        """
        ended: list[str] = []
        for token in [t for sid, t in self._registry_only_record_links() if sid == session_id]:
            try:
                if end_registry_only_share(self.ws.project.workspace_path(), token):
                    ended.append(token)
            except Timeout:
                raise  # "Not found" would read as ended while the link still opens.
            except Exception:
                log.exception("failed to end a record link of room %s", session_id)
        return ended

    def _revoke_room_tokens(self, session_id: str) -> Sequence[str]:
        """Revoke the room's links. A link with no ``shares.json`` row (#2329) is ended too,
        since no host listing shows it and nothing else would end it."""
        rows = list_room_shares(self.ws.project, session_id)
        revoked = [*self._end_registry_only_room_links(session_id)]
        failure: Exception | None = None
        for row in rows:
            token = str(row.get("token") or "")
            if not token:
                continue
            try:
                with suppress_nested_sharing_activity():
                    self.revoke(token)
                revoked.append(token)
            except KeyError:
                continue  # ended meanwhile (a sweep or another revoke): nothing left to do
            except Timeout:
                raise
            except Exception as exc:
                failure = exc
                log.exception("failed to revoke record share %s", share_log_id(row))
        if not revoked:
            # "Not found" reads as ended, so a link that would not end says why.
            raise failure or KeyError(f"record room not found: {session_id}")
        return revoked

    def _visible_tokens(self, session_id: str, tokens: Sequence[str]) -> list[str]:
        """``tokens`` without the ones an assistant is not handed: they open again on restore."""
        if not isinstance(peek_actor(), HostAgent):
            return list(tokens)
        own = {
            str(row.get("token"))
            for row in list_room_shares(self.ws.project, session_id)
            if row.get("minted_by")
        }
        return [token for token in tokens if token in own]

    def revoke_room(
        self,
        session_id: str,
        *,
        restorable_for: float | None = None,
        now: datetime | None = None,
    ) -> _sr.RevokedRoom:
        """Revoke every token in the room. KeyError if none exist.

        With ``restorable_for`` (seconds, capped) the room's irreversible cleanup waits for
        the window end. A retry reports the existing deadline while the window is open and
        no finalize lease is held.
        """
        decision = require_delegated_sharing_allowed(self.ws.path, "revoke_record_room", now=now)
        with self._record_room_guard():
            if restorable_for is not None:
                parked = [
                    r
                    for r in share_pending.pending_rows(self.ws, session_id)
                    if r["kind"] == SHARE_KIND_RECORD
                ]
                if parked:
                    result: _sr.RevokedRoom = {
                        "session_id": session_id,
                        "revoked": self._visible_tokens(
                            session_id, sorted(r["token"] for r in parked)
                        ),
                    }
                    if until := share_pending.restorable_until(parked, now):
                        result["restorable_until"] = until
                        # A retried End reports the count the first End stored on the rows.
                        result["not_restorable"] = max(
                            (
                                int(row.get("room_not_restorable") or 0)
                                for row in list_room_shares(self.ws.project, session_id)
                            ),
                            default=0,
                        )
                    record_delegated_sharing_activity(
                        self.ws,
                        action="revoke_record_room",
                        outcome="applied",
                        grant_id=decision.grant_id,
                        details={"session_id": session_id, "revoked": True},
                        now=now,
                    )
                    return result
                parked_out = self._park_room(session_id, restorable_for, now)
                record_delegated_sharing_activity(
                    self.ws,
                    action="revoke_record_room",
                    outcome="applied",
                    grant_id=decision.grant_id,
                    details={"session_id": session_id, "revoked": True},
                    now=now,
                )
                return parked_out
            finalized = (
                share_pending.finalize_now(self.ws, session_id, now=now)
                if share_pending.has_pending(self.ws, session_id)
                else []
            )
            try:
                revoked = self._revoke_room_tokens(session_id)
            except KeyError:
                if not finalized and not share_pending.has_pending(self.ws, session_id):
                    raise
                record_delegated_sharing_activity(
                    self.ws,
                    action="revoke_record_room",
                    outcome="applied",
                    grant_id=decision.grant_id,
                    details={"session_id": session_id, "revoked": True},
                    now=now,
                )
                return {"session_id": session_id, "revoked": finalized}
            share_pending.end_room(self.ws, session_id)
            record_delegated_sharing_activity(
                self.ws,
                action="revoke_record_room",
                outcome="applied",
                grant_id=decision.grant_id,
                details={"session_id": session_id, "revoked": True},
                now=now,
            )
            return {"session_id": session_id, "revoked": [*finalized, *revoked]}

    def _park_room(self, session_id: str, window: float, now: datetime | None) -> _sr.RevokedRoom:
        rows = list_room_shares(self.ws.project, session_id)
        tokens = [str(row["token"]) for row in rows if row.get("token")]
        ended = self._end_registry_only_room_links(session_id)
        pending = share_pending.park(
            self.ws,
            tokens,
            group_id=session_id,
            window_sec=window,
            now=now,
            not_restorable=len(ended),
        )
        if not pending:
            if ended:
                # Only links with no sidecar row were live: ended for good, nothing to undo.
                share_pending.end_room(self.ws, session_id)
                self._invalidate_record_cache()
                return {
                    "session_id": session_id,
                    "revoked": sorted(ended),
                    "not_restorable": len(ended),
                }
            raise KeyError(f"record room not found: {session_id}")
        self._invalidate_record_cache()
        self._arm_sweep_timer(window)
        return {
            "session_id": session_id,
            "revoked": self._visible_tokens(
                session_id, sorted([*ended, *(str(p["token"]) for p in pending)])
            ),
            "restorable_until": pending[0]["restorable_until"],
            "not_restorable": len(ended),
        }

    def restore_room(self, session_id: str, *, now: datetime | None = None) -> RestoredRoom:
        """Bring back a room revoked with ``restorable_for``, with the same links.

        Idempotent: a room that is already live answers restored. Once the window ended it
        raises ``RestoreWindowClosedError``, or ``ShareExpiredError`` when a link's own expiry
        has also passed; ``RecordRoomConflictError`` when another record room went live
        meanwhile.
        """
        decision = require_delegated_sharing_allowed(self.ws.path, "restore_share", now=now)
        try:
            with self._record_room_guard():
                restored = self._restore_room(session_id, now)
        finally:
            self.sweep_pending(now=now)
        record_delegated_sharing_activity(
            self.ws,
            action="restore_share",
            outcome="applied",
            grant_id=decision.grant_id,
            details={"session_id": session_id, "restored": True, "kind": SHARE_KIND_RECORD},
            now=now,
        )
        tokens = self._visible_tokens(session_id, restored["restored"])
        return {"session_id": session_id, "restored": tokens}

    def _restore_room(self, session_id: str, now: datetime | None) -> RestoredRoom:
        snapshots = (
            share_pending.restore(self.ws, session_id, now=now)
            if share_pending.has_pending(self.ws, session_id)
            else []
        )
        if snapshots:
            self._invalidate_record_cache()
            return {"session_id": session_id, "restored": [str(s["token"]) for s in snapshots]}
        rows = list_room_shares(self.ws.project, session_id)
        if not rows:
            raise CodedKeyError(
                f"record room not found: {session_id}", code="record_room_not_found"
            )
        registry = get_share_registry()
        tokens = [str(row["token"]) for row in rows if row.get("token")]
        pending_sidecar = any(row.get("revoked") for row in rows if row.get("token"))
        if not tokens or (
            pending_sidecar and not all(registry.get_active(token) for token in tokens)
        ):
            raise RestoreWindowClosedError()
        return {"session_id": session_id, "restored": tokens}

"""Revoke and restore one share link."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.services.collaboration import listen_link as _ll
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration import share_pending
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.delegated_sharing import (
    record_delegated_sharing_activity,
    require_delegated_sharing_allowed,
)
from podcast_mcp.services.collaboration.review_shares import (
    list_shares,
    revoke_share,
)
from podcast_mcp.services.collaboration.share_access import _row_kind
from podcast_mcp.services.collaboration.share_capabilities import (
    is_live_record_role,
)
from podcast_mcp.services.collaboration.share_registry import (
    SHARE_KIND_RECORD,
    SHARE_KIND_REVIEW,
    PendingRevoke,
    RestoreWindowClosedError,
    get_share_registry,
)
from podcast_mcp.services.collaboration.share_service_base import ShareServiceBase
from podcast_mcp.util.coded_error import (
    CodedKeyError,
)


def _is_review_token(
    token: str, parked: PendingRevoke | None, rows: Sequence[dict[str, Any]]
) -> bool:
    if parked is not None:
        return parked["kind"] == SHARE_KIND_REVIEW
    return any(row.get("token") == token and _row_kind(row) == SHARE_KIND_REVIEW for row in rows)


class RestoredShare(TypedDict):
    restored: bool
    token: str


class ShareRevocation(ShareServiceBase):
    def restore(self, token: str, *, now: datetime | None = None) -> RestoredShare:
        """Bring back a share revoked with ``restorable_for``. Idempotent for a live link."""
        decision = require_delegated_sharing_allowed(self.ws.path, "restore_share", now=now)
        try:
            _, _, is_review = self._classify(token)
            with nullcontext() if is_review else self._record_room_guard():
                restored = self._restore_share(token, now)
        finally:
            self.sweep_pending(now=now)
        record_delegated_sharing_activity(
            self.ws,
            action="restore_share",
            outcome="applied",
            grant_id=decision.grant_id,
            details={"restored": True},
            now=now,
        )
        return restored

    def _restore_share(self, token: str, now: datetime | None) -> RestoredShare:
        registry = get_share_registry()
        if share_pending.restore(self.ws, token, now=now):
            return {"restored": True, "token": token}
        live = registry.get_active(token)
        if live is not None and live["project_workspace"] == share_pending.workspace_key(self.ws):
            return {"restored": True, "token": token}
        if registry.is_reserved(token, now=now):
            raise RestoreWindowClosedError()
        raise CodedKeyError("share not found", code="share_not_found")

    def _token_state(self, token: str) -> tuple[PendingRevoke | None, Sequence[dict[str, Any]]]:
        """The parked row of a token and the active rows; a failed read propagates.

        Swallowing it would let a caller treat the token as an unknown kind, and a revoke
        asked to park a review link would then revoke it for good.
        """
        return share_pending.pending_row(self.ws, token), list_shares(self.ws.project)

    def _classify(self, token: str) -> tuple[PendingRevoke | None, Sequence[dict[str, Any]], bool]:
        """``_token_state`` plus whether the token is a review link (a legacy row with no kind is review)."""
        parked, rows = self._token_state(token)
        return parked, rows, _is_review_token(token, parked, rows)

    def revoke(
        self,
        token: str,
        *,
        restorable_for: float | None = None,
        now: datetime | None = None,
    ) -> _sr.RevokedShare:
        decision = require_delegated_sharing_allowed(self.ws.path, "revoke_share", now=now)
        parked, rows, is_review = self._classify(token)
        stopped: _sr.RevokedShare = {"revoked": True, "token": token}
        # A live or parked review link stays revocable while a room mint, restore or
        # room revoke holds the guard; any other token waits for it.
        with nullcontext() if is_review else self._record_room_guard():
            if not is_review:
                # Another process may have parked or restored the token while this call waited.
                parked, rows, is_review = self._classify(token)
            if restorable_for is not None:
                if parked is not None:
                    if is_review and (until := share_pending.restorable_until([parked], now)):
                        stopped["restorable_until"] = until
                    record_delegated_sharing_activity(
                        self.ws,
                        action="revoke_share",
                        outcome="applied",
                        grant_id=decision.grant_id,
                        details={"revoked": True},
                        now=now,
                    )
                    return stopped
                if is_review:
                    result = self._park_share(token, restorable_for, now, list(rows))
                    record_delegated_sharing_activity(
                        self.ws,
                        action="revoke_share",
                        outcome="applied",
                        grant_id=decision.grant_id,
                        details={"revoked": True, "kind": SHARE_KIND_REVIEW},
                        now=now,
                    )
                    return result
            elif parked is not None:
                if is_review:
                    parked = share_pending.pending_row(self.ws, token)
                    if parked is None:
                        rows = list_shares(self.ws.project)
                if parked is not None:
                    share_pending.finalize_now(self.ws, parked["group_id"], now=now)
                    record_delegated_sharing_activity(
                        self.ws,
                        action="revoke_share",
                        outcome="applied",
                        grant_id=decision.grant_id,
                        details={"revoked": True},
                        now=now,
                    )
                    return stopped

            version_id: str | None = None
            kind: str | None = None
            role: str | None = None
            for row in rows:
                if row.get("token") == token:
                    kind = _row_kind(row)
                    role = None if row.get("role") is None else str(row["role"])
                    version_id = self._served_version_id(row) or None
                    break
            if _ll.revoke_tracked_group(self.ws.project, token, rows, revoke_fn=revoke_share):
                _sp.cleanup_revoked_snapshot(self.ws.project, token, rows)
                if kind == SHARE_KIND_REVIEW:
                    share_pending.delete_review_effects(self.ws, [version_id or ""])
                elif kind == SHARE_KIND_RECORD and is_live_record_role(role):
                    self._invalidate_record_cache()
            elif restorable_for is None and (parked := share_pending.pending_row(self.ws, token)):
                share_pending.finalize_now(self.ws, parked["group_id"], now=now)
            else:
                raise KeyError("share not found")
            record_delegated_sharing_activity(
                self.ws,
                action="revoke_share",
                outcome="applied",
                grant_id=decision.grant_id,
                details={"revoked": True, "kind": kind, "role": role},
                now=now,
            )
            return stopped

    def _park_share(
        self,
        token: str,
        window: float,
        now: datetime | None,
        rows: Sequence[Mapping[str, Any]] | None = None,
    ) -> _sr.RevokedShare:
        tokens = _ll.tracked_revoke_tokens(
            self.ws.project, token, rows or list_shares(self.ws.project)
        )
        pending = share_pending.park(self.ws, tokens, group_id=token, window_sec=window, now=now)
        if not pending:
            raise KeyError("share not found")
        self._arm_sweep_timer(window)
        return {"revoked": True, "token": token, "restorable_until": pending[0]["restorable_until"]}

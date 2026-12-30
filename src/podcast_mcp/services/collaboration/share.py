"""ShareService, the host's share API, with its review and Listen link methods."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from podcast_mcp.models.actor import Guest, agent_is_held, peek_actor
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.collaboration import listen_link as _ll
from podcast_mcp.services.collaboration import listen_stamp as _ls
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.assistant_link import hide_person_link
from podcast_mcp.services.collaboration.delegated_sharing import (
    record_delegated_sharing_activity,
    require_delegated_sharing_allowed,
)
from podcast_mcp.services.collaboration.guest_audio import (
    shared_export_files,
)
from podcast_mcp.services.collaboration.review_shares import (
    create_review_share,
    effective_review_version_id,
    list_shares,
    register_share_globally,
)
from podcast_mcp.services.collaboration.review_versions import get_version
from podcast_mcp.services.collaboration.share_capabilities import (
    capabilities_for_role,
    share_id_of,
)
from podcast_mcp.services.collaboration.share_present import online_sharing_warnings, present_share
from podcast_mcp.services.collaboration.share_record_mint import ShareRecordMint
from podcast_mcp.services.document import (
    ListedFiles,
)
from podcast_mcp.util.coded_error import CodedPermissionError

_create_for_host_lock = threading.Lock()


def _start_version_on_disk(project: EpisodeProject) -> str | None:
    active = project.review.active_version_id
    newest_first = sorted(project.review.versions, key=lambda v: v.created_at, reverse=True)
    ordered = sorted(newest_first, key=lambda v: v.id != active)
    return next((v.id for v in ordered if _ll.has_version_audio(project, v.id)), None)


class ShareService(ShareRecordMint):
    @staticmethod
    def live_listen_stamp(workspace: Path) -> str:
        """Digest of tracked Deliver Listen registry/pending state without loading project."""
        return _ls.live_listen_stamp(workspace)

    @staticmethod
    def has_listen_registry_activity(workspace: Path) -> bool:
        """Return whether the share registry has active listen or pending rows."""
        return _ls.has_registry_listen_activity(workspace)

    def shared_export_files(self, row: Mapping[str, Any], listed: ListedFiles) -> ListedFiles:
        return shared_export_files(row, self.ws, listed)

    def create(
        self,
        *,
        review_version_id: str,
        public_base_url: str | None = None,
        capabilities: list[str] | None = None,
        expires_at: str | None = None,
        general_access: str = "link",
        require_sign_in: bool = False,
        follow_latest: bool = False,
        mcp_profile: str | None = None,
        prepare: bool = False,
    ) -> _sr.PresentedShare:
        """Mint a review link on *review_version_id*.

        ``follow_latest`` makes the link serve the project's active review version
        from then on, so publishing a fix never needs a new URL (#1763); the
        default pins the link to *review_version_id*.
        """
        from podcast_mcp.services.share_auth import normalize_general_access
        from podcast_mcp.util.share_accounts import require_share_accounts_for_restricted

        decision = require_delegated_sharing_allowed(self.ws.path, "create_review_share")
        ga = normalize_general_access(general_access)
        require_share_accounts_for_restricted(general_access=ga, require_sign_in=require_sign_in)

        row = create_review_share(
            self.ws.project,
            review_version_id=review_version_id,
            capabilities=capabilities,
            expires_at=expires_at,
            general_access=ga,
            require_sign_in=require_sign_in,
            follow_latest=follow_latest,
            mcp_profile=mcp_profile,
        )
        register_share_globally(row)
        self._upload_listen_media(row, review_version_id, prepare=prepare)
        ver = get_version(self.ws.project, review_version_id)
        presented = present_share(row, public_base_url=public_base_url, version_label=ver.label)
        warnings = [*self._object_store_warnings(row, public_base_url), *self._online_warnings()]
        if warnings:
            presented["warnings"] = warnings
        record_delegated_sharing_activity(
            self.ws,
            action="create_review_share",
            outcome="applied",
            grant_id=decision.grant_id,
            details={
                "share_id": str(row.get("id") or ""),
                "role": str(presented.get("role") or ""),
                "kind": "review",
            },
        )
        return presented

    def _online_warnings(self) -> list[_sr.ShareWarning]:
        return online_sharing_warnings()

    def _upload_listen_media(
        self, row: Mapping[str, Any], review_version_id: str, *, prepare: bool = False
    ) -> None:
        from podcast_mcp.services.collaboration.listen_link import upload_listen_media

        upload_listen_media(self.ws, dict(row), review_version_id, prepare=prepare)

    def _object_store_warnings(
        self, row: Mapping[str, Any], public_base_url: str | None
    ) -> list[_sr.ShareWarning]:
        from podcast_mcp.services.collaboration.listen_link import object_store_warnings_for_share

        return cast(
            list[_sr.ShareWarning],
            object_store_warnings_for_share(
                self.ws, dict(row), public_base_url, self._served_version_id(row)
            ),
        )

    def list(self) -> list[dict[str, Any]]:
        self.sweep_pending()
        return [hide_person_link(row) for row in list_shares(self.ws.project)]

    def list_presented(
        self,
        *,
        public_base_url: str | None = None,
        tracked: bool | None = None,
        older: bool | None = None,
    ) -> Sequence[_sr.PresentedShare]:
        self.sweep_pending()
        presented = _ll.present_share_rows(
            self.ws,
            public_base_url=public_base_url,
            tracked=tracked,
            older=older,
            invite_closed=self._invite_closed,
            served_version_id=self._served_version_id,
            rows=list_shares(self.ws.project),
        )
        return [hide_person_link(row) for row in presented]

    def _invite_closed(self, row: dict[str, Any]) -> bool:
        from podcast_mcp.services.record import RecordSessionService

        session_id = str(row.get("session_id") or "")
        if not session_id:
            return False
        try:
            share_id = share_id_of(row)
        except KeyError:
            return True
        record = RecordSessionService(self.ws.project, session_id=session_id)
        return record.invite_closed(share_id) is not None

    def create_for_host(
        self,
        *,
        role: str = "commenter",
        with_mcp: bool = False,
        mcp_profile: str | None = None,
        review_version_id: str | None = None,
        freeze: bool = False,
        public_base_url: str | None = None,
        listen: bool = False,
        export_running: bool | None = None,
        prepare: bool = False,
    ) -> _sr.PresentedShare:
        """Mint a link share from a review role (or tracked Deliver Listen link when *listen*).

        *prepare* is for a Studio, which stays open to encode what the guest will play.
        """
        caps = capabilities_for_role(role, with_mcp=with_mcp)
        with _create_for_host_lock:
            if listen:
                decision = require_delegated_sharing_allowed(self.ws.path, "create_review_share")
                presented = _ll.create_listen_link(
                    self.ws, public_base_url=public_base_url, export_running=export_running
                )
                record_delegated_sharing_activity(
                    self.ws,
                    action="create_review_share",
                    outcome="applied",
                    grant_id=decision.grant_id,
                    details={
                        "share_id": str(presented.get("id") or ""),
                        "role": "viewer",
                        "kind": "listen",
                    },
                )
                return presented
            return self.create(
                review_version_id=self.resolve_start_version(review_version_id),
                public_base_url=public_base_url,
                capabilities=caps,
                follow_latest=not (review_version_id or freeze),
                mcp_profile=mcp_profile,
                prepare=prepare,
            )

    def _require_listen_repin_allowed(self, operation: str) -> None:
        actor = peek_actor()
        if isinstance(actor, Guest):
            raise CodedPermissionError(
                f"Guests may not {operation}.",
                code="actor_not_permitted",
            )
        if agent_is_held(self.ws.project):
            raise CodedPermissionError(
                f"{operation} is the host's to run while agent review is required; "
                "ask the host to use Update link on the Listen link in Studio.",
                code="actor_not_permitted",
            )

    def update_listen_link(
        self,
        token: str,
        *,
        version_id: str | None = None,
        restorable_for: float = 10.0,
        public_base_url: str | None = None,
        export_running: bool | None = None,
        now: datetime | None = None,
    ) -> Any:
        self._require_listen_repin_allowed("repin a Listen link")
        with _create_for_host_lock:
            return _ll.update_listen_link(
                self.ws,
                token,
                version_id=version_id,
                restorable_for=restorable_for,
                public_base_url=public_base_url,
                export_running=export_running,
                now=now,
            )

    def undo_listen_link_update(
        self, token: str, *, public_base_url: str | None = None, now: datetime | None = None
    ) -> Any:
        self._require_listen_repin_allowed("undo a Listen link repin")
        with _create_for_host_lock:
            return _ll.undo_listen_link_update(
                self.ws, token, public_base_url=public_base_url, now=now
            )

    def resolve_start_version(self, review_version_id: str | None = None) -> str:
        """Name the version a new link starts on: the one given, else the active one.

        Only a version whose mix is on disk qualifies: the active one, else the
        newest, else a newly published "Share mix". The choice is made active when a
        follow-latest link would otherwise serve a different version.
        """
        from podcast_mcp.services.collaboration.review import ReviewService

        if review_version_id:
            return str(review_version_id)
        self.ws.reload()
        version_id = _start_version_on_disk(self.ws.project)
        if not version_id:
            return str(ReviewService(self.ws).publish(label="Share mix")["id"])
        followed = effective_review_version_id(
            self.ws.project, {"follow_latest": True, "review_version_id": version_id}
        )
        if followed != version_id:
            ReviewService(self.ws).set_active(version_id)
        return version_id

    def set_paused(
        self, token: str, *, paused: bool, public_base_url: str | None = None
    ) -> _sr.PresentedShare:
        decision = require_delegated_sharing_allowed(self.ws.path, "pause_review_share")
        presented = _sp.set_share_paused(
            self.ws, token, paused=paused, public_base_url=public_base_url
        )
        record_delegated_sharing_activity(
            self.ws,
            action="pause_review_share",
            outcome="applied",
            grant_id=decision.grant_id,
            details={"share_id": str(presented.get("id") or ""), "paused": paused},
        )
        return presented

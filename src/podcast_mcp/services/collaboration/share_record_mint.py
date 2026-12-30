"""Mint record room invites and recovery links."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, NotRequired, cast

from typing_extensions import TypedDict

from podcast_mcp.models.actor import Guest, peek_actor
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.assistant_link import hidden_from_caller
from podcast_mcp.services.collaboration.delegated_sharing import (
    record_delegated_sharing_activity,
    require_delegated_sharing_allowed,
    suppress_nested_sharing_activity,
)
from podcast_mcp.services.collaboration.review_shares import (
    RecordShareTarget,
    create_share,
    list_recovery_shares,
    list_room_shares,
    list_shares,
    register_share_globally,
    revoke_prior_record_rooms,
    revoke_share,
)
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_VIDEO,
    RECORD_ROLE_RECOVERY,
    has_capability,
    record_capabilities_for_role,
    share_id_of,
)
from podcast_mcp.services.collaboration.share_expiry import kept_expires_at, resolve_expires_at
from podcast_mcp.services.collaboration.share_present import (
    _DEFAULT_SHARE_ORIGIN,
    online_sharing_warnings,
    present_share,
)
from podcast_mcp.services.collaboration.share_registry import (
    RECORD_REVIEW_VERSION_SENTINEL,
    SHARE_KIND_RECORD,
    SHARE_KIND_REVIEW,
    share_is_usable,
    utc_now,
)
from podcast_mcp.services.collaboration.share_room_revoke import ShareRoomRevocation, _row_live
from podcast_mcp.util.coded_error import (
    CodedError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.video_gate import video_enabled


class RecordStaleLinksError(CodedError):
    """A new record room is live but links of earlier rooms could not be revoked."""

    code = "record_stale_links"

    def __init__(
        self,
        session_id: str,
        room: _sr.RecordRoomCreated,
        stale_session_ids: Sequence[str],
        *,
        unverified: bool = False,
    ) -> None:
        self.session_id = session_id
        self.room = room
        self.stale_session_ids = list(stale_session_ids)
        self.unverified = unverified
        if unverified:
            tail = (
                "but earlier record rooms could not be checked, so their invite links "
                "may still work. Minting another room checks them again and ends any "
                "that are live, including this one. Or end each earlier room in Invite "
                "or with `podcast review revoke-share --session-id`."
            )
        else:
            old = ", ".join(self.stale_session_ids)
            tail = (
                f"but invite links of earlier room(s) {old} are still live. "
                "Minting another room retries the revoke, or revoke each of those session ids."
            )
        super().__init__(
            f"New record room {session_id} is ready "
            f"(guest {room['guest'].get('url')}, producer {room['producer'].get('url')}), "
            f"{tail}"
        )


DEFAULT_RECOVERY_TTL_HOURS = 168


class RecordRecoveryLink(TypedDict):
    id: str
    token: str
    url: str
    kind: str
    role: str
    record_role: str
    session_id: str
    participant_id: str
    capabilities: list[str]
    created_at: str
    last_used_at: str
    expires_at: str | None
    revoked: bool
    usable: bool
    warnings: NotRequired[list[_sr.ShareWarning]]


class RevokedRecoveryLinks(TypedDict):
    session_id: str
    participant_id: str
    revoked: list[str]


class ShareRecordMint(ShareRoomRevocation):
    def _is_active_usable_room(self, session_id: str) -> bool:
        from podcast_mcp.services.record import (
            RecordSessionService,
            invalidate_record_session_cache,
        )

        project = self.ws.project
        if not any(
            row.get("kind") == SHARE_KIND_RECORD and _row_live(row)
            for row in list_room_shares(project, session_id)
        ):
            return False
        invalidate_record_session_cache(project)
        return RecordSessionService.active_session_id(project) == session_id

    @staticmethod
    def live_keys_note() -> str | None:
        """Why links minted outside Studio's browser don't play the room's live media (#6557)."""
        from podcast_mcp.services.collaboration.record_share import live_keys_note

        return live_keys_note()

    def create_record_token(
        self,
        *,
        role: str,
        session_id: str,
        public_base_url: str | None = None,
        expires_at: str | None = None,
        require_room: bool = True,
        with_video: bool = False,
    ) -> _sr.PresentedShare:
        """Mint one kind=record token. No object storage upload, proxies, or mix version."""
        decision = require_delegated_sharing_allowed(self.ws.path, "create_record_room")
        if str(role or "").strip().lower() == RECORD_ROLE_RECOVERY:
            raise CodedValueError(
                "use create_record_recovery_link to mint scoped recovery links.",
                code="invalid_record_request",
            )
        if with_video and not video_enabled():
            raise CodedPermissionError("Video recording is disabled.", code="video_disabled")
        caps = record_capabilities_for_role(role, with_video=with_video)
        with self._record_room_guard():
            if require_room and not self._is_active_usable_room(session_id):
                raise KeyError(f"record room not found: {session_id}")
            row = create_share(
                self.ws.project,
                review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
                capabilities=caps,
                expires_at=expires_at,
                kind=SHARE_KIND_RECORD,
                record=RecordShareTarget(role=role, session_id=session_id),
            )
            register_share_globally(row)
        presented = present_share(
            row,
            public_base_url=public_base_url,
            invite_closed=False,
        )
        if warnings := online_sharing_warnings():
            presented["warnings"] = warnings
        record_delegated_sharing_activity(
            self.ws,
            action="create_record_room",
            outcome="applied",
            grant_id=decision.grant_id,
            details={
                "share_id": str(row.get("id") or ""),
                "session_id": session_id,
                "role": role,
                "kind": SHARE_KIND_RECORD,
            },
        )
        return presented

    def _present_recovery_link(
        self, row: Mapping[str, Any], *, public_base_url: str | None
    ) -> RecordRecoveryLink:
        base = (public_base_url or _DEFAULT_SHARE_ORIGIN).rstrip("/")
        token = str(row.get("token") or "")
        out: RecordRecoveryLink = {
            "id": str(row.get("id") or ""),
            "token": token,
            "url": f"{base}/rec/{token}",
            "kind": SHARE_KIND_RECORD,
            "role": RECORD_ROLE_RECOVERY,
            "record_role": RECORD_ROLE_RECOVERY,
            "session_id": str(row.get("session_id") or ""),
            "participant_id": str(row.get("participant_id") or ""),
            "capabilities": list(row.get("capabilities") or []),
            "created_at": str(row.get("created_at") or ""),
            "last_used_at": str(row.get("last_used_at") or ""),
            "expires_at": None if row.get("expires_at") is None else str(row["expires_at"]),
            "revoked": bool(row.get("revoked", False)),
            "usable": share_is_usable(dict(row)),
        }
        if warnings := online_sharing_warnings():
            out["warnings"] = warnings
        return out

    def create_record_recovery_link(
        self,
        project: EpisodeProject | None = None,
        *,
        session_id: str,
        participant_id: str,
        ttl_hours: int | None = None,
        public_base_url: str | None = None,
    ) -> RecordRecoveryLink:
        """Mint or return an idempotent scoped recovery link for one recorded participant."""
        from podcast_mcp.services.record import (
            parse_participant_id,
            parse_session_id,
            validate_recovery_eligibility,
        )

        target_project = self.ws.project if project is None else project
        if isinstance(peek_actor(), Guest):
            raise CodedPermissionError(
                "Guests may not mint record recovery links.", code="actor_not_permitted"
            )
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        if ttl_hours is not None and ttl_hours <= 0:
            raise CodedValueError(
                "ttl_hours must be a positive integer.", code="expires_at_invalid"
            )
        hours = DEFAULT_RECOVERY_TTL_HOURS if ttl_hours is None else int(ttl_hours)
        expires_at = (utc_now() + timedelta(hours=hours)).isoformat()
        with self._record_room_guard(target_project):
            validate_recovery_eligibility(target_project, sid, pid)
            for existing in list_recovery_shares(target_project, sid, participant_id=pid):
                if (
                    existing.get("token")
                    and share_is_usable(existing)
                    and not hidden_from_caller(existing)
                ):
                    return self._present_recovery_link(existing, public_base_url=public_base_url)
            row = create_share(
                target_project,
                review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
                expires_at=expires_at,
                kind=SHARE_KIND_RECORD,
                record=RecordShareTarget(
                    role=RECORD_ROLE_RECOVERY,
                    session_id=sid,
                    participant_id=pid,
                ),
            )
            register_share_globally(row)
        return self._present_recovery_link(row, public_base_url=public_base_url)

    def revoke_record_recovery_link(
        self,
        project: EpisodeProject | None = None,
        *,
        session_id: str,
        participant_id: str,
    ) -> RevokedRecoveryLinks:
        """Revoke active scoped recovery link(s) for one (session_id, participant_id)."""
        from podcast_mcp.services.record import parse_participant_id, parse_session_id

        target_project = self.ws.project if project is None else project
        if isinstance(peek_actor(), Guest):
            raise CodedPermissionError(
                "Guests may not revoke record recovery links.", code="actor_not_permitted"
            )
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        revoked: list[str] = []
        with self._record_room_guard(target_project):
            for row in list_recovery_shares(target_project, sid, participant_id=pid):
                token = str(row.get("token") or "")
                if not token or not share_is_usable(row):
                    continue
                if revoke_share(target_project, token):
                    revoked.append(token)
        return {
            "session_id": sid,
            "participant_id": pid,
            "revoked": revoked,
        }

    def replace_closed_record_invite(
        self,
        source_token: str,
        *,
        public_base_url: str | None = None,
    ) -> _sr.PresentedShare:
        """Mint a same-room, same-role invite only after its source was closed by removal."""
        decision = require_delegated_sharing_allowed(self.ws.path, "replace_record_invite")
        from podcast_mcp.services.record import (
            InviteClosure,
            RecordSessionService,
            RecordStateError,
        )

        source = next(
            (row for row in list_shares(self.ws.project) if row.get("token") == source_token),
            None,
        )
        if (
            source is None
            or str(source.get("kind") or SHARE_KIND_REVIEW) != SHARE_KIND_RECORD
            or not share_is_usable(source)
        ):
            raise KeyError("record invite not found or no longer usable")
        try:
            active = lookup_share(source_token, kind=SHARE_KIND_RECORD)
        except KeyError:
            raise KeyError("record invite not found or no longer usable") from None

        workspace = Path(self.ws.project.workspace_dir).resolve()
        try:
            active_workspace = Path(str(active.get("project_workspace") or "")).resolve()
        except OSError:
            raise KeyError("record invite not found or no longer usable") from None
        role = str(source.get("role") or "")
        session_id = str(source.get("session_id") or "")
        if (
            active_workspace != workspace
            or active.get("role") != role
            or active.get("session_id") != session_id
            or role not in {"guest", "producer"}
            or not session_id
        ):
            raise KeyError("record invite not found or no longer usable")

        record = RecordSessionService(self.ws.project, session_id=session_id)
        closure = record.invite_closed(share_id_of(source))
        if closure is None:
            raise RecordStateError("record invite is not closed")
        if closure is InviteClosure.UNKNOWN_REMOVAL:
            raise RecordStateError(
                "A guest was removed and their link is unknown, so every invite of this "
                "room is closed. Start a new room."
            )
        with_video = has_capability(list(source.get("capabilities") or []), CAP_VIDEO)
        with suppress_nested_sharing_activity():
            replaced = self.create_record_token(
                role=role,
                session_id=session_id,
                public_base_url=public_base_url,
                expires_at=kept_expires_at(source),
                with_video=with_video,
            )
        record_delegated_sharing_activity(
            self.ws,
            action="replace_record_invite",
            outcome="applied",
            grant_id=decision.grant_id,
            details={"kind": SHARE_KIND_RECORD, "role": role, "session_id": session_id},
        )
        return replaced

    def create_record_room(
        self,
        *,
        public_base_url: str | None = None,
        expires_at: str | None = None,
        target: str | dict[str, Any] | None = None,
        land_first: bool = False,
        with_video: bool = False,
    ) -> _sr.RecordRoomCreated:
        """Mint one room: session_id + guest token + producer token.

        ``target`` is where the session lands (default: the end of the episode); every
        mint states it, so a remint never inherits the previous room's choice by accident.

        A stopped take of the current room that is not saved yet is reported on the result
        (``unlanded_take``, ``unlanded_takes``, ``unlanded_saving``, ``unlanded_stalled``,
        ``land_first_possible``, ``warning``); the mint still goes ahead. ``unlanded_saving`` counts takes and
        ``unlanded_stalled`` counts recordings; ``land_first_possible`` is false in a decided (accepted or skipped) session. These describe what the
        mint left behind (recomputed after a land-first). ``land_first`` lands the finished
        recordings first and adds ``landed_first``. Every mint that leaves audio the server detected as never
        finished uploading behind (it cannot be landed) sets ``left_behind`` (a count) and
        ``left_behind_message``. It refuses
        (nothing minted, old links kept) while uploads are still saving, when the room's session was
        already decided and something is landable or saving, or when the land leaves a finished recording unsaved. A land that already
        ran stays saved.
        """
        from podcast_mcp.services.collaboration.record_share import live_keys_note
        from podcast_mcp.services.record import (
            RecordLandingError,
            RecordLandingService,
            assert_no_open_take,
            begin_record_session,
            describe_unsaved_takes,
            invalidate_record_session_cache,
            left_behind_message,
            parse_session_target,
            refuse_land_first,
            unsaved_fields,
            unsaved_takes,
        )

        decision = require_delegated_sharing_allowed(self.ws.path, "create_record_room")
        if with_video and not video_enabled():
            raise CodedPermissionError("Video recording is disabled.", code="video_disabled")
        # Once for both links, and before anything lands.
        expires_at = resolve_expires_at(expires_at)

        with self._record_room_guard():
            self.sweep_pending()
            assert_no_open_take(self.ws.project)
            left = unsaved_takes(self.ws.project)
            landed: Mapping[str, Any] | None = None
            if land_first and left.takes:
                # Bad arguments fail before anything lands.
                parse_session_target(target)
                if why := refuse_land_first(left, after_land=False):
                    raise RecordLandingError(why)
                if left.landable:
                    # Land reloads the workspace; callers hand in a fresh request-scoped one.
                    landed = RecordLandingService(self.ws).land()
                    left = unsaved_takes(self.ws.project)
                    if why := refuse_land_first(left, after_land=True):
                        raise RecordLandingError(why)
            session_id = uuid.uuid4().hex[:12]
            try:
                with suppress_nested_sharing_activity():
                    guest = self.create_record_token(
                        role="guest",
                        session_id=session_id,
                        public_base_url=public_base_url,
                        expires_at=expires_at,
                        require_room=False,
                        with_video=with_video,
                    )
                    producer = self.create_record_token(
                        role="producer",
                        session_id=session_id,
                        public_base_url=public_base_url,
                        expires_at=expires_at,
                        with_video=with_video,
                    )
                begin_record_session(self.ws.project, session_id, target, with_video=with_video)
            except Exception:
                self._rollback_room(session_id)
                raise
            room: _sr.RecordRoomCreated = cast(
                _sr.RecordRoomCreated,
                {
                    "session_id": session_id,
                    "guest": guest,
                    "producer": producer,
                    **unsaved_fields(left),
                },
            )
            if landed is not None:
                room["landed_first"] = landed
            if note := left_behind_message(left):
                room["left_behind"] = left.stalled
                room["left_behind_message"] = note
            if left.takes:
                room["warning"] = describe_unsaved_takes(left)
            if note := live_keys_note():
                room["live_keys_note"] = note
            stale, unverified = revoke_prior_record_rooms(
                session_id,
                self._live_other_record_rooms,
                self._room_fully_revoked,
            )
            invalidate_record_session_cache(self.ws.project)
            record_delegated_sharing_activity(
                self.ws,
                action="create_record_room",
                outcome="applied",
                grant_id=decision.grant_id,
                details={"session_id": session_id, "kind": SHARE_KIND_RECORD},
            )
            if unverified or stale:
                raise RecordStaleLinksError(session_id, room, stale, unverified=unverified)
            return room

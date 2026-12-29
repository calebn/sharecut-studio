"""Service-layer orchestration for CLI review, listen, and record share flows."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.listen_link import validate_listen_create_options
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.collaboration.share_results import (
    PresentedShare,
    PresentedShareWithInvites,
    RecordRoomCreated,
    RevokedRoom,
    RevokedShare,
    ShareInviteRevoked,
)
from podcast_mcp.util.coded_error import CodedError, CodedKeyError, CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.share_auth import ShareInviteRecord


class ShareCliUsageError(CodedValueError):
    """CLI share argument combination is invalid."""

    code = "share_cli_usage"


class ShareInviteNotFoundError(CodedError):
    """ACL invite email was not found on the share."""

    code = "share_invite_not_found"


@dataclass(frozen=True, slots=True)
class CliShareCreateRequest:
    """Normalized inputs for creating a review, listen, or record share from the CLI."""

    project: Path
    base_url: str = "http://127.0.0.1:8765"
    kind: str = "review"
    listen: bool = False
    pin: bool = False
    version: str | None = None
    session_id: str | None = None
    expires_at: str | None = None
    role: str | None = None
    with_mcp: bool = False
    mcp_profile: str | None = None
    general_access: str = "link"
    require_sign_in: bool = False
    invite: Sequence[str] = ()
    target: str | None = None
    land_first: bool = False


@dataclass(frozen=True, slots=True)
class RecordTokenCreateOutcome:
    """Result of minting a record room re-invite token for the CLI."""

    row: PresentedShare
    kind: Literal["record_token"] = "record_token"


@dataclass(frozen=True, slots=True)
class RecordRoomCreateOutcome:
    """Result of minting a new record studio room for the CLI."""

    room: RecordRoomCreated
    kind: Literal["record_room"] = "record_room"


@dataclass(frozen=True, slots=True)
class ReviewShareCreateOutcome:
    """Result of minting a review or listen share link for the CLI."""

    payload: PresentedShareWithInvites
    kind: Literal["review"] = "review"


CliShareCreateOutcome = (
    RecordTokenCreateOutcome | RecordRoomCreateOutcome | ReviewShareCreateOutcome
)


def _create_record_share(
    request: CliShareCreateRequest,
) -> RecordTokenCreateOutcome | RecordRoomCreateOutcome:
    if request.land_first and request.session_id:
        raise ShareCliUsageError("--land-first only applies when minting a new room")
    if (
        request.with_mcp
        or request.general_access != "link"
        or request.require_sign_in
        or request.invite
    ):
        raise ShareCliUsageError(
            "record links do not support --with-mcp, "
            "--general-access restricted, --require-sign-in, or --invite"
        )
    ws = ProjectWorkspace.open(request.project)
    if request.session_id:
        if not request.role:
            raise ShareCliUsageError("record re-invite requires --role guest or producer")
        row = ShareService(ws).create_record_token(
            role=request.role,
            session_id=request.session_id,
            public_base_url=request.base_url,
            expires_at=request.expires_at,
        )
        return RecordTokenCreateOutcome(row=row)
    room = ShareService(ws).create_record_room(
        public_base_url=request.base_url,
        expires_at=request.expires_at,
        target=request.target,
        land_first=request.land_first,
    )
    return RecordRoomCreateOutcome(room=room)


def create_cli_share(request: CliShareCreateRequest) -> CliShareCreateOutcome:
    """Validate CLI share options, mint the share link or room, and apply ACL invites."""
    kind_key = (request.kind or "review").strip().lower()
    if request.listen:
        if kind_key not in ("review", "listen"):
            raise ShareCliUsageError("--listen cannot be combined with --kind record")
        kind_key = "listen"
    if kind_key == "record":
        if request.mcp_profile is not None:
            raise ShareCliUsageError("--mcp-profile only applies with --kind review")
        return _create_record_share(request)
    if request.land_first:
        raise ShareCliUsageError("--land-first only applies with --kind record")
    if kind_key == "listen":
        validate_listen_create_options(
            role=request.role,
            version_id=request.version,
            pin=request.pin,
            with_mcp=request.with_mcp,
            mcp_profile=request.mcp_profile or "full",
            invite_emails=list(request.invite) if request.invite else None,
            general_access=request.general_access,
            require_sign_in=request.require_sign_in,
            expires_at=request.expires_at,
        )
        ws = ProjectWorkspace.open(request.project)
        row = ShareService(ws).create_for_host(listen=True, public_base_url=request.base_url)
        return ReviewShareCreateOutcome(payload=cast(PresentedShareWithInvites, dict(row)))
    if kind_key != "review":
        raise ShareCliUsageError(f"unknown share kind {request.kind!r}")

    review_role = "commenter" if request.role is None else request.role
    caps = capabilities_for_role(review_role, with_mcp=request.with_mcp)
    ws = ProjectWorkspace.open(request.project)
    service = ShareService(ws)
    row = service.create(
        review_version_id=service.resolve_start_version(request.version),
        public_base_url=request.base_url,
        capabilities=caps,
        general_access=request.general_access,
        require_sign_in=request.require_sign_in,
        expires_at=request.expires_at,
        follow_latest=not (request.version or request.pin),
        mcp_profile=request.mcp_profile,
    )
    payload: PresentedShareWithInvites = cast(PresentedShareWithInvites, dict(row))
    if request.invite:
        from podcast_mcp.services.share_auth import get_identity_store

        store = get_identity_store()
        share_token = str(row["token"])
        payload["invites"] = [
            store.invite_to_share(share_token, email=email, role=review_role)
            for email in request.invite
        ]
    return ReviewShareCreateOutcome(payload=payload)


def invite_share_acl(token: str, *, email: str, role: str) -> ShareInviteRecord:
    """Add an email to a Restricted share ACL without rotating the token."""
    from podcast_mcp.services.share_auth import get_identity_store

    if get_share_registry().get_active(token) is None:
        raise CodedKeyError("share not found", code="share_not_found")
    capabilities_for_role(role)  # refuses a role that no link has
    return get_identity_store().invite_to_share(token, email=email, role=role)


def revoke_share_acl(token: str, *, email: str) -> ShareInviteRevoked:
    """Remove an email from a Restricted share ACL or raise ShareInviteNotFoundError."""
    from podcast_mcp.services.share_auth import get_identity_store

    if not get_identity_store().revoke_acl(token, email=email):
        raise ShareInviteNotFoundError("invite not found")
    return {"revoked": True, "token": token, "email": email}


def revoke_project_share(
    project: Path,
    *,
    token: str | None = None,
    session_id: str | None = None,
) -> RevokedRoom | RevokedShare:
    """Revoke either a single share token or an entire record room."""
    if bool(token) == bool(session_id):
        raise ShareCliUsageError("provide exactly one of --token or --session-id")
    ws = ProjectWorkspace.open(project)
    if session_id:
        return ShareService(ws).revoke_room(session_id)
    return ShareService(ws).revoke(str(token))

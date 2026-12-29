"""Shared HTTP helpers for token-scoped share routes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import Request

from podcast_mcp.gui.middleware_host_binding import origin_is_loopback
from podcast_mcp.gui.routes.guest_errors import guest_http_error
from podcast_mcp.services.collaboration import SHARE_KIND_REVIEW, lookup_share
from podcast_mcp.services.document import (
    SHOW_KEY,
    FeedEdit,
    SetEdit,
    guest_pinnable,
    pin_row,
)
from podcast_mcp.services.remote_mcp import (
    RecordBucket,
    check_host_bucket,
    check_record_link_bucket,
    check_record_person_bucket,
    get_host_limiters,
    host_rate_limit_enabled,
)
from podcast_mcp.services.session_sync import authorize_share_token
from podcast_mcp.util.coded_error import (
    AccessDeniedError,
    CodedPermissionError,
    CodedValueError,
    UnknownShareError,
)
from podcast_mcp.util.proxy_paths import is_relayed_request
from podcast_mcp.util.rate_limit_http import rate_limited_error

log = logging.getLogger(__name__)


def is_direct_loopback(request: Request) -> bool:
    """True when the request arrived directly on loopback rather than via the relay tunnel."""
    return not is_relayed_request(request.headers) and origin_is_loopback(str(request.base_url))


def share_features_manifest(request: Request) -> dict[str, Any]:
    """Share-scoped feature manifest (relay-safe; guests cannot hit /api/features)."""
    registry = getattr(request.app.state, "feature_registry", None)
    if registry is None:
        from podcast_mcp.extensions.loader import load_extensions

        registry = load_extensions()
    return registry.to_manifest()


def check_share_token(token: str, *, kind: str = SHARE_KIND_REVIEW) -> Mapping[str, Any]:
    try:
        row = lookup_share(token, kind=kind)
    except KeyError as exc:
        raise UnknownShareError("invalid or revoked share token", code="share_not_found") from exc
    except Exception as exc:
        raise guest_http_error(exc, logger=log, operation="share token lookup") from exc
    decision = authorize_share_token(token=token, expected_token=row.get("token"))
    if not decision.allowed:
        raise AccessDeniedError(decision.reason, code="share_token_mismatch")
    return row


def rate_limit_share(token: str, kind: str) -> None:
    decision = check_host_bucket(token, kind)
    if not decision.allowed:
        raise rate_limited_error(decision)


def rate_limit_record_link(token: str, kind: RecordBucket) -> None:
    decision = check_record_link_bucket(token, kind)
    if not decision.allowed:
        raise rate_limited_error(decision)


def rate_limit_record_person(token: str, participant_id: str, kind: RecordBucket) -> None:
    decision = check_record_person_bucket(token, participant_id, kind)
    if not decision.allowed:
        raise rate_limited_error(decision)


def audio_slot(token: str) -> Callable[[], None] | None:
    """Take an audio concurrency slot and return its release callback.

    Raises 429 when the share is at its audio concurrency cap.
    """
    if not host_rate_limit_enabled():
        return None
    lim = get_host_limiters()
    decision = lim.audio_concurrent.try_enter(token)
    if not decision.allowed:
        raise rate_limited_error(decision)
    return lambda: lim.audio_concurrent.exit(token)


def require_guest_show_edit(edit: FeedEdit) -> None:
    """Raise unless an Editor share may make ``edit``: a plain show value the registry lets a guest pin.

    Choosing the show and where files are hosted stay with the host, and so does artwork named
    by a file path on the host's machine. A key that is not a show setting, or is not edited by
    a pin, gets the coded refusal that says so; every set and unset passes this check.
    """
    key = edit.key
    if key == SHOW_KEY:
        raise CodedPermissionError(
            "That setting is changed by the host", code="share_capability_required"
        )
    spec = pin_row(key)
    if spec.scope != "show":
        raise CodedValueError(
            f"{key} is an episode setting; it is edited on the episode",
            code="feed_field_not_editable",
        )
    value = edit.value if isinstance(edit, SetEdit) else None
    if not guest_pinnable(key, "show", value):
        raise CodedPermissionError(
            "That setting is changed by the host", code="share_capability_required"
        )

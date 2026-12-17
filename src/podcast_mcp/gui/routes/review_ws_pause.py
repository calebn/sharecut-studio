"""Live pause/resume WebSocket document pump for ``daw_ws`` (keeps route module compact)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.services.collaboration import (
    SHARE_KIND_REVIEW,
    ShareFrozenState,
    frozen_guest_document_state,
    frozen_guest_event,
    lookup_share,
    sanitize_guest_document_event,
)
from podcast_mcp.services.session_sync import GuestSeat, SessionSyncService


@dataclass(frozen=True)
class GuestDocPumpDeps:
    token: str
    share_id: str
    seat: GuestSeat
    viewer: str
    ws_proj: Any
    session_svc: SessionSyncService
    doc_svc: Any
    frozen_state: ShareFrozenState
    run_in_threadpool: Callable[..., Awaitable[Any]]
    send_json: Callable[[Mapping[str, Any]], Awaitable[None]]
    build_session_frame: Callable[..., Mapping[str, Any]]


def spawn_guest_doc_pump(
    conn: Any,
    q_doc: asyncio.Queue[dict[str, Any]],
    *,
    deps: GuestDocPumpDeps,
    close_ws: Callable[[int, str], Awaitable[None]],
    ws_quiescing_exc: type[BaseException],
    logger: Any,
) -> None:
    """Spawn ``run_guest_doc_pump`` on *conn*."""
    conn.spawn(
        run_guest_doc_pump(
            q_doc, deps, close_ws=close_ws, ws_quiescing_exc=ws_quiescing_exc, logger=logger
        )
    )


async def run_guest_doc_pump(
    q_doc: asyncio.Queue[dict[str, Any]],
    deps: GuestDocPumpDeps,
    *,
    close_ws: Callable[[int, str], Awaitable[None]],
    ws_quiescing_exc: type[BaseException],
    logger: Any,
) -> None:
    """Forward document plane events to a guest WS, freezing/resuming on pause toggles."""
    try:
        while True:
            event = await q_doc.get()
            if event.get("type") == "SharePauseState":
                if event.get("share_id") != deps.share_id:
                    continue
                fresh = await deps.run_in_threadpool(
                    lookup_share, deps.token, kind=SHARE_KIND_REVIEW
                )
                frozen_now = await deps.run_in_threadpool(deps.frozen_state.is_frozen)
                await deps.send_json(
                    deps.build_session_frame(
                        deps.session_svc.roster_event(), seat=deps.seat, frozen=frozen_now
                    )
                )
                snap = await deps.run_in_threadpool(
                    frozen_guest_document_state, fresh, deps.ws_proj, deps.doc_svc, "shell"
                )
                await deps.send_json(
                    sanitize_guest_document_event(
                        {"type": "Snapshot", "plane": "document", **snap},
                        viewer=deps.viewer,
                    )
                )
                continue
            frozen_now = await deps.run_in_threadpool(deps.frozen_state.is_frozen)
            shown = frozen_guest_event(event) if frozen_now else event
            await deps.send_json(sanitize_guest_document_event(shown, viewer=deps.viewer))
    except (asyncio.CancelledError, ws_quiescing_exc):
        return
    except Exception:
        logger.exception("guest document pump failed share=%s", deps.share_id)
        try:
            await close_ws(1011, "document pump failed")
        except Exception:
            logger.debug("close on failed document pump skipped", exc_info=True)
        raise

"""Live pause/resume WebSocket document pump for ``daw_ws`` (keeps route module compact)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from podcast_mcp.services.collaboration import (
    SHARE_KIND_REVIEW,
    ShareFrozenState,
    frozen_guest_document_state,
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
    capabilities: Sequence[str] | None = None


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


_PAUSE_WATCH_POLL_SEC = 1.0


async def _push_pause_transition(deps: GuestDocPumpDeps, *, frozen_now: bool) -> None:
    fresh = await deps.run_in_threadpool(lookup_share, deps.token, kind=SHARE_KIND_REVIEW)
    sharing_paused = bool(fresh.get("paused"))
    paused_at = fresh.get("paused_at") if sharing_paused else None
    await deps.send_json(
        deps.build_session_frame(deps.session_svc.roster_event(), seat=deps.seat, frozen=frozen_now)
    )
    snap = await deps.run_in_threadpool(
        frozen_guest_document_state, fresh, deps.ws_proj, deps.doc_svc, "shell"
    )
    await deps.send_json(
        sanitize_guest_document_event(
            {
                "type": "Snapshot",
                "plane": "document",
                "sharing_paused": sharing_paused,
                "paused_at": paused_at,
                **snap,
            },
            capabilities=deps.capabilities,
            viewer=deps.viewer,
            private_comments=await deps.run_in_threadpool(deps.frozen_state.private_comment_ids),
        )
    )
    await deps.send_json(
        {
            "type": "SharePauseState",
            "plane": "document",
            "sharing_paused": sharing_paused,
            "paused_at": paused_at,
        }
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
        last_frozen = await deps.run_in_threadpool(deps.frozen_state.is_frozen)
        while True:
            try:
                event = await asyncio.wait_for(q_doc.get(), timeout=_PAUSE_WATCH_POLL_SEC)
            except TimeoutError:
                now_frozen = await deps.run_in_threadpool(deps.frozen_state.is_frozen)
                if now_frozen != last_frozen:
                    last_frozen = now_frozen
                    await _push_pause_transition(deps, frozen_now=now_frozen)
                continue
            if event.get("type") == "SharePauseState":
                if event.get("share_id") != deps.share_id:
                    continue
                now_frozen = await deps.run_in_threadpool(deps.frozen_state.is_frozen)
                last_frozen = now_frozen
                await _push_pause_transition(deps, frozen_now=now_frozen)
                continue
            frozen_now = await deps.run_in_threadpool(deps.frozen_state.is_frozen)
            last_frozen = frozen_now
            shown = event
            if frozen_now:
                shown = await deps.run_in_threadpool(deps.frozen_state.shown_event, event)
            private = await deps.run_in_threadpool(deps.frozen_state.private_comment_ids)
            # Off the loop: a live link's delta is built here.
            frame = await deps.run_in_threadpool(
                partial(
                    sanitize_guest_document_event,
                    shown,
                    capabilities=deps.capabilities,
                    viewer=deps.viewer,
                    private_comments=private,
                )
            )
            await deps.send_json(frame)
    except (asyncio.CancelledError, ws_quiescing_exc):
        return
    except Exception:
        logger.exception("guest document pump failed share=%s", deps.share_id)
        try:
            await close_ws(1011, "document pump failed")
        except Exception:
            logger.debug("close on failed document pump skipped", exc_info=True)
        raise

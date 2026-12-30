"""podcast-relay - TLS-edge reverse tunnel for host-online DAW sharing."""

from __future__ import annotations

import asyncio
import copy
import logging
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from podcast_mcp import settings
from podcast_mcp.util.body_limits import relay_ws_max_size
from podcast_relay.caps import RelayMeter, load_caps_config
from podcast_relay.csp_reports import router as csp_reports_router
from podcast_relay.guest_headers import add_nosniff
from podcast_relay.policy import RelayConfigError, RelayPolicy, load_policy, watch_denylist
from podcast_relay.reports import router as reports_router
from podcast_relay.reports import start_report_worker
from podcast_relay.routes.enroll import build_enroll_router
from podcast_relay.routes.guest_ws import build_guest_ws_router
from podcast_relay.routes.proxy import build_proxy_router
from podcast_relay.routes.status import build_status_router
from podcast_relay.routes.tunnel import build_tunnel_router
from podcast_relay.state import RelayState
from podcast_relay.usage import UsageLedger
from podcast_relay.version import read_relay_version
from podcast_relay.ws_protocol import RelayWsProtocol

USAGE_FLUSH_SEC = 10.0

log = logging.getLogger(__name__)


def _parse_host_tokens() -> tuple[set[str], dict[str, str]]:
    from podcast_mcp.util.relay_protocol.share_claims import parse_host_token_map

    raw = settings.text("PODCAST_RELAY_HOST_TOKENS")
    if not raw:
        return set(), {}
    return parse_host_token_map(raw)


def _allow_open_tunnel() -> bool:
    return settings.flag("PODCAST_RELAY_ALLOW_OPEN_TUNNEL")


def _watch_denylist_while_running(app: FastAPI, state: RelayState, policy: RelayPolicy) -> None:
    tasks: list[asyncio.Task[None]] = []

    async def start() -> None:
        tasks.append(asyncio.create_task(watch_denylist(policy, state.close_denied)))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)


def _open_usage_ledger() -> UsageLedger:
    path = settings.text("PODCAST_RELAY_USAGE_DB")
    return UsageLedger(Path(path).expanduser() if path else None)


async def flush_usage_every(ledger: UsageLedger, interval_sec: float = USAGE_FLUSH_SEC) -> None:
    """Write the counters every *interval_sec*; a failed write is logged and tried again."""
    while True:
        await asyncio.sleep(interval_sec)
        try:
            await asyncio.to_thread(ledger.flush)
        except Exception:
            log.exception("Could not write the relay usage counters; trying again")


def _flush_usage_while_running(app: FastAPI, ledger: UsageLedger) -> None:
    tasks: list[asyncio.Task[None]] = []

    async def start() -> None:
        tasks.append(asyncio.create_task(flush_usage_every(ledger)))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(ledger.close)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)


def _run_report_worker_while_running(app: FastAPI) -> None:
    workers: list[tuple[threading.Event, threading.Thread]] = []

    async def start() -> None:
        stop_event = threading.Event()
        workers.append((stop_event, start_report_worker(stop=stop_event)))

    async def stop() -> None:
        for stop_event, _ in workers:
            stop_event.set()
        for _, thread in workers:
            await asyncio.to_thread(thread.join)
        workers.clear()

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)


def create_relay_app() -> FastAPI:
    shared, by_host = _parse_host_tokens()
    policy = load_policy()
    ledger = _open_usage_ledger() if policy is not None else None
    state = RelayState(
        shared,
        allow_open_tunnel=_allow_open_tunnel(),
        host_secrets=by_host,
        policy=policy,
        meter=RelayMeter(load_caps_config(), ledger) if ledger is not None else None,
    )
    app = FastAPI(
        title="Podcast Relay",
        version=read_relay_version(),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.relay = state
    add_nosniff(app)
    app.include_router(reports_router)
    _run_report_worker_while_running(app)
    app.include_router(build_status_router(state))
    if policy is not None:
        app.include_router(build_enroll_router(policy))
        _watch_denylist_while_running(app, state, policy)
        if ledger is not None:
            _flush_usage_while_running(app, ledger)
    app.include_router(csp_reports_router)
    app.include_router(build_tunnel_router(state))
    app.include_router(build_proxy_router(state))
    app.include_router(build_guest_ws_router(state))
    return app


# The relay's own INFO lines (guest CSP violations, guest websocket closes) go to uvicorn's
# stderr handler; uvicorn's default config sets up only its own loggers and would drop them.
_APP_LOGGERS = ("podcast_relay", "podcast_mcp.util.relay_protocol")


def relay_log_config() -> dict[str, Any]:
    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    # A request line names the link it asked for, and the token in it is the link's credential.
    # The filter sits on the handlers to cover every uvicorn logger that writes through them.
    config["filters"] = {
        "link_tokens": {"()": "podcast_relay.log_redaction.LinkTokenFilter"},
        "cap_abort": {"()": "podcast_relay.log_redaction.CapAbortFilter"},
    }
    for handler in config["handlers"].values():
        handler["filters"] = ["link_tokens", "cap_abort"]
    for name in _APP_LOGGERS:
        config["loggers"][name] = {"handlers": ["default"], "level": "INFO", "propagate": False}
    return config


def main() -> None:
    import sys

    import uvicorn

    shared, by_host = _parse_host_tokens()
    try:
        policy = load_policy()
    except RelayConfigError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    if not shared and not by_host and not _allow_open_tunnel() and policy is None:
        print(
            "FATAL: PODCAST_RELAY_HOST_TOKENS is empty. "
            "Set one or more host tokens, set PODCAST_RELAY_SIGNING_KEY to enroll hosts, or set "
            "PODCAST_RELAY_ALLOW_OPEN_TUNNEL=1 for local/dev only.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    # Bind-all is intentional for the public relay edge; override via env for local.
    default_host = "0.0.0.0"  # nosec B104
    host = settings.value("PODCAST_RELAY_HOST", default_host)
    port = int(settings.value("PODCAST_RELAY_PORT", "8081"))
    ws_max_size = relay_ws_max_size()
    uvicorn.run(
        "podcast_relay.app:create_relay_app",
        factory=True,
        host=host,
        port=port,
        log_level="info",
        log_config=relay_log_config(),
        ws=RelayWsProtocol,
        ws_max_size=ws_max_size,
        forwarded_allow_ips=settings.value("PODCAST_RELAY_FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )


if __name__ == "__main__":
    main()

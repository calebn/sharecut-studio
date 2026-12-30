"""TunnelClient - outbound WebSocket tunnel connecting the host to the relay."""

from __future__ import annotations

import asyncio
import binascii
import contextlib
import json
import logging
import math
import signal
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from podcast_mcp.config.runtime import RelayConfig, load_relay_config
from podcast_mcp.models import load_project
from podcast_mcp.project.io import adopt_retired_entry_file
from podcast_mcp.services.collaboration.enrollment import Credentials, Enrollment
from podcast_mcp.services.collaboration.review_shares import list_usable_shares
from podcast_mcp.services.collaboration.tunnel_failure import (
    FailureKind,
    TunnelError,
    TunnelFailure,
    classify_failure,
    relay_rejection,
)
from podcast_mcp.services.collaboration.tunnel_http import _PATH_PREFIXES as _PATH_PREFIXES
from podcast_mcp.services.collaboration.tunnel_http import (
    NO_LIMITS,
    PROXY_TIMEOUT,
    RelayLimits,
    _map_local_path,
    decode_relay_http_request,
    host_object_store_origins,
    send_json_http_error,
    send_rewritten_html_response,
    stream_proxy_response,
)
from podcast_mcp.services.collaboration.tunnel_http import (
    _rewrite_share_html as _rewrite_share_html,
)
from podcast_mcp.services.collaboration.tunnel_status import (
    HEARTBEAT_INTERVAL_SEC,
    LineListener,
    StatusFileListener,
    StatusListener,
    TunnelPhase,
    TunnelStatusTracker,
    heartbeat_loop,
    tunnel_status_path,
)
from podcast_mcp.util.body_limits import relay_ws_max_size
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER, UnsafeProxyPath
from podcast_mcp.util.relay_protocol.guest_ws_log import log_guest_ws_close
from podcast_mcp.util.relay_protocol.protocol import PROTOCOL_VERSION, msg
from podcast_mcp.util.ws_delivery import (
    TUNNEL_STALL_TIMEOUT_S,
    WS_SEND_TIMEOUT_S,
    SerializedWsWriter,
    TextWsStream,
    ws_close_details,
)

log = logging.getLogger(__name__)


def _enrollment_for(cfg: RelayConfig) -> Enrollment | None:
    return None if cfg.host_token else Enrollment(cfg)


def _relay_host(relay_url: str) -> str:
    """``host[:port]`` of the relay URL; user info and path never reach a status line."""
    parsed = urlparse(relay_url)
    host = parsed.hostname or "unknown"
    return f"{host}:{parsed.port}" if parsed.port else host


def _ws_local_url(local_gui_url: str, local_path: str, query: str) -> str:
    base = local_gui_url.rstrip("/")
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://") :]
    else:
        ws_base = base.replace("http", "ws", 1)
    url = ws_base + local_path
    return f"{url}?{query}" if query else url


def _parse_retry_after_sec(value: object) -> float:
    """Return a finite, non-negative retry delay in seconds, defaulting to 0.0."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0.0:
        return 0.0
    return parsed


class TunnelClient:
    """Outbound WebSocket tunnel connecting the host to the relay server."""

    def __init__(
        self,
        cfg: RelayConfig,
        project_path: Path | None = None,
        *,
        listeners: list[StatusListener] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        enrollment: Enrollment | None = None,
    ) -> None:
        self._cfg = cfg
        self._enrollment = enrollment if enrollment is not None else _enrollment_for(cfg)
        self._credentials: Credentials | None = None
        self._project_path = project_path
        self._sleep = sleep
        self._limits = NO_LIMITS
        self._send: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._pending_registers: int = 0
        self._register_rejection_seq: int = 0
        self._register_rate_limited: tuple[int, float] | None = None
        self._tracker = TunnelStatusTracker(
            relay_host=_relay_host(cfg.relay_url),
            public_base_url=cfg.public_base_url,
            listeners=listeners if listeners is not None else [LineListener()],
            secrets=[cfg.host_token],
        )

    @property
    def tracker(self) -> TunnelStatusTracker:
        return self._tracker

    @property
    def register_rate_limited(self) -> tuple[int, float] | None:
        """Return ``(rejection_seq, retry_after_sec)`` while a live ``register`` rejection stands."""
        return self._register_rate_limited

    def _load_shares(self) -> list[dict[str, Any]]:
        if self._project_path is None:
            return []
        from podcast_mcp.util.relay_protocol.share_claims import attach_share_claims

        proj = load_project(self._project_path)
        rows = [
            {
                "token": row["token"],
                "capabilities": list(row.get("capabilities") or []),
            }
            for row in list_usable_shares(proj)
            if row.get("token")
        ]
        self._tracker.add_secrets([row["token"] for row in rows])
        secret = self._cfg.host_token or (self._credentials.claim_key if self._credentials else "")
        if not secret:
            return rows
        return attach_share_claims(rows, host_id=self._host_id, secret=secret)

    @property
    def _host_id(self) -> str:
        """The id the relay knows this host by: the install id it assigned, else the host id."""
        return self._credentials.install_id if self._credentials else self._cfg.host_id

    def _build_shares(self) -> list[dict[str, Any]]:
        try:
            return self._load_shares()
        except Exception:
            log.exception("Could not load shares from project")
            return []

    async def readvertise(self, project_path: Path) -> bool:
        """Send one ``register`` frame on the live session and return True.

        With no session, or when the shares cannot be read, return False and nothing is sent:
        an empty frame would drop every route. The next connect advertises ``project_path``.
        The relay's ``register`` ack or ``relay_register`` rate-limit error arrives in
        ``_serve_messages``.
        """
        self._project_path = project_path
        send = self._send
        if send is None:
            return False
        try:
            shares = await asyncio.to_thread(self._load_shares)
        except Exception:
            log.exception("Could not load shares from project")
            return False
        store_origins = await asyncio.to_thread(host_object_store_origins)
        if self._send is not send:
            return False
        self._pending_registers += 1
        self._register_rate_limited = None
        try:
            await send(msg("register", shares=shares, object_store_origins=list(store_origins)))
        except BaseException:
            self._pending_registers = max(0, self._pending_registers - 1)
            raise
        return True

    async def _proxy_http(
        self,
        http_client: Any,
        request_data: dict[str, Any],
        *,
        send: Any,
    ) -> None:
        """Fetch from local GUI and send one or more ``http_response`` frames."""
        req_id = str(request_data.get("id") or "")
        method = str(request_data.get("method") or "GET")
        path_suffix = str(request_data.get("path") or "")
        query = str(request_data.get("query") or "")
        share_token = str(request_data.get("share_token") or "")
        try:
            headers, body = decode_relay_http_request(
                request_data, video_spent=self._limits.video_spent
            )
        except (ValueError, binascii.Error) as exc:
            log.warning("Rejected malformed relay HTTP request: %s", self._tracker.redact(str(exc)))
            await send_json_http_error(send, req_id, 400, b'{"detail":"invalid proxy request"}')
            return
        try:
            local_path = _map_local_path(path_suffix, share_token)
        except UnsafeProxyPath as exc:
            log.warning(
                "Rejected unsafe proxy path %r: %s",
                self._tracker.redact(path_suffix),
                self._tracker.redact(str(exc)),
            )
            await send_json_http_error(send, req_id, 400, b'{"detail":"unsafe proxy path"}')
            return

        url = self._cfg.local_gui_url.rstrip("/") + local_path
        if query:
            url = url + "?" + query
        response_started = False

        def _mark_started() -> None:
            nonlocal response_started
            response_started = True

        try:
            # Do not follow redirects: the share /audio route may 302 to object storage so the
            # browser fetches media outside the WebSocket tunnel.
            async with http_client.stream(
                method,
                url,
                headers=headers,
                content=body,
                follow_redirects=False,
                timeout=PROXY_TIMEOUT,
            ) as resp:
                resp_headers = dict(resp.headers)
                ctype = (resp_headers.get("content-type") or "").lower()
                if share_token and "text/html" in ctype:
                    await send_rewritten_html_response(
                        send,
                        req_id,
                        resp,
                        resp_headers,
                        share_token=share_token,
                        path_suffix=path_suffix,
                    )
                    return
                await stream_proxy_response(
                    send,
                    req_id,
                    resp,
                    resp_headers,
                    request_data,
                    method=method,
                    ctype=ctype,
                    on_chunk_sent=_mark_started,
                )
        except Exception as exc:
            log.warning(
                "Proxy error for %s %s: %s",
                method,
                self._tracker.redact(url),
                self._tracker.redact(str(exc)),
            )
            await send(
                msg(
                    "http_response",
                    id=req_id,
                    status=502,
                    headers={"cache-control": "no-store"},
                    body_b64="",
                    eof=True,
                    delivery_error=response_started,
                )
            )

    @staticmethod
    async def _bridge_ws_frames(
        local_ws: Any, stream: TextWsStream, stream_id: str, send: Any
    ) -> tuple[int, str, str]:
        from websockets.exceptions import ConnectionClosed

        queue = stream.queue

        async def _to_relay() -> None:
            try:
                async for frame in local_ws:
                    text = (
                        frame if isinstance(frame, str) else frame.decode("utf-8", errors="replace")
                    )
                    await send(msg("ws_data", id=stream_id, text=text))
            except ConnectionClosed:
                pass
            finally:
                queue.close()

        async def _to_local() -> None:
            while True:
                text = await queue.get()
                if text is None:
                    break
                async with asyncio.timeout(WS_SEND_TIMEOUT_S):
                    await local_ws.send(text)

        up = asyncio.create_task(_to_relay())
        down = asyncio.create_task(_to_local())
        close_code = 1000
        close_reason = ""
        close_site = "tunnel.local_closed"
        done: set[asyncio.Task[None]] = set()
        try:
            done, _ = await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
            if stream.close_code != 1000:
                close_code = stream.close_code
                close_reason = stream.close_reason
            elif up in done:
                close_code = int(getattr(local_ws, "close_code", None) or 1000)
                close_reason = str(getattr(local_ws, "close_reason", None) or "")
            else:
                try:
                    down.result()
                except TimeoutError:
                    close_code = 1013
                    close_reason = "slow consumer"
                    close_site = "tunnel.to_local_send_timeout"
        finally:
            for task in (up, down):
                if not task.done():
                    task.cancel()
            await asyncio.gather(up, down, return_exceptions=True)
            if close_code != 1000 and up not in done:
                async with asyncio.timeout(WS_SEND_TIMEOUT_S):
                    await local_ws.close(code=close_code, reason=close_reason)
        return close_code, close_reason, close_site

    async def _proxy_ws(
        self,
        open_data: dict[str, Any],
        stream: TextWsStream,
        *,
        send: Any,
        streams: dict[str, TextWsStream],
    ) -> None:
        """Bridge a guest WS to the local GUI. The caller has put ``stream`` in ``streams``."""
        import websockets

        stream_id = str(open_data.get("id") or "")
        path_suffix = str(open_data.get("path") or "")
        query = str(open_data.get("query") or "")
        share_token = str(open_data.get("share_token") or "")
        if not stream_id:
            return
        try:
            local_path = _map_local_path(path_suffix, share_token)
        except UnsafeProxyPath as exc:
            log.warning(
                "Rejected unsafe guest WS path %r: %s",
                self._tracker.redact(path_suffix),
                self._tracker.redact(str(exc)),
            )
            streams.pop(stream_id, None)
            await send(msg("ws_close", id=stream_id, code=4400, reason="unsafe path"))
            return

        url = _ws_local_url(self._cfg.local_gui_url, local_path, query)
        close_code = 1000
        close_reason = ""
        close_site = "tunnel.local_closed"
        try:
            async with websockets.connect(
                url,
                max_size=relay_ws_max_size(),
                open_timeout=30.0,
                ping_interval=20.0,
                ping_timeout=120.0,
                additional_headers={RELAYED_REQUEST_HEADER: "1"},
            ) as local_ws:
                close_code, close_reason, close_site = await self._bridge_ws_frames(
                    local_ws, stream, stream_id, send
                )
        except TimeoutError:
            close_code = 1013
            close_reason = "slow consumer"
            close_site = "tunnel.connect_or_handshake_timeout"
        except Exception as exc:
            close_code = 1011
            close_reason = "proxy failed"
            close_site = "tunnel.proxy_failed"
            log.warning(
                "Guest WS proxy error for %s: %s",
                self._tracker.redact(url),
                self._tracker.redact(str(exc)),
            )
        finally:
            streams.pop(stream_id, None)
            log_guest_ws_close(
                "tunnel",
                close_site,
                stream_id=stream_id,
                code=close_code,
                reason=close_reason,
            )
            with contextlib.suppress(Exception):  # pragma: no cover
                await send(
                    msg("ws_close", id=stream_id, code=close_code, reason=close_reason[:120])
                )

    async def _run_once(self) -> None:
        """Single connect → hello → register → proxy until disconnect."""
        import httpx
        import websockets

        cfg = self._cfg
        if self._enrollment is not None:
            self._credentials = await self._enrollment.credentials()
            self._tracker.add_secrets([self._credentials.lease, self._credentials.claim_key])
        shares = await asyncio.to_thread(self._build_shares)

        async with websockets.connect(
            cfg.relay_url,
            max_size=relay_ws_max_size(),
            open_timeout=30.0,
            ping_interval=20.0,
            ping_timeout=120.0,
        ) as ws:

            async def write(payload: dict[str, Any]) -> None:
                await ws.send(json.dumps(payload))

            async def close(code: int, reason: str) -> None:
                await ws.close(code=code, reason=reason)

            transport = getattr(ws, "transport", None)
            writer = SerializedWsWriter(
                write,
                close,
                timeout=TUNNEL_STALL_TIMEOUT_S,
                # One connection carries every guest's traffic, so time spent waiting a turn is no stall.
                deadline_includes_queue=False,
                progress=getattr(transport, "get_write_buffer_size", None),
                abort=getattr(transport, "abort", None),
            )
            send = writer.send

            share_count, self._limits = await self._register(ws, send, shares)
            self._tracker.connected(share_count=share_count, limits=self._limits)
            self._send = send
            try:
                async with httpx.AsyncClient() as http_client:
                    await self._serve_messages(ws, http_client, send)
            finally:
                self._send = None
                self._pending_registers = 0
                self._register_rate_limited = None

    @staticmethod
    def _expect_ack(ack: Mapping[str, Any], expected: str) -> Mapping[str, Any]:
        """Return ``ack`` when it is the ok ``expected`` frame, else raise the classified failure."""
        if ack.get("type") == expected and ack.get("ok"):
            return ack
        if ack.get("type") == "error":
            retry_after = ack.get("retry_after_sec")
            raise TunnelError(
                relay_rejection(
                    str(ack.get("detail") or ""),
                    retry_after_sec=float(retry_after)
                    if isinstance(retry_after, int | float)
                    else 0.0,
                )
            )
        raise TunnelError(
            TunnelFailure(FailureKind.ERROR, f"Relay rejected {expected}: unexpected reply")
        )

    async def _register(
        self, ws: Any, send: Any, shares: list[dict[str, Any]]
    ) -> tuple[int, RelayLimits]:
        """Hello, then register ``shares``. Returns how many the relay accepted and what it holds back."""
        cfg = self._cfg
        credentials = {"lease": self._credentials.lease} if self._credentials else {}
        store_origins = await asyncio.to_thread(host_object_store_origins)
        extra_hello: dict[str, Any] = (
            {"object_store_origins": list(store_origins)} if store_origins else {}
        )
        await send(
            msg(
                "hello",
                host_token=cfg.host_token,
                host_id=self._host_id,
                protocol_version=PROTOCOL_VERSION,
                **credentials,
                **extra_hello,
            )
        )
        try:
            self._expect_ack(json.loads(await ws.recv()), "hello")
        except TunnelError as exc:
            if exc.failure.stale_lease and self._enrollment is not None:
                self._enrollment.mark_stale()
            raise
        await send(msg("register", shares=shares))
        reg_ack = self._expect_ack(json.loads(await ws.recv()), "register")
        accepted = reg_ack.get("share_count")
        return (
            accepted if isinstance(accepted, int) else len(shares),
            RelayLimits.of(reg_ack),
        )

    def _apply_limits(self, frame: Mapping[str, Any]) -> None:
        """Show what the relay holds back while connected; a repeat of the same is quiet."""
        self._limits = RelayLimits.of(frame)
        status = self._tracker.status
        if status.phase is TunnelPhase.CONNECTED and status.limits != self._limits:
            self._tracker.connected(share_count=status.share_count or 0, limits=self._limits)

    async def _serve_messages(self, ws: Any, http_client: Any, send: Any) -> None:
        tasks: set[asyncio.Task[None]] = set()
        ws_streams: dict[str, TextWsStream] = {}
        try:
            while True:
                raw = json.loads(await ws.recv())
                mtype = raw.get("type")
                task: asyncio.Task[None] | None = None
                if mtype == "http":
                    task = asyncio.create_task(self._proxy_http(http_client, raw, send=send))
                elif mtype == "ws_open":
                    opened = ws_streams[str(raw.get("id") or "")] = TextWsStream()
                    task = asyncio.create_task(
                        self._proxy_ws(raw, opened, send=send, streams=ws_streams)
                    )
                elif mtype in ("ws_data", "ws_close"):
                    stream_id = str(raw.get("id") or "")
                    stream = (
                        ws_streams.pop(stream_id, None)
                        if mtype == "ws_close"
                        else ws_streams.get(stream_id)
                    )
                    if stream is not None:
                        if mtype == "ws_close":
                            code, reason = ws_close_details(raw.get("code"), raw.get("reason"))
                            log_guest_ws_close(
                                "tunnel",
                                "tunnel.relay_ws_close",
                                stream_id=stream_id,
                                code=code,
                                reason=reason,
                            )
                            stream.close(code, reason)
                        else:
                            try:
                                stream.queue.put_nowait(str(raw.get("text") or ""))
                            except asyncio.QueueFull:
                                log_guest_ws_close(
                                    "tunnel",
                                    "tunnel.host_backlog_full",
                                    stream_id=stream_id,
                                    code=1013,
                                    reason="host backlog full",
                                )
                                stream.close(1013, "host backlog full", discard=True)
                elif mtype == "ping":
                    log.debug("Relay ping answered")
                    await send(msg("pong"))
                elif mtype in ("limit", "register"):
                    self._apply_limits(raw)
                    if mtype == "register":
                        self._pending_registers = max(0, self._pending_registers - 1)
                        self._register_rate_limited = None
                elif mtype == "error":
                    log.error("Relay error: %s", self._tracker.redact(str(raw.get("detail"))))
                    if raw.get("bucket") == "relay_register":
                        self._pending_registers = max(0, self._pending_registers - 1)
                        if self._pending_registers == 0:
                            retry_after = _parse_retry_after_sec(raw.get("retry_after_sec"))
                            self._register_rejection_seq += 1
                            self._register_rate_limited = (
                                self._register_rejection_seq,
                                retry_after,
                            )
                            log.warning(
                                "Relay rate-limited tunnel re-registration; retrying after %.2fs",
                                retry_after,
                            )
                else:
                    log.debug("Unhandled relay message type: %s", mtype)
                if task is not None:
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
        finally:
            for stream_id, stream in list(ws_streams.items()):
                log_guest_ws_close(
                    "tunnel",
                    "tunnel.disconnected",
                    stream_id=stream_id,
                    code=1013,
                    reason="tunnel disconnected",
                )
                stream.close(1013, "tunnel disconnected", discard=True)
            ws_streams.clear()
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def run(
        self,
        *,
        max_attempts: int | None = None,
        initial_delay_sec: float = 1.0,
        max_delay_sec: float = 60.0,
    ) -> None:
        """Connect to the relay; reconnect with backoff until cancelled or a fatal failure.

        ``max_attempts`` limits consecutive failed tries (None = unlimited); a session
        that reached Connected resets the count and the backoff. Auth and config
        failures raise ``TunnelError`` at once. Cancellation propagates without
        reconnecting. Every exit but a failure leaves the status Stopped; a failure
        stays Failed so the host still sees why.
        """
        heartbeat = asyncio.create_task(heartbeat_loop(self._tracker, HEARTBEAT_INTERVAL_SEC))
        renewals = (
            asyncio.create_task(self._enrollment.keep_fresh())
            if self._enrollment is not None
            else None
        )
        try:
            await self._reconnect_loop(max_attempts, initial_delay_sec, max_delay_sec)
        finally:
            heartbeat.cancel()
            if renewals is not None:
                renewals.cancel()
            await asyncio.gather(*(t for t in (heartbeat, renewals) if t), return_exceptions=True)
            if self._tracker.status.phase is not TunnelPhase.FAILED:
                self._tracker.stopped()

    async def _reconnect_loop(
        self, max_attempts: int | None, initial_delay_sec: float, max_delay_sec: float
    ) -> None:
        import secrets

        tracker = self._tracker
        rng = secrets.SystemRandom()
        failures = 0
        delay = initial_delay_sec
        tracker.connecting()
        while True:
            error: Exception | None = None
            try:
                await self._run_once()
                failure = TunnelFailure(FailureKind.RELAY_CLOSED, "relay ended the session")
            except (asyncio.CancelledError, ImportError):
                raise
            except Exception as exc:
                error = exc
                failure = classify_failure(exc)
            if tracker.status.phase is TunnelPhase.CONNECTED:
                failures = 0
                delay = initial_delay_sec
            failures += 1
            if failure.fatal:
                tracker.failed(failure)
                if isinstance(error, TunnelError):
                    raise error
                raise TunnelError(failure) from error
            tracker.disconnected(failure)
            if max_attempts is not None and failures >= max_attempts:
                tracker.failed(failure, gave_up_after=failures)
                if error is not None:
                    raise error
                return
            wait = max(delay, failure.retry_after_sec)
            wait += rng.uniform(0, min(1.0, wait * 0.25))
            tracker.reconnecting(attempt=failures, delay_sec=wait)
            await (self._sleep or asyncio.sleep)(wait)
            delay = min(max_delay_sec, delay * 2.0)


async def _run_until_signalled(client: TunnelClient) -> None:
    """Run ``client`` until SIGINT or SIGTERM, then return once it wrote its final status.

    The signal cancels the run, so the status file says Stopped before the process
    exits. Where the loop cannot take signal handlers (Windows, a non-main thread) the
    default behavior stays and a killed process is told apart by its recorded pid.
    """
    loop = asyncio.get_running_loop()
    running = asyncio.ensure_future(client.run())
    handled: list[signal.Signals] = []
    for stop in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(stop, running.cancel)
        except (NotImplementedError, RuntimeError):
            continue
        handled.append(stop)
    try:
        await running
    except asyncio.CancelledError:
        pass
    finally:
        for stop in handled:
            loop.remove_signal_handler(stop)


def run_tunnel_sync(
    project_path: Path | None = None,
    *,
    relay_url: str | None = None,
    host_token: str | None = None,
    public_base_url: str | None = None,
    local_gui_url: str | None = None,
    config_path: Path | None = None,
    emit: Callable[[str], None] | None = None,
) -> None:
    """Block the calling thread running the tunnel client event loop.

    ``emit`` receives one line per connection state change (default: ``log.info``).
    The live status snapshot the GUI reads is written to ``tunnel_status_path(cfg)``
    under the machine cache, whatever ``config_path`` is. A retired entry file name or a
    workspace folder in *project_path* is resolved once here, so every reconnect reads the
    same entry file. SIGINT and SIGTERM stop the tunnel cleanly: the snapshot ends Stopped
    and this function returns.
    Raises ``TunnelError`` on an auth or config failure that retrying cannot fix.
    """
    cfg = load_relay_config(
        config_path,
        relay_url=relay_url,
        host_token=host_token,
        public_base_url=public_base_url,
        local_gui_url=local_gui_url,
    )
    if project_path is not None:
        project_path = adopt_retired_entry_file(project_path)
    listeners: list[StatusListener] = [
        LineListener(emit),
        StatusFileListener(tunnel_status_path(cfg)),
    ]
    client = TunnelClient(cfg, project_path=project_path, listeners=listeners)
    asyncio.run(_run_until_signalled(client))

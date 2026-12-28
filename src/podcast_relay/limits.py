"""Relay-side rate limits (coarse; protect tunnel droplet before proxy)."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable

from podcast_mcp.util.rate_limit import (
    ConcurrencyGate,
    GateSpec,
    KeyedLimiter,
    LimiterSet,
    RateLimitDecision,
    RateSpec,
    env_flag,
    is_review_audio_path,
)
from podcast_mcp.util.ws_limits import (
    RECORD_LINK_MAX_SOCKETS,
    RECORD_LINK_MESSAGE_BURST,
    RECORD_LINK_MESSAGE_RPM,
    RECORD_LINK_SIGNAL_BURST,
    RECORD_LINK_SIGNAL_RPM,
)


def relay_rate_limit_enabled() -> bool:
    return env_flag("PODCAST_RELAY_RATE_LIMIT", default=True)


class RelayLimiters(LimiterSet):
    TABLE = (
        RateSpec("token_http", "relay_token", "PODCAST_RELAY_TOKEN", 600.0, 80.0),
        RateSpec("ip_http", "relay_ip", "PODCAST_RELAY_IP", 1200.0, 120.0),
        GateSpec(
            "token_concurrent", "relay_token_concurrent", "PODCAST_RELAY_TOKEN_CONCURRENT", 24
        ),
        GateSpec("host_concurrent", "relay_host_concurrent", "PODCAST_RELAY_HOST_CONCURRENT", 96),
        GateSpec("audio_concurrent", "relay_audio_concurrent", "PODCAST_RELAY_AUDIO_CONCURRENT", 8),
        GateSpec("ws_concurrent", "relay_ws_concurrent", "PODCAST_RELAY_WS_CONCURRENT", 8),
        RateSpec("ws_msg", "relay_ws_msg", "PODCAST_RELAY_WS_MSG", 120.0, 30.0),
        RateSpec("ws_presence", "relay_ws_presence", "PODCAST_RELAY_WS_PRESENCE", 900.0, 60.0),
        # One record link carries every guest of a room (#6557). Its message bucket holds what
        # the host's two per-link buckets take together, because the relay drops a frame in
        # silence. The relay also counts Heartbeat and HeadphonesAck here, which the host does not
        # limit.
        GateSpec(
            "ws_record_concurrent",
            "relay_ws_record_concurrent",
            "PODCAST_RELAY_WS_RECORD_CONCURRENT",
            RECORD_LINK_MAX_SOCKETS,
        ),
        RateSpec(
            "ws_record_msg",
            "relay_ws_record_msg",
            "PODCAST_RELAY_WS_RECORD_MSG",
            RECORD_LINK_MESSAGE_RPM + RECORD_LINK_SIGNAL_RPM,
            RECORD_LINK_MESSAGE_BURST + RECORD_LINK_SIGNAL_BURST,
        ),
        # Bytes one record link's guests put on the host's tunnel backlog (#6557), counted as
        # queued: JSON, where a control character is six. A media server `Live` frame may be
        # about 876 KiB, about 1.8 MB queued at worst, and the backlog holds 32 MiB for every
        # share on the host, so `ws_msg` alone would let one link fill it in one burst. A whole
        # 10-person offer is about 100 KB, and the nine guests of one link joining such a room
        # together queue about 5.4 MB, so 8 MiB at once (four of the largest frames) earned back
        # at 16 MiB a minute covers them and stays well under the backlog.
        RateSpec(
            "ws_record_bytes",
            "relay_ws_record_bytes",
            "PODCAST_RELAY_WS_RECORD_BYTES",
            16_777_216.0,
            8_388_608.0,
        ),
        RateSpec("register", "relay_register", "PODCAST_RELAY_REGISTER", 60.0, 20.0),
        # 5 per subnet per day: refill is 5/1440 per minute, so a burst of 5 then one every ~5 h.
        RateSpec(
            "enroll_subnet", "relay_enroll_subnet", "PODCAST_RELAY_ENROLL_SUBNET", 0.0035, 5.0
        ),
        RateSpec("enroll_global", "relay_enroll_global", "PODCAST_RELAY_ENROLL_GLOBAL", 10.0, 60.0),
        RateSpec("renew", "relay_renew", "PODCAST_RELAY_RENEW", 6.0, 6.0),
        # Per client IP. A generous burst because guests behind one NAT share a bucket.
        RateSpec(
            "notice_continue",
            "relay_notice_continue",
            "PODCAST_RELAY_NOTICE_CONTINUE",
            30.0,
            10.0,
        ),
        # Per client IP. One page load can post a burst of CSP reports; extras are dropped.
        RateSpec("csp_report", "relay_csp_report", "PODCAST_RELAY_CSP_REPORT", 30.0, 20.0),
    )

    token_http: KeyedLimiter
    ip_http: KeyedLimiter
    token_concurrent: ConcurrencyGate
    host_concurrent: ConcurrencyGate
    audio_concurrent: ConcurrencyGate
    ws_concurrent: ConcurrencyGate
    ws_msg: KeyedLimiter
    ws_presence: KeyedLimiter
    ws_record_concurrent: ConcurrencyGate
    ws_record_msg: KeyedLimiter
    ws_record_bytes: KeyedLimiter
    register: KeyedLimiter
    enroll_subnet: KeyedLimiter
    enroll_global: KeyedLimiter
    renew: KeyedLimiter
    notice_continue: KeyedLimiter
    csp_report: KeyedLimiter


_LIMITERS: RelayLimiters | None = None


def get_relay_limiters() -> RelayLimiters:
    global _LIMITERS
    if _LIMITERS is None:
        _LIMITERS = RelayLimiters()
    return _LIMITERS


def reset_relay_limiters_for_tests(*, clock: Callable[[], float] | None = None) -> None:
    global _LIMITERS
    if _LIMITERS is not None:
        _LIMITERS.reset()
    _LIMITERS = RelayLimiters(clock=clock) if clock is not None else None


def is_presence_ws_text(text: str) -> bool:
    """Coarse relay classifier; host limiter is authoritative.

    ``RosterRequest`` (a guest's out-of-band resync request on a roster-version gap)
    shares the presence bucket: like ``Presence``, it is frequent, small and per-connection
    throttled server-side (the host ``ws_roster_request`` limiter, ``remote_mcp/limits.py``),
    not a durable command.
    """
    stripped = text.lstrip()
    return len(text) <= 2048 and (
        stripped.startswith('{"type":"Presence"') or stripped.startswith('{"type":"RosterRequest"')
    )


def check_register(host_token: str) -> RateLimitDecision:
    if not relay_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket="relay_register")
    return get_relay_limiters().register.allow(host_token or "anonymous")


def client_subnet(client_ip: str | None) -> str:
    """The enrollment bucket for an address: its /24 (IPv4) or /48 (IPv6); unparsable shares one."""
    try:
        address = ipaddress.ip_address((client_ip or "").strip())
    except ValueError:
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


def check_enroll(client_ip: str | None) -> RateLimitDecision:
    """Subnet first, then the global rate, so a refused subnet never spends a global token.

    A client that has used up its own /24 can then only hurt itself, not hold the shared bucket
    empty and lock every other install out of enrolling.
    """
    if not relay_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket="relay_enroll_subnet")
    lim = get_relay_limiters()
    own = lim.enroll_subnet.allow(client_subnet(client_ip))
    if not own.allowed:
        return own
    return lim.enroll_global.allow("all")


def check_renew(install_id: str) -> RateLimitDecision:
    if not relay_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket="relay_renew")
    return get_relay_limiters().renew.allow(install_id)


def check_notice_continue(client_ip: str | None) -> RateLimitDecision:
    if not relay_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket="relay_notice_continue")
    ip_key = (client_ip or "").strip() or "unknown"
    return get_relay_limiters().notice_continue.allow(ip_key)


def check_csp_report(client_ip: str | None) -> RateLimitDecision:
    if not relay_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket="relay_csp_report")
    ip_key = (client_ip or "").strip() or "unknown"
    return get_relay_limiters().csp_report.allow(ip_key)


def check_proxy_rpm(
    *,
    token: str,
    client_ip: str | None,
    path_suffix: str,
) -> RateLimitDecision:
    """RPM checks only (no concurrency). Audio paths skip RPM."""
    if not relay_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket="relay_token")
    if is_review_audio_path(path_suffix):
        return RateLimitDecision(allowed=True, bucket="relay_audio")
    lim = get_relay_limiters()
    tok = lim.token_http.allow(token)
    if not tok.allowed:
        return tok
    ip_key = (client_ip or "").strip() or "unknown"
    return lim.ip_http.allow(ip_key)


__all__ = [
    "check_csp_report",
    "check_enroll",
    "check_notice_continue",
    "check_proxy_rpm",
    "check_register",
    "check_renew",
    "client_subnet",
    "get_relay_limiters",
    "is_presence_ws_text",
    "relay_rate_limit_enabled",
    "reset_relay_limiters_for_tests",
]

"""Host-side share / remote-MCP rate limits (semantic read vs mutate)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from podcast_mcp.services.remote_mcp.results import JsonRpcErrorResponse
from podcast_mcp.util.rate_limit import (
    ConcurrencyGate,
    GateSpec,
    KeyedLimiter,
    LimiterSet,
    RateLimitDecision,
    RateSpec,
    env_flag,
    is_review_audio_path,
    public_bucket_name,
    rate_limit_detail,
)
from podcast_mcp.util.ws_limits import (
    RECORD_LINK_GUEST_SEATS,
    RECORD_LINK_MAX_SOCKETS,
    RECORD_LINK_MESSAGE_BURST,
    RECORD_LINK_MESSAGE_RPM,
    RECORD_LINK_SIGNAL_BURST,
    RECORD_LINK_SIGNAL_RPM,
)

_MUTATE_TOOLS: frozenset[str] = frozenset(
    {
        "guest_add_comment",
        "guest_add_reply",
        "guest_approve_review",
        "guest_clear_review_approval",
        "guest_set_action_done",
        "guest_submit_document_command",
        "guest_render_preview",
        "guest_pending_preview",
        "guest_audition_context",
        "guest_upload_media",
        "guest_pipeline_run",
        "guest_pipeline_job_cancel",
        "guest_export_start",
        "guest_export_job_cancel",
        "guest_speaker_split",
        "guest_speaker_job_cancel",
        "guest_speaker_move_lane_span",
        "guest_transcript_vocabulary_put",
        "guest_transcript_refine_done",
        "guest_transcript_refine_waive",
        "guest_transcript_replacement_preview",
        "guest_transcript_word_timing_context",
        "guest_transcript_export",
    }
)


def host_rate_limit_enabled() -> bool:
    return env_flag("PODCAST_RATE_LIMIT", default=True)


class HostLimiters(LimiterSet):
    TABLE = (
        RateSpec("read", "host_read", "PODCAST_RATE_LIMIT_READ", 300.0, 60.0),
        RateSpec("mutate", "host_mutate", "PODCAST_RATE_LIMIT_MUTATE", 60.0, 20.0),
        # Audio chunks of a link's tracks: a seek asks for a few per track for every guest at once,
        # so not from the "read" bucket.
        RateSpec("review_chunk", "host_review_chunk", "PODCAST_REVIEW_CHUNK", 1200.0, 240.0),
        # Video bytes one review link may send: 5 GB, earned back over a day. That slows how fast
        # one link's picture uses the relay's monthly allowance, which carries every link's sound.
        RateSpec(
            "review_picture_bytes",
            "host_review_picture_bytes",
            "PODCAST_REVIEW_PICTURE_BYTES",
            3_500_000.0,
            5_000_000_000.0,
        ),
        # The previews of a link's picture. A grid of nine loads a file for each camera, and the
        # next one too, so not from what the page reads with nor from the places for sound.
        RateSpec("review_picture", "host_review_picture", "PODCAST_REVIEW_PICTURE", 1200.0, 240.0),
        GateSpec(
            "review_picture_concurrent",
            "host_review_picture_concurrent",
            "PODCAST_REVIEW_PICTURE_CONCURRENT",
            36,
        ),
        # The small pictures beside comments: each runs ffmpeg once, so not from the "read" bucket
        # the page lives on, and only a few at a time.
        RateSpec("review_frame", "host_review_frame", "PODCAST_REVIEW_FRAME", 300.0, 60.0),
        GateSpec(
            "review_frame_concurrent",
            "host_review_frame_concurrent",
            "PODCAST_REVIEW_FRAME_CONCURRENT",
            4,
        ),
        # The titles, stills and captions over a link's picture, drawn as they come up. Comments
        # ask for theirs all at once, so these have places of their own.
        RateSpec("review_over", "host_review_over", "PODCAST_REVIEW_OVER", 900.0, 90.0),
        GateSpec(
            "review_over_concurrent",
            "host_review_over_concurrent",
            "PODCAST_REVIEW_OVER_CONCURRENT",
            4,
        ),
        RateSpec(
            "guest_video_upload",
            "host_guest_video_upload",
            "PODCAST_RATE_LIMIT_VIDEO_UPLOAD",
            120.0,
            40.0,
        ),
        RateSpec("record_read", "host_record_read", "PODCAST_RATE_LIMIT_RECORD_READ", 300.0, 60.0),
        RateSpec(
            "record_mutate", "host_record_mutate", "PODCAST_RATE_LIMIT_RECORD_MUTATE", 60.0, 20.0
        ),
        RateSpec(
            "record_link_read",
            "host_record_link_read",
            "PODCAST_RATE_LIMIT_RECORD_LINK_READ",
            RECORD_LINK_GUEST_SEATS * 300.0,
            RECORD_LINK_GUEST_SEATS * 60.0,
        ),
        RateSpec(
            "record_link_mutate",
            "host_record_link_mutate",
            "PODCAST_RATE_LIMIT_RECORD_LINK_MUTATE",
            RECORD_LINK_GUEST_SEATS * 60.0,
            RECORD_LINK_GUEST_SEATS * 20.0,
        ),
        RateSpec(
            "record_link_video_upload",
            "host_record_link_video_upload",
            "PODCAST_RATE_LIMIT_RECORD_LINK_VIDEO_UPLOAD",
            RECORD_LINK_GUEST_SEATS * 120.0,
            RECORD_LINK_GUEST_SEATS * 40.0,
        ),
        GateSpec(
            "audio_concurrent", "host_audio_concurrent", "PODCAST_RATE_LIMIT_AUDIO_CONCURRENT", 8
        ),
        GateSpec(
            "guest_ws_concurrent", "host_guest_ws_concurrent", "PODCAST_GUEST_WS_CONCURRENT", 8
        ),
        RateSpec(
            "guest_ws_presence", "host_guest_ws_presence", "PODCAST_GUEST_WS_PRESENCE", 900.0, 60.0
        ),
        RateSpec(
            "guest_ws_presence_token",
            "host_guest_ws_presence_token",
            "PODCAST_GUEST_WS_PRESENCE_TOKEN",
            3600.0,
            200.0,
        ),
        RateSpec(
            "ws_roster_request", "host_ws_roster_request", "PODCAST_WS_ROSTER_REQUEST", 60.0, 1.0
        ),
        GateSpec(
            "guest_ws_record_concurrent",
            "host_guest_ws_record_concurrent",
            "PODCAST_GUEST_WS_RECORD_CONCURRENT",
            RECORD_LINK_MAX_SOCKETS,
        ),
        RateSpec("guest_ws_record", "guest_ws_record", "PODCAST_GUEST_WS_RECORD", 600.0, 10.0),
        RateSpec(
            "guest_ws_record_token",
            "guest_ws_record_token",
            "PODCAST_GUEST_WS_RECORD_TOKEN",
            RECORD_LINK_MESSAGE_RPM,
            RECORD_LINK_MESSAGE_BURST,
        ),
        RateSpec(
            "guest_ws_record_signal",
            "guest_ws_record_signal",
            "PODCAST_GUEST_WS_RECORD_SIGNAL",
            1800.0,
            80.0,
        ),
        RateSpec(
            "guest_ws_record_signal_token",
            "guest_ws_record_signal_token",
            "PODCAST_GUEST_WS_RECORD_SIGNAL_TOKEN",
            RECORD_LINK_SIGNAL_RPM,
            RECORD_LINK_SIGNAL_BURST,
        ),
        # Bytes of media server `Live` frames (#6557), beside the signal message buckets: a Live
        # frame may be about 876 KiB (`util/ws_limits.py`), so messages alone would let one
        # socket send about 26 MB/s for the host to handle. Spent per person in the room, by all
        # their sockets together, and only once the room has checked them, so a socket that has
        # not joined or may not use live media never spends anyone's. A 10-person room's whole
        # offer is about 100 KB, and a join that pulls everyone's tracks one by one sends answers
        # adding up to about 1 MB; a reconnect storm is a few of those. 4 MiB at once (more than
        # four of the largest frames, so one always fits a rested bucket), 4 MiB a minute back
        # (about 70 KB/s). There is no link-wide byte bucket: one would either never bind (the
        # room cap times this) or let one person's flood refuse everyone on the link.
        RateSpec(
            "guest_ws_record_live_bytes",
            "guest_ws_record_live_bytes",
            "PODCAST_GUEST_WS_RECORD_LIVE_BYTES",
            4_194_304.0,
            4_194_304.0,
        ),
        RateSpec(
            "auth_magic_request", "auth_magic_request", "PODCAST_AUTH_MAGIC_REQUEST", 30.0, 10.0
        ),
        RateSpec("auth_magic_email", "auth_magic_email", "PODCAST_AUTH_MAGIC_EMAIL", 6.0, 3.0),
        RateSpec(
            "auth_magic_consume", "auth_magic_consume", "PODCAST_AUTH_MAGIC_CONSUME", 60.0, 20.0
        ),
        RateSpec(
            "auth_password_login", "auth_password_login", "PODCAST_AUTH_PASSWORD_LOGIN", 30.0, 10.0
        ),
        RateSpec(
            "auth_password_account",
            "auth_password_account",
            "PODCAST_AUTH_PASSWORD_ACCOUNT",
            6.0,
            3.0,
        ),
        RateSpec(
            "auth_passkey_begin", "auth_passkey_begin", "PODCAST_AUTH_PASSKEY_BEGIN", 30.0, 10.0
        ),
        RateSpec(
            "auth_passkey_finish", "auth_passkey_finish", "PODCAST_AUTH_PASSKEY_FINISH", 30.0, 10.0
        ),
        RateSpec(
            "auth_agent_credential",
            "auth_agent_credential",
            "PODCAST_AUTH_AGENT_CREDENTIAL",
            30.0,
            10.0,
        ),
    )

    read: KeyedLimiter
    review_picture_bytes: KeyedLimiter
    review_picture: KeyedLimiter
    review_picture_concurrent: ConcurrencyGate
    mutate: KeyedLimiter
    review_chunk: KeyedLimiter
    review_frame: KeyedLimiter
    review_frame_concurrent: ConcurrencyGate
    review_over: KeyedLimiter
    review_over_concurrent: ConcurrencyGate
    guest_video_upload: KeyedLimiter
    record_link_video_upload: KeyedLimiter
    record_link_mutate: KeyedLimiter
    record_link_read: KeyedLimiter
    record_mutate: KeyedLimiter
    record_read: KeyedLimiter
    audio_concurrent: ConcurrencyGate
    guest_ws_concurrent: ConcurrencyGate
    guest_ws_record_concurrent: ConcurrencyGate
    guest_ws_presence: KeyedLimiter
    guest_ws_presence_token: KeyedLimiter
    ws_roster_request: KeyedLimiter
    guest_ws_record: KeyedLimiter
    guest_ws_record_token: KeyedLimiter
    guest_ws_record_signal: KeyedLimiter
    guest_ws_record_signal_token: KeyedLimiter
    guest_ws_record_live_bytes: KeyedLimiter
    auth_magic_request: KeyedLimiter
    auth_magic_email: KeyedLimiter
    auth_magic_consume: KeyedLimiter
    auth_password_login: KeyedLimiter
    auth_password_account: KeyedLimiter
    auth_passkey_begin: KeyedLimiter
    auth_passkey_finish: KeyedLimiter
    auth_agent_credential: KeyedLimiter


_LIMITERS: HostLimiters | None = None


def get_host_limiters() -> HostLimiters:
    global _LIMITERS
    if _LIMITERS is None:
        _LIMITERS = HostLimiters()
    return _LIMITERS


def ws_roster_request_allowed(client_key: str) -> bool:
    """Throttle ``RosterRequest`` replies per client id (``host:{client_id}`` on
    ``/api/host/ws``, ``guest:{guest client id}`` on the guest ``/daw/ws``; both survive
    a reconnect): one per second by default. A full roster is the one amplifying reply a
    client can ask for. Off with ``PODCAST_RATE_LIMIT=0``, like every host limiter."""
    if not host_rate_limit_enabled():
        return True
    return get_host_limiters().ws_roster_request.allow(client_key).allowed


def reset_host_limiters_for_tests(*, clock: Callable[[], float] | None = None) -> None:
    global _LIMITERS
    if _LIMITERS is not None:
        _LIMITERS.reset()
    _LIMITERS = HostLimiters(clock=clock) if clock is not None else None


def classify_mcp_rpc(method: str | None, tool_name: str | None = None) -> str:
    """Return ``read`` or ``mutate`` for a JSON-RPC MCP request."""
    m = (method or "").strip()
    if m in {"initialize", "ping", "tools/list"}:
        return "read"
    if m == "tools/call":
        name = (tool_name or "").strip()
        if name in _MUTATE_TOOLS:
            return "mutate"
        return "read"
    return "read"


def classify_review_request(http_method: str, path: str) -> str:
    """Return ``read``, ``mutate``, or ``audio`` for a review-share route."""
    method = http_method.upper()
    if method == "POST":
        return "mutate"
    if is_review_audio_path(path):
        return "audio"
    return "read"


def check_host_bucket(token: str, kind: str) -> RateLimitDecision:
    if not host_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket=f"host_{kind}")
    lim = get_host_limiters()
    if kind == "mutate":
        return lim.mutate.allow(token)
    if kind == "audio":
        return RateLimitDecision(allowed=True, bucket="host_audio")
    if kind == "chunk":
        return lim.review_chunk.allow(token)
    return lim.read.allow(token)


RecordBucket = Literal["read", "mutate", "video_upload"]


def _record_limiters(kind: RecordBucket) -> tuple[KeyedLimiter, KeyedLimiter]:
    lim = get_host_limiters()
    return {
        "read": (lim.record_link_read, lim.record_read),
        "mutate": (lim.record_link_mutate, lim.record_mutate),
        "video_upload": (lim.record_link_video_upload, lim.guest_video_upload),
    }[kind]


def check_record_link_bucket(token: str, kind: RecordBucket) -> RateLimitDecision:
    """Spend from a record link's bucket, before the sender is checked."""
    if not host_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket=f"host_record_link_{kind}")
    return _record_limiters(kind)[0].allow(token)


def check_record_person_bucket(
    token: str, participant_id: str, kind: RecordBucket
) -> RateLimitDecision:
    """Spend from one person's bucket; ``participant_id`` must be verified, or anyone could
    mint buckets. A refusal gives the link its token back."""
    if not host_rate_limit_enabled():
        return RateLimitDecision(allowed=True, bucket=f"host_record_{kind}")
    link, person = _record_limiters(kind)
    decision = person.allow(f"{token}:{participant_id}")
    if not decision.allowed:
        link.refund(token)
    return decision


def mcp_rate_limit_error(req_id: Any, decision: RateLimitDecision) -> JsonRpcErrorResponse:
    bucket = public_bucket_name(decision.bucket)
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {
            "code": -32029,
            "message": (
                f"rate limit exceeded ({bucket}); retry after {decision.retry_after_header}s"
            ),
            "data": rate_limit_detail(decision),
        },
    }


__all__ = [
    "RecordBucket",
    "check_host_bucket",
    "check_record_link_bucket",
    "check_record_person_bucket",
    "classify_mcp_rpc",
    "classify_review_request",
    "get_host_limiters",
    "host_rate_limit_enabled",
    "mcp_rate_limit_error",
    "reset_host_limiters_for_tests",
]

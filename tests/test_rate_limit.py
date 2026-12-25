"""Unit tests for token-bucket rate limiting and host/relay classifiers."""

from __future__ import annotations

import re

import pytest

from podcast_mcp.services.remote_mcp.limits import (
    check_host_bucket,
    classify_mcp_rpc,
    classify_review_request,
    reset_host_limiters_for_tests,
    ws_roster_request_allowed,
)
from podcast_mcp.util.rate_limit import (
    ConcurrencyGate,
    KeyedLimiter,
    RateLimitDecision,
    Spend,
    TokenBucket,
    allow_all,
    env_flag,
    is_review_audio_path,
    rate_limit_detail,
    refund_all,
)
from podcast_relay.limits import (
    check_proxy_rpm,
    check_register,
    get_relay_limiters,
    reset_relay_limiters_for_tests,
)


def test_token_bucket_burst_then_refill():
    now = [0.0]
    b = TokenBucket(rate_per_min=60.0, burst=2.0, clock=lambda: now[0])
    assert b.try_take()[0] is True
    assert b.try_take()[0] is True
    ok, retry = b.try_take()
    assert ok is False
    assert retry > 0
    now[0] = 1.0
    assert b.try_take()[0] is True


def test_a_charge_past_zero_waits_for_a_reserve():
    clock = {"t": 0.0}
    bucket = TokenBucket(rate_per_min=60, burst=100, clock=lambda: clock["t"])
    bucket.charge(99)
    assert bucket.try_take(0) == (True, 0.0)
    bucket.charge(3)  # one second of refill never came: 2 below zero
    assert bucket.try_take(0) == (False, 7.0)  # back to zero, then 5% of the burst
    clock["t"] = 6.0
    assert bucket.try_take(0) == (False, 1.0)
    clock["t"] = 7.0
    assert bucket.try_take(0) == (True, 0.0)
    bucket.charge(4)
    assert bucket.try_take(0) == (True, 0.0), "the reserve can be used once it is back"


def test_keyed_limiter_isolates_keys():
    lim = KeyedLimiter(rate_per_min=60, burst=1, bucket_name="t")
    assert lim.allow("a").allowed
    assert not lim.allow("a").allowed
    assert lim.allow("b").allowed


def test_a_refund_gives_back_what_was_taken_up_to_the_burst():
    now = [0.0]
    bucket = TokenBucket(rate_per_min=0.0, burst=10.0, clock=lambda: now[0])
    assert bucket.try_take(8)[0]
    bucket.refund(5)
    assert bucket.try_take(7)[0] and not bucket.try_take(1)[0]
    bucket.refund(50)
    assert bucket.try_take(10)[0] and not bucket.try_take(1)[0], "never past the burst"


def test_allow_all_spends_from_every_bucket_or_from_none():
    first = KeyedLimiter(rate_per_min=0.0, burst=3.0, bucket_name="first")
    second = KeyedLimiter(rate_per_min=0.0, burst=10.0, bucket_name="second")
    last = KeyedLimiter(rate_per_min=0.0, burst=100.0, bucket_name="last")

    def spends(n: float) -> list[Spend]:
        return [Spend(first, "k"), Spend(second, "k", 4), Spend(last, "k", n)]

    assert allow_all(spends(60)) == RateLimitDecision(allowed=True, bucket="last")
    refused = allow_all(spends(60))  # the last bucket has 40 left
    assert (refused.allowed, refused.bucket) == (False, "last")
    # The refusal left the earlier buckets as they were (first 2, second 6): one more fits, then
    # the second refuses.
    assert allow_all(spends(10)).allowed
    refused = allow_all(spends(10))
    assert (refused.allowed, refused.bucket) == (False, "second")
    assert first.allow("k").allowed, "the second's refusal gave the first its token back"
    assert allow_all([]).allowed


def test_refund_all_gives_back_an_allowed_spend():
    lim = KeyedLimiter(rate_per_min=0.0, burst=5.0, bucket_name="t")
    spends = [Spend(lim, "k", 5)]
    assert allow_all(spends).allowed and not allow_all(spends).allowed
    refund_all(spends)
    assert allow_all(spends).allowed


def test_concurrency_gate():
    g = ConcurrencyGate(limit=1, bucket_name="c")
    assert g.try_enter("k").allowed
    assert not g.try_enter("k").allowed
    g.exit("k")
    assert g.try_enter("k").allowed
    g.exit("k")


def test_concurrency_gate_decrement_and_zero_rate_bucket():
    g = ConcurrencyGate(limit=2, bucket_name="c2")
    assert g.try_enter("k").allowed
    assert g.try_enter("k").allowed
    g.exit("k")  # cur > 1 → decrement branch
    g.exit("k")
    g.exit("missing")  # no-op pop
    g.reset()

    b = TokenBucket(rate_per_min=0.0, burst=1.0)
    assert b.try_take()[0] is True
    ok, retry = b.try_take()
    assert ok is False
    assert retry == 60.0

    detail = rate_limit_detail(
        RateLimitDecision(allowed=False, bucket="host_read", retry_after_sec=1.2)
    )
    assert detail["bucket"] == "read"
    assert detail["detail"] == "rate limit exceeded"


def test_env_flag(monkeypatch):
    monkeypatch.delenv("PODCAST_X", raising=False)
    assert env_flag("PODCAST_X", default=True) is True
    monkeypatch.setenv("PODCAST_X", "0")
    assert env_flag("PODCAST_X", default=True) is False


def test_classify_mcp_and_review():
    assert classify_mcp_rpc("initialize") == "read"
    assert classify_mcp_rpc("tools/call", "guest_get_project") == "read"
    assert classify_mcp_rpc("tools/call", "guest_add_comment") == "mutate"
    assert classify_mcp_rpc("tools/call", "guest_pending_preview") == "mutate"
    assert classify_mcp_rpc("tools/call", "guest_audition_context") == "mutate"
    assert classify_mcp_rpc("tools/call", "guest_upload_media") == "mutate"
    assert classify_mcp_rpc("tools/call", "guest_transcript_replacement_preview") == "mutate"
    assert classify_mcp_rpc("tools/call", "guest_transcript_word_timing_context") == "mutate"
    assert classify_review_request("GET", "/api/review/t/daw/meta") == "read"
    assert classify_review_request("POST", "/api/review/t/comments") == "mutate"
    assert classify_review_request("GET", "/api/review/t/audio") == "audio"
    assert classify_review_request("GET", "/api/review/t/daw/pending-preview") == "audio"
    assert classify_review_request("GET", "/api/review/t/daw/audition-context") == "audio"
    assert classify_review_request("GET", "/api/review/t/daw/audition-context-image") == "audio"
    assert classify_review_request("GET", "/api/review/t/daw/waveform/tiles/abc") == "audio"
    assert classify_review_request("GET", "/api/review/t/DAW/Waveform/Tiles/abc") == "audio"
    assert classify_review_request("POST", "/api/review/t/daw/audio") == "mutate"
    assert classify_review_request("GET", "/api/review/t/daw/waveform/status") == "read"


def test_host_and_relay_audio_classifiers_agree_on_guest_routes(monkeypatch):
    from podcast_mcp.gui.routes import review_share

    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_BURST", "1000")
    monkeypatch.setenv("PODCAST_RELAY_IP_BURST", "1000")
    reset_relay_limiters_for_tests()
    checked = 0
    for route in review_share.router.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None) or set()
        if "GET" not in methods or not path.startswith("/api/review/{token}/"):
            continue
        concrete = re.sub(r"\{[^}]+\}", "x", path)
        host_audio = classify_review_request("GET", concrete) == "audio"
        relay_audio = (
            check_proxy_rpm(
                token=f"route-{checked}",
                client_ip=f"192.0.2.{checked + 1}",
                path_suffix=concrete.lstrip("/"),
            ).bucket
            == "relay_audio"
        )
        assert relay_audio == host_audio, concrete
        upper_with_query = f"{concrete.upper()}?next=/audio"
        assert (classify_review_request("GET", upper_with_query) == "audio") == host_audio
        relay_query = check_proxy_rpm(
            token=f"query-{checked}",
            client_ip=f"198.51.100.{checked + 1}",
            path_suffix=upper_with_query.lstrip("/"),
        )
        assert (relay_query.bucket == "relay_audio") == host_audio, upper_with_query
        checked += 1
    assert checked >= 10


def test_review_audio_path_classifier_preserves_broad_route_markers():
    assert is_review_audio_path("api/review/tok/audio?kind=stem")
    assert is_review_audio_path("api/review/tok/daw/audio")
    assert is_review_audio_path("api/review/tok/daw/pending-preview")
    assert is_review_audio_path("api/review/tok/daw/pending-preview-image")
    assert is_review_audio_path("api/review/tok/daw/audition-context")
    assert is_review_audio_path("api/review/tok/daw/audition-context-image")
    assert is_review_audio_path("api/review/tok/daw/waveform/tiles/abc?ref=track:a")
    assert is_review_audio_path("api/review/tok/daw/audio-export")
    assert not is_review_audio_path("api/review/tok/daw/waveform/status")
    assert not is_review_audio_path("api/review/tok/daw/meta")
    assert not is_review_audio_path("mcp/tok/mcp")


def test_audio_classification_strips_query_and_keeps_substring_matching(monkeypatch):
    audio_path = "/api/review/tok/audio-export"
    assert is_review_audio_path(audio_path)
    assert classify_review_request("GET", audio_path) == "audio"

    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    reset_relay_limiters_for_tests()
    audio = check_proxy_rpm(
        token="audio", client_ip="203.0.113.1", path_suffix="api/review/tok/audio-export"
    )
    assert audio.bucket == "relay_audio"

    path = "/api/review/tok/daw/meta?next=/audio"
    assert not is_review_audio_path(path)
    assert classify_review_request("GET", path) == "read"
    read = check_proxy_rpm(token="read", client_ip="203.0.113.2", path_suffix=path.lstrip("/"))
    assert read.allowed and read.bucket == "relay_ip"
    reset_relay_limiters_for_tests()


def test_relay_rpm_with_tiny_budget(monkeypatch):
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_RPM", "60")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_BURST", "1")
    monkeypatch.setenv("PODCAST_RELAY_IP_RPM", "10000")
    monkeypatch.setenv("PODCAST_RELAY_IP_BURST", "100")
    reset_relay_limiters_for_tests()
    assert check_proxy_rpm(
        token="t1", client_ip="1.1.1.1", path_suffix="api/review/t1/daw/meta"
    ).allowed
    denied = check_proxy_rpm(token="t1", client_ip="1.1.1.1", path_suffix="api/review/t1/daw/meta")
    assert not denied.allowed
    assert denied.bucket == "relay_token"
    # Audio skips RPM
    assert check_proxy_rpm(
        token="t1", client_ip="1.1.1.1", path_suffix="api/review/t1/audio"
    ).allowed
    reset_relay_limiters_for_tests()


def test_relay_ip_bucket_denies(monkeypatch):
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_RPM", "100000")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_BURST", "100")
    monkeypatch.setenv("PODCAST_RELAY_IP_RPM", "60")
    monkeypatch.setenv("PODCAST_RELAY_IP_BURST", "1")
    reset_relay_limiters_for_tests()
    assert check_proxy_rpm(
        token="t-a", client_ip="9.9.9.9", path_suffix="api/review/t-a/daw/meta"
    ).allowed
    denied = check_proxy_rpm(
        token="t-b", client_ip="9.9.9.9", path_suffix="api/review/t-b/daw/meta"
    )
    assert not denied.allowed
    assert denied.bucket == "relay_ip"
    reset_relay_limiters_for_tests()


def test_register_rate_limit(monkeypatch):
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RELAY_REGISTER_RPM", "60")
    monkeypatch.setenv("PODCAST_RELAY_REGISTER_BURST", "1")
    reset_relay_limiters_for_tests()
    assert check_register("host-tok").allowed
    assert not check_register("host-tok").allowed
    reset_relay_limiters_for_tests()


def test_host_mutate_budget(monkeypatch):
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_RPM", "60")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_BURST", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_RPM", "10000")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_BURST", "100")
    reset_host_limiters_for_tests()
    assert check_host_bucket("tok", "mutate").allowed
    assert not check_host_bucket("tok", "mutate").allowed
    assert check_host_bucket("tok", "read").allowed
    assert check_host_bucket("tok", "audio").allowed
    reset_host_limiters_for_tests()


def test_limits_disabled_via_env(monkeypatch):
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    reset_relay_limiters_for_tests()
    reset_host_limiters_for_tests()
    assert check_register("x").allowed
    assert check_proxy_rpm(token="t", client_ip=None, path_suffix="api/review/t/daw/meta").allowed
    assert check_host_bucket("t", "mutate").allowed
    reset_relay_limiters_for_tests()
    reset_host_limiters_for_tests()


def test_keyed_limiter_evicts_when_full():
    lim = KeyedLimiter(rate_per_min=60, burst=1, bucket_name="e", max_keys=2)
    assert lim.allow("a").allowed
    assert lim.allow("b").allowed
    assert lim.allow("c").allowed  # evicts one
    lim.reset()


def test_relay_concurrency_denies(monkeypatch):
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_CONCURRENT", "1")
    monkeypatch.setenv("PODCAST_RELAY_HOST_CONCURRENT", "1")
    monkeypatch.setenv("PODCAST_RELAY_AUDIO_CONCURRENT", "1")
    reset_relay_limiters_for_tests()
    lim = get_relay_limiters()
    assert lim.token_concurrent.try_enter("t").allowed
    assert not lim.token_concurrent.try_enter("t").allowed
    lim.token_concurrent.exit("t")
    assert lim.audio_concurrent.try_enter("t").allowed
    lim.audio_concurrent.exit("t")
    reset_relay_limiters_for_tests()


def test_env_float_invalid(monkeypatch):
    from podcast_mcp.util.rate_limit import env_float

    monkeypatch.setenv("PODCAST_BAD", "nope")
    assert env_float("PODCAST_BAD", 3.5) == 3.5


@pytest.mark.asyncio
async def test_relay_proxy_returns_429(monkeypatch):
    import base64

    from httpx import ASGITransport, AsyncClient

    from podcast_relay.app import create_relay_app
    from podcast_relay.state import TunnelSession

    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_RPM", "60")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_BURST", "1")
    monkeypatch.setenv("PODCAST_RELAY_IP_RPM", "100000")
    monkeypatch.setenv("PODCAST_RELAY_IP_BURST", "1000")
    monkeypatch.setenv("PODCAST_RELAY_TOKEN_CONCURRENT", "100")
    monkeypatch.setenv("PODCAST_RELAY_HOST_CONCURRENT", "100")
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    reset_relay_limiters_for_tests()

    class _Ws:
        def __init__(self) -> None:
            self._session = None

        async def send_json(self, data: dict) -> None:
            if data.get("type") != "http" or self._session is None:
                return
            from podcast_relay.routes.tunnel import _ingest_http_response

            pending = self._session.pending.get(data["id"])
            if pending is None:
                return
            await _ingest_http_response(
                pending,
                {
                    "status": 200,
                    "headers": {"content-type": "text/plain"},
                    "body_b64": base64.b64encode(b"ok").decode("ascii"),
                    "eof": True,
                },
            )

    app = create_relay_app()
    state = app.state.relay
    ws = _Ws()
    session = TunnelSession(host_id="h1", websocket=ws, host_token="secret")  # type: ignore[arg-type]
    ws._session = session

    await state.register_tunnel(session)
    from podcast_mcp.util.relay_protocol.share_claims import attach_share_claims

    await state.update_shares(
        "h1",
        attach_share_claims(
            [{"token": "rtok", "capabilities": ["play", "view", "mcp"]}],
            host_id="h1",
            secret="secret",
        ),
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as http:
        r1 = await http.get("/api/review/rtok/daw/meta")
        assert r1.status_code == 200
        r2 = await http.get("/api/review/rtok/daw/meta")
        assert r2.status_code == 429
        body = r2.json()
        assert body.pop("retry_after_sec") > 0
        assert body == {"detail": "rate limit exceeded", "bucket": "relay_token"}
        assert r2.headers["Retry-After"] == "1"
        assert r2.headers["content-type"] == "application/json"
    reset_relay_limiters_for_tests()


def test_host_mcp_mutate_429(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import load_project, save_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_RPM", "60")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_BURST", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_RPM", "10000")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_BURST", "100")

    now = [0.0]
    reset_host_limiters_for_tests(clock=lambda: now[0])

    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="rl")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view", "comment", "mcp"],
    )
    client = TestClient(create_app())
    path = f"/mcp/{share['token']}/mcp"
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "guest_add_comment",
            "arguments": {
                "body": "a",
                "author": "t",
                "timeline_start": 0.0,
            },
        },
    }
    r1 = client.post(path, json=body)
    assert r1.status_code == 200
    body["id"] = 2
    r2 = client.post(path, json=body)
    assert r2.status_code == 429
    err = r2.json()["error"]
    assert err["code"] == -32029
    assert "rate limit" in err["message"].lower()
    assert err["data"]["bucket"] == "mutate"
    assert "(mutate)" in err["message"]
    assert "host_mutate" not in r2.text
    assert "host_read" not in r2.text
    reset_host_limiters_for_tests()


def test_host_review_and_mcp_info_read_429(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import load_project, save_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_RPM", "60")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_BURST", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_RPM", "10000")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_BURST", "100")

    reset_host_limiters_for_tests(clock=lambda: 0.0)

    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="rl-read")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view", "mcp"],
    )
    token = share["token"]
    client = TestClient(create_app())

    r1 = client.get(f"/api/review/{token}/daw/meta")
    assert r1.status_code == 200
    r2 = client.get(f"/api/review/{token}/daw/meta")
    assert r2.status_code == 429
    assert r2.headers.get("Retry-After")
    assert r2.json()["detail"]["bucket"] == "read"
    assert "host_read" not in r2.text
    assert "host_mutate" not in r2.text

    reset_host_limiters_for_tests(clock=lambda: 0.0)
    info1 = client.get(f"/mcp/{token}")
    assert info1.status_code == 200
    info2 = client.get(f"/mcp/{token}")
    assert info2.status_code == 429
    reset_host_limiters_for_tests()


def test_ws_roster_request_allowed_throttles_per_key_and_honours_the_flag(
    monkeypatch,
) -> None:
    reset_host_limiters_for_tests(clock=lambda: 0.0)
    assert ws_roster_request_allowed("conn-a") is True
    assert ws_roster_request_allowed("conn-a") is False
    assert ws_roster_request_allowed("conn-b") is True

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    assert ws_roster_request_allowed("conn-a") is True
    assert ws_roster_request_allowed("conn-a") is True
    monkeypatch.delenv("PODCAST_RATE_LIMIT", raising=False)

    reset_host_limiters_for_tests()


_DENIED = RateLimitDecision(allowed=False, bucket="host_read", retry_after_sec=1.5)
_DENIED_BODY = {"detail": "rate limit exceeded", "bucket": "read", "retry_after_sec": 1.5}


def test_host_http_routes_raise_429_with_the_detail_dict_and_retry_after(monkeypatch):
    from fastapi import HTTPException

    from podcast_mcp.gui.routes import remote_mcp as mcp_route
    from podcast_mcp.gui.routes import share_common

    monkeypatch.setattr(share_common, "check_host_bucket", lambda _t, _k: _DENIED)
    monkeypatch.setattr(mcp_route, "check_host_bucket", lambda _t, _k: _DENIED)
    for call in (lambda: share_common.rate_limit_share("tok", "read"),):
        with pytest.raises(HTTPException) as caught:
            call()
        assert caught.value.status_code == 429
        assert caught.value.detail == _DENIED_BODY
        assert caught.value.headers == {"Retry-After": "2", "X-Sharecut-Error-Code": "rate_limited"}


def test_a_full_guest_audio_gate_raises_429_and_the_slot_is_released(monkeypatch):
    from fastapi import HTTPException

    from podcast_mcp.gui.routes.review_share import _audio_slot

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_AUDIO_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    release = _audio_slot("tok")
    assert release is not None
    with pytest.raises(HTTPException) as caught:
        _audio_slot("tok")
    assert caught.value.status_code == 429
    assert caught.value.detail == {
        "detail": "rate limit exceeded",
        "bucket": "audio_concurrent",
        "retry_after_sec": 1.0,
    }
    assert caught.value.headers == {"Retry-After": "1", "X-Sharecut-Error-Code": "rate_limited"}
    release()
    assert _audio_slot("tok") is not None
    reset_host_limiters_for_tests()


@pytest.mark.asyncio
async def test_the_mcp_bridge_answers_a_throttled_rpc_with_429_json_rpc_and_retry_after(
    monkeypatch,
):
    import json

    from starlette.requests import Request

    from podcast_mcp.gui.routes import remote_mcp as mcp_route

    monkeypatch.setattr(mcp_route, "_require_mcp_capability", lambda _t: None)
    monkeypatch.setattr(mcp_route, "check_host_bucket", lambda _t, _k: _DENIED)
    payload = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}).encode()

    async def receive() -> dict:
        return {"type": "http.request", "body": payload, "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/mcp/tok/mcp",
            "headers": [(b"accept", b"application/json")],
            "query_string": b"",
        },
        receive,
    )
    response = await mcp_route.mcp_bridge("tok", request)
    assert response.status_code == 429
    assert response.headers["retry-after"] == "2"
    assert response.headers["content-type"] == "application/json"
    assert json.loads(response.body) == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {
            "code": -32029,
            "message": "rate limit exceeded (read); retry after 2s",
            "data": _DENIED_BODY,
        },
    }


def test_host_heavy_transcript_and_export_listing_share_mutate_bucket(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import load_project, save_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.collaboration.guest_routes import GUEST_OWNER_ROUTES
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role

    assert GUEST_OWNER_ROUTES["export_files"].rate_kind == "mutate"
    assert GUEST_OWNER_ROUTES["transcript_replacement_preview"].rate_kind == "mutate"
    assert GUEST_OWNER_ROUTES["transcript_word_timing_context"].rate_kind == "mutate"
    assert classify_mcp_rpc("tools/call", "guest_transcript_replacement_preview") == "mutate"
    assert classify_mcp_rpc("tools/call", "guest_transcript_word_timing_context") == "mutate"

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_RPM", "60")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_MUTATE_BURST", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_RPM", "10000")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_BURST", "100")

    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="rl-parity")
    token = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("editor", with_mcp=True),
    )["token"]
    client = TestClient(create_app())

    for method, suffix, body in (
        ("GET", "/daw/export/files", None),
        ("POST", "/daw/transcript/replacement-preview", {"search": "a", "replacement": "b"}),
        (
            "POST",
            "/daw/transcript/word-timing-context",
            {
                "target": {"track_id": "host", "source_id": None, "word_index": 0},
                "expected_word": {"text": "a", "start": 0.0, "end": 1.0},
            },
        ),
    ):
        reset_host_limiters_for_tests(clock=lambda: 0.0)
        first = client.request(method, f"/api/review/{token}{suffix}", json=body)
        assert first.status_code != 429
        second = client.request(method, f"/api/review/{token}{suffix}", json=body)
        assert second.status_code == 429
        assert second.json()["detail"]["bucket"] == "mutate"

    for tool, args in (
        ("guest_transcript_replacement_preview", {"search": "a", "replacement": "b"}),
        (
            "guest_transcript_word_timing_context",
            {
                "target": {"track_id": "host", "source_id": None, "word_index": 0},
                "expected_word": {"text": "a", "start": 0.0, "end": 1.0},
            },
        ),
    ):
        reset_host_limiters_for_tests(clock=lambda: 0.0)
        rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        }
        first = client.post(f"/mcp/{token}/mcp", json=rpc)
        assert first.status_code == 200
        rpc["id"] = 2
        second = client.post(f"/mcp/{token}/mcp", json=rpc)
        assert second.status_code == 429
        assert second.json()["error"]["data"]["bucket"] == "mutate"
    reset_host_limiters_for_tests()

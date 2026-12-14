"""Guest page CSP reports: the relay logs what was violated and keeps nothing that names a guest."""

from __future__ import annotations

import json
import logging

import pytest
from httpx import ASGITransport, AsyncClient, Response

from podcast_relay.app import create_relay_app

URL = "/api/relay/csp-report"
TOKEN = "sharetoken123"


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    return create_relay_app()


async def _post(app, body: bytes, content_type: str) -> int:
    return (await _send(app, body, content_type)).status_code


async def _send(app, body: bytes, content_type: str) -> Response:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://share.example.com"
    ) as http:
        return await http.post(URL, content=body, headers={"content-type": content_type})


def _violation_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "podcast_relay.csp_reports"]


@pytest.mark.asyncio
async def test_a_reporting_api_batch_logs_each_violation_without_the_page_or_its_token(
    relay, caplog: pytest.LogCaptureFixture
) -> None:
    page = f"https://share.example.com/r/{TOKEN}/"
    batch = [
        {
            "type": "csp-violation",
            "url": page,
            "body": {
                "documentURL": page,
                "blockedURL": f"https://share.example.com/r/{TOKEN}/assets/x.js?k=v",
                "effectiveDirective": "base-uri",
                "disposition": "report",
                "sourceFile": page,
                "sample": "guest words",
            },
        },
        {
            "type": "csp-violation",
            "body": {"blockedURL": "inline", "effectiveDirective": "script-src-elem"},
        },
        {"type": "deprecation", "body": {"id": "x"}},
    ]
    caplog.set_level(logging.INFO, logger="podcast_relay.csp_reports")

    status = await _post(relay, json.dumps(batch).encode(), "application/reports+json")

    assert status == 204
    assert _violation_lines(caplog) == [
        "guest csp violation directive=base-uri blocked=https://share.example.com "
        "disposition=report",
        "guest csp violation directive=script-src-elem blocked=inline disposition=unknown",
    ]
    assert TOKEN not in caplog.text and "guest words" not in caplog.text


@pytest.mark.asyncio
async def test_a_report_uri_post_is_read_and_odd_values_are_not_echoed(
    relay, caplog: pytest.LogCaptureFixture
) -> None:
    report = {
        "csp-report": {
            "document-uri": f"https://share.example.com/r/{TOKEN}",
            "violated-directive": "connect-src 'self' wss://share.example.com",
            "blocked-uri": "chrome-extension://abc/x.js",
            "disposition": "enforce\nforged line",
        }
    }
    caplog.set_level(logging.INFO, logger="podcast_relay.csp_reports")

    status = await _post(relay, json.dumps(report).encode(), "application/csp-report")

    assert status == 204
    assert _violation_lines(caplog) == [
        "guest csp violation directive=connect-src blocked=other disposition=unknown"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "content_type", "status"),
    [
        (b"{}", "text/plain", 415),
        (b"x" * (16 * 1024 + 1), "application/csp-report", 413),
        (b"not json", "application/csp-report", 204),
    ],
)
async def test_other_posts_are_refused_or_dropped_without_a_log_line(
    relay, caplog: pytest.LogCaptureFixture, body: bytes, content_type: str, status: int
) -> None:
    caplog.set_level(logging.INFO, logger="podcast_relay.csp_reports")

    assert await _post(relay, body, content_type) == status
    assert _violation_lines(caplog) == []


@pytest.mark.asyncio
async def test_one_address_cannot_flood_the_log(
    relay, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_CSP_REPORT_BURST", "2")
    monkeypatch.setenv("PODCAST_RELAY_CSP_REPORT_RPM", "1")
    from podcast_relay.limits import reset_relay_limiters_for_tests

    reset_relay_limiters_for_tests()
    report = json.dumps({"csp-report": {"violated-directive": "img-src"}}).encode()
    caplog.set_level(logging.INFO, logger="podcast_relay.csp_reports")

    replies = [await _send(relay, report, "application/csp-report") for _ in range(3)]

    assert [r.status_code for r in replies] == [204, 204, 429]
    assert int(replies[2].headers["retry-after"]) >= 1
    assert len(_violation_lines(caplog)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "logged"),
    [
        (b"[" * 16000, []),
        (
            json.dumps(
                {"csp-report": {"violated-directive": "img-src", "blocked-uri": "http://[x"}}
            ).encode(),
            ["guest csp violation directive=img-src blocked=other disposition=unknown"],
        ),
        (
            json.dumps(
                {"csp-report": {"violated-directive": "img-src", "blocked-uri": "data"}}
            ).encode(),
            ["guest csp violation directive=img-src blocked=data disposition=unknown"],
        ),
    ],
)
async def test_malformed_reports_are_answered_without_an_error(
    relay, caplog: pytest.LogCaptureFixture, body: bytes, logged: list[str]
) -> None:
    caplog.set_level(logging.INFO, logger="podcast_relay.csp_reports")

    assert await _post(relay, body, "application/csp-report") == 204
    assert _violation_lines(caplog) == logged


@pytest.mark.asyncio
async def test_a_report_sent_without_a_declared_length_is_still_capped(relay) -> None:
    async def chunks():
        for _ in range(5):
            yield b"x" * 4096

    async with AsyncClient(
        transport=ASGITransport(app=relay), base_url="https://share.example.com"
    ) as http:
        res = await http.post(
            URL, content=chunks(), headers={"content-type": "application/csp-report"}
        )

    assert res.status_code == 413


@pytest.mark.asyncio
async def test_a_refused_post_does_not_spend_the_address_s_report_allowance(
    relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_CSP_REPORT_BURST", "1")
    monkeypatch.setenv("PODCAST_RELAY_CSP_REPORT_RPM", "1")
    from podcast_relay.limits import reset_relay_limiters_for_tests

    reset_relay_limiters_for_tests()
    report = json.dumps({"csp-report": {"violated-directive": "img-src"}}).encode()

    assert await _post(relay, b"{}", "text/plain") == 415
    assert await _post(relay, b"x" * (16 * 1024 + 1), "application/csp-report") == 413
    assert await _post(relay, report, "application/csp-report") == 204

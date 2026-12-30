"""The shared guest inbox fixtures are the engine's own output (#5268)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest
from scripts.export_guest_inbox_fixtures import build_fixtures, main

from podcast_mcp.engines.guest_inbox_capability import RefusalReason, RevocationKind
from podcast_mcp.engines.guest_inbox_receipt import ReceiptCause

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "guest_inbox"
COMMITTED = (
    "tests/fixtures/guest_inbox/broker_traces.json",
    "tests/fixtures/guest_inbox/constants.json",
    "tests/fixtures/guest_inbox/http_protocol.json",
    "tests/fixtures/guest_inbox/receipts.json",
    "tests/fixtures/guest_inbox/suite2_vector.json",
    "tests/fixtures/guest_inbox/wire_rejects.json",
)
GENERATED = tuple(path.rsplit("/", 1)[1] for path in COMMITTED)


@pytest.fixture(scope="module")
def built() -> dict[str, str]:
    return build_fixtures()


def test_the_export_writes_every_generated_fixture(built: dict[str, str]) -> None:
    assert sorted(built) == list(GENERATED)


@pytest.mark.parametrize("name", GENERATED)
def test_the_committed_fixture_is_current(built: dict[str, str], name: str) -> None:
    assert (FIXTURES / name).read_text() == built[name]


def test_check_mode_passes_on_the_committed_fixtures() -> None:
    assert main(["--check"]) == 0


def test_the_receipt_rows_cover_every_cause_copy_and_next_attempt(built: dict[str, str]) -> None:
    rows = json.loads(built["receipts.json"])["receipts"]
    nexts = {"grant", "unreachable"}
    nexts |= {f"refused:{reason}" for reason in get_args(RefusalReason)}
    nexts |= {f"revoked:{kind}" for kind in get_args(RevocationKind)}
    seen = {(row[0], row[1], row[2]) for row in rows}
    assert seen == {
        (cause, local, attempt)
        for cause in get_args(ReceiptCause)
        for local in ("present", "absent", "unknown")
        for attempt in nexts
    }


def test_the_http_rows_cover_every_route_error_and_given(built: dict[str, str]) -> None:
    fixture = json.loads(built["http_protocol.json"])
    rows, givens = fixture["rows"], fixture["givens"]
    assert len({(row["side"], row["name"]) for row in rows}) == len(rows)
    assert {(row["side"], row["op"]) for row in rows} == {
        *(("guest", op) for op in ("keys", "intent", "presign", "complete", "status", "withdraw")),
        *(("host", op) for op in ("list", "fetch", "report")),
        *(("host", op) for op in ("register", "renew", "revoke", "retire_key")),
    }
    codes = {
        body["code"]
        for row in rows
        if isinstance(body := row["response"].get("body"), dict) and body.get("kind") == "error"
    }
    assert codes == {
        "bad_request",
        "unauthorized",
        "forbidden",
        "turnstile_required",
        "turnstile_failed",
        "not_found",
        "object_gone",
        "too_large",
        "rate_limited",
        "unavailable",
        "internal",
        "conflict",
        "not_entitled",
    }
    assert {row["given"] for row in rows} - {None} <= set(givens)


def test_the_traces_cover_the_named_behaviors(built: dict[str, str]) -> None:
    traces = json.loads(built["broker_traces.json"])["traces"]
    steps = [step for trace in traces for step in trace["steps"]]
    events = {step["event"]["type"] for step in steps if step["op"] == "event"}
    assert {"presign_conflicted", "tick", "host_landed", "revoked"} <= events
    outcomes = [step["expect"] for step in steps]
    assert {"kind": "closed", "cause": "abandoned", "detail": None} in [
        o.get("state") for o in outcomes
    ]
    assert "bad_proof" in [o.get("rejected") for o in outcomes]

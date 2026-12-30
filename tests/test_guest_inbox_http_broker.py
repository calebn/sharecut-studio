"""The host's HTTP adapter and the fake server over the shared rows and faults (#5268)."""

from __future__ import annotations

import ast
import http.client
import json
import threading
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.guest_inbox_fake_broker import FakeBroker
from tests.guest_inbox_fixtures import FixedEntitlement, decision
from tests.guest_inbox_http_server import Canned, HostServer, credentials, serving
from tests.test_https_exchange import raw_server

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines import guest_inbox_capability as capability
from podcast_mcp.engines.guest_inbox_host_port import (
    AttemptRef,
    BrokerDenied,
    BrokerError,
    BrokerUnavailable,
    CapabilityConflict,
    ObjectGone,
    Page,
)
from podcast_mcp.engines.guest_inbox_suite2 import PublicKeys
from podcast_mcp.engines.guest_inbox_wire import (
    CapabilityId,
    EnvelopeId,
    KeyId,
    Sha256,
    SuiteId,
    TakeRef,
    WorkspaceRef,
    key_id,
    parse_header,
)
from podcast_mcp.services.record.inbox import http_broker
from podcast_mcp.services.record.inbox.http_broker import HttpHostBroker
from podcast_mcp.util.https_exchange import exchange

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "guest_inbox" / "http_protocol.json").read_text()
)
ORIGIN = FIXTURE["origin"]


def _fill(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("$"):
        return FIXTURE["values"][value[1:]]
    if isinstance(value, list):
        return [_fill(item) for item in value]
    if isinstance(value, dict):
        return {key: _fill(item) for key, item in value.items()}
    return value


ROWS = [_fill(row) for row in FIXTURE["rows"] if row["side"] == "host"]


def _ref(spec: Mapping[str, str]) -> AttemptRef:
    return AttemptRef(
        CapabilityId(bytes.fromhex(spec["capabilityId"])),
        EnvelopeId(bytes.fromhex(spec["envelopeId"])),
        Sha256(bytes.fromhex(spec["headerHash"])),
    )


def _event(spec: Mapping[str, str]) -> Any:
    builders = {
        "host_fetched": lambda: inbox.HostFetched(),
        "host_landed": lambda: inbox.HostLanded(bytes.fromhex(spec["savedMac"])),
        "host_needs_review": lambda: inbox.HostNeedsReview(spec["reason"]),
        "host_refused": lambda: inbox.HostRefused(spec["kind"]),
    }
    return builders[spec["type"]]()


def _capability(capability_id: str, spec: Mapping[str, Any]) -> capability.InboxCapability:
    keys = PublicKeys(bytes.fromhex(spec["inboxPk"]), bytes.fromhex(spec["recoveryPk"]))
    return capability.InboxCapability(
        CapabilityId(bytes.fromhex(capability_id)),
        WorkspaceRef("ws_golden"),
        frozenset(TakeRef(bytes.fromhex(ref)) for ref in spec["takeRefs"]),
        spec["maxSegmentsPerTake"],
        spec["maxBytes"],
        key_id(keys.inbox_pk),
        key_id(keys.recovery_pk),
        SuiteId(spec["suiteId"]),
        keys,
    )


def _revocation(spec: Mapping[str, Any]) -> capability.Revocation:
    takes = spec["takeRefs"]
    return capability.Revocation(
        spec["kind"],
        spec["atMs"] * 1_000_000,
        spec["seq"],
        None if takes is None else frozenset(TakeRef(bytes.fromhex(ref)) for ref in takes),
    )


def _register(broker: Any, capability_id: str, spec: Mapping[str, Any]) -> int:
    cap = _capability(capability_id, spec)
    token_hash = Sha256(bytes.fromhex(spec["tokenHash"]))
    return broker.register(cap, token_hash, spec["notAfterMs"] * 1_000_000)


def _state(state: Any) -> dict[str, object]:
    """A port state as the rows write it: times in milliseconds."""
    kinds = {
        "UploadingView": "uploading",
        "StagedView": "staged",
        "PickedUpView": "picked_up",
        "NeedsReviewView": "needs_review",
        "SavedView": "saved",
        "ClosedView": "closed",
    }
    out: dict[str, object] = {"kind": kinds[type(state).__name__]}
    for name, key in (("completed_ns", "completedMs"), ("expires_ns", "expiresMs")):
        if hasattr(state, name):
            out[key] = getattr(state, name) // 1_000_000
    for name in ("reason", "cause", "detail"):
        if hasattr(state, name):
            out[name] = getattr(state, name)
    return out


def _listing(page: Page) -> dict[str, object]:
    return {
        "attempts": [
            {
                "ref": {
                    "capabilityId": item.ref.capability_id.hex(),
                    "envelopeId": item.ref.envelope_id.hex(),
                    "headerHash": item.ref.header_hash.hex(),
                },
                "header": item.header.hex(),
                "state": _state(item.state),
                "objects": {
                    name: {"ctLen": part.ct_len, "ctSha256": part.ct_sha256.hex()}
                    for name, part in item.objects.items()
                },
            }
            for item in page.attempts
        ],
        "nextCursor": page.next_cursor,
    }


def _run(broker: HttpHostBroker, row: dict[str, Any]) -> object:
    given = row["input"]
    try:
        if row["op"] == "register":
            return {"notAfterMs": _register(broker, given["capabilityId"], given) // 1_000_000}
        if row["op"] == "retire_key":
            broker.retire_key(KeyId(bytes.fromhex(given["keyId"])))
            return {"ok": True}
        if row["op"] in ("renew", "revoke"):
            capability_id = CapabilityId(bytes.fromhex(given["capabilityId"]))
            if row["op"] == "renew":
                until = broker.renew(capability_id, given["notAfterMs"] * 1_000_000)
                return {"notAfterMs": until // 1_000_000}
            broker.revoke(capability_id, [_revocation(spec) for spec in given["revocations"]])
            return {"ok": True}
        if row["op"] == "list":
            return _listing(broker.list_attempts(given["cursor"]))
        if row["op"] == "fetch":
            data = broker.fetch(_ref(given["ref"]), given["name"], given["maxBytes"])
            return {"hex": data.hex()}
        answer = broker.report(_ref(given["ref"]), _event(given["event"]))
    except BrokerError as exc:
        return {"error": type(exc).__name__}
    if isinstance(answer, inbox.Rejected):
        return {"rejected": answer.reason}
    return {"state": _state(answer)}


def _body(response: Mapping[str, Any]) -> bytes:
    if "bodyHex" in response:
        return bytes.fromhex(response["bodyHex"])
    if "bodyText" in response:
        return response["bodyText"].encode()
    return json.dumps(response["body"]).encode()


SENDABLE = [row for row in ROWS if not row.get("serverOnly")]


@pytest.mark.parametrize("row", SENDABLE, ids=[row["name"] for row in SENDABLE])
def test_the_adapter_sends_and_reads_each_row(row: dict[str, Any]) -> None:
    sent: list[tuple[str, str, dict[str, str], bytes | None]] = []
    auth = row["input"].get("authorization", FIXTURE["hostAuthorization"])

    def answer(
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        *,
        timeout: float,
        limit: int,
        stall: float | None,
        framed: bool,
    ) -> tuple[int, bytes]:
        sent.append((method, url, {k.lower(): v for k, v in headers.items()}, body))
        status = row["response"]["status"]
        # As ``exchange`` reads it: an error body has its own limit.
        cap = limit if status < 300 else max(limit, 4096)
        return status, _body(row["response"])[: cap + 1]

    broker = HttpHostBroker(ORIGIN, lambda _m, _u: {"authorization": auth}, exchange=answer)
    assert _run(broker, row) == row["result"]

    ((method, url, headers, body),) = sent
    request = row["request"]
    assert (method, url) == (request["method"], ORIGIN + request["path"])
    assert headers == request["headers"]
    assert (None if body is None else json.loads(body)) == request.get("body")


def _set_up(given: str) -> FakeBroker:
    broker = FakeBroker()
    broker.now_ns = FIXTURE["clockMs"] * 1_000_000
    refs: list[AttemptRef] = []

    def steps(name: str) -> list[dict[str, Any]]:
        setup = FIXTURE["givens"][name]
        base = steps(setup["from"]) if setup["from"] else []
        return base + _fill(setup["steps"])

    golden = _fill(FIXTURE["registration"])
    capability_id = CapabilityId(bytes.fromhex(FIXTURE["capabilityId"]))
    chain = steps(given)
    if {"op": "empty"} not in chain:
        _register(broker, FIXTURE["capabilityId"], golden)
    for step in chain:
        op = step["op"]
        if op == "empty":
            continue
        if op == "no_plan":
            broker.has_plan = False
        elif op == "held_elsewhere":
            mine, broker.workspace = broker.workspace, WorkspaceRef("ws_other")
            _register(broker, FIXTURE["capabilityId"], golden)
            broker.workspace = mine
        elif op == "retire_key":
            broker.retire_key(KeyId(bytes.fromhex(step["keyId"])))
        elif op == "expire":
            held = broker.capabilities[capability_id]
            broker.capabilities[capability_id] = replace(held, not_after_ns=broker.now_ns)
        elif op == "revoke":
            assert "kind" not in step, "no host row needs a dated revocation"
            broker.revoke(capability_id, [capability.Revocation("link", broker.now_ns, 1)])
        elif op == "intent":
            refs.append(broker.start(bytes.fromhex(step["header"])))
        elif op == "store":
            broker.put(refs[0], step["name"], bytes([step["fill"]]) * step["len"])
        elif op == "complete":
            broker.apply(refs[0], inbox.Completed())
        elif op == "event":
            broker.apply(refs[0], _event(step["event"]))
        elif op == "withdraw":
            broker.apply(refs[0], inbox.GuestWithdrew())
        else:
            assert op == "pass", f"no host row needs {op}"
    return broker


GIVEN = [row for row in ROWS if row["given"] is not None]


@pytest.mark.parametrize("row", GIVEN, ids=[row["name"] for row in GIVEN])
def test_the_fake_server_answers_each_row_with_a_setup(row: dict[str, Any]) -> None:
    request = row["request"]
    with serving(_set_up(row["given"])) as server:
        body = json.dumps(request["body"]).encode() if "body" in request else None
        status, raw = exchange(
            request["method"],
            server.origin + request["path"],
            request["headers"],
            body,
            timeout=5,
            limit=1 << 20,
        )
    response = row["response"]
    assert status == response["status"]
    if "bodyHex" in response:
        assert raw.hex() == response["bodyHex"]
    else:
        assert json.loads(raw) == response["body"]


EFFECTS = [row for row in ROWS if "effect" in row]


def test_every_accepted_revocation_row_says_what_it_does() -> None:
    silent = [
        row["name"]
        for row in ROWS
        if row["op"] in ("revoke", "retire_key")
        and row["given"] is not None
        and row["response"]["status"] == 200
        and "effect" not in row
    ]
    assert silent == []


@pytest.mark.parametrize("row", EFFECTS, ids=[row["name"] for row in EFFECTS])
def test_a_row_has_its_effect(row: dict[str, Any]) -> None:
    broker = _set_up(row["given"])
    request = row["request"]
    with serving(broker) as server:
        status, _ = exchange(
            request["method"],
            server.origin + request["path"],
            request["headers"],
            json.dumps(request["body"]).encode(),
            timeout=5,
            limit=1 << 20,
        )
        listed = server.client().list_attempts()
    assert status == row["response"]["status"]
    assert listed.next_cursor is None
    assert [_state(item.state) for item in listed.attempts] == row["effect"]["states"]
    header = parse_header(bytes.fromhex(FIXTURE["values"]["header"]))
    answer = inbox.request_intent(
        FixedEntitlement(decision()),
        _golden()[0],
        broker.capabilities[CAP_ID],
        header,
        broker.now_ns,
    )
    fresh = (
        {"kind": "refused", "reason": answer.reason, "revocation": answer.kind}
        if isinstance(answer, capability.Refused)
        else {"kind": "grant"}
    )
    assert fresh == row["effect"]["next"]


REF = _ref(next(row for row in ROWS if row["op"] == "report")["input"]["ref"])


@pytest.fixture
def server() -> Iterator[HostServer]:
    with serving(FakeBroker()) as running:
        yield running


def _calls(broker: HttpHostBroker) -> list[Any]:
    return [
        broker.list_attempts,
        lambda: broker.fetch(REF, "m.bin", 100),
        lambda: broker.report(REF, inbox.HostFetched()),
    ]


def _json_reply(status: int, body: object, **kwargs: Any) -> Canned:
    return Canned(status, json.dumps(body).encode(), **kwargs)


FAULTS = {
    "401": (_json_reply(401, {"kind": "error", "code": "unauthorized"}), BrokerDenied),
    "403": (_json_reply(403, {"kind": "error", "code": "forbidden"}), BrokerDenied),
    "404 not_found": (
        _json_reply(404, {"kind": "error", "code": "not_found"}),
        BrokerUnavailable,
    ),
    "412": (_json_reply(412, {}), BrokerUnavailable),
    "429 with seconds": (
        _json_reply(429, {}, headers={"Retry-After": "5"}),
        BrokerUnavailable,
    ),
    "503 with a date": (
        _json_reply(503, {}, headers={"Retry-After": "Fri, 25 Dec 2026 00:00:00 GMT"}),
        BrokerUnavailable,
    ),
    "500": (_json_reply(500, {"kind": "error", "code": "internal"}), BrokerUnavailable),
    "HTML": (Canned(200, b"<html>"), BrokerUnavailable),
    "bytes that are not UTF-8": (Canned(200, b"\xff\xfe\xff"), BrokerUnavailable),
    "a truncated reply": (Canned(200, b'{"attempts"', truncate=50), BrokerUnavailable),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_a_fault_raises_the_port_error_and_never_an_event(server: HostServer, fault: str) -> None:
    canned, error = FAULTS[fault]
    server.canned = canned
    listing, fetch, report = _calls(HttpHostBroker(server.origin, credentials))
    # A 200 to a fetch is the object, whatever its bytes: its digest is checked by pickup.
    whole = canned.status == 200 and not canned.truncate
    for call in (listing, report) if whole else (listing, fetch, report):
        with pytest.raises(BrokerError) as raised:
            call()
        assert type(raised.value) is error
        assert raised.value.__cause__ is None
        assert server.origin not in str(raised.value)


@pytest.mark.parametrize(
    ("status", "call"),
    [(200, 0), (200, 2), (409, 2), (500, 1)],
    ids=["list", "report", "409", "500"],
)
def test_json_nested_too_deep_is_a_broker_error(server: HostServer, status: int, call: int) -> None:
    server.canned = Canned(status, b"[" * 200_000)
    broker = HttpHostBroker(server.origin, credentials)
    calls = _calls(broker)
    calls[1] = lambda: broker.fetch(REF, "m.bin", 1 << 20)
    with pytest.raises(BrokerUnavailable):
        calls[call]()


def test_a_short_object_is_unavailable_and_not_a_wrong_digest(server: HostServer) -> None:
    server.canned = Canned(200, b"half", truncate=4)
    with pytest.raises(BrokerUnavailable):
        HttpHostBroker(server.origin, credentials).fetch(REF, "m.bin", 100)


_CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"


@pytest.mark.parametrize(
    "reply",
    [
        b"HTTP/1.0 200 OK\r\n\r\n" + b"x" * 50,
        _CHUNKED + b"64\r\n" + b"x" * 50,
    ],
    ids=["no length", "cut chunks"],
)
def test_an_object_that_may_be_cut_is_unavailable(reply: bytes) -> None:
    with raw_server([reply], close=True) as port:
        broker = HttpHostBroker(f"http://127.0.0.1:{port}", credentials)
        with pytest.raises(BrokerUnavailable):
            broker.fetch(REF, "m.bin", 100)


def test_a_chunked_object_is_whole() -> None:
    reply = _CHUNKED + b"64\r\n" + b"x" * 100 + b"\r\n0\r\n\r\n"
    with raw_server([reply], close=True) as port:
        broker = HttpHostBroker(f"http://127.0.0.1:{port}", credentials)
        assert broker.fetch(REF, "m.bin", 100) == b"x" * 100


def test_an_object_is_read_one_byte_past_its_bound(server: HostServer) -> None:
    server.canned = Canned(200, b"x" * 100)
    assert HttpHostBroker(server.origin, credentials).fetch(REF, "m.bin", 60) == b"x" * 61


def test_a_small_deleted_object_is_gone() -> None:
    broker = _set_up("closed")
    ref = next(iter(broker.attempts))
    with serving(broker) as server, pytest.raises(ObjectGone):
        HttpHostBroker(server.origin, credentials).fetch(ref, "p00000.bin", 18)


def test_a_reply_over_the_cap_is_unavailable(
    server: HostServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_broker, "_MAX_JSON_BYTES", 8)
    server.canned = Canned(200, b'{"attempts":[],"nextCursor":null}')
    broker = HttpHostBroker(server.origin, credentials)
    for call in (broker.list_attempts, lambda: broker.report(REF, inbox.HostFetched())):
        with pytest.raises(BrokerUnavailable, match="too large"):
            call()


@pytest.mark.parametrize(
    "canned",
    [Canned(200, b"{}", hold=-1), Canned(200, b"x" * 40, hold=3)],
    ids=["no headers", "a body that stops"],
)
def test_a_slow_broker_meets_the_timeout(
    server: HostServer, monkeypatch: pytest.MonkeyPatch, canned: Canned
) -> None:
    monkeypatch.setattr(http_broker, "_CONTROL_TIMEOUT_SEC", 0.2)
    server.canned = canned
    with pytest.raises(BrokerUnavailable):
        HttpHostBroker(server.origin, credentials).list_attempts()


def test_a_redirect_target_receives_nothing(server: HostServer) -> None:
    with serving(FakeBroker()) as other:
        server.canned = Canned(302, headers={"Location": f"{other.origin}/inbox/v1/host/attempts"})
        with pytest.raises(BrokerUnavailable):
            HttpHostBroker(server.origin, credentials).list_attempts()
        assert other.seen == []
    assert len(server.seen) == 1


def test_the_credential_is_asked_once_per_request_and_never_sees_the_query(
    server: HostServer,
) -> None:
    asked: list[tuple[str, str]] = []
    lock = threading.Lock()

    def provider(method: str, url: str) -> Mapping[str, str]:
        with lock:
            asked.append((method, url))
        return credentials(method, url)

    broker = HttpHostBroker(server.origin, provider)
    with ThreadPoolExecutor(4) as pool:
        pages = list(pool.map(lambda n: broker.list_attempts(f"{n}"), range(8)))
    assert [page.attempts for page in pages] == [()] * 8
    assert asked == [("GET", f"{server.origin}/inbox/v1/host/attempts")] * 8
    sent = sorted(path for _, path, _ in server.seen)
    assert sent == [f"/inbox/v1/host/attempts?cursor={n}" for n in range(8)]


def _raises(error: Exception) -> Any:
    def provider(method: str, url: str) -> Mapping[str, str]:
        raise error

    return provider


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RuntimeError("token=hunter2"), BrokerDenied),
        (BrokerUnavailable("later"), BrokerUnavailable),
    ],
)
def test_a_credential_that_raises_sends_nothing(
    server: HostServer, error: Exception, expected: type[BrokerError]
) -> None:
    broker = HttpHostBroker(server.origin, _raises(error))
    with pytest.raises(expected) as raised:
        broker.list_attempts()
    assert server.seen == []
    assert "hunter2" not in str(raised.value)
    assert raised.value.__cause__ is None


@pytest.mark.parametrize("fails", [OSError, ValueError, http.client.BadStatusLine])
def test_no_secret_reaches_an_error_or_the_repr(fails: type[Exception]) -> None:
    def leak(*args: Any, **kwargs: Any) -> tuple[int, bytes]:
        raise fails("Bearer hunter2 https://broker.test/secret")

    def provider(method: str, url: str) -> Mapping[str, str]:
        return {"Authorization": "Bearer hunter2"}

    broker = HttpHostBroker(ORIGIN, provider, exchange=leak)
    assert repr(broker) == f"HttpHostBroker(origin='{ORIGIN}')"
    for call in _calls(broker):
        with pytest.raises(BrokerUnavailable) as raised:
            call()
        assert "hunter2" not in str(raised.value) and "secret" not in str(raised.value)
        assert raised.value.__suppress_context__


def test_an_error_code_the_protocol_does_not_name_is_not_repeated(server: HostServer) -> None:
    server.canned = _json_reply(401, {"kind": "error", "code": "Bearer hunter2"})
    with pytest.raises(BrokerDenied) as raised:
        HttpHostBroker(server.origin, credentials).list_attempts()
    assert str(raised.value) == "inbox list: HTTP 401"


def test_a_cursor_or_name_that_is_not_one_is_never_put_in_a_url() -> None:
    def never(*args: Any, **kwargs: Any) -> tuple[int, bytes]:
        raise AssertionError("sent")

    broker = HttpHostBroker(ORIGIN, credentials, exchange=never)
    for cursor in ("", "a b", "a&b=1", "a/b", "a" * 513):
        with pytest.raises(BrokerUnavailable):
            broker.list_attempts(cursor)
    for name in ("h.bin", "../m.bin", "p1.bin", "m.bin?x"):
        with pytest.raises(BrokerUnavailable):
            broker.fetch(REF, name, 10)


@pytest.mark.parametrize("case", FIXTURE["origins"], ids=lambda case: case["origin"])
def test_the_origin_is_bare_and_https_or_this_computer(case: dict[str, Any]) -> None:
    if case["ok"]:
        HttpHostBroker(case["origin"], credentials)
    else:
        with pytest.raises(ValueError):
            HttpHostBroker(case["origin"], credentials)


@pytest.mark.parametrize(
    "origin",
    [
        "https://broker.test:0",
        "https://broker.test:08443",
        "https://broker.test:65536",
        "https://br\u00f6ker.test",
    ],
)
def test_the_origin_is_never_normalized(origin: str) -> None:
    with pytest.raises(ValueError):
        HttpHostBroker(origin, credentials)


def test_the_server_limits_and_checks_an_event_body() -> None:
    broker = _set_up("staged")
    ref = next(iter(broker.attempts))
    path = f"attempts/{ref.capability_id.hex()}/{ref.envelope_id.hex()}/{ref.header_hash.hex()}"
    with serving(broker) as server:
        for body, expected in (
            (b'{"type":"host_fetched","more":1}', 400),
            (b'{"type":"nope"}', 400),
            (b'{"type":"host_fetched"}' + b" " * 4096, 413),
        ):
            status, _ = exchange(
                "POST",
                f"{server.origin}/inbox/v1/host/{path}/events",
                credentials("POST", ""),
                body,
                timeout=5,
                limit=1000,
            )
            assert status == expected
    assert broker.reports == []


CAP_ID = CapabilityId(bytes.fromhex(FIXTURE["capabilityId"]))


def _golden() -> tuple[capability.InboxCapability, Sha256]:
    spec = _fill(FIXTURE["registration"])
    return (
        _capability(FIXTURE["capabilityId"], spec),
        Sha256(bytes.fromhex(spec["tokenHash"])),
    )


@pytest.mark.parametrize("kind", ["guest_withdrew", "key_retired", "made_up"])
def test_a_revocation_the_host_may_not_state_sends_nothing(kind: Any) -> None:
    def never(*args: Any, **kwargs: Any) -> tuple[int, bytes]:
        raise AssertionError("sent")

    broker = HttpHostBroker(ORIGIN, credentials, exchange=never)
    facts = [capability.Revocation("link", 0, 1), capability.Revocation(kind, 0, 2)]
    with pytest.raises(ValueError, match="revocation"):
        broker.revoke(CAP_ID, facts)


def test_times_round_down_and_takes_go_out_sorted() -> None:
    sent: list[dict[str, Any]] = []

    def answer(method: str, url: str, headers: Any, body: bytes, **kwargs: Any) -> Any:
        sent.append(json.loads(body))
        return 200, b'{"kind":"ok","notAfterMs":7}'

    broker = HttpHostBroker(ORIGIN, credentials, exchange=answer)
    cap, token_hash = _golden()
    assert broker.register(cap, token_hash, 9_999_999) == 7_000_000
    takes = frozenset(TakeRef(bytes([n]) * 16) for n in (9, 1, 5))
    broker.revoke(CAP_ID, [capability.Revocation("tombstone", 2_999_999, 3, takes)])
    assert sent[0]["notAfterMs"] == 9
    assert sent[0]["takeRefs"] == sorted(sent[0]["takeRefs"])
    assert sent[1]["revocations"] == [
        {"kind": "tombstone", "atMs": 2, "seq": 3, "takeRefs": ["01" * 16, "05" * 16, "09" * 16]}
    ]


def test_retiring_a_key_closes_its_uploads_and_bars_it() -> None:
    broker = _set_up("staged")
    ref = next(iter(broker.attempts))
    cap, token_hash = _golden()
    with serving(broker) as server:
        server.client().retire_key(cap.inbox_key_id)
        with pytest.raises(CapabilityConflict):
            server.client().register(cap, token_hash, broker.now_ns)
    assert broker.state(ref) == inbox.Closed("key_retired")


def test_a_refused_batch_records_nothing() -> None:
    broker = _set_up("staged")
    before = broker.capabilities[CAP_ID]
    facts = [
        capability.Revocation("consent", broker.now_ns, 1),
        capability.Revocation("link", broker.now_ns, 2, frozenset({TakeRef(b"\x00" * 16)})),
    ]
    with serving(broker) as server, pytest.raises(BrokerUnavailable):
        server.client().revoke(CAP_ID, facts)
    assert broker.capabilities[CAP_ID] == before


def test_the_recovery_key_named_before_any_link_bars_nothing() -> None:
    broker = FakeBroker()
    broker.now_ns = FIXTURE["clockMs"] * 1_000_000
    cap, token_hash = _golden()
    with serving(broker) as server:
        server.client().retire_key(cap.recovery_key_id)
        server.client().register(cap, token_hash, broker.now_ns)
    assert broker.capabilities[CAP_ID].revocations == ()


def test_registering_again_keeps_what_the_link_holds() -> None:
    broker = _set_up("revoked")
    before = broker.capabilities[CAP_ID]
    cap, token_hash = _golden()
    broker.register(cap, token_hash, broker.now_ns)
    assert broker.capabilities[CAP_ID] == before


def test_the_server_limits_and_checks_a_capability_body() -> None:
    broker = _set_up("registered")
    with serving(broker) as server:
        for path, body, expected in (
            ("retire-key", b'{"keyId":"' + b"0" * 16 + b'","more":1}', 400),
            ("retire-key", b"[]", 400),
            (f"{CAP_ID.hex()}/renew", b'{"notAfterMs":true}', 400),
            (f"{CAP_ID.hex()}/renew", b'{"notAfterMs":1}' + b" " * 65_536, 413),
        ):
            status, _ = exchange(
                "POST",
                f"{server.origin}/inbox/v1/host/capabilities/{path}",
                credentials("POST", ""),
                body,
                timeout=5,
                limit=1000,
            )
            assert status == expected


def test_nothing_in_the_product_constructs_the_adapter_or_the_pickup_service() -> None:
    src = Path(http_broker.__file__).parents[3]
    built = [
        (path.name, node.func.id if isinstance(node.func, ast.Name) else node.func.attr)
        for path in src.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", None))
        in ("HttpHostBroker", "InboxPickup")
    ]
    assert built == []

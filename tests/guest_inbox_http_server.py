"""``FakeBroker`` behind the host routes of the wire protocol, on a loopback port.

A broker hook that raises a ``BrokerError`` answers as that fault (503, 403 or 404), so an
``after`` hook loses the reply once the call has taken effect. Anything else a hook raises, such
as a test's stand-in for a crash, is raised again in the thread that made the call.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import urllib.parse
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, get_args

from tests.guest_inbox_fake_broker import FakeBroker, UnknownCapability

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines.guest_inbox_capability import InboxCapability, Revocation
from podcast_mcp.engines.guest_inbox_host_port import (
    AttemptRef,
    BrokerDenied,
    BrokerError,
    CapabilityConflict,
    ClosedView,
    InboxStateView,
    NeedsReviewView,
    NotEntitled,
    ObjectGone,
    PickedUpView,
    SavedView,
    StagedView,
    UploadingView,
)
from podcast_mcp.engines.guest_inbox_suite2 import PublicKeys
from podcast_mcp.engines.guest_inbox_wire import (
    XWING_PK_LEN,
    CapabilityId,
    EnvelopeId,
    KeyId,
    Sha256,
    SuiteId,
    TakeRef,
    WorkspaceRef,
    key_id,
)
from podcast_mcp.services.record.inbox.http_broker import HttpHostBroker
from podcast_mcp.util.https_exchange import exchange

AUTHORIZATION = "Bearer golden-host-credential"
_MAX_EVENT_BYTES = 4 * 1024
_MAX_CAPABILITY_BYTES = 64 * 1024
_MAX_INT = 2**53 - 1
_EVENT_FIELDS = {
    "host_fetched": set(),
    "host_landed": {"savedMac"},
    "host_needs_review": {"reason"},
    "host_refused": {"kind"},
}
_REASONS = get_args(inbox.NeedsReviewReason)
_KINDS = get_args(inbox.RefusalKind)


def _is_mac(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


_CAPABILITY = re.compile(
    r"/inbox/v1/host/capabilities/(?:(retire-key)|([0-9a-f]{32})/(register|renew|revoke))"
)


def _fields(value: object, *names: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError("bad fields")
    return value


def _hex(value: object, length: int) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(f"[0-9a-f]{{{2 * length}}}", value):
        raise ValueError("bad hex")
    return bytes.fromhex(value)


def _int(value: object) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_INT:
        raise ValueError("bad number")
    return value


def _takes(value: object) -> frozenset[TakeRef]:
    if not isinstance(value, list):
        raise ValueError("takeRefs must be a list")
    takes = frozenset(TakeRef(_hex(item, 16)) for item in value)
    if len(takes) != len(value):
        raise ValueError("a take is named twice")
    return takes


def _registration(capability_id: str, body: object) -> tuple[InboxCapability, Sha256, int]:
    raw = _fields(
        body,
        "tokenHash",
        "suiteId",
        "inboxPk",
        "recoveryPk",
        "takeRefs",
        "maxSegmentsPerTake",
        "maxBytes",
        "notAfterMs",
    )
    keys = PublicKeys(_hex(raw["inboxPk"], XWING_PK_LEN), _hex(raw["recoveryPk"], XWING_PK_LEN))
    cap = InboxCapability(
        CapabilityId(bytes.fromhex(capability_id)),
        # The broker takes the workspace from the credential.
        WorkspaceRef("unused"),
        _takes(raw["takeRefs"]),
        _int(raw["maxSegmentsPerTake"]),
        _int(raw["maxBytes"]),
        key_id(keys.inbox_pk),
        key_id(keys.recovery_pk),
        SuiteId(_int(raw["suiteId"])),
        keys,
    )
    return cap, Sha256(_hex(raw["tokenHash"], 32)), _int(raw["notAfterMs"]) * 1_000_000


def _fact(value: object) -> Revocation:
    raw = _fields(value, "kind", "atMs", "seq", "takeRefs")
    takes = None if raw["takeRefs"] is None else _takes(raw["takeRefs"])
    return Revocation(raw["kind"], _int(raw["atMs"]) * 1_000_000, _int(raw["seq"]), takes)


_ATTEMPT = re.compile(
    r"/inbox/v1/host/attempts/([0-9a-f]{32})/([0-9a-f]{32})/([0-9a-f]{64})"
    r"/(?:(events)|objects/(m\.bin|p[0-9]{5}\.bin))"
)


def credentials(method: str, url: str) -> Mapping[str, str]:
    return {"Authorization": AUTHORIZATION}


@dataclass(frozen=True)
class Canned:
    """A reply in place of the broker's: a status, a redirect, garbage, late or cut short."""

    status: int = 200
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)
    hold: int | None = None
    """Send this many of the body's bytes, then nothing until the server stops. ``-1`` holds
    the whole reply back."""
    truncate: int = 0
    """Bytes of the declared length that are never sent."""


def _ms(time_ns: int) -> int:
    assert time_ns % 1_000_000 == 0, "the protocol's times are whole milliseconds"
    return time_ns // 1_000_000


def _state_json(state: InboxStateView) -> dict[str, object]:
    if isinstance(state, UploadingView):
        return {"kind": "uploading"}
    if isinstance(state, SavedView):
        return {"kind": "saved"}
    if isinstance(state, ClosedView):
        return {"kind": "closed", "cause": state.cause, "detail": state.detail}
    kinds: dict[type, str] = {
        StagedView: "staged",
        PickedUpView: "picked_up",
        NeedsReviewView: "needs_review",
    }
    out: dict[str, object] = {
        "kind": kinds[type(state)],
        "completedMs": _ms(state.completed_ns),
        "expiresMs": _ms(state.expires_ns),
    }
    if isinstance(state, NeedsReviewView):
        out["reason"] = state.reason
    return out


def _event(body: dict[str, Any]) -> Any:
    kind = body.get("type")
    if kind not in _EVENT_FIELDS or set(body) != {"type", *_EVENT_FIELDS[kind]}:
        raise ValueError("bad event")
    if "savedMac" in body and not _is_mac(body["savedMac"]):
        raise ValueError("bad savedMac")
    if body.get("reason", _REASONS[0]) not in _REASONS or body.get("kind", _KINDS[0]) not in _KINDS:
        raise ValueError("bad enum")
    if kind == "host_fetched":
        return inbox.HostFetched()
    if kind == "host_landed":
        return inbox.HostLanded(bytes.fromhex(body["savedMac"]))
    if kind == "host_needs_review":
        return inbox.HostNeedsReview(body["reason"])
    return inbox.HostRefused(body["kind"])


def _reply(status: int, body: object) -> Canned:
    headers = {"Content-Type": "application/json"}
    return Canned(status, json.dumps(body).encode(), headers)


def _error(status: int, code: str) -> Canned:
    return _reply(status, {"kind": "error", "code": code})


class _Handler(BaseHTTPRequestHandler):
    server: HostServer

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()

    def _serve(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.seen.append((self.command, self.path, dict(self.headers)))
        reply = self.server.canned or self.server.answer(
            self.command, self.path, self.headers.get("Authorization"), body
        )
        if reply.hold == -1:
            self.server.release.wait()
        # An OSError here is a client that gave up.
        with contextlib.suppress(OSError):
            self._write(reply)

    def _write(self, reply: Canned) -> None:
        self.send_response(reply.status)
        for name, value in reply.headers.items():
            self.send_header(name, value)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(reply.body) + reply.truncate))
        self.end_headers()
        if reply.hold is None or reply.hold < 0:
            self.wfile.write(reply.body)
            return
        self.wfile.write(reply.body[: reply.hold])
        self.wfile.flush()
        self.server.release.wait()

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class HostServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, broker: FakeBroker) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.broker = broker
        self.canned: Canned | None = None
        self.release = threading.Event()
        self.seen: list[tuple[str, str, dict[str, str]]] = []
        self.raised: BaseException | None = None

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def client(self) -> HttpHostBroker:
        """An adapter for this server that raises in its own thread what a hook raised."""

        def carried(*args: Any, **kwargs: Any) -> tuple[int, bytes]:
            try:
                return exchange(*args, **kwargs)
            finally:
                raised, self.raised = self.raised, None
                if raised is not None:
                    raise raised

        return HttpHostBroker(self.origin, credentials, exchange=carried)

    def answer(self, method: str, target: str, authorization: str | None, body: bytes) -> Canned:
        if authorization != AUTHORIZATION:
            return _error(401, "unauthorized")
        try:
            return self._route(method, urllib.parse.urlsplit(target), body)
        except ObjectGone:
            return _error(404, "object_gone")
        except UnknownCapability:
            return _error(404, "not_found")
        except CapabilityConflict:
            return _error(409, "conflict")
        except NotEntitled:
            return _error(403, "not_entitled")
        except BrokerDenied:
            return _error(403, "forbidden")
        except BrokerError:
            return _error(503, "unavailable")
        except ValueError:
            return _error(400, "bad_request")
        except BaseException as exc:
            self.raised = exc
            return _error(503, "unavailable")

    def _route(self, method: str, url: urllib.parse.SplitResult, body: bytes) -> Canned:
        if method == "GET" and url.path == "/inbox/v1/host/attempts":
            return self._list(urllib.parse.parse_qs(url.query).get("cursor", [None])[0])
        owned = _CAPABILITY.fullmatch(url.path) if method == "POST" else None
        if owned is not None:
            if len(body) > _MAX_CAPABILITY_BYTES:
                return _error(413, "too_large")
            retire, capability_id, op = owned.groups()
            return self._capability("retire-key" if retire else op, capability_id, json.loads(body))
        route = _ATTEMPT.fullmatch(url.path)
        if route is None:
            return _error(404, "not_found")
        capability, envelope, header, events, name = route.groups()
        ref = AttemptRef(
            CapabilityId(bytes.fromhex(capability)),
            EnvelopeId(bytes.fromhex(envelope)),
            Sha256(bytes.fromhex(header)),
        )
        event = None
        if method == "POST" and events:
            if len(body) > _MAX_EVENT_BYTES:
                return _error(413, "too_large")
            event = _event(json.loads(body))
        if ref not in self.broker.attempts:
            return _error(404, "not_found")
        if method == "GET" and name:
            data = self.broker.fetch(ref, name, 1 << 30)
            return Canned(200, data, {"Content-Type": "application/octet-stream"})
        if event is None:
            return _error(404, "not_found")
        answer = self.broker.report(ref, event)
        if isinstance(answer, inbox.Rejected):
            return _reply(409, {"kind": "rejected", "reason": answer.reason})
        return _reply(200, {"state": _state_json(answer)})

    def _capability(self, op: str, capability_id: str | None, body: object) -> Canned:
        if op == "retire-key":
            self.broker.retire_key(KeyId(_hex(_fields(body, "keyId")["keyId"], 8)))
            return _reply(200, {"kind": "ok"})
        assert capability_id is not None
        ref = CapabilityId(bytes.fromhex(capability_id))
        if op == "register":
            stored = self.broker.register(*_registration(capability_id, body))
        elif op == "renew":
            until = _int(_fields(body, "notAfterMs")["notAfterMs"]) * 1_000_000
            stored = self.broker.renew(ref, until)
        else:
            facts = _fields(body, "revocations")["revocations"]
            if not isinstance(facts, list):
                raise ValueError("revocations must be a list")
            self.broker.revoke(ref, [_fact(item) for item in facts])
            return _reply(200, {"kind": "ok"})
        return _reply(200, {"kind": "ok", "notAfterMs": _ms(stored)})

    def _list(self, cursor: str | None) -> Canned:
        page = self.broker.list_attempts(cursor)
        attempts = [
            {
                "capabilityId": item.ref.capability_id.hex(),
                "envelopeId": item.ref.envelope_id.hex(),
                "headerHash": item.ref.header_hash.hex(),
                "header": item.header.hex(),
                "state": _state_json(item.state),
                "objects": {
                    name: {"ctLen": part.ct_len, "ctSha256": part.ct_sha256.hex()}
                    for name, part in item.objects.items()
                },
            }
            for item in page.attempts
        ]
        return _reply(200, {"attempts": attempts, "nextCursor": page.next_cursor})


@contextmanager
def serving(broker: FakeBroker) -> Iterator[HostServer]:
    with HostServer(broker) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.release.set()
            server.shutdown()

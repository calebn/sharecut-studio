"""The fake broker answers the recorded broker traces as the engine does (#5268)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests import guest_inbox_fixtures as fx
from tests.guest_inbox_fake_broker import FakeBroker
from tests.guest_inbox_traces import _event, _state_json

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines.guest_inbox_host_port import ObjectGone, SavedView
from podcast_mcp.engines.guest_inbox_wire import encode_header, part_object_name

TRACES = json.loads(
    (Path(__file__).parent / "fixtures" / "guest_inbox" / "broker_traces.json").read_text()
)["traces"]


@pytest.mark.parametrize("trace", TRACES, ids=[t["name"] for t in TRACES])
def test_the_fake_follows_the_recorded_traces(trace: dict) -> None:
    broker = FakeBroker()
    refs = {}
    for step in trace["steps"]:
        broker.now_ns = step.get("at_ms", 0) * 1_000_000
        if step["op"] == "intent" and "reservation" in step["expect"]:
            if step["header"] not in refs:
                refs[step["header"]] = broker.start(bytes.fromhex(trace["headers"][step["header"]]))
        elif step["op"] == "event":
            ref = refs[step["header"]]
            answer = broker.apply(ref, _event(step["event"]))
            if "rejected" in step["expect"]:
                assert answer == inbox.Rejected(step["expect"]["rejected"])
            assert _state_json(broker.attempts[ref].state) == step["expect"]["state"]


def test_a_saved_attempt_drops_its_objects_and_leaves_the_listing() -> None:
    broker = FakeBroker(page_size=1)
    header = fx.plain_header()
    other = fx.plain_header(wraps=b"\x09")
    refs = [
        broker.stage(h, b"m" * 300, [b"x" * 2_880_016, b"y" * 2_880_016, b"z" * 17])
        for h in (header, other)
    ]
    first = broker.list_attempts()
    assert [a.ref for a in first.attempts] == [refs[0]] and first.next_cursor == "1"

    assert broker.report(refs[0], inbox.HostLanded(fx.saved_mac(header))) == SavedView()
    assert broker.report(refs[0], inbox.HostLanded(fx.saved_mac(header))) == SavedView()

    assert [a.ref for a in broker.list_attempts().attempts] == [refs[1]]
    with pytest.raises(ObjectGone):
        broker.fetch(refs[0], part_object_name(0), 10)


def test_a_landing_between_pages_skips_no_attempt() -> None:
    broker = FakeBroker(page_size=1)
    headers = [fx.plain_header(wraps=bytes([n])) for n in (7, 8, 9)]
    refs = [broker.start(encode_header(header)) for header in headers]
    first = broker.list_attempts()

    broker.report(refs[0], inbox.HostLanded(fx.saved_mac(headers[0])))
    second = broker.list_attempts(first.next_cursor)
    third = broker.list_attempts(second.next_cursor)

    assert [a.ref for page in (first, second, third) for a in page.attempts] == refs
    assert third.next_cursor is None

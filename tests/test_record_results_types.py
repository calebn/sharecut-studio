import ast
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import TypeAdapter

from podcast_mcp.services.record import signal as signal_module
from podcast_mcp.services.record import signal_results as results
from podcast_mcp.services.record.commands import RecordCommand, validate_record_payload
from podcast_mcp.services.record.participants import RecordParticipantStore
from podcast_mcp.services.record.signal import (
    SignalCandidate,
    SignalDescription,
    SignalPayload,
    fanout_record_signal,
    validate_signal_payload,
)
from podcast_mcp.services.record.signal_results import (
    RecordSignalCandidateWire,
    RecordSignalDescriptionWire,
    RecordSignalEcho,
    RecordSignalWire,
)


class _Hub:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []

    def publish(self, key: str, event: dict[str, Any]) -> None:
        self.published.append((key, event))


def test_module_has_no_future_import():
    tree = ast.parse(Path(results.__file__).read_text(encoding="utf-8"))
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert "__future__" not in {n.module for n in imports}


def test_typed_dicts_come_from_typing_extensions():
    source = Path(results.__file__).read_text(encoding="utf-8")
    assert "from typing_extensions import TypedDict" in source


def test_signal_wire_mirrors_the_pydantic_models():
    assert set(RecordSignalWire.__annotations__) == set(SignalPayload.model_fields)
    assert RecordSignalWire.__required_keys__ == frozenset({"to"})
    assert set(RecordSignalDescriptionWire.__annotations__) == set(SignalDescription.model_fields)
    assert RecordSignalDescriptionWire.__optional_keys__ == frozenset()
    assert set(RecordSignalCandidateWire.__annotations__) == set(SignalCandidate.model_fields)
    assert RecordSignalCandidateWire.__required_keys__ == frozenset({"candidate"})
    assert get_args(RecordSignalDescriptionWire.__annotations__["type"]) == get_args(
        SignalDescription.model_fields["type"].annotation
    )


def test_echo_is_closed():
    assert list(RecordSignalEcho.__annotations__) == [
        "plane",
        "type",
        "command_type",
        "participant_id",
    ]
    assert RecordSignalEcho.__optional_keys__ == frozenset()


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"to": "p_b", "connected_wall_ms": 12, "description": {"type": "offer", "sdp": "v=0"}},
            {"to": "p_b", "connected_wall_ms": 12, "description": {"type": "offer", "sdp": "v=0"}},
        ),
        (
            {"to": "p_b", "description": {"type": "answer", "sdp": "v=0"}},
            {"to": "p_b", "description": {"type": "answer", "sdp": "v=0"}},
        ),
        (
            {
                "to": "p_b",
                "candidate": {
                    "candidate": "c",
                    "sdpMid": "0",
                    "sdpMLineIndex": 1,
                    "usernameFragment": "u",
                },
            },
            {
                "to": "p_b",
                "candidate": {
                    "candidate": "c",
                    "sdpMid": "0",
                    "sdpMLineIndex": 1,
                    "usernameFragment": "u",
                },
            },
        ),
        ({"to": "p_b", "candidate": {}}, {"to": "p_b", "candidate": {"candidate": ""}}),
    ],
)
def test_validated_signal_payload_wire_is_unchanged(payload, expected):
    cleaned = validate_signal_payload(payload)
    assert type(cleaned) is dict
    assert cleaned == expected
    assert TypeAdapter(RecordSignalWire).validate_python(cleaned, strict=True) == cleaned
    assert list(cleaned) == list(expected)
    for key, value in expected.items():
        assert type(cleaned[key]) is type(value)
        if isinstance(value, dict):
            assert list(cleaned[key]) == list(value)
            assert [type(v) for v in cleaned[key].values()] == [type(v) for v in value.values()]
    assert set(cleaned) <= set(RecordSignalWire.__annotations__)
    assert RecordSignalWire.__required_keys__ <= set(cleaned)


def test_fanout_echo_and_peer_event_are_unchanged(monkeypatch):
    hub = _Hub()
    monkeypatch.setattr(signal_module, "get_hub", lambda: hub)
    echo = fanout_record_signal(
        "record:x",
        from_id="p_a",
        payload={"to": "p_b", "candidate": {"candidate": "c", "sdpMLineIndex": 0}},
        role="host",
    )
    assert type(echo) is dict
    assert list(echo.items()) == [
        ("plane", "record"),
        ("type", "Echo"),
        ("command_type", "Signal"),
        ("participant_id", "p_a"),
    ]
    [(key, event)] = hub.published
    assert key == "record:x"
    assert list(event.items()) == [
        ("plane", "record"),
        ("type", "Signal"),
        ("from", "p_a"),
        ("to", "p_b"),
        ("candidate", {"candidate": "c", "sdpMLineIndex": 0}),
    ]


def test_validated_record_payload_is_stable():
    first = validate_record_payload("Join", {"display_name": "Ava"})
    second = validate_record_payload("Join", {"display_name": "Ava"})
    assert first == second
    assert validate_record_payload("Stop", {}) == {}


def test_parse_keeps_a_mutable_plain_dict_payload():
    cmd = RecordCommand.parse(
        command_type="Join",
        payload={"display_name": "  Ava  "},
        client_id="c",
        role="guest",
        participant_id="p_a",
        client_seq=1,
    )
    assert type(cmd.payload) is dict
    assert cmd.payload == validate_record_payload("Join", {"display_name": "Ava"})


def test_track_choices_map_participant_to_track(tmp_path):
    store = RecordParticipantStore(tmp_path / "sync.db")
    pid, _ = store.mint(session_id="s", share_id="share-a")
    store.set_track_choice("s", pid, "t1")
    choices = store.track_choices("s")
    assert choices == {pid: "t1"}
    store.close()

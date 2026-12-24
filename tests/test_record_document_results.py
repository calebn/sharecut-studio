"""Tests for #1811 typed results in services/record/ and services/document/."""

from __future__ import annotations

import typing
from collections.abc import Mapping
from typing import Any

from pydantic import TypeAdapter
from tests.test_service_result_types import _counts

from podcast_mcp.edits.cut_speech import (
    APPLY_ANYWAY,
    CutSpeechConfirmation,
    CutSpeechConfirmationResult,
    UnconfirmedCutSpeech,
)
from podcast_mcp.models import (
    CutSpeech,
    CutSpeechTrack,
    CutSpeechWord,
    load_project,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document.service_base import (
    CutMutatingService,
    mutate_unless_cut_speech_held,
)
from podcast_mcp.services.record import (
    RecordSnapshotComment,
    RecordSnapshotWire,
)
from podcast_mcp.services.record.service import (
    RecordSessionService,
    apply_record_ws_message,
    filter_record_event_for_guest,
    reset_record_runtime_for_tests,
    route_record_ws_message,
)
from podcast_mcp.services.record.signal import fanout_record_signal
from podcast_mcp.services.record.signal_results import RecordSignalEcho
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID


def test_zero_bare_dict_returns_in_record_and_document_services() -> None:
    counts = _counts()
    record_remaining = {k: v for k, v in counts.items() if k.startswith("record/")}
    document_remaining = {k: v for k, v in counts.items() if k.startswith("document/")}
    assert record_remaining == {}
    assert document_remaining == {}


def test_record_service_runtime_return_hints() -> None:
    assert typing.get_type_hints(RecordSessionService.signal)["return"] is RecordSignalEcho
    assert typing.get_origin(
        typing.get_type_hints(RecordSessionService.track_choices)["return"]
    ) is (Mapping)
    assert typing.get_type_hints(RecordSessionService.snapshot)["return"] is RecordSnapshotWire
    assert typing.get_type_hints(RecordSessionService.submit)["return"] is RecordSnapshotWire
    assert (
        typing.get_type_hints(RecordSessionService._submit_locked)["return"] is RecordSnapshotWire
    )
    assert (
        typing.get_origin(typing.get_type_hints(RecordSessionService._empty)["return"]) is Mapping
    )

    filter_ret = typing.get_type_hints(filter_record_event_for_guest)["return"]
    assert typing.get_origin(typing.get_args(filter_ret)[0]) is Mapping

    route_ret = typing.get_type_hints(route_record_ws_message)["return"]
    apply_ret = typing.get_type_hints(apply_record_ws_message)["return"]
    assert typing.get_origin(typing.get_args(route_ret)[0]) is Mapping
    assert typing.get_origin(typing.get_args(apply_ret)[0]) is Mapping


def test_record_service_signal_wire_parity(minimal_project) -> None:
    reset_record_runtime_for_tests()
    ws = ProjectWorkspace.open(minimal_project)
    room = ShareService(ws).create_record_room()
    session_id = room["session_id"]
    svc = RecordSessionService(ws.project, session_id=session_id)
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-c",
        connection_id="host-conn",
    )
    guest_echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Guest",
        client_id="guest-c",
        connection_id="guest-conn",
    )
    guest_id = str(guest_echo["participant_id"])

    echo = svc.signal(
        participant_id=HOST_PARTICIPANT_ID,
        connection_id="host-conn",
        payload={"to": guest_id, "description": {"type": "offer", "sdp": "v=0"}},
        role="host",
        capabilities=["join", "monitor"],
        fanout=fanout_record_signal,
    )
    assert type(echo) is dict
    assert list(echo.items()) == [
        ("plane", "record"),
        ("type", "Echo"),
        ("command_type", "Signal"),
        ("participant_id", HOST_PARTICIPANT_ID),
    ]
    assert TypeAdapter(RecordSignalEcho).validate_python(echo, strict=True) == echo

    snap = svc.snapshot()
    assert type(snap) is dict
    assert set(snap.keys()) == set(RecordSnapshotWire.__required_keys__)
    assert RecordSnapshotComment.__required_keys__ == frozenset(
        {
            "id",
            "take_index",
            "recording_ms",
            "pressed_wall_ms",
            "created_ns",
            "author",
            "body",
            "landed",
            "visibility",
        }
    )
    assert TypeAdapter(RecordSnapshotWire).validate_python(snap, strict=True) == snap


def _sample_confirmation() -> CutSpeechConfirmation:
    speech = CutSpeech(
        spans=[RangeInterval(start=1.0, end=2.0)],
        tracks=[
            CutSpeechTrack(
                track_id="t_guest",
                speaker="Guest",
                words=[CutSpeechWord(text="hello", timeline_start=1.1, timeline_end=1.4)],
            )
        ],
    )
    return CutSpeechConfirmation(message="Would cut Guest's speech", speech=speech)


def test_cut_speech_confirmation_result_keys_and_wire_parity() -> None:
    assert list(CutSpeechConfirmationResult.__annotations__) == [
        "operation",
        "unchanged",
        "needs_confirmation",
        "apply_anyway",
    ]
    assert CutSpeechConfirmationResult.__optional_keys__ == frozenset()
    assert CutSpeechConfirmationResult.__required_keys__ == frozenset(
        {"operation", "unchanged", "needs_confirmation", "apply_anyway"}
    )
    assert typing.get_type_hints(CutSpeechConfirmation.result)["return"] is (
        CutSpeechConfirmationResult
    )

    confirmation = _sample_confirmation()
    out = confirmation.result("ripple_delete")
    assert type(out) is dict
    assert list(out.keys()) == ["operation", "unchanged", "needs_confirmation", "apply_anyway"]
    assert out == {
        "operation": "ripple_delete",
        "unchanged": True,
        "needs_confirmation": confirmation.model_dump(mode="json"),
        "apply_anyway": APPLY_ANYWAY,
    }
    assert TypeAdapter(CutSpeechConfirmationResult).validate_python(out, strict=True) == out


def test_document_service_base_runtime_hints_and_held_cut_wire_parity(minimal_project) -> None:
    apply_ret = typing.get_type_hints(CutMutatingService._apply_cut)["return"]
    assert typing.get_origin(apply_ret) is Mapping

    for fn in (CutMutatingService._mutate_timeline_cut, mutate_unless_cut_speech_held):
        ret = typing.get_type_hints(fn)["return"]
        assert CutSpeechConfirmationResult in typing.get_args(ret)

    ws = ProjectWorkspace.open(minimal_project)
    before = load_project(minimal_project).model_dump()
    confirmation = _sample_confirmation()

    def held_mutate(project: Any) -> str:
        project.meta.name = "Mutated Before Hold"
        raise UnconfirmedCutSpeech(confirmation)

    out = mutate_unless_cut_speech_held(
        ws,
        "test cut",
        "ripple_delete",
        held_mutate,
        {"timeline_start": 1.0, "timeline_end": 2.0},
    )
    assert out == confirmation.result("ripple_delete")
    assert TypeAdapter(CutSpeechConfirmationResult).validate_python(out, strict=True) == out
    assert load_project(minimal_project).model_dump() == before

    with write_grant(WriteGrantKind.DISPATCHER):
        applied = mutate_unless_cut_speech_held(
            ws,
            "ok edit",
            "noop_edit",
            lambda _project: "applied",
            {},
        )
    assert applied == "applied"

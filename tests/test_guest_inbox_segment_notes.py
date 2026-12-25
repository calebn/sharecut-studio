"""A segment pickup has seen is owed until it lands, whatever becomes of its envelope (#5268)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from tests.guest_inbox_rig import Rig, make_rig
from tests.test_guest_inbox_held_rows import (
    full_disk,
    guest_row,
    refuse_landing,
    report_segments,
    shown,
)

from podcast_mcp.engines.guest_inbox import GuestWithdrew
from podcast_mcp.engines.guest_inbox_host_port import AttemptRef
from podcast_mcp.engines.guest_inbox_pickup import Refuse
from podcast_mcp.engines.guest_inbox_wire import part_object_name
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox.outcomes import Deferred, Refused
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_errors import LandBusyError
from podcast_mcp.services.record.state import ParticipantState, TakeState, owed_segments
from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.services.record.upload_marks import InboxSegment
from test_record_landing import _cmd

DAY_NS = 86_400 * 10**9

Fault = Callable[[Rig, AttemptRef, pytest.MonkeyPatch], None]


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def raising(error: type[Exception]) -> Callable[..., None]:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise error("no")

    return fail


def disk_full(rig: Rig, _ref: AttemptRef, patch: pytest.MonkeyPatch) -> None:
    full_disk(rig, patch)


def refetch(rig: Rig, ref: AttemptRef, _patch: pytest.MonkeyPatch) -> None:
    name = part_object_name(0)
    data = rig.broker.attempts[ref].objects[name]
    rig.broker.attempts[ref].objects[name] = bytes([data[0] ^ 1]) + data[1:]


def upload_refused(_rig: Rig, _ref: AttemptRef, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(pickup_module, "store_verified_file", raising(RecordUploadError))


def land_busy(_rig: Rig, _ref: AttemptRef, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(pickup_module, "room_land_lock", raising(LandBusyError))


def take_open(rig: Rig, _ref: AttemptRef, _patch: pytest.MonkeyPatch) -> None:
    rig.room.submit(_cmd("Start"), now_wall_ms=10_000)


def land_failed(_rig: Rig, _ref: AttemptRef, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(RecordLandingService, "land", refuse_landing)


FAULTS: dict[str, tuple[Fault, str]] = {
    "disk_full": (disk_full, "disk_full"),
    "refetch": (refetch, "refetch"),
    "upload_refused": (upload_refused, "upload_refused"),
    "land_busy": (land_busy, "queued"),
    "take_open": (take_open, "take_open"),
    "land_failed": (land_failed, "land_failed"),
}


def later_segment(rig: Rig, patch: pytest.MonkeyPatch, fault: Fault = disk_full) -> AttemptRef:
    """Segment 0 lands; segment 1 meets *fault*."""
    rig.stage()
    rig.pickup()
    ref = rig.stage(segment_index=1, join_offset_ms=1_000)
    fault(rig, ref, patch)
    rig.pickup()
    return ref


def notes(rig: Rig) -> dict[int, InboxSegment]:
    store = rig.uploader()._store
    return {note.segment_index: note for note in store.inbox_segments(rig.session_id)}


@pytest.mark.parametrize("name", FAULTS)
def test_a_later_segment_that_is_not_in_keeps_the_take_missing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    fault, reason = FAULTS[name]

    later_segment(rig, monkeypatch, fault)

    person, reasons = shown(rig)
    assert person["recovery_status"] == "incomplete"
    assert person["missing_takes"][0] == 0
    assert reason in reasons


def test_the_take_is_still_missing_after_its_envelope_expires(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    later_segment(rig, monkeypatch)
    rig.broker.now_ns += 40 * DAY_NS

    rig.pickup()

    person, reasons = shown(rig)
    assert reasons == [] and rig.uploader()._store.held_envelopes() == set()
    assert person["recovery_status"] == "incomplete"
    assert person["missing_takes"] == [0]


def test_a_withdrawal_takes_the_note_with_it(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = later_segment(rig, monkeypatch)
    assert 1 in notes(rig)
    rig.broker.apply(ref, GuestWithdrew())

    rig.pickup()

    assert 1 not in notes(rig)
    assert guest_row(rig)["recovery_status"] == "received"


def test_an_envelope_that_was_never_theirs_leaves_no_note(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    monkeypatch.setattr(pickup_module, "pickup_verdict", lambda *_a: Refuse("bad_origin"))

    assert rig.pickup() == [Refused("bad_origin")]

    assert notes(rig) == {}


def test_a_later_pass_never_unsets_a_digest(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    later_segment(rig, monkeypatch)
    digest = notes(rig)[1].file_sha256
    assert digest is not None
    take_open(rig, None, monkeypatch)

    assert Deferred("take_open") in rig.pickup()

    assert notes(rig)[1].file_sha256 == digest


def test_a_discarded_take_drops_its_notes(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    later_segment(rig, monkeypatch)

    rig.uploader()._store.tombstone_take(rig.session_id, 0)

    assert notes(rig) == {}


def test_a_take_reported_empty_with_a_note_is_missing_not_unrecorded(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    report_segments(rig, 0)
    rig.stage()
    full_disk(rig, monkeypatch)

    rig.pickup()

    person = guest_row(rig)
    assert person["recovery_status"] == "incomplete"
    assert person["not_recorded_takes"] == []


@pytest.mark.parametrize(("role", "want"), [("guest", 2), ("host", 0)])
def test_owed_segments_without_a_report(role: str, want: int) -> None:
    take = TakeState.model_construct(take_index=0, segment_reports={}, pauses=[])
    person = ParticipantState.model_construct(participant_id="p", role=role, consented_wall_ms=0)

    assert owed_segments(take, person, 1) == want

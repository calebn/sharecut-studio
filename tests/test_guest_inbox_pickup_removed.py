"""A removed guest's takes through pickup: whole if finished in time, held if too long (#6521)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.guest_inbox_rig import PCM, Rig, inbox_transport, make_rig
from tests.test_guest_inbox_pickup_races import (
    before_the_store,
    die_before_the_land,
    during_download,
    landed_audio,
)

from podcast_mcp.engines.guest_inbox import Closed, PickedUp, Saved, Staged
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX
from podcast_mcp.models import load_project, record_artifacts_dir
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.inbox import facts
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox.outcomes import (
    Deferred,
    Refused,
    SavedToProject,
    Waiting,
)
from podcast_mcp.services.record.inbox.view import read_view
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.service import apply_record_ws_message
from podcast_mcp.services.record.state import REMOVED_SEND_MS
from podcast_mcp.util.wav import pcm_wav_header
from test_record_landing import _cmd

__all__ = ["inbox_transport"]
pytestmark = pytest.mark.usefixtures("inbox_transport")

WHOLE = pcm_wav_header(len(PCM)) + PCM
"""``PCM`` is 1000 ms of audio."""
LATE_REMOVAL = 2_000
"""The take's cut is 2000 ms, so ``PCM`` fits."""
EARLY_REMOVAL = 500
"""The take's cut is 500 ms, so ``PCM`` runs past it."""


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    # Each test says every time itself: the room's clock and the computer's are one here.
    monkeypatch.setattr(room_clock, "ahead_ms", lambda _hub_key: 0)
    return make_rig(minimal_project, sample_wav, monkeypatch, stop=False)


def remove(rig: Rig, at_ms: int) -> None:
    """Removed ``at_ms`` into the running take, which then stops."""
    rig.room.submit(
        _cmd("RemoveParticipant", payload={"participant_id": rig.guest}), now_wall_ms=at_ms
    )
    rig.room.submit(_cmd("Stop"), now_wall_ms=at_ms + 500)


def finished_at(rig: Rig, wall_ms: int) -> None:
    """The broker's clock: when the next upload is complete."""
    rig.broker.now_ns = wall_ms * 1_000_000


def waiting_reasons(rig: Rig) -> list[str]:
    record = record_artifacts_dir(load_project(rig.project_file).workspace_dir)
    view = read_view(record, rig.broker.now_ns)
    return [] if view is None else [item.reason for item in view.items]


def test_what_was_finished_before_the_removal_lands_whole(rig: Rig) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    ref = rig.stage()
    remove(rig, EARLY_REMOVAL)

    assert rig.pickup() == [SavedToProject()]

    assert landed_audio(rig) == [WHOLE]
    assert isinstance(rig.broker.state(ref), Saved)


def test_what_is_finished_in_time_and_fits_lands(rig: Rig) -> None:
    remove(rig, LATE_REMOVAL)
    finished_at(rig, LATE_REMOVAL + REMOVED_SEND_MS - 1)
    rig.stage()

    assert rig.pickup() == [SavedToProject()]
    assert landed_audio(rig) == [WHOLE]


def test_what_is_finished_too_late_is_refused(rig: Rig) -> None:
    remove(rig, LATE_REMOVAL)
    finished_at(rig, LATE_REMOVAL + REMOVED_SEND_MS)
    ref = rig.stage()

    assert rig.pickup() == [Refused("participant_removed")]
    assert isinstance(rig.broker.state(ref), Closed)


def test_a_file_past_the_removal_is_held_and_nothing_is_fetched(rig: Rig) -> None:
    remove(rig, EARLY_REMOVAL)
    finished_at(rig, EARLY_REMOVAL + 1)
    ref = rig.stage()
    reported: list[object] = []
    rig.broker.before = lambda call, _ref, detail: (
        reported.append(detail) if call == "report" else None
    )

    for _pass in range(2):
        assert rig.pickup() == [Deferred("past_removal")]

    assert [name for _ref, name in rig.broker.fetched] == ["m.bin", "m.bin"]
    assert reported == []
    assert isinstance(rig.broker.state(ref), Staged)
    assert rig.segments() == [] and rig.clips() == []
    assert waiting_reasons(rig) == ["past_removal"]


def test_a_direct_segment_that_arrives_meanwhile_counts_toward_the_total(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One second fits the 1.5 s cut and its 2 s total; with 1.5 s more beside it, it does not.
    remove(rig, 1_500)
    finished_at(rig, 1_501)
    ref = rig.stage(join_offset_ms=0)
    before_the_store(monkeypatch, lambda: rig.direct_upload(PCM + PCM[:48_000], segment_index=1))

    assert rig.pickup() == [Deferred("past_removal")]

    assert [row["segment_index"] for row in rig.segments()] == [1]
    assert not rig.uploader().acked_wav(rig.session_id, 0, rig.guest, 0).exists()
    assert rig.staged_files() == []
    assert isinstance(rig.broker.state(ref), PickedUp)


def test_a_direct_segment_that_arrives_during_the_download_stops_the_fetched_report(
    rig: Rig,
) -> None:
    remove(rig, 1_500)
    finished_at(rig, 1_501)
    ref = rig.stage(join_offset_ms=0)
    during_download(rig, lambda: rig.direct_upload(PCM + PCM[:48_000], segment_index=1))
    reported: list[object] = []
    rig.broker.before = lambda call, _ref, detail: (
        reported.append(detail) if call == "report" else None
    )

    assert rig.pickup() == [Deferred("past_removal")]

    assert reported == []
    assert isinstance(rig.broker.state(ref), Staged)
    assert rig.staged_files() == []


def test_files_are_counted_in_the_order_they_were_completed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two seconds from before the removal, then a third one the 2.5 s total has no room for.
    for segment, offset in ((0, 0), (1, 1_000)):
        finished_at(rig, LATE_REMOVAL - 2 + segment)
        rig.stage(segment_index=segment, join_offset_ms=offset)
    remove(rig, LATE_REMOVAL)
    finished_at(rig, LATE_REMOVAL + 1)
    last = rig.stage(segment_index=2, join_offset_ms=500)
    pages = pickup_module._pages
    monkeypatch.setattr(pickup_module, "_pages", lambda broker: reversed(list(pages(broker))))

    assert rig.pickup() == [SavedToProject(), SavedToProject(), Deferred("past_removal")]

    assert sorted(row["segment_index"] for row in rig.segments()) == [0, 1]
    assert isinstance(rig.broker.state(last), Staged)


def test_a_file_stored_before_the_removal_lands_after_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.room.submit(_cmd("Stop"), now_wall_ms=3_000)
    finished_at(rig, 3_500)
    rig.stage()
    die_before_the_land(rig, monkeypatch)
    rig.room.submit(
        _cmd("RemoveParticipant", payload={"participant_id": rig.guest}), now_wall_ms=4_000
    )

    assert rig.pickup() == [SavedToProject()]
    assert landed_audio(rig) == [WHOLE]


@pytest.mark.parametrize("then", ["end_room", "new_room"])
def test_ending_the_room_changes_nothing(rig: Rig, then: str) -> None:
    remove(rig, LATE_REMOVAL)
    finished_at(rig, LATE_REMOVAL + 1)
    rig.stage()
    share = ShareService(rig.workspace())
    share.revoke_room(rig.session_id)
    if then == "new_room":
        share.create_record_room()

    assert rig.pickup() == [SavedToProject()]
    assert landed_audio(rig) == [WHOLE]


def test_a_removed_guests_room_tone_waits_for_a_take_of_theirs(rig: Rig) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    bed = rig.stage(take_index=ROOM_TONE_TAKE_INDEX)
    remove(rig, EARLY_REMOVAL)

    assert rig.pickup() == [Waiting("room_tone_first_take")]
    assert not rig.uploader().room_tone_status(session_id=rig.session_id)[0]["land_failed"]

    rig.stage()
    assert rig.pickup() == [SavedToProject(), SavedToProject()]
    assert isinstance(rig.broker.state(bed), Saved)


def landed_by_the_direct_route(rig: Rig) -> None:
    """The episode holds the envelope's exact file, and no Saved proof has been made."""
    rig.direct_upload()
    RecordLandingService(rig.workspace(), session_id=rig.session_id).land_session()
    assert len(rig.clips()) == 1


def decline(rig: Rig) -> None:
    apply_record_ws_message(
        rig.room,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": False},
            "client_seq": 3,
        },
        client_id="rec-guest",
        role="guest",
        participant_id=rig.guest,
        seq=3,
        capabilities=["join", "monitor"],
        connection_id="c1",
    )


@pytest.mark.parametrize("removed", [False, True])
def test_a_decline_still_withholds_the_proof_after_a_removal(rig: Rig, removed: bool) -> None:
    decline(rig)
    if removed:
        remove(rig, LATE_REMOVAL)
    else:
        rig.room.submit(_cmd("Stop"), now_wall_ms=LATE_REMOVAL)
    landed_by_the_direct_route(rig)
    finished_at(rig, EARLY_REMOVAL)
    rig.stage()

    assert rig.pickup() == [Refused("consent_withdrawn")]


def forget_the_removal_time(patch: pytest.MonkeyPatch) -> None:
    """As a build that stored no ``removed_wall_ms`` left the session."""
    read = facts.session_state

    def timeless(*args):
        snap = read(*args)
        people = [p.model_copy(update={"removed_wall_ms": None}) for p in snap.participants]
        return snap.model_copy(update={"participants": people})

    patch.setattr(facts, "session_state", timeless)


@pytest.mark.parametrize("when", ["mid_take", "after_stop", "no_time"])
def test_a_landed_file_of_a_removed_person_is_proved(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    if when == "after_stop":
        rig.room.submit(_cmd("Stop"), now_wall_ms=LATE_REMOVAL)
        rig.room.submit(
            _cmd("RemoveParticipant", payload={"participant_id": rig.guest}),
            now_wall_ms=LATE_REMOVAL + 500,
        )
    else:
        remove(rig, LATE_REMOVAL)
    if when == "no_time":
        forget_the_removal_time(monkeypatch)
    landed_by_the_direct_route(rig)
    finished_at(rig, LATE_REMOVAL + 1_000)
    rig.stage()

    assert rig.pickup() == [SavedToProject()]

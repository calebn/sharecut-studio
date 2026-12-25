"""A held inbox file reads as audio that is not on the timeline yet, never as sending (#5268)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.guest_inbox_rig import PCM, Rig, make_rig
from tests.test_guest_inbox_pickup_holds import Died, die, hold

from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, record_artifacts_dir, save_project
from podcast_mcp.services.record.acked_landing import land_acked
from podcast_mcp.services.record.inbox import download
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox.outcomes import Deferred, InReview
from podcast_mcp.services.record.inbox.view import read_view
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_errors import RecordLandingError
from podcast_mcp.services.record.service import apply_record_ws_message
from podcast_mcp.services.record.sessions import list_record_sessions
from podcast_mcp.services.record.sessions_inbox import with_inbox
from podcast_mcp.services.record.upload import RecordUploadService, sha256_hex


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def guest_row(rig: Rig) -> dict:
    (session,) = list_record_sessions(load_project(rig.project_file))
    return next(p for p in session["participants"] if p["participant_id"] == rig.guest)


def shown(rig: Rig) -> tuple[dict, list[str]]:
    """The guest as the route answers, with the reasons of their waiting items."""
    project = load_project(rig.project_file)
    view = read_view(record_artifacts_dir(project.workspace_dir), rig.broker.now_ns)
    body = with_inbox(list_record_sessions(project), view)
    (session,) = body["sessions"]
    person = next(p for p in session["participants"] if p["participant_id"] == rig.guest)
    return person, [i["reason"] for i in person["inbox"]]


def assert_take_not_in_yet(rig: Rig, reason: str) -> None:
    person, reasons = shown(rig)
    assert person["recovery_status"] == "incomplete"
    assert person["missing_takes"] == [0]
    assert reasons == [reason]


def pickup_crash_then_trim(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pickup lands the take and dies before marking it, then the host trims the clip."""
    rig.stage()
    with monkeypatch.context() as patch:
        patch.setattr(RecordUploadService, "mark_landed", die)
        with pytest.raises(Died):
            rig.pickup()
    project = load_project(rig.project_file)
    (clip,) = rig.clips()
    next(c for c in project.clips if c.id == clip.id).source_start += 0.01
    save_project(project)
    assert rig.uploader()._store.held_envelopes()


def test_a_held_file_over_a_trimmed_clip_is_never_received(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    pickup_crash_then_trim(rig, monkeypatch)
    before = guest_row(rig)
    assert before["recovery_status"] == "incomplete"
    assert before["missing_takes"] == before["held_takes"] == [0]

    assert rig.pickup() == [InReview("land_failed")]

    assert_take_not_in_yet(rig, "land_failed")
    assert guest_row(rig)["held_takes"] == [0]


def full_disk(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = shutil.disk_usage(rig.project_file.parent)
    monkeypatch.setattr(download.shutil, "disk_usage", lambda _p: usage._replace(free=len(PCM)))


def test_a_later_segment_that_does_not_fit_is_never_received(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    rig.pickup()
    rig.stage(segment_index=1, join_offset_ms=1_000)
    full_disk(rig, monkeypatch)

    assert Deferred("disk_full") in rig.pickup()

    assert_take_not_in_yet(rig, "disk_full")


def refuse_landing(*_args: object, **_kwargs: object) -> None:
    raise RecordLandingError("no room on the timeline")


def test_a_later_segment_that_does_not_land_is_never_received(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    rig.pickup()
    rig.stage(segment_index=1, join_offset_ms=1_000)
    monkeypatch.setattr(RecordLandingService, "land", refuse_landing)

    assert InReview("land_failed") in rig.pickup()

    assert_take_not_in_yet(rig, "land_failed")


def stray_part(rig: Rig) -> None:
    """A part file a direct send left beside a held file."""
    path = rig.uploader()._part_path(rig.session_id, 0, rig.guest, 0, 0, kind="keeper")
    assert record_artifacts_dir(load_project(rig.project_file).workspace_dir) in path.parents
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


@pytest.mark.parametrize("failed", [False, True], ids=["held", "held_and_failed"])
def test_a_held_file_is_incomplete_never_sending_or_failed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    hold(rig, monkeypatch)
    stray_part(rig)
    if failed:
        assert rig.uploader().mark_land_failed(
            session_id=rig.session_id,
            take_index=0,
            participant_id=rig.guest,
            segment_index=0,
            reason="partial_already_placed",
        )

    person = guest_row(rig)

    assert person["recovery_status"] == "incomplete"
    assert person["held_takes"] == [0]
    assert person["missing_takes"] == [0]
    assert person["land_failed_takes"] == []
    assert person["conflict_reason"] is None


def test_the_upload_status_body_does_not_say_held(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold(rig, monkeypatch)
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")

    response = client.get(
        "/api/record/upload",
        params={"path": str(rig.project_file), "session_id": rig.session_id},
    )

    assert response.status_code == 200, response.text
    (segment,) = response.json()["segments"]
    assert "held" not in segment
    assert segment["file_ack"] is False


def test_a_direct_send_of_a_held_file_reads_received(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold(rig, monkeypatch)

    rig.direct_upload()
    rig.pickup()

    person = guest_row(rig)
    assert person["recovery_status"] == "received"
    assert person["held_takes"] == []


def test_a_direct_send_of_a_held_file_shows_review_on_a_placement_conflict(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    pickup_crash_then_trim(rig, monkeypatch)

    rig.direct_upload()
    land_acked(
        rig.workspace(),
        rig.uploader(),
        (rig.session_id, 0, rig.guest, 0),
        sha256_hex(rig.seal(PCM).wav),
        "keeper",
    )

    assert rig.uploader()._store.held_envelopes() == set()
    person = guest_row(rig)
    assert person["recovery_status"] == "needs_attention"
    assert person["conflict_reason"] == "partial_already_placed"
    assert person["held_takes"] == []


def report_segments(rig: Rig, segments: int) -> None:
    apply_record_ws_message(
        rig.room,
        {
            "type": "Record",
            "command_type": "SegmentReport",
            "payload": {"take_index": 0, "segments": segments},
            "client_seq": 900,
        },
        client_id="rec-guest",
        role="guest",
        participant_id=rig.guest,
        seq=900,
        capabilities=["join"],
    )


@pytest.mark.parametrize("report", [None, 1], ids=["no_report", "stale_report"])
def test_a_held_later_segment_is_never_received(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, report: int | None
) -> None:
    rig.stage()
    rig.pickup()
    if report is not None:
        report_segments(rig, report)
    rig.stage(segment_index=1, join_offset_ms=1_000)
    with monkeypatch.context() as patch:
        patch.setattr(pickup_module.InboxPickup, "_land", die)
        with pytest.raises(Died):
            rig.pickup()

    person = guest_row(rig)
    assert person["recovery_status"] == "incomplete"
    assert person["missing_takes"] == person["held_takes"] == [0]
    assert person["landed_takes"] == []

    rig.direct_upload(segment_index=1)
    rig.pickup()

    person = guest_row(rig)
    assert person["recovery_status"] == "received"
    assert person["held_takes"] == []


def test_room_tone_stored_but_not_landed_says_held(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage(take_index=ROOM_TONE_TAKE_INDEX)
    with monkeypatch.context() as patch:
        patch.setattr(pickup_module.InboxPickup, "_land", die)
        with pytest.raises(Died):
            rig.pickup()
    assert rig.uploader()._store.held_envelopes()

    assert guest_row(rig)["room_tone"]["state"] == "held"

    rig.pickup()

    assert guest_row(rig)["room_tone"]["state"] == "saved"

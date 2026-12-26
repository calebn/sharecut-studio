"""The host refuses a removed guest's remaining audio, after End room too (#6521)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from filelock import FileLock
from tests.guest_inbox_rig import PCM, Rig, inbox_transport, make_rig
from tests.test_guest_inbox_pickup_races import before_the_land, during_download
from tests.test_guest_inbox_pickup_removed import (
    EARLY_REMOVAL,
    LATE_REMOVAL,
    WHOLE,
    finished_at,
    remove,
)
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.engines.guest_inbox import Closed, Saved
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.record import record_refuse_removed_audio_tool
from podcast_mcp.models import load_project, record_artifacts_dir
from podcast_mcp.project.store import WriteGrantKind, save_project, write_grant
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import landing_lock, removed_refusal
from podcast_mcp.services.record.inbox.outcomes import Refused, SavedToProject, Waiting
from podcast_mcp.services.record.inbox.view import read_view
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_errors import LandBusyError
from podcast_mcp.services.record.removed_refusal import refuse_removed_audio
from podcast_mcp.services.record.sessions import list_record_sessions
from podcast_mcp.services.record.sessions_inbox import with_inbox
from podcast_mcp.services.record.state import REMOVED_SEND_MS
from podcast_mcp.services.record.upload import sha256_hex
from podcast_mcp.services.record.upload_verified import refused_people
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.project_state import record_land_lock_path
from test_record_landing import _cmd, _consent_room

__all__ = ["inbox_transport"]
pytestmark = pytest.mark.usefixtures("inbox_transport")

ROOM_TONE = {"take_index": ROOM_TONE_TAKE_INDEX}
REFUSED = Refused("participant_removed")


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch, stop=False)


def refuse(rig: Rig) -> None:
    refuse_removed_audio(load_project(rig.project_file), rig.session_id, rig.guest)


def end_room(rig: Rig) -> None:
    ShareService(rig.workspace()).revoke_room(rig.session_id)


def refused(rig: Rig) -> set[str]:
    return refused_people(rig.uploader(), rig.session_id)


def guest_files(rig: Rig) -> list[Path]:
    root = record_artifacts_dir(load_project(rig.project_file).workspace_dir) / "acked"
    return [p for p in (root / rig.session_id).rglob("*.wav") if rig.guest in str(p)]


@pytest.mark.parametrize("then", ["end_room", "new_room"])
def test_a_refusal_works_after_the_room_and_leaves_the_next_one_alone(rig: Rig, then: str) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    ref = rig.stage()
    remove(rig, EARLY_REMOVAL)
    end_room(rig)
    if then == "new_room":
        ws = rig.workspace()
        room = ShareService(ws).create_record_room()
        svc, other = _consent_room(ws, room)
        svc.submit(_cmd("Start"), now_wall_ms=10_000)
        svc.submit(_cmd("Stop"), now_wall_ms=11_000)
        rig.uploader().ingest_part(
            session_id=room["session_id"],
            take_index=0,
            participant_id=other,
            segment_index=0,
            part_seq=0,
            data=PCM,
            digest=sha256_hex(PCM),
        )

    refuse(rig)

    assert rig.pickup() == [REFUSED]
    assert rig.clips() == [] and guest_files(rig) == []
    assert isinstance(rig.broker.state(ref), Closed)
    if then == "new_room":
        kept = rig.uploader().status(session_id=room["session_id"])["segments"]
        assert [(row["take_index"], row["participant_id"]) for row in kept] == [(0, other)]
        assert rig.uploader().tombstoned_takes(room["session_id"]) == set()


def test_refusing_one_person_keeps_everyone_elses_take(rig: Rig) -> None:
    remove(rig, LATE_REMOVAL)
    uploader = rig.uploader()
    uploader.ingest_part(
        session_id=rig.session_id,
        take_index=0,
        participant_id="p_host",
        segment_index=0,
        part_seq=0,
        data=PCM,
        digest=sha256_hex(PCM),
        file_sha256=sha256_hex(WHOLE),
        final=True,
    )
    RecordLandingService(rig.workspace(), session_id=rig.session_id).land_session()
    before = [clip.source_id for clip in rig.clips()]
    assert len(before) == 1
    finished_at(rig, LATE_REMOVAL + 1)
    rig.stage()

    refuse(rig)

    assert rig.pickup() == [REFUSED]
    assert [clip.source_id for clip in rig.clips()] == before
    assert rig.uploader().tombstoned_takes(rig.session_id) == set()


def test_a_file_already_in_the_episode_keeps_its_proof(rig: Rig) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    remove(rig, EARLY_REMOVAL)
    ref = rig.stage()
    assert rig.pickup() == [SavedToProject()]

    refuse(rig)

    assert rig.pickup() == []
    assert len(rig.clips()) == 1
    assert isinstance(rig.broker.state(ref), Saved)


@pytest.mark.parametrize("when", ["during_download", "before_land"])
def test_a_refusal_in_the_middle_of_a_pass_lands_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    ref = rig.stage()
    remove(rig, EARLY_REMOVAL)
    if when == "during_download":
        during_download(rig, lambda: refuse(rig))
    else:
        before_the_land(monkeypatch, lambda: refuse(rig))

    assert rig.pickup() == [REFUSED]

    assert rig.clips() == [] and guest_files(rig) == []
    assert isinstance(rig.broker.state(ref), Closed)


def test_a_refusal_just_before_the_landing_is_not_told_as_a_failed_land(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record.inbox import pickup as pickup_module

    finished_at(rig, EARLY_REMOVAL - 1)
    ref = rig.stage()
    remove(rig, EARLY_REMOVAL)
    land = pickup_module.land_acked

    def racing(*args: object):
        refuse(rig)
        return land(*args)

    monkeypatch.setattr(pickup_module, "land_acked", racing)

    assert rig.pickup() == [REFUSED]

    assert rig.clips() == [] and guest_files(rig) == []
    assert isinstance(rig.broker.state(ref), Closed)


def test_a_held_room_tone_is_deleted(rig: Rig) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    rig.stage(**ROOM_TONE)
    remove(rig, EARLY_REMOVAL)
    assert rig.pickup() == [Waiting("room_tone_first_take")]
    assert len(guest_files(rig)) == 1

    refuse(rig)

    assert guest_files(rig) == []
    assert rig.uploader().room_tone_status(session_id=rig.session_id) == []
    assert rig.pickup() == [REFUSED]


def test_a_copy_that_cannot_be_deleted_leaves_the_refusal_and_goes_at_pickup(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    rig.stage(**ROOM_TONE)
    remove(rig, EARLY_REMOVAL)
    assert rig.pickup() == [Waiting("room_tone_first_take")]

    def locked(*_args: object) -> None:
        raise OSError("in use")

    with monkeypatch.context() as patched:
        patched.setattr(removed_refusal, "discard_held", locked)
        refuse(rig)

    assert refused(rig) == {rig.guest} and len(guest_files(rig)) == 1
    assert rig.pickup() == [REFUSED]
    assert guest_files(rig) == []


def test_a_complete_direct_file_is_kept_and_lands(rig: Rig) -> None:
    remove(rig, LATE_REMOVAL)
    rig.direct_upload()

    refuse(rig)

    assert len(guest_files(rig)) == 1
    RecordLandingService(rig.workspace(), session_id=rig.session_id).land_session()
    assert len(rig.clips()) == 1


@pytest.mark.parametrize("refusing", [True, False])
def test_pickup_does_not_call_a_file_already_received_not_accepted(
    rig: Rig, refusing: bool
) -> None:
    finished_at(rig, LATE_REMOVAL + 1 if not refusing else EARLY_REMOVAL - 1)
    rig.stage()
    rig.direct_upload()
    remove(rig, LATE_REMOVAL)
    end_room(rig)
    if refusing:
        refuse(rig)

    assert rig.pickup() == [SavedToProject()]
    assert len(rig.clips()) == 1


def test_it_is_final_and_repeating_it_says_the_same(rig: Rig) -> None:
    remove(rig, EARLY_REMOVAL)
    project = load_project(rig.project_file)
    answer = {"session_id": rig.session_id, "participant_id": rig.guest, "refused": True}

    assert refuse_removed_audio(project, rig.session_id, rig.guest) == answer
    assert refuse_removed_audio(project, rig.session_id, rig.guest) == answer
    assert refused(rig) == {rig.guest}


@pytest.mark.parametrize(
    ("session", "person", "error", "code"),
    [
        (None, "p_host", CodedValueError, "record_participant_not_removed"),
        ("no-such-session", None, CodedKeyError, "record_session_not_found"),
        (None, "p_00000000", CodedKeyError, "record_participant_not_found"),
    ],
)
def test_what_cannot_be_refused_writes_nothing(
    rig: Rig, session: str | None, person: str | None, error: type, code: str
) -> None:
    remove(rig, EARLY_REMOVAL)
    with pytest.raises(error) as raised:
        refuse_removed_audio(
            load_project(rig.project_file), session or rig.session_id, person or rig.guest
        )
    assert raised.value.code == code
    assert refused(rig) == set()


def test_a_room_that_is_landing_refuses_for_now(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    remove(rig, EARLY_REMOVAL)
    monkeypatch.setattr(landing_lock, "RECORD_LAND_LOCK_TIMEOUT_SEC", 0.05)
    path = record_land_lock_path(load_project(rig.project_file).workspace_path(), rig.session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(path), pytest.raises(LandBusyError):
        refuse(rig)
    assert refused(rig) == set()


@pytest.mark.parametrize("surface", ["cli", "mcp", "http"])
def test_each_surface_works_with_no_active_room(rig: Rig, surface: str) -> None:
    remove(rig, EARLY_REMOVAL)
    end_room(rig)
    project = str(rig.project_file)
    if surface == "cli":
        result = CliRunner().invoke(
            cli_app,
            [
                *("record", "refuse-removed-audio", "--project", project),
                *("--session-id", rig.session_id, "--participant-id", rig.guest),
            ],
        )
        assert result.exit_code == 0, result.output
        out = json.loads(result.output)
    elif surface == "mcp":
        saved = load_project(rig.project_file)
        saved.meta.agent_review = "off"
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(saved)
        out = json.loads(record_refuse_removed_audio_tool(project, rig.session_id, rig.guest))
    else:
        reply = TestClient(create_app()).post(
            f"/api/record/sessions/{rig.session_id}/refuse-removed-audio",
            json={"path": project, "participant_id": rig.guest},
        )
        assert reply.status_code == 200, reply.text
        out = reply.json()
    assert out == {"session_id": rig.session_id, "participant_id": rig.guest, "refused": True}
    assert refused(rig) == {rig.guest}


@pytest.mark.parametrize(
    ("person", "status", "code"),
    [
        ("p_host", 409, "record_participant_not_removed"),
        ("p_00000000", 404, "record_participant_not_found"),
    ],
)
def test_the_route_says_why_not(rig: Rig, person: str, status: int, code: str) -> None:
    remove(rig, EARLY_REMOVAL)
    reply = TestClient(create_app()).post(
        f"/api/record/sessions/{rig.session_id}/refuse-removed-audio",
        json={"path": str(rig.project_file), "participant_id": person},
    )
    assert (reply.status_code, reply.headers["X-Sharecut-Error-Code"]) == (status, code)


def removed_row(rig: Rig, now_ms: int | None = None) -> dict | None:
    project = load_project(rig.project_file)
    record = record_artifacts_dir(project.workspace_dir)
    view = read_view(record, rig.broker.now_ns)
    listed = with_inbox(list_record_sessions(project), view)["sessions"]
    (session,) = [s for s in listed if s["session_id"] == rig.session_id]
    return next((r for r in session["removed_people"] if r["participant_id"] == rig.guest), None)


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def test_the_refusal_is_offered_before_anything_arrives_and_then_reads_refused(rig: Rig) -> None:
    at = now_ms()
    rig.room.submit(
        _cmd("RemoveParticipant", payload={"participant_id": rig.guest}), now_wall_ms=at
    )
    rig.room.submit(_cmd("Stop"), now_wall_ms=at + 500)

    row = removed_row(rig)
    assert row is not None and row["audio"] == "can_refuse"

    finished_at(rig, at - 1)
    rig.stage(**ROOM_TONE)
    assert rig.pickup() == [Waiting("room_tone_first_take")]
    assert [item["reason"] for item in removed_row(rig)["inbox"]] == ["first_take"]

    refuse(rig)

    row = removed_row(rig)
    assert row is not None and (row["audio"], row["inbox"]) == ("refused", [])


def test_no_refusal_is_offered_where_nothing_could_arrive(rig: Rig) -> None:
    long_ago = now_ms() - REMOVED_SEND_MS - 14 * 24 * 60 * 60 * 1000 - 1
    rig.room.submit(
        _cmd("RemoveParticipant", payload={"participant_id": rig.guest}), now_wall_ms=long_ago
    )
    rig.room.submit(_cmd("Stop"), now_wall_ms=long_ago + 500)
    assert [r for r in [removed_row(rig)] if r is not None and r["audio"]] == []


def test_a_computer_without_an_inbox_key_offers_nothing(rig: Rig) -> None:
    at = now_ms()
    rig.room.submit(
        _cmd("RemoveParticipant", payload={"participant_id": rig.guest}), now_wall_ms=at
    )
    rig.room.submit(_cmd("Stop"), now_wall_ms=at + 500)
    rig.keys.path.unlink()
    row = removed_row(rig)
    assert row is None or row["audio"] is None


def test_a_live_item_offers_the_refusal_without_a_key_file(rig: Rig) -> None:
    finished_at(rig, EARLY_REMOVAL - 1)
    rig.stage(**ROOM_TONE)
    remove(rig, EARLY_REMOVAL)
    assert rig.pickup() == [Waiting("room_tone_first_take")]
    rig.keys.path.unlink()
    assert removed_row(rig)["audio"] == "can_refuse"

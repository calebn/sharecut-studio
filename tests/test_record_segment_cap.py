"""``segment_index`` is bounded wherever audio or a note of it comes in (#5268)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.guest_inbox_rig import PCM, Rig, make_rig
from tests.test_guest_inbox_held_rows import guest_row, shown

from podcast_mcp.models import load_project
from podcast_mcp.services.record.sessions import list_record_sessions
from podcast_mcp.services.record.sessions_inbox import InboxFacts, with_inbox
from podcast_mcp.services.record.state import (
    MAX_KEEPER_SEGMENTS,
    ParticipantState,
    TakeState,
    owed_segments,
)
from podcast_mcp.services.record.upload import RecordUploadError, sha256_hex
from podcast_mcp.services.record.upload_direct import direct_upload_object_key
from podcast_mcp.services.record.upload_stream import StreamedPartSpec, ingest_part_from_file
from podcast_mcp.services.record.upload_verified import VerifiedFileSpec, store_verified_file

HUGE = 4_000_000


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def test_the_cap_is_the_keepers_own() -> None:
    store = Path(__file__).parents[1] / "gui/web/src/record/keeper/store.ts"
    (found,) = re.findall(r"MAX_KEEPER_SEGMENTS = (\d+);", store.read_text())

    assert int(found) == MAX_KEEPER_SEGMENTS


def parts_route(rig: Rig, segment: int) -> None:
    rig.direct_upload(segment_index=segment)


def streamed_route(rig: Rig, segment: int) -> None:
    part = rig.project_file.parent / "part.pcm"
    part.write_bytes(PCM)
    spec = StreamedPartSpec(rig.session_id, 0, rig.guest, segment, 0, sha256_hex(PCM))
    ingest_part_from_file(rig.uploader(), spec, part_path=part)


def object_key_route(rig: Rig, segment: int) -> None:
    direct_upload_object_key(rig.session_id, "keeper", rig.guest, 0, segment, 0, sha256_hex(PCM))


def verified_route(rig: Rig, segment: int) -> None:
    wav = rig.seal(PCM).wav
    staged = rig.project_file.parent / "staged.wav"
    staged.write_bytes(wav)
    spec = VerifiedFileSpec(
        key=(rig.session_id, 0, rig.guest, segment),
        kind="keeper",
        file_sha256=bytes.fromhex(sha256_hex(wav)),
        part_sha256=(bytes.fromhex(sha256_hex(PCM)),),
        part_lengths=(len(PCM),),
        envelope="aa",
    )
    store_verified_file(rig.uploader(), spec, staged)


@pytest.mark.parametrize("route", [parts_route, streamed_route, object_key_route, verified_route])
def test_every_ingest_route_refuses_an_index_no_keeper_makes(rig: Rig, route) -> None:
    for segment in (MAX_KEEPER_SEGMENTS, HUGE):
        with pytest.raises(RecordUploadError, match="segment_index"):
            route(rig, segment)
    assert rig.segments() == []

    route(rig, MAX_KEEPER_SEGMENTS - 1)


def test_an_envelope_past_the_cap_leaves_no_note(rig: Rig) -> None:
    next(rig.capabilities.folder.glob("*.json")).unlink()
    rig.stage(segment_index=HUGE)

    rig.pickup()

    assert rig.uploader()._store.inbox_segments(rig.session_id) == []
    assert shown(rig)[1] == ["recovered"]


@pytest.mark.parametrize(("report", "have_max"), [(5000, -1), (None, HUGE), (1, HUGE)])
def test_owed_segments_never_pass_the_cap(report: int | None, have_max: int) -> None:
    reports = {} if report is None else {"p": report}
    take = TakeState(
        take_index=0,
        started_wall_ms=0,
        session_start_wall_ms=0,
        session_start_iso="2026-12-24T00:00:00+00:00",
        stopped_wall_ms=1,
        consented_participant_ids=["p"],
        segment_reports=reports,
    )
    guest = ParticipantState(participant_id="p", display_name="P", role="guest", joined_wall_ms=0)

    assert owed_segments(take, guest, have_max) == MAX_KEEPER_SEGMENTS


def test_a_row_stored_past_the_cap_owes_no_more_than_the_cap(rig: Rig) -> None:
    rig.direct_upload()
    store = rig.uploader()._store
    with store._conn:
        store._conn.execute("UPDATE record_upload_files SET segment_index = ?", (HUGE,))

    (session,) = list_record_sessions(load_project(rig.project_file))

    assert session["inbox_facts"].owed[rig.guest] == {0: MAX_KEEPER_SEGMENTS}
    assert guest_row(rig)["recovery_status"] == "sending"


def test_placing_items_never_walks_the_owed_count() -> None:
    facts = InboxFacts(
        settled=frozenset(),
        removed=frozenset(),
        tombstoned=frozenset(),
        owed={"p": {0: 10**15, 1: 10**15}},
        arrived={"p": frozenset({(1, 0)})},
    )
    listed = [{"session_id": "s", "participants": [{"participant_id": "p"}], "inbox_facts": facts}]

    (person,) = with_inbox(listed, None)["sessions"][0]["participants"]

    assert (person["absent_takes"], person["partly_absent_takes"]) == ([0], [1])

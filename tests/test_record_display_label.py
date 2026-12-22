from __future__ import annotations

from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.sessions import list_record_sessions
from podcast_mcp.services.record.state import (
    RecordSnapshot,
    empty_record_snapshot,
    start_blockers,
)
from test_record_returning_people import _join_guest, _room, _rows, _seed, _tracks
from test_record_start_without import _apply, _join


def _lobby() -> RecordSnapshot:
    return _apply(
        empty_record_snapshot("sess"),
        "Join",
        pid="p_host",
        payload={"display_name": "Host"},
        now=0,
    )


def _rename(pid: str, name: str):
    return RecordCommand.parse(
        command_type="UpdateName",
        payload={"display_name": name},
        client_id="rec-guest-0",
        role="guest",
        participant_id=pid,
        client_seq=9,
    )


def _named(snap: RecordSnapshot) -> list[str]:
    return [row["display_name"] for row in start_blockers(snap)]


def test_later_same_names_get_a_number_ignoring_case_and_accents() -> None:
    snap = _join(_lobby(), "p_1", "Ava", now=1)
    snap = _join(snap, "p_2", "ava", now=2)
    snap = _join(snap, "p_3", "Áva", now=3)
    assert _named(snap) == ["Ava", "ava (2)", "Áva (3)"]
    assert [p.display_name for p in snap.participants][1:] == ["Ava", "ava", "Áva"]


def test_leaving_and_rejoining_never_moves_a_number() -> None:
    snap = _join(_lobby(), "p_1", "Ava", now=1)
    snap = _join(snap, "p_2", "Ava", now=2)
    gone = _apply(snap, "Leave", role="guest", pid="p_1", now=3)
    assert _named(gone) == ["Ava (2)"]
    newcomer = _join(gone, "p_3", "Ava", now=4)
    assert _named(newcomer) == ["Ava (2)", "Ava (3)"]
    back = _join(newcomer, "p_1", "Ava", now=5)
    assert _named(back) == ["Ava", "Ava (2)", "Ava (3)"]


def test_the_first_to_take_a_name_keeps_it_even_if_they_joined_later() -> None:
    snap = _join(_lobby(), "p_early", "Guest", now=1)
    snap = _join(snap, "p_late", "Ava", now=2)
    snap = _apply(
        snap,
        "UpdateName",
        role="guest",
        pid="p_early",
        payload={"display_name": "Ava"},
        now=3,
    )
    assert _named(snap) == ["Ava (2)", "Ava"]


def test_a_person_who_typed_a_numbered_name_is_not_duplicated() -> None:
    snap = _join(_lobby(), "p_1", "Ava (2)", now=1)
    snap = _join(snap, "p_2", "Ava", now=2)
    snap = _join(snap, "p_3", "Ava", now=3)
    assert _named(snap) == ["Ava (2)", "Ava", "Ava (3)"]


def test_a_numbered_name_typed_after_the_number_is_given_out_moves_on() -> None:
    snap = _join(_lobby(), "p_1", "Ava", now=1)
    snap = _join(snap, "p_2", "Ava", now=2)
    snap = _join(snap, "p_3", "Ava (2)", now=3)
    assert _named(snap) == ["Ava", "Ava (2)", "Ava (2) (2)"]


def test_a_removed_person_still_holds_their_number() -> None:
    snap = _join(_lobby(), "p_1", "Ava", now=1)
    snap = _join(snap, "p_2", "Ava", now=2)
    snap = _apply(snap, "RemoveParticipant", payload={"participant_id": "p_1"}, now=3)
    assert _named(snap) == ["Ava (2)"]


def test_the_snapshot_and_the_saved_session_carry_the_same_labels(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    first = _join_guest(svc, room, "Sam", 0)
    second = _join_guest(svc, room, "Ava", 1)
    svc.submit(
        _rename(first, "Ava"),
        now_wall_ms=10**13,
    )
    people = {p["participant_id"]: p for p in svc.snapshot()["participants"]}
    assert people[first]["display_name"] == "Ava"
    assert people[first]["display_label"] == "Ava (2)"
    assert "display_label" not in people[second]

    ShareService(ws).create_record_room()
    [saved] = [
        row for row in list_record_sessions(ws.project) if row["session_id"] == room["session_id"]
    ]
    labels = {p["participant_id"]: p.get("display_label") for p in saved["participants"]}
    assert labels == {first: "Ava (2)", second: None}


def test_two_avas_land_on_tracks_that_read_apart(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava", "Ava"])
    assert sorted(row["display_name"] for row in _rows(ws)) == ["Ava", "Ava (2)"]
    RecordLandingService(ws).land(align=lambda _p: None)
    labels = sorted(label for tid, label in _tracks(ws).items() if tid.startswith("p_"))
    assert labels == ["Ava", "Ava (2)"]

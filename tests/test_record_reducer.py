"""Table-driven record reducer tests (no I/O)."""

from __future__ import annotations

import pytest

from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.reducer import (
    RecordStateError,
    RoomFullError,
    _recorded_join_full,
    apply_record_command,
    prepare_host_rejoin,
)
from podcast_mcp.services.record.state import (
    ROOM_TONE_COUNTDOWN_MS,
    RecordSnapshot,
    empty_record_snapshot,
    find_participant,
    guest_upload_consented,
    recorded_cap,
    recording_ms,
    room_tone_countdown_left_ms,
    start_blockers,
)


def _cmd(
    ctype: str,
    *,
    role: str = "guest",
    pid: str = "p_a",
    payload: dict | None = None,
    seq: int = 1,
) -> RecordCommand:
    return RecordCommand.parse(
        command_type=ctype,
        payload=payload or {},
        client_id=f"c-{pid}",
        role=role,  # type: ignore[arg-type]
        participant_id=pid,
        client_seq=seq,
    )


def _join(
    snap,
    *,
    pid: str,
    role: str,
    name: str,
    now: int,
    seq: int = 1,
):
    return apply_record_command(
        snap,
        _cmd("Join", role=role, pid=pid, payload={"display_name": name}, seq=seq),
        now_wall_ms=now,
    )


def test_start_blocked_by_unconsented_guest() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    assert start_blockers(snap) == [
        {"code": "consent_pending", "participant_id": "p_g", "display_name": "Ava"}
    ]
    with pytest.raises(RecordStateError, match=r"^cannot start: Ava has not accepted recording$"):
        apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=2)


def test_guest_without_any_local_storage_does_not_block_start() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("StorageBlocked", pid="p_g", payload={"blocked": True}, seq=3),
        now_wall_ms=2,
    )
    assert next(p for p in snap.participants if p.participant_id == "p_g").storage_blocked
    assert start_blockers(snap) == []
    started = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=3)
    assert started.state == "recording"
    assert started.takes[-1].consented_participant_ids == ["p_host"]


def test_storage_blocked_guest_blocks_start_again_once_storage_works() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("StorageBlocked", pid="p_g", payload={"blocked": True}, seq=3),
        now_wall_ms=2,
    )
    snap = apply_record_command(
        snap,
        _cmd("StorageBlocked", pid="p_g", payload={"blocked": False}, seq=4),
        now_wall_ms=3,
    )
    assert start_blockers(snap) == [
        {"code": "consent_pending", "participant_id": "p_g", "display_name": "Ava"}
    ]


def test_rejoining_clears_a_guests_storage_block() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("StorageBlocked", pid="p_g", payload={"blocked": True}, seq=3),
        now_wall_ms=2,
    )
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=3, seq=4)
    assert start_blockers(snap) == [
        {"code": "consent_pending", "participant_id": "p_g", "display_name": "Ava"}
    ]


def test_storage_blocked_needs_the_join_capability() -> None:
    from podcast_mcp.services.record.commands import (
        RecordAuthzError,
        authorize_record_command,
    )

    with pytest.raises(RecordAuthzError, match="join capability required"):
        authorize_record_command(
            role="guest", capabilities=["monitor", "comment"], command_type="StorageBlocked"
        )
    authorize_record_command(
        role="guest", capabilities=["join", "monitor"], command_type="StorageBlocked"
    )


def test_recovery_pending_sets_and_clears_guest_flag() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("RecoveryPending", pid="p_g", payload={"pending": True}, seq=3),
        now_wall_ms=2,
    )
    assert next(p for p in snap.participants if p.participant_id == "p_g").recovery_pending
    snap = apply_record_command(
        snap,
        _cmd("RecoveryPending", pid="p_g", payload={"pending": False}, seq=4),
        now_wall_ms=3,
    )
    assert not next(p for p in snap.participants if p.participant_id == "p_g").recovery_pending


def test_rejoining_in_stopped_room_clears_guests_recovery_pending() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(
        snap, _cmd("Start", role="host", pid="p_host", seq=4), now_wall_ms=3
    )
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host", seq=5), now_wall_ms=4)
    snap = apply_record_command(
        snap,
        _cmd("RecoveryPending", pid="p_g", payload={"pending": True}, seq=6),
        now_wall_ms=5,
    )
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=6, seq=7)
    assert not next(p for p in snap.participants if p.participant_id == "p_g").recovery_pending


def test_recovery_pending_needs_the_join_capability() -> None:
    from podcast_mcp.services.record.commands import (
        RecordAuthzError,
        authorize_record_command,
    )

    with pytest.raises(RecordAuthzError, match="join capability required"):
        authorize_record_command(
            role="guest", capabilities=["monitor", "comment"], command_type="RecoveryPending"
        )
    authorize_record_command(
        role="guest", capabilities=["join", "monitor"], command_type="RecoveryPending"
    )


def test_start_allowed_with_producer_and_consented_guest() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3),
        now_wall_ms=2,
    )
    snap = _join(snap, pid="p_p", role="producer", name="Pat", now=3, seq=4)
    assert start_blockers(snap) == []
    out = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    assert out.state == "recording"
    assert out.take_index == 0
    assert out.takes[0].session_start_wall_ms == 10


def test_rejoined_guest_must_consent_again_before_start() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3),
        now_wall_ms=2,
    )
    assert start_blockers(snap) == []
    snap = apply_record_command(snap, _cmd("Leave", pid="p_g", seq=4), now_wall_ms=3)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=4, seq=5)
    assert next(p for p in snap.participants if p.participant_id == "p_g").consented is None
    assert start_blockers(snap) == [
        {"code": "consent_pending", "participant_id": "p_g", "display_name": "Ava"}
    ]
    with pytest.raises(RecordStateError, match="Ava has not accepted recording"):
        apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=5)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=6),
        now_wall_ms=6,
    )
    assert start_blockers(snap) == []


def test_a_returning_guest_keeps_their_name_over_a_stand_in() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Tess", now=1, seq=2)
    snap = apply_record_command(snap, _cmd("Leave", pid="p_g", seq=3), now_wall_ms=2)
    snap = apply_record_command(snap, _cmd("Join", pid="p_g", seq=4), now_wall_ms=3)
    guest = find_participant(snap, "p_g")
    assert guest is not None
    assert (guest.display_name, guest.consented) == ("Tess", None)
    snap = _join(snap, pid="p_g", role="guest", name="Tessa", now=4, seq=5)
    assert find_participant(snap, "p_g").display_name == "Tessa"  # type: ignore[union-attr]


@pytest.mark.parametrize(("role", "shown"), [("guest", "Guest"), ("producer", "Producer")])
def test_a_join_with_no_name_is_a_stand_in_shown_by_role(role: str, shown: str) -> None:
    snap = empty_record_snapshot("sess")
    snap = apply_record_command(snap, _cmd("Join", role=role, pid="p_x"), now_wall_ms=1)
    assert find_participant(snap, "p_x").display_name == shown  # type: ignore[union-attr]


def test_join_requires_fresh_consent_even_before_disconnect_is_observed() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3),
        now_wall_ms=2,
    )
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=3, seq=4)
    assert start_blockers(snap) == [
        {"code": "consent_pending", "participant_id": "p_g", "display_name": "Ava"}
    ]


def test_start_blocked_when_nobody_joined() -> None:
    snap = empty_record_snapshot("sess")
    assert start_blockers(snap) == [{"code": "no_recorder"}]
    with pytest.raises(RecordStateError, match=r"^cannot start: nobody has joined the room$"):
        apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=1)
    producer = _join(snap, pid="p_prod", role="producer", name="Pat", now=1)
    assert start_blockers(producer) == [{"code": "no_recorder"}]


def test_start_refused_when_the_host_declined_and_nobody_else_is_recorded() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    declined = apply_record_command(
        snap,
        _cmd("Consent", role="host", pid="p_host", payload={"accepted": False}),
        now_wall_ms=1,
    )
    assert start_blockers(declined) == []
    with pytest.raises(RecordStateError, match=r"^cannot start: nobody has accepted recording$"):
        apply_record_command(declined, _cmd("Start", role="host", pid="p_host"), now_wall_ms=2)


def test_host_alone_can_start_a_solo_take() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    assert start_blockers(snap) == []
    started = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=1)
    assert started.state == "recording"
    assert started.takes[-1].consented_participant_ids == ["p_host"]


def test_room_full_fifth_recorded_and_third_producer() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    for i in range(3):
        snap = _join(
            snap,
            pid=f"p_g{i}",
            role="guest",
            name=f"G{i}",
            now=i + 1,
            seq=i + 2,
        )
    with pytest.raises(RoomFullError):
        apply_record_command(
            snap,
            _cmd("Join", pid="p_g3", payload={"display_name": "G3"}, seq=99),
            now_wall_ms=9,
        )
    snap = _join(snap, pid="p_p0", role="producer", name="P0", now=20, seq=20)
    snap = _join(snap, pid="p_p1", role="producer", name="P1", now=21, seq=21)
    with pytest.raises(RoomFullError):
        apply_record_command(
            snap,
            _cmd(
                "Join",
                role="producer",
                pid="p_p2",
                payload={"display_name": "P2"},
                seq=22,
            ),
            now_wall_ms=22,
        )


def test_guest_join_reserves_host_seat() -> None:
    snap = empty_record_snapshot("sess")
    for i in range(3):
        snap = _join(snap, pid=f"p_g{i}", role="guest", name=f"G{i}", now=i, seq=i + 1)
    with pytest.raises(RoomFullError):
        apply_record_command(
            snap,
            _cmd("Join", pid="p_g3", payload={"display_name": "G3"}, seq=99),
            now_wall_ms=9,
        )
    snap = _join(snap, pid="p_host", role="host", name="Host", now=10, seq=10)
    assert any(p.participant_id == "p_host" and p.connected for p in snap.participants)


def test_pause_not_recording_raises() -> None:
    snap = empty_record_snapshot("sess")
    with pytest.raises(RecordStateError, match="cannot pause"):
        apply_record_command(snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=1)


def test_stop_from_paused_closes_pause() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3),
        now_wall_ms=2,
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    snap = apply_record_command(snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=20)
    assert snap.state == "paused"
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=30)
    assert snap.state == "stopped"
    assert snap.takes[0].pauses[0].resume_wall_ms == 30
    assert snap.takes[0].stopped_wall_ms == 30


def test_recording_ms_collapses_two_pauses() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3),
        now_wall_ms=2,
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=0)
    snap = apply_record_command(snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=600_000)
    snap = apply_record_command(
        snap, _cmd("Resume", role="host", pid="p_host"), now_wall_ms=900_000
    )
    assert recording_ms(snap, now_wall_ms=1_000_000) == 700_000
    snap = apply_record_command(
        snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=1_000_000
    )
    assert recording_ms(snap, now_wall_ms=1_100_000) == 700_000


def test_leave_keeps_row_for_rejoin() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1)
    snap = apply_record_command(snap, _cmd("Leave", pid="p_g", seq=2), now_wall_ms=2)
    person = snap.participants[0]
    assert person.connected is False
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=3, seq=3)
    assert snap.participants[0].connected is True
    assert len(snap.participants) == 1


def test_decline_then_late_consent_during_recording() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": False}, seq=3),
        now_wall_ms=2,
    )
    assert snap.participants[1].consented is False
    snap2 = _join(snap, pid="p_g2", role="guest", name="Bea", now=3, seq=4)
    snap2 = apply_record_command(
        snap2,
        _cmd("Consent", pid="p_g2", payload={"accepted": True}, seq=5),
        now_wall_ms=4,
    )
    snap2 = apply_record_command(snap2, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    out = apply_record_command(
        snap2,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=6),
        now_wall_ms=11,
    )
    assert out.participants[1].consented is True


def test_remove_participant_marks_removed() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1)
    snap = apply_record_command(
        snap,
        _cmd(
            "RemoveParticipant",
            role="host",
            pid="p_host",
            payload={"participant_id": "p_g"},
            seq=2,
        ),
        now_wall_ms=2,
    )
    person = snap.participants[0]
    assert person.connected is False
    assert person.removed is True
    assert person.consented is None
    with pytest.raises(RecordStateError, match="removed"):
        _join(snap, pid="p_g", role="guest", name="Ava", now=3, seq=3)


def test_heartbeat_is_noop() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1)
    out = apply_record_command(snap, _cmd("Heartbeat", pid="p_g", seq=2), now_wall_ms=2)
    assert out.participants[0].display_name == "Ava"


def test_self_commands_and_illegal_transitions() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    with pytest.raises(RecordStateError, match="unknown participant"):
        apply_record_command(
            snap,
            _cmd("SetMuted", pid="p_missing", payload={"muted": True}, seq=3),
            now_wall_ms=2,
        )
    snap = apply_record_command(
        snap, _cmd("SetMuted", pid="p_g", payload={"muted": True}, seq=3), now_wall_ms=2
    )
    assert snap.participants[1].muted is True
    snap = apply_record_command(
        snap, _cmd("HeadphonesAck", pid="p_g", payload={"ok": True}, seq=4), now_wall_ms=3
    )
    assert snap.participants[1].headphones_ack is True
    snap = apply_record_command(
        snap,
        _cmd("UpdateName", pid="p_g", payload={"display_name": "Ava Two"}, seq=5),
        now_wall_ms=4,
    )
    assert snap.participants[1].display_name == "Ava Two"
    with pytest.raises(RecordStateError, match="cannot stop"):
        apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=5)
    with pytest.raises(RecordStateError, match="cannot resume"):
        apply_record_command(snap, _cmd("Resume", role="host", pid="p_host"), now_wall_ms=5)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=6), now_wall_ms=6
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    with pytest.raises(RecordStateError, match="cannot start"):
        apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=11)
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=12)
    assert snap.state == "stopped"
    assert snap.takes[0].stopped_wall_ms == 12
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=20)
    assert snap.state == "recording"
    assert snap.take_index == 1
    snap = apply_record_command(
        snap,
        _cmd(
            "Comment",
            pid="p_g",
            payload={"id": "live-m1", "pressed_ago_ms": 0, "body": "Marker"},
            seq=8,
        ),
        now_wall_ms=21,
    )
    assert snap.state == "recording"
    snap = apply_record_command(snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=22)
    snap = apply_record_command(
        snap,
        _cmd(
            "Comment",
            pid="p_g",
            payload={"id": "live-m2", "pressed_ago_ms": 0, "body": "note"},
            seq=9,
        ),
        now_wall_ms=23,
    )
    assert snap.state == "paused"
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=24)
    snap = apply_record_command(
        snap,
        _cmd(
            "Comment",
            pid="p_g",
            payload={"id": "live-m3", "pressed_ago_ms": 0, "body": "late"},
            seq=10,
        ),
        now_wall_ms=25,
    )
    assert snap.state == "stopped"
    bogus = _cmd("Heartbeat", pid="p_g", seq=99)
    bogus.type = "Nope"  # type: ignore[assignment]
    with pytest.raises(ValueError, match="unknown record command type"):
        apply_record_command(snap, bogus, now_wall_ms=21)


def test_join_requires_id_and_reconnect_caps() -> None:
    snap = empty_record_snapshot("sess")
    with pytest.raises(RecordStateError, match="participant_id required"):
        apply_record_command(
            snap,
            RecordCommand.parse(
                command_type="Join",
                payload={"display_name": "Ava"},
                client_id="c",
                role="guest",
                participant_id=None,
                client_seq=1,
            ),
            now_wall_ms=1,
        )
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    for i in range(3):
        snap = _join(snap, pid=f"p_g{i}", role="guest", name=f"G{i}", now=i + 1, seq=i + 2)
    snap = apply_record_command(snap, _cmd("Leave", pid="p_g0", seq=10), now_wall_ms=10)
    snap = _join(snap, pid="p_g3", role="guest", name="G3", now=11, seq=11)
    with pytest.raises(RoomFullError):
        _join(snap, pid="p_g0", role="guest", name="G0", now=12, seq=12)
    snap = apply_record_command(snap, _cmd("Leave", pid="p_g3", seq=13), now_wall_ms=13)
    snap = _join(snap, pid="p_g0", role="guest", name="G0b", now=14, seq=14)
    assert snap.participants[1].display_name == "G0b"
    snap = _join(snap, pid="p_host", role="host", name="Host 2", now=15, seq=15)
    assert snap.participants[0].consented is True
    assert snap.participants[0].display_name == "Host 2"
    with pytest.raises(RecordStateError, match="unknown participant"):
        apply_record_command(
            snap,
            _cmd(
                "RemoveParticipant",
                role="host",
                pid="p_host",
                payload={"participant_id": "nope"},
                seq=16,
            ),
            now_wall_ms=16,
        )
    snap = _join(snap, pid="p_p0", role="producer", name="P0", now=17, seq=17)
    snap = _join(snap, pid="p_p1", role="producer", name="P1", now=18, seq=18)
    snap = apply_record_command(snap, _cmd("Leave", pid="p_p0", seq=19), now_wall_ms=19)
    snap = _join(snap, pid="p_p2", role="producer", name="P2", now=20, seq=20)
    with pytest.raises(RoomFullError):
        _join(snap, pid="p_p0", role="producer", name="P0", now=21, seq=21)


def test_resume_requires_open_pause() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    snap = apply_record_command(snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=20)
    snap.takes[0].pauses[-1].resume_wall_ms = 21
    with pytest.raises(RecordStateError, match="no open pause"):
        apply_record_command(snap, _cmd("Resume", role="host", pid="p_host"), now_wall_ms=22)
    empty = empty_record_snapshot("sess")
    empty.state = "recording"
    with pytest.raises(RecordStateError, match="no active take"):
        apply_record_command(empty, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=1)


def test_recording_ms_handles_inconsistent_take() -> None:
    from podcast_mcp.services.record.state import RecordSnapshot, TakeState
    from podcast_mcp.services.record.state import recording_ms as rms

    snap = RecordSnapshot(session_id="s", state="recording", take_index=-1)
    assert rms(snap, now_wall_ms=10) == 0
    snap = RecordSnapshot(session_id="s", state="recording", take_index=3, takes=[])
    assert rms(snap, now_wall_ms=10) == 0
    snap = RecordSnapshot(
        session_id="s",
        state="recording",
        take_index=3,
        takes=[
            TakeState(
                consented_participant_ids=[],
                take_index=0,
                session_start_wall_ms=0,
                session_start_iso="x",
            )
        ],
    )
    assert rms(snap, now_wall_ms=10) == 10


def test_payload_validation_rejects_blank_names() -> None:
    from pydantic import ValidationError

    from podcast_mcp.util.coded_error import CodedValueError

    with pytest.raises(CodedValueError, match="invalid record payload") as failure:
        RecordCommand.parse(
            command_type="Join",
            payload={"display_name": "   "},
            client_id="c",
            role="guest",
            participant_id="p_g",
            client_seq=1,
        )
    assert failure.value.code == "invalid_record_request"
    assert isinstance(failure.value.__cause__, ValidationError)
    assert failure.value.__cause__.errors()[0]["loc"] == ("display_name",)
    with pytest.raises(CodedValueError, match="invalid record payload") as failure:
        RecordCommand.parse(
            command_type="UpdateName",
            payload={"display_name": ""},
            client_id="c",
            role="guest",
            participant_id="p_g",
            client_seq=1,
        )
    assert failure.value.code == "invalid_record_request"
    assert isinstance(failure.value.__cause__, ValidationError)
    assert failure.value.__cause__.errors()[0]["loc"] == ("display_name",)
    with pytest.raises(ValueError, match="unknown record command"):
        RecordCommand.parse(
            command_type="Nope",
            payload={},
            client_id="c",
            role="host",
            participant_id="p_host",
            client_seq=1,
        )
    from podcast_mcp.services.record.commands import (
        RecordAuthzError,
        authorize_record_command,
    )

    with pytest.raises(ValueError, match="unknown record command"):
        authorize_record_command(role="host", capabilities=[], command_type="Nope")
    authorize_record_command(role="host", capabilities=[], command_type="Comment")
    with pytest.raises(RecordAuthzError, match="comment capability"):
        authorize_record_command(
            role="guest", capabilities=["join", "monitor"], command_type="Comment"
        )
    authorize_record_command(
        role="guest", capabilities=["join", "monitor", "comment"], command_type="Comment"
    )
    with pytest.raises(CodedValueError, match="invalid record payload") as failure:
        RecordCommand.parse(
            command_type="Comment",
            payload={"id": "bad id", "body": "Marker", "pressed_ago_ms": 1},
            client_id="c",
            role="guest",
            participant_id="p_g",
            client_seq=1,
        )
    assert failure.value.code == "invalid_record_request"
    assert isinstance(failure.value.__cause__, ValidationError)
    assert failure.value.__cause__.errors()[0]["loc"] == ("id",)
    leave = RecordCommand(
        type="Leave",
        payload={},
        client_id="c",
        role="guest",
        participant_id=None,
        client_seq=1,
    )
    with pytest.raises(RecordStateError, match="unknown participant"):
        apply_record_command(empty_record_snapshot("sess"), leave, now_wall_ms=1)
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = apply_record_command(snap, _cmd("Leave", pid="p_host", seq=2), now_wall_ms=2)
    snap.participants[0].consented_wall_ms = None
    snap = _join(snap, pid="p_host", role="host", name="Host", now=3, seq=3)
    assert snap.participants[0].consented is True
    assert snap.participants[0].consented_wall_ms == 3


def _recording_session(now_start: int = 10):
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3),
        now_wall_ms=2,
    )
    return apply_record_command(
        snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=now_start
    )


def test_host_leave_while_recording_persists_offline_since() -> None:
    snap = _recording_session()
    out = apply_record_command(snap, _cmd("Leave", pid="p_host", seq=10), now_wall_ms=20_000)
    assert out.state == "recording"
    assert out.host_offline_since_wall_ms == 20_000
    guest_leave = apply_record_command(snap, _cmd("Leave", pid="p_g", seq=11), now_wall_ms=21_000)
    assert guest_leave.host_offline_since_wall_ms is None


def test_host_join_after_offline_threshold_pauses_once() -> None:
    from podcast_mcp.services.record.state import HOST_OFFLINE_PAUSE_MS

    snap = _recording_session()
    snap = apply_record_command(snap, _cmd("Leave", pid="p_host", seq=10), now_wall_ms=20_000)
    returned = _join(
        snap, pid="p_host", role="host", name="Host", now=20_000 + HOST_OFFLINE_PAUSE_MS, seq=11
    )
    assert returned.state == "paused"
    assert returned.pause_reason == "host_reconnect"
    assert returned.host_offline_since_wall_ms is None
    assert returned.host_offline_gap_ms == HOST_OFFLINE_PAUSE_MS
    assert len(returned.takes[0].pauses) == 1
    assert returned.takes[0].pauses[0].pause_reason == "host_reconnect"
    again = _join(returned, pid="p_host", role="host", name="Host", now=40_000, seq=12)
    assert again.state == "paused"
    assert len(again.takes[0].pauses) == 1


def test_host_join_below_offline_threshold_stays_recording() -> None:
    snap = _recording_session()
    snap = apply_record_command(snap, _cmd("Leave", pid="p_host", seq=10), now_wall_ms=20_000)
    returned = _join(snap, pid="p_host", role="host", name="Host", now=20_500, seq=11)
    assert returned.state == "recording"
    assert returned.pause_reason is None
    assert returned.takes[0].pauses == []
    assert returned.host_offline_since_wall_ms is None


def test_host_return_while_already_paused_does_not_stack() -> None:
    snap = _recording_session()
    snap = apply_record_command(snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=15_000)
    snap = apply_record_command(snap, _cmd("Leave", pid="p_host", seq=10), now_wall_ms=20_000)
    assert snap.host_offline_since_wall_ms == 20_000
    returned = _join(snap, pid="p_host", role="host", name="Host", now=40_000, seq=11)
    assert returned.state == "paused"
    assert returned.pause_reason is None
    assert len(returned.takes[0].pauses) == 1
    assert returned.takes[0].pauses[0].pause_reason is None
    assert returned.host_offline_since_wall_ms is None


def test_resume_clears_host_reconnect_pause_reason() -> None:
    from podcast_mcp.services.record.state import HOST_OFFLINE_PAUSE_MS

    snap = _recording_session()
    snap = apply_record_command(snap, _cmd("Leave", pid="p_host", seq=10), now_wall_ms=20_000)
    snap = _join(
        snap, pid="p_host", role="host", name="Host", now=20_000 + HOST_OFFLINE_PAUSE_MS, seq=11
    )
    out = apply_record_command(snap, _cmd("Resume", role="host", pid="p_host"), now_wall_ms=40_000)
    assert out.state == "recording"
    assert out.pause_reason is None
    assert out.host_offline_gap_ms is None
    assert out.takes[0].pauses[0].pause_reason == "host_reconnect"
    assert out.takes[0].pauses[0].resume_wall_ms == 40_000


def test_already_connected_join_does_not_bump_connected_wall_ms() -> None:
    snap = _recording_session()
    host = next(p for p in snap.participants if p.participant_id == "p_host")
    first = host.connected_wall_ms
    again = _join(snap, pid="p_host", role="host", name="Host", now=50_000, seq=20)
    host_again = next(p for p in again.participants if p.participant_id == "p_host")
    assert host_again.connected_wall_ms == first
    assert again.state == "recording"
    assert again.host_last_beat_wall_ms == 50_000


def test_host_heartbeat_updates_last_beat_guest_does_not() -> None:
    snap = _recording_session()
    host_beat = apply_record_command(
        snap, _cmd("Heartbeat", role="host", pid="p_host", seq=20), now_wall_ms=15_000
    )
    assert host_beat.host_last_beat_wall_ms == 15_000
    guest_beat = apply_record_command(
        host_beat, _cmd("Heartbeat", role="guest", pid="p_g", seq=21), now_wall_ms=16_000
    )
    assert guest_beat.host_last_beat_wall_ms == 15_000


def test_recorded_join_full_ignores_unknown_role() -> None:
    snap = empty_record_snapshot("sess")
    snap.caps["recorded"] = 0
    assert _recorded_join_full(snap, "producer") is False


def test_host_return_in_lobby_clears_offline_since_without_pause() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap.host_offline_since_wall_ms = 1
    again = _join(snap, pid="p_host", role="host", name="Host", now=50_000, seq=2)
    assert again.state == "lobby"
    assert again.host_offline_since_wall_ms is None


def test_prepare_host_rejoin_without_host_row_stamps_recording() -> None:
    snap = empty_record_snapshot("sess")
    snap.state = "recording"
    out = prepare_host_rejoin(snap, since_wall_ms=9_000)
    assert out.host_offline_since_wall_ms == 9_000
    again = prepare_host_rejoin(out, since_wall_ms=1)
    assert again.host_offline_since_wall_ms == 9_000


def test_start_records_take_consent_roster() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = _join(snap, pid="p_p", role="producer", name="Pat", now=3, seq=4)
    snap = _join(snap, pid="p_d", role="guest", name="Deb", now=4, seq=5)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_d", payload={"accepted": False}, seq=6), now_wall_ms=5
    )
    out = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    assert out.takes[0].consented_participant_ids == ["p_host", "p_g"]


def test_mid_take_accept_and_decline_update_current_take_only() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_b", role="guest", name="Bea", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_b", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    assert snap.takes[0].consented_participant_ids == ["p_host", "p_b"]
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=11, seq=4)
    before_accept = snap
    snap = apply_record_command(
        before_accept, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=5), now_wall_ms=12
    )
    assert snap.takes[0].consented_participant_ids == ["p_host", "p_b", "p_g"]
    assert before_accept.takes[0].consented_participant_ids == ["p_host", "p_b"]
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=20)
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=21)
    assert snap.takes[1].consented_participant_ids == ["p_host", "p_b", "p_g"]
    before_decline = snap
    snap = apply_record_command(
        before_decline,
        _cmd("Consent", pid="p_g", payload={"accepted": False}, seq=6),
        now_wall_ms=22,
    )
    assert snap.takes[1].consented_participant_ids == ["p_host", "p_b"]
    assert snap.takes[0].consented_participant_ids == ["p_host", "p_b", "p_g"]
    assert before_decline.takes[1].consented_participant_ids == ["p_host", "p_b", "p_g"]
    assert before_decline.takes[0].consented_participant_ids == ["p_host", "p_b", "p_g"]


def test_take_consent_windows_follow_start_decline_and_accept() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)

    def windows(pid: str) -> list[tuple[int, int | None]]:
        return [(w.start_wall_ms, w.end_wall_ms) for w in snap.takes[-1].consent_windows[pid]]

    assert windows("p_host") == [(10, None)]
    assert windows("p_g") == [(10, None)]
    # Join again mid-take (after a lost mic, say) keeps the open window.
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=4), now_wall_ms=15
    )
    assert windows("p_g") == [(10, None)]
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": False}, seq=5), now_wall_ms=20
    )
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=6), now_wall_ms=30
    )
    assert windows("p_g") == [(10, 20), (30, None)]
    snap = _join(snap, pid="p_late", role="guest", name="Lee", now=31, seq=7)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_late", payload={"accepted": True}, seq=8), now_wall_ms=32
    )
    assert windows("p_late") == [(32, None)]
    snap = apply_record_command(
        snap,
        _cmd("RemoveParticipant", role="host", pid="p_host", payload={"participant_id": "p_late"}),
        now_wall_ms=40,
    )
    assert windows("p_late") == [(32, 40)]
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=50)
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=60)
    assert snap.takes[0].consent_windows["p_g"][-1].end_wall_ms is None
    assert windows("p_g") == [(60, None)]
    assert "p_late" not in snap.takes[1].consent_windows


def test_a_take_stored_without_consent_windows_gets_none_mid_take() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    snap.takes[0].consent_windows = {}
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=11, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=12
    )
    assert snap.takes[0].consented_participant_ids == ["p_host", "p_g"]
    assert snap.takes[0].consent_windows == {}


def test_rejoin_between_takes_keeps_prior_take_consent() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=20)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=21, seq=4)
    guest = next(p for p in snap.participants if p.participant_id == "p_g")
    assert guest.consented is None
    assert guest_upload_consented(snap, "p_g", take_index=0) is True
    assert guest_upload_consented(snap, "p_g", take_index=None) is False
    assert guest_upload_consented(snap, "p_g", take_index=1) is False


def test_guest_upload_requires_explicit_take_membership() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    snap.takes[0].consented_participant_ids = []
    assert guest_upload_consented(snap, "p_g", take_index=0) is False
    snap.takes[0].consented_participant_ids = ["p_g"]
    assert guest_upload_consented(snap, "p_g", take_index=0) is True
    assert guest_upload_consented(snap, "p_missing", take_index=0) is False


@pytest.mark.parametrize("roster", [None, "missing"])
def test_snapshot_rejects_null_or_missing_take_roster(roster) -> None:
    from pydantic import ValidationError

    from podcast_mcp.services.record.state import RecordSnapshot

    take = {"take_index": 0, "session_start_wall_ms": 10, "session_start_iso": "t0"}
    if roster != "missing":
        take["consented_participant_ids"] = roster
    with pytest.raises(ValidationError) as raised:
        RecordSnapshot.model_validate({"session_id": "sess", "takes": [take]})
    assert raised.value.errors()[0]["loc"] == ("takes", 0, "consented_participant_ids")
    assert raised.value.errors()[0]["type"] == ("missing" if roster == "missing" else "list_type")


def test_find_participant_handles_falsy_and_unknown_ids() -> None:
    snap = _join(empty_record_snapshot("sess"), pid="p_host", role="host", name="Host", now=0)
    assert find_participant(snap, "p_host") is snap.participants[0]
    assert find_participant(snap, "") is None
    assert find_participant(snap, None) is None
    assert find_participant(snap, "p_missing") is None


def test_remove_participant_mid_take_revokes_upload_consent() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    assert guest_upload_consented(snap, "p_g", take_index=0) is True
    snap = apply_record_command(
        snap,
        _cmd("RemoveParticipant", role="host", pid="p_host", payload={"participant_id": "p_g"}),
        now_wall_ms=11,
    )
    assert snap.takes[0].consented_participant_ids == ["p_host"]
    assert guest_upload_consented(snap, "p_g", take_index=0) is False
    assert guest_upload_consented(snap, "p_g", take_index=None) is False


def test_remove_participant_revokes_stopped_and_current_take_upload_consent() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=20)
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=21)

    assert snap.takes[0].consented_participant_ids == ["p_host", "p_g"]
    assert snap.takes[1].consented_participant_ids == ["p_host", "p_g"]
    assert guest_upload_consented(snap, "p_g", take_index=0) is True
    assert guest_upload_consented(snap, "p_g", take_index=1) is True
    removed = apply_record_command(
        snap,
        _cmd("RemoveParticipant", role="host", pid="p_host", payload={"participant_id": "p_g"}),
        now_wall_ms=22,
    )

    assert removed.takes[0].consented_participant_ids == ["p_host", "p_g"]
    assert removed.takes[1].consented_participant_ids == ["p_host"]
    assert guest_upload_consented(removed, "p_g", take_index=0) is False
    assert guest_upload_consented(removed, "p_g", take_index=1) is False
    assert guest_upload_consented(removed, "p_g", take_index=None) is False


def test_start_roster_keeps_consented_guest_who_disconnected() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_b", role="guest", name="Bea", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_b", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=3, seq=4)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=5), now_wall_ms=4
    )
    snap = apply_record_command(snap, _cmd("Leave", pid="p_g", seq=6), now_wall_ms=5)
    assert next(p for p in snap.participants if p.participant_id == "p_g").connected is False
    out = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    assert out.takes[0].consented_participant_ids == ["p_host", "p_b", "p_g"]
    assert guest_upload_consented(out, "p_g", take_index=0) is True


def _room_tone_room():
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    return apply_record_command(
        snap,
        _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3),
        now_wall_ms=2,
    )


def _room_tone(snap, *, now: int, role: str = "host", pid: str = "p_host"):
    return apply_record_command(
        snap, _cmd("RoomToneCountdown", role=role, pid=pid), now_wall_ms=now
    )


def test_room_tone_round_records_consented_recorded_participants() -> None:
    snap = _room_tone_room()
    assert snap.room_tone is None
    out = _room_tone(snap, now=100)
    assert out.room_tone is not None
    assert out.room_tone.model_dump() == {
        "round": 1,
        "requested_wall_ms": 100,
        "duration_ms": ROOM_TONE_COUNTDOWN_MS,
        "participant_ids": ["p_host", "p_g"],
    }
    assert out.state == "lobby"
    assert out.takes == []
    assert out.take_index == snap.take_index
    assert start_blockers(out) == start_blockers(snap)


def test_room_tone_redo_increments_round() -> None:
    snap = _room_tone(_room_tone(_room_tone_room(), now=100), now=5000)
    assert snap.room_tone is not None
    assert (snap.room_tone.round, snap.room_tone.requested_wall_ms) == (2, 5000)


def test_room_tone_is_host_only_in_the_command_catalog() -> None:
    from podcast_mcp.services.record.commands import (
        HOST_ONLY,
        RecordAuthzError,
        authorize_record_command,
    )

    assert "RoomToneCountdown" in HOST_ONLY
    with pytest.raises(RecordAuthzError):
        authorize_record_command(
            role="guest", capabilities=["join"], command_type="RoomToneCountdown"
        )
    authorize_record_command(role="host", capabilities=[], command_type="RoomToneCountdown")


def test_room_tone_refused_while_recording_or_paused() -> None:
    snap = apply_record_command(
        _room_tone_room(), _cmd("Start", role="host", pid="p_host"), now_wall_ms=10
    )
    with pytest.raises(RecordStateError, match="Stop the take first"):
        _room_tone(snap, now=20)
    paused = apply_record_command(snap, _cmd("Pause", role="host", pid="p_host"), now_wall_ms=30)
    with pytest.raises(RecordStateError, match="Stop the take first"):
        _room_tone(paused, now=40)


def test_room_tone_allowed_after_stop_and_keeps_the_take() -> None:
    snap = apply_record_command(
        _room_tone_room(), _cmd("Start", role="host", pid="p_host"), now_wall_ms=10
    )
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=20)
    out = _room_tone(snap, now=30)
    assert out.state == "stopped"
    assert out.takes == snap.takes
    assert out.room_tone is not None and out.room_tone.round == 1


def test_room_tone_refused_with_no_recorder_but_not_for_pending_consent() -> None:
    with pytest.raises(RecordStateError, match="nobody has joined"):
        _room_tone(empty_record_snapshot("sess"), now=1)
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    assert start_blockers(snap)[0]["code"] == "consent_pending"
    out = _room_tone(snap, now=2)
    assert out.room_tone is not None
    assert out.room_tone.participant_ids == ["p_host"]


def test_start_stays_legal_during_the_countdown() -> None:
    snap = _room_tone(_room_tone_room(), now=100)
    out = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=200)
    assert out.state == "recording"
    assert out.room_tone == snap.room_tone


def test_room_tone_countdown_left_elapses_to_zero() -> None:
    snap = empty_record_snapshot("sess")
    assert room_tone_countdown_left_ms(snap, now_wall_ms=5) == 0
    snap = _room_tone(_room_tone_room(), now=1000)
    assert room_tone_countdown_left_ms(snap, now_wall_ms=1000) == ROOM_TONE_COUNTDOWN_MS
    assert room_tone_countdown_left_ms(snap, now_wall_ms=2200) == ROOM_TONE_COUNTDOWN_MS - 1200
    assert room_tone_countdown_left_ms(snap, now_wall_ms=1000 + ROOM_TONE_COUNTDOWN_MS) == 0
    assert room_tone_countdown_left_ms(snap, now_wall_ms=1000 + ROOM_TONE_COUNTDOWN_MS + 6000) == 0
    assert room_tone_countdown_left_ms(snap, now_wall_ms=0) == ROOM_TONE_COUNTDOWN_MS


def test_snapshot_without_room_tone_still_loads() -> None:
    from podcast_mcp.services.record.state import RecordSnapshot

    old = empty_record_snapshot("sess").model_dump()
    old.pop("room_tone")
    assert RecordSnapshot.model_validate(old).room_tone is None


def _set_target(snap, target, *, role: str = "host", pid: str = "p_host"):
    return apply_record_command(
        snap, _cmd("SetTarget", role=role, pid=pid, payload={"target": target}), now_wall_ms=5
    )


def test_a_new_room_lands_at_the_end() -> None:
    assert empty_record_snapshot("sess").target.kind == "end"
    assert RecordSnapshot.model_validate({"session_id": "old"}).target.kind == "end"


def test_set_target_end_is_stored_before_the_first_take() -> None:
    snap = _room_tone_room()
    out = _set_target(snap, {"kind": "end"})
    assert out.target.kind == "end"
    assert out.takes == []
    assert out.state == "lobby"


def test_set_target_accepts_start() -> None:
    snap = _room_tone_room()
    assert _set_target(snap, {"kind": "start"}).target.kind == "start"


@pytest.mark.parametrize(
    "target",
    [
        {"kind": "insert", "at_sec": 12.5},
        {"kind": "replace", "from_sec": 3.0, "to_sec": 9.0, "track_ids": ["host"]},
    ],
)
def test_set_target_accepts_insert_and_replace(target: dict) -> None:
    snap = _set_target(_room_tone_room(), target)
    assert snap.target.model_dump() == target


@pytest.mark.parametrize(
    "target",
    [
        {"kind": "insert", "at_sec": -1},
        {"kind": "replace", "from_sec": 9.0, "to_sec": 9.0, "track_ids": ["host"]},
        {"kind": "replace", "from_sec": 9.0, "to_sec": 3.0, "track_ids": ["host"]},
        {"kind": "replace", "from_sec": 3.0, "to_sec": 9.0, "track_ids": []},
        {"kind": "replace", "from_sec": 3.0, "to_sec": 9.0},
        "insert",
        "replace",
    ],
)
def test_set_target_validates_insert_and_replace_values(target: object) -> None:
    from podcast_mcp.util.coded_error import CodedValueError

    with pytest.raises(CodedValueError) as raised:
        _cmd("SetTarget", role="host", pid="p_host", payload={"target": target})
    assert raised.value.code == "invalid_record_request"


def test_set_target_rejects_an_unknown_or_incomplete_target() -> None:
    from podcast_mcp.util.coded_error import CodedValueError

    for target in ({"kind": "middle"}, {"kind": "insert"}, {}):
        with pytest.raises(CodedValueError):
            _cmd("SetTarget", role="host", pid="p_host", payload={"target": target})


def test_set_target_is_locked_once_any_take_exists() -> None:
    snap = apply_record_command(
        _room_tone_room(), _cmd("Start", role="host", pid="p_host"), now_wall_ms=10
    )
    with pytest.raises(RecordStateError, match="locked once a take has been recorded"):
        _set_target(snap, {"kind": "end"})
    snap = apply_record_command(snap, _cmd("Stop", role="host", pid="p_host"), now_wall_ms=20)
    with pytest.raises(RecordStateError, match="locked once a take has been recorded"):
        _set_target(snap, {"kind": "end"})


def test_set_target_is_host_only_in_the_command_catalog() -> None:
    from podcast_mcp.services.record.commands import (
        HOST_ONLY,
        RecordAuthzError,
        authorize_record_command,
    )

    assert "SetTarget" in HOST_ONLY
    with pytest.raises(RecordAuthzError):
        authorize_record_command(role="guest", capabilities=["join"], command_type="SetTarget")
    authorize_record_command(role="host", capabilities=[], command_type="SetTarget")


def test_host_can_turn_their_own_mic_off_and_a_reconnect_keeps_it() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(
        snap,
        _cmd("Consent", role="host", pid="p_host", payload={"accepted": False}, seq=4),
        now_wall_ms=3,
    )
    snap = apply_record_command(
        snap, _cmd("Leave", role="host", pid="p_host", seq=5), now_wall_ms=4
    )
    snap = _join(snap, pid="p_host", role="host", name="Host", now=5, seq=6)
    host = find_participant(snap, "p_host")
    assert host is not None and host.consented is False
    assert start_blockers(snap) == []
    out = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    assert out.takes[0].consented_participant_ids == ["p_g"]


def test_a_guest_reconnecting_mid_take_keeps_consent_and_a_no_on_headphones() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=1, seq=2)
    snap = apply_record_command(
        snap, _cmd("HeadphonesAck", pid="p_g", payload={"ok": False}, seq=3), now_wall_ms=2
    )
    snap = apply_record_command(
        snap, _cmd("Consent", pid="p_g", payload={"accepted": True}, seq=4), now_wall_ms=3
    )
    snap = apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=10)
    assert snap.state == "recording"
    snap = _join(snap, pid="p_g", role="guest", name="Ava", now=20, seq=5)
    ava = find_participant(snap, "p_g")
    assert ava is not None
    assert ava.consented is True
    assert ava.headphones_ack is False


def test_host_with_their_mic_off_and_no_accepting_guest_cannot_start() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = apply_record_command(
        snap,
        _cmd("Consent", role="host", pid="p_host", payload={"accepted": False}, seq=2),
        now_wall_ms=1,
    )
    with pytest.raises(RecordStateError, match="nobody has accepted recording"):
        apply_record_command(snap, _cmd("Start", role="host", pid="p_host"), now_wall_ms=2)


def test_a_new_host_join_still_starts_with_their_mic_on() -> None:
    snap = empty_record_snapshot("sess")
    snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
    snap = _join(snap, pid="p_host", role="host", name="Host", now=1, seq=2)
    host = find_participant(snap, "p_host")
    assert host is not None and host.consented is True


def test_a_room_through_the_media_server_holds_ten_recorded(monkeypatch) -> None:
    from podcast_mcp.config.runtime import reset_live_media_settings_for_tests

    monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_ID", "app123")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_SECRET", "sekret-value")
    reset_live_media_settings_for_tests()
    try:
        snap = empty_record_snapshot("sess")
        assert snap.caps == {"recorded": 10, "producers": 2}
        snap = _join(snap, pid="p_host", role="host", name="Host", now=0)
        for i in range(9):
            snap = _join(snap, pid=f"p_g{i}", role="guest", name=f"G{i}", now=i + 1, seq=i + 2)
        with pytest.raises(RoomFullError):
            apply_record_command(
                snap,
                _cmd("Join", pid="p_g9", payload={"display_name": "G9"}, seq=99),
                now_wall_ms=99,
            )
        saved = snap.model_dump()
    finally:
        monkeypatch.delenv("PODCAST_LIVE_MEDIA_PROVIDER")
        reset_live_media_settings_for_tests()
    assert empty_record_snapshot("sess2").caps["recorded"] == 4
    # Without the media server the same room comes back browser to browser: it seats 4 again,
    # and its stored cap is left alone for when the media server is back.
    back = RecordSnapshot.model_validate(saved)
    assert back.caps["recorded"] == 10
    with pytest.raises(RoomFullError):
        apply_record_command(
            back,
            _cmd("Join", pid="p_g9", payload={"display_name": "G9"}, seq=99),
            now_wall_ms=99,
        )


def test_a_media_server_setting_that_cannot_be_read_seats_four(monkeypatch) -> None:
    from podcast_mcp.config.runtime import reset_live_media_settings_for_tests

    monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")  # no app id or secret
    reset_live_media_settings_for_tests()
    try:
        assert recorded_cap() == 4
        assert empty_record_snapshot("sess").caps["recorded"] == 4
    finally:
        monkeypatch.delenv("PODCAST_LIVE_MEDIA_PROVIDER")
        reset_live_media_settings_for_tests()

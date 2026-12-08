"""``consent_lead_ms``: active take time before a participant consented."""

from __future__ import annotations

from podcast_mcp.services.record.state import PauseEntry, TakeState, consent_lead_ms


def _take(
    *,
    start: int = 10_000,
    stopped: int | None = 70_000,
    pauses: tuple[tuple[int, int | None], ...] = (),
) -> TakeState:
    return TakeState(
        take_index=0,
        session_start_wall_ms=start,
        session_start_iso="2026-12-08T00:00:00Z",
        consented_participant_ids=["p_guest"],
        stopped_wall_ms=stopped,
        pauses=[
            PauseEntry(seq=i, pause_wall_ms=p, resume_wall_ms=r) for i, (p, r) in enumerate(pauses)
        ],
    )


def test_no_consent_time_is_unknown() -> None:
    assert consent_lead_ms(_take(), None) is None


def test_consent_before_the_take_owes_all_of_it() -> None:
    assert consent_lead_ms(_take(), 5_000) == 0


def test_consent_after_the_take_stopped_is_unknown() -> None:
    assert consent_lead_ms(_take(), 80_000) is None


def test_consent_mid_take_counts_active_time_only() -> None:
    take = _take(pauses=((20_000, 25_000),))
    # 30 s of wall time after start, 5 s of it paused.
    assert consent_lead_ms(take, 40_000) == 25_000


def test_consent_during_a_pause_stops_at_the_pause() -> None:
    take = _take(pauses=((20_000, None),), stopped=None)
    assert consent_lead_ms(take, 30_000) == 10_000

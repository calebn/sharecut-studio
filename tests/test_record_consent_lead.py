"""``consent_lead_ms`` and ``take_consent_bounds``: when a participant was in a take."""

from __future__ import annotations

from podcast_mcp.services.record.sessions import _persisted_takes, _snapshot_from_summary
from podcast_mcp.services.record.state import (
    ConsentWindow,
    PauseEntry,
    TakeState,
    consent_lead_ms,
    take_consent_bounds,
)


def _take(
    *,
    start: int = 10_000,
    stopped: int | None = 70_000,
    pauses: tuple[tuple[int, int | None], ...] = (),
    windows: tuple[tuple[int, int | None], ...] = (),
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
        consent_windows=(
            {"p_guest": [ConsentWindow(start_wall_ms=a, end_wall_ms=b) for a, b in windows]}
            if windows
            else {}
        ),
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


def test_bounds_without_windows_fall_back_to_the_consent_time() -> None:
    assert take_consent_bounds(_take(), "p_guest", 40_000) == (30_000, [])


def test_bounds_excuse_a_decline_until_the_next_accept() -> None:
    take = _take(windows=((10_000, 30_000), (45_000, None)))
    assert take_consent_bounds(take, "p_guest", 45_000) == (0, [(20_000, 15_000)])


def test_bounds_keep_each_take_s_own_lead_after_a_later_consent() -> None:
    take = _take(windows=((25_000, None),))
    # The participant's last consent came in a later take; this take keeps its own.
    assert take_consent_bounds(take, "p_guest", 200_000) == (15_000, [])


def test_bounds_excuse_a_decline_to_the_stop_when_none_followed() -> None:
    take = _take(windows=((10_000, 50_000),))
    assert take_consent_bounds(take, "p_guest", 50_000) == (0, [(40_000, 20_000)])


def test_bounds_count_only_active_time_in_a_declined_span() -> None:
    take = _take(windows=((10_000, 30_000), (50_000, None)), pauses=((35_000, 40_000),))
    assert take_consent_bounds(take, "p_guest", 50_000) == (0, [(20_000, 15_000)])


def test_session_summary_keeps_consent_windows_for_recovery() -> None:
    take = TakeState(
        take_index=1,
        session_start_wall_ms=0,
        session_start_iso="",
        stopped_wall_ms=60_000,
        consented_participant_ids=["p_g"],
        consent_windows={
            "p_g": [
                ConsentWindow(start_wall_ms=0, end_wall_ms=20_000),
                ConsentWindow(start_wall_ms=35_000),
            ]
        },
    )
    saved = {"takes": _persisted_takes({"takes": [take.model_dump()]})}
    restored, _ = _snapshot_from_summary("sess", saved)

    assert take_consent_bounds(restored.takes[0], "p_g", None) == (0, [(20_000, 15_000)])


def test_session_summary_saved_before_windows_restores_none() -> None:
    saved = {"takes": [{"take_index": 1, "session_start_wall_ms": 0, "stopped_wall_ms": 60_000}]}
    restored, _ = _snapshot_from_summary("sess", saved)

    assert restored.takes[0].consent_windows == {}

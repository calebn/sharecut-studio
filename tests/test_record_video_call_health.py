"""How fast guest video may come in while a take runs, from the host page's reports (#6521)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from tests.video_guest_fixtures import video_room

from podcast_mcp.services.record import LinkHealth, call_governor
from podcast_mcp.services.record.video_call_health import (
    BASE_HISTORY_SEC,
    LEAST_RATE,
    MBIT,
    MOST_RATE,
    STALE_SEC,
    START_RATE,
    STEP_RATE,
    STOP_SEC,
    CallGovernor,
)
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests

WELL = LinkHealth("a", delay_ms=40.0)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def beat(governor: CallGovernor, clock: Clock, *links: LinkHealth) -> float:
    """The page's next report, two seconds on."""
    clock.now += 2
    governor.report(links or (WELL,))
    return governor.rate()


def test_without_reports_the_rate_stays_the_starting_one(clock: Clock) -> None:
    governor = CallGovernor(clock)
    assert governor.rate() == START_RATE
    clock.now += 3600
    assert governor.rate() == START_RATE


def test_a_call_that_is_well_adds_a_step_each_report_up_to_the_most(clock: Clock) -> None:
    governor = CallGovernor(clock)
    assert [beat(governor, clock) for _ in range(3)] == [
        START_RATE + STEP_RATE * n for n in (1, 2, 3)
    ]
    for _ in range(200):
        beat(governor, clock)
    assert governor.rate() == MOST_RATE


@pytest.mark.parametrize(
    "strain",
    [
        LinkHealth("a", delay_ms=141.0),
        LinkHealth("a", delay_ms=40.0, lost=0.021),
        LinkHealth("a", delay_ms=40.0, concealed=0.011),
    ],
    ids=["delay", "loss", "concealment"],
)
def test_a_strained_call_halves_the_rate(clock: Clock, strain: LinkHealth) -> None:
    governor = CallGovernor(clock)
    for _ in range(4):
        beat(governor, clock)
    assert beat(governor, clock, strain) == (START_RATE + 4 * STEP_RATE) / 2


def test_what_is_within_the_limits_is_not_strain(clock: Clock) -> None:
    governor = CallGovernor(clock)
    beat(governor, clock)
    close = LinkHealth("a", delay_ms=140.0, lost=0.02, concealed=0.01)
    assert beat(governor, clock, close) == START_RATE + 2 * STEP_RATE


def test_delay_is_judged_against_that_links_own_least(clock: Clock) -> None:
    governor = CallGovernor(clock)
    far, near = LinkHealth("far", delay_ms=400.0), LinkHealth("near", delay_ms=10.0)
    beat(governor, clock, far, near)
    assert beat(governor, clock, far, near) == START_RATE + 2 * STEP_RATE


def test_one_strained_link_of_many_is_enough(clock: Clock) -> None:
    governor = CallGovernor(clock)
    beat(governor, clock, WELL, LinkHealth("b", delay_ms=40.0))
    lossy = LinkHealth("b", delay_ms=40.0, lost=0.5)
    assert beat(governor, clock, WELL, lossy) == (START_RATE + STEP_RATE) / 2


def test_the_halving_starts_from_what_really_came_in(clock: Clock) -> None:
    governor = CallGovernor(clock)
    for _ in range(9):
        beat(governor, clock)
    governor.took(int(2 * 20 * MBIT))
    assert beat(governor, clock, LinkHealth("a", lost=0.5)) == 10 * MBIT


def test_the_rate_never_halves_below_the_least(clock: Clock) -> None:
    governor = CallGovernor(clock)
    beat(governor, clock)
    governor.took(10)
    assert beat(governor, clock, LinkHealth("a", lost=0.5)) == LEAST_RATE


def test_strained_twice_in_a_row_stops_for_ten_seconds(clock: Clock) -> None:
    governor = CallGovernor(clock)
    beat(governor, clock)
    bad = LinkHealth("a", lost=0.5)
    assert beat(governor, clock, bad) > 0
    assert beat(governor, clock, bad) == 0
    stopped_at = clock.now
    while clock.now + 2 < stopped_at + STOP_SEC:
        assert beat(governor, clock) == 0
    clock.now = stopped_at + STOP_SEC - 0.1
    assert governor.rate() == 0
    clock.now = stopped_at + STOP_SEC
    assert governor.rate() == (START_RATE + STEP_RATE) / 4


def test_a_good_report_between_two_strained_ones_does_not_stop(clock: Clock) -> None:
    governor = CallGovernor(clock)
    beat(governor, clock)
    bad = LinkHealth("a", lost=0.5)
    for _ in range(3):
        assert beat(governor, clock, bad) > 0
        assert beat(governor, clock) > 0


def test_reports_that_stop_coming_put_the_rate_back_to_the_start(clock: Clock) -> None:
    governor = CallGovernor(clock)
    for _ in range(5):
        beat(governor, clock)
    clock.now += STALE_SEC + 0.1
    assert governor.rate() == START_RATE
    assert beat(governor, clock) == START_RATE + STEP_RATE


def fetching(governor: CallGovernor, clock: Clock, link: Callable[[bool], LinkHealth]) -> float:
    """A report after two seconds in which video came in as fast as it was allowed to; *link*
    is told whether any did."""
    rate = governor.rate()
    governor.took(int(2 * rate))
    return beat(governor, clock, link(rate > 0))


def test_delay_that_stays_does_not_become_the_usual_for_ten_minutes(clock: Clock) -> None:
    governor = CallGovernor(clock)
    beat(governor, clock)
    began = clock.now
    late = LinkHealth("a", delay_ms=300.0)
    rates = []
    while clock.now + 2 < began + BASE_HISTORY_SEC:
        rates.append(beat(governor, clock, late))
    # A halving, then stopped but for the report that finds it still strained.
    assert max(rates[2:]) <= START_RATE and rates.count(0) > 0.6 * len(rates)
    clock.now += 2
    for _ in range(5):
        beat(governor, clock, late)
    assert governor.rate() > START_RATE


def test_a_guests_own_steady_loss_does_not_stop_the_download_all_take(clock: Clock) -> None:
    governor = CallGovernor(clock)
    own = LinkHealth("a", delay_ms=40.0, lost=0.03, concealed=0.015)
    rates = [fetching(governor, clock, lambda _flowing: own) for _ in range(300)]
    assert min(rates[20:]) > START_RATE


def test_loss_that_the_download_causes_keeps_stopping_it(clock: Clock) -> None:
    governor = CallGovernor(clock)

    def link(flowing: bool) -> LinkHealth:
        return LinkHealth("a", delay_ms=40.0, lost=0.08 if flowing else 0.03)

    rates = [fetching(governor, clock, link) for _ in range(900)]
    # Half an hour on, it is still stopped more often than not and never gets going.
    late = rates[-300:]
    assert late.count(0) > len(late) / 2 and max(late) <= START_RATE + STEP_RATE


def test_the_host_pages_report_reaches_its_projects_governor(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as room:
        governor = call_governor(room.ws.project.workspace_path())

        def post(*links: dict[str, object]) -> int:
            return room.http.post(
                "/api/record/call-health",
                params={"path": str(room.ws.path)},
                json={"links": list(links)},
            ).status_code

        link = {"id": "media", "delay_ms": 30.0, "lost": 0.0, "concealed": 0.0}
        assert post(link) == 200
        assert governor.rate() == START_RATE + STEP_RATE
        assert post(link | {"lost": 2.0}) == 422
        assert post(link | {"lost": 0.5}) == 200
        assert governor.rate() < START_RATE + STEP_RATE
        relayed = room.http.post(
            "/api/record/call-health",
            params={"path": str(room.ws.path)},
            json={"links": []},
            headers={"X-ShareCut-Relayed": "1"},
        )
        assert relayed.status_code in {401, 403}

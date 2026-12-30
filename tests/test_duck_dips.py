"""The dips of an earlier ducking run are read back, and follow the speech at the next mix."""

from __future__ import annotations

import random

import pytest

from podcast_mcp.engines.duck_dips import (
    Talk,
    Voice,
    follow_speech,
    read_dips,
    with_settings,
    without_settings,
)
from podcast_mcp.engines.ducking import (
    USER_PREFIX,
    DuckingParams,
    EnvPoint,
    base_value,
    plan_envelope,
    restore_base,
    speech_regions,
)
from podcast_mcp.engines.envelope_fades import merge_fades
from podcast_mcp.engines.envelope_owner import loosened, settled
from podcast_mcp.engines.music_mix import compose_music_envelope
from podcast_mcp.util.intervals import merge_intervals

LENGTH = 60.0
SPEECH = [(3.0, 5.0), (5.2, 6.0), (10.0, 14.0), (25.0, 30.0), (40.0, 44.0)]
CUT = [(3.0, 5.0), (5.2, 6.0), (10.0, 14.0), (17.0, 22.0), (32.0, 36.0)]
FADES = merge_fades([], LENGTH, 2.0, 3.0).points
USUAL = DuckingParams(depth_db=-18.0)
CUSTOM = DuckingParams(depth_db=-9.5, attack_sec=0.5, hold_sec=0.9, release_sec=1.5)


def _duck(spans, base=FADES, params: DuckingParams = USUAL) -> list[EnvPoint]:
    points = plan_envelope(spans, base, params, LENGTH, 9999).points
    return points if params is USUAL else with_settings(points, params)


def _cut(spans, start: float, end: float) -> list[tuple[float, float]]:
    """Words after a cut of the voice, which closes up."""

    def now(time: float) -> float:
        return time - (end - start) if time >= end else min(time, start)

    return merge_intervals((now(a), now(b)) for a, b in spans)


def _mix(points, *voices: Voice, length: float = LENGTH) -> tuple[list[EnvPoint], int]:
    speech = [span for voice in voices for span in voice.spans]
    points, moved_under, _, _ = compose_music_envelope(
        points,
        length,
        2.0,
        3.0,
        speech_spans=speech,
        duck_db=-10.0,
        has_dialogue=True,
        talk=Talk(voices, length),
    )
    return points, moved_under


def _level(points: list[EnvPoint], time: float) -> float:
    return round(base_value([p.time for p in points], points, time), 4)


def test_dips_are_as_loud_as_the_speech_after_a_cut_needs() -> None:
    ducked = _duck(SPEECH)
    assert (_level(ducked, 19.0), _level(ducked, 28.0)) == (1.0, 0.1259)
    mixed, _ = _mix(ducked, Voice(CUT, False))
    assert mixed == _duck(CUT)
    assert (_level(mixed, 19.0), _level(mixed, 28.0)) == (0.1259, 1.0)
    assert _mix(mixed, Voice(CUT, False)) == (mixed, 0)


@pytest.mark.parametrize("params", [USUAL, CUSTOM])
def test_the_depth_and_the_ramps_are_read_from_the_points(params: DuckingParams) -> None:
    ducked = _duck(SPEECH, params=params)
    run = read_dips(ducked)
    assert run is not None
    read = (run.params.depth_db, run.params.attack_sec, run.params.release_sec)
    assert read == (params.depth_db, params.attack_sec, params.release_sec)
    # Nothing moved, so nothing is written; after a cut the same settings are used again.
    assert _mix(ducked, Voice(SPEECH, False))[0] == ducked
    after = _mix(ducked, Voice(CUT, False))[0]
    assert after == _duck(CUT, params=params)


def test_ducking_before_or_after_the_first_mix_gives_the_same_curve() -> None:
    first, moved_under = _mix(_duck(SPEECH, []), Voice(SPEECH, False))
    assert (first, moved_under) == (_duck(SPEECH), 0)


def test_dips_beside_the_fades_of_an_earlier_version_go_under_them() -> None:
    beside = merge_fades(_duck([(0.5, 4.0), (57.0, 59.5)], []), LENGTH, 2.0, 3.0).points
    voice = Voice([(0.5, 4.0), (57.0, 59.5)], False)
    assert _mix(beside, voice)[0] == _duck([(0.5, 4.0), (57.0, 59.5)])


@pytest.mark.parametrize("change", ["dragged", "retyped", "added"])
def test_dips_that_somebody_edited_stay_where_they_are(change: str) -> None:
    mine = [EnvPoint("mine", 12.0, 0.8), EnvPoint("late", 50.0, 1.0)]
    ducked = _duck(SPEECH, sorted([*FADES, *mine], key=lambda p: p.time))
    if change == "added":
        ducked = sorted([*ducked, EnvPoint("new", 27.0, 0.6)], key=lambda p: p.time)
    else:
        at = 25.0 if change == "dragged" else 12.0
        ducked = [p._replace(value=0.05) if p.time == at else p for p in ducked]
    assert read_dips(ducked) is None
    assert _mix(ducked, Voice(CUT, False))[0] == ducked


def test_a_cut_at_the_end_of_the_words_is_not_taken_for_a_longer_hold() -> None:
    assert _mix(_duck([(10.0, 20.0)]), Voice([(10.0, 19.4)], False))[0] == _duck([(10.0, 19.4)])


@pytest.mark.parametrize(
    "cut", [(17.0, 20.0), (0.0, 2.0), (12.0, 13.0), (24.5, 26.0), (29.0, 30.0), (44.0, 47.0)]
)
@pytest.mark.parametrize("gone", [0, 2, 4])
def test_a_dip_that_somebody_took_out_stays_out_after_a_cut(cut, gone: int) -> None:
    speech = [(3.0, 6.0), (10.0, 14.0), (20.5, 21.5), (25.0, 30.0), (40.0, 45.0)]
    start, end = speech[gone]
    without = [p for p in _duck(speech) if not start - 0.5 < p.time < end + 1.5]
    assert len(without) == len(_duck(speech)) - 4
    assert _mix(without, Voice(speech, False))[0] == without
    after = _mix(without, Voice(_cut(speech, *cut), False))[0]
    assert after == without


def test_words_that_move_keep_their_dips_where_a_pause_is_just_long_enough() -> None:
    for step in range(200):
        by = step * 0.137
        assert len(speech_regions([(1.0 + by, 2.0 + by), (4.2 + by, 5.0 + by)], USUAL, 60.0)) == 2


def test_random_cuts_have_the_bed_down_where_a_new_run_would() -> None:
    rnd = random.Random(457)
    for _ in range(300):
        time, spans = rnd.uniform(0, 3), []
        while time < LENGTH + 20:
            end = time + rnd.randint(4, 100) * 0.05
            spans.append((round(time, 2), round(end, 2)))
            time = end + rnd.choice([0.3, 2.2, 4.0])
        at = rnd.uniform(0, 50)
        cut = _cut(spans, at, at + rnd.uniform(0.3, 4))
        assert _mix(_duck(spans), Voice(cut, False))[0] == _duck(cut)


def test_a_pause_of_your_own_that_joins_dips_is_kept() -> None:
    params = DuckingParams(depth_db=-18.0, min_gap_sec=5.0)
    ducked = _duck(SPEECH, params=params)
    assert len(without_settings(ducked)) == len(ducked) - 1
    assert _mix(ducked, Voice(SPEECH, False))[0] == ducked
    assert _mix(ducked, Voice(CUT, False))[0] == _duck(CUT, params=params)


def test_a_run_that_nothing_shows_keeps_its_settings_for_the_speech_to_come() -> None:
    fades = merge_fades([], 140.0, 2.0, 3.0, start=80.0).points
    talk = Talk([Voice(SPEECH, False)], 140.0)
    kept = follow_speech(_duck(SPEECH, params=CUSTOM), fades, talk)
    assert kept is not None
    assert without_settings(kept) == fades and len(kept) == len(fades) + 1
    # It moves with a cut like any other generated point, and Duck again takes it out.
    assert without_settings(settled(loosened(kept))) == fades
    assert restore_base(kept)[0] == fades
    speech = Talk([Voice([(100.0, 104.0)], False)], 140.0)
    again = follow_speech(kept, fades, speech)
    assert again is not None
    want = plan_envelope([(100.0, 104.0)], fades, CUSTOM, 140.0, 999).points
    assert without_settings(again) == want


def test_a_voice_that_the_bed_was_told_to_ignore_stays_out() -> None:
    guest = [(20.0, 23.0), (50.0, 52.0)]
    ducked = _duck(SPEECH)
    assert _mix(ducked, Voice(SPEECH, False), Voice(guest, False))[0] == ducked
    early = [(7.0, 8.0), *guest]
    assert _mix(ducked, Voice(CUT, False), Voice(early, False))[0] == _duck(CUT)


def test_a_voice_that_is_muted_for_now_keeps_its_dips() -> None:
    ducked = _duck(SPEECH)
    assert _mix(ducked, Voice(SPEECH, True), Voice([(3.0, 4.0)], False))[0] == ducked
    assert _mix(ducked, Voice([], False))[0] == ducked


@pytest.mark.parametrize("cut", [(1.0, 2.0), (12.0, 13.0), (33.0, 34.0)])
def test_a_muted_voice_keeps_its_dips_after_a_cut(cut: tuple[float, float]) -> None:
    host, guest = [(5.0, 8.0), (20.0, 24.0), (40.0, 43.0)], [(14.0, 17.0), (30.0, 32.0)]
    after = _cut(host, *cut), _cut(guest, *cut)
    both = [_duck(sorted([*a, *b])) for a, b in ((host, guest), after)]
    assert _mix(both[0], Voice(after[0], False), Voice(after[1], True))[0] == both[1]
    # One that was muted when the bed was ducked stays out.
    alone = _mix(_duck(host), Voice(after[0], False), Voice(after[1], True))[0]
    assert alone == _duck(after[0])


def test_random_runs_are_read_exactly_or_left_alone() -> None:
    rnd = random.Random(451)
    read = 0
    for _ in range(200):
        time, spans = rnd.uniform(0, 3), []
        while time < LENGTH - 2:
            end = time + rnd.uniform(0.2, 5)
            spans.append((round(time, 3), round(min(end, LENGTH), 3)))
            time = end + rnd.choice([0.3, 1.0, 4.0])
        mine = [
            EnvPoint(f"u{i}", round(rnd.uniform(0, LENGTH), 3), rnd.choice([0.05, 0.3, 1.0, 1.6]))
            for i in range(rnd.randint(0, 4))
        ]
        base = merge_fades(sorted(mine, key=lambda p: p.time), LENGTH, 2.0, 3.0).points
        ducked = _duck(spans, base, rnd.choice([USUAL, CUSTOM]))
        read += read_dips(ducked) is not None
        assert _mix(ducked, Voice(spans, False))[0] == ducked
        moved = [(a - 1.5, b - 1.5) if a > 20 else (a, b) for a, b in spans]
        once = _mix(ducked, Voice(moved, False))[0]
        assert _mix(once, Voice(moved, False))[0] == once
        assert not any(p.id.startswith(USER_PREFIX) for p in once)
    # The rest had a bed below every dip, or one so far above full level that a ramp is unclear.
    assert read > 150

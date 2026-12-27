"""A matrix of calls aligned three times: no drift plans as before, real drift keeps its rate (#5589)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

import align_matrix as am
import bleed_helpers as bh
from align_matrix_develop import DEVELOP
from align_matrix_expected import EXPECTED
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_plan import AlignResult
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace

# Snapshots hold for the calls the lane clocks do not move; the rest are held to the fixture's truth.
STILL = [c for c in am.CASES if c.name in DEVELOP]
DRIFTING = [c for c in am.CASES if c.name in EXPECTED]
LONG = [c for c in am.LONG if c.name in DEVELOP]
MOVED = [c for c in am.CASES + am.LONG if c.name not in DEVELOP and c.name not in EXPECTED]
LANDED = [c for c in MOVED if c.steps != "host" and c.tracks == 3]
STEPPING_REFERENCE = [c for c in MOVED if c not in LANDED]

# Each case runs whole aligns of calls up to 22 minutes, close to the default timeout under load.
pytestmark = pytest.mark.timeout(180)


@pytest.fixture(autouse=True)
def _grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _rates(ws: ProjectWorkspace) -> dict[str, float]:
    return {
        c.track_id: c.timing.drift_ppm for c in ws.project.clips if c.timing and c.timing.drift_ppm
    }


@pytest.mark.parametrize("case", STILL, ids=lambda c: c.name)
def test_a_call_without_real_drift_plans_as_the_merge_base_did(
    case: am.Case, tmp_path: Path
) -> None:
    _ws, results = am.runs(case, tmp_path)
    assert [am.signature(r) for r in results] == DEVELOP[case.name]
    assert not any("set aside" in r.summary() for r in results)


def _facts(ws: ProjectWorkspace, result: AlignResult) -> tuple[object, ...]:
    summary = result.summary()
    drift = "clock drift not corrected"
    rest = summary.replace(drift, "")
    flags = "".join(
        flag
        for flag, text in (("L", "left in place"), ("N", "not corrected"), ("S", "set aside"))
        if text in rest
    )
    flags += "D" if drift in summary else ""
    return (
        result.reference_track_id,
        tuple(sorted((k, round(v)) for k, v in _rates(ws).items())),
        tuple((p.track_id[:2], p.method) for p in result.plans),
        flags,
    )


@pytest.mark.parametrize("case", DRIFTING, ids=lambda c: c.name)
def test_a_real_drift_keeps_its_rate_method_reference_and_notes_on_every_run(
    case: am.Case, tmp_path: Path
) -> None:
    ws = am.build(case, tmp_path)
    defaults = load_defaults()
    seen = []
    for _ in range(4):
        result = run_conversation_align(ws.project, defaults=defaults)
        seen.append(_facts(ws, result))
    expected = EXPECTED[case.name]
    for run, (got, want) in enumerate(zip(seen, expected, strict=True), start=1):
        assert got[0] == want[0], (case.name, run)
        assert got[2:] == want[2:], (case.name, run)
        assert [r for _t, r in got[1]] == pytest.approx([r for _t, r in want[1]], abs=2), (
            case.name,
            run,
        )
        assert [t for t, _r in got[1]] == [t for t, _r in want[1]], (case.name, run)


@pytest.mark.parametrize("case", LONG, ids=lambda c: c.name)
def test_a_long_call_whose_drift_is_under_the_tolerance_plans_as_the_merge_base_did(
    case: am.Case, tmp_path: Path
) -> None:
    _ws, results = am.runs(case, tmp_path)
    # The plans are the merge base's. 35 ppm over 1320 s is past the tolerance with nothing
    # following it, so that case also says so.
    assert [r.drift_note is not None for r in results] == [case.ppm == 35.0] * len(results)
    seen = [am.signature(r) for r in results]
    assert [
        (summary.replace(f"{r.drift_note}; ", ""), plans)
        for r, (summary, plans) in zip(results, seen, strict=True)
    ] == DEVELOP[case.name]


@pytest.mark.parametrize("case", LANDED, ids=lambda c: c.name)
def test_a_stepping_lane_lands_with_its_true_rate_and_stays(case: am.Case, tmp_path: Path) -> None:
    ws = am.build(case, tmp_path)
    placed = []
    for _ in range(2):
        result = run_conversation_align(ws.project, defaults=load_defaults())
        placed.append(
            [(c.id, c.source_start, c.timeline_start, c.timing) for c in ws.project.clips]
        )
    assert placed[1] == placed[0]
    assert result.reference_track_id == "lana"
    assert "not corrected" not in result.summary() and "left in place" not in result.summary()
    errors = am.truth_errors(ws, ppm={"audra": case.ppm}, repeats=case.repeats)
    assert am.share_off(errors["audra"]) < 0.01
    assert errors["lana"].max() < 0.01
    # A drift under the tolerance across the call is not written: the steps carry it.
    real = case.ppm if case.real_drift else 0.0
    assert _rates(ws).get("audra", 0.0) == pytest.approx(-real, abs=8.0)
    aside = "audra steps against" in result.summary() or "audra drifts against" in result.summary()
    assert aside == (case.steps == "ref")


@pytest.mark.parametrize("case", STEPPING_REFERENCE, ids=lambda c: c.name)
def test_a_reference_that_has_to_stay_gives_the_others_its_rate_and_owns_up_to_its_steps(
    case: am.Case, tmp_path: Path
) -> None:
    """A track labelled Host, or the longer of two, keeps the clock though it steps."""
    ws = am.build(case, tmp_path)
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert result.reference_track_id == "audra"
    assert "not corrected" in result.summary() or "not confirmed" in result.summary()
    lanes = [c.track_id for c in ws.project.clips if c.track_id != "audra" and case.real_drift]
    assert _rates(ws) == pytest.approx(dict.fromkeys(lanes, case.ppm), abs=8.0)
    errors = am.truth_errors(ws, ppm={"audra": case.ppm}, repeats=case.repeats)
    # Right on one of audra's two levels, a step off on the other.
    assert am.share_off(errors["audra"]) < 0.5


def test_a_nudged_drift_corrected_lane_is_put_back_or_flagged(tmp_path: Path) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": -80.0},
        steps={"audra": am.STEP_SEC},
        gated=("audra",),
        tail_sec={"lana": 0.25},
        repeats=2,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    run_conversation_align(ws.project, defaults=load_defaults())
    audra = next(c for c in ws.project.clips if c.track_id == "audra")
    played = audra.source_to_timeline(300.0)
    assert audra.timing is not None and audra.timing.drift_ppm
    audra.timeline_start += 0.1
    result = run_conversation_align(ws.project, defaults=load_defaults())
    audra = next(c for c in ws.project.clips if c.track_id == "audra")
    # A clip with a timing map slips its media under the edit point, so look at what plays.
    assert audra.source_to_timeline(300.0) == pytest.approx(played, abs=0.02) or (
        "left in place" in result.summary()
    )


def test_a_stepping_reference_in_a_short_call_makes_way_for_its_steps(tmp_path: Path) -> None:
    """It has no drift, so none is named, and every lane lands where it was spoken."""
    for latency in ({"audra": 0.1, "lana": 0.145}, {}):
        audio = bh.call(
            latency=latency,
            steps={"audra": am.STEP_SEC},
            gated=("audra",),
            tail_sec={"audra": 1.0},
            repeats=1,
        )
        ws = bh.workspace(
            tmp_path / str(len(latency)),
            audio,
            duration_sec={n: s.size / bh.RATE for n, s in audio.items()},
        )
        for _ in range(3):
            result = run_conversation_align(ws.project, defaults=load_defaults())
            assert "drifts" not in result.summary() and not _rates(ws)
            assert "audra steps against every other track" in (result.reference_note or "")
            errors = am.truth_errors(ws, ppm={}, repeats=1, latency=latency)
            assert max(am.share_off(lane) for lane in errors.values()) < 0.01


def _long_audra(ppm: float, seed: int, repeats: int = 5) -> dict[str, np.ndarray]:
    return bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": ppm},
        steps={"audra": am.STEP_SEC},
        gated=("audra",),
        tail_sec={"lana": 0.25},
        repeats=repeats,
        seed=seed,
    )


@pytest.mark.parametrize(
    ("seed", "ppm", "repeats", "rate"),
    [
        (435, -80.0, 2, 80.0),
        # Under the 40 ms tolerance over 1320 s: the steps carry it.
        (392, 30.0, 5, 0.0),
        (392, 35.0, 5, -35.0),
        (394, 35.0, 5, -35.0),
        (395, 35.0, 5, -35.0),
    ],
)
def test_a_stepping_lanes_rate_is_written_and_confirmed_on_a_re_run(
    tmp_path: Path, seed: int, ppm: float, repeats: int, rate: float
) -> None:
    audio = _long_audra(ppm, seed, repeats=repeats)
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    for _ in range(2):
        result = run_conversation_align(ws.project, defaults=load_defaults())
        assert "left in place" not in result.summary()
        assert _rates(ws).get("audra", 0.0) == pytest.approx(rate, abs=6.0)
        assert am.mean_truth_error(ws, seed=seed, ppm=ppm, repeats=repeats) < 0.005


THIN_REVERSE_PAIR = [
    (3.2, 80.0, 506, -83.3),
    (3.2, 80.0, 903, -80.6),
    (7.0, -80.0, 912, 81.2),
    (7.0, 80.0, 922, -83.3),
    (7.0, -80.0, 922, 82.3),
    (7.0, -80.0, 923, 83.3),
    (3.2, -80.0, 903, 83.3),
    (3.2, -80.0, 31, 80.8),
]


@pytest.mark.parametrize(("offset", "ppm", "seed", "rate"), THIN_REVERSE_PAIR)
def test_a_long_two_recorder_call_is_placed_though_one_pair_has_few_windows(
    tmp_path: Path, offset: float, ppm: float, seed: int, rate: float
) -> None:
    audio = bh.recorders(latency_sec=offset, ppm=ppm, repeats=5, seed=seed)
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert "conflict" not in result.summary()
    assert _rates(ws) == pytest.approx({"audra": rate}, abs=0.3)
    clip = next(c for c in ws.project.clips if c.track_id == "audra")
    for tau in (100.0, 600.0, 1200.0):
        file_sec = (tau + offset) / (1 - ppm * 1e-6)
        assert clip.source_to_timeline(file_sec) == pytest.approx(tau, abs=0.01)


STRAY_WINDOW = [(912, -80.1), (923, -83.3), (502, -79.7), (900, -83.3)]


@pytest.mark.parametrize(("seed", "rate"), STRAY_WINDOW)
def test_a_plain_drift_is_never_told_it_has_latency_steps(
    tmp_path: Path, seed: int, rate: float
) -> None:
    audio = bh.recorders(latency_sec=3.2, ppm=80.0, repeats=5, seed=seed)
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert "not corrected" not in result.summary()
    assert all("not corrected" not in (p.detail or "") for p in result.plans)
    assert _rates(ws) == pytest.approx({"audra": rate}, abs=0.3)
    clip = next(c for c in ws.project.clips if c.track_id == "audra")
    for tau in (100.0, 600.0, 1200.0):
        file_sec = (tau + 3.2) / (1 - 80e-6)
        assert clip.source_to_timeline(file_sec) == pytest.approx(tau, abs=0.01)


@pytest.mark.parametrize("ppm", [80.0, -80.0])
def test_a_gated_lane_next_to_a_drifting_longest_file_is_not_moved_by_a_swap(
    tmp_path: Path, ppm: float
) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"caleb": ppm},
        gated=("audra",),
        tail_sec={"caleb": 1.0},
        repeats=2,
        seed=31,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert result.reference_track_id == "caleb"
    assert "set aside" not in result.summary()
    assert "steps at" not in result.summary()
    clip = {c.track_id: c for c in ws.project.clips}
    for tau in (30.0, 300.0, 570.0):
        audra = clip["audra"].source_to_timeline(tau + 0.1)
        lana = clip["lana"].source_to_timeline(tau + 0.145)
        assert audra == pytest.approx(lana, abs=0.003)


def test_a_stepping_reference_with_few_settled_windows_makes_way_for_a_steady_one(
    tmp_path: Path,
) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        steps={"audra": am.STEP_SEC},
        gated=("audra",),
        tail_sec={"audra": 1.0},
        repeats=2,
        seed=42,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    for _ in range(3):
        result = run_conversation_align(ws.project, defaults=load_defaults())
        assert result.reference_track_id == "lana"
        errors = am.truth_errors(ws, ppm={}, repeats=2, seed=42)
        assert all(am.share_off(lane) < 0.01 for lane in errors.values())


def test_a_plain_drift_lane_nudged_far_off_is_flagged_without_a_steps_clause(
    tmp_path: Path,
) -> None:
    audio = bh.recorders(latency_sec=3.2, ppm=80.0, repeats=5, seed=506)
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    run_conversation_align(ws.project, defaults=load_defaults())
    audra = next(c for c in ws.project.clips if c.track_id == "audra")
    audra.timeline_start += 1.0
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert (
        "bleed lag pairs conflict: audra (left in place; clock rate -83.3 ppm kept: listen, and "
        "nudge only if it sounds off)"
    ) in result.summary()
    assert "steps" not in result.summary()
    plan = next(p for p in result.plans if p.track_id == "audra")
    assert "steps" not in (plan.detail or "")


@pytest.mark.parametrize(("seed", "ppm"), [(57, 80.0), (56, -80.0)])
def test_steps_on_one_lane_are_not_read_as_the_drift_of_the_longest_file(
    tmp_path: Path, seed: int, ppm: float
) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"caleb": ppm},
        steps={"lana": am.STEP_SEC},
        gated=("audra",),
        tail_sec={"caleb": 1.0},
        repeats=2,
        seed=seed,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert result.reference_track_id == "caleb"
    assert "set aside" not in result.summary()
    clip = {c.track_id: c for c in ws.project.clips}
    for tau in (30.0, 300.0, 570.0):
        audra = clip["audra"].source_to_timeline(tau + 0.1)
        caleb = clip["caleb"].source_to_timeline(tau * (1 + ppm * 1e-6))
        assert audra == pytest.approx(caleb, abs=0.003)


@pytest.mark.parametrize(("ppm", "repeats", "seed"), [(80.0, 2, 7), (-80.0, 3, 1300)])
def test_a_conflicted_call_without_steps_is_placed_as_the_merge_base_placed_it(
    tmp_path: Path, ppm: float, repeats: int, seed: int
) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": ppm},
        steps={"audra": am.STEP_SEC},
        tail_sec={"audra": 1.0},
        repeats=repeats,
        seed=seed,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    result = run_conversation_align(ws.project, defaults=load_defaults())
    clip = {c.track_id: c for c in ws.project.clips}
    worst = max(
        abs(clip["caleb"].source_to_timeline(t) - clip["lana"].source_to_timeline(t + 0.145))
        for t in (30.0, 300.0, 570.0)
    )
    assert worst < 0.015, result.summary()


@pytest.mark.parametrize(("ppm", "repeats", "seed"), [(80.0, 2, 1402), (-80.0, 3, 1522)])
def test_a_drifting_and_stepping_longest_file_leaves_the_other_lanes_as_placed_before(
    tmp_path: Path, ppm: float, repeats: int, seed: int
) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": ppm},
        steps={"audra": am.STEP_SEC},
        tail_sec={"audra": 1.0},
        repeats=repeats,
        seed=seed,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    clip = {c.track_id: c for c in ws.project.clips}
    for _ in range(2):
        run_conversation_align(ws.project, defaults=load_defaults())
        for tau in (30.0, 300.0, 570.0):
            caleb = clip["caleb"].source_to_timeline(tau)
            assert caleb == pytest.approx(clip["lana"].source_to_timeline(tau + 0.145), abs=0.003)


@pytest.mark.parametrize(("ppm", "repeats", "seed"), [(80.0, 2, 1501), (-80.0, 3, 1526)])
def test_a_clean_gated_lane_next_to_a_stepping_lane_is_placed_as_before(
    tmp_path: Path, ppm: float, repeats: int, seed: int
) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"caleb": ppm},
        steps={"lana": am.STEP_SEC},
        gated=("audra",),
        tail_sec={"caleb": 1.0},
        repeats=repeats,
        seed=seed,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    run_conversation_align(ws.project, defaults=load_defaults())
    clip = {c.track_id: c for c in ws.project.clips}
    for tau in (30.0, 300.0, 570.0):
        audra = clip["audra"].source_to_timeline(tau + 0.1)
        assert audra == pytest.approx(
            clip["caleb"].source_to_timeline(tau * (1 + ppm * 1e-6)), abs=0.003
        )


def test_a_conflicted_triangle_does_not_move_the_clean_lane_the_wrong_way(tmp_path: Path) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": 80.0},
        steps={"audra": am.STEP_SEC},
        tail_sec={"audra": 1.0},
        repeats=2,
        seed=1721,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    clip = {c.track_id: c for c in ws.project.clips}
    for _ in range(2):
        run_conversation_align(ws.project, defaults=load_defaults())
        for tau in (30.0, 300.0, 570.0):
            miss = clip["caleb"].source_to_timeline(tau) - clip["lana"].source_to_timeline(
                tau + 0.145
            )
            assert abs(miss) <= 0.1455


def test_a_step_only_lane_lands_and_is_not_read_as_a_drift(tmp_path: Path) -> None:
    steps, latency = {"audra": 0.1}, {"audra": 0.054, "lana": 0.224}
    audio = bh.call(
        latency=latency,
        steps=steps,
        tail_sec={"caleb": 1.0},
        gated=("lana",),
        repeats=3,
        seed=538569,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    summary = run_conversation_align(ws.project, defaults=load_defaults()).summary()
    assert "drifting" not in summary and "proposed" not in summary
    assert not _rates(ws)
    errors = am.truth_errors(ws, ppm={}, repeats=3, seed=538569, steps=steps, latency=latency)
    assert all(am.share_off(lane) < 0.01 for lane in errors.values())


def test_a_lane_that_steps_against_a_drifting_reference_gets_its_rate_and_its_steps(
    tmp_path: Path,
) -> None:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"caleb": 80.0},
        steps={"lana": am.STEP_SEC},
        gated=("audra",),
        tail_sec={"caleb": 1.0},
        repeats=3,
        seed=2322,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert "not corrected" not in result.summary()
    assert _rates(ws) == pytest.approx({"audra": 80.0, "lana": 80.0}, abs=3.0)
    errors = am.truth_errors(
        ws, ppm={"caleb": 80.0}, repeats=3, seed=2322, steps={"lana": am.STEP_SEC}
    )
    assert all(am.share_off(lane) < 0.01 for lane in errors.values())

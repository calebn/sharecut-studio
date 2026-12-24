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

STILL = [c for c in am.CASES if not c.real_drift]
DRIFTING = [c for c in am.CASES if c.real_drift]
LONG = am.LONG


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
    placed = audra.timeline_start
    assert audra.timing is not None and audra.timing.drift_ppm
    audra.timeline_start += 0.1
    result = run_conversation_align(ws.project, defaults=load_defaults())
    audra = next(c for c in ws.project.clips if c.track_id == "audra")
    flagged = "left in place" in result.summary()
    assert abs(audra.timeline_start - placed) <= 0.02 or flagged
    plan = next(p for p in result.plans if p.track_id == "audra")
    assert "kept" not in plan.method or flagged


def test_a_stepping_reference_in_a_short_call_is_not_swapped_for_drift(tmp_path: Path) -> None:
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
            assert "drifts" not in result.summary()
            assert not result.reference_note


REPRO_NOTE = (
    "bleed lag drifting: audra (left in place; clock rate +83.3 ppm kept: listen, and nudge "
    "only if it sounds off)"
)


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


def test_a_corrected_lane_flagged_on_a_re_run_says_its_rate_is_kept(tmp_path: Path) -> None:
    audio = _long_audra(-80.0, 435, repeats=2)
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    results = [run_conversation_align(ws.project, defaults=load_defaults()) for _ in range(3)]
    assert "left in place" not in results[0].summary()
    for result in results[1:]:
        assert REPRO_NOTE in result.summary()
        detail = next(p.detail for p in result.plans if p.track_id == "audra")
        assert "clock rate +83.3 ppm kept" in detail
    assert _rates(ws) == pytest.approx({"audra": 83.3}, abs=0.2)


def test_a_long_corrected_lane_flagged_on_a_re_run_says_its_rate_is_kept(tmp_path: Path) -> None:
    audio = _long_audra(30.0, 392)
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    first = run_conversation_align(ws.project, defaults=load_defaults())
    again = run_conversation_align(ws.project, defaults=load_defaults())
    assert "left in place" not in first.summary()
    assert (
        "bleed lag drifting: audra (left in place; clock rate -31.3 ppm kept: listen, and nudge "
        "only if it sounds off)"
    ) in again.summary()
    assert _rates(ws) == pytest.approx({"audra": -31.3}, abs=0.2)


NEAR_THE_TOLERANCE = [
    (392, 30.0, -31.3, 0.098),
    (392, 35.0, -35.8, 0.098),
    (394, 35.0, 0.0, 0.097),
    (395, 35.0, 0.0, 0.119),
]


@pytest.mark.parametrize(("seed", "ppm", "rate", "develop_error"), NEAR_THE_TOLERANCE)
def test_a_drift_near_the_tolerance_is_placed_as_accurately_as_develop_placed_it(
    tmp_path: Path, seed: int, ppm: float, rate: float, develop_error: float
) -> None:
    audio = _long_audra(ppm, seed)
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    run_conversation_align(ws.project, defaults=load_defaults())
    assert sum(_rates(ws).values()) == pytest.approx(rate, abs=0.2)
    error = am.mean_truth_error(ws, seed=seed, ppm=ppm, repeats=5)
    assert error <= develop_error + 0.002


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


def test_a_stepping_reference_with_few_settled_windows_is_not_swapped_for_drift(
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
        assert result.reference_track_id == "audra"
        assert "set aside" not in result.summary()
        assert not result.reference_note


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


def test_a_step_only_lane_is_not_read_as_a_drift_a_copy_cannot_confirm(tmp_path: Path) -> None:
    audio = bh.call(
        latency={"audra": 0.054, "lana": 0.224},
        steps={"audra": 0.1},
        tail_sec={"caleb": 1.0},
        gated=("lana",),
        repeats=3,
        seed=538569,
    )
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    summary = run_conversation_align(ws.project, defaults=load_defaults()).summary()
    assert "bleed lag drifting: audra (left in place)" in summary
    assert "proposed" not in summary
    assert not _rates(ws)


def test_a_stepping_lane_placed_from_a_drift_line_says_its_steps_are_not_corrected(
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
    assert "lana: placed using a measured clock drift" in result.summary()
    assert "theirs or the reference's, are not corrected" in (result.steps_note or "")

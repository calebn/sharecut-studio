"""Alignment writes a drifting lane's clock rate onto its clip (#5589 part 4).

A guest recorder whose clock runs 80 ppm slow trails the host by 48 ms more at the end
of a 600 s episode than at the start. One offset can only put the lane right near its
middle; the clip's ``drift_ppm`` puts every second of it on the host's clock.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

import align_matrix as am
import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_lane_clock, conversation_align
from podcast_mcp.edits.align_notes import STEPS_NOT_CORRECTED, uncorrected_steps_note
from podcast_mcp.edits.align_plan import AlignResult
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.engines.bleed_latency import (
    DEFAULT_SETTINGS,
    LatencySolution,
    PairLag,
    TrackLatency,
)
from podcast_mcp.engines.clips_ops import split_clip_at
from podcast_mcp.models import Clip, SpeakerIngestAlignment
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace

LONG_SEC = 600.0
# Each case runs whole aligns of calls up to 26 minutes, close to the default timeout under load.
pytestmark = pytest.mark.timeout(180)


@pytest.fixture(autouse=True)
def _granted() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _drifting(tmp_path: Path, ppm: float, *, latency_sec: float = 0.05) -> ProjectWorkspace:
    """Audra's file runs ``ppm`` slow: dry second ``tau`` lands at file second
    ``(tau + latency) / (1 - ppm * 1e-6)``."""
    base = bh.tracks(bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}}, gated=("audra",))
    audio = {k: np.concatenate([v, v, v[: v.size // 2]]) for k, v in base.items()}
    index = np.arange(audio["audra"].size)
    late = (latency_sec + ppm * 1e-6 * (index / bh.RATE)) * bh.RATE
    audio["audra"] = np.interp(index - late, index, audio["audra"], left=0.0)
    return bh.workspace(tmp_path, audio, duration_sec=LONG_SEC)


def _audra(ws: ProjectWorkspace) -> Clip:
    return next(c for c in ws.project.clips if c.track_id == "audra")


@pytest.mark.parametrize("ppm", [80.0, -80.0])
def test_align_writes_a_drifting_lanes_rate_and_holds_it_on_rerun(
    tmp_path: Path, ppm: float
) -> None:
    ws = _drifting(tmp_path, ppm)

    result = run_conversation_align(ws.project, defaults=load_defaults())

    plan = next(p for p in result.plans if p.track_id == "audra")
    assert plan.method == "bleed_lag"
    assert "clock drift" in (plan.detail or "")
    clip = _audra(ws)
    assert clip.timing is not None and not clip.timing.steps
    assert clip.timing.drift_ppm == pytest.approx(-ppm, abs=8.0)
    # Every second of the lane on the host's clock: file second s belongs at
    # s * (1 - ppm * 1e-6) - latency. Off by at most a few ms anywhere, where one offset
    # would leave 24 ms at each end.
    for file_sec in (5.0, 150.0, 300.0, 450.0, 590.0):
        want = file_sec * (1 - ppm * 1e-6) - 0.05
        assert clip.source_to_timeline(file_sec) == pytest.approx(want, abs=0.006)

    # The steady lanes stay steady though the drifting lane's pairs carry its slope.
    assert all(c.timing is None for c in ws.project.clips if c.track_id != "audra")

    placed = (clip.source_start, clip.source_end, clip.timeline_start, clip.timing)
    again = run_conversation_align(ws.project, defaults=load_defaults())
    kept = next(p for p in again.plans if p.track_id == "audra")
    assert kept.method in ("bleed_lag", "bleed_lag_kept")
    clip = _audra(ws)
    assert (clip.source_start, clip.source_end, clip.timeline_start, clip.timing) == placed


def test_a_steady_lane_gets_no_rate_and_a_drifting_clip_keeps_its_rate_when_moved(
    tmp_path: Path,
) -> None:
    steady = bh.workspace(
        tmp_path / "steady",
        bh.tracks(
            bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}},
            latency={"audra": 0.12},
            gated=("audra",),
        ),
    )
    run_conversation_align(steady.project, defaults=load_defaults())
    assert _audra(steady).timing is None

    # A clip that already carries the right rate, then lands 60 ms late: the move keeps it.
    ws = _drifting(tmp_path / "moved", 80.0)
    run_conversation_align(ws.project, defaults=load_defaults())
    clip = _audra(ws)
    rate = clip.timing
    assert isinstance(rate, ClipTiming)
    clip.timeline_start += 0.06
    ws.save()

    run_conversation_align(ws.project, defaults=load_defaults())

    clip = _audra(ws)
    assert clip.timing is not None
    assert clip.timing.drift_ppm == pytest.approx(rate.drift_ppm, abs=3.0)
    assert clip.source_to_timeline(300.0) == pytest.approx(300.0 * (1 - 80e-6) - 0.05, abs=0.006)


def test_every_clip_of_a_split_drifting_lane_goes_on_the_line(tmp_path: Path) -> None:
    # Three 200 s clips each drift only 16 ms, under the deadband; the lane drifts 48 ms.
    ws = _drifting(tmp_path, 80.0)
    defaults = load_defaults()
    whole = _audra(ws)
    first, rest = split_clip_at(whole, 200.0, defaults=defaults)
    middle, last = split_clip_at(rest, 400.0, defaults=defaults)
    ws.project.clips = [c for c in ws.project.clips if c.id != whole.id] + [first, middle, last]
    ws.save()

    run_conversation_align(ws.project, defaults=defaults)

    pieces = sorted(
        (c for c in ws.project.clips if c.track_id == "audra"), key=lambda c: c.timeline_start
    )
    assert len(pieces) == 3
    for clip in pieces:
        assert clip.timing is not None
        assert clip.timing.drift_ppm == pytest.approx(-80.0, abs=8.0)
        mid = (clip.source_start + clip.source_end) / 2
        for file_sec in (clip.source_start + 1.0, mid, clip.source_end - 1.0):
            want = file_sec * (1 - 80e-6) - 0.05
            assert clip.source_to_timeline(file_sec) == pytest.approx(want, abs=0.006)


def _recorders(tmp_path: Path, *, ppm: float) -> ProjectWorkspace:
    """Two independent recorders hearing both talkers, ``audra``'s started 4.5 s late."""
    audio = bh.recorders(latency_sec=4.5, ppm=ppm)
    return bh.workspace(tmp_path, audio, duration_sec=audio["audra"].size / bh.RATE)


@pytest.mark.parametrize("ppm", [0.0, 80.0, -80.0])
def test_two_recorders_started_seconds_apart_are_aligned_with_and_without_drift(
    tmp_path: Path, ppm: float
) -> None:
    """The late recorder's 4.5 s start offset is applied whether or not its clock drifts.

    A drifting pair's windows climb across the pair's span. Read as steps between plateaus
    the climb made the pair "drifting", dropped it from the solve, and left only the
    opposite pair, whose copy "arrives later" and so was only proposed (#5589).
    """
    ws = _recorders(tmp_path, ppm=ppm)

    result = run_conversation_align(ws.project, defaults=load_defaults())

    plan = next(p for p in result.plans if p.track_id == "audra")
    assert plan.method == "bleed_lag"
    clip = _audra(ws)
    for file_sec in (10.0, 500.0, 1000.0):
        want = file_sec * (1 - ppm * 1e-6) - 4.5
        assert clip.source_to_timeline(file_sec) == pytest.approx(want, abs=0.008)
    if ppm:
        assert clip.timing is not None and not clip.timing.steps
        assert clip.timing.drift_ppm == pytest.approx(-ppm, abs=8.0)
    else:
        assert clip.timing is None
    assert all(c.timing is None for c in ws.project.clips if c.track_id != "audra")


def test_a_loudspeaker_copy_is_only_proposed_whether_or_not_the_lane_drifts(
    tmp_path: Path,
) -> None:
    """A copy that arrives after the direct sound stays a proposal when the lane drifts too."""
    for ppm in (0.0, 80.0):
        audio = bh.tracks(bleed={"caleb": {"lana": 0.3}, "audra": {"lana": 0.3}})
        index = np.arange(audio["lana"].size)
        audio["lana"] = np.interp(index - ppm * 1e-6 * index, index, audio["lana"], left=0.0)
        ws = bh.workspace(tmp_path / f"ppm{ppm:g}", audio)

        result = run_conversation_align(ws.project, defaults=load_defaults())

        lana = next(p for p in result.plans if p.track_id == "lana")
        assert (lana.method, lana.offset_sec) == ("hold", 0.0)
        assert "lana: bleed lag" in result.summary() and "proposed" in result.summary()
        assert all(c.timing is None for c in ws.project.clips)


def _call(
    tmp_path: Path,
    *,
    ppm: float,
    steps: float = 0.0,
    lana_tail_sec: float = 0.0,
    caleb_ppm: float = 0.0,
    repeats: int = 3,
    steps_on: str = "audra",
    tail_on: str = "lana",
    seed: int = 21,
    gated: tuple[str, ...] = ("audra",),
) -> ProjectWorkspace:
    """A 26 minute three-way call: ``lana`` runs 145 ms late, ``audra`` (gated) 100 ms late.

    ``audra``'s clock runs ``ppm`` slow and her jitter buffer steps ``steps`` seconds at
    some pauses. Slowed, her file can be the longest, the one picked as the reference.
    ``lana`` keeps recording ``lana_tail_sec`` after the others.
    """
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": ppm, "caleb": caleb_ppm} if ppm or caleb_ppm else None,
        steps={steps_on: steps} if steps else None,
        gated=gated,
        tail_sec={tail_on: lana_tail_sec},
        repeats=repeats,
        seed=seed,
    )
    lengths = {name: samples.size / bh.RATE for name, samples in audio.items()}
    return bh.workspace(tmp_path, audio, duration_sec=lengths)


def _ungated_call(tmp_path: Path) -> ProjectWorkspace:
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": 80.0},
        steps={"audra": 0.2},
        tail_sec={"audra": 1.0},
        repeats=3,
        seed=7,
    )
    lengths = {name: samples.size / bh.RATE for name, samples in audio.items()}
    return bh.workspace(tmp_path, audio, duration_sec=lengths)


def _clip(ws: ProjectWorkspace, track_id: str) -> Clip:
    return next(c for c in ws.project.clips if c.track_id == track_id)


def test_a_drifting_reference_that_flags_no_lane_stays_the_reference(tmp_path: Path) -> None:
    ppm = 80.0
    ws = _call(tmp_path, ppm=ppm)

    result = run_conversation_align(ws.project, defaults=load_defaults())

    lengths = {t.id: t.media.duration_sec for t in ws.project.tracks if t.media}
    assert max(lengths, key=lambda track_id: lengths[track_id]) == "audra"
    assert result.reference_track_id == "audra"
    assert result.reference_note is None
    assert "drifting" not in result.summary()
    for track_id in ("caleb", "lana"):
        timing = _clip(ws, track_id).timing
        assert timing is not None and timing.drift_ppm == pytest.approx(ppm, abs=8.0)
    for file_sec in (10.0, 400.0, 760.0):
        caleb = _clip(ws, "caleb").source_to_timeline(file_sec)
        lana = _clip(ws, "lana").source_to_timeline(file_sec)
        assert lana is not None and caleb == pytest.approx(lana + 0.145, abs=0.01)


def _off(ws: ProjectWorkspace, **call: object) -> dict[str, float]:
    return {
        lane: am.share_off(errors)
        for lane, errors in am.truth_errors(ws, **{"repeats": 3, **call}).items()
    }


def test_a_lane_with_latency_steps_and_drift_gets_its_rate_and_its_steps(tmp_path: Path) -> None:
    """Steps and drift together (a call's jitter buffer on a slow clock) are both corrected."""
    ws = _call(tmp_path, ppm=80.0, steps=0.2, lana_tail_sec=0.25)

    result = run_conversation_align(ws.project, defaults=load_defaults())

    assert result.reference_track_id == "lana"
    plan = next(p for p in result.plans if p.track_id == "audra")
    assert plan.method == "bleed_lag"
    assert "clock drift" in (plan.detail or "") and "latency steps at" in (plan.detail or "")
    assert "not corrected" not in result.summary()
    audra = _audra(ws)
    assert audra.timing is not None and audra.timing.steps
    assert audra.timing.drift_ppm == pytest.approx(-80.0, abs=8.0)
    assert max(_off(ws, ppm={"audra": 80.0}).values()) < 0.01


@pytest.mark.parametrize(("caleb_ppm", "tail_sec"), [(-60.0, 0.0), (0.0, 0.5)])
def test_every_lane_lands_when_one_steps_and_others_drift(
    tmp_path: Path, caleb_ppm: float, tail_sec: float
) -> None:
    ws = _call(tmp_path, ppm=80.0, steps=0.2, caleb_ppm=caleb_ppm, lana_tail_sec=tail_sec)

    result = run_conversation_align(ws.project, defaults=load_defaults())

    assert result.reference_track_id == "lana"
    assert "not corrected" not in result.summary()
    assert ("set aside" in result.summary()) == (not tail_sec)
    assert max(_off(ws, ppm={"audra": 80.0, "caleb": caleb_ppm}).values()) < 0.01


def test_a_host_that_drifts_and_steps_stays_the_reference_and_no_lane_gets_its_note(
    tmp_path: Path,
) -> None:
    ws = _call(tmp_path, ppm=80.0, steps=0.2)
    next(t for t in ws.project.tracks if t.id == "audra").label = "Host"

    result = run_conversation_align(ws.project, defaults=load_defaults())

    assert result.reference_track_id == "audra"
    assert result.reference_note is None
    assert all(STEPS_NOT_CORRECTED not in (p.detail or "") for p in result.plans)
    assert "audra is the reference and its latency steps are not corrected" in result.summary()


def test_the_reference_swap_is_explained_and_dropped_when_it_would_flag_more_lanes(
    tmp_path: Path,
) -> None:
    ws = _ungated_call(tmp_path / "swap")
    result = run_conversation_align(ws.project, defaults=load_defaults())
    assert result.reference_track_id == "lana"
    assert "ref=lana" in result.summary()
    assert "audra drifts against every other track" in result.summary()
    clip = {c.track_id: c for c in ws.project.clips}
    for tau in (30.0, 300.0, 500.0):
        assert clip["caleb"].source_to_timeline(tau) == pytest.approx(
            clip["lana"].source_to_timeline(tau + 0.145), abs=0.003
        )

    rejected = _ungated_call(tmp_path / "rejected")
    with patch.object(
        conversation_align, "_flagged", lambda r: 1 + 2 * int(r.reference_track_id != "audra")
    ):
        kept, _finish = conversation_align._plan_with_steadier_reference(
            rejected.project, defaults=load_defaults()
        )
    assert kept.reference_track_id == "audra"
    assert kept.reference_note is None


def test_two_stepping_lanes_are_named_by_their_pair_not_one_of_them() -> None:
    def pair(source: str, mic: str, stepped: bool) -> PairLag:
        return PairLag(source, mic, 0.1, 20, 20, 0.005, 0.1, "consistent", stepped=stepped)

    solution = LatencySolution(
        "lana",
        DEFAULT_SETTINGS,
        (pair("audra", "caleb", True), pair("audra", "lana", False), pair("lana", "caleb", False)),
        (
            TrackLatency("lana", 0.0, "reference"),
            TrackLatency("audra", 0.1, "latency"),
            TrackLatency("caleb", 0.1, "latency"),
        ),
    )

    note = uncorrected_steps_note(solution, "lana", [])

    assert note is not None and "audra/caleb" in note and "lana" not in note


def _again(ws: ProjectWorkspace, runs: int = 3) -> list[AlignResult]:
    return [run_conversation_align(ws.project, defaults=load_defaults()) for _ in range(runs)]


def _maps(ws: ProjectWorkspace) -> list[tuple[str, float, float, float, object]]:
    return [
        (c.id, c.source_start, c.source_end, c.timeline_start, c.timing and c.timing.model_dump())
        for c in sorted(ws.project.clips, key=lambda c: c.id)
    ]


def test_a_lane_that_steps_without_drifting_is_left_as_it_always_was_on_every_rerun(
    tmp_path: Path,
) -> None:
    ws = _call(tmp_path, ppm=0.0, steps=0.2, lana_tail_sec=0.25)

    runs, placements = [], []
    for _ in range(3):
        runs.append(run_conversation_align(ws.project, defaults=load_defaults()))
        placements.append(_maps(ws))

    assert placements[1] == placements[0] and placements[2] == placements[0]
    assert {r.summary() for r in runs} == {runs[0].summary()}
    assert "not corrected" not in runs[0].summary() and "drifts" not in runs[0].summary()
    assert all(r.steps_note is None and r.reference_note is None for r in runs)
    assert all(not any(STEPS_NOT_CORRECTED in (p.detail or "") for p in r.plans) for r in runs)


def test_a_reference_that_steps_makes_way_for_a_steady_one_and_every_lane_lands(
    tmp_path: Path,
) -> None:
    ws = _call(tmp_path, ppm=0.0, steps=0.2, lana_tail_sec=1.0, tail_on="audra")

    for result in _again(ws):
        assert result.reference_track_id == "lana"
        assert "audra steps against every other track" in result.summary()
        assert max(_off(ws, ppm={}).values()) < 0.01


def test_a_reference_with_steps_and_no_real_trend_moves_nothing_on_rerun(tmp_path: Path) -> None:
    ws = _call(tmp_path, ppm=0.0, steps=0.2, lana_tail_sec=1.0, steps_on="lana")

    runs = _again(ws)

    assert {r.reference_track_id for r in runs} == {"lana"}
    placed = {r.summary() for r in runs}
    assert len(placed) == 1 and "not corrected" not in placed.pop()
    moved = [next(p.offset_sec for p in r.plans if p.track_id == "audra") for r in runs]
    assert moved == pytest.approx([moved[0]] * 3, abs=1e-6)


@pytest.mark.parametrize(
    ("seed", "tail_sec", "gated"), [(21, 0.0, ("audra",)), (7, 1.0, ("audra",)), (3, 1.0, ())]
)
def test_a_longest_file_that_drifts_with_small_steps_is_corrected(
    tmp_path: Path, seed: int, tail_sec: float, gated: tuple[str, ...]
) -> None:
    ws = _call(
        tmp_path,
        ppm=80.0,
        steps=0.06,
        lana_tail_sec=tail_sec,
        tail_on="audra",
        seed=seed,
        gated=gated,
    )

    for result in _again(ws, runs=2):
        assert result.reference_track_id == "lana"
        assert "not corrected" not in result.summary()
        off = _off(ws, ppm={"audra": 80.0}, steps={"audra": 0.06}, seed=seed)
        assert max(off.values()) < 0.01


def test_a_longest_file_that_drifts_with_small_steps_is_named_when_only_proposals_are_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every mic open, lanes only proposed and no lane clocks, no clock rate gets written."""
    monkeypatch.setattr(align_lane_clock, "session_clock", lambda *_args, **_kwargs: None)
    ws = _call(
        tmp_path,
        ppm=80.0,
        steps=0.06,
        lana_tail_sec=1.0,
        tail_on="audra",
        repeats=5,
        seed=3,
        gated=(),
    )

    runs = _again(ws, runs=2)

    assert runs[0].reference_track_id == "audra"
    assert all(c.timing is None for c in ws.project.clips)
    for result in runs:
        summary = result.summary()
        assert "clock drift not corrected: audra (audra.wav)" in summary
        assert "or more" not in summary
        assert summary.index("run align again first") < summary.index("nudge clips")
        assert "replace that file" in summary
        assert "caleb (caleb.wav)" not in summary and "lana (lana.wav)" not in summary


@pytest.mark.parametrize("seed", [21, 7])
@pytest.mark.parametrize(("ppm", "steps"), [(0.0, 0.0), (0.0, 0.06), (80.0, 0.0)])
def test_a_healthy_or_corrected_call_is_not_told_about_clock_drift(
    tmp_path: Path, seed: int, ppm: float, steps: float
) -> None:
    ws = _call(tmp_path, ppm=ppm, steps=steps, lana_tail_sec=1.0, tail_on="audra", seed=seed)

    for result in _again(ws, runs=2):
        assert "clock drift not corrected" not in result.summary()


_LATE = {"caleb": 0.0, "audra": 0.1, "lana": 0.145}


def _sized(tmp_path: Path, audio: dict[str, np.ndarray]) -> ProjectWorkspace:
    lengths = {name: samples.size / bh.RATE for name, samples in audio.items()}
    return bh.workspace(tmp_path, audio, duration_sec=lengths)


def _pinned_lane_call(tmp_path: Path) -> ProjectWorkspace:
    audio = bh.call(latency=_LATE, steps={"audra": 0.2}, gated=("audra",), repeats=1)
    ws = _sized(tmp_path, audio)
    ws.project.tracks[0].label = "Host"
    pin = SpeakerIngestAlignment(
        session_start_in_file_sec=0.0, content_align_sec=0.0, align_method="manual"
    )
    ws.project.meta.ingest_alignment = {"Lana": pin}
    return ws


def _unreached_lane_call(tmp_path: Path) -> ProjectWorkspace:
    audio = bh.call(latency=_LATE, ppm={"audra": -80.0}, steps={"audra": 0.2}, repeats=2)
    audio["zed"] = np.resize(bh.voices(22)["lana"], audio["caleb"].size)
    ws = _sized(tmp_path, audio)
    ws.project.tracks[0].label = "Host"
    return ws


@pytest.mark.parametrize(
    ("build", "plans"),
    [(_pinned_lane_call, 1), (_unreached_lane_call, 1), (_ungated_call, 2)],
    ids=["a-pinned-lane", "an-unreached-lane", "a-trial-reference"],
)
def test_a_kept_reference_places_as_a_fresh_plan_does_without_planning_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[Path], ProjectWorkspace],
    plans: int,
) -> None:
    ws = build(tmp_path)
    plan = conversation_align.plan_conversation_alignment
    place = align_lane_clock.place_on_clock
    planned: list[str] = []
    placed: list[tuple[AlignResult, AlignResult]] = []

    def counted(project, **kwargs):
        result = plan(project, **kwargs)
        planned.append(result.reference_track_id)
        return result

    def both(project, result, clock, settings) -> None:
        fresh = plan(
            project,
            defaults=load_defaults(),
            reference_id=clock.reference,
            clocked=clock.lanes.keys(),
        )
        place(project, fresh, clock, settings)
        place(project, result, clock, settings)
        placed.append((deepcopy(result), fresh))

    monkeypatch.setattr(conversation_align, "plan_conversation_alignment", counted)
    monkeypatch.setattr(align_lane_clock, "place_on_clock", both)

    run_conversation_align(ws.project, defaults=load_defaults())

    [(kept, fresh)] = placed
    assert len(planned) == plans
    assert planned[-1] == kept.reference_track_id
    for field in (
        "reference_track_id",
        "plans",
        "latency",
        "lag_segments",
        "reference_note",
        "steps_note",
    ):
        assert getattr(kept, field) == getattr(fresh, field), field

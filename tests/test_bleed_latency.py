"""Per-track recording latency from bleed (#1037): measure pairs, solve, align, undo."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_acoustic import AcousticOffset
from podcast_mcp.edits.align_plan import AlignResult
from podcast_mcp.edits.conversation_align import plan_conversation_alignment, run_conversation_align
from podcast_mcp.edits.split_align import equal_duration_dialogue
from podcast_mcp.engines.bleed_latency import TrackLatency, measure_bleed_latency
from podcast_mcp.models import (
    SpeakerIngestAlignment,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.history import HistoryService
from podcast_mcp.services.pipeline.service import PipelineService


def _solve(tracks: dict[str, np.ndarray]):
    return measure_bleed_latency(bh.levels(tracks), "caleb", references=bh.references(tracks))


def _summary(solution) -> dict[str, tuple[float | None, str, str]]:
    return {
        t.track_id: (
            None if t.latency_sec is None else round(t.latency_sec, 2),
            t.reason,
            t.decision,
        )
        for t in solution.tracks
    }


def test_late_track_recovered_from_its_bleed_on_two_mics() -> None:
    tracks = bh.tracks(
        bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}},
        latency={"audra": 0.12},
        gated=("audra",),
    )

    solution = measure_bleed_latency(bh.levels(tracks), "caleb", references=bh.references(tracks))

    assert _summary(solution) == {
        "caleb": (0.0, "reference", "keep"),
        "audra": (0.12, "latency", "apply"),
        "lana": (0.0, "aligned", "keep"),
    }
    # No pair drifts, so no lane gets a rate or a drift line.
    assert all(t.latency_at_zero_sec is None for t in solution.tracks)
    assert all(t.line_rate_sec_per_sec is None for t in solution.tracks)
    consistent = {
        (p.source_track_id, p.mic_track_id): round(p.lag_sec or 0.0, 2)
        for p in solution.pairs
        if p.reason == "consistent"
    }
    assert consistent == {("audra", "caleb"): 0.12, ("audra", "lana"): 0.12}


def test_conflicting_pairs_flag_the_track_instead_of_shifting_it() -> None:
    # Audra's copy reaches Caleb's mic 300 ms late (a loudspeaker loop), while Caleb's
    # copy on Audra's mic is on time: no single latency explains both pairs.
    tracks = bh.tracks(bleed={"caleb": {"audra": 0.3}, "audra": {"caleb": 0.0}})

    solution = measure_bleed_latency(bh.levels(tracks), "caleb", references=bh.references(tracks))

    assert _summary(solution) == {
        "caleb": (0.0, "conflict", "flag"),
        "audra": (-0.15, "conflict", "flag"),
        "lana": (None, "no_bleed_evidence", "keep"),
    }
    residuals = sorted(round(p.residual_sec, 2) for p in solution.pairs if p.residual_sec)
    assert residuals == [-0.15, -0.15]


def test_drifting_lag_is_flagged_not_solved() -> None:
    tracks = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    # Audra's clock runs slow: her lag grows from 20 ms to 140 ms across the episode.
    index = np.arange(tracks["audra"].size)
    late = (0.02 + 0.12 * index / index.size) * bh.RATE
    tracks["audra"] = np.interp(index - late, index, tracks["audra"], left=0.0)

    solution = measure_bleed_latency(bh.levels(tracks), "caleb", references=bh.references(tracks))

    assert _summary(solution) == {
        "caleb": (0.0, "reference", "keep"),
        "audra": (None, "drifting", "flag"),
        "lana": (None, "no_bleed_evidence", "keep"),
    }
    drift = next(p for p in solution.pairs if p.reason == "drifting")
    assert (drift.source_track_id, drift.mic_track_id) == ("audra", "caleb")


def test_copy_whose_delay_jumps_between_windows_is_scattered() -> None:
    tracks = bh.tracks(bleed={}, gated=("audra",))
    voices = bh.voices()
    window = round(30.0 * bh.RATE)
    for i, delay in enumerate((0.0, 0.3, 0.1, 0.4, 0.2, 0.0, 0.3, 0.1)):
        part = slice(i * window, (i + 1) * window)
        tracks["caleb"][part] += 0.1 * bh.delay(voices["audra"], delay)[part]

    solution = measure_bleed_latency(bh.levels(tracks), "caleb", references=bh.references(tracks))

    pair = next(
        p for p in solution.pairs if p.source_track_id == "audra" and p.mic_track_id == "caleb"
    )
    assert (pair.reason, pair.lag_sec) == ("scattered", None)
    assert solution.track("audra") == TrackLatency("audra", None, "no_bleed_evidence")


def test_loudspeaker_loop_on_one_pair_is_proposed_never_applied() -> None:
    # Lana is on time; her voice reaches Caleb's room mic through a loudspeaker 300 ms
    # later. A copy that arrives after the direct sound does not prove latency.
    outcomes = [
        _summary(_solve(bh.tracks(bleed={"caleb": {"lana": 0.3}}, seed=seed)))["lana"]
        for seed in range(20)
    ]

    assert outcomes == [(-0.3, "copy_later", "propose")] * 20


def test_copy_later_on_every_mic_is_still_only_proposed() -> None:
    # A remote voice played into two rooms arrives late on both mics by the same delay,
    # so agreeing pairs cannot tell a loudspeaker from latency.
    solution = _solve(bh.tracks(bleed={"caleb": {"lana": 0.3}, "audra": {"lana": 0.3}}))

    lana = solution.track("lana")
    assert lana is not None
    assert (round(lana.latency_sec or 0.0, 2), lana.reason, lana.decision, lana.pairs) == (
        -0.3,
        "copy_later",
        "propose",
        2,
    )


def test_no_bleed_abstains() -> None:
    solution = _solve(bh.tracks(bleed={}, gated=bh.SPEAKERS))

    assert _summary(solution) == {
        "caleb": (0.0, "reference", "keep"),
        "audra": (None, "no_bleed_evidence", "keep"),
        "lana": (None, "no_bleed_evidence", "keep"),
    }
    assert {p.reason for p in solution.pairs} == {"no_bleed"}


@pytest.fixture
def late_audra(tmp_path: Path) -> ProjectWorkspace:
    return bh.workspace(
        tmp_path,
        bh.tracks(
            bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}},
            latency={"audra": 0.12},
            gated=("audra",),
        ),
    )


def test_align_tracks_shifts_a_held_late_track_and_undo_restores(
    late_audra: ProjectWorkspace,
) -> None:
    """Equal-length files hold at identity, but the bleed check still runs on them: a
    guest whose recording started late is moved off the hold, not left at 0 (#5589 item 3)."""
    assert equal_duration_dialogue(late_audra.project) is not None

    PipelineService(late_audra).run(only_step="align_tracks", unattended=True)

    artifact = json.loads(
        (late_audra.project.artifacts_dir() / "alignment" / "conversation_align.json").read_text()
    )
    plans = {p["track_id"]: (p["method"], round(p["offset_sec"], 2)) for p in artifact["plans"]}
    assert plans == {
        "caleb": ("reference", 0.0),
        "audra": ("bleed_lag", -0.12),
        "lana": ("hold", 0.0),
    }
    audra = next(p for p in artifact["plans"] if p["track_id"] == "audra")
    assert "instead of hold: every dialogue stem has the same file duration" in audra["detail"]
    assert bh.geometry(late_audra, "audra") == (0.12, 240.0, 0.0)
    assert bh.geometry(late_audra, "lana") == (0.0, 240.0, 0.0)

    labels = [entry.label for entry in late_audra.project.history.entries]
    HistoryService(late_audra).goto(labels.index("before pipeline run"))

    assert bh.geometry(late_audra, "audra") == (0.0, 240.0, 0.0)


def test_rerun_measures_at_the_aligned_placement_and_keeps_it(
    late_audra: ProjectWorkspace,
) -> None:
    PipelineService(late_audra).run(only_step="align_tracks", unattended=True)
    labels = [entry.label for entry in late_audra.project.history.entries]
    PipelineService(late_audra).run(only_step="align_tracks", unattended=True)

    assert bh.geometry(late_audra, "audra") == (0.12, 240.0, 0.0)
    assert late_audra.project.meta.ingest_alignment is not None
    assert late_audra.project.meta.ingest_alignment["Audra"].align_method == "bleed_lag"
    assert [entry.label for entry in late_audra.project.history.entries] == labels
    latency = json.loads(
        (late_audra.project.artifacts_dir() / "alignment" / "conversation_align.json").read_text()
    )["bleed_latency"]
    assert {t["track_id"]: t["reason"] for t in latency["tracks"]} == {
        "caleb": "reference",
        "audra": "aligned",
        "lana": "aligned",
    }


def test_manifest_pin_keeps_placement_and_proposes_the_shift(
    late_audra: ProjectWorkspace,
) -> None:
    late_audra.project.meta.ingest_alignment = {
        "Audra": SpeakerIngestAlignment(
            session_start_in_file_sec=0.0, content_align_sec=0.0, align_method="manual"
        )
    }

    result = plan_conversation_alignment(late_audra.project, defaults=load_defaults())

    audra = next(p for p in result.plans if p.track_id == "audra")
    assert (audra.method, audra.offset_sec, round(audra.candidate_offset_sec or 0.0, 2)) == (
        "manual",
        0.0,
        -0.12,
    )
    assert "audra: bleed lag -0.12s proposed" in result.summary()


def _align(ws: ProjectWorkspace) -> AlignResult:
    """The whole step, lane clocks included: a flag the first plan sets has to survive them."""
    with write_grant(WriteGrantKind.DISPATCHER):
        return run_conversation_align(ws.project, defaults=load_defaults())


def test_conflicting_pairs_leave_placement_and_flag_it(tmp_path: Path) -> None:
    ws = bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.3}, "audra": {"caleb": 0.0}}))

    result = _align(ws)

    audra = next(p for p in result.plans if p.track_id == "audra")
    assert (audra.method, audra.offset_sec) == ("hold", 0.0)
    assert "bleed lag pairs conflict: audra" in result.summary()
    assert bh.geometry(ws, "audra") == (0.0, 240.0, 0.0)


def test_loudspeaker_loop_keeps_placement_and_proposes_even_on_realign(tmp_path: Path) -> None:
    ws = bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"lana": 0.15}}))

    result = _align(ws)
    PipelineService(ws).run(
        only_step="align_tracks", unattended=True, config={"align": {"realign": True}}
    )

    lana = next(p for p in result.plans if p.track_id == "lana")
    assert (lana.method, lana.offset_sec, round(lana.candidate_offset_sec or 0.0, 2)) == (
        "hold",
        0.0,
        0.15,
    )
    assert (
        "lana: bleed lag +0.15s proposed (a copy arrives 150 ms after the direct sound on 1 pair"
        in result.summary()
    )
    assert bh.geometry(ws, "lana") == (0.0, 240.0, 0.0)


_PHRASES = ("one two three", "four five six", "seven eight nine", "ten eleven twelve")


def _words(shift: float) -> list[TranscriptWord]:
    return [
        TranscriptWord(text=word, start=start, end=start + 0.25, confidence=0.9)
        for i, phrase in enumerate(_PHRASES)
        for j, word in enumerate(phrase.split())
        for start in (10.0 * (i + 1) + 0.3 * j + shift,)
    ]


@pytest.mark.parametrize("first_realign", [False, True])
def test_realign_lands_on_the_latency_and_then_makes_no_move(
    late_audra: ProjectWorkspace, first_realign: bool
) -> None:
    # The re-scored placement lands 44 ms early and off the 5 ms envelope grid, like the
    # lab's -182 ms waveform match. Seen from where Audra sits, her direct track trails
    # her copy, so the bleed solve corrects the overshoot; after that nothing moves.
    late_audra.project.transcripts.append(Transcript(track_id="caleb", words=_words(0.0)))
    late_audra.project.transcripts.append(Transcript(track_id="audra", words=_words(0.1637)))
    rescored = {
        "align": {"realign": True, "min_bleed_matches": 2},
        "_align_acoustic_fn": lambda _ref, _src: AcousticOffset(
            -0.1637, peak=0.2, n_windows=5, detail="stub waveform match"
        ),
    }

    run_conversation_align(
        late_audra.project, defaults=rescored if first_realign else load_defaults()
    )
    aligned = bh.geometry(late_audra, "audra")
    run_conversation_align(late_audra.project, defaults=rescored)
    once = bh.geometry(late_audra, "audra")
    again = run_conversation_align(late_audra.project, defaults=rescored)

    assert (aligned, once, bh.geometry(late_audra, "audra")) == ((0.12, 240.0, 0.0),) * 3
    assert "1 moved (audra:-0.12s/bleed_lag)" in again.summary()
    assert "kept lana (bleed lag inside the deadband; not moved)" in again.summary()


def test_align_settings_override_tolerance_and_deadband(tmp_path: Path) -> None:
    late = bh.workspace(
        tmp_path / "late",
        bh.tracks(
            bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}},
            latency={"audra": 0.12},
            gated=("audra",),
        ),
    )
    looped = bh.workspace(
        tmp_path / "loop", bh.tracks(bleed={"caleb": {"audra": 0.3}, "audra": {"caleb": 0.0}})
    )

    def audra(ws: ProjectWorkspace, align: dict[str, float]) -> tuple[str, float, str | None]:
        untouched = ws.project.model_copy(deep=True)
        with write_grant(WriteGrantKind.DISPATCHER):
            result = run_conversation_align(untouched, defaults={"align": align})
        plan = next(p for p in result.plans if p.track_id == "audra")
        found = result.latency.track("audra") if result.latency else None
        return plan.method, round(plan.offset_sec, 2), found.reason if found else None

    assert audra(late, {}) == ("bleed_lag", -0.12, "latency")
    assert audra(late, {"bleed_lag_deadband_sec": 0.15}) == ("hold", 0.0, "aligned")
    assert audra(looped, {}) == ("hold", 0.0, "conflict")
    assert audra(looped, {"bleed_lag_tolerance_sec": 0.2}) == ("hold", 0.0, "aligned")


def test_clean_linear_clock_drift_above_40ms_is_modeled_and_solved() -> None:
    """Clean oscillator drift > 40 ms (250 ppm -> 60 ms across 240 s) solves instead of flagging."""
    tracks = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    index = np.arange(tracks["audra"].size)
    # 250 ppm crystal drift: lag grows linearly from 60 ms to 120 ms (+60 ms > 40 ms tolerance).
    late = (0.06 + 0.06 * index / index.size) * bh.RATE
    tracks["audra"] = np.interp(index - late, index, tracks["audra"], left=0.0)

    solution = measure_bleed_latency(bh.levels(tracks), "caleb", references=bh.references(tracks))

    audra = solution.track("audra")
    assert audra is not None
    assert audra.reason == "latency"
    assert audra.decision == "apply"
    assert audra.latency_sec == pytest.approx(0.09, abs=0.015)
    assert audra.drift_rate_sec_per_sec is not None
    assert audra.drift_rate_sec_per_sec == pytest.approx(250e-6, abs=60e-6)
    # The line holds at every second, so its value at second 0 is the latency at the start.
    assert audra.latency_at_zero_sec == pytest.approx(0.06, abs=0.01)
    assert audra.line_rate_sec_per_sec == pytest.approx(250e-6, abs=60e-6)
    pair = next(
        p for p in solution.pairs if p.source_track_id == "audra" and p.mic_track_id == "caleb"
    )
    assert pair.reason == "consistent"
    assert pair.trend_sec is not None and pair.trend_sec > 0.04


def test_theil_sen_and_step_runs_resist_outlier_jitter_above_20ms() -> None:
    """Transient > 20 ms jitter must not shatter runs into 1-point runs or zero out drift."""
    from podcast_mcp.engines.bleed_latency import _step_runs, _theil_sen

    times = np.arange(0.0, 600.0, 30.0)
    # 150 ppm linear drift (+90 ms over 600 s) with alternating +-25 ms jitter (> 20 ms deadband).
    jitter = np.where(np.arange(times.size) % 2 == 0, -0.025, 0.025)
    lags = 0.05 + 150e-6 * times + jitter

    runs = _step_runs(lags, deadband_sec=0.02)
    assert int(runs[-1]) == 0
    slope = _theil_sen(times, lags, runs)
    assert slope == pytest.approx(150e-6, abs=30e-6)

    # A sustained step between two flat plateaus still splits cleanly into two runs (#1090).
    stepped = np.array([0.12, 0.12, 0.12, 0.20, 0.20, 0.20])
    assert _step_runs(stepped, deadband_sec=0.02).tolist() == [0, 0, 0, 1, 1, 1]


def test_align_tracks_recovers_held_equal_length_lane_beyond_500ms(tmp_path: Path) -> None:
    """Equal-length stems staggered > 500 ms (past MAX_LAG_SEC) are shifted by align_tracks
    without requiring realign, and re-runs hold the aligned placement (#5589)."""
    ws = bh.workspace(
        tmp_path / "late_1250ms",
        bh.tracks(
            bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}},
            latency={"audra": 1.25},
            gated=("audra",),
        ),
    )

    first = run_conversation_align(ws.project, defaults=load_defaults())
    audra = next(p for p in first.plans if p.track_id == "audra")
    assert audra.method == "bleed_lag"
    assert audra.offset_sec == pytest.approx(-1.25, abs=0.015)
    src_start, _src_end, tl_start = bh.geometry(ws, "audra")
    assert (tl_start, round(src_start, 2)) == (0.0, 1.25)

    again = run_conversation_align(ws.project, defaults=load_defaults())
    audra_again = next(p for p in again.plans if p.track_id == "audra")
    assert audra_again.method == "bleed_lag"
    assert audra_again.offset_sec == pytest.approx(-1.25, abs=0.015)
    assert bh.geometry(ws, "audra") == (src_start, _src_end, tl_start)


def test_coarse_bleed_lag_is_gain_invariant_and_respects_copy_direction() -> None:
    """Coarse > 500 ms bleed search stays gain-invariant at -12/-24 dB, recovers negative lags
    when bidirectional pairs agree, and only proposes a copy_later lag at +1.25 s."""
    base = bh.tracks(
        bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}},
        latency={"audra": 1.25},
        gated=("audra",),
    )
    expected = _summary(
        measure_bleed_latency(bh.levels(base), "caleb", references=bh.references(base))
    )
    assert expected["audra"] == (1.25, "latency", "apply")

    for gain_db in (-12.0, -24.0):
        scale = 10 ** (gain_db / 20.0)
        scaled = {**base, "audra": base["audra"] * scale, "caleb": base["caleb"] * scale}
        got = _summary(
            measure_bleed_latency(bh.levels(scaled), "caleb", references=bh.references(scaled))
        )
        assert got == expected

    # Bidirectional negative lag: Audra's track starts 0.85 s early relative to Caleb & Lana.
    neg_tracks = bh.tracks(
        bleed={"caleb": {"audra": 0.0}, "audra": {"caleb": 0.0}},
        latency={"caleb": 0.85, "lana": 0.85},
    )
    neg_sol = _summary(
        measure_bleed_latency(bh.levels(neg_tracks), "caleb", references=bh.references(neg_tracks))
    )
    assert neg_sol["audra"] == (-0.85, "latency", "apply")

    # One-way copy arriving 1.25 s after direct voice (loudspeaker loop): propose, never apply.
    loop_tracks = bh.tracks(bleed={"caleb": {"lana": 1.25}}, gated=())
    loop_sol = _summary(
        measure_bleed_latency(
            bh.levels(loop_tracks), "caleb", references=bh.references(loop_tracks)
        )
    )
    assert loop_sol["lana"] == (-1.25, "copy_later", "propose")


def test_coarse_bleed_search_rejects_uncorrelated_and_wrong_syllable_peaks() -> None:
    """Uncorrelated tracks and sparse +380..+500 ms syllable coincidences stay no_bleed."""
    clean = bh.tracks(bleed={}, gated=("audra",))
    clean_sol = _summary(
        measure_bleed_latency(bh.levels(clean), "caleb", references=bh.references(clean))
    )
    assert clean_sol["audra"] == (None, "no_bleed_evidence", "keep")
    assert clean_sol["lana"] == (None, "no_bleed_evidence", "keep")

    # Two isolated windows with +420 ms wrong-syllable bleed must not pass settlement.
    sparse = bh.tracks(bleed={}, gated=("audra",))
    voices = bh.voices()
    win = round(30.0 * bh.RATE)
    delayed = bh.delay(voices["audra"], 0.42)
    for k in (1, 4):
        s = slice(k * win, (k + 1) * win)
        sparse["caleb"][s] += 0.1 * delayed[s]
    sparse_sol = _summary(
        measure_bleed_latency(bh.levels(sparse), "caleb", references=bh.references(sparse))
    )
    assert sparse_sol["audra"] == (None, "no_bleed_evidence", "keep")

    # Coarse-range split: 3 windows at +1.25s and 3 windows at +1.67s (+420 ms wrong-syllable
    # gap past tolerance) must fail settlement after coarse proposes +1.25s.
    split = bh.tracks(bleed={}, gated=("audra",))
    delayed_a = bh.delay(voices["audra"], 1.25)
    delayed_b = bh.delay(voices["audra"], 1.67)
    for k in (0, 2, 4):
        s = slice(k * win, (k + 1) * win)
        split["caleb"][s] += 0.1 * delayed_a[s]
    for k in (1, 3, 5):
        s = slice(k * win, (k + 1) * win)
        split["caleb"][s] += 0.1 * delayed_b[s]
    split_sol = _summary(
        measure_bleed_latency(bh.levels(split), "caleb", references=bh.references(split))
    )
    assert split_sol["audra"] == (None, "no_bleed_evidence", "keep")


def test_coarse_bleed_search_handles_elevated_floor_when_mic_softer_than_source() -> None:
    """When mic_over_source_db < 0 and room noise + bleed raise mc above -DOMINANCE_DB, the
    relaxed ceiling still discovers the >500 ms lag and passes fine validation (#5589)."""
    rng = np.random.default_rng(7)
    voices = bh.voices(seed=7)
    total = voices["caleb"].size
    tracks = {
        "caleb": voices["caleb"] + 0.25 * voices["audra"] + 0.06 * rng.standard_normal(total),
        "lana": voices["lana"] + 0.25 * voices["audra"] + 0.06 * rng.standard_normal(total),
        "audra": bh.delay(voices["audra"], 1.25),
    }

    sol = measure_bleed_latency(bh.levels(tracks), "caleb", references=bh.references(tracks))
    audra = sol.track("audra")
    assert audra is not None
    assert (audra.reason, audra.decision) == ("latency", "apply")
    assert audra.latency_sec == pytest.approx(1.25, abs=0.015)


def test_drift_levels_read_a_noisy_drift_as_one_level_and_a_stalling_buffer_as_two() -> None:
    """A pair's windows on a drift line are labelled by plateau, whatever order they come in (#5589)."""
    from podcast_mcp.engines.bleed_latency import _drift_levels

    times = np.arange(36) * 30.0
    drifting = 4.5 + 80e-6 * times
    for dip in (14, 22, 30):
        drifting[dip : dip + 2] -= (0.020, 0.008)
    found = _drift_levels(times, drifting, deadband_sec=0.02)
    assert found is not None
    labels, rate = found
    assert labels.max() == 0
    assert rate == pytest.approx(80e-6, abs=15e-6)

    stalled = drifting + 0.2 * np.isin(np.arange(36) // 4, (1, 2, 5, 7))
    labels, rate = _drift_levels(times, stalled, deadband_sec=0.02) or (np.zeros(0), 0.0)
    assert labels.max() == 1
    assert rate == pytest.approx(80e-6, abs=15e-6)

    rng = np.random.default_rng(5)
    assert _drift_levels(times, 4.5 + rng.uniform(-0.3, 0.3, 36), deadband_sec=0.02) is None

"""``percentile_linear`` equals ``np.percentile`` bit for bit, and its call sites still agree.

The detectors reduce tiny arrays of frame levels with ``np.percentile`` tens of thousands
of times per proposal; ``util.dsp.percentile_linear`` skips numpy's per-call argument
handling. These tests pin it to numpy's ``linear`` method (a numpy release that changes the
lerp fails the fuzz here), exercise every fallback, and keep the swapped call sites and the
lazy ``settled`` in ``_without_bleed_tails`` identical to the eager code they replaced.
"""

from __future__ import annotations

import hashlib
import json
import warnings
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import acoustic_gap, speech_energy_frames
from podcast_mcp.edits.speech_energy_frames import (
    _OWN_ROOM_PERCENTILE,
    _TAIL_DECAY_PER_FRAME,
    _without_bleed_tails,
)
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.engines import level_profile
from podcast_mcp.engines.level_profile import (
    LEVEL_FRAME_SEC,
    VOICE_FLOOR_OVER_ROOM_DB,
    profile_from_levels,
    room_floor_db,
    speech_level_db,
)
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util import dsp
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, bool_runs, percentile_linear

_QUANTILES = (
    0,
    100,
    0.0001,
    99.9999,
    12.5,
    50,
    10.0,
    25.0,
    20.0,
    90.0,
    99.0,
    33.3,
    0.5,
    _OWN_ROOM_PERCENTILE,
    level_profile._ROOM_PERCENTILE,
    level_profile._SPEECH_PERCENTILE,
    level_profile._LOUD_PERCENTILE,
    acoustic_gap._NOISE_PERCENTILE,
)
_DTYPES = (np.float32, np.float64)


class _Subclass(np.ndarray):
    """An ndarray subclass: numpy may treat it specially, so the fast path leaves it alone."""


def _same(got: Any, expected: Any) -> bool:
    """Same scalar type and the same bytes (two NaNs count as the same)."""
    if type(got) is not type(expected):
        return False
    if np.isnan(got) and np.isnan(expected):
        return True
    return bool(got.tobytes() == expected.tobytes())


def _numpy_percentile(values: np.ndarray, q: float, **kwargs: Any) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.percentile(values, q, **kwargs)


def _ours(values: np.ndarray, q: float, **kwargs: Any) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return percentile_linear(values, q, **kwargs)


def _arrays(rng: np.random.Generator, size: int, dtype: Any) -> list[np.ndarray]:
    """Level-like arrays: noisy dB, heavy ties, constant, floors and infinities."""
    noisy = rng.normal(-40.0, 15.0, size)
    floored = np.where(rng.random(size) < 0.3, DIGITAL_SILENCE_DB, noisy)
    infinite = np.where(rng.random(size) < 0.2, -np.inf, noisy)
    ties = np.round(noisy / 10.0) * 10.0
    kinds = [noisy, floored, infinite, ties, np.full(size, -61.25), rng.uniform(-1e-30, 1e30, size)]
    if size > 2:
        kinds.append(np.concatenate(([np.inf], noisy[1:])))
        kinds.append(np.full(size, -np.inf))
    return [kind.astype(dtype) for kind in kinds]


def test_percentile_linear_matches_numpy_bit_for_bit() -> None:
    rng = np.random.default_rng(20260112)
    sizes = [*range(1, 201), 1000, 4097, 30000]
    checked = 0
    for size in sizes:
        for dtype in _DTYPES:
            for values in _arrays(rng, size, dtype):
                for q in _QUANTILES:
                    got, expected = _ours(values, q), _numpy_percentile(values, q)
                    assert _same(got, expected), (size, dtype, q, got, expected)
                    checked += 1
    assert checked > 10_000


def test_percentile_linear_keeps_the_input_dtype_for_float_q() -> None:
    for dtype in _DTYPES:
        values = np.linspace(-80.0, -10.0, 17).astype(dtype)
        assert type(percentile_linear(values, 37.5)) is dtype
        assert type(percentile_linear(values, 40)) is dtype  # an int q is as weak as a float


def test_percentile_linear_lerp_branches_both_differ_from_each_other() -> None:
    """The fuzz must reach inputs where numpy's two lerp forms disagree, or it proves little.

    Numpy switches to ``b - (b - a) * (1 - t)`` once ``t >= 0.5``. If a release dropped
    the switch, ``percentile_linear`` would still agree with the old form but not with
    numpy, and this search would still find the gaps that make the fuzz notice.
    """
    rng = np.random.default_rng(7)
    differing = 0
    for _ in range(2000):
        a, b = np.sort(rng.normal(-40.0, 15.0, 2).astype(np.float32))
        values = np.array([a, b], dtype=np.float32)
        for q in (60.0, 75.0, 90.0, 99.0):
            weight = (len(values) - 1) * (q / 100)
            forward = a + (b - a) * weight
            backward = b - (b - a) * (1 - weight)
            if forward != backward:
                differing += 1
            assert _same(_ours(values, q), _numpy_percentile(values, q))
    assert differing > 100


def test_percentile_linear_ties_and_extremes_match_numpy() -> None:
    constant = np.full(9, -45.5, dtype=np.float32)
    assert _same(percentile_linear(constant, 25.0), np.percentile(constant, 25.0))
    silent = np.full(6, DIGITAL_SILENCE_DB, dtype=np.float64)
    assert _same(percentile_linear(silent, 10.0), np.percentile(silent, 10.0))
    mixed = np.array([-np.inf, -np.inf, DIGITAL_SILENCE_DB, -30.0], dtype=np.float64)
    for q in _QUANTILES:
        assert _same(_ours(mixed, q), _numpy_percentile(mixed, q)), q


@pytest.mark.parametrize("overwrite_input", [False, True])
def test_percentile_linear_overwrite_input_contract(overwrite_input: bool) -> None:
    rng = np.random.default_rng(3)
    values = rng.normal(-40.0, 10.0, 301).astype(np.float32)
    original = values.copy()
    got = percentile_linear(values, 90.0, overwrite_input=overwrite_input)
    assert _same(got, np.percentile(original, 90.0))
    if overwrite_input:
        assert sorted(values.tolist()) == sorted(original.tolist())
    else:
        assert np.array_equal(values, original)


def _spy_numpy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []
    real = np.percentile

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(dsp.np, "percentile", spy)
    return calls


@pytest.mark.parametrize(
    "values",
    [
        np.array([], dtype=np.float64),
        np.arange(12, dtype=np.float64).reshape(3, 4),
        np.arange(10, dtype=np.int64),
        np.arange(10, dtype=np.float16),
        np.array([-3.0, np.nan, -1.0, -2.0]),
        np.array([-3.0, -1.0, -2.0], dtype=np.dtype(">f8")),
        np.arange(5.0).view(_Subclass),
    ],
    ids=["empty", "2d", "int", "float16", "nan", "big-endian", "subclass"],
)
def test_percentile_linear_falls_back_to_numpy(
    values: np.ndarray, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        expected = _numpy_percentile(values, 40.0)
    except (IndexError, ValueError) as error:
        calls = _spy_numpy(monkeypatch)
        with pytest.raises(type(error)):
            percentile_linear(values, 40.0)
        assert len(calls) == 1
        return
    calls = _spy_numpy(monkeypatch)
    got = _ours(values, 40.0)
    assert len(calls) == 1
    assert (np.isnan(got) and np.isnan(expected)) or got == expected
    assert type(got) is type(expected)


@pytest.mark.parametrize(
    "q",
    [np.float64(40.0), np.float32(40.0), [10.0, 90.0], np.array([40.0]), True, "40"],
    ids=["np64", "np32", "list", "array", "bool", "str"],
)
def test_percentile_linear_hands_unusual_q_to_numpy(
    q: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = np.linspace(-70.0, -20.0, 11).astype(np.float32)
    try:
        expected = np.percentile(values, q)
    except (TypeError, ValueError) as error:
        calls = _spy_numpy(monkeypatch)
        with pytest.raises(type(error)):
            percentile_linear(values, q)
        assert len(calls) == 1
        return
    calls = _spy_numpy(monkeypatch)
    got = percentile_linear(values, q)
    assert len(calls) == 1
    assert np.array_equal(got, expected)
    assert np.asarray(got).dtype == np.asarray(expected).dtype


@pytest.mark.parametrize("q", [-0.0001, 100.0001, 101, float("nan"), float("inf")])
def test_percentile_linear_out_of_range_q_raises_like_numpy(
    q: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = np.linspace(-70.0, -20.0, 11)
    with pytest.raises(ValueError, match="Percentiles must be in the range"):
        np.percentile(values, q)
    calls = _spy_numpy(monkeypatch)
    with pytest.raises(ValueError, match="Percentiles must be in the range"):
        percentile_linear(values, q)
    assert len(calls) == 1


def test_fast_path_does_not_call_numpy_percentile(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _spy_numpy(monkeypatch)
    percentile_linear(np.linspace(-70.0, -20.0, 11).astype(np.float32), 25.0)
    assert calls == []


# ---- _without_bleed_tails ------------------------------------------------------------


def _eager_without_bleed_tails(
    levels: np.ndarray, own: np.ndarray, dominated: np.ndarray
) -> np.ndarray:
    """The implementation before the lazy ``settled``: one ``np.percentile`` per run."""
    size = round(speech_energy_frames.PROBE_SEC / LEVEL_FRAME_SEC)
    smooth = np.convolve(10 ** (levels / 10), np.ones(size) / size)[: levels.size]
    kept = own.copy()
    for first, last in bool_runs(own):
        if first == 0 or not dominated[first - 1]:
            continue
        settled = float(np.percentile(levels[first:last], _OWN_ROOM_PERCENTILE))
        for frame in range(first, last):
            if (
                levels[frame] > levels[first - 1]
                or smooth[frame] > smooth[frame - 1] * _TAIL_DECAY_PER_FRAME
                or levels[frame] <= settled + VOICE_FLOOR_OVER_ROOM_DB
            ):
                break
            kept[frame] = False
    return kept


def _tail_case(rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Dominated frames at a bleed level, then runs that decay, rise or hold steady."""
    levels: list[float] = []
    own: list[bool] = []
    dominated: list[bool] = []
    for _ in range(int(rng.integers(1, 7))):
        bleed = float(rng.uniform(-45.0, -20.0))
        for _ in range(int(rng.integers(1, 5))):
            levels.append(bleed + float(rng.normal(0, 0.5)))
            own.append(False)
            dominated.append(True)
        run_len = int(rng.integers(1, 40))
        shape = int(rng.integers(0, 4))
        level = bleed - float(rng.uniform(0, 3))
        for step in range(run_len):
            if shape == 0:  # a ringing tail that falls
                level -= float(rng.uniform(0.1, 1.5))
            elif shape == 1:  # a steady sound
                level += float(rng.normal(0, 0.2))
            elif shape == 2:  # falls, then a new rise
                level += -0.6 if step < run_len // 2 else 1.5
            else:
                level = bleed + float(rng.normal(0, 4))
            levels.append(level)
            own.append(True)
            dominated.append(False)
        for _ in range(int(rng.integers(0, 4))):
            levels.append(float(rng.uniform(-90, -60)))
            own.append(False)
            dominated.append(False)
    return np.array(levels), np.array(own), np.array(dominated)


def test_without_bleed_tails_matches_the_eager_reference() -> None:
    rng = np.random.default_rng(1117)
    trimmed = 0
    for _ in range(600):
        levels, own, dominated = _tail_case(rng)
        got = _without_bleed_tails(levels, own, dominated)
        assert np.array_equal(got, _eager_without_bleed_tails(levels, own, dominated))
        trimmed += int(np.count_nonzero(own & ~got))
    assert trimmed > 100  # the fuzz really did trim tails, not just keep every run


def _count_percentiles(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = speech_energy_frames.percentile_linear

    def counting(values: np.ndarray, q: float, **kwargs: Any) -> Any:
        calls.append(values.size)
        return real(values, q, **kwargs)

    monkeypatch.setattr(speech_energy_frames, "percentile_linear", counting)
    return calls


def test_settled_is_not_computed_when_the_first_frame_breaks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    levels = np.array([-30.0, -20.0, -19.0, -18.0, -25.0])  # the run opens above the bleed
    own = np.array([False, True, True, True, True])
    dominated = np.array([True, False, False, False, False])
    calls = _count_percentiles(monkeypatch)
    kept = _without_bleed_tails(levels, own, dominated)
    assert calls == []
    assert np.array_equal(kept, own)


def test_settled_is_computed_once_per_run_that_reaches_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two bleed plateaus, each followed by a steep fall that stays a ringing tail all the way.
    fall = list(np.linspace(-45.0, -100.0, 30))
    levels = np.array([-25.0] * 40 + fall + [-90.0] * 2 + [-25.0] * 40 + fall)
    own = np.array([False] * 40 + [True] * 30 + [False] * 42 + [True] * 30)
    dominated = np.array([True] * 40 + [False] * 32 + [True] * 40 + [False] * 30)
    calls = _count_percentiles(monkeypatch)
    kept = _without_bleed_tails(levels, own, dominated)
    assert calls == [30, 30]
    assert np.array_equal(kept, _eager_without_bleed_tails(levels, own, dominated))
    assert int(np.count_nonzero(own & ~kept)) > 0


# ---- the swapped call sites ----------------------------------------------------------


def _record(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[tuple[np.ndarray, float, Any]]:
    """Wrap ``module.percentile_linear``; record (input copy, q, result) per call."""
    records: list[tuple[np.ndarray, float, Any]] = []
    real = module.percentile_linear

    def spy(values: np.ndarray, q: float, **kwargs: Any) -> Any:
        before = values.copy()
        result = real(values, q, **kwargs)
        records.append((before, q, result))
        return result

    monkeypatch.setattr(module, "percentile_linear", spy)
    return records


def _assert_records_match_numpy(
    records: list[tuple[np.ndarray, float, Any]], expected_qs: list[float]
) -> None:
    assert [q for _, q, _ in records] == expected_qs
    for values, q, result in records:
        assert _same(result, np.percentile(values, q))


def test_room_floor_db_site(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(5)
    levels = rng.normal(-50.0, 12.0, 400).astype(np.float32)
    among = rng.random(400) < 0.4
    records = _record(monkeypatch, level_profile)
    assert room_floor_db(levels) == float(np.percentile(levels, 10.0))
    assert room_floor_db(levels, among=among, percentile=25.0) == float(
        np.percentile(levels[among], 25.0)
    )
    _assert_records_match_numpy(records, [10.0, 25.0])


def test_speech_level_db_site(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(6)
    levels = np.concatenate((np.full(40, DIGITAL_SILENCE_DB), rng.normal(-30.0, 8.0, 900)))
    records = _record(monkeypatch, level_profile)
    live = levels[levels > DIGITAL_SILENCE_DB]
    assert speech_level_db(levels) == float(np.percentile(live, 90.0))
    assert speech_level_db(levels[:60]) is None
    _assert_records_match_numpy(records, [90.0])


@pytest.mark.parametrize("whole_track", [False, True])
def test_profile_from_levels_site(monkeypatch: pytest.MonkeyPatch, whole_track: bool) -> None:
    rng = np.random.default_rng(8)
    levels = np.concatenate((np.full(80, DIGITAL_SILENCE_DB), rng.normal(-35.0, 9.0, 1500)))
    levels = levels.astype(np.float32)
    kept = levels.copy()
    records = _record(monkeypatch, level_profile)
    profile = profile_from_levels(levels, whole_track=whole_track)
    assert profile is not None
    assert np.array_equal(levels, kept)  # the caller's levels are never partitioned
    live = kept[kept > DIGITAL_SILENCE_DB]
    assert profile.speech_db == float(np.percentile(live, 90.0))
    assert profile.loud_db == float(np.percentile(live, 99.0))
    _assert_records_match_numpy(records[:2], [90.0, 99.0])


def test_acoustic_gap_noise_site(monkeypatch: pytest.MonkeyPatch) -> None:
    sr = 16000
    rng = np.random.default_rng(9)
    samples = rng.normal(0.0, 0.0003, sr * 2).astype(np.float32)
    cache = SimpleNamespace(
        waveform=SimpleNamespace(sample_rate=sr),
        profile=SimpleNamespace(room_db=-70.0, speech_db=-20.0),
        window=lambda start, end: samples[int(start * sr) : int(end * sr)],
    )
    records = _record(monkeypatch, acoustic_gap)
    runs = acoustic_gap.find_voiced_gap_runs(cast(Any, cache), 0.0, 1.5, defaults=load_defaults())
    assert runs == []  # flat noise: rejected by the contrast check after the noise estimate
    assert len(records) == 1
    _assert_records_match_numpy(records, [acoustic_gap._NOISE_PERCENTILE])
    assert records[0][0].size > 50


# ---- propose_tighten_edits parity against the base commit ---------------------------


def _write_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


def _make_project(root: Path, n_words: int) -> EpisodeProject:
    """Two alternating speakers, a filler every tenth word, 100 crossfaded clips per track."""
    rate = 16000
    dur = n_words * 0.5 + 2.0
    t = np.arange(int(dur * rate), dtype=np.float32) / rate
    rng = np.random.default_rng(0)
    sigs = [rng.normal(0, 0.0005, size=t.size).astype(np.float32) for _ in range(2)]
    words: list[list[TranscriptWord]] = [[], []]
    cur = 0.3
    for i in range(n_words):
        speaker = i % 2
        is_filler = i % 10 == 4
        if is_filler:
            cur += 0.25
        wlen = 0.18 if is_filler else 0.25
        gap = 0.25 if is_filler else 0.10
        lo, hi = int(cur * rate), int((cur + wlen) * rate)
        env = np.sin(np.pi * np.arange(hi - lo) / max(1, hi - lo))
        f = 160 + (i % 7) * 25
        burst = (
            (0.03 if is_filler else 0.18)
            * (np.sin(2 * np.pi * f * t[lo:hi]) + 0.5 * np.sin(4 * np.pi * f * t[lo:hi]))
            * env
        )
        sigs[speaker][lo:hi] += burst.astype(np.float32)
        words[speaker].append(
            TranscriptWord(
                text="um" if is_filler else f"word{i}",
                start=round(cur, 4),
                end=round(cur + wlen, 4),
                confidence=0.95,
            )
        )
        cur += wlen + gap
    project = EpisodeProject.create("perf", str(root))
    project.tracks = []
    for index, tid in enumerate(("t1", "t2")):
        _write_wav(root / "raw" / f"{tid}.wav", sigs[index], rate)
        project.tracks.append(
            Track(
                id=tid,
                label="Host" if index == 0 else "Guest",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=rate, channels=1
                ),
            )
        )
    n_clips = 100
    step = dur / n_clips
    project.clips = [
        Clip(
            id=f"{tid}_{k}",
            track_id=tid,
            timeline_start=round(k * step, 4),
            source_start=round(k * step, 4),
            source_end=round((k + 1) * step, 4),
            **({"join_in_mode": ClipJoinMode.CROSSFADE} if k > 0 else {}),
        )
        for k in range(n_clips)
        for tid in ("t1", "t2")
    ]
    project.timeline.duration_sec = dur
    project.transcripts = [
        Transcript(track_id="t1", words=words[0]),
        Transcript(track_id="t2", words=words[1]),
    ]
    project.edit_decisions = []
    return project


def proposal_fingerprint(root: Path, n_words: int) -> dict[str, Any]:
    """Decision count, skip counts and a digest of every decision's JSON for one proposal."""
    proposal = propose_tighten_edits(
        _make_project(root, n_words), defaults=load_defaults(), intensity="medium"
    )
    decisions = [d.model_dump(mode="json") for d in proposal.decisions]
    payload = json.dumps(
        {"decisions": decisions, "skip": proposal.skip_counts, "held": proposal.held},
        sort_keys=True,
    )
    return {
        "decisions": len(decisions),
        "skip_counts": dict(sorted(proposal.skip_counts.items())),
        "sha256": hashlib.sha256(payload.encode()).hexdigest(),
    }


# Computed by running proposal_fingerprint on the base commit c54e9d63c2 (before
# percentile_linear existed), so a drift in any decision or skip count fails here.
_BASE_FINGERPRINTS: dict[int, dict[str, Any]] = {
    300: {
        "decisions": 30,
        "skip_counts": {},
        "sha256": "bce015e5907ca8a65f7695dc3fbfcb852f16151633d6a48f0a47708d6e9a8220",
    },
    1200: {
        "decisions": 120,
        "skip_counts": {},
        "sha256": "9bf4cb8066dd1b9f8d368518ac61bf496ff88f589c4444664bc77384cc8cc9ba",
    },
}


@pytest.mark.parametrize("n_words", sorted(_BASE_FINGERPRINTS))
def test_propose_tighten_edits_matches_base_commit(tmp_path: Path, n_words: int) -> None:
    assert proposal_fingerprint(tmp_path, n_words) == _BASE_FINGERPRINTS[n_words]


def test_propose_tighten_edits_equals_numpy_percentile_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same proposal with every swapped site forced back onto ``np.percentile``."""
    fast = proposal_fingerprint(tmp_path / "fast", 300)

    def reference(values: np.ndarray, q: float, **kwargs: Any) -> Any:
        return np.percentile(values, q, **kwargs)

    for module in (dsp, level_profile, speech_energy_frames, acoustic_gap):
        if hasattr(module, "percentile_linear"):
            monkeypatch.setattr(module, "percentile_linear", reference)
    assert proposal_fingerprint(tmp_path / "slow", 300) == fast


def test_every_swapped_site_imports_the_shared_helper() -> None:
    helpers: list[Callable[..., Any]] = [
        level_profile.percentile_linear,
        speech_energy_frames.percentile_linear,
        acoustic_gap.percentile_linear,
    ]
    assert all(helper is percentile_linear for helper in helpers)

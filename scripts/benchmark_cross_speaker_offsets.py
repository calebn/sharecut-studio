"""How often the cross-speaker lag search takes a wrong lag, and how often it finds bleed.

Run with ``uv run python scripts/benchmark_cross_speaker_offsets.py --help``.

``cross_speaker_offsets`` (``engines/align.py``) searches +-180 s for the lag between two
speakers' recordings. The old rule took the highest correlation once it reached 0.05; the
engine clips each window at ``ROBUST_CLIP_SIGMA`` robust standard deviations and takes the
lag only when its peak stands ``CROSS_SPEAKER_MIN_PEAK_Z`` deviations above the other lags
with at least ``CROSS_SPEAKER_MIN_LIVE_SEC`` of live audio (not digital silence) in both.

Tracks are built from the checked-in real speech: Sharecut Podcast Lab microphone clips
(``lab_tighten``, ``lab_bleed``) and LibriSpeech utterances. The two sides draw from
disjoint takes, so a null pair shares no audio. The reference side uses one microphone per
take and each stretch of it once, so its speech never repeats. A track places 1 to 6 s
stretches at +-6 dB between 0.3 to 3 s pauses, over a -60 dBFS floor or, gated, over
digital silence (a gated track also drops the bleed while its own speaker is silent).

- Null: the two sides as they are, unrelated speech. Any lag the rule takes is wrong.
- Bleed: the other side also carries the reference, 20 to 300 ms late, through a small room
  (reverberant tail 10 dB under the direct sound) at -20, -30 or -40 dB. Its window starts
  ``shift`` seconds later in the session, so the shared part is the window less the shift. A
  taken lag is right within 20 ms of the true one.
- Long: the engine's whole window rule (``pick_cross_speaker_window``) over 900 s pairs, with
  90 s windows from 60 s on. When the first window can't confirm a lag it tries up to
  ``CROSS_SPEAKER_EXTRA_WINDOWS`` later ones and uses a lag two of them confirm alike. Null
  pairs are unrelated, half with the other side silent until 180 s; every extra window is
  another chance to take a wrong lag. Late joiners are silent until 180 s, then carry the
  reference's bleed at -30 dB, 20 to 300 ms or 1.25 s late. Long tracks reuse their speech
  stretches.
- Lab: the lab's same-take microphone pairs (25 s, Zoom-locked, so the true lag is a room
  delay under 0.3 s). Most of these mics are gated and share nothing; their 25 s is under
  the engine's live-audio floor, so it takes none of them.

Not modelled: codecs, a remote call's network echo, music beds, and fresh speech past the
pools (about a minute a side), so 90 s windows run out of it and long tracks repeat it.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.align import (
    CROSS_SPEAKER_EXTRA_WINDOWS,
    CROSS_SPEAKER_MIN_LIVE_SEC,
    CROSS_SPEAKER_MIN_PEAK_Z,
    ROBUST_CLIP_SIGMA,
    AlignmentResult,
    cross_speaker_confirmed,
    estimate_offset_from_arrays,
    load_mono_window,
    pick_cross_speaker_window,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
SR = 8000
MAX_LAG_SEC = 180.0
OLD_MIN_PEAK = 0.05
RIGHT_WITHIN_SEC = 0.020
SPEECH_RMS = 0.05
FLOOR_DB = -60.0
TAIL_UNDER_DIRECT_DB = 10.0
RT60_SEC = 0.3
LEVELS_DB = (-20.0, -30.0, -40.0)
REFERENCE_TAKES = (
    "lab_tighten/caleb_um_pause/raw/caleb.flac",
    "lab_bleed/audra_lana_overlap-audra.flac",
    "lab_bleed/caleb_direct-caleb.flac",
    "lab_bleed/audra_only_intro-audra.flac",
    "asr_gold/audio/01_1272-135031-0001.flac",
    "word_boundary/1988-147956-0023.wav",
    "word_boundary/5338-24640-0003.wav",
)
OTHER_TAKES = (
    "lab_tighten/lana_uh_cluster/raw/audra.flac",
    "lab_tighten/lana_uh_cluster/raw/caleb.flac",
    "lab_tighten/lana_uh_cluster/raw/lana.flac",
    "lab_bleed/observed_sound_not_to_keep-audra.flac",
    "lab_bleed/observed_sound_not_to_keep-caleb.flac",
    "lab_bleed/unwanted_mic_noise-audra.flac",
    "lab_bleed/unwanted_mic_noise-caleb.flac",
    "asr_gold/audio/02_1272-135031-0002.flac",
    "asr_gold/audio/03_1272-135031-0003.flac",
    "word_boundary/6241-61943-0003.wav",
)
LONG_SEC = 900.0
LONG_START_SEC = 60.0
LONG_WINDOW_SEC = 90.0
JOIN_SEC = 180.0
LONG_LEVEL_DB = -30.0
LAB_TAKES = ("caleb_um_pause", "lana_uh_cluster")
LAB_MICS = ("audra", "caleb", "lana")


def decode(path: Path) -> np.ndarray:
    return load_mono_window(path, duration_sec=600.0, sample_rate=SR, antialias=True).astype(
        np.float64
    )


def _speech(paths: Sequence[str]) -> list[np.ndarray]:
    takes = [decode(FIXTURES / p) for p in paths]
    return [t / (float(np.sqrt(np.mean(t**2))) or 1.0) * SPEECH_RMS for t in takes]


def _floor(rng: np.random.Generator, n: int) -> np.ndarray:
    return rng.standard_normal(n) * 10 ** (FLOOR_DB / 20)


def _stretches(rng: np.random.Generator, takes: list[np.ndarray]) -> list[np.ndarray]:
    out = []
    for take in takes:
        t = 0
        while t + SR <= take.size:
            length = int(rng.uniform(1.0, 6.0) * SR)
            out.append(take[t : t + length])
            t += length
    order = rng.permutation(len(out))
    return [out[i] for i in order]


def track(
    rng: np.random.Generator,
    takes: list[np.ndarray],
    seconds: float,
    *,
    fresh: bool,
    gated: bool = False,
) -> np.ndarray:
    """Speech stretches between pauses; ``fresh`` uses each stretch once (then pauses only).
    ``gated`` leaves the pauses digital silence instead of the floor."""
    n = int(seconds * SR)
    out = np.zeros(n) if gated else _floor(rng, n)
    queue = _stretches(rng, takes)
    t = 0
    while t < n and queue:
        if rng.random() < 0.5:
            t += int(rng.uniform(0.3, 3.0) * SR)
            continue
        piece = queue.pop() if fresh else queue[rng.integers(len(queue))]
        end = min(n, t + piece.size)
        out[t:end] += piece[: end - t] * 10 ** (rng.uniform(-6.0, 6.0) / 20)
        t = end
    return out


def _room(rng: np.random.Generator, x: np.ndarray) -> np.ndarray:
    length = int(RT60_SEC * SR)
    tail = rng.standard_normal(length) * np.exp(-6.9 * np.arange(length) / length)
    tail[0] = 0.0
    tail *= 10 ** (-TAIL_UNDER_DIRECT_DB / 20) / (float(np.sqrt(np.sum(tail**2))) or 1.0)
    tail[0] = 1.0
    return np.convolve(x, tail)[: x.size]


def _rules(a: np.ndarray, b: np.ndarray) -> tuple[AlignmentResult, AlignmentResult]:
    kw: dict[str, Any] = {
        "max_lag_sec": MAX_LAG_SEC,
        "sample_rate": SR,
        "reference": Path("a"),
        "source": Path("b"),
    }
    old = estimate_offset_from_arrays(a, b, **kw)
    new = estimate_offset_from_arrays(a, b, clip_sigma=ROBUST_CLIP_SIGMA, **kw)
    return old, new


def _old_takes(r: AlignmentResult) -> bool:
    return r.correlation_peak >= OLD_MIN_PEAK


def _new_takes(r: AlignmentResult) -> bool:
    return cross_speaker_confirmed(r)


def null_cell(
    ref: list[np.ndarray],
    other: list[np.ndarray],
    window: float,
    trials: int,
    seed: int,
    *,
    gated: bool,
) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    old_taken = new_taken = 0
    plain_z: list[float] = []
    new_z: list[float] = []
    live: list[float] = []
    for _ in range(trials):
        old, new = _rules(
            track(rng, ref, window, fresh=True, gated=gated),
            track(rng, other, window, fresh=False, gated=gated),
        )
        old_taken += _old_takes(old)
        new_taken += _new_takes(new)
        plain_z.append(old.peak_z or 0.0)
        new_z.append(new.peak_z or 0.0)
        live.append(new.live_sec or 0.0)
    return {
        "trials": trials,
        "old_takes_a_lag": old_taken / trials,
        "engine_takes_a_lag": new_taken / trials,
        "unclipped_z_max": round(max(plain_z), 2),
        "clipped_z_max": round(max(new_z), 2),
        "clipped_z_at_least": {f"{z}": sum(v >= z for v in new_z) for z in (8, 9, 10, 11, 12)},
        "live_sec_range": [round(min(live), 1), round(max(live), 1)],
    }


def bleed_cell(
    ref: list[np.ndarray],
    other: list[np.ndarray],
    window: float,
    level_db: float,
    shift: float,
    trials: int,
    seed: int,
    *,
    gated: bool,
) -> dict[str, float]:
    rng = np.random.default_rng(seed)
    tally = {"old_right": 0, "old_wrong": 0, "engine_right": 0, "engine_wrong": 0}
    n, sh = int(window * SR), int(shift * SR)
    for _ in range(trials):
        total = window + shift + 1.0
        a = track(rng, ref, total, fresh=True, gated=gated)
        lag = rng.uniform(0.02, 0.3)
        late = int(lag * SR)
        leak = np.zeros_like(a)
        leak[late:] = a[:-late]
        own = track(rng, other, total, fresh=False, gated=gated)
        b = own + _room(rng, leak) * 10 ** (level_db / 20)
        if gated:
            b[own == 0] = 0.0  # the gate is shut while its own speaker is silent
        old, new = _rules(a[:n], b[sh : sh + n])
        truth = lag - shift
        for name, result, takes in (("old", old, _old_takes), ("engine", new, _new_takes)):
            if takes(result):
                right = abs(result.offset_sec - truth) <= RIGHT_WITHIN_SEC
                tally[f"{name}_{'right' if right else 'wrong'}"] += 1
    return {key: count / trials for key, count in tally.items()}


def _windows(a: np.ndarray, b: np.ndarray) -> Callable[[int], AlignmentResult | None]:
    """The k-th 90 s window from 60 s on, as the engine reads two files: cut short at the end,
    None when under a second of it is left."""
    n = int(LONG_WINDOW_SEC * SR)

    def window(k: int) -> AlignmentResult | None:
        start = int((LONG_START_SEC + k * LONG_WINDOW_SEC) * SR)
        if start + SR > min(a.size, b.size):
            return None
        result = estimate_offset_from_arrays(
            a[start : start + n],
            b[start : start + n],
            max_lag_sec=MAX_LAG_SEC,
            sample_rate=SR,
            reference=Path("a"),
            source=Path("b"),
            clip_sigma=ROBUST_CLIP_SIGMA,
        )
        return replace(result, window_shift_sec=k * LONG_WINDOW_SEC)

    return window


def _pick(a: np.ndarray, b: np.ndarray) -> AlignmentResult:
    return pick_cross_speaker_window(
        _windows(a, b), reference=Path("a"), source=Path("b"), duration_sec=LONG_WINDOW_SEC
    )


def _joins_late(x: np.ndarray, gated: bool, rng: np.random.Generator) -> np.ndarray:
    """``x`` with nothing before ``JOIN_SEC``: digital silence when gated, else the floor."""
    out = x.copy()
    join = int(JOIN_SEC * SR)
    out[:join] = 0.0 if gated else _floor(rng, join)
    return out


def long_null_cell(
    ref: list[np.ndarray], other: list[np.ndarray], trials: int, seed: int, *, gated: bool
) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    taken = later = 0
    for i in range(trials):
        a = track(rng, ref, LONG_SEC, fresh=False, gated=gated)
        b = track(rng, other, LONG_SEC, fresh=False, gated=gated)
        if i % 2:
            b = _joins_late(b, gated, rng)
        result = _pick(a, b)
        if cross_speaker_confirmed(result):
            taken += 1
            later += result.window_shift_sec > 0
    return {
        "trials": trials,
        "half_join_late_sec": JOIN_SEC,
        "engine_takes_a_lag": taken / trials,
        "from_a_later_window": later / trials,
    }


def long_bleed_cell(
    ref: list[np.ndarray],
    other: list[np.ndarray],
    lag: float | None,
    trials: int,
    seed: int,
    *,
    gated: bool,
) -> dict[str, float]:
    """A side that joins at ``JOIN_SEC`` and carries the reference ``lag`` late (None: 20 to
    300 ms) at ``LONG_LEVEL_DB``."""
    rng = np.random.default_rng(seed)
    tally = {"right": 0, "wrong": 0, "right_from_a_later_window": 0}
    for _ in range(trials):
        a = track(rng, ref, LONG_SEC, fresh=False, gated=gated)
        true_lag = rng.uniform(0.02, 0.3) if lag is None else lag
        late = int(true_lag * SR)
        leak = np.zeros_like(a)
        leak[late:] = a[:-late]
        own = track(rng, other, LONG_SEC, fresh=False, gated=gated)
        b = own + _room(rng, leak) * 10 ** (LONG_LEVEL_DB / 20)
        if gated:
            b[own == 0] = 0.0
        b = _joins_late(b, gated, rng)
        result = _pick(a, b)
        if not cross_speaker_confirmed(result):
            continue
        right = abs(result.offset_sec - true_lag) <= RIGHT_WITHIN_SEC
        tally["right" if right else "wrong"] += 1
        tally["right_from_a_later_window"] += right and result.window_shift_sec > 0
    return {key: count / trials for key, count in tally.items()}


def long_recordings(trials: int, null_trials: int, seed: int) -> dict[str, Any]:
    ref, other = _speech(REFERENCE_TAKES), _speech(OTHER_TAKES)
    report: dict[str, Any] = {
        "rule": (
            f"first 90 s window from {LONG_START_SEC:.0f} s, else up to"
            f" {CROSS_SPEAKER_EXTRA_WINDOWS} later windows with two agreeing"
        )
    }
    for pauses, gated in (("floor", False), ("gated", True)):
        cells: dict[str, Any] = {}
        if null_trials:
            cells["null"] = long_null_cell(ref, other, null_trials, seed, gated=gated)
        if trials:
            cells["late_joiner"] = {
                label: long_bleed_cell(ref, other, lag, trials, seed, gated=gated)
                for label, lag in (("20-300ms", None), ("1250ms", 1.25))
            }
        report[pauses] = cells
    return report


def lab_pairs() -> list[dict[str, Any]]:
    rows = []
    for take in LAB_TAKES:
        mics = {m: decode(FIXTURES / "lab_tighten" / take / "raw" / f"{m}.flac") for m in LAB_MICS}
        for i, first in enumerate(LAB_MICS):
            for second in LAB_MICS[i + 1 :]:
                old, new = _rules(mics[first], mics[second])
                rows.append(
                    {
                        "pair": f"{take} {first}/{second}",
                        "old": {"offset_sec": round(old.offset_sec, 3), "takes": _old_takes(old)},
                        "engine": {
                            "offset_sec": round(new.offset_sec, 3),
                            "z": round(new.peak_z or 0.0, 1),
                            "takes": _new_takes(new),
                        },
                    }
                )
    return rows


def benchmark(
    *,
    windows: Sequence[float] = (45.0, 60.0, 90.0),
    trials: int = 40,
    null_trials: int = 100,
    seed: int = 1,
    long_trials: int = 0,
    long_null_trials: int = 0,
) -> dict[str, Any]:
    ref, other = _speech(REFERENCE_TAKES), _speech(OTHER_TAKES)
    report: dict[str, Any] = {
        "rules": {
            "old": f"unclipped peak >= {OLD_MIN_PEAK}",
            "engine": (
                f"clip at {ROBUST_CLIP_SIGMA} sigma, z >= {CROSS_SPEAKER_MIN_PEAK_Z}"
                f" with {CROSS_SPEAKER_MIN_LIVE_SEC} s or more live"
            ),
        },
        "windows": {},
    }
    for window in windows:
        cell: dict[str, Any] = {}
        for pauses, gated in (("floor", False), ("gated", True)):
            null = null_cell(ref, other, window, null_trials, seed, gated=gated)
            bleed = {
                f"{level:.0f}dB shift {shift:.0f}s": bleed_cell(
                    ref, other, window, level, shift, trials, seed, gated=gated
                )
                for level in LEVELS_DB
                for shift in (0.0, window / 3)
            }
            cell[pauses] = {"null": null, "bleed": bleed}
        report["windows"][f"{window:.0f}"] = cell
    if long_trials or long_null_trials:
        report["long"] = long_recordings(long_trials, long_null_trials, seed)
    report["lab"] = lab_pairs()
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--windows", type=float, nargs="+", default=[45.0, 60.0, 90.0])
    parser.add_argument("--trials", type=int, default=40, help="bleed trials per cell")
    parser.add_argument("--null-trials", type=int, default=100, help="unrelated pairs per cell")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--long-trials", type=int, default=0, help="late joiners per cell")
    parser.add_argument(
        "--long-null-trials", type=int, default=0, help="unrelated 900 s pairs per cell"
    )
    args = parser.parse_args(argv)
    report = benchmark(
        windows=args.windows,
        trials=args.trials,
        null_trials=args.null_trials,
        seed=args.seed,
        long_trials=args.long_trials,
        long_null_trials=args.long_null_trials,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

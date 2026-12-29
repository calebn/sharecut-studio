"""How well the room tone bleed check catches another speaker's voice near the floor.

Run with ``uv run python scripts/benchmark_room_tone_bleed.py --help``.

A room tone sample must not hold a peer's voice reaching this microphone (``_no_foreign_voice``
in ``engines/room_tone_pick.py``): ``follows`` (``engines/room_tone_bleed.py``) rejects a window
whose 10 ms level envelope follows a speaking peer's at 0.5 as it is, or at ``bleed_bar``
once each loses its 0.5 s running mean.
This builds scenes from the checked-in LibriSpeech utterances (18 s of speech, repeated for
windows longer than that): the peer is that speech over a -60 dBFS floor; the receiver is
its own floor plus the peer's speech reverberated (RT60 0.3 s, direct sound about 13 dB over
the reverberant tail), delayed ``--lag-ms`` and set so its speech level sits ``bnr`` dB over
the 10th percentile of the floor's frame levels. Three floors, all pink noise above 40 Hz:
steady; under a +-2 dB swell at 0.1 to 0.5 Hz (an air handler); and with 0.75 dB of 1 to 8 Hz
texture (a fan). Each seed draws new noise, reverb, swell and texture. Only windows the check
is asked about count: the peer peaks more than ``FLOOR_BAND_DB`` over its floor while every
receiver frame stays within ``FLOOR_BAND_DB`` of its floor. A bleed window counts only when
some frame of the bleed alone sits 3 dB or more over the floor's own frame (audible bleed);
a clean window has no bleed at all. For the engine's rule and the old one (0.5 on the
envelopes as they are) the report gives the share of bleed windows rejected (recall) and of
clean windows rejected (the cost: the pick moves farther away), per window length and floor.
Windows overlap (50 ms hop), so they are fewer independent samples than their count.

Not modelled: the level and voice checks that take louder bleed out first, a peer that
takes turns or is gated to silence, ingest misalignment, and a real room and microphones.
"""

from __future__ import annotations

import argparse
import json
import wave
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.room_tone_bleed import (
    bleed_bar,
    envelope_correlations,
    envelope_db,
    follows,
)
from podcast_mcp.engines.room_tone_floor import FLOOR_BAND_DB, FRAME_SEC, SAMPLE_RATE

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SPEECH = ROOT / "tests" / "fixtures" / "word_boundary"
FLOOR_DB = -60.0
SPEECH_DB = -18.0
AUDIBLE_OVER_FLOOR_DB = 3.0
RT60_SEC = 0.3
HVAC_HZ = (0.1, 0.5)
HVAC_DEPTH = 0.25
# A microphone and its preamp pass nothing much under this.
LOW_CUT_HZ = 40.0
TEXTURE_HZ = (1.0, 8.0)
TEXTURE_DB = 0.75
FLOOR_KINDS = ("steady", "swell", "texture")
HOP_FRAMES = 5
OLD_BAR = 0.5
LENGTHS_SEC = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 15.0)
BNRS_DB = (-6.0, -3.0, 0.0, 3.0, 6.0)


def _read_speech(directory: Path) -> np.ndarray:
    parts = []
    for path in sorted(directory.glob("*.wav")):
        with wave.open(str(path)) as w:
            if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
                raise ValueError(f"{path.name} is not {SAMPLE_RATE} Hz mono 16-bit")
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        parts.append(pcm.astype(np.float64) / 32768.0)
    if not parts:
        raise ValueError(f"no .wav speech in {directory}")
    return np.concatenate(parts)


def _amp(db: float) -> float:
    return float(10.0 ** (db / 20.0))


def _env(x: np.ndarray) -> np.ndarray:
    return envelope_db(x.astype(np.float32), int(FRAME_SEC * SAMPLE_RATE))


def _speech_level(x: np.ndarray) -> float:
    env = _env(x)
    return float(np.percentile(env[env > -100.0], 90))


def _pink(rng: np.random.Generator, n: int) -> np.ndarray:
    spectrum = np.fft.rfft(rng.standard_normal(n))
    freqs = np.fft.rfftfreq(n, 1.0 / SAMPLE_RATE)
    spectrum[1:] /= np.sqrt(freqs[1:])
    spectrum[freqs < LOW_CUT_HZ] = 0.0
    x = np.fft.irfft(spectrum, n)
    return x / np.sqrt(np.mean(x**2))


def _band(rng: np.random.Generator, n: int, band: tuple[float, float]) -> np.ndarray:
    spectrum = np.fft.rfft(rng.standard_normal(n))
    freqs = np.fft.rfftfreq(n, 1.0 / SAMPLE_RATE)
    spectrum[(freqs < band[0]) | (freqs > band[1])] = 0.0
    x = np.fft.irfft(spectrum, n)
    return x / np.std(x)


def _convolve(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    size = x.size + h.size
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(h, size), size)[: x.size]


def _windows(
    own_env: np.ndarray,
    floor_env: np.ndarray,
    peer_env: np.ndarray,
    bleed_env: np.ndarray | None,
    frames: int,
) -> list[tuple[float, float, bool]]:
    """(as is, less running means, the engine's verdict) for each window the check is asked."""
    own_floor = float(np.percentile(floor_env, 10))
    peer_floor = float(np.percentile(peer_env, 10))
    out = []
    for s in range(0, own_env.size - frames + 1, HOP_FRAMES):
        own, peer = own_env[s : s + frames], peer_env[s : s + frames]
        if peer.max() - peer_floor <= FLOOR_BAND_DB or own.max() - own_floor > FLOOR_BAND_DB:
            continue
        over = None if bleed_env is None else bleed_env[s : s + frames] - floor_env[s : s + frames]
        if over is not None and np.max(over) < AUDIBLE_OVER_FLOOR_DB:
            continue
        out.append((*envelope_correlations(own, peer), follows(own, peer)))
    return out


def _scene(
    speech: np.ndarray, rng: np.random.Generator, lag_ms: float, n: int
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    speech = np.resize(speech, n)
    t = np.arange(int(RT60_SEC * SAMPLE_RATE)) / SAMPLE_RATE
    rir = rng.standard_normal(t.size) * np.exp(-6.9 * t / RT60_SEC)
    rir[0] = 4.0
    bleed = _convolve(speech, rir)
    bleed = np.concatenate([np.zeros(round(lag_ms / 1000.0 * SAMPLE_RATE)), bleed])[:n]
    bleed *= _amp(SPEECH_DB - _speech_level(bleed))
    peer_env = _env(speech + _amp(FLOOR_DB) * _pink(rng, n))
    rate, phase = rng.uniform(*HVAC_HZ), rng.uniform(0.0, 2.0 * np.pi)
    swell = 1.0 + HVAC_DEPTH * np.sin(2.0 * np.pi * rate * np.arange(n) / SAMPLE_RATE + phase)
    texture = 10.0 ** (TEXTURE_DB * _band(rng, n, TEXTURE_HZ) / 20.0)
    floors = {
        "steady": _amp(FLOOR_DB) * _pink(rng, n),
        "swell": _amp(FLOOR_DB) * _pink(rng, n) * swell,
        "texture": _amp(FLOOR_DB) * _pink(rng, n) * texture,
    }
    return bleed, peer_env, floors


def benchmark(
    speech_dir: Path = DEFAULT_SPEECH,
    *,
    lag_ms: float = 3.0,
    lengths_sec: tuple[float, ...] = LENGTHS_SEC,
    bnrs_db: tuple[float, ...] = BNRS_DB,
    seeds: int = 3,
) -> dict[str, Any]:
    """Share of bleed and clean windows rejected, per window length, floor and rule.

    ``engine`` is ``follows``; ``old`` is the single 0.5 on the envelopes as they are that it
    replaced. ``clean_sd`` is the spread of an unrelated room's correlation once each
    envelope loses its running mean.
    """
    speech = _read_speech(speech_dir)
    speech *= _amp(SPEECH_DB - _speech_level(speech))
    n = speech.size + round(max(lengths_sec) * SAMPLE_RATE)
    clean: dict[tuple[str, float], list[tuple[float, float, bool]]] = {
        (k, ln): [] for k in FLOOR_KINDS for ln in lengths_sec
    }
    bled: dict[tuple[str, float], list[tuple[float, float, bool]]] = {
        (k, ln): [] for k in FLOOR_KINDS for ln in lengths_sec
    }
    for seed in range(seeds):
        bleed, peer_env, floors = _scene(speech, np.random.default_rng(3600 + seed), lag_ms, n)
        for kind, floor in floors.items():
            floor_env = _env(floor)
            # The engine's floor: the 10th percentile of the track's 10 ms frame levels.
            floor_db = float(np.percentile(floor_env, 10))
            gains = [_amp(floor_db + bnr - SPEECH_DB) for bnr in bnrs_db]
            mixes = [(_env(floor + g * bleed), _env(g * bleed)) for g in gains]
            for length in lengths_sec:
                frames = round(length / FRAME_SEC)
                clean[kind, length] += _windows(floor_env, floor_env, peer_env, None, frames)
                for own_env, bleed_env in mixes:
                    bled[kind, length] += _windows(own_env, floor_env, peer_env, bleed_env, frames)

    rules = {"old": lambda w: w[0] >= OLD_BAR, "engine": lambda w: w[2]}

    def share(ws: list[tuple[float, float, bool]], rule: Any) -> float:
        return float(np.mean([rule(w) for w in ws])) if ws else float("nan")

    def cell(kind: str, length: float) -> dict[str, Any]:
        ws = clean[kind, length]
        return {
            "clean_windows": len(ws),
            "bleed_windows": len(bled[kind, length]),
            "clean_sd": float(np.std([w[1] for w in ws])) if ws else float("nan"),
            "rules": {
                name: {
                    "bleed_rejected": share(bled[kind, length], rule),
                    "clean_rejected": share(ws, rule),
                }
                for name, rule in rules.items()
            },
        }

    return {
        "lag_ms": lag_ms,
        "speech_sec": speech.size / SAMPLE_RATE,
        "seeds": seeds,
        "windows": {
            str(length): {
                "engine_bar": bleed_bar(round(length / FRAME_SEC)),
                "floors": {kind: cell(kind, length) for kind in FLOOR_KINDS},
            }
            for length in lengths_sec
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--speech-dir", type=Path, default=DEFAULT_SPEECH)
    parser.add_argument("--lag-ms", type=float, default=3.0, help="bleed delay after the peer")
    args = parser.parse_args(argv)
    print(json.dumps(benchmark(args.speech_dir, lag_ms=args.lag_ms), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

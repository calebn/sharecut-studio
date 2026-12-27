"""Synthetic three-mic recordings with bleed and recorder latency (#1037, #1071)."""

from __future__ import annotations

import wave
from collections.abc import Callable, Mapping
from pathlib import Path

import numpy as np

from podcast_mcp.engines.bleed_latency import FRAME_SEC, HOP_SEC
from podcast_mcp.engines.envelope_lag import LEVEL_FLOOR_DB, level_envelope_db
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.dsp import frame_peak_db

RATE = 8000
DURATION_SEC = 240.0
SPEAKERS = ("caleb", "audra", "lana")


def voices(seed: int = 7) -> dict[str, np.ndarray]:
    """Speech-like bursts: syllables of shaped noise inside non-overlapping turns."""
    rng = np.random.default_rng(seed)
    total = round(DURATION_SEC * RATE)
    out = {name: np.zeros(total) for name in SPEAKERS}
    t = 1.0
    while t < DURATION_SEC - 6.0:
        name = SPEAKERS[int(rng.integers(len(SPEAKERS)))]
        end = t + rng.uniform(2.0, 5.0)
        while t < end:
            size = round(rng.uniform(0.08, 0.25) * RATE)
            first = round(t * RATE)
            out[name][first : first + size] += (
                rng.standard_normal(size) * np.hanning(size) * rng.uniform(0.1, 0.3)
            )
            t += size / RATE + rng.uniform(0.03, 0.2)
        t += rng.uniform(0.2, 0.8)
    return out


def delay(samples: np.ndarray, sec: float) -> np.ndarray:
    count = round(sec * RATE)
    return np.concatenate([np.zeros(count), samples[: samples.size - count]])


def tracks(
    *,
    bleed: dict[str, dict[str, float]],
    latency: dict[str, float] | None = None,
    gated: tuple[str, ...] = (),
    seed: int = 7,
) -> dict[str, np.ndarray]:
    """``bleed[mic][voice] = copy delay`` (sec); ``latency`` delays a whole track."""
    dry = voices(seed)
    rng = np.random.default_rng(seed + 4)
    out: dict[str, np.ndarray] = {}
    for mic in SPEAKERS:
        signal = dry[mic].copy()
        for voice, copy_delay in bleed.get(mic, {}).items():
            signal += 0.1 * delay(dry[voice], copy_delay)
        if mic in gated:
            signal[np.abs(dry[mic]) == 0] = 0.0
        else:
            signal += 1e-4 * rng.standard_normal(signal.size)
        out[mic] = delay(signal, (latency or {}).get(mic, 0.0))
    return out


def recorders(
    *,
    latency_sec: float,
    ppm: float = 0.0,
    repeats: int = 4,
    seed: int = 14,
    heard_by_caleb: float = 0.1,
    heard_by_audra: float = 0.2,
    noise: float = 0.01,
) -> dict[str, np.ndarray]:
    """Two independent recorders in one room: both hear both talkers (#5589).

    ``caleb`` and ``audra`` are two mono recorders, each carrying its own talker at full
    level and the other talker at ``heard_by_*`` of it, over a room-noise floor. The talkers
    interrupt each other (independent turns). ``audra``'s file starts ``latency_sec`` late
    and its clock runs ``ppm`` slow: dry second ``tau`` lands at file second
    ``(tau + latency) / (1 - ppm * 1e-6)``.
    """
    caleb_voice = voices(seed)["caleb"]
    audra_voice = voices(seed + 100)["audra"]
    caleb_voice, audra_voice = (
        np.concatenate([v] * repeats + [v[: v.size // 2]]) for v in (caleb_voice, audra_voice)
    )
    rng = np.random.default_rng(3)
    caleb = (
        caleb_voice + heard_by_caleb * audra_voice + noise * rng.standard_normal(caleb_voice.size)
    )
    audra = (
        audra_voice + heard_by_audra * caleb_voice + noise * rng.standard_normal(audra_voice.size)
    )
    index = np.arange(audra.size)
    late = (latency_sec + ppm * 1e-6 * (index / RATE)) * RATE
    return {"caleb": caleb, "audra": np.interp(index - late, index, audra, left=0.0)}


def call(
    *,
    latency: dict[str, float],
    ppm: dict[str, float] | None = None,
    steps: dict[str, float] | None = None,
    gated: tuple[str, ...] = (),
    tail_sec: dict[str, float] | None = None,
    repeats: int = 2,
    seed: int = 21,
    noise: float = 0.003,
) -> dict[str, np.ndarray]:
    """Three talkers, three recorders, each hearing the others at its own level (#5589).

    ``latency[track]`` delays a whole file; ``ppm[track]`` slows its clock (dry second ``tau``
    lands at file second ``(tau + latency) / (1 - ppm * 1e-6)``, so the file runs longer);
    ``tail_sec[track]`` keeps a recorder running after the others stop; ``gated`` tracks carry
    only their own talker (a call recording's gate); ``steps[track]`` is a jitter buffer: from
    every other long silence of that talker the file plays ``steps[track]`` seconds later, back
    to its own latency at the next.
    """
    dry = {
        name: np.concatenate([voice] * repeats + [voice[: voice.size // 2]])
        for name, voice in voices(seed).items()
    }
    levels = {
        "caleb": {"caleb": 1.0, "audra": 0.12, "lana": 0.07},
        "audra": {"caleb": 0.2, "audra": 1.0, "lana": 0.1},
        "lana": {"caleb": 0.06, "audra": 0.15, "lana": 1.0},
    }
    rng = np.random.default_rng(seed + 1)
    out: dict[str, np.ndarray] = {}
    for mic in SPEAKERS:
        heard = sum(gain * dry[voice] for voice, gain in levels[mic].items())
        heard = heard + noise * rng.standard_normal(dry[mic].size)
        if mic in gated:
            heard[dry[mic] == 0] = 0.0
        out[mic] = _recorded(
            heard,
            dry[mic],
            latency_sec=latency.get(mic, 0.0),
            ppm=(ppm or {}).get(mic, 0.0),
            step_sec=(steps or {}).get(mic, 0.0),
            tail_sec=(tail_sec or {}).get(mic, 0.0),
        )
    return out


def _recorded(
    heard: np.ndarray,
    voice: np.ndarray,
    *,
    latency_sec: float,
    ppm: float,
    step_sec: float,
    tail_sec: float = 0.0,
) -> np.ndarray:
    """``heard`` as a late recorder with a slow clock and a jitter buffer files it (:func:`call`)."""
    delay = np.full(heard.size, latency_sec * RATE)
    voiced = np.flatnonzero(voice != 0)
    if step_sec:
        for number, first in enumerate(np.flatnonzero(np.diff(voiced) > 1.5 * RATE)[::2]):
            at = voiced[first] + RATE // 2
            delay[at:] = (latency_sec + step_sec * (number % 2 == 0)) * RATE
    index = np.arange(heard.size)
    late = delay + ppm * 1e-6 * index
    grid = np.arange(round(heard.size + late.max() + tail_sec * RATE))
    return np.interp(grid, index + late, heard, left=0.0, right=0.0)


def room(
    *,
    seed: int,
    noise: float,
    latency: dict[str, float] | None = None,
    ppm: dict[str, float] | None = None,
    steps: dict[str, float] | None = None,
    repeats: int = 2,
) -> dict[str, np.ndarray]:
    """Three headsets in one live room, as a real meeting records it (#5589).

    The talkers interrupt each other. Each voice reaches the other mics about 26 dB down under
    twice its own energy of reverberation (0.5 s to fall 60 dB), so a copy's level swells and
    dies late and says little about its lag. ``noise`` is each open mic's room tone: 0.0002
    leaves its pauses silent, 0.004 does not. ``latency``, ``ppm`` and ``steps`` are :func:`call`'s.
    """
    dry = {
        name: np.concatenate([voices(seed + 100 * k)[name]] * repeats)
        for k, name in enumerate(SPEAKERS)
    }
    rng = np.random.default_rng(seed + 1)
    size = round(0.5 * RATE)
    bins = 1 << int(np.ceil(np.log2(dry[SPEAKERS[0]].size + size)))
    out: dict[str, np.ndarray] = {}
    for mic in SPEAKERS:
        heard = noise * rng.standard_normal(dry[mic].size)
        for name, voice in dry.items():
            tail = rng.standard_normal(size) * 10 ** (-3 * np.arange(size) / size)
            path = tail * (0.02 if name == mic else 0.1) / np.linalg.norm(tail)
            path[0 if name == mic else round(rng.uniform(0.002, 0.006) * RATE)] += (
                1.0 if name == mic else 0.05
            )
            wet = np.fft.irfft(np.fft.rfft(voice, bins) * np.fft.rfft(path, bins), bins)
            heard += wet[: voice.size]
        out[mic] = _recorded(
            heard,
            dry[mic],
            latency_sec=(latency or {}).get(mic, 0.0),
            ppm=(ppm or {}).get(mic, 0.0),
            step_sec=(steps or {}).get(mic, 0.0),
        )
    return out


def at_voice_level(samples: np.ndarray) -> np.ndarray:
    """``samples`` read as the bleed path reads a track: its voice level at 0 dB."""
    return samples * track_profile(samples, RATE).voice_gain


def references(audio: dict[str, np.ndarray]) -> dict[str, float]:
    """Each track's ``LevelProfile.path_reference_db``, which puts two read tracks back as recorded."""
    return {name: track_profile(samples, RATE).path_reference_db for name, samples in audio.items()}


def levels(audio: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    return {
        name: level_envelope_db(
            at_voice_level(samples), sample_rate=RATE, frame_sec=FRAME_SEC, hop_sec=HOP_SEC
        )
        for name, samples in audio.items()
    }


def peaks(audio: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Each frame's sample peak (dB) on the :func:`levels` grid."""
    frame, hop = round(FRAME_SEC * RATE), round(HOP_SEC * RATE)
    return {
        name: np.maximum(frame_peak_db(at_voice_level(samples), frame, hop), LEVEL_FLOOR_DB)
        for name, samples in audio.items()
    }


def write_wav(path: Path, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples * 32767, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(pcm.tobytes())


def workspace(
    tmp_path: Path,
    audio: dict[str, np.ndarray],
    *,
    duration_sec: float | Mapping[str, float] = DURATION_SEC,
) -> ProjectWorkspace:
    ws = ProjectWorkspace.create(tmp_path / "ep")
    project = ws.project
    for name in audio:
        length = duration_sec[name] if isinstance(duration_sec, Mapping) else duration_sec
        write_wav(Path(project.meta.workspace_dir) / "raw" / f"{name}.wav", audio[name])
        project.tracks.append(
            Track(
                id=name,
                label=name.title(),
                role=TrackRole.DIALOGUE,
                speaker=name.title(),
                media=MediaAsset(path=f"raw/{name}.wav", duration_sec=length),
            )
        )
        project.clips.append(
            Clip(
                id=f"clip_{name}",
                track_id=name,
                source_start=0.0,
                source_end=length,
                timeline_start=0.0,
            )
        )
    ws.save()
    return ws


def geometry(ws: ProjectWorkspace, track_id: str) -> tuple[float, float, float]:
    clip = next(c for c in ws.project.clips if c.track_id == track_id)
    return round(clip.source_start, 3), round(clip.source_end, 3), round(clip.timeline_start, 3)


def spurts(direct: np.ndarray, *, gap_sec: float = 0.2) -> list[tuple[int, int]]:
    """Sample ranges of a gated track's talk spurts (split by silences of ``gap_sec``)."""
    voiced = np.flatnonzero(direct != 0)
    breaks = np.flatnonzero(np.diff(voiced) > gap_sec * RATE)
    firsts = np.concatenate([voiced[:1], voiced[breaks + 1]])
    lasts = np.concatenate([voiced[breaks], voiced[-1:]]) + 1
    return list(zip(firsts.tolist(), lasts.tolist(), strict=True))


def relatency(direct: np.ndarray, latency: Callable[[float], float]) -> np.ndarray:
    """Delay each talk spurt of a gated track by ``latency(spurt start in seconds)``."""
    out = np.zeros_like(direct)
    for first, last in spurts(direct):
        shift = round(latency(first / RATE) * RATE)
        end = min(last + shift, out.size)
        out[first + shift : end] += direct[first : end - shift]
    return out

"""Tighten proposal edges depend on the audio, not on where the file starts (#1449).

A recording that begins a few seconds earlier, by any whole number of samples, holds the
same sounds at the same distances from each other, so the same words must get the same
cuts, each edge the same to within a millisecond once the offset is taken off. Edges read
off a 10 ms frame grid anchored at file time 0 move with the offset's remainder, and a
rule that flips on a frame level adds or drops a whole proposal.
"""

from __future__ import annotations

import wave
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.edits import session_air
from podcast_mcp.edits.audio_cache import JUMP_SAMPLE_RATE, WAVEFORM_SAMPLE_RATE
from podcast_mcp.edits.sound_window import BandStats
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.engines import pcm_cache
from podcast_mcp.engines.level_profile import LevelProfile, file_level_profile
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.dsp import LOW_BAND, BandShape

SYNTH_RATE = 16_000
SPEECH_DB = -24.0
ROOM_DB = -68.0
TOLERANCE_SEC = 0.001
SHIFTS_SEC = (7.313, 7.310, 7.305)
SUB_MS_SHIFTS_SEC = (7.3125, 7.31275, 7.3131875)

Words = list[tuple[str, float, float]]
Scene = dict[str, tuple[np.ndarray, Words]]


def _tone(rng: np.random.Generator, n: int, level_db: float) -> np.ndarray:
    f0 = rng.uniform(95, 210)
    t = np.arange(n) / SYNTH_RATE
    vibrato = 1 + 0.03 * np.sin(2 * np.pi * rng.uniform(3, 6) * t)
    phase = 2 * np.pi * np.cumsum(f0 * vibrato) / SYNTH_RATE
    tone = sum(np.sin(k * phase) / k for k in range(1, 7))
    return tone / np.sqrt(np.mean(tone**2)) * 10 ** (level_db / 20)


def _scene(seed: int, seconds: float) -> Scene:
    """Two talkers: words with ramped onsets and decaying tails, ums and uhs, pauses, and
    a hum in some pauses the transcript has no word for."""
    rng = np.random.default_rng(seed)
    total = round(seconds * SYNTH_RATE)
    audio = {track: np.zeros(total) for track in ("host", "guest")}
    words: dict[str, Words] = {track: [] for track in audio}
    now, who, end_t = 2.0, "host", seconds - 3.0
    while now < end_t:
        if rng.random() < 0.18:
            who = "guest" if who == "host" else "host"
            now += rng.uniform(0.3, 0.9)
        for _ in range(int(rng.integers(3, 8))):
            filler = rng.random() < 0.25
            dur = rng.uniform(0.28, 0.4) if filler else rng.uniform(0.15, 0.55)
            level = SPEECH_DB + rng.uniform(-8, 3)
            lo, hi = round(now * SYNTH_RATE), round((now + dur) * SYNTH_RATE)
            seg = _tone(rng, hi - lo, level)
            attack = max(1, round(rng.uniform(0.008, 0.06) * SYNTH_RATE))
            seg[:attack] *= np.linspace(0.05, 1.0, attack)
            audio[who][lo:hi] += seg
            n_tail = round(rng.uniform(0.02, 0.16) * SYNTH_RATE)
            fall = rng.uniform(25, 45)
            audio[who][hi : hi + n_tail] += _tone(rng, n_tail, 0.0) * 10 ** (
                np.linspace(level, level - fall, n_tail) / 20
            )
            jitter = rng.uniform(-0.02, 0.02, 2)
            text = str(rng.choice(["um", "uh"])) if filler else f"w{len(words[who])}"
            words[who].append((text, now + jitter[0], now + dur + jitter[1]))
            now += dur + (rng.uniform(0.04, 0.2) if rng.random() < 0.7 else rng.uniform(0.25, 2.0))
            if now >= end_t:
                break
        if rng.random() < 0.5:
            hum = rng.uniform(0.18, 0.3)
            lo, hi = round((now + 0.2) * SYNTH_RATE), round((now + 0.2 + hum) * SYNTH_RATE)
            audio[who][lo:hi] += _tone(rng, hi - lo, SPEECH_DB - 4.0)
            now += 0.2 + hum + rng.uniform(0.4, 0.8)
    out: Scene = {}
    for track, samples in audio.items():
        samples = samples + rng.normal(0, 10 ** (ROOM_DB / 20), total)
        assert np.max(np.abs(samples)) < 0.95
        ordered = sorted(words[track], key=lambda w: w[1])
        out[track] = (samples, [(a, max(0.0, b), max(c, b + 0.05)) for a, b, c in ordered])
    return out


def _upsample(samples: np.ndarray, factor: int) -> np.ndarray:
    spectrum = np.fft.rfft(samples)
    padded = np.zeros(samples.size * factor // 2 + 1, dtype=complex)
    padded[: spectrum.size] = spectrum
    return np.fft.irfft(padded, samples.size * factor) * factor


def _write(path: Path, samples: np.ndarray, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ints = np.rint(samples * 8388607).astype("<i4")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(3)
        handle.setframerate(rate)
        handle.writeframes(ints.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())


def _project(root: Path, scene: Scene, *, shift_sec: float, rate: int) -> EpisodeProject:
    project = EpisodeProject.create("shift", str(root))
    factor = rate // SYNTH_RATE
    lead = round(shift_sec * SYNTH_RATE)
    for track_id, (samples, words) in scene.items():
        room = np.random.default_rng(len(track_id)).normal(0, 10 ** (ROOM_DB / 20), lead)
        samples = np.concatenate([room, samples])
        if factor > 1:
            samples = _upsample(samples, factor)
            assert np.max(np.abs(samples)) < 0.99
        _write(root / "raw" / f"{track_id}.wav", samples, rate)
        duration = samples.size / rate
        project.timeline.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=duration),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"c_{track_id}",
                track_id=track_id,
                source_start=0.0,
                source_end=duration,
                timeline_start=0.0,
            )
        )
        project.transcripts.append(
            Transcript(
                track_id=track_id,
                words=[
                    TranscriptWord(text=t, start=s + lead / SYNTH_RATE, end=e + lead / SYNTH_RATE)
                    for t, s, e in words
                ],
            )
        )
    return project


@contextmanager
def _profiles_pinned_to(project: EpisodeProject) -> Iterator[None]:
    """Hold each track's whole-recording statistics at the unshifted recording's.

    A level profile is a percentile of every frame's level, and a room, speech level and
    gate verdict are read from every frame of a recording the same way, so a longer lead of
    room tone moves them by a fraction of a dB (a different share of the track is room).
    That is the recording's own level distribution; this test is about where edges sit given
    it. The first reading of a recording (the unshifted run's) is the one every later run
    gets.
    """
    pinned: dict[tuple[str, int], LevelProfile] = {}
    for track in project.timeline.tracks:
        assert track.media is not None
        path = project.workspace_path() / track.media.path
        for rate in (JUMP_SAMPLE_RATE, WAVEFORM_SAMPLE_RATE):
            pinned[(path.stem, rate)] = file_level_profile(path, sample_rate=rate)

    def read(path: Path, *_args: object, sample_rate: int, **_kwargs: object) -> LevelProfile:
        return pinned[(path.stem, sample_rate)]

    read_stats = session_air._Recording._stats
    stats: dict[tuple[str, str], BandStats] = {}

    def pinned_stats(
        self: session_air._Recording,
        band: BandShape,
        levels: np.ndarray,
        spans: list[tuple[float, float]],
    ) -> BandStats | session_air.PauseAirSkip:
        key = (self.track_id, "low" if band is LOW_BAND else "speech")
        if key not in stats:
            first = read_stats(self, band, levels, spans)
            if isinstance(first, session_air.PauseAirSkip):
                return first
            stats[key] = first
        return replace(stats[key], levels=levels)

    with (
        patch.object(pcm_cache, "file_level_profile", read),
        patch.object(session_air._Recording, "_stats", pinned_stats),
    ):
        yield


Edge = tuple[str, str, float, float]


def _kind(reason: str) -> str:
    if reason.startswith("pause"):
        return "pause"
    return "acoustic" if reason.startswith("filler:acoustic") else "filler"


def _proposals(project: EpisodeProject, edit_mode: str) -> list[Edge]:
    defaults = {
        "tighten": {"edit_mode": edit_mode, "filler_words": ["um", "uh"], "discourse_markers": []}
    }
    proposal = propose_tighten_edits(project, defaults, intensity="medium")
    return sorted((d.track_id, _kind(d.reason or ""), d.start, d.end) for d in proposal.decisions)


@dataclass(frozen=True)
class _Drift:
    missing: list[Edge]
    new: list[Edge]
    moved: list[tuple[Edge, float, float]]

    def __bool__(self) -> bool:
        return bool(self.missing or self.new or self.moved)

    def __str__(self) -> str:
        lines = [f"missing {e}" for e in self.missing] + [f"new {e}" for e in self.new]
        lines += [
            f"moved {e[0]} {e[1]} start {e[2]:.4f}: start {ds * 1000:+.1f} ms end {de * 1000:+.1f} ms"
            for e, ds, de in self.moved
        ]
        return "\n".join(lines)


def _drift(base: list[Edge], other: list[Edge], shift_sec: float, exact: frozenset[str]) -> _Drift:
    left = [(t, r, s - shift_sec, e - shift_sec) for t, r, s, e in other]
    moved: list[tuple[Edge, float, float]] = []
    missing: list[Edge] = []
    for edge in base:
        near = [
            c for c in left if c[0] == edge[0] and c[1] == edge[1] and abs(c[2] - edge[2]) < 1.0
        ]
        if not near:
            missing.append(edge)
            continue
        match = min(near, key=lambda c: abs(c[2] - edge[2]))
        left.remove(match)
        ds, de = match[2] - edge[2], match[3] - edge[3]
        if edge[1] in exact and max(abs(ds), abs(de)) >= TOLERANCE_SEC:
            moved.append((edge, ds, de))
    return _Drift(missing, left, moved)


CASES = [
    (5, "ripple", 16_000, SHIFTS_SEC + SUB_MS_SHIFTS_SEC, {"pause", "filler"}),
    (23, "mute", 16_000, SHIFTS_SEC[:1], {"filler", "acoustic"}),
    (5, "ripple", 48_000, SHIFTS_SEC[:1], {"pause", "filler"}),
]
CASE_IDS = ["ripple-16k", "mute-16k", "ripple-48k"]


def _check(
    tmp_path: Path,
    case: tuple[int, str, int, tuple[float, ...], set[str]],
    exact: frozenset[str],
) -> None:
    seed, edit_mode, rate, shifts, kinds = case
    scene = _scene(seed, 50.0)
    project = _project(tmp_path / "base", scene, shift_sec=0.0, rate=rate)
    with _profiles_pinned_to(project):
        base = _proposals(project, edit_mode)
        seen = {kind for _, kind, _, _ in base}
        assert kinds <= seen, (kinds - seen, seen)
        for n, shift_sec in enumerate(shifts):
            shifted = _proposals(
                _project(tmp_path / f"s{n}", scene, shift_sec=shift_sec, rate=rate), edit_mode
            )
            drift = _drift(base, shifted, shift_sec, exact)
            assert not drift, f"shift {shift_sec} s, {len(base)} proposals:\n{drift}"


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_filler_edges_do_not_move_with_the_file_start(
    tmp_path: Path, case: tuple[int, str, int, tuple[float, ...], set[str]]
) -> None:
    _check(tmp_path, case, frozenset({"filler", "acoustic"}))


@pytest.mark.parametrize("case", CASES[::2], ids=CASE_IDS[::2])
def test_pause_edges_do_not_move_with_the_file_start(
    tmp_path: Path, case: tuple[int, str, int, tuple[float, ...], set[str]]
) -> None:
    _check(tmp_path, case, frozenset({"pause"}))

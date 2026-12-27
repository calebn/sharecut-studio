"""A fixed matrix of three-way and two-way calls, each aligned three times (#5589)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_plan import AlignResult
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.services.app import ProjectWorkspace

STEP_SEC = 0.2


@dataclass(frozen=True)
class Case:
    repeats: int
    ppm: float
    steps: str
    tracks: int = 3
    rounds: int = 3

    @property
    def name(self) -> str:
        return f"r{self.repeats}_{self.ppm:+g}ppm_steps-{self.steps}_{self.tracks}tracks"

    @property
    def real_drift(self) -> bool:
        return abs(self.ppm) * 1e-6 * 240.0 * (self.repeats + 0.5) > 0.04


def build(case: Case, tmp_path: Path) -> ProjectWorkspace:
    stepping = case.steps != "none"
    audio = bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": case.ppm} if case.ppm else None,
        steps={"audra": STEP_SEC} if stepping else None,
        gated=("audra",),
        tail_sec={"audra": 1.0} if case.steps in ("ref", "host") else {"lana": 0.25},
        repeats=case.repeats,
    )
    if case.tracks == 2:
        audio.pop("lana")
    ws = bh.workspace(tmp_path, audio, duration_sec={n: s.size / bh.RATE for n, s in audio.items()})
    if case.steps == "host":
        next(t for t in ws.project.tracks if t.id == "audra").label = "Host"
    return ws


def runs(case: Case, tmp_path: Path) -> tuple[ProjectWorkspace, list[AlignResult]]:
    ws = build(case, tmp_path)
    return ws, [
        run_conversation_align(ws.project, defaults=load_defaults()) for _ in range(case.rounds)
    ]


def lane(result: AlignResult, track_id: str = "audra") -> tuple[str, float]:
    plan = next(p for p in result.plans if p.track_id == track_id)
    return plan.method, round(plan.offset_sec, 3)


def signature(result: AlignResult) -> tuple[str, tuple[tuple[str, str, float], ...]]:
    return re.sub(r"[+-]\d+\.\d\ds", "", result.summary()), tuple(
        (p.track_id, p.method, round(p.offset_sec, 3)) for p in result.plans
    )


LONG = [Case(5, 25.0, "lane"), Case(5, 30.0, "lane", rounds=1), Case(5, 35.0, "lane")]
STEPS = ("none", "lane", "ref", "host")
CASES = (
    [Case(1, ppm, steps) for ppm in (0.0, 25.0, 250.0, -250.0) for steps in STEPS]
    + [Case(1, ppm, steps, tracks=2) for ppm in (0.0, 250.0, -250.0) for steps in ("none", "lane")]
    + [Case(2, ppm, steps) for ppm in (0.0, 80.0, -80.0) for steps in STEPS]
)


def truth_errors(
    ws: ProjectWorkspace,
    *,
    ppm: dict[str, float],
    repeats: int,
    seed: int = 21,
    steps: dict[str, float] | None = None,
    latency: dict[str, float] | None = None,
) -> dict[str, np.ndarray]:
    """How far each lane's voiced samples land from ``caleb``'s clock, by where ``bh.call`` put them."""
    steps = {"audra": STEP_SEC} if steps is None else steps
    latency = {"audra": 0.1, "lana": 0.145} if latency is None else latency
    clips = {c.track_id: c for c in ws.project.clips}
    dry = {
        name: np.concatenate([voice] * repeats + [voice[: voice.size // 2]])
        for name, voice in bh.voices(seed).items()
    }

    def plays(mic: str, points: np.ndarray) -> np.ndarray:
        late = latency.get(mic, 0.0)
        voiced = np.flatnonzero(dry[mic])
        delay = np.full(dry[mic].size, late * bh.RATE)
        if mic in steps:
            for number, first in enumerate(np.flatnonzero(np.diff(voiced) > 1.5 * bh.RATE)[::2]):
                delay[voiced[first] + bh.RATE // 2 :] = (
                    late + steps[mic] * (number % 2 == 0)
                ) * bh.RATE
        heard = (points + delay[points] + ppm.get(mic, 0.0) * 1e-6 * points) / bh.RATE
        return np.array([clips[mic].source_to_timeline(sec) or 1e3 for sec in heard])

    errors = {}
    for mic in clips.keys() - {"caleb"}:
        voiced = np.flatnonzero(dry[mic])
        points = voiced[np.linspace(0, voiced.size - 1, 400).astype(int)]
        errors[mic] = np.abs(plays(mic, points) - plays("caleb", points))
    return errors


def share_off(errors: np.ndarray) -> float:
    """Share of a lane's voice more than 40 ms off, about where two copies start to echo."""
    return float(np.mean(errors > 0.04))


def mean_truth_error(ws: ProjectWorkspace, *, seed: int, ppm: float, repeats: int) -> float:
    """Mean seconds ``audra``'s voiced samples land from where ``bh.call`` put them, vs the reference."""
    voice = bh.voices(seed)["audra"]
    dry = np.concatenate([voice] * repeats + [voice[: voice.size // 2]])
    voiced = np.flatnonzero(dry != 0)
    delay = np.full(dry.size, 0.1 * bh.RATE)
    for number, first in enumerate(np.flatnonzero(np.diff(voiced) > 1.5 * bh.RATE)[::2]):
        delay[voiced[first] + bh.RATE // 2 :] = (0.1 + STEP_SEC * (number % 2 == 0)) * bh.RATE
    points = voiced[np.linspace(0, voiced.size - 1, 400).astype(int)]
    clip = next(c for c in ws.project.clips if c.track_id == "audra")
    errors = [
        abs(
            (clip.source_to_timeline((p + delay[p] + ppm * 1e-6 * p) / bh.RATE) or 1e3)
            - p / bh.RATE
            - 0.145
        )
        for p in points
    ]
    return float(np.mean(errors))

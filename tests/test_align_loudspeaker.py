"""Open microphones that hear the call from a loudspeaker are not out of sync (#5589)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.project.store import WriteGrantKind, write_grant

# Every mic hears both others late by the network: ``bleed[mic][voice]`` in seconds.
OPEN_MICS = {
    "caleb": {"audra": 0.15, "lana": 0.22},
    "audra": {"caleb": 0.18, "lana": 0.12},
    "lana": {"caleb": 0.2, "audra": 0.14},
}


def _unmoved(tmp_path: Path, audio: dict[str, np.ndarray]) -> str:
    """The summary of an align run that has to leave every clip where it was."""
    lengths = {track: samples.size / bh.RATE for track, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, audio, duration_sec=lengths)
        placed = {track: bh.geometry(ws, track) for track in bh.SPEAKERS}
        summary = run_conversation_align(ws.project, defaults=load_defaults()).summary()
    assert {track: bh.geometry(ws, track) for track in bh.SPEAKERS} == placed
    assert not any(clip.timing for clip in ws.project.clips)
    return summary


@pytest.mark.parametrize("seed", [7, 8, 9, 10])
def test_three_open_mics_on_loudspeakers_stay_where_they_are(tmp_path: Path, seed: int) -> None:
    assert "left in place" in _unmoved(tmp_path, bh.tracks(bleed=OPEN_MICS, seed=seed))


def _loudspeaker_call(
    seed: int, *, jitter: bool = False, gated: str | None = None, ppm: float = 80.0
) -> dict[str, np.ndarray]:
    """Every voice reaches the other mics 0.12-0.37 s late, and ``audra``'s clock runs slow.

    With ``jitter`` the network behind each loudspeaker toggles between two delays.
    """
    dry = {name: np.concatenate([voice] * 3) for name, voice in bh.voices(seed).items()}
    rng = np.random.default_rng(seed)
    out = {}
    for mic in bh.SPEAKERS:
        heard = dry[mic].copy()
        for voice in bh.SPEAKERS:
            if voice != mic:
                late, more, phase = rng.uniform((0.12, 0.05, 0.0), (0.25, 0.12, 60.0))
                gain = 10 ** (rng.uniform(-22, -14) / 20)
                heard += gain * bh.relatency(
                    dry[voice],
                    lambda sec, late=late, more=more * jitter, phase=phase: (
                        late + more * (int((sec + phase) // 40) % 2)
                    ),
                )
        if mic == gated:
            heard[dry[mic] == 0] = 0.0
        else:
            heard += 1e-4 * rng.standard_normal(heard.size)
        out[mic] = heard
    size = out["audra"].size
    slowed = np.arange(round(size * (1 + ppm * 1e-6))) * (1 - ppm * 1e-6)
    out["audra"] = np.interp(slowed, np.arange(size), out["audra"])
    return out


@pytest.mark.parametrize(
    ("seed", "jitter", "gated"),
    [(8, False, "audra"), (11, True, None), (11, True, "lana")],
)
def test_loudspeakers_behind_a_drifting_mic_do_not_move_the_others(
    tmp_path: Path, seed: int, jitter: bool, gated: str | None
) -> None:
    summary = _unmoved(tmp_path, _loudspeaker_call(seed, jitter=jitter, gated=gated))
    assert "clock drift not corrected" in summary


def _guest_on_headphones(seed: int, *, ppm: float, late_sec: float) -> dict[str, np.ndarray]:
    """The host hears the guest from a loudspeaker 0.2 s late, or 0.12 s after some pauses.

    The guest's own recorder starts ``late_sec`` before the host's and its clock runs ``ppm`` slow.
    """
    dry = bh.voices(seed)
    host, guest = dry["caleb"], dry["audra"]
    rng = np.random.default_rng(seed)
    delay = np.full(guest.size, 0.12 * bh.RATE)
    voiced = np.flatnonzero(guest)
    for number, last in enumerate(np.flatnonzero(np.diff(voiced) > 1.5 * bh.RATE)[::2]):
        delay[voiced[last] + bh.RATE // 2 :] = (0.2 if number % 2 == 0 else 0.12) * bh.RATE
    index = np.arange(guest.size)
    host += 0.08 * np.interp(index, index + delay, guest, left=0.0, right=0.0)
    host += 3e-4 * rng.standard_normal(host.size)
    late = late_sec * bh.RATE + ppm * 1e-6 * index
    grid = np.arange(round(guest.size + late.max()))
    guest += 3e-4 * rng.standard_normal(guest.size)
    return {"caleb": host, "audra": np.interp(grid, index + late, guest, left=0.0, right=0.0)}


@pytest.mark.parametrize(("seed", "ppm"), [(9, 0.0), (15, 0.0), (14, 40.0), (18, 80.0)])
def test_a_guest_placed_right_stays_when_a_loudspeaker_copy_jitters(
    tmp_path: Path, seed: int, ppm: float
) -> None:
    """The guest's file starts early, so its raw lag trails the copy; where it plays, it leads."""
    audio = _guest_on_headphones(seed, ppm=ppm, late_sec=0.3)
    lengths = {track: samples.size / bh.RATE for track, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, audio, duration_sec=lengths)
        ws.project.tracks[0].label = "Host"
        ws.project.clips[1].source_start = 0.3
        placed = [clip.model_dump() for clip in ws.project.clips]
        run_conversation_align(ws.project, defaults=load_defaults())
    assert [clip.model_dump() for clip in ws.project.clips] == placed


def _conflicting_steps(gated: tuple[str, ...]) -> dict[str, np.ndarray]:
    """A stepping lane whose pairs conflict when each lane gets one latency."""
    return bh.call(
        latency={"audra": 0.1, "lana": 0.145},
        ppm={"audra": 25.0},
        steps={"audra": 0.2},
        gated=gated,
        tail_sec={"lana": 0.25},
        repeats=5,
    )


def test_conflict_flag_stands_when_a_lane_is_heard_one_way(tmp_path: Path) -> None:
    summary = _unmoved(tmp_path, _conflicting_steps(gated=("audra",)))
    assert "bleed lag pairs conflict: caleb, audra (left in place)" in summary


def test_conflict_flag_gives_way_when_every_lane_is_heard_both_ways(tmp_path: Path) -> None:
    audio = _conflicting_steps(gated=())
    lengths = {track: samples.size / bh.RATE for track, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, audio, duration_sec=lengths)
        summary = run_conversation_align(ws.project, defaults=load_defaults()).summary()
    caleb, lana = (next(c for c in ws.project.clips if c.track_id == t) for t in ("caleb", "lana"))
    # caleb's voice at file second 60 is lana's at 60.145.
    assert caleb.source_to_timeline(60.0) == pytest.approx(
        lana.source_to_timeline(60.145), abs=bh.HOP_SEC
    )
    assert "conflict" not in summary

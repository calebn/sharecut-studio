"""A small two-speaker project whose de-bleed runs over several blocks."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole, save_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME

RATE = 8000
SECONDS = 60
BLOCKS = 4


def bleeding_voices(seconds: int = SECONDS, rate: int = RATE) -> dict[str, np.ndarray]:
    """Bursty noise on two tracks, each with 15% of the other 5 ms late."""
    rng = np.random.default_rng(3)
    size, delay = seconds * rate, rate // 200
    voice = {}
    for tid in ("host", "guest"):
        gate = np.repeat(rng.random(seconds) < 0.5, rate).astype(np.float32)
        voice[tid] = rng.standard_normal(size).astype(np.float32) * 0.1 * gate
    out = {}
    for tid, peer in (("host", "guest"), ("guest", "host")):
        bleed = np.concatenate((np.zeros(delay, np.float32), voice[peer][:-delay]))
        floor = rng.standard_normal(size).astype(np.float32) * 0.002
        out[tid] = voice[tid] + 0.15 * bleed + floor
    return out


def block_project(root: Path) -> Path:
    """Write :func:`bleeding_voices` as a project and return its file."""
    (root / "raw").mkdir(parents=True)
    project = EpisodeProject.create("ep", str(root))
    for tid, samples in bleeding_voices().items():
        pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
        with wave.open(str(root / "raw" / f"{tid}.wav"), "wb") as wf:
            wf.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            wf.writeframes(pcm.tobytes())
        media = MediaAsset(
            path=f"raw/{tid}.wav", duration_sec=SECONDS, sample_rate=RATE, channels=1
        )
        project.timeline.tracks.append(
            Track(id=tid, label=tid, role=TrackRole.DIALOGUE, media=media)
        )
        project.timeline.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=SECONDS,
                timeline_start=0.0,
            )
        )
    path = root / EPISODE_PROJECT_FILENAME
    save_project(project, path)
    return path

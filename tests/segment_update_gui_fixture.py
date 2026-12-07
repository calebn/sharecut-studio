"""Disposable Studio proof of the already-reviewed same-layout segment replacement."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tests.test_segment_update_entrypoints import _mix_pcm, _real_version

from podcast_mcp.engines.ffmpeg.runtime import resolve_ffmpeg
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, load_project, save_project
from podcast_mcp.services.document_sync import submit_segment_insert


def create(root: Path, copies: int) -> Path:
    project = EpisodeProject.create("episode", str(root))
    project.ensure_dirs()
    subprocess.run(
        [
            resolve_ffmpeg(),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=mono:sample_rate=48000:duration=10",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(root / "raw" / "host.wav"),
        ],
        check=True,
        capture_output=True,
    )
    project.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10),
        )
    ]
    project.clips = [
        Clip(id="lead", track_id="host", source_start=0, source_end=4, timeline_start=0)
    ]
    path = save_project(project)
    first = _real_version(root / "first-version", 330)
    for position in (1.0, 4.0)[:copies]:
        submit_segment_insert(path, first.id, position, version=first.version, placement="own_lane")
    _real_version(root / "second-version", 510)
    return path


def render(path: Path, proof: Path) -> None:
    _mix_pcm(load_project(path), proof)


if __name__ == "__main__":
    if sys.argv[1] == "create":
        print(create(Path(sys.argv[2]).resolve(), int(sys.argv[3])))
    else:
        render(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve())

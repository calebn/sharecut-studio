"""Disposable Studio proof of the already-reviewed same-layout segment replacement.

It must stay importable without the dev extras, because the e2e job installs only the gui extra.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg.runtime import resolve_ffmpeg
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import HostPerson, acting_as
from podcast_mcp.pipeline import steps
from podcast_mcp.segments.model import (
    SEGMENT_JSON,
    MediaEntry,
    SegmentClip,
    SegmentFile,
    segment_id_for,
    segment_json,
)
from podcast_mcp.segments.store import SegmentStore, sha256_file
from podcast_mcp.services.document_sync import submit_segment_insert


def _real_version(root: Path, frequency: int) -> SegmentFile:
    root.mkdir()
    audio = root / "clip-01.flac"
    subprocess.run(
        [
            resolve_ffmpeg(),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={frequency}:duration=2:sample_rate=48000",
            "-ac",
            "1",
            str(audio),
        ],
        check=True,
        capture_output=True,
    )
    name = "Season intro"
    segment = SegmentFile(
        id=segment_id_for(name),
        name=name,
        kind="intro",
        role=TrackRole.INTRO,
        clips=[SegmentClip(audio=audio.name, offset_sec=0, duration_sec=2, fade_in_ms=15)],
        media={audio.name: MediaEntry(sha256=sha256_file(audio), bytes=audio.stat().st_size)},
    )
    (root / SEGMENT_JSON).write_text(segment_json(segment), encoding="utf-8")
    result = SegmentStore().add(root)
    return SegmentStore().get(result.id, result.version)


def _mix_pcm(project: EpisodeProject, proof: Path) -> bytes:
    defaults = load_defaults()
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)
    shutil.copyfile(premix_path(project), proof)
    return subprocess.run(
        [
            resolve_ffmpeg(),
            "-v",
            "error",
            "-i",
            str(proof),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            "48000",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    ).stdout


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
    with acting_as(HostPerson("studio", "e2e-fixture")):
        for position in (1.0, 4.0)[:copies]:
            submit_segment_insert(
                path, first.id, position, version=first.version, placement="own_lane"
            )
    _real_version(root / "second-version", 510)
    return path


def render(path: Path, proof: Path) -> None:
    _mix_pcm(load_project(path), proof)


if __name__ == "__main__":
    if sys.argv[1] == "create":
        print(create(Path(sys.argv[2]).resolve(), int(sys.argv[3])))
    else:
        render(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve())

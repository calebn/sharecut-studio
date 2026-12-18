from __future__ import annotations

from random import Random

from tests.video_fixtures import lane_clip, lane_project, make_camera, media_file, sync_to

from podcast_mcp.engines.video_captions import CaptionCue, CaptionLine, CaptionWord
from podcast_mcp.models import EpisodeProject, MediaStorage, Shot
from podcast_mcp.models.video import ProgramOutput

OUTPUT_ID = "main"
TICK_HZ = 48_000


def tick_time(ticks: int) -> float:
    return ticks / TICK_HZ


def caption_cue(index: int, start: float, end: float, text: str) -> CaptionCue:
    line = CaptionLine(tuple(CaptionWord(w, start, end) for w in text.split()))
    return CaptionCue(index, start, end, (line,))


def fingerprint(project: EpisodeProject) -> EpisodeProject:
    for source in project.sources:
        if source.video is not None:
            source.storage = MediaStorage(mode="reference", quick_fp=f"fp-{source.id}")
    return project


def with_output(
    project: EpisodeProject, aspect: str = "16:9", preset: str | None = "youtube_1080p"
) -> EpisodeProject:
    project.timeline.program.outputs = [ProgramOutput(id=OUTPUT_ID, aspect=aspect, preset=preset)]
    return fingerprint(project)


def plan_project(length: float, cameras: int = 1) -> EpisodeProject:
    rigs = [
        make_camera(f"cam{c}", [media_file(f"cam{c}-m0", sync_to(f"cam{c}-m0"))])
        for c in range(cameras)
    ]
    shots = [Shot(id="s0", start=0.0, end=length, cam="cam0")]
    return with_output(lane_project([lane_clip("c1", 0.0, 0.0, length)], cameras=rigs, shots=shots))


def seam_project() -> EpisodeProject:
    clips = [lane_clip("a", 0.0, 0.0, 10.02), lane_clip("b", 10.02, 14.0, 30.0)]
    project = lane_project(clips, shots=[Shot(id="s0", start=0.0, end=26.0, cam="cam0")])
    return with_output(project, preset=None)


def random_project(rng: Random) -> EpisodeProject:
    count = rng.randint(2, 3)
    rigs = [
        make_camera(
            f"cam{c}",
            [media_file(f"cam{c}-m0", sync_to(f"cam{c}-m0", f"lead-{c}", 2.0 + 0.37 * c))],
            track_id=f"track-{c}",
        )
        for c in range(count)
    ]
    length = 150 * TICK_HZ
    clips = [
        lane_clip(
            f"c{c}", 0.0, 0.0, tick_time(length), track_id=f"track-{c}", source_id=f"lead-{c}"
        )
        for c in range(count)
    ]
    shots: list[Shot] = []
    at = 0
    while at < length:
        end = min(length, at + rng.randint(2 * TICK_HZ, 12 * TICK_HZ))
        shots.append(
            Shot(
                id=f"s{len(shots)}",
                start=tick_time(at),
                end=tick_time(end),
                cam=f"cam{rng.randrange(count)}",
            )
        )
        at = end
    project = lane_project(clips, cameras=rigs, leads=count, shots=shots)
    return with_output(project)

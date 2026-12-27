from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise
from random import Random
from typing import Any, Literal

from tests.video_fixtures import (
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    room_tone_source,
    sync_to,
)

from podcast_mcp.engines.video_captions import CaptionCue, CaptionLine, CaptionWord
from podcast_mcp.models import Camera, EpisodeProject, MediaStorage, Shot, SourceRecording
from podcast_mcp.models.video import Aspect, FrameBox, Overlay, ProgramOutput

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
    project: EpisodeProject,
    aspect: Aspect = "16:9",
    preset: str | None = "youtube_1080p",
    fps: tuple[int, int] = (30000, 1001),
) -> EpisodeProject:
    project.timeline.program.outputs = [
        ProgramOutput(id=OUTPUT_ID, aspect=aspect, preset=preset, fps_num=fps[0], fps_den=fps[1])
    ]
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


ShotGrid = Literal["tick", "frame2997", "float"]


def _snap_edge(rng: Random, ticks: int, grid: ShotGrid) -> float:
    if grid == "frame2997":
        return round(tick_time(ticks) * 30000 / 1001) * 1001 / 30000
    if grid == "float":
        return tick_time(ticks) + rng.uniform(-0.3, 0.3)
    return tick_time(ticks)


def random_project(rng: Random, *, shot_grid: ShotGrid = "tick") -> EpisodeProject:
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
    edges = [0]
    while edges[-1] < length:
        edges.append(min(length, edges[-1] + rng.randint(2 * TICK_HZ, 12 * TICK_HZ)))
    times = [tick_time(t) if t in (0, length) else _snap_edge(rng, t, shot_grid) for t in edges]
    shots = [
        Shot(id=f"s{i}", start=a, end=b, cam=f"cam{rng.randrange(count)}")
        for i, (a, b) in enumerate(pairwise(times))
    ]
    project = lane_project(clips, cameras=rigs, leads=count, shots=shots)
    return with_output(project)


Case = tuple[EpisodeProject, dict[str, Any]]


def _stream(project: EpisodeProject, source_id: str, **update: Any) -> None:
    source = next(s for s in project.sources if s.id == source_id)
    assert source.video is not None
    source.video = source.video.model_copy(update=update)


def _rigs(
    count: int,
    *,
    durations: dict[int, float] | None = None,
    track_of: Callable[[int], int] = lambda c: 0,
) -> list[tuple[Camera, list[SourceRecording]]]:
    return [
        make_camera(
            f"cam{c}",
            [
                media_file(
                    f"cam{c}-m0",
                    sync_to(f"cam{c}-m0", f"lead-{track_of(c)}"),
                    duration=(durations or {}).get(c, 700.0),
                )
            ],
            track_id=f"track-{track_of(c)}",
        )
        for c in range(count)
    ]


def _single() -> Case:
    return plan_project(10.0), {}


def _cut_mid_shot() -> Case:
    return seam_project(), {}


def _seam_on_a_tie() -> Case:
    seam = tick_time(484484)
    clips = [lane_clip("a", 0.0, 0.0, seam), lane_clip("b", seam, 14.0, 30.0)]
    project = lane_project(clips, shots=[Shot(id="s0", start=0.0, end=26.0, cam="cam0")])
    return with_output(project, preset=None), {}


def _chunk_crossing() -> Case:
    return plan_project(150.0), {}


def _hole_hold_short() -> Case:
    clips = [lane_clip("a", 0.0, 0.0, 10.0), lane_clip("b", 10.3, 14.0, 30.0)]
    shots = [Shot(id="s0", start=0.0, end=20.0, cam="cam0")]
    return with_output(lane_project(clips, shots=shots)), {}


def _hole_long_angle() -> Case:
    clips = [
        lane_clip("a", 0.0, 0.0, 10.0),
        lane_clip("b", 13.0, 14.0, 30.0),
        lane_clip("g", 0.0, 0.0, 30.0, track_id="track-1"),
    ]
    rigs = _rigs(2, track_of=lambda c: c)
    shots = [Shot(id="s0", start=0.0, end=20.0, cam="cam0")]
    return with_output(lane_project(clips, cameras=rigs, leads=2, shots=shots)), {}


def _no_camera_slate() -> Case:
    project = plan_project(10.0)
    project.timeline.cameras[0].media[0].sync[0].confidence = 1.0
    return project, {}


def _pad_continuity() -> Case:
    clips = [
        lane_clip("a", 0.0, 0.0, 10.0),
        lane_clip("pad", 10.0, 0.0, 2.0, source_id="room-tone-track-0"),
        lane_clip("b", 12.0, 12.0, 20.0),
    ]
    shots = [Shot(id="s0", start=0.0, end=20.0, cam="cam0")]
    project = lane_project(clips, shots=shots, extra_sources=[room_tone_source()])
    return with_output(project), {}


def _layouts() -> Case:
    shots = [
        Shot(id="s0", start=0.0, end=4.0, cam="cam0", also=["cam1"]),
        Shot(id="s1", start=4.0, end=8.0, cam="cam0", also=["cam1", "cam2"]),
        Shot(id="s2", start=8.0, end=12.0, cam="cam0", also=["cam1", "cam2", "cam3"]),
    ]
    rigs = _rigs(4, durations={3: 12.0})
    clips = [lane_clip("c1", 0.0, 0.0, 12.0)]
    return with_output(lane_project(clips, cameras=rigs, shots=shots)), {}


def _layouts_5_to_9() -> Case:
    shots = [
        Shot(
            id=f"s{n}",
            start=2.0 * i,
            end=2.0 * (i + 1),
            cam="cam0",
            also=[f"cam{c}" for c in range(1, n)],
        )
        for i, n in enumerate(range(5, 10))
    ]
    clips = [lane_clip("c1", 0.0, 0.0, 10.0)]
    return with_output(lane_project(clips, cameras=_rigs(9), shots=shots)), {}


def _vertical() -> Case:
    project = plan_project(10.0)
    with_output(project, aspect="9:16", preset="social_vertical")
    project.timeline.program.shots[0].framing = {"9:16": FrameBox(aspect="9:16", cx=0.3)}
    return project, {}


def _shown_whole() -> Case:
    """An upright phone in a wide show, alone and in a split beside a camera that fills its half."""
    project = plan_project(10.0, cameras=2)
    _stream(project, "cam0-m0", width=1080, height=1920)
    whole = FrameBox(aspect="16:9", cx=0.2, zoom=2.0, whole=True)
    project.timeline.cameras[0].framing = {"16:9": whole}
    project.timeline.program.shots = [
        Shot(id="s0", start=0.0, end=5.0, cam="cam0"),
        Shot(id="s1", start=5.0, end=10.0, cam="cam1", also=["cam0"]),
    ]
    return project, {}


def _vfr_and_2997() -> Case:
    shots = [
        Shot(id="s0", start=0.0, end=5.0, cam="cam0"),
        Shot(id="s1", start=5.0, end=10.0, cam="cam1"),
    ]
    project = lane_project([lane_clip("c1", 0.0, 0.0, 10.0)], cameras=_rigs(2), shots=shots)
    _stream(project, "cam0-m0", fps_num=2997, fps_den=100, vfr=True)
    _stream(project, "cam1-m0", fps_num=25, fps_den=1)
    return with_output(project), {}


def _drift_ppm() -> Case:
    rig = make_camera("cam0", [media_file("cam0-m0", sync_to("cam0-m0", drift_ppm=500.0))])
    shots = [Shot(id="s0", start=0.0, end=20.0, cam="cam0")]
    clips = [lane_clip("c1", 0.0, 0.0, 20.0)]
    return with_output(lane_project(clips, cameras=[rig], shots=shots)), {}


def _captions_overlays() -> Case:
    project = plan_project(10.0)
    project.timeline.program.overlays = [
        Overlay(id="o", kind="lower_third", start=2.0, end=6.0, ref="name-card", z=2)
    ]
    cues = [caption_cue(1, 0.5, 3.2, "hello there"), caption_cue(2, 3.4, 7.0, "and welcome")]
    return project, {
        "caption_cues": cues,
        "caption_style": "style-1",
        "overlay_content": {"name-card": "sha256:" + "cd" * 32},
    }


GOLDEN_CASES: dict[str, Callable[[], Case]] = {
    "single_camera_identity": _single,
    "cut_mid_shot": _cut_mid_shot,
    "seam_on_a_tie": _seam_on_a_tie,
    "chunk_crossing": _chunk_crossing,
    "hole_hold_short": _hole_hold_short,
    "hole_long_angle": _hole_long_angle,
    "no_camera_slate": _no_camera_slate,
    "pad_continuity": _pad_continuity,
    "layouts_2_3_4": _layouts,
    "layouts_5_to_9": _layouts_5_to_9,
    "vertical_9x16": _vertical,
    "shown_whole": _shown_whole,
    "vfr_and_2997": _vfr_and_2997,
    "drift_ppm": _drift_ppm,
    "captions_overlays": _captions_overlays,
}

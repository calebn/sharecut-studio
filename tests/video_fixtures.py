from __future__ import annotations

from dataclasses import dataclass

from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    MediaStorage,
    Program,
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
)
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.models.episode import ClipMuteRegion, MediaAsset
from podcast_mcp.models.video import Overlay, SyncMethod, SyncStep
from podcast_mcp.project.store import snapshot_from_project, snapshot_json_chunks

CHAPTER_SEC = 300.0
SHOTS_PER_HOUR = 400


@dataclass(frozen=True)
class VideoLayout:
    sources: list[SourceRecording]
    cameras: list[Camera]
    program: Program


def stream_info(duration_sec: float) -> VideoStreamInfo:
    return VideoStreamInfo(
        codec="h264",
        width=1920,
        height=1080,
        fps_num=30000,
        fps_den=1001,
        duration_sec=duration_sec,
        frame_count=int(duration_sec * 30000 / 1001),
        pix_fmt="yuv420p",
        color={"space": "bt709", "range": "tv"},
    )


def camera_source(source_id: str, duration_sec: float) -> SourceRecording:
    return SourceRecording(
        id=source_id,
        path=f"raw/{source_id}.mp4",
        label=source_id,
        duration_sec=duration_sec,
        video=stream_info(duration_sec),
        storage=MediaStorage(mode="reference", quick_fp="q" * 16, size_bytes=1_500_000_000),
    )


def lead_source(index: int, duration_sec: float) -> SourceRecording:
    return SourceRecording(
        id=f"lead-{index}",
        path=f"raw/lead-{index}.wav",
        speaker=f"Speaker {index}",
        duration_sec=duration_sec,
        sample_rate=48000,
        channels=1,
    )


def dialogue_track(index: int) -> Track:
    return Track(
        id=f"track-{index}",
        label=f"Speaker {index}",
        media=MediaAsset(path=f"raw/lead-{index}.wav", duration_sec=1.0),
    )


def sync_row(
    media_id: str, lead_source_id: str, offset_sec: float, confidence: float
) -> CameraSync:
    return CameraSync(
        id=f"{media_id}:{lead_source_id}",
        lead_source_id=lead_source_id,
        offset_sec=offset_sec,
        drift_ppm=12.5,
        method="audio",
        confidence=confidence,
    )


def synthetic_cameras(
    hours: float, cams: int, leads: int, confidence: float = 6.0
) -> tuple[list[SourceRecording], list[Camera]]:
    total = hours * 3600.0
    chapters = max(1, round(total / CHAPTER_SEC))
    sources: list[SourceRecording] = []
    cameras: list[Camera] = []
    for c in range(cams):
        media: list[CameraMedia] = []
        for k in range(chapters):
            media_id = f"cam{c}-ch{k:02d}"
            sources.append(camera_source(media_id, CHAPTER_SEC))
            media.append(
                CameraMedia(
                    id=media_id,
                    source_id=media_id,
                    kind="chapter",
                    sync=[sync_row(media_id, f"lead-{c % leads}", 0.25 + c, confidence)],
                )
            )
        cameras.append(
            Camera(
                id=f"cam{c}",
                label=f"Camera {c + 1}",
                follows_track_id=f"track-{c % leads}",
                media=media,
                wide=c == 0,
            )
        )
    return sources, cameras


def shot_boundary(index: int, count: int, total: float) -> float:
    if index >= count:
        return total
    return round(index * total / count + (index % 7) * 0.137, 3)


def synthetic_program(hours: float, cams: int) -> Program:
    total = hours * 3600.0
    count = round(hours * SHOTS_PER_HOUR)
    shots = [
        Shot(
            id=f"shot-{i:04d}",
            start=shot_boundary(i, count, total),
            end=shot_boundary(i + 1, count, total),
            cam=f"cam{i % cams}",
            source="pinned" if i % 25 == 0 else "auto",
            reviewed=i % 50 == 0,
        )
        for i in range(count)
    ]
    overlays = [
        Overlay(
            id=f"ov-{i}", kind="still", start=i * 600.0, end=i * 600.0 + 5.0, ref="raw/card.png"
        )
        for i in range(int(total // 600))
    ]
    return Program(shots=shots, overlays=overlays)


def big_program(hours: float = 1.0, cams: int = 3) -> VideoLayout:
    sources, cameras = synthetic_cameras(hours, cams, leads=cams)
    return VideoLayout(sources, cameras, synthetic_program(hours, cams))


def audio_project(workspace: str, leads: int = 3, duration_sec: float = 3600.0) -> EpisodeProject:
    project = EpisodeProject.create("video-fixture", workspace)
    project.sources = [lead_source(i, duration_sec) for i in range(leads)]
    project.timeline.tracks = [dialogue_track(i) for i in range(leads)]
    return project


def apply_layout(project: EpisodeProject, layout: VideoLayout) -> EpisodeProject:
    project.sources = [*project.sources, *layout.sources]
    project.timeline.cameras = list(layout.cameras)
    project.timeline.program = layout.program.model_copy(deep=True)
    return project


def video_project(workspace: str, hours: float = 1.0, cams: int = 3) -> EpisodeProject:
    return apply_layout(
        audio_project(workspace, leads=cams, duration_sec=hours * 3600.0), big_program(hours, cams)
    )


def strip_video(project: EpisodeProject) -> EpisodeProject:
    plain = project.model_copy(deep=True)
    plain.sources = [s for s in plain.sources if s.video is None]
    plain.timeline.cameras = []
    plain.timeline.program = Program()
    return plain


def snapshot_bytes(project: EpisodeProject) -> bytes:
    return b"".join(snapshot_json_chunks(snapshot_from_project(project)))


LEAD_TRACK = "track-0"
LEAD_SOURCE = "lead-0"
CAMERA_ID = "cam0"


def lane_clip(
    clip_id: str,
    timeline_start: float,
    source_start: float,
    source_end: float,
    *,
    track_id: str = LEAD_TRACK,
    source_id: str | None = None,
    timing: ClipTiming | None = None,
    mute_regions: list[ClipMuteRegion] | None = None,
) -> Clip:
    return Clip(
        id=clip_id,
        track_id=track_id,
        source_start=source_start,
        source_end=source_end,
        timeline_start=timeline_start,
        source_id=source_id,
        timing=timing,
        mute_regions=mute_regions or [],
    )


def sync_to(
    media_id: str,
    lead_source_id: str = LEAD_SOURCE,
    offset_sec: float = 2.0,
    *,
    confidence: float = 6.0,
    method: SyncMethod = "audio",
    confirmed: bool = False,
    drift_ppm: float = 0.0,
    steps: tuple[tuple[float, float], ...] = (),
    lip_offset_ms: float = 0.0,
) -> CameraSync:
    return CameraSync(
        id=f"{media_id}:{lead_source_id}",
        lead_source_id=lead_source_id,
        offset_sec=offset_sec,
        drift_ppm=drift_ppm,
        steps=[SyncStep(at_sec=at, delta_sec=delta) for at, delta in steps],
        lip_offset_ms=lip_offset_ms,
        method=method,
        confidence=confidence,
        confirmed=confirmed,
    )


def media_file(
    media_id: str,
    *rows: CameraSync,
    start_pts: float = 0.0,
    duration: float = 700.0,
) -> tuple[CameraMedia, SourceRecording]:
    source = camera_source(media_id, duration)
    assert source.video is not None
    source.video = source.video.model_copy(update={"start_pts_sec": start_pts})
    return CameraMedia(id=media_id, source_id=media_id, sync=list(rows)), source


def make_camera(
    camera_id: str,
    media: list[tuple[CameraMedia, SourceRecording]],
    *,
    track_id: str = LEAD_TRACK,
    wide: bool = False,
) -> tuple[Camera, list[SourceRecording]]:
    camera = Camera(
        id=camera_id,
        label=camera_id,
        follows_track_id=track_id,
        media=[m for m, _ in media],
        wide=wide,
    )
    return camera, [s for _, s in media]


def lane_project(
    clips: list[Clip],
    *,
    cameras: list[tuple[Camera, list[SourceRecording]]] | None = None,
    leads: int = 1,
    shots: list[Shot] | None = None,
    extra_sources: list[SourceRecording] | None = None,
) -> EpisodeProject:
    project = EpisodeProject.create("video-rig", "/tmp/video-rig")
    project.sources = [lead_source(i, 600.0) for i in range(leads)]
    project.timeline.tracks = [dialogue_track(i) for i in range(leads)]
    for track in project.timeline.tracks:
        assert track.media is not None
        track.media.duration_sec = 600.0
    project.timeline.clips = clips
    chosen = cameras
    if chosen is None:
        chosen = [make_camera(CAMERA_ID, [media_file("cam0-m0", sync_to("cam0-m0"))])]
    for camera, sources in chosen:
        project.timeline.cameras.append(camera)
        project.sources.extend(sources)
    project.sources.extend(extra_sources or [])
    project.timeline.program = Program(shots=shots or [])
    return project


def room_tone_source(track_id: str = LEAD_TRACK) -> SourceRecording:
    return SourceRecording(
        id=f"room-tone-{track_id}",
        path=f"raw/room-tone/{track_id}.wav",
        duration_sec=30.0,
        sample_rate=48000,
        channels=1,
    )

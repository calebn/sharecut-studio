"""Export shows the camera the preview shows, whatever each camera recorded (#6038)."""

from __future__ import annotations

import itertools
import random
from pathlib import Path

import pytest

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import FrameRate
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    FrameBox,
    Overlay,
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_handoff import build_handoff_spec
from podcast_mcp.services.media._video_render_sources import (
    ResolvedSlice,
    resolve_camera_sources,
    resolve_chunk_shot_slices,
    resolve_social_shot_slices,
)
from podcast_mcp.services.media.video_export import (
    plan_project_social_clip,
    plan_project_video_export,
)
from podcast_mcp.services.media.video_render import VideoRenderService
from podcast_mcp.util.coded_error import CodedValueError

_PROBE = VideoEncoderProbe("hw", "h264_videotoolbox", "ok", ("h264_videotoolbox",), (), "a" * 64)
_FPS = FrameRate(30, 1)
_LENGTH = 20.0


def _camera(cam_id: str, *, starts: float, wide: bool = False, synced: bool = True) -> Camera:
    """A camera whose file begins *starts* seconds into the episode."""
    sync = CameraSync(
        id=f"{cam_id}_sync",
        lead_source_id="lead",
        offset_sec=-starts,
        method="manual",
        confidence=9.0,
    )
    media = CameraMedia(id=f"{cam_id}_m", source_id=cam_id, sync=[sync] if synced else [])
    return Camera(id=cam_id, label=cam_id, follows_track_id="host", wide=wide, media=[media])


def _episode(
    root: Path, cameras: list[tuple[Camera, float]], shots: list[Shot]
) -> ProjectWorkspace:
    """*cameras* pairs each camera with how many seconds it recorded."""
    (root / "raw").mkdir(parents=True)
    project = EpisodeProject.create("Picture", str(root))
    project.sources = [SourceRecording(id="lead", path="raw/lead.wav", duration_sec=_LENGTH)]
    for cam, seconds in cameras:
        (root / "raw" / f"{cam.id}.mp4").write_bytes(b"camera")
        info = VideoStreamInfo(
            codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=seconds
        )
        project.sources.append(
            SourceRecording(id=cam.id, path=f"raw/{cam.id}.mp4", duration_sec=seconds, video=info)
        )
    project.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/lead.wav", duration_sec=_LENGTH))
    ]
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="lead",
            source_start=0.0,
            source_end=_LENGTH,
            timeline_start=0.0,
        )
    ]
    project.timeline.duration_sec = _LENGTH
    project.timeline.cameras = [cam for cam, _ in cameras]
    project.timeline.program.shots = shots
    return ProjectWorkspace.open(save_project(project))


def _program(ws: ProjectWorkspace) -> list[ResolvedSlice]:
    plan = plan_project_video_export(ws, preset_id="youtube_1080p", probe=_PROBE)
    sources = resolve_camera_sources(ws, ws.path.parent.resolve())
    timeline = SessionTimeline(ws.project, frozen=True)
    return [
        piece
        for spec, entry in zip(plan.chunks, plan.render_plan.entries, strict=True)
        for piece in resolve_chunk_shot_slices(ws.project, sources, timeline, spec, entry)
    ]


def _clip(ws: ProjectWorkspace, start: float, end: float) -> list[ResolvedSlice]:
    plan = plan_project_social_clip(
        ws, clip_id="c", start_sec=start, end_sec=end, write_sidecar=False, probe=_PROBE
    )
    sources = resolve_camera_sources(ws, ws.path.parent.resolve())
    timeline = SessionTimeline(ws.project, frozen=True)
    return list(resolve_social_shot_slices(ws.project, sources, timeline, plan, _FPS))


def _shown(slices: list[ResolvedSlice]) -> list[tuple[str, float]]:
    return [
        ("black" if sl.source_mode == "slate" else sl.source_id, round(sl.chunk.duration_sec, 2))
        for sl in slices
    ]


def _random_episode(root: Path, seed: int) -> ProjectWorkspace:
    """Three cameras that start and stop at different times, and shots with gaps."""
    rng = random.Random(seed)
    cameras = [
        (_camera(name, starts=rng.uniform(0, 8), wide=rng.random() < 0.3), rng.uniform(3, 18))
        for name in ("a", "b", "c")
    ]
    edges = sorted({0.0, _LENGTH, *(round(rng.uniform(0, _LENGTH), 2) for _ in range(6))})
    shots = [
        Shot(id=f"s{n}", start=lo, end=hi, cam=rng.choice("abc"))
        for n, (lo, hi) in enumerate(itertools.pairwise(edges))
        if rng.random() < 0.8
    ]
    return _episode(root, cameras, shots)


def test_a_camera_that_stopped_gives_way_to_another(tmp_path: Path) -> None:
    ws = _episode(
        tmp_path / "ep",
        [(_camera("a", starts=0.0), 5.0), (_camera("b", starts=0.0), _LENGTH)],
        [Shot(id="s1", start=0.0, end=_LENGTH, cam="a")],
    )
    cameras = [name for name, _ in _shown(_program(ws))]
    assert "black" not in cameras
    assert cameras[-1] == "b"
    assert [name for name, _ in _shown(_clip(ws, 10.0, 14.0))] == ["b"]


def test_a_clip_does_not_guess_the_place_of_an_unsynced_camera(tmp_path: Path) -> None:
    ws = _episode(
        tmp_path / "ep",
        [(_camera("a", starts=0.0, synced=False), _LENGTH), (_camera("b", starts=0.0), _LENGTH)],
        [Shot(id="s1", start=0.0, end=_LENGTH, cam="a")],
    )
    assert _shown(_clip(ws, 2.0, 6.0)) == [("b", 4.0)]


def test_the_picture_is_black_only_when_no_camera_recorded(tmp_path: Path) -> None:
    ws = _episode(
        tmp_path / "ep",
        [(_camera("a", starts=0.0), 5.0), (_camera("b", starts=12.0), 8.0)],
        [Shot(id="s1", start=0.0, end=_LENGTH, cam="a")],
    )
    names = [name for name, _ in _shown(_program(ws))]
    assert names[0] == "a"
    assert "black" in names
    assert names[-1] == "b"


def test_audio_without_a_camera_sync_is_black_not_a_guess(tmp_path: Path) -> None:
    """An ad laid between two parts of the recording: no camera was synced to it."""
    ws = _episode(
        tmp_path / "ep",
        [(_camera("a", starts=0.0), _LENGTH), (_camera("b", starts=0.0), _LENGTH)],
        [Shot(id="s1", start=0.0, end=_LENGTH, cam="a", also=["b"])],
    )
    ws.project.sources.append(SourceRecording(id="ad", path="raw/ad.wav", duration_sec=6.0))
    spans = [("lead", 0.0, 7.0, 0.0), ("ad", 0.0, 6.0, 7.0), ("lead", 7.0, 14.0, 13.0)]
    ws.project.timeline.clips = [
        Clip(
            id=f"c{n}",
            track_id="host",
            source_id=source,
            source_start=lo,
            source_end=hi,
            timeline_start=at,
        )
        for n, (source, lo, hi, at) in enumerate(spans)
    ]
    slices = _program(ProjectWorkspace.open(save_project(ws.project)))
    assert _shown(slices) == [("a", 7.0), ("black", 6.0), ("a", 7.0)]


def test_a_clip_no_camera_recorded_is_refused(tmp_path: Path) -> None:
    ws = _episode(
        tmp_path / "ep",
        [(_camera("a", starts=0.0, synced=False), _LENGTH), (_camera("b", starts=0.0), 5.0)],
        [Shot(id="s1", start=0.0, end=_LENGTH, cam="a")],
    )
    service = VideoRenderService(probe=_PROBE)
    service.check_project_social_clip(ws, "c", 1.0, 4.0)
    with pytest.raises(CodedValueError, match="No synced camera recorded this part"):
        service.check_project_social_clip(ws, "c", 10.0, 14.0)

    # A still over that part is a picture, so the clip is worth making.
    ws.project.timeline.program.overlays = [
        Overlay(id="o1", kind="still", start=9.0, end=15.0, ref="b")
    ]
    service.check_project_social_clip(ws, "c", 10.0, 14.0)


def test_two_shots_of_one_camera_keep_their_own_framing(tmp_path: Path) -> None:
    close = FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=2.0)
    ws = _episode(
        tmp_path / "ep",
        [(_camera("a", starts=0.0), _LENGTH)],
        [
            Shot(id="s1", start=0.0, end=8.0, cam="a"),
            Shot(id="s2", start=8.0, end=_LENGTH, cam="a", framing={"16:9": close}),
        ],
    )
    slices = _program(ws)
    assert [round(sl.chunk.duration_sec, 2) for sl in slices] == [8.0, 12.0]
    assert slices[0].crop != slices[1].crop


@pytest.mark.parametrize("seed", range(12))
def test_every_frame_comes_from_the_camera_the_preview_shows(tmp_path: Path, seed: int) -> None:
    ws = _random_episode(tmp_path / "ep", seed)
    timeline = SessionTimeline(ws.project, frozen=True)
    slices = _program(ws)

    assert len({sl.source_id for sl in slices if sl.source_mode != "slate"}) >= 1
    assert sum(sl.chunk.frame_count for sl in slices) == round(_LENGTH * _FPS.fps)
    for sl in slices:
        shown = timeline.picture_at((sl.chunk.start_sec + sl.chunk.end_sec) / 2)
        exported = None if sl.source_mode == "slate" else sl.source_id
        assert exported == shown.camera_id, sl.chunk


@pytest.mark.parametrize("seed", range(12))
def test_a_hand_off_lists_the_cameras_the_edit_shows(tmp_path: Path, seed: int) -> None:
    ws = _random_episode(tmp_path / "ep", seed)
    timeline = SessionTimeline(ws.project, frozen=True)
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    clips = [
        (c.timeline_start_sec, c.timeline_start_sec + c.duration_sec, c.camera_id)
        for c in spec.video_clips
    ]
    assert clips
    for n in range(200):
        at = (n + 0.5) * _LENGTH / 200
        listed = [cam for lo, hi, cam in clips if lo < at < hi]
        near_edge = any(abs(at - edge) < 0.06 for lo, hi, _ in clips for edge in (lo, hi))
        if not near_edge:
            shown = timeline.picture_at(at).camera_id
            assert listed == ([] if shown is None else [shown]), at


def test_a_hand_off_keeps_an_unsynced_camera_at_its_own_time(tmp_path: Path) -> None:
    """One offset lines the file up in the editor, also after another camera had the picture."""
    ws = _episode(
        tmp_path / "ep",
        [(_camera("a", starts=0.0, synced=False), 12.0), (_camera("b", starts=0.0), 5.0)],
        [Shot(id="s1", start=0.0, end=_LENGTH, cam="a")],
    )
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    listed = [
        (c.camera_id, c.timeline_start_sec, c.duration_sec, c.source_start_sec)
        for c in spec.video_clips
    ]
    assert listed[0] == ("b", 0.0, 5.0, 0.0)
    assert {cam for cam, *_ in listed[1:]} <= {"a", "b"}
    own = [row for row in listed if row[0] == "a"]
    assert own
    assert all(source == pytest.approx(at, abs=0.05) for _, at, _, source in own)
    assert own[-1][1] + own[-1][2] == pytest.approx(12.0, abs=0.05)


def test_a_hand_off_works_beside_a_camera_without_a_file(tmp_path: Path) -> None:
    empty = Camera(id="a", label="a", follows_track_id="host", media=[])
    ws = _episode(
        tmp_path / "ep",
        [(empty, 5.0), (_camera("b", starts=0.0), 5.0)],
        [Shot(id="s1", start=0.0, end=4.0, cam="b")],
    )
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    assert {c.camera_id for c in spec.video_clips} == {"b"}

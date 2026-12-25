"""A landed camera segment in the list of cameras (VID-14)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    EpisodeProject,
    FrameBox,
    Program,
    SourceRecording,
    Track,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    LandVideoSegmentResult,
    SegmentLedgerAnchor,
    VideoSegmentSpec,
    land_video_segment,
)


def _save_project_fixture(workspace: Path, *, with_video: bool) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Segment Landing Route Ep", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead_audio",
            path="raw/lead.wav",
            speaker="Host",
            duration_sec=120.0,
            channels=1,
            sample_rate=48000,
        )
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Alice Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=120.0),
        )
    ]
    proj.timeline.duration_sec = 120.0
    if with_video:
        proj.sources.append(
            SourceRecording(
                id="cam1_src",
                path="raw/video/cam1.mp4",
                duration_sec=120.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=120.0,
                ),
            )
        )
        proj.timeline.cameras = [
            Camera(
                id="cam1",
                label="Host Cam",
                follows_track_id="host",
                framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0)},
            )
        ]
        proj.timeline.program = Program()

    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return proj_path


def _make_client(*, served_project: Path | None) -> TestClient:
    return TestClient(create_app(served_project=served_project))


def _land(
    proj_path: Path,
    rel: str,
    sha: str,
    *,
    segment_index: int,
    rung_id: str,
    width: int,
    height: int,
    start_session_sec: float,
    duration_sec: float,
    take_id: str = "take_1",
    lead_source_id: str | None = None,
    ledger_anchors: tuple[SegmentLedgerAnchor, ...] = (),
    expected_bytes: int | None = None,
) -> LandVideoSegmentResult:
    spec = VideoSegmentSpec(
        take_id=take_id,
        participant_id="p_host",
        camera_id="cam1",
        segment_index=segment_index,
        rung_id=rung_id,
        width=width,
        height=height,
        fps=30.0,
        start_session_sec=start_session_sec,
        duration_sec=duration_sec,
        sha256=sha,
        lead_source_id=lead_source_id,
        ledger_anchors=ledger_anchors,
        expected_bytes=expected_bytes,
    )
    return land_video_segment(ProjectWorkspace.open(proj_path), segment=spec, segment_path=rel)


def test_landed_rotated_segment_probe_shows_in_camera_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from podcast_mcp.engines.ffmpeg import FFmpegEngine
    from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
    from podcast_mcp.util.binaries import FFmpegPairResolutionError

    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    probe = probe_video_encoder_tier(eng)
    if probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    encoder = probe.encoder or "libopenh264"

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ep_dir = tmp_path / "ep_rot_route"
    proj_path = _save_project_fixture(ep_dir, with_video=True)
    seg_path = ep_dir / "raw/segments/s_rot.mp4"
    seg_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-noautorotate",
            "-display_rotation:v:0",
            "90",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:r=15:d=0.5",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
            str(seg_path),
        ],
        check=True,
        timeout=30,
    )
    raw = seg_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()

    landed = _land(
        proj_path,
        "raw/segments/s_rot.mp4",
        sha,
        take_id="take_rot",
        segment_index=0,
        rung_id="1080p",
        width=1920,
        height=1080,
        start_session_sec=0.0,
        duration_sec=0.5,
        expected_bytes=len(raw),
    )
    client = _make_client(served_project=proj_path)
    cams = client.get("/api/video/cameras")
    assert cams.status_code == 200
    cam1 = next(c for c in cams.json()["cameras"] if c["camera_id"] == "cam1")
    landed_media = next(m for m in cam1["media"] if m["media_id"] == landed.media_id)
    assert landed_media["rotation"] == 90
    assert landed_media["width"] == 320
    assert landed_media["height"] == 240
    assert landed_media["display_width"] == 240
    assert landed_media["display_height"] == 320
    assert landed_media["codec"] == "h264"

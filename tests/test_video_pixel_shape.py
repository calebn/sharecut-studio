"""Files with oblong pixels, such as HDV's 1440x1080 with 4:3 ones, keep their shape (#6038)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from tests.test_video_render_service import _HW_PROBE, _fake_runner, _setup_video_ws

from edit_wire_helpers import write_wav
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_probe_parser import (
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.models import Camera, CameraMedia, Overlay, SourceRecording
from podcast_mcp.models.video import VideoStreamInfo
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError


def _probed(shape: str | None, width: int = 1440, rotation: int = 0) -> VideoStreamInfo:
    stream = {"codec_type": "video", "codec_name": "h264", "width": width, "height": 1080}
    stream |= {"r_frame_rate": "25/1", "avg_frame_rate": "25/1", "duration": "2.0"}
    stream |= {"tags": {"rotate": str(rotation)}, "sample_aspect_ratio": shape}
    meta = parse_video_probe_payload({"streams": [stream]})
    video = video_stream_info_from_probe(meta)
    assert (meta.display_width, meta.display_height) == video.shown_size
    return video


def test_the_shown_size_counts_in_square_pixels() -> None:
    hdv = _probed("4:3")
    assert (hdv.width, hdv.sar_num, hdv.sar_den) == (1440, 4, 3)
    assert hdv.shown_size == hdv.square_pixel_size == (1920, 1080)
    turned = _probed("4:3", rotation=90)
    assert turned.shown_size == turned.square_pixel_size == (1080, 1920)


# A file scaled to an even size can name a shape that is a hair off square.
@pytest.mark.parametrize("shape", [None, "N/A", "0:1", "1:0", "1:1", "3037:3038", "100:1"])
def test_a_file_with_square_pixels_is_left_as_it_is(shape: str | None) -> None:
    video = _probed(shape, width=1920)
    assert video.shown_size == (1920, 1080)
    assert video.square_pixel_size is None


@pytest.mark.parametrize("rotation", [0, 90])
@pytest.mark.parametrize("shown", ["camera", "grid", "broll"])
def test_real_ffmpeg_exports_a_square_as_a_square(
    tmp_path: Path, shown: str, rotation: int
) -> None:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError as exc:
        pytest.skip(f"no ffmpeg binary resolvable on this host: {exc}")
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=1.0, with_video_file=False)
    write_wav(tmp_path / "ep/raw/host.wav", seconds=1.0)
    flat, path = tmp_path / "flat.mov", tmp_path / "ep/raw/cam_a.mp4"
    square = "drawbox=x=150:y=95:w=60:h=80:color=white:t=fill"
    graph = f"color=black:s=360x270:r=30:d=1,{square},setsar=4/3"
    ffmpeg = [engine.ffmpeg, "-v", "error"]
    for argv in (
        ["-f", "lavfi", "-i", graph, "-c:v", "mpeg4", "-q:v", "1", flat],
        ["-display_rotation", rotation, "-i", flat, "-c", "copy", path],
    ):
        process.run([*ffmpeg, *map(str, argv)], check=True, capture_output=True)
    video = video_stream_info_from_probe(parse_video_probe_payload(engine.probe_video_json(path)))
    timeline = ws.project.timeline
    ws.project.sources[1].video = video
    if shown == "grid":
        media = CameraMedia(id="b", source_id="src_cam_a", sync=timeline.cameras[0].media[0].sync)
        timeline.cameras.append(Camera(id="cam_b", label="B", follows_track_id="t1", media=[media]))
        timeline.program.shots[0].also = ["cam_b"]
    elif shown == "broll":
        ws.project.sources.append(
            SourceRecording(id="clip", path="raw/cam_a.mp4", duration_sec=1.0, video=video)
        )
        timeline.program.overlays = [Overlay(id="o", kind="broll", start=0.0, end=1.0, ref="clip")]
    calls: list[list[str]] = []
    svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="social_square", require_master_audio=False),
        probe=_HW_PROBE,
        runner=_fake_runner(calls),
        ffmpeg_bin=engine.ffmpeg,
    )
    raw = tmp_path / "frame.raw"
    frame = ["-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", str(raw)]
    process.run([*calls[0][: calls[0].index("-c:v")], *frame], check=True, capture_output=True)
    picture = np.frombuffer(raw.read_bytes(), np.uint8).reshape(1080, 1080) > 128
    if shown == "grid":
        picture = picture[:, :540]
    width, height = int(picture.any(0).sum()), int(picture.any(1).sum())
    assert height > 150
    assert width == pytest.approx(height, rel=0.03)

"""Tests for overlay media registration and listing (VID-18, #6194, #6045).

``tests/test_video_overlay_commands.py`` covers the edits through their document commands.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    EpisodeProject,
    Overlay,
    Program,
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media.video_overlays import (
    OverlayEditOutcome,
    OverlayListResult,
    apply_add_overlay,
    apply_update_overlay,
    list_project_overlays,
)
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError


def _touch_media(ws_root: Path, rel: str, payload: bytes = b"fake-media") -> Path:
    dest = ws_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    return dest


def _seed_project(project: EpisodeProject, ws_root: Path, *, include_video: bool = True) -> None:
    _touch_media(ws_root, "raw/lead.wav")
    project.sources.append(
        SourceRecording(
            id="lead",
            path="raw/lead.wav",
            speaker="Alice Rivera",
            duration_sec=30.0,
            sample_rate=48000,
            channels=1,
        )
    )
    project.timeline.tracks.append(
        Track(
            id="host",
            label="Host Track",
            speaker="Alice Rivera",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    )
    project.timeline.tracks.append(
        Track(
            id="guest",
            label="Guest Track",
            speaker="Bob Chen",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    )
    project.timeline.tracks.append(
        Track(
            id="ctrl_spk",
            label="Bad\nLabel",
            speaker="Bad\x00Name",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    )
    if not include_video:
        return
    _touch_media(ws_root, "raw/video/cam1.mov")
    _touch_media(ws_root, "raw/broll/city.mp4")
    _touch_media(ws_root, "raw/stills/slide1.png")
    project.sources.extend(
        [
            SourceRecording(
                id="cam1_src",
                path="raw/video/cam1.mov",
                duration_sec=30.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=30.0,
                ),
            ),
            SourceRecording(
                id="broll_city",
                path="raw/broll/city.mp4",
                duration_sec=12.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1080,
                    height=1920,
                    fps_num=30,
                    fps_den=1,
                    rotation=90,
                    duration_sec=12.0,
                ),
            ),
            SourceRecording(
                id="still_slide1",
                path="raw/stills/slide1.png",
                video=VideoStreamInfo(
                    codec="png",
                    width=1000,
                    height=1000,
                    fps_num=1,
                    fps_den=1,
                    duration_sec=0.0,
                ),
            ),
        ]
    )
    project.timeline.cameras.append(
        Camera(
            id="cam1",
            label="Main",
            follows_track_id="host",
            media=[CameraMedia(id="cam1_m1", source_id="cam1_src")],
        )
    )
    project.timeline.program = Program(shots=[Shot(id="s1", start=0.0, end=30.0, cam="cam1")])


def _workspace(tmp_path: Path, *, include_video: bool = True) -> ProjectWorkspace:
    ws_dir = tmp_path / "ep"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(ws_dir)
    submit_system_mutation(
        ws,
        "seed",
        lambda p: _seed_project(p, ws_dir, include_video=include_video),
        mode="mutate",
        client_id="system:test",
    )
    return ws


def _edit(ws: ProjectWorkspace, edit: Any, **payload: Any) -> OverlayEditOutcome:
    return submit_system_mutation(
        ws,
        "edit overlay",
        lambda p: edit(p, ws.path.parent, payload),
        mode="mutate",
        client_id="system:test",
    )


def test_audio_only_project_is_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, include_video=False)
    with pytest.raises(CodedValueError) as exc:
        list_project_overlays(ws)
    assert exc.value.code == "project_has_no_video"
    assert str(exc.value) == "This project has no video."


def test_list_project_overlays_empty_sorting_counts_and_digest(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    empty = list_project_overlays(ws)
    assert isinstance(empty, OverlayListResult)
    assert empty.total_count == 0
    assert empty.counts_by_kind == {"broll": 0, "still": 0, "lower_third": 0}
    assert len(empty.overlays_digest) == 64
    assert json.loads(json.dumps(empty.to_dict()))["total_count"] == 0

    # Seed unsorted overlays directly via dispatcher to verify deterministic sort
    def seed_unsorted(project: EpisodeProject) -> None:
        project.timeline.program.overlays = [
            Overlay(id="ov_z1", kind="still", start=1.0, end=4.0, ref="still_slide1", z=1),
            Overlay(id="ov_late", kind="broll", start=10.0, end=14.0, ref="broll_city", z=0),
            Overlay(id="ov_early", kind="lower_third", start=2.0, end=6.0, ref="host", z=0),
        ]

    submit_system_mutation(ws, "seed overlays", seed_unsorted, mode="mutate", client_id="system:t")

    res = list_project_overlays(ws)
    assert [o.id for o in res.overlays] == ["ov_early", "ov_late", "ov_z1"]
    assert res.total_count == 3
    assert res.counts_by_kind == {"broll": 1, "still": 1, "lower_third": 1}
    assert res.overlays[0].media_path is None
    assert res.overlays[1].media_path == "raw/broll/city.mp4"
    assert res.overlays[2].media_path == "raw/stills/slide1.png"

    res_916 = list_project_overlays(ws, aspect="9:16", width=1080, height=1920)
    assert res_916.overlays_digest != res.overlays_digest
    assert json.loads(json.dumps(res_916.to_dict()))["aspect"] == "9:16"

    bad_asp_arg: Any = 123
    with pytest.raises(CodedValueError) as bad_asp:
        list_project_overlays(ws, aspect=bad_asp_arg)
    assert bad_asp.value.code == "invalid_aspect_ratio"


def test_add_overlay_keeps_media_inside_the_project_folder(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"outside")
    sym_leaf = ws_root / "raw" / "broll" / "sym_leaf.mp4"
    sym_leaf.symlink_to(ws_root / "raw" / "broll" / "city.mp4")
    sym_dir = ws_root / "raw" / "sym_dir"
    sym_dir.symlink_to(ws_root / "raw" / "broll")

    bad_paths = [
        "file:raw/broll/city.mp4",  # opaque file: URI
        "file://remote/raw/broll/city.mp4",  # remote netloc
        f"{(ws_root / 'raw/broll/city.mp4').as_uri()}?q=1",  # query
        "https://example.com/clip.mp4",  # unsupported scheme
        "../outside.mp4",  # parent traversal
        str(outside),  # escape outside workspace
        str(ws_root / "raw" / "broll"),  # directory
        str(sym_leaf),  # symlink leaf (absolute)
        "raw/broll/sym_leaf.mp4",  # symlink leaf (relative)
        str(sym_dir / "city.mp4"),  # symlink parent (absolute)
        "raw/sym_dir/city.mp4",  # symlink parent (relative)
        "",  # empty
        "raw/\nbad.mp4",  # control char
    ]
    for bad in bad_paths:
        with pytest.raises(CodedValueError) as exc:
            _edit(
                ws,
                apply_add_overlay,
                kind="broll",
                ref="bad_src",
                start=0.0,
                end=2.0,
                media_path=bad,
            )
        assert exc.value.code == "invalid_path", f"Expected invalid_path for {bad!r}"


def _png_bytes(w: int, h: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00" * 4


def _jpeg_bytes(w: int, h: int) -> bytes:
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + sof0 + b"\xff\xd9"


def _webp_vp8l_bytes(w: int, h: int) -> bytes:
    bits = ((w - 1) & 0x3FFF) | (((h - 1) & 0x3FFF) << 14)
    payload = b"\x2f" + struct.pack("<I", bits)
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8L"
        + struct.pack("<I", len(payload))
        + payload
    )


def _webp_vp8x_bytes(w: int, h: int) -> bytes:
    payload = b"\x10\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8X"
        + struct.pack("<I", len(payload))
        + payload
    )


def test_a_still_registers_its_size_when_added_and_when_replaced(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    _touch_media(ws_root, "raw/stills/portrait.png", _png_bytes(400, 800))
    _touch_media(ws_root, "raw/stills/photo.jpg", _jpeg_bytes(600, 900))
    _touch_media(ws_root, "raw/stills/square_l.webp", _webp_vp8l_bytes(500, 500))
    _touch_media(ws_root, "raw/stills/square_x.webp", _webp_vp8x_bytes(500, 500))

    _edit(
        ws,
        apply_add_overlay,
        kind="still",
        ref="still_png",
        start=0.0,
        end=2.0,
        media_path="raw/stills/portrait.png",
    )
    _edit(
        ws,
        apply_add_overlay,
        kind="still",
        ref="still_jpg",
        start=3.0,
        end=5.0,
        media_path="raw/stills/photo.jpg",
    )
    _edit(
        ws,
        apply_add_overlay,
        kind="still",
        ref="still_webpl",
        start=6.0,
        end=8.0,
        media_path="raw/stills/square_l.webp",
    )
    _edit(
        ws,
        apply_update_overlay,
        overlay_id="still-still_webpl-6000",
        ref="still_webpx",
        media_path="raw/stills/square_x.webp",
    )

    s_png = ws.project.source_by_id("still_png")
    s_jpg = ws.project.source_by_id("still_jpg")
    s_webpx = ws.project.source_by_id("still_webpx")
    assert s_png is not None and s_png.video == VideoStreamInfo(
        codec="png", width=400, height=800, fps_num=1, fps_den=1, duration_sec=0.0
    )
    assert s_jpg is not None and s_jpg.video == VideoStreamInfo(
        codec="jpeg", width=600, height=900, fps_num=1, fps_den=1, duration_sec=0.0
    )
    assert s_webpx is not None and s_webpx.video == VideoStreamInfo(
        codec="webp", width=500, height=500, fps_num=1, fps_den=1, duration_sec=0.0
    )


def test_real_ffmpeg_broll_auto_probe_keeps_its_rotation(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")

    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    broll_rel = "raw/broll/rotated.mp4"
    broll_abs = ws_root / broll_rel
    broll_abs.parent.mkdir(parents=True, exist_ok=True)
    process.run(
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
            "color=c=navy:s=320x180:r=30:d=0.4",
            "-c:v",
            "mpeg4",
            "-pix_fmt",
            "yuv420p",
            str(broll_abs),
        ],
        check=True,
    )

    _edit(
        ws,
        apply_add_overlay,
        kind="broll",
        ref="broll_rot",
        start=1.0,
        end=3.0,
        media_path=broll_rel,
    )
    src = ws.project.source_by_id("broll_rot")
    assert src is not None and src.video is not None
    assert (src.video.width, src.video.height) == (320, 180)
    assert src.video.rotation == 90
    assert effective_display_dimensions(src.video.width, src.video.height, src.video.rotation) == (
        180,
        320,
    )
    assert src.video.duration_sec > 0.0
    assert src.duration_sec == pytest.approx(src.video.duration_sec)
    assert src.video.codec


def test_a_still_that_is_no_picture_registers_no_size(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    _touch_media(ws_root, "raw/stills/corrupt.png", b"not-valid-png")

    _edit(
        ws,
        apply_add_overlay,
        kind="still",
        ref="still_bad",
        start=0.0,
        end=2.0,
        media_path="raw/stills/corrupt.png",
    )
    bad_src = ws.project.source_by_id("still_bad")
    assert bad_src is not None and bad_src.video is None

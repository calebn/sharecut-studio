"""Unit tests for canonical guest Review Picture aspectRatio derivation (#6481)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, cast

import pytest
from tests.video_fixtures import follow_whole_lane

from podcast_mcp.models import (
    Camera,
    CameraMedia,
    EpisodeProject,
    FrameBox,
    MediaStorage,
    SourceRecording,
    Track,
    VideoStreamInfo,
)
from podcast_mcp.services.media import VideoProxyService
from podcast_mcp.services.media.video_review_picture import (
    GuestReviewPictureRequest,
    ReviewPictureManifestEntry,
    build_guest_review_picture_payload,
)
from podcast_mcp.util.coded_error import CodedValueError

_FP_A = "aaaa1111bbbb2222"


def _sample_entry() -> ReviewPictureManifestEntry:
    return ReviewPictureManifestEntry(
        tier="proxy_540p",
        uri="/api/review/tok-1/picture/aaaa1111bbbb2222/proxies/540p/seg_00000.mp4",
        segment_index=0,
        segment_hash="h0",
        bytes=1234,
        start_sec=0.0,
        end_sec=10.0,
    )


def _camera_project(
    ws_dir: Path,
    *,
    width: int,
    height: int,
    rotation: Literal[0, 90, 180, 270] = 0,
    framing: FrameBox | None = None,
) -> EpisodeProject:
    ws_dir.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Aspect Ep", str(ws_dir))
    proj.sources = [
        SourceRecording(
            id="src_cam_a",
            label="Cam A",
            path="raw/cam_a.mp4",
            duration_sec=10.0,
            video=VideoStreamInfo(
                codec="h264",
                width=width,
                height=height,
                rotation=rotation,
                fps_num=30,
                fps_den=1,
                duration_sec=10.0,
            ),
            storage=MediaStorage(mode="copy", quick_fp=_FP_A),
        )
    ]
    proj.timeline.tracks = [Track(id="t1", label="Host")]
    proj.timeline.cameras = [
        Camera(
            id="cam_a",
            label="Cam A",
            follows_track_id="t1",
            framing=None if framing is None else {framing.aspect: framing},
            media=[CameraMedia(id="cm_a", source_id="src_cam_a")],
        )
    ]
    follow_whole_lane(proj, offsets={"cm_a": 0.0})
    seg = (
        VideoProxyService(ws_dir).cache_location().cache_root / _FP_A / "proxies/540p/seg_00000.mp4"
    )
    seg.parent.mkdir(parents=True, exist_ok=True)
    seg.write_bytes(b"540p-bytes")
    return proj


@pytest.mark.parametrize(
    ("aspect_ratio", "expected_present"),
    [
        (None, False),
        ("16:9", True),
        ("9:16", True),
        ("1:1", True),
        ("4:5", True),
    ],
)
def test_payload_emits_or_omits_valid_aspect_ratio(
    aspect_ratio: Literal["16:9", "9:16", "1:1", "4:5"] | None,
    expected_present: bool,
) -> None:
    payload = build_guest_review_picture_payload(
        GuestReviewPictureRequest(
            video_enabled=True,
            manifest_version="mv-1",
            entries=(_sample_entry(),),
            share_capabilities=("play", "view"),
            aspect_ratio=aspect_ratio,
        )
    )
    assert payload is not None
    if expected_present:
        assert payload["aspectRatio"] == aspect_ratio
    else:
        assert "aspectRatio" not in payload


@pytest.mark.parametrize("bad_value", ["21:9", "4:3", "", " 16:9 ", 169, ["16:9"]])
def test_payload_rejects_invalid_aspect_ratio_fail_closed(bad_value: object) -> None:
    with pytest.raises(CodedValueError) as exc_info:
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=True,
                manifest_version="mv-1",
                entries=(_sample_entry(),),
                share_capabilities=("play", "view"),
                aspect_ratio=cast(Any, bad_value),
            )
        )
    assert exc_info.value.code == "invalid_input"


@pytest.mark.parametrize(
    ("width", "height", "rotation", "expected"),
    [
        (1920, 1080, 0, "16:9"),
        (1920, 1080, 180, "16:9"),
        (1920, 1080, 90, "9:16"),
        (1920, 1080, 270, "9:16"),
        (1080, 1920, 0, "9:16"),
        (1080, 1080, 0, "1:1"),
        (1080, 1350, 0, "4:5"),
        (1350, 1080, 90, "4:5"),
    ],
)
def test_project_builder_maps_display_dimensions_and_rotation(
    tmp_path: Path,
    width: int,
    height: int,
    rotation: Literal[0, 90, 180, 270],
    expected: str,
) -> None:
    proj = _camera_project(tmp_path / "ep", width=width, height=height, rotation=rotation)
    res = VideoProxyService(tmp_path / "ep").build_guest_review_picture(
        proj,
        token="tok-1",
        video_enabled=True,
        deliver_listen=False,
        capabilities=("play", "view"),
        guest_mode="view",
        frozen_review=False,
    )
    assert res is not None
    assert res["aspectRatio"] == expected


def test_an_upright_crop_leaves_the_guest_picture_wide_and_a_listen_link_has_none(
    tmp_path: Path,
) -> None:
    proj = _camera_project(
        tmp_path / "ep_framed",
        width=1920,
        height=1080,
        rotation=0,
        framing=FrameBox(aspect="9:16"),
    )
    proxy_svc = VideoProxyService(tmp_path / "ep_framed")
    res = proxy_svc.build_guest_review_picture(
        proj,
        token="tok-1",
        video_enabled=True,
        deliver_listen=False,
        capabilities=("play", "view"),
        guest_mode="view",
        frozen_review=False,
    )
    assert res is not None
    assert res["aspectRatio"] == "16:9"

    assert (
        proxy_svc.build_guest_review_picture(
            proj,
            token="tok-1",
            video_enabled=True,
            deliver_listen=True,
            capabilities=("play", "view"),
            guest_mode="deliver_listen",
            frozen_review=False,
        )
        is None
    )


def test_a_wide_crop_makes_an_upright_file_wide_for_guests(tmp_path: Path) -> None:
    ws = tmp_path / "ep_wide_crop"
    proj = _camera_project(ws, width=1080, height=1920, framing=FrameBox(aspect="16:9"))
    res = VideoProxyService(ws).build_guest_review_picture(
        proj,
        token="tok-1",
        video_enabled=True,
        deliver_listen=False,
        capabilities=("play", "view"),
        guest_mode="view",
        frozen_review=False,
    )
    assert res is not None
    assert res["aspectRatio"] == "16:9"

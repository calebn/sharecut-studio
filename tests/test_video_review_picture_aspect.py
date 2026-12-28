"""The shape of the picture on a review link: the show's, not that of one camera (#6044)."""

from __future__ import annotations

import json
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
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
)
from podcast_mcp.services.media import PicturePlan, VideoProxyService, plan_review_picture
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
    ],
)
def test_payload_emits_or_omits_valid_aspect_ratio(
    aspect_ratio: Literal["16:9", "9:16"] | None,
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


@pytest.mark.parametrize("bad_value", ["21:9", "4:3", "1:1", "", " 16:9 ", 169, ["16:9"]])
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
        (1080, 1080, 0, "16:9"),
        (1080, 1350, 0, "9:16"),
        (1350, 1080, 90, "9:16"),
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


def _two_camera_show(tmp_path: Path, first: tuple[int, int], second: tuple[int, int]) -> Any:
    """Five seconds of each of two cameras."""
    proj = _camera_project(tmp_path / "ep", width=first[0], height=first[1])
    (source,), (camera,) = proj.sources[:1], proj.timeline.cameras
    other = source.model_copy(deep=True, update={"id": "src_cam_b"})
    assert other.video is not None and source.video is not None
    other.video = source.video.model_copy(update={"width": second[0], "height": second[1]})
    proj.sources.append(other)
    media = camera.media[0].model_copy(deep=True, update={"id": "cm_b", "source_id": "src_cam_b"})
    proj.timeline.cameras.append(camera.model_copy(update={"id": "cam_b", "media": [media]}))
    proj.timeline.program.shots = [
        Shot(id="s1", start=0.0, end=5.0, cam="cam_a"),
        Shot(id="s2", start=5.0, end=10.0, cam="cam_b"),
    ]
    return proj


_WIDE, _TALL = (1920, 1080), (1080, 1920)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [(_TALL, _WIDE, "16:9"), (_WIDE, _TALL, "16:9"), (_TALL, _TALL, "9:16")],
)
def test_one_wide_camera_makes_the_show_wide_whichever_comes_first(
    tmp_path: Path, first: tuple[int, int], second: tuple[int, int], expected: str
) -> None:
    project = _two_camera_show(tmp_path, first, second)
    plan = plan_review_picture(project)
    assert plan.shape == expected

    # A camera that is never on screen says nothing about the show.
    project.timeline.program.shots = [Shot(id="s1", start=0.0, end=10.0, cam="cam_a")]
    alone = plan_review_picture(project)
    assert alone.shape == ("9:16" if first == _TALL else "16:9")

    # A version published before the plan kept a shape says how each camera was filmed.
    old = {key: value for key, value in plan.to_json().items() if key != "shape"}
    names = {_TALL: "9:16", _WIDE: "16:9"}
    old["aspects"] = {"cam_a": names[first], "cam_b": names[second]}
    assert PicturePlan.from_json(json.loads(json.dumps(old))).shape == expected


def test_a_stored_plan_with_an_unknown_shape_is_refused(tmp_path: Path) -> None:
    raw = {**plan_review_picture(_two_camera_show(tmp_path, _WIDE, _WIDE)).to_json(), "shape": "x"}
    with pytest.raises(CodedValueError):
        PicturePlan.from_json(raw)

"""The guest Review picture shows the moment of the camera file that the edit plays there."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import pytest
from tests.video_fixtures import (
    CAMERA_ID,
    LEAD_TRACK,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    sync_to,
)

from podcast_mcp.models import EpisodeProject, MediaStorage, Shot
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.services.media import PicturePlan, VideoProxyService, plan_review_picture
from podcast_mcp.util.coded_error import CodedValueError

_FPS = {"m0": "aaaa0000bbbb0000", "m1": "aaaa1111bbbb1111"}


def _cache(service: VideoProxyService, media_id: str, names: Iterable[str]) -> None:
    root = service.cache_location().cache_root / _FPS[media_id]
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"{media_id}:{name}".encode())


def _segments(count: int, *, skip: Iterable[int] = ()) -> list[str]:
    return [f"proxies/540p/seg_{k:05d}.mp4" for k in range(count) if k not in set(skip)]


def _keyed(project: EpisodeProject) -> EpisodeProject:
    for source in project.sources:
        if source.id in _FPS:
            source.storage = MediaStorage(mode="copy", quick_fp=_FPS[source.id])
    return project


def _picture(
    service: VideoProxyService, project: EpisodeProject, *, frozen: bool = False
) -> Mapping[str, Any] | None:
    return service.build_guest_review_picture(
        project,
        token="tok",
        video_enabled=True,
        deliver_listen=False,
        capabilities=["play", "view"],
        guest_mode="view",
        frozen_review=frozen,
        review_version_id="v1",
    )


def _shown(picture: Mapping[str, Any] | None, tier: str = "proxy_540p") -> list[tuple[Any, ...]]:
    """(timeline start, timeline end, file, second inside that file) per entry of *tier*."""
    assert picture is not None
    return [
        (
            pytest.approx(entry["startSec"]),
            pytest.approx(entry["endSec"]),
            entry["uri"].split("?")[0].rsplit("/", 1)[-1],
            pytest.approx(entry.get("mediaStartSec", 0.0)),
        )
        for entry in picture["manifest"]["entries"]
        if entry["tier"] == tier
    ]


@pytest.fixture
def service(tmp_path: Path) -> VideoProxyService:
    return VideoProxyService(tmp_path)


def test_a_cut_skips_the_same_stretch_of_the_picture(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    project = _keyed(
        lane_project(
            [lane_clip("a", 0.0, 0.0, 4.0), lane_clip("b", 4.0, 23.0, 32.0)],
            cameras=[make_camera(CAMERA_ID, [media])],
        )
    )
    _cache(service, "m0", _segments(4))

    picture = _picture(service, project)

    assert _shown(picture) == [
        (0.0, 4.0, "seg_00000.mp4", 0.0),
        (4.0, 11.0, "seg_00002.mp4", 3.0),
        (11.0, 13.0, "seg_00003.mp4", 0.0),
    ]


def test_a_sliver_of_a_file_leaves_no_gap(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    project = _keyed(
        lane_project(
            [lane_clip("a", 0.0, 5.0, 10.001), lane_clip("b", 5.001, 22.0, 24.0)],
            cameras=[make_camera(CAMERA_ID, [media])],
        )
    )
    _cache(service, "m0", _segments(4))

    assert _shown(_picture(service, project)) == [
        (0.0, 5.001, "seg_00000.mp4", 5.0),
        (5.001, 7.001, "seg_00002.mp4", 2.0),
    ]


def test_a_moved_clip_and_the_sync_offset_move_the_picture(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=2.0), start_pts=0.5, duration=40.0)
    project = _keyed(
        lane_project([lane_clip("a", 6.0, 1.0, 5.0)], cameras=[make_camera(CAMERA_ID, [media])])
    )
    _cache(service, "m0", _segments(4))

    # Second 1 of the recording is second 3 on the camera's clock, 2.5 s into its file.
    assert _shown(_picture(service, project)) == [(6.0, 10.0, "seg_00000.mp4", 2.5)]


def test_shots_switch_the_camera(service: VideoProxyService) -> None:
    cameras = [
        make_camera("left", [media_file("m0", sync_to("m0", offset_sec=0.0), duration=30.0)]),
        make_camera("right", [media_file("m1", sync_to("m1", offset_sec=5.0), duration=30.0)]),
    ]
    project = _keyed(
        lane_project(
            [lane_clip("a", 0.0, 0.0, 9.0)],
            cameras=cameras,
            shots=[
                Shot(id="s1", start=0.0, end=3.0, cam="right"),
                Shot(id="s2", start=3.0, end=9.0, cam="left"),
            ],
        )
    )
    _cache(service, "m0", _segments(3))
    _cache(service, "m1", _segments(3))

    picture = _picture(service, project)

    assert picture is not None
    assert picture["cameraId"] == "right"
    entries = picture["manifest"]["entries"]
    assert [(e["cameraId"], e["startSec"], e["endSec"]) for e in entries] == [
        ("right", 0.0, 3.0),
        ("left", 3.0, 9.0),
    ]
    assert [_FPS["m1"] in entries[0]["uri"], _FPS["m0"] in entries[1]["uri"]] == [True, True]


def test_a_stretch_without_picture_gets_no_entry(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=8.0)
    project = _keyed(
        lane_project([lane_clip("a", 0.0, 0.0, 20.0)], cameras=[make_camera(CAMERA_ID, [media])])
    )
    _cache(service, "m0", _segments(1))

    assert _shown(_picture(service, project)) == [(0.0, 8.0, "seg_00000.mp4", 0.0)]


def test_a_stretched_clip_carries_its_rate(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    timing = ClipTiming(drift_ppm=1000.0, steps=[])
    project = _keyed(
        lane_project(
            [lane_clip("a", 0.0, 0.0, 10.0, timing=timing)],
            cameras=[make_camera(CAMERA_ID, [media])],
        )
    )
    _cache(service, "m0", _segments(4))

    picture = _picture(service, project)

    assert picture is not None
    (entry,) = picture["manifest"]["entries"]
    assert entry["mediaRate"] == pytest.approx(1 / 1.001)


def test_a_short_gap_holds_the_last_frame(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    project = _keyed(
        lane_project(
            [lane_clip("a", 0.0, 0.0, 4.0), lane_clip("b", 4.3, 12.0, 14.0)],
            cameras=[make_camera(CAMERA_ID, [media])],
        )
    )
    _cache(service, "m0", _segments(4))

    picture = _picture(service, project)

    assert _shown(picture) == [
        (0.0, 4.0, "seg_00000.mp4", 0.0),
        (4.0, 4.3, "seg_00000.mp4", 4.0),
        (4.3, 6.3, "seg_00001.mp4", 2.0),
    ]
    assert picture is not None
    assert [e.get("mediaRate", 1.0) for e in picture["manifest"]["entries"]] == [1.0, 0.0, 1.0]


def test_each_played_still_covers_its_stretch_of_the_file(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    project = _keyed(
        lane_project([lane_clip("a", 0.0, 3.0, 12.0)], cameras=[make_camera(CAMERA_ID, [media])])
    )
    names = [f"stills/still_{ms:010d}.jpg" for ms in (1000, 4000, 8000)]
    _cache(service, "m0", names)

    assert _shown(_picture(service, project), "full_res_still") == [
        (0.0, 5.0, "still_0000004000.jpg", 0.0),
        (5.0, 7.0, "still_0000008000.jpg", 0.0),
    ]


def test_a_missing_preview_leaves_one_gap_on_a_published_link(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    project = _keyed(
        lane_project(
            [lane_clip("a", 0.0, 0.0, 4.0), lane_clip("b", 4.0, 23.0, 32.0)],
            cameras=[make_camera(CAMERA_ID, [media])],
        )
    )
    _cache(service, "m0", _segments(4, skip=[1]))
    picture = _picture(service, project, frozen=True)
    assert picture is not None
    assert len(picture["pinnedVersion"]["expectedSegmentHashes"]) == 3

    (service.cache_location().cache_root / _FPS["m0"] / "proxies/540p/seg_00002.mp4").unlink()
    for frozen in (True, False):
        gappy = _picture(service, project, frozen=frozen)
        assert [row[2] for row in _shown(gappy)] == ["seg_00000.mp4", "seg_00003.mp4"]


def test_a_published_link_pins_the_size_with_most_previews(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    project = _keyed(
        lane_project([lane_clip("a", 0.0, 0.0, 40.0)], cameras=[make_camera(CAMERA_ID, [media])])
    )
    _cache(service, "m0", _segments(4, skip=[1, 2]))
    _cache(service, "m0", [f"proxies/360p/seg_{k:05d}.mp4" for k in (0, 1, 3)])

    picture = _picture(service, project, frozen=True)

    assert picture is not None
    pinned = picture["versionedManifests"]["frozenManifest"]["segments"]
    assert [(seg["index"], seg["startSec"]) for seg in pinned] == [(0, 0.0), (1, 10.0), (2, 30.0)]
    assert picture["pinnedVersion"]["expectedSegmentHashes"] == [seg["hash"] for seg in pinned]


def test_an_edit_changes_the_manifest_version(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=40.0)
    project = _keyed(
        lane_project([lane_clip("a", 0.0, 0.0, 9.0)], cameras=[make_camera(CAMERA_ID, [media])])
    )
    _cache(service, "m0", _segments(1))
    before = _picture(service, project)
    project.timeline.clips = [lane_clip("a", 0.0, 1.0, 9.0, track_id=LEAD_TRACK)]
    after = _picture(service, project)

    assert before is not None and after is not None
    assert before["manifest"]["manifestVersion"] != after["manifest"]["manifestVersion"]


def test_a_link_notices_a_preview_that_was_made_again_without_reading_it(
    service: VideoProxyService, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=0.0), duration=20.0)
    project = _keyed(
        lane_project([lane_clip("a", 0.0, 0.0, 20.0)], cameras=[make_camera(CAMERA_ID, [media])])
    )
    _cache(service, "m0", _segments(2))
    first_file = service.cache_location().cache_root / _FPS["m0"] / "proxies/540p/seg_00000.mp4"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda *_args, **_kwargs: pytest.fail("read a preview"))
        before = _picture(service, project)
        assert _picture(service, project) == before
    os.utime(first_file, ns=(1, 1))
    after = _picture(service, project)

    assert before is not None and after is not None
    old, new = ([row["segmentHash"] for row in p["manifest"]["entries"]] for p in (before, after))
    assert old[0] != new[0] and old[1] == new[1]
    assert before["manifest"]["manifestVersion"] != after["manifest"]["manifestVersion"]


def test_a_stored_plan_shows_the_same_picture(service: VideoProxyService) -> None:
    media = media_file("m0", sync_to("m0", offset_sec=1.0, drift_ppm=40.0), duration=40.0)
    project = _keyed(
        lane_project(
            [lane_clip("a", 0.0, 0.0, 4.0), lane_clip("b", 4.2, 23.0, 32.0)],
            cameras=[make_camera(CAMERA_ID, [media])],
        )
    )
    plan = plan_review_picture(project)

    assert PicturePlan.from_json(json.loads(json.dumps(plan.to_json()))) == plan


@pytest.mark.parametrize("duration", [1e300, float("nan"), -1.0, 10**400])
def test_a_stored_plan_with_an_impossible_length_is_refused(duration: float) -> None:
    raw = {"files": {"m0": [_FPS["m0"], duration]}, "pieces": [], "aspects": {}}
    with pytest.raises(CodedValueError):
        PicturePlan.from_json(raw)

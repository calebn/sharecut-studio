"""Which previews stay when there is no room for all of them (#6034)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.disk_usage_fake import DiskUsage
from tests.test_video_proxies_service import FP, FP_B, GIB, _entry, _service, _source

from podcast_mcp.engines.video_cache import CacheBucket
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_preview_room import PreviewFile, PreviewPlace, plan_preview_room
from podcast_mcp.services.media import CameraVideoSource, VideoProxyService
from podcast_mcp.services.media._video_preview_room import PreviewWish

_SIZES: dict[CacheBucket, int] = {
    "sprites": 100,
    "proxies_360p": 400,
    "proxies_540p": 1000,
    "proxies_1080p": 3000,
}


def _files(at: int, there: set[tuple[CacheBucket, int]], count: int = 100) -> list[PreviewFile]:
    return [
        PreviewFile(
            FP,
            f"{bucket}/{index:03d}",
            bucket,
            abs(index - at),
            size if (bucket, index) in there else 0,
        )
        for bucket, size in _SIZES.items()
        for index in range(count)
    ]


def _keys(files: tuple[PreviewFile, ...], bucket: CacheBucket) -> list[int]:
    return [int(file.asset_key[-3:]) for file in files if file.bucket == bucket]


def test_the_largest_and_farthest_go_first_and_never_for_less() -> None:
    there: set[tuple[CacheBucket, int]] = {
        *(("sprites", index) for index in range(100)),
        *(("proxies_360p", index) for index in range(60)),
        *(("proxies_540p", index) for index in range(50)),
        *(("proxies_1080p", index) for index in range(5)),
    }
    files = _files(20, there)
    room = sum(file.size for file in files) - 10_000
    plan = plan_preview_room(files, room, files_ahead=20)

    assert _keys(plan.spare, "proxies_1080p") == [0, 1, 2, 3, 4]
    order = [file.bucket for file in plan.spare]
    assert order == sorted(order, reverse=False), "all 1080p files before any 540p one"
    large = _keys(plan.spare, "proxies_540p")
    assert large[:3] == [49, 48, 47]
    assert min(abs(index - 20) for index in large) > 12
    # Every place gets the smaller file before any place gets more of the larger one.
    assert sorted(_keys(plan.build, "proxies_360p")) == list(range(60, 100))
    assert not {file.asset_key for file in plan.build} & {file.asset_key for file in plan.spare}


def test_a_step_back_and_forth_changes_nothing() -> None:
    there: set[tuple[CacheBucket, int]] = {
        *(("sprites", index) for index in range(100)),
        *(("proxies_360p", index) for index in range(100)),
        *(("proxies_540p", index) for index in range(20, 81)),
    }
    room = sum(file.size for file in _files(50, there))
    for at in (50, 53, 47):
        plan = plan_preview_room(_files(at, there), room, files_ahead=20)
        assert plan.build == ()
    moved = plan_preview_room(_files(60, there), room, files_ahead=20)
    assert _keys(moved.build, "proxies_540p")[0] == 81
    assert _keys(moved.spare, "proxies_540p")[0] == 20


def _filmed(tmp_path: Path, name: str, duration: float = 25.0) -> CameraVideoSource:
    path = tmp_path / f"{name}.mov"
    path.write_bytes(name.encode() * 100)
    return CameraVideoSource(compute_quick_fp(path).digest, path, duration, 1920, 1080)


def _usage(service: VideoProxyService, total: int, spare: int) -> None:
    """A disk that has *spare* bytes more than previews may use, whatever they take."""

    def usage(_path: Path) -> DiskUsage:
        root = service.cache_location().cache_root
        used = sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
        return DiskUsage(total=total, used=0, free=5 * GIB + spare - used)

    service._disk_usage = usage


@pytest.mark.parametrize(
    ("total", "free", "code"),
    [
        (10**12, 5 * GIB + 100, None),
        (10**12, 5 * GIB, "video_disk_low"),
        (10**9, 5 * 10**7 + 100, None),
        (10**9, 5 * 10**7, "video_disk_low"),
    ],
)
def test_previews_leave_free_space_on_the_disk(
    tmp_path: Path, total: int, free: int, code: str | None
) -> None:
    service = _service(tmp_path, disk_usage=lambda _path: DiskUsage(total=total, used=0, free=free))
    source = _filmed(tmp_path, "one")
    room = service.make_room(PreviewWish((source,)), files_ahead=20)
    assert room.code_for(source.quick_fp, include_1080p=False) == code


def test_old_entries_go_before_the_disk_counts_as_full(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.build_camera_proxies(_source(tmp_path, fp=FP_B))
    source = _filmed(tmp_path, "one")
    service.build_camera_proxies(source, max_jobs=2)
    _usage(service, 10**12, spare=9_500)
    room = service.make_room(PreviewWish((source,)), files_ahead=20)
    assert room.code_for(source.quick_fp, include_1080p=False) is None
    assert not _entry(service, FP_B).exists()

    service.build_camera_proxies(_source(tmp_path, fp=FP_B))
    linked = PreviewWish((source,), linked=frozenset({FP_B}))
    room = service.make_room(linked, files_ahead=20)
    assert room.code_for(source.quick_fp, include_1080p=False) == "video_disk_low"
    assert len(list(_entry(service, FP_B).rglob("*.mp4"))) == 6


def test_a_full_disk_gets_nothing_more_but_near_previews_still_win(tmp_path: Path) -> None:
    service = _service(tmp_path)
    source = _filmed(tmp_path, "one", 1000.0)
    service.build_camera_proxies(source, max_jobs=80)
    _usage(service, 10**12, spare=0)
    before = service.inspect_video_cache_storage().total_used_bytes
    wish = PreviewWish((source,), {source.quick_fp: PreviewPlace(900.0)})
    for _ in range(3):
        room = service.make_room(wish, files_ahead=20)
        assert room.code == "video_disk_low"
        service.build_camera_proxies(
            source, playhead_sec=900.0, max_jobs=20, skip_keys=room.left_out[source.quick_fp]
        )
    assert service.inspect_video_cache_storage().total_used_bytes <= before
    large = _entry(service, source.quick_fp) / "proxies" / "540p"
    assert all((large / f"seg_{index:05d}.mp4").is_file() for index in range(84, 97))


def test_1080p_files_of_a_link_give_way_to_smaller_ones(tmp_path: Path) -> None:
    """No link plays them."""
    service = _service(
        tmp_path, disk_usage=lambda _path: DiskUsage(total=150_000, used=0, free=150_000)
    )
    service.build_camera_proxies(_source(tmp_path, fp=FP_B), include_1080p_local=True)
    source = _filmed(tmp_path, "one")
    wish = PreviewWish((source,), linked=frozenset({FP_B}))
    for _ in range(4):
        room = service.make_room(wish, files_ahead=2)
        service.build_camera_proxies(
            source, max_jobs=2, skip_keys=room.left_out.get(source.quick_fp, ())
        )
    entry = _entry(service, FP_B)
    assert len(list(entry.glob("proxies/1080p/*.mp4"))) < 3
    assert len(list(entry.glob("proxies/[35]*/*.mp4"))) == 6

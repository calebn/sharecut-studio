from __future__ import annotations

import ctypes
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.engines import video_ingest_plan
from podcast_mcp.engines.video_ingest_plan import (
    VideoPreflightInput,
    VideoStreamDescriptor,
    VolumeCapabilities,
    check_video_codec_policy,
    choose_storage_mode,
    estimate_preview_disk_bytes,
    pair_vendor_folder_media,
    plan_video_ingest_preflight,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

LOCAL_VOLUME = VolumeCapabilities(
    supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=10_000_000_000
)


def _fake_libc(statfs: Callable[..., int] | None) -> SimpleNamespace:
    return SimpleNamespace(statfs64=statfs) if statfs is not None else SimpleNamespace()


def _use_fake_libc(monkeypatch: pytest.MonkeyPatch, libc: object) -> None:
    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_k: libc)


def test_disk_free_is_unknown_when_the_volume_cannot_be_queried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(_path: Path) -> object:
        raise OSError("stale handle")

    monkeypatch.setattr(video_ingest_plan.shutil, "disk_usage", _fail)

    assert video_ingest_plan._safe_disk_free(tmp_path) is None


def test_apfs_probe_is_false_off_darwin_and_for_foreign_kernel_rows(tmp_path: Path) -> None:
    assert video_ingest_plan._is_darwin_apfs(tmp_path) is False
    with host_platform.using(host_platform.MACOS):
        assert video_ingest_plan._is_darwin_apfs(tmp_path) is False


def test_apfs_probe_reads_the_filesystem_type_from_statfs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fs_type = {"name": b"apfs"}

    def _statfs(_path: bytes, buf_ref: Any) -> int:
        buf_ref._obj.f_fstypename = fs_type["name"]
        return 0

    _use_fake_libc(monkeypatch, _fake_libc(_statfs))

    with host_platform.using(host_platform.MACOS, real_syscalls=False):
        assert video_ingest_plan._is_darwin_apfs(tmp_path) is True
        fs_type["name"] = b"hfs"
        assert video_ingest_plan._is_darwin_apfs(tmp_path) is False


def test_apfs_probe_is_false_when_statfs_is_missing_fails_or_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _failing(_path: bytes, _buf_ref: Any) -> int:
        return -1

    def _raising(_path: bytes, _buf_ref: Any) -> int:
        raise OSError("io error")

    with host_platform.using(host_platform.MACOS, real_syscalls=False):
        _use_fake_libc(monkeypatch, _fake_libc(None))
        assert video_ingest_plan._is_darwin_apfs(tmp_path) is False
        _use_fake_libc(monkeypatch, _fake_libc(_failing))
        assert video_ingest_plan._is_darwin_apfs(tmp_path) is False
        _use_fake_libc(monkeypatch, _fake_libc(_raising))
        assert video_ingest_plan._is_darwin_apfs(tmp_path) is False

        def _no_libc(*_a: object, **_k: object) -> object:
            raise OSError("no libc")

        monkeypatch.setattr(ctypes, "CDLL", _no_libc)
        assert video_ingest_plan._is_darwin_apfs(tmp_path) is False


def test_safe_resolve_returns_the_original_path_when_resolution_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looping = tmp_path / "loop"
    real_resolve = Path.resolve

    def _resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
        if self == looping:
            raise OSError("symlink loop")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _resolve)

    assert video_ingest_plan._safe_resolve(looping) == looping


def test_negative_sizes_and_thresholds_are_rejected_with_invalid_arguments() -> None:
    with pytest.raises(CodedValueError, match="size_bytes must be non-negative") as excinfo:
        choose_storage_mode(size_bytes=-1, volume=LOCAL_VOLUME)
    assert excinfo.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError, match="reference_threshold_bytes") as excinfo:
        choose_storage_mode(size_bytes=1, volume=LOCAL_VOLUME, reference_threshold_bytes=-1)
    assert excinfo.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError, match="size_bytes must be non-negative") as excinfo:
        estimate_preview_disk_bytes(duration_sec=10.0, size_bytes=-5)
    assert excinfo.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError, match="reference_threshold_bytes") as excinfo:
        plan_video_ingest_preflight(
            [VideoPreflightInput(Path("a.mp4"), 10)],
            Path("dest"),
            volume_probe=lambda _s, _d: LOCAL_VOLUME,
            reference_threshold_bytes=-1,
        )
    assert excinfo.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError, match="size_bytes must be non-negative") as excinfo:
        plan_video_ingest_preflight(
            [VideoPreflightInput(Path("a.mp4"), -10)],
            Path("dest"),
            volume_probe=lambda _s, _d: LOCAL_VOLUME,
        )
    assert excinfo.value.code == "invalid_arguments"


def test_container_ext_without_a_dot_is_normalized_before_the_braw_check() -> None:
    decision = check_video_codec_policy(
        VideoStreamDescriptor(codec_name="mystery", container_ext="BRAW")
    )

    assert decision.status == "refused"
    assert decision.code == "unsupported_codec_braw"


def test_preflight_plans_files_without_stream_metadata_and_tolerates_unknown_free_space() -> None:
    unknown_free = VolumeCapabilities(
        supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=None
    )
    items = [VideoPreflightInput(Path("ep1.mp4"), 2_000_000, duration_sec=30.0)]

    plan = plan_video_ingest_preflight(
        items, Path("dest"), volume_probe=lambda _s, _d: unknown_free
    )

    assert plan.accepted_count == 1
    assert plan.refused_count == 0
    assert plan.items[0].codec_decision is None
    assert plan.items[0].storage_mode == "copy"
    assert plan.items[0].copy_bytes == 2_000_000
    assert plan.destination_free_bytes is None
    assert plan.has_sufficient_space is None
    assert plan.warnings == ()


def test_preflight_with_only_refused_files_falls_back_to_destination_free_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        video_ingest_plan.shutil, "disk_usage", lambda _p: SimpleNamespace(free=777_000)
    )
    refused = VideoPreflightInput(tmp_path / "clip.braw", 5_000)

    plan = plan_video_ingest_preflight([refused], tmp_path / "dest")

    assert plan.accepted_count == 0
    assert plan.refused_count == 1
    assert plan.items[0].storage_mode is None
    assert plan.destination_free_bytes == 777_000
    assert plan.has_sufficient_space is True
    assert plan.warnings == ("1 file(s) refused by video codec policy.",)


def test_preflight_keeps_free_space_unknown_when_a_caller_probe_never_reports_it() -> None:
    refused = VideoPreflightInput(Path("clip.r3d"), 5_000)

    plan = plan_video_ingest_preflight(
        [refused], Path("dest"), volume_probe=lambda _s, _d: LOCAL_VOLUME
    )

    assert plan.destination_free_bytes is None
    assert plan.has_sufficient_space is None


def test_vendor_without_a_known_name_is_unknown_and_unlabelled_sound_is_unmatched() -> None:
    paths = [
        Path("Mystery Host.wav"),
        Path("Mystery Host.mp4"),
        Path("audio.wav"),
        Path("20240131.mp4"),
        Path("notes.txt"),
    ]

    plan = pair_vendor_folder_media(paths, folder_name="session export")

    assert plan.vendor == "unknown"
    assert [p.speaker_label for p in plan.people] == ["Camera", "Mystery Host"]
    assert plan.people[0].video_paths == (Path("20240131.mp4"),)
    assert plan.people[1].audio_paths == (Path("Mystery Host.wav"),)
    assert plan.people[1].video_paths == (Path("Mystery Host.mp4"),)
    assert plan.unmatched_paths == (Path("audio.wav"), Path("notes.txt"))


def test_speaker_labels_keep_words_that_already_carry_inner_capitals() -> None:
    plan = pair_vendor_folder_media([Path("USA_guest.wav")], folder_name="zoom export")

    assert plan.vendor == "zoom"
    assert [p.speaker_label for p in plan.people] == ["USA Guest"]

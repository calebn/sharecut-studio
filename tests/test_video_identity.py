"""Tests for video file identity, streaming SHA-256, relink, storage preflight, codec policy, and grouping."""

from __future__ import annotations

import hashlib
import resource
import time
import tracemalloc
from dataclasses import replace
from pathlib import Path

import pytest

from podcast_mcp.engines import video_identity
from podcast_mcp.engines.video_identity import (
    QUICK_FP_WINDOW_BYTES,
    VIDEO_MEDIA_EXTENSIONS,
    QuickFingerprint,
    RelinkTarget,
    StreamHashCancelled,
    StreamHashProgress,
    compute_quick_fp,
    is_video_media_path,
    relink_by_quick_fp,
    stream_sha256,
)
from podcast_mcp.engines.video_ingest_plan import (
    REFERENCE_SIZE_THRESHOLD_BYTES,
    VideoPreflightInput,
    VideoStreamDescriptor,
    VolumeCapabilities,
    check_video_codec_policy,
    choose_storage_mode,
    estimate_preview_disk_bytes,
    group_camera_chapters,
    pair_vendor_folder_media,
    plan_video_ingest_preflight,
    probe_volume_capabilities,
)
from podcast_mcp.util import host_platform


def _rss_bytes() -> int:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return usage if host_platform.current().kernel == "darwin" else usage * 1024


def test_video_media_extensions_and_predicate() -> None:
    assert {".mp4", ".mov", ".m4v", ".mkv", ".webm"} == set(VIDEO_MEDIA_EXTENSIONS)
    assert is_video_media_path(Path("cam.MP4"))
    assert is_video_media_path(Path("cam.Mov"))
    assert is_video_media_path(Path("cam.webm"))
    assert not is_video_media_path(Path("audio.wav"))
    assert not is_video_media_path(Path("raw.braw"))


def test_quick_fp_validation_and_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")

    with pytest.raises(ValueError, match="window_bytes"):
        compute_quick_fp(empty, window_bytes=0)

    fp = compute_quick_fp(empty)
    assert fp.size_bytes == 0
    assert fp.window_bytes == QUICK_FP_WINDOW_BYTES
    assert fp.version == "v1"
    assert fp.to_dict()["digest"] == fp.digest


def test_quick_fp_small_file_hashes_all_bytes(tmp_path: Path) -> None:
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    payload = bytearray(b"x" * 2048)
    a.write_bytes(payload)
    payload[1024] = ord("y")
    b.write_bytes(payload)

    assert (
        compute_quick_fp(a, window_bytes=1024).digest
        != compute_quick_fp(b, window_bytes=1024).digest
    )


def test_quick_fp_large_file_samples_three_windows_only(tmp_path: Path) -> None:
    window = 64
    size = window * 10
    base = tmp_path / "base.mp4"
    gap_edit = tmp_path / "gap_edit.mp4"
    mid_edit = tmp_path / "mid_edit.mp4"

    raw = bytearray(b"A" * size)
    base.write_bytes(raw)

    gap_bytes = bytearray(raw)
    gap_bytes[window + 10] = ord("Z")
    gap_edit.write_bytes(gap_bytes)

    mid_bytes = bytearray(raw)
    mid_bytes[(size - window) // 2 + 5] = ord("M")
    mid_edit.write_bytes(mid_bytes)

    fp_base = compute_quick_fp(base, window_bytes=window)
    fp_gap = compute_quick_fp(gap_edit, window_bytes=window)
    fp_mid = compute_quick_fp(mid_edit, window_bytes=window)

    assert fp_base.digest == fp_gap.digest
    assert fp_base.digest != fp_mid.digest


def test_quick_fp_2gib_sparse_file_is_o1_fast_and_low_memory(tmp_path: Path) -> None:
    two_gib = 2 * (1 << 30)
    sparse = tmp_path / "sparse_2gib.mov"
    try:
        with sparse.open("wb") as handle:
            handle.truncate(two_gib)
            handle.seek(0)
            handle.write(b"HEAD_MARKER_1234")
            handle.seek((two_gib - QUICK_FP_WINDOW_BYTES) // 2)
            handle.write(b"MID_MARKER_5678")
            handle.seek(two_gib - 16)
            handle.write(b"TAIL_MARKER_9012")

        tracemalloc.start()
        t0 = time.monotonic()
        fp = compute_quick_fp(sparse)
        elapsed = time.monotonic() - t0
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        assert fp.size_bytes == two_gib
        assert elapsed < 0.5
        assert peak < 16 * 1024 * 1024
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        sparse.unlink(missing_ok=True)


def test_stream_sha256_empty_progress_and_cancel(tmp_path: Path) -> None:
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    events: list[StreamHashProgress] = []

    with pytest.raises(ValueError, match="chunk_size"):
        stream_sha256(empty, chunk_size=0)

    res = stream_sha256(empty, on_progress=events.append)
    assert res.sha256 == hashlib.sha256(b"").hexdigest()
    assert res.size_bytes == 0
    assert res.chunks_read == 0
    assert events == [StreamHashProgress(bytes_read=0, total_bytes=0, fraction=1.0)]

    sample = tmp_path / "sample.mp4"
    sample.write_bytes(b"0123456789abcdef" * 4)
    chunks_seen = 0

    def cancel_after_one() -> bool:
        return chunks_seen >= 1

    def track_progress(progress: StreamHashProgress) -> None:
        nonlocal chunks_seen
        assert progress.bytes_read > 0
        chunks_seen += 1

    with pytest.raises(StreamHashCancelled):
        stream_sha256(
            sample,
            chunk_size=16,
            on_progress=track_progress,
            should_cancel=cancel_after_one,
        )


def test_stream_sha256_64mib_bounded_memory_under_256mb(tmp_path: Path) -> None:
    total = 64 * 1024 * 1024
    big = tmp_path / "big_64mib.mp4"
    progress_points: list[float] = []
    try:
        with big.open("wb") as handle:
            handle.truncate(total)
            handle.seek(0)
            handle.write(b"START")
            handle.seek(total - 3)
            handle.write(b"END")

        rss_before = _rss_bytes()
        tracemalloc.start()
        result = stream_sha256(
            big,
            chunk_size=1024 * 1024,
            on_progress=lambda p: progress_points.append(p.fraction),
        )
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rss_delta = _rss_bytes() - rss_before

        assert result.size_bytes == total
        assert result.chunks_read == 64
        assert progress_points[-1] == pytest.approx(1.0)
        assert peak < 16 * 1024 * 1024
        assert rss_delta < 64 * 1024 * 1024
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        big.unlink(missing_ok=True)


def test_relink_unique_match_and_size_prefilter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    search_root = tmp_path / "archive"
    nested = search_root / "nested"
    nested.mkdir(parents=True)

    target_file = nested / "renamed_cam.mov"
    target_file.write_bytes(b"unique-video-content-12345")
    wrong_size = search_root / "other.mp4"
    wrong_size.write_bytes(b"short")

    fp = compute_quick_fp(target_file)
    opened_for_fp: list[Path] = []
    real_compute = video_identity.compute_quick_fp

    def spy_compute(path: Path, *, window_bytes: int = QUICK_FP_WINDOW_BYTES) -> QuickFingerprint:
        opened_for_fp.append(path)
        return real_compute(path, window_bytes=window_bytes)

    monkeypatch.setattr(video_identity, "compute_quick_fp", spy_compute)

    matches = relink_by_quick_fp(
        [
            RelinkTarget(
                media_id="m1",
                quick_fp=fp.digest,
                size_bytes=fp.size_bytes,
                original_name="orig.mov",
            )
        ],
        [search_root],
    )
    assert len(matches) == 1
    assert matches[0].status == "matched"
    assert matches[0].matched_path == target_file.resolve()
    assert matches[0].verified_by == "quick_fp"
    assert wrong_size.resolve() not in opened_for_fp


def test_relink_collision_disambiguation_duplicates_and_missing(tmp_path: Path) -> None:
    window = 32
    size = window * 6
    base = bytearray(b"A" * size)
    alt = bytearray(base)
    alt[window + 4] = ord("B")

    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()

    f_real = dir_a / "clip1.mp4"
    f_alt = dir_a / "clip2.mp4"
    f_real.write_bytes(base)
    f_alt.write_bytes(alt)

    fp = compute_quick_fp(f_real, window_bytes=window)
    real_sha = stream_sha256(f_real).sha256

    disambiguated = relink_by_quick_fp(
        [
            RelinkTarget(
                media_id="m_disambig",
                quick_fp=fp.digest,
                size_bytes=size,
                sha256=real_sha,
                window_bytes=window,
            )
        ],
        [dir_a],
    )
    assert disambiguated[0].status == "matched"
    assert disambiguated[0].matched_path == f_real.resolve()
    assert disambiguated[0].verified_by == "sha256"

    unhashed = RelinkTarget(
        media_id="m_no_sha",
        quick_fp=fp.digest,
        size_bytes=size,
        original_name="cam.mp4",
        window_bytes=window,
    )
    (different,) = relink_by_quick_fp([unhashed], [dir_a])
    assert (different.status, different.matched_path) == ("ambiguous", None)
    assert different.reason == (
        "cam.mp4 could be any of these different files: dir_a/clip1.mp4, dir_a/clip2.mp4. "
        "Search a folder that holds only the right one."
    )

    # Any of the same copies will do: first the one with the old name, then the one least deep.
    deep = dir_a / "deeper"
    deep.mkdir()
    for copy in (dir_b / "aaa.mp4", deep / "aa.mp4"):
        copy.write_bytes(base)
    hashed = replace(unhashed, sha256=real_sha)
    (copied,) = relink_by_quick_fp([hashed], [dir_a, dir_b])
    assert (copied.status, copied.verified_by) == ("matched", "sha256")
    assert copied.matched_path == f_real.resolve()
    named = deep / "cam.mp4"
    named.write_bytes(base)
    assert relink_by_quick_fp([hashed], [dir_a, dir_b])[0].matched_path == named.resolve()
    (same,) = relink_by_quick_fp([unhashed], [deep])
    assert (same.status, same.verified_by) == ("matched", "quick_fp")
    assert same.matched_path == named.resolve()

    wrong_sha = relink_by_quick_fp(
        [
            RelinkTarget(
                media_id="m_wrong",
                quick_fp=fp.digest,
                size_bytes=size,
                sha256="0" * 64,
                window_bytes=window,
            )
        ],
        [dir_a],
    )
    assert wrong_sha[0].status == "missing"

    strict_unique = relink_by_quick_fp(
        [
            RelinkTarget(
                media_id="m_strict",
                quick_fp=fp.digest,
                size_bytes=size,
                sha256="0" * 64,
                window_bytes=window,
            )
        ],
        [f_real],
    )
    assert strict_unique[0].status == "missing"


def test_relink_symlink_escape_broken_symlink_and_cancel(tmp_path: Path) -> None:
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"secret-outside-video")
    fp = compute_quick_fp(outside)

    search_dir = tmp_path / "search"
    search_dir.mkdir()
    (search_dir / "escape.mp4").symlink_to(outside)
    (search_dir / "broken.mp4").symlink_to(tmp_path / "does_not_exist.mp4")

    res = relink_by_quick_fp(
        [RelinkTarget(media_id="m_esc", quick_fp=fp.digest, size_bytes=fp.size_bytes)],
        [search_dir],
    )
    assert res[0].status == "missing"

    with pytest.raises(StreamHashCancelled):
        relink_by_quick_fp(
            [RelinkTarget(media_id="m_cancel", quick_fp=fp.digest, size_bytes=fp.size_bytes)],
            [outside],
            should_cancel=lambda: True,
        )


def test_choose_storage_mode_boundaries_and_volume_probe(tmp_path: Path) -> None:
    clone_vol = VolumeCapabilities(supports_clone=True, is_local_fixed=True, is_same_volume=True)
    fixed_vol = VolumeCapabilities(supports_clone=False, is_local_fixed=True, is_same_volume=False)
    rem_vol = VolumeCapabilities(supports_clone=False, is_local_fixed=False, is_same_volume=False)

    assert choose_storage_mode(size_bytes=100, volume=clone_vol)[0] == "clone"
    assert (
        choose_storage_mode(size_bytes=REFERENCE_SIZE_THRESHOLD_BYTES, volume=fixed_vol)[0]
        == "copy"
    )
    assert (
        choose_storage_mode(size_bytes=REFERENCE_SIZE_THRESHOLD_BYTES + 1, volume=fixed_vol)[0]
        == "reference"
    )
    assert (
        choose_storage_mode(size_bytes=REFERENCE_SIZE_THRESHOLD_BYTES + 1, volume=rem_vol)[0]
        == "copy"
    )

    with pytest.raises(ValueError, match="size_bytes"):
        choose_storage_mode(size_bytes=-1, volume=fixed_vol)

    src = tmp_path / "clip.mp4"
    src.write_bytes(b"video")
    dest = tmp_path / "workspace" / "sub"

    with host_platform.using(host_platform.LINUX):
        caps_linux = probe_volume_capabilities(src, dest)
        assert caps_linux.supports_clone is False
        assert caps_linux.is_local_fixed is True
        assert caps_linux.is_same_volume is True
        assert caps_linux.free_bytes is not None

        caps_unc = probe_volume_capabilities(Path("//nas/share/clip.mp4"), dest)
        assert caps_unc.is_local_fixed is False

    with host_platform.using(host_platform.MACOS, real_syscalls=False):
        caps_vol = probe_volume_capabilities(Path("/Volumes/SD_CARD/clip.mp4"), dest)
        assert caps_vol.is_local_fixed is False
        assert caps_vol.supports_clone is False


def test_preview_estimate_and_preflight_summary(tmp_path: Path) -> None:
    est_timed = estimate_preview_disk_bytes(duration_sec=120.0, size_bytes=100_000)
    assert est_timed == 120 * 250_000 + 2 * 1_500_000 + 5_000_000
    assert estimate_preview_disk_bytes(duration_sec=None, size_bytes=100_000) == 5_000_000

    accepted_file = tmp_path / "cam.mp4"
    refused_file = tmp_path / "cam.braw"

    def fake_probe(_src: Path, _dest: Path) -> VolumeCapabilities:
        return VolumeCapabilities(
            supports_clone=False,
            is_local_fixed=True,
            is_same_volume=False,
            free_bytes=10_000_000,
        )

    summary = plan_video_ingest_preflight(
        [
            VideoPreflightInput(
                path=accepted_file,
                size_bytes=500_000_000,
                duration_sec=60.0,
                stream=VideoStreamDescriptor(codec_name="h264"),
            ),
            VideoPreflightInput(path=refused_file, size_bytes=2_000_000_000),
        ],
        tmp_path,
        volume_probe=fake_probe,
    )
    assert summary.accepted_count == 1
    assert summary.refused_count == 1
    assert summary.total_source_bytes == 500_000_000
    assert summary.total_copy_bytes == 500_000_000
    assert summary.total_preview_bytes > 0
    assert summary.total_additional_bytes == summary.total_copy_bytes + summary.total_preview_bytes
    assert summary.has_sufficient_space is False
    assert len(summary.warnings) == 2

    sufficient = plan_video_ingest_preflight(
        [
            VideoPreflightInput(
                path=accepted_file,
                size_bytes=2 * REFERENCE_SIZE_THRESHOLD_BYTES,
                duration_sec=10.0,
                stream=VideoStreamDescriptor(codec_name="hevc"),
            )
        ],
        tmp_path,
        volume_probe=lambda _s, _d: VolumeCapabilities(
            supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=1 << 30
        ),
    )
    assert sufficient.total_copy_bytes == 0
    assert sufficient.has_sufficient_space is True
    assert sufficient.warnings == ()


@pytest.mark.parametrize(
    ("stream", "expected_hdr", "expected_tonemap"),
    [
        (VideoStreamDescriptor(codec_name="h264"), "sdr", False),
        (VideoStreamDescriptor(codec_name="hevc", pix_fmt="yuv420p10le"), "sdr", False),
        (
            VideoStreamDescriptor(codec_name="hevc", color_transfer="arib-std-b67"),
            "hlg",
            True,
        ),
        (VideoStreamDescriptor(codec_name="hevc", color_transfer="smpte2084"), "pq", True),
        (
            VideoStreamDescriptor(codec_name="hevc", has_dolby_vision_rpu=True),
            "dolby_vision_base",
            True,
        ),
        (VideoStreamDescriptor(codec_name="prores", codec_tag="apch", profile="HQ"), "sdr", False),
        (VideoStreamDescriptor(codec_name="prores_ks", codec_tag="ap4h"), "sdr", False),
        (VideoStreamDescriptor(codec_name="vp8"), "sdr", False),
        (VideoStreamDescriptor(codec_name="vp9"), "sdr", False),
        (VideoStreamDescriptor(codec_name="av1"), "sdr", False),
    ],
)
def test_codec_policy_accepts_allowlisted_and_classifies_hdr(
    stream: VideoStreamDescriptor,
    expected_hdr: str,
    expected_tonemap: bool,
) -> None:
    decision = check_video_codec_policy(stream)
    assert decision.status == "accepted"
    assert decision.hdr_transfer == expected_hdr
    assert decision.requires_tone_map is expected_tonemap


@pytest.mark.parametrize(
    ("stream", "expected_code"),
    [
        (VideoStreamDescriptor(codec_name="prores_raw"), "unsupported_codec_prores_raw"),
        (VideoStreamDescriptor(codec_name="prores_raw_hq"), "unsupported_codec_prores_raw"),
        (
            VideoStreamDescriptor(codec_name="prores", codec_tag="aprn"),
            "unsupported_codec_prores_raw",
        ),
        (
            VideoStreamDescriptor(codec_name="prores", codec_tag="aprh"),
            "unsupported_codec_prores_raw",
        ),
        (
            VideoStreamDescriptor(codec_name="prores", profile="ProRes RAW"),
            "unsupported_codec_prores_raw",
        ),
        (VideoStreamDescriptor(codec_name="braw"), "unsupported_codec_braw"),
        (VideoStreamDescriptor(codec_name="", container_ext=".braw"), "unsupported_codec_braw"),
        (VideoStreamDescriptor(codec_name="r3d"), "unsupported_codec_camera_raw"),
        (
            VideoStreamDescriptor(codec_name="", container_ext=".r3d"),
            "unsupported_codec_camera_raw",
        ),
        (VideoStreamDescriptor(codec_name="arriraw"), "unsupported_codec_camera_raw"),
        (VideoStreamDescriptor(codec_name="cinemadng"), "unsupported_codec_camera_raw"),
        (VideoStreamDescriptor(codec_name="mjpeg"), "unsupported_video_codec"),
        (VideoStreamDescriptor(codec_name=""), "unsupported_video_codec"),
    ],
)
def test_codec_policy_refuses_camera_raw_and_unlisted_codecs(
    stream: VideoStreamDescriptor, expected_code: str
) -> None:
    decision = check_video_codec_policy(stream)
    assert decision.status == "refused"
    assert decision.code == expected_code


def test_group_camera_chapters(tmp_path: Path) -> None:
    paths = [
        tmp_path / "GX020042.MP4",
        tmp_path / "GX010042.MP4",
        tmp_path / "GH010007.MP4",
        tmp_path / "GP020099.MP4",
        tmp_path / "GOPR0099.MP4",
        tmp_path / "GP010099.MP4",
        tmp_path / "panel_part10.mov",
        tmp_path / "panel_part2.mov",
        tmp_path / "panel_part1.mov",
        tmp_path / "solo_part1.mov",
        tmp_path / "C0001.MP4",
        tmp_path / "C0002.MP4",
    ]
    groups = group_camera_chapters(paths)
    by_key = [(g.group_key, g.camera_family, [f.name for f in g.files]) for g in groups]

    assert ("gopro:GX:0042", "gopro", ["GX010042.MP4", "GX020042.MP4"]) in by_key
    assert ("gopro:GH:0007", "gopro", ["GH010007.MP4"]) in by_key
    assert ("gopro:GOPR:0099", "gopro", ["GOPR0099.MP4", "GP010099.MP4", "GP020099.MP4"]) in by_key
    assert (
        "chapter:panel.mov",
        "chapter_suffix",
        ["panel_part1.mov", "panel_part2.mov", "panel_part10.mov"],
    ) in by_key
    assert ("single:solo_part1.mov", "single", ["solo_part1.mov"]) in by_key
    assert ("single:C0001.MP4", "single", ["C0001.MP4"]) in by_key
    assert ("single:C0002.MP4", "single", ["C0002.MP4"]) in by_key


@pytest.mark.parametrize(
    ("folder_name", "filenames", "expected_vendor"),
    [
        (
            "Riverside Export",
            [
                "Alice Smith_Riverside_2026-04-01_raw-video.mp4",
                "Alice Smith_Riverside_2026-04-01_raw-audio.wav",
                "Bob_cfr.mp4",
                "Bob.wav",
                "notes.txt",
            ],
            "riverside",
        ),
        (
            "Zoom Session",
            [
                "GMT20260401-140000_Recording_Alice_Smith.mp4",
                "GMT20260401-140000_Recording_Alice_Smith.m4a",
            ],
            "zoom",
        ),
        (
            "Episode 42",
            [
                "Alice_Smith_SquadCast_2026-04-01_video.mp4",
                "Alice_Smith_SquadCast_2026-04-01_audio.wav",
            ],
            "squadcast",
        ),
        (
            "Podcast Raw",
            [
                "zencastr-alice-smith-track.mp4",
                "zencastr-alice-smith-track.wav",
            ],
            "zencastr",
        ),
    ],
)
def test_pair_vendor_folder_media(
    tmp_path: Path, folder_name: str, filenames: list[str], expected_vendor: str
) -> None:
    paths = [tmp_path / name for name in filenames]
    plan = pair_vendor_folder_media(paths, folder_name=folder_name)

    assert plan.vendor == expected_vendor
    assert len(plan.people) >= 1
    alice = next(p for p in plan.people if p.speaker_label == "Alice Smith")
    assert len(alice.audio_paths) == 1
    assert len(alice.video_paths) == 1
    if "notes.txt" in filenames:
        assert plan.unmatched_paths == (tmp_path / "notes.txt",)
    else:
        assert plan.unmatched_paths == ()

"""Camera proxy / sprite / still / manifest service (VID-07, #6034): fake runner plus one real run."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.disk_usage_fake import DiskUsage

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.video_args import build_sprite_sheet_args
from podcast_mcp.engines.video_cache import touch_entry
from podcast_mcp.engines.video_colors import SourceColors
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_probe_parser import RotationDegrees
from podcast_mcp.engines.video_proxy_plan import (
    RELAY_MAX_SEGMENT_BYTES,
    ManifestAudience,
    SpriteSheetPlan,
    plan_proxy_build_queue,
    plan_sprite_sheets,
)
from podcast_mcp.engines.video_reframe import PixelCrop
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import SourceRecording, Track
from podcast_mcp.models.video import Camera, CameraMedia, MediaStorage, VideoStreamInfo
from podcast_mcp.services.media import _video_proxies_build, video_proxies
from podcast_mcp.services.media.video_proxies import (
    MIN_SOURCE_FPS,
    CameraVideoSource,
    VideoProxyService,
    project_camera_quick_fps,
    project_has_cameras,
    resolve_project_camera_source,
)
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, RecordingProgress, bind_progress
from podcast_mcp.util.project_state import render_cancel_scope

FP = "abcd1234efgh"
FP_B = "wxyz5678ijkl"
CAP_360 = 2 * 1024 * 1024
GIB = 1024 * 1024 * 1024

HW = VideoEncoderProbe("hw", "h264_videotoolbox", "hw: h264_videotoolbox", (), (), "sha")
NO_ENCODER = VideoEncoderProbe("none", None, "hw: none", (), (), "sha")


class FakeRunner:
    """Parses the output path (last argv element) and writes ``size_for(argv)`` bytes there."""

    def __init__(self, size_for: Callable[[Sequence[str]], int] | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._size_for = size_for or (lambda _argv: 1000)
        self._lock = threading.Lock()

    def __call__(self, argv: Sequence[str]) -> None:
        with self._lock:
            self.calls.append(tuple(argv))
        Path(argv[-1]).write_bytes(b"x" * self._size_for(argv))

    def jobs(self) -> list[tuple[str, str]]:
        """``(tier, stem)`` per call in order; the stem is ``seg_00001`` or ``sheet_0000``."""
        return [(_tier_of(argv), Path(argv[-1]).name.split("-")[1]) for argv in self.calls]


def _tier_of(argv: Sequence[str]) -> str:
    joined = " ".join(argv)
    for marker, tier in (("scale=960:540", "540"), ("scale=640:360", "360")):
        if marker in joined:
            return tier
    return "1080" if "scale=1920:1080" in joined else "other"


class RaisingRunner:
    """Writes a partial file, then fails like a crashed encoder."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def __call__(self, argv: Sequence[str]) -> None:
        Path(argv[-1]).write_bytes(b"partial")
        raise self._error


def _source(tmp_path: Path, duration: float = 25.0, fp: str = FP) -> CameraVideoSource:
    return CameraVideoSource(fp, tmp_path / "cam.mov", duration, 1920, 1080, 30.0)


def _service(tmp_path: Path, **overrides: Any) -> VideoProxyService:
    workspace = overrides.pop("workspace", tmp_path / "proj")
    workspace.mkdir(parents=True, exist_ok=True)
    options: dict[str, Any] = {
        "ffmpeg_bin": "ffmpeg-fake",
        "probe": HW,
        "runner": FakeRunner(),
        "local_cache_base": tmp_path / "cache",
    }
    options.update(overrides)
    return VideoProxyService(workspace, **options)


def _entry(service: VideoProxyService, quick_fp: str = FP) -> Path:
    return service.cache_location().cache_root / quick_fp


def _usage(total: int = 100 * GIB, free: int = 50 * GIB) -> Callable[[Path], DiskUsage]:
    return lambda _path: DiskUsage(total=total, used=total - free, free=free)


def _no_temp_files(service: VideoProxyService) -> bool:
    return not list(_entry(service).rglob("part-*"))


# --- CameraVideoSource -------------------------------------------------------------------------


def test_source_normalizes_values(tmp_path: Path) -> None:
    raw_path: Any = str(tmp_path / "a.mov")
    source = CameraVideoSource(FP, raw_path, 10, 1920, 1080, fps=25)
    assert source.source_path == tmp_path / "a.mov"
    assert source.duration_sec == 10.0
    assert isinstance(source.fps, float)


_BASE: dict[str, Any] = {
    "quick_fp": FP,
    "source_path": Path("cam.mov"),
    "duration_sec": 10.0,
    "width": 1920,
    "height": 1080,
    "fps": 30.0,
}
_HOSTILE: list[tuple[str, Any]] = [
    ("quick_fp", "../escape"),
    ("quick_fp", "short"),
    ("quick_fp", 12345678),
    ("source_path", 5),
    ("source_path", ""),
    ("source_path", "   "),
    ("source_path", "a\x00b.mov"),
    ("source_path", "-rf"),
    ("source_path", " -rf"),
    ("source_path", "\t--flag.mov"),
    ("source_path", "../cam.mov"),
    ("source_path", Path("a/../b.mov")),
    ("duration_sec", True),
    ("duration_sec", float("nan")),
    ("duration_sec", float("inf")),
    ("duration_sec", -1.0),
    ("duration_sec", 0),
    ("duration_sec", 1e308),
    ("duration_sec", 10**400),
    ("duration_sec", "10"),
    ("duration_sec", None),
    ("duration_sec", 49 * 3600.0),
    ("width", True),
    ("width", 1),
    ("width", 1.5),
    ("width", 10**400),
    ("width", 40_000),
    ("width", "1920"),
    ("height", False),
    ("height", 10**400),
    ("fps", float("nan")),
    ("fps", 0),
    ("fps", 1e-4),
    ("fps", MIN_SOURCE_FPS * 0.5),
    ("fps", float("inf")),
    ("fps", True),
    ("fps", 10**400),
]


@pytest.mark.parametrize(("field", "value"), _HOSTILE)
def test_source_rejects_hostile_inputs(field: str, value: Any) -> None:
    with pytest.raises(CodedValueError):
        CameraVideoSource(**{**_BASE, field: value})


# --- a file that another one replaced -----------------------------------------------------------


def test_another_file_with_the_same_name_gets_no_previews(tmp_path: Path) -> None:
    camera = tmp_path / "cam.mov"
    camera.write_bytes(b"imported")
    source = _source(tmp_path, fp=compute_quick_fp(camera).digest)
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)

    camera.write_bytes(b"another film")
    for refused in (
        lambda: service.build_camera_proxies(source),
        lambda: service.extract_full_res_still(source, 1.0),
    ):
        with pytest.raises(CodedValueError, match="Relink the original") as error:
            refused()
        assert error.value.code == "video_file_changed"
    assert runner.calls == []

    camera.write_bytes(b"imported")
    assert service.build_camera_proxies(source).built == 7


def test_a_file_replaced_while_a_preview_is_made_leaves_none(tmp_path: Path) -> None:
    camera = tmp_path / "cam.mov"
    camera.write_bytes(b"imported")
    source = _source(tmp_path, fp=compute_quick_fp(camera).digest)
    make = FakeRunner()

    def replaced_meanwhile(argv: Sequence[str]) -> None:
        make(argv)
        camera.write_bytes(b"another film")

    service = _service(tmp_path, runner=replaced_meanwhile)
    with pytest.raises(CodedValueError, match="changed since it was imported"):
        service.build_camera_proxies(source)
    assert service.preview_counts(source) == (0, 7)
    assert _no_temp_files(service)


# --- slow-motion files -------------------------------------------------------------------------


def test_a_slow_motion_camera_gets_previews_at_60_fps(tmp_path: Path) -> None:
    runner = FakeRunner()
    source = dataclasses.replace(_source(tmp_path, 12.0), fps=480.0)
    service = _service(tmp_path, runner=runner)
    assert service.build_camera_proxies(source).built == 5
    playback = [argv for argv in runner.calls if argv[-1].endswith(".mp4")]
    assert len(playback) == 4
    assert all("fps=fps=60:" in " ".join(argv) for argv in playback)
    spans = service.build_camera_manifest(source, "host").tiers["proxy_540p"]
    assert [(part.start_sec, part.end_sec) for part in spans] == [(0.0, 10.0), (10.0, 12.0)]


def test_a_camera_with_faster_previews_goes_on_at_its_own_rate(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = dataclasses.replace(_source(tmp_path), fps=120.0)
    service.build_camera_proxies(source, max_jobs=1)  # only the sprites, before there was a limit
    manifest = _entry(service) / "manifest.json"
    marked = json.loads(manifest.read_text())
    marked.pop("playback_limited")
    manifest.write_text(json.dumps(marked))
    made_before = _entry(service) / "proxies/540p/seg_00000.mp4"
    made_before.write_bytes(b"at 120 fps")

    assert service.build_camera_proxies(source, include_1080p_local=True).built == 8
    assert made_before.read_bytes() == b"at 120 fps"
    playback = [argv for argv in runner.calls if argv[-1].endswith(".mp4")]
    assert len(playback) == 8
    assert all("fps=fps=120:" in " ".join(argv) for argv in playback)


def test_a_slow_motion_camera_stays_at_60_fps_when_its_build_goes_on(tmp_path: Path) -> None:
    runner = FakeRunner()
    source = dataclasses.replace(_source(tmp_path), fps=120.0)
    for _start in range(2):
        _service(tmp_path, runner=runner).build_camera_proxies(source, max_jobs=3)
    playback = [argv for argv in runner.calls if argv[-1].endswith(".mp4")]
    assert len(playback) == 5
    assert all("fps=fps=60:" in " ".join(argv) for argv in playback)


# --- build ordering / cache --------------------------------------------------------------------


def test_sprites_first_then_outward_from_playhead(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    result = service.build_camera_proxies(_source(tmp_path), playhead_sec=12.0)

    assert runner.jobs() == [
        ("other", "sheet_0000"),
        ("540", "seg_00001"),
        ("360", "seg_00001"),  # a phone gets a picture at the playhead as soon as a computer does
        ("540", "seg_00002"),
        ("540", "seg_00000"),
        ("360", "seg_00002"),
        ("360", "seg_00000"),
    ]
    assert [o.status for o in result.outcomes] == ["built"] * 7
    assert (result.built, result.cached, result.failed) == (7, 0, 0)
    assert result.outcomes[0].asset_key == "sprites/sheet_0000.jpg"
    assert result.outcomes[0].tier is None
    assert result.outcomes[1].asset_key == "proxies/540p/seg_00001.mp4"
    assert result.outcomes[1].byte_size == 1000
    assert _no_temp_files(service)
    assert result.cache_root == service.cache_location().cache_root
    assert not result.redirected_for_cloud_sync


def test_second_run_is_fully_cached_and_spawns_nothing(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = _source(tmp_path)
    service.build_camera_proxies(source)
    assert len(runner.calls) == 7

    again = service.build_camera_proxies(source, playhead_sec=3.0)
    assert len(runner.calls) == 7
    assert (again.built, again.cached, again.failed) == (0, 7, 0)
    assert {o.byte_size for o in again.outcomes} == {1000}


def test_cached_rebuild_never_resolves_ffmpeg_or_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[str | None] = []
    probes: list[object] = []

    class StubEngine:
        def __init__(self, ffmpeg: str | None = None) -> None:
            built.append(ffmpeg)
            self.ffmpeg = "stub-ffmpeg"

        def video_keyframe_gap_sec(self, *_args: object, **_kwargs: object) -> float:
            raise AssertionError("only an HEVC file is scanned")

    def stub_probe(engine: object) -> VideoEncoderProbe:
        probes.append(engine)
        return HW

    monkeypatch.setattr(video_proxies, "FFmpegEngine", StubEngine)
    monkeypatch.setattr(video_proxies, "probe_video_encoder_tier", stub_probe)
    runner = FakeRunner()
    source = _source(tmp_path, duration=5.0)

    first = _service(tmp_path, runner=runner, ffmpeg_bin=None, probe=None)
    assert first.build_camera_proxies(source).built == 3
    assert (len(built), len(probes)) == (1, 1)
    assert {call[0] for call in runner.calls} == {"stub-ffmpeg"}

    second = _service(tmp_path, runner=runner, ffmpeg_bin=None, probe=None)
    assert second.build_camera_proxies(source).cached == 3
    second.build_camera_manifest(source, "host")
    second.evict_video_cache(active_quick_fps=(FP,))
    assert (len(built), len(probes)) == (1, 1)


@pytest.mark.parametrize(
    ("size", "sizes_built"),
    [((960, 540), 2), ((540, 960), 2), ((1024, 576), 3), ((1080, 1920), 3)],
)
def test_no_1080p_files_that_are_no_sharper(
    tmp_path: Path, size: tuple[int, int], sizes_built: int
) -> None:
    service = _service(tmp_path)
    source = dataclasses.replace(_source(tmp_path), width=size[0], height=size[1])
    planned = 1 + 3 * sizes_built
    assert service.preview_counts(source, include_1080p_local=True) == (0, planned)
    assert service.build_camera_proxies(source, include_1080p_local=True).built == planned
    assert service.preview_counts(source, include_1080p_local=True) == (planned, planned)


@pytest.mark.parametrize(
    ("rotation", "scale"), [(0, "960:540"), (90, "540:960"), (180, "960:540"), (270, "540:960")]
)
def test_a_turned_file_is_scaled_as_it_is_shown(
    tmp_path: Path, rotation: RotationDegrees, scale: str
) -> None:
    runner = FakeRunner()
    video = VideoStreamInfo(
        codec="h264",
        width=1920,
        height=1080,
        rotation=rotation,
        fps_num=30,
        fps_den=1,
        duration_sec=5.0,
    )
    recording = SourceRecording(id="cam", path="cam.mov", duration_sec=5.0, video=video)
    source = _video_proxies_build.video_source(recording, tmp_path / "cam.mov", FP)
    _service(tmp_path, runner=runner).build_camera_proxies(source, tiers=("proxy_540p",))
    assert any(f"scale={scale}:" in arg for argv in runner.calls for arg in argv)


def test_1080p_only_when_requested(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = _source(tmp_path)
    service.build_camera_proxies(source)
    assert not any(tier == "1080" for tier, _ in runner.jobs())
    assert not list((_entry(service) / "proxies" / "1080p").iterdir())

    requested = service.build_camera_proxies(source, include_1080p_local=True)
    assert requested.built == 3
    assert {o.tier for o in requested.outcomes if o.status == "built"} == {"proxy_1080p_local"}
    assert [t for t, _ in runner.jobs()][-3:] == ["1080"] * 3

    via_tier = _service(tmp_path / "other", runner=FakeRunner())
    result = via_tier.build_camera_proxies(source, tiers=("proxy_1080p_local",))
    assert [o.tier for o in result.outcomes].count("proxy_1080p_local") == 3
    assert result.built == 4


def test_share_and_bucket_manifests_never_touch_1080p(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    source = _source(tmp_path)
    service.build_camera_proxies(source, include_1080p_local=True)
    hashed: list[str] = []
    real_sha = video_proxies.sha256_file

    def spy(path: Path) -> str:
        hashed.append(str(path))
        return real_sha(path)

    monkeypatch.setattr(video_proxies, "sha256_file", spy)

    audiences: tuple[ManifestAudience, ...] = ("share", "bucket")
    for audience in audiences:
        manifest = service.build_camera_manifest(source, audience)
        payload = json.dumps(manifest.to_dict())
        assert "1080" not in payload
        assert str(tmp_path) not in payload
        assert manifest.host_media_hint is None
        assert set(manifest.tiers) == {"proxy_540p", "proxy_360p"}
    assert hashed
    assert not any("1080p" in path for path in hashed)

    host = service.build_camera_manifest(source, "host")
    assert [s.index for s in host.tiers["proxy_1080p_local"]] == [0, 1, 2]
    assert "proxy_1080p_local" in json.dumps(host.to_dict())
    assert str(tmp_path) not in json.dumps(host.to_dict())


def test_manifest_contents_are_content_addressed(tmp_path: Path) -> None:
    service = _service(tmp_path)
    source = _source(tmp_path)
    service.build_camera_proxies(source)
    manifest = service.build_camera_manifest(source, "share")
    segments = manifest.tiers["proxy_540p"]
    assert [(s.index, s.start_sec, s.end_sec) for s in segments] == [
        (0, 0.0, 10.0),
        (1, 10.0, 20.0),
        (2, 20.0, 25.0),
    ]
    seg_file = _entry(service) / "proxies" / "540p" / "seg_00001.mp4"
    assert segments[1].sha256 == hashlib.sha256(seg_file.read_bytes()).hexdigest()
    assert segments[1].asset_key == "proxies/540p/seg_00001.mp4"
    assert [(s.sheet_index, s.byte_size) for s in manifest.sprites] == [(0, 1000)]
    assert manifest.stills == ()
    assert service.build_camera_manifest(source, "share") == manifest


def test_manifest_before_any_build_is_empty_and_audience_is_checked(tmp_path: Path) -> None:
    service = _service(tmp_path)
    source = _source(tmp_path)
    manifest = service.build_camera_manifest(source, "host")
    assert (dict(manifest.tiers), manifest.sprites, manifest.stills) == ({}, (), ())
    bad: Any = "guest"
    with pytest.raises(CodedValueError):
        service.build_camera_manifest(source, bad)


# --- caps and failures -------------------------------------------------------------------------


def test_over_cap_segment_is_deleted_and_never_advertised(tmp_path: Path) -> None:
    def size_for(argv: Sequence[str]) -> int:
        return {"540": RELAY_MAX_SEGMENT_BYTES + 1, "360": CAP_360}.get(_tier_of(argv), 1000)

    service = _service(tmp_path, runner=FakeRunner(size_for))
    source = _source(tmp_path)
    result = service.build_camera_proxies(source)

    by_tier: dict[str | None, list[Any]] = {}
    for outcome in result.outcomes:
        by_tier.setdefault(outcome.tier, []).append(outcome)
    assert {o.reason for o in by_tier["proxy_540p"]} == {"segment_over_cap"}
    assert {o.status for o in by_tier["proxy_540p"]} == {"failed"}
    assert {o.status for o in by_tier["proxy_360p"]} == {"built"}  # exactly at the cap is allowed
    assert not list((_entry(service) / "proxies" / "540p").iterdir())
    assert _no_temp_files(service)
    manifest = service.build_camera_manifest(source, "share")
    assert set(manifest.tiers) == {"proxy_360p"}


def test_segment_exactly_at_relay_cap_is_published(tmp_path: Path) -> None:
    service = _service(tmp_path, runner=FakeRunner(lambda _argv: RELAY_MAX_SEGMENT_BYTES))
    result = service.build_camera_proxies(_source(tmp_path, duration=5.0), tiers=("proxy_540p",))
    assert [o.status for o in result.outcomes] == ["built", "built"]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (subprocess.CalledProcessError(1, "x"), "ffmpeg_exit_1"),
        (subprocess.TimeoutExpired("x", 1.0), "ffmpeg_timeout"),
        (OSError("host path /secret/leak"), "ffmpeg_unavailable"),
    ],
)
def test_runner_failure_reports_failed_and_leaves_nothing(
    tmp_path: Path, error: Exception, reason: str
) -> None:
    service = _service(tmp_path, runner=RaisingRunner(error))
    result = service.build_camera_proxies(_source(tmp_path, duration=5.0))
    assert (result.built, result.failed) == (0, 3)
    assert {o.reason for o in result.outcomes} == {reason}
    assert all("secret" not in (o.reason or "") for o in result.outcomes)
    assert _no_temp_files(service)
    assert not list((_entry(service) / "proxies" / "540p").iterdir())
    assert not list((_entry(service) / "sprites").iterdir())


@pytest.mark.parametrize("size", [None, 0])
def test_missing_or_empty_output_is_a_failure(tmp_path: Path, size: int | None) -> None:
    def runner(argv: Sequence[str]) -> None:
        if size is not None:
            Path(argv[-1]).write_bytes(b"")

    service = _service(tmp_path, runner=runner)
    result = service.build_camera_proxies(_source(tmp_path, duration=5.0))
    assert {o.reason for o in result.outcomes} == {"empty_output"}
    assert _no_temp_files(service)


def test_publish_failure_is_a_failed_job_and_cleans_the_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(temp: Path, dest: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(video_proxies, "publish_completed_file", broken)
    service = _service(tmp_path)
    result = service.build_camera_proxies(_source(tmp_path, duration=5.0))
    assert {o.reason for o in result.outcomes} == {"publish_failed"}
    assert _no_temp_files(service)


def test_no_encoder_tier_fails_proxies_but_sprites_still_build(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner, probe=NO_ENCODER)
    result = service.build_camera_proxies(_source(tmp_path))
    assert (result.built, result.failed) == (1, 6)
    assert result.outcomes[0].status == "built"
    assert {o.reason for o in result.outcomes[1:]} == {"video_encoder_unavailable"}
    assert len(runner.calls) == 1


def test_unavailable_ffmpeg_fails_jobs_and_raises_for_stills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(_ffmpeg: str | None = None) -> None:
        raise FFmpegPairResolutionError("no ffmpeg on this host")

    monkeypatch.setattr(video_proxies, "FFmpegEngine", missing)
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner, ffmpeg_bin=None, probe=None)
    result = service.build_camera_proxies(_source(tmp_path, duration=5.0))
    assert {o.reason for o in result.outcomes} == {"ffmpeg_unavailable"}
    assert not runner.calls
    with pytest.raises(CodedValueError) as info:
        service.extract_full_res_still(_source(tmp_path, duration=5.0), 1.0)
    assert info.value.code == "ffmpeg_unavailable"


def test_invalid_binary_is_a_failed_job_not_a_crash(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner, ffmpeg_bin="-bad")
    result = service.build_camera_proxies(_source(tmp_path, duration=5.0))
    assert {o.reason for o in result.outcomes} == {"invalid_arguments"}
    assert not runner.calls


def test_default_runner_uses_process_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake_run(argv: Sequence[str], **kwargs: Any) -> None:
        seen.append(kwargs)
        Path(argv[-1]).write_bytes(b"x" * 10)

    monkeypatch.setattr(process, "run", fake_run)
    service = _service(tmp_path, runner=None)
    result = service.build_camera_proxies(_source(tmp_path, duration=5.0))
    assert result.built == 3
    assert all(k["check"] and k["capture_output"] and k["timeout"] for k in seen)


def test_default_runner_stops_ffmpeg_on_cancel_and_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    started = time.monotonic()
    with (
        render_cancel_scope(lambda: time.monotonic() - started > 0.2),
        pytest.raises(CancelledProgress),
    ):
        _video_proxies_build._default_runner(sleeper)
    monkeypatch.setattr(_video_proxies_build, "_RUN_TIMEOUT_SEC", 0.2)
    with render_cancel_scope(lambda: False), pytest.raises(process.TimeoutExpired):
        _video_proxies_build._default_runner(sleeper)
    assert time.monotonic() - started < 30


# --- cancel / max_jobs / concurrency -----------------------------------------------------------


def test_should_cancel_stops_between_jobs(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    result = service.build_camera_proxies(
        _source(tmp_path), should_cancel=lambda: len(runner.calls) >= 2
    )
    assert result.cancelled
    assert (result.built, len(runner.calls)) == (2, 2)


def test_max_jobs_counts_only_executed_jobs(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = _source(tmp_path)
    first = service.build_camera_proxies(source, max_jobs=2, should_cancel=lambda: False)
    assert (first.built, first.cancelled, len(first.outcomes)) == (2, False, 2)
    idle = service.build_camera_proxies(source, max_jobs=0)
    assert (idle.built, idle.cached, len(runner.calls)) == (0, 2, 2)

    second = service.build_camera_proxies(source, max_jobs=2)
    assert (second.cached, second.built) == (2, 2)
    assert len(runner.calls) == 4


@pytest.mark.parametrize("bad", [-1, True, 1.5, "2", float("nan")])
def test_max_jobs_rejects_hostile_values(tmp_path: Path, bad: Any) -> None:
    service = _service(tmp_path)
    with pytest.raises(CodedValueError) as err:
        service.build_camera_proxies(_source(tmp_path), max_jobs=bad)
    assert err.value.code == "invalid_arguments"


@pytest.mark.parametrize("bad", [None, 5, "", "   ", b"proj", object()])
def test_workspace_must_be_a_path(bad: Any) -> None:
    with pytest.raises(CodedValueError) as err:
        VideoProxyService(bad)
    assert err.value.code == "invalid_arguments"


def test_workspace_string_is_accepted(tmp_path: Path) -> None:
    (tmp_path / "proj").mkdir()
    service = VideoProxyService(str(tmp_path / "proj"), local_cache_base=tmp_path / "cache")
    assert service.cache_location().workspace_root == (tmp_path / "proj").resolve()


@pytest.mark.parametrize("bad", ["50x50", object(), (1, 2, 3, 4)])
def test_still_crop_must_be_a_pixel_crop(tmp_path: Path, bad: Any) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    with pytest.raises(CodedValueError) as err:
        service.extract_full_res_still(_source(tmp_path), 1.0, crop=bad)
    assert err.value.code == "invalid_arguments"
    assert runner.calls == []


def test_planted_link_at_the_temp_path_is_never_rendered_through(tmp_path: Path) -> None:
    victim = tmp_path / "victim.bin"
    victim.write_bytes(b"precious")
    service = _service(tmp_path)
    source = _source(tmp_path, duration=5.0)
    service.build_camera_proxies(source, max_jobs=0)
    sprites = _entry(service) / "sprites"
    planted = sprites / f"part-sheet_0000-{os.getpid()}.jpg"
    planted.symlink_to(victim)
    result = service.build_camera_proxies(source, max_jobs=1)
    assert result.built == 1
    assert victim.read_bytes() == b"precious"
    assert not planted.exists() and not planted.is_symlink()


def test_concurrent_builds_do_not_duplicate_work(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = _source(tmp_path)
    barrier = threading.Barrier(2)
    results: list[Any] = []

    def work() -> None:
        barrier.wait()
        results.append(service.build_camera_proxies(source))

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(runner.calls) == 7
    assert sum(r.built for r in results) == 7
    assert sum(r.cached for r in results) == 7
    assert _no_temp_files(service)


# --- scan hygiene ------------------------------------------------------------------------------


def _plant_hostile_files(entry: Path, outside: Path) -> None:
    seg = entry / "proxies" / "540p"
    (seg / "seg_00000.mp4").write_bytes(b"g" * 500)
    (seg / "seg_00001.mp4").symlink_to(outside)
    (seg / "seg_00002.mp4").write_bytes(b"")
    (seg / "part-seg_00003-1.mp4").write_bytes(b"t" * 800)
    (seg / "seg_0003.mp4").write_bytes(b"n" * 800)
    (seg / "seg_00004.mp4").mkdir()
    (seg / "seg_00005.mp4").write_bytes(b"o" * (RELAY_MAX_SEGMENT_BYTES + 1))
    (seg / "seg_00011.mp4").write_bytes(b"b" * 100)
    sprites = entry / "sprites"
    (sprites / "sheet_0000.jpg").write_bytes(b"s" * 300)
    (sprites / "sheet_0005.jpg").write_bytes(b"s" * 300)


def test_scan_and_manifest_ignore_symlinks_empty_temp_oversize_and_out_of_range(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"z" * 700)
    service = _service(tmp_path)
    source = _source(tmp_path, duration=100.0)
    service.build_camera_proxies(source, max_jobs=0)
    _plant_hostile_files(_entry(service), outside)

    manifest = service.build_camera_manifest(source, "host")
    assert [s.index for s in manifest.tiers["proxy_540p"]] == [0]
    assert [s.sheet_index for s in manifest.sprites] == [0]
    assert "proxy_360p" not in manifest.tiers


def test_build_replans_around_unsafe_leaf_files(tmp_path: Path) -> None:
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"z" * 700)
    service = _service(tmp_path)
    source = _source(tmp_path, duration=100.0)
    service.build_camera_proxies(source, max_jobs=0)
    _plant_hostile_files(_entry(service), outside)

    result = service.build_camera_proxies(source, tiers=("proxy_540p",))
    by_key = {o.asset_key: o for o in result.outcomes}
    assert by_key["proxies/540p/seg_00000.mp4"].status == "cached"
    assert by_key["sprites/sheet_0000.jpg"].status == "cached"
    assert by_key["proxies/540p/seg_00001.mp4"].reason == "unsafe_video_cache_path"
    assert by_key["proxies/540p/seg_00004.mp4"].reason == "publish_failed"
    for rebuilt in ("seg_00002", "seg_00005"):  # empty and over-cap files are rebuilt
        assert by_key[f"proxies/540p/{rebuilt}.mp4"].status == "built"
    assert outside.read_bytes() == b"z" * 700
    assert (_entry(service) / "proxies" / "540p" / "seg_00005.mp4").stat().st_size == 1000
    assert not list((_entry(service) / "proxies" / "540p").glob("part-seg_0000[0-2]*"))


# --- stills ------------------------------------------------------------------------------------


def test_full_res_still_is_extracted_once_then_cached(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = _source(tmp_path)
    first = service.extract_full_res_still(source, 12.0)
    assert (first.cached, first.pts_ms, first.byte_size) == (False, 12000, 1000)
    assert first.asset_key == "stills/still_0000012000.jpg"
    assert first.path == _entry(service) / "stills" / "still_0000012000.jpg"
    assert first.within_budget
    assert len(runner.calls) == 1

    again = service.extract_full_res_still(source, 12.0)
    assert (again.cached, again.path, again.byte_size) == (True, first.path, 1000)
    assert len(runner.calls) == 1
    assert _no_temp_files(service)

    manifest = service.build_camera_manifest(source, "share")
    assert [(s.pts_ms, s.asset_key) for s in manifest.stills] == [(12000, first.asset_key)]


def test_cropped_still_gets_its_own_unlisted_file(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = _source(tmp_path)
    plain = service.extract_full_res_still(source, 12.0)
    cropped = service.extract_full_res_still(source, 12.0, crop=PixelCrop(0, 0, 640, 360))
    assert cropped.path != plain.path
    assert cropped.asset_key == "stills/still_0000012000_crop_0x0_640x360.jpg"
    assert not cropped.cached
    assert "crop=640:360:0:0" in " ".join(runner.calls[-1])
    assert service.extract_full_res_still(source, 12.0, crop=PixelCrop(0, 0, 640, 360)).cached
    assert len(service.build_camera_manifest(source, "host").stills) == 1


def test_a_paused_still_is_only_for_the_host_monitor_and_makes_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_proxies, "_MAX_PAUSED_STILLS", 2)
    service = _service(tmp_path)
    source = _source(tmp_path)
    kept = service.extract_full_res_still(source, 12.0)
    made = []
    for age, at_sec in enumerate((12.0, 3.0, 7.0)):
        still = service.extract_full_res_still(source, at_sec, keep=False)
        os.utime(still.path, ns=(age, age))
        made.append(still)
    assert made[0].asset_key == "stills/paused_0000012000000.jpg"
    assert [still.path.exists() for still in (kept, *made)] == [True, False, True, True]
    assert service.extract_full_res_still(source, 7.0, keep=False).cached
    for audience in ("host", "share"):
        manifest = service.build_camera_manifest(source, audience)
        assert [still.asset_key for still in manifest.stills] == [kept.asset_key]
    assert service.resolve_cached_video_asset(FP, made[2].asset_key).path == made[2].path
    with pytest.raises(CodedValueError) as refused:
        service.resolve_guest_review_picture_asset(FP, made[2].asset_key.replace("p", "P", 1))
    assert refused.value.code == "forbidden"


def test_a_still_does_not_wait_for_a_preview_file(tmp_path: Path) -> None:
    fake = FakeRunner()
    building, let_go = threading.Event(), threading.Event()

    def runner(argv: Sequence[str]) -> None:
        if not any("paused_" in str(arg) for arg in argv):
            building.set()
            assert let_go.wait(20)
        fake(argv)

    service = _service(tmp_path, runner=runner)
    source = _source(tmp_path)
    build = threading.Thread(
        target=service.build_camera_proxies, args=(source,), kwargs={"max_jobs": 1}
    )
    build.start()
    try:
        assert building.wait(20)
        assert service.extract_full_res_still(source, 3.0, keep=False).path.exists()
        assert build.is_alive()
    finally:
        let_go.set()
        build.join(20)


def test_an_hdr_file_gets_ordinary_colors_in_every_preview(tmp_path: Path) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    source = dataclasses.replace(_source(tmp_path), colors=SourceColors(Path("/colors/hlg.cube")))
    service.build_camera_proxies(source)
    service.extract_full_res_still(source, 3.0, keep=False)
    filters = [call[call.index("-vf") + 1] for call in runner.calls]
    assert len(filters) > 2
    assert [vf for vf in filters if "lut3d=file=/colors/hlg.cube" not in vf] == []


def test_still_failure_is_coded_and_leaves_no_file(tmp_path: Path) -> None:
    service = _service(tmp_path, runner=RaisingRunner(subprocess.CalledProcessError(1, "x")))
    with pytest.raises(CodedValueError) as info:
        service.extract_full_res_still(_source(tmp_path), 3.0)
    assert info.value.code == "video_still_failed"
    assert "ffmpeg_exit_1" in str(info.value)
    assert not list((_entry(service) / "stills").iterdir())


def test_still_beyond_duration_is_refused(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with pytest.raises(CodedValueError):
        service.extract_full_res_still(_source(tmp_path, duration=5.0), 9.0)


def test_slow_still_reports_outside_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter([0.0, 1.0])
    monkeypatch.setattr(video_proxies, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    service = _service(tmp_path)
    result = service.extract_full_res_still(_source(tmp_path), 2.0)
    assert not result.within_budget
    assert not result.cached


# --- cloud sync / eviction / storage -----------------------------------------------------------


def test_cloud_synced_workspace_redirects_cache_out_of_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "Dropbox" / "proj"
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner, workspace=workspace)
    source = _source(tmp_path, duration=5.0)
    result = service.build_camera_proxies(source)
    service.extract_full_res_still(source, 1.0)

    assert result.redirected_for_cloud_sync
    assert result.cache_root.is_relative_to((tmp_path / "cache").resolve())
    assert (result.cache_root / FP / "sprites" / "sheet_0000.jpg").is_file()
    assert list(workspace.rglob("*")) == []
    status = service.inspect_video_cache_storage()
    assert (status.redirected_for_cloud_sync, status.cloud_sync_provider) == (True, "Dropbox")
    assert service.evict_video_cache(target_bytes=0).evicted_quick_fps == (FP,)
    assert list(workspace.rglob("*")) == []


def _protected_files(workspace: Path) -> dict[Path, bytes]:
    layout = ["raw/a.wav", "export/b.mp3", "exports/c.mp3", "staging/d.tmp"]
    layout += ["artifacts/review/e.json", "artifacts/session/f.json"]
    files = {workspace / rel: rel.encode() for rel in layout}
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


def test_lru_eviction_frees_space_and_never_touches_protected_workspace_files(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path, disk_usage=_usage())
    workspace = tmp_path / "proj"
    protected = _protected_files(workspace)
    for fp in (FP, FP_B):
        service.build_camera_proxies(_source(tmp_path, fp=fp))
    root = service.cache_location().cache_root
    touch_entry(root, FP, now_ms=1, workspace_root=workspace)
    touch_entry(root, FP_B, now_ms=2, workspace_root=workspace)
    before = service.inspect_video_cache_storage().total_used_bytes

    result = service.evict_video_cache(target_bytes=before - 1)
    assert result.evicted_quick_fps == (FP,)
    assert result.bytes_before == before
    assert result.bytes_freed > 0
    assert result.bytes_after == before - result.bytes_freed
    assert not (root / FP).exists()
    assert (root / FP_B).is_dir()

    pinned = service.evict_video_cache(target_bytes=0, active_quick_fps=(FP_B,))
    assert (pinned.evicted_quick_fps, pinned.skipped_active_quick_fps) == ((), (FP_B,))
    assert (root / FP_B).is_dir()

    last = service.evict_video_cache(target_bytes=0)
    assert last.evicted_quick_fps == (FP_B,)
    assert last.bytes_after == 0
    for path, data in protected.items():
        assert path.read_bytes() == data


def test_default_eviction_budget_applies_without_target(tmp_path: Path) -> None:
    service = _service(tmp_path, disk_usage=_usage(total=1000, free=900))
    service.build_camera_proxies(_source(tmp_path, duration=5.0))
    result = service.evict_video_cache()
    assert result.budget_bytes == 100
    assert result.evicted_quick_fps == (FP,)


def test_storage_status_numbers_add_up(tmp_path: Path) -> None:
    service = _service(tmp_path, disk_usage=_usage())
    source = _source(tmp_path)
    service.build_camera_proxies(source, include_1080p_local=True)
    service.extract_full_res_still(source, 4.0)

    status = service.inspect_video_cache_storage()
    assert (status.proxies_540p_bytes, status.proxies_360p_bytes) == (3000, 3000)
    assert (status.proxies_1080p_bytes, status.sprites_bytes, status.stills_bytes) == (
        3000,
        1000,
        1000,
    )
    assert status.other_bytes > 0  # manifest.json
    parts = (
        status.proxies_540p_bytes
        + status.proxies_360p_bytes
        + status.proxies_1080p_bytes
        + status.sprites_bytes
        + status.stills_bytes
        + status.other_bytes
    )
    assert status.total_used_bytes == parts
    on_disk = sum(p.stat().st_size for p in _entry(service).rglob("*") if p.is_file())
    assert status.total_used_bytes == on_disk
    assert status.entry_count == 1
    assert (status.volume_total_bytes, status.volume_free_bytes) == (100 * GIB, 50 * GIB)
    assert status.budget_bytes == 10 * GIB
    assert not status.over_budget
    assert (status.reclaimable_bytes, status.pinned_bytes) == (status.total_used_bytes, 0)

    pinned = service.inspect_video_cache_storage(active_quick_fps=(FP,))
    assert (pinned.reclaimable_bytes, pinned.pinned_bytes) == (0, status.total_used_bytes)

    tight = _service(tmp_path, disk_usage=_usage(total=1000, free=10))
    assert tight.inspect_video_cache_storage().over_budget


def test_make_room_evicts_old_entries_and_reports_a_full_cache(tmp_path: Path) -> None:
    service = _service(tmp_path, disk_usage=_usage(total=100_000))  # 10,000 byte budget
    for fp in (FP, FP_B):
        service.build_camera_proxies(_source(tmp_path, fp=fp))  # 7 x 1,000 bytes, plus a manifest
    assert service.make_room((FP_B,)) is None
    assert not _entry(service, FP).exists()
    assert _entry(service, FP_B).is_dir()
    service.build_camera_proxies(_source(tmp_path, duration=65.0, fp=FP_B))
    assert service.make_room((FP_B,)) == "video_cache_full"
    assert _entry(service, FP_B).is_dir()


@pytest.mark.parametrize(
    ("total", "free", "code"),
    [
        (10**12, 5 * 1024**3, None),
        (10**12, 5 * 1024**3 - 1, "video_disk_low"),
        (10**9, 5 * 10**7, None),
        (10**9, 5 * 10**7 - 1, "video_disk_low"),
    ],
)
def test_make_room_leaves_free_space_on_the_disk(
    tmp_path: Path, total: int, free: int, code: str | None
) -> None:
    service = _service(tmp_path, disk_usage=_usage(total=total, free=free))
    assert service.make_room((FP,)) == code


def test_make_room_gives_up_old_entries_before_it_calls_the_disk_full(tmp_path: Path) -> None:
    service = _service(tmp_path)
    for fp in (FP, FP_B):
        service.build_camera_proxies(_source(tmp_path, fp=fp))

    def usage(_path: Path) -> DiskUsage:
        used = sum(f.stat().st_size for f in service.cache_location().cache_root.rglob("*.mp4"))
        return DiskUsage(total=10**12, used=0, free=5 * 1024**3 + 6_000 - used)

    service._disk_usage = usage
    assert service.make_room((FP, FP_B)) == "video_disk_low"
    assert service.make_room((FP_B,)) is None
    assert not _entry(service, FP).exists()


def test_preview_counts_and_skipped_assets(tmp_path: Path) -> None:
    service = _service(tmp_path)
    source = _source(tmp_path)
    assert service.preview_counts(source) == (0, 7)
    assert service.preview_counts(source, include_1080p_local=True) == (0, 10)
    service.build_camera_proxies(source, skip_keys={"sprites/sheet_0000.jpg"})
    assert service.preview_counts(source) == (6, 7)


def test_manifest_hashes_each_published_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    source = _source(tmp_path)
    service.build_camera_proxies(source)
    first = service.build_camera_manifest(source, "host")
    with monkeypatch.context() as patch:
        patch.setattr(video_proxies, "sha256_file", lambda _path: pytest.fail("hashed again"))
        assert service.build_camera_manifest(source, "host") == first
    (_entry(service) / "proxies" / "540p" / "seg_00000.mp4").write_bytes(b"changed")
    changed = service.build_camera_manifest(source, "host").tiers["proxy_540p"][0]
    assert changed.sha256 == hashlib.sha256(b"changed").hexdigest()


# --- one real ffmpeg run -----------------------------------------------------------------------


def _noise_clip(binary: str, clip: Path) -> None:
    graph = "testsrc2=size=1280x720:rate=15:duration=10,noise=alls=100:allf=t+u"
    argv = [binary, "-hide_banner", "-nostdin", "-y", "-f", "lavfi", "-i", graph]
    argv += ["-c:v", "mjpeg", "-q:v", "14", str(clip)]
    process.run(argv, check=True, capture_output=True)


def _real_ffmpeg() -> list[str]:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError as exc:
        pytest.skip(f"no ffmpeg binary resolvable on this host: {exc}")
    return [engine.ffmpeg, "-hide_banner", "-nostdin", "-y"]


def _pixel(ffmpeg: list[str], picture: Path, pix_fmt: str) -> bytes:
    """The middle pixel of a 64x64 *picture*."""
    raw = picture.with_suffix(".raw")
    argv = [*ffmpeg, "-i", str(picture), "-pix_fmt", pix_fmt, "-f", "rawvideo", str(raw)]
    process.run(argv, check=True, capture_output=True)
    data = raw.read_bytes()
    size = len(data) // (64 * 64)
    at = (64 * 32 + 32) * size
    return data[at : at + size]


@pytest.mark.parametrize(
    ("rate", "kept"),
    [
        ("24", None),
        ("30000/1001", None),
        ("60", None),
        # A phone that drops frames.
        ("30", [0, 1, 4, 5, 6, 9, 15, 16, 17, 20, 29, 30, 31, 33, 40, 44, 45, 52, 58]),
    ],
)
def test_real_ffmpeg_still_is_the_frame_on_screen(
    tmp_path: Path, rate: str, kept: list[int] | None
) -> None:
    ffmpeg = _real_ffmpeg()
    fps = float(Fraction(rate))
    # Every frame is a flat gray, 13 levels up from the one before, over and over.
    clip = tmp_path / "gray.mov"
    graph = f"color=black:size=64x64:rate={rate}:duration=2,geq=lum='mod(N,16)*13+20':cb=128:cr=128"
    if kept is None:
        kept = list(range(round(fps * 2)))
    else:  # only then: FFmpeg 9 refuses an expression as long as every frame of the clip
        graph += f",select='{'+'.join(f'eq(n,{n})' for n in kept)}'"
    argv = [*ffmpeg, "-f", "lavfi", "-i", graph, "-fps_mode", "vfr"]
    process.run([*argv, "-c:v", "ffv1", str(clip)], check=True, capture_output=True)
    source = CameraVideoSource(compute_quick_fp(clip).digest, clip, 2.0, 64, 64, len(kept) / 2.0)
    service = _service(tmp_path, ffmpeg_bin=None, probe=None, runner=None)
    for at_sec in (0.0, 0.04, 0.32, 0.5, 0.95, 0.99, 1.02, 1.3, 1.5, 1.9, 2.0):
        still = service.extract_full_res_still(source, at_sec, keep=False)
        # A JPEG stores full-range levels, the clip video-range ones.
        level = _pixel(ffmpeg, still.path, "gray")[0] * 219 / 255 + 16
        frame = max(n for n in kept if n / fps <= at_sec + 1e-6)
        assert round((level - 20) / 13) == frame % 16, (at_sec, level)


def test_real_ffmpeg_still_holds_a_frame_that_started_long_ago(tmp_path: Path) -> None:
    ffmpeg = _real_ffmpeg()
    # A screen recording: nothing new from 1 s to 7 s, and one keyframe at the start.
    clip = tmp_path / "screen.mov"
    graph = (
        "color=black:size=64x64:rate=10:duration=9,geq=lum='N*2+20':cb=128:cr=128,"
        "select='not(between(n,11,69))'"
    )
    argv = [*ffmpeg, "-f", "lavfi", "-i", graph, "-fps_mode", "vfr", "-g", "300"]
    process.run([*argv, "-c:v", "mpeg4", "-q:v", "1", str(clip)], check=True, capture_output=True)
    source = CameraVideoSource(compute_quick_fp(clip).digest, clip, 9.0, 64, 64, 3.5)
    service = _service(tmp_path, ffmpeg_bin=None, probe=None, runner=None)
    for at_sec, frame in ((0.95, 9), (1.5, 10), (4.0, 10), (6.95, 10), (7.05, 70), (9.0, 89)):
        still = service.extract_full_res_still(source, at_sec, keep=False)
        level = _pixel(ffmpeg, still.path, "gray")[0] * 219 / 255 + 16
        assert level == pytest.approx(frame * 2 + 20, abs=1), at_sec


def test_real_ffmpeg_still_keeps_the_shape_and_colour_of_the_video(tmp_path: Path) -> None:
    ffmpeg = _real_ffmpeg()
    graph = (
        "color=c=0xC63926:size=128x64:rate=30:duration=1,format=gbrp,"
        "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
        "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"
    )
    argv = [*ffmpeg, "-f", "lavfi", "-i", graph]
    flat = tmp_path / "flat.mov"
    process.run([*argv, "-c:v", "ffv1", str(flat)], check=True, capture_output=True)
    # A phone held upright stores the picture on its side.
    upright = tmp_path / "upright.mov"
    argv = [*ffmpeg, "-display_rotation", "90", "-i", str(flat), "-c", "copy", str(upright)]
    process.run(argv, check=True, capture_output=True)
    service = _service(tmp_path, ffmpeg_bin=None, probe=None, runner=None)
    for clip, size in ((flat, (128, 64)), (upright, (64, 128))):
        source = CameraVideoSource(compute_quick_fp(clip).digest, clip, 1.0, 128, 64, 30.0)
        still = service.extract_full_res_still(source, 0.5, keep=False)
        raw = tmp_path / "still.rgb"
        argv = [*ffmpeg, "-i", str(still.path), "-pix_fmt", "rgb24", "-f", "rawvideo", str(raw)]
        done = process.run(argv, check=True, capture_output=True, text=True)
        assert f"{size[0]}x{size[1]}" in done.stderr
        assert "SAR" not in done.stderr or "SAR 1:1" in done.stderr
        # The wrong colour matrix would be 12 or more off; rounding differs between builds.
        assert list(raw.read_bytes()[:3]) == pytest.approx([0xC6, 0x39, 0x26], abs=6)


def test_real_ffmpeg_holds_relay_caps_on_worst_case_noise(tmp_path: Path) -> None:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError as exc:
        pytest.skip(f"no ffmpeg binary resolvable on this host: {exc}")
    probe = probe_video_encoder_tier(engine)
    if probe.tier == "none":
        pytest.skip(f"no H.264 encoder tier available ({probe.hw_status})")

    clip = tmp_path / "noise.avi"
    _noise_clip(engine.ffmpeg, clip)
    assert clip.stat().st_size < 64 * 1024 * 1024
    source = CameraVideoSource(compute_quick_fp(clip).digest, clip, 10.0, 1280, 720, 15.0)
    service = _service(tmp_path, ffmpeg_bin=None, probe=None, runner=None)

    result = service.build_camera_proxies(source, include_1080p_local=True)
    sizes = {o.asset_key: (o.status, o.byte_size, o.reason) for o in result.outcomes}
    print(f"\nREAL-FFMPEG tier={probe.tier} clip={clip.stat().st_size} sizes={sizes}")
    assert result.failed == 0, sizes
    entry = _entry(service)
    for seg in sorted((entry / "proxies" / "540p").glob("seg_*.mp4")):
        assert 0 < seg.stat().st_size <= RELAY_MAX_SEGMENT_BYTES
        assert seg.read_bytes()[4:8] == b"ftyp"
    for seg in sorted((entry / "proxies" / "360p").glob("seg_*.mp4")):
        assert 0 < seg.stat().st_size <= CAP_360
    sheet = entry / "sprites" / "sheet_0000.jpg"
    assert sheet.stat().st_size > 0
    assert sheet.read_bytes()[:2] == b"\xff\xd8"

    still = service.extract_full_res_still(source, 4.0)
    assert still.path.read_bytes()[:2] == b"\xff\xd8"
    assert service.extract_full_res_still(source, 4.0).cached

    share = service.build_camera_manifest(source, "share")
    assert "1080" not in json.dumps(share.to_dict())
    host = service.build_camera_manifest(source, "host")
    assert len(host.tiers["proxy_1080p_local"]) == 1
    assert len(host.stills) == 1
    assert service.build_camera_proxies(source, include_1080p_local=True).built == 0
    assert _no_temp_files(service)


@pytest.mark.parametrize(
    ("codec", "gap", "fast"),
    [
        ("hevc", 0.5, True),
        ("hevc", 2.002, True),
        ("hevc", 8.3, False),
        ("hevc", None, False),
        ("h264", 0.5, False),
    ],
)
def test_filmstrips_decode_only_keyframes_when_they_are_close_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codec: str, gap: float | None, fast: bool
) -> None:
    runner = FakeRunner()
    service = _service(tmp_path, runner=runner)
    asked: list[tuple[float, float]] = []

    class StubEngine:
        def video_keyframe_gap_sec(self, path: Path, *, start_sec: float, end_sec: float) -> float:
            assert path == tmp_path / "cam.mov"
            asked.append((start_sec, end_sec))
            if gap is None:
                raise CodedValueError("no keyframe", code="probe_failed")
            return gap

    monkeypatch.setattr(service, "_resolve_engine", StubEngine)
    service.build_camera_proxies(
        dataclasses.replace(_source(tmp_path, duration=250.0), codec=codec)
    )

    assert asked == ([(0.0, 200.0), (199.0, 250.0)] if codec == "hevc" else [])
    sheets = [argv for argv in runner.calls if Path(argv[-1]).suffix == ".jpg"]
    assert ["-skip_frame" in argv for argv in sheets] == [fast, fast]
    assert not any(
        "-skip_frame" in argv for argv in runner.calls if Path(argv[-1]).suffix == ".mp4"
    )


def _brightness_clip(binary: str, clip: Path, seconds: float, keyframe_sec: int = 2) -> None:
    """One brightness level per half second, so a picture tells its time (up to 105 s)."""
    frames = clip.with_suffix(".gray")
    levels = (40 + frame // 5 for frame in range(round(seconds * 10)))
    frames.write_bytes(b"".join(bytes([min(level, 250)]) * (160 * 90) for level in levels))
    argv = [binary, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "160x90"]
    argv += ["-r", "10", "-i", str(frames), "-pix_fmt", "yuv420p", "-c:v", "mpeg4", "-q:v", "2"]
    argv += ["-g", str(10 * keyframe_sec), "-sc_threshold", "1000000000", str(clip)]
    process.run(argv, check=True, capture_output=True)


def _tile_times(binary: str, clip: Path, sheet: SpriteSheetPlan, *, fast: bool) -> list[float]:
    out = clip.with_suffix(".jpg")
    argv = build_sprite_sheet_args(
        clip, out, sheet, quality=2, keyframes_only=fast, ffmpeg_bin=binary
    )
    process.run(argv, check=True, capture_output=True)
    decode = [binary, "-v", "error", "-i", str(out), "-vf", "scale=out_range=tv,format=gray"]
    raw = process.run([*decode, "-f", "rawvideo", "-"], check=True, capture_output=True).stdout
    centre = (raw[(t.src_y + 45) * sheet.width + t.src_x + 80] for t in sheet.tiles)
    return [(level - 40) / 2 for level in centre]


# 60 s ends on a full sheet; the other two end on a sheet with one short tile and one keyframe.
@pytest.mark.parametrize("seconds", [60.0, 41.9, 40.5])
def test_real_ffmpeg_filmstrip_tiles_show_their_own_time(tmp_path: Path, seconds: float) -> None:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError as exc:
        pytest.skip(f"no ffmpeg binary resolvable on this host: {exc}")
    clip = tmp_path / "ramp.avi"
    _brightness_clip(engine.ffmpeg, clip, seconds)
    gap = engine.video_keyframe_gap_sec(clip, start_sec=19.0, end_sec=40.0)
    assert gap == pytest.approx(2.0, abs=0.01)

    for sheet in plan_sprite_sheets(FP, seconds, cols=5, rows=2).sheets:
        wanted = [tile.source_sec for tile in sheet.tiles]
        fast = _tile_times(engine.ffmpeg, clip, sheet, fast=True)
        assert fast == pytest.approx(wanted, abs=0.5)
        full = _tile_times(engine.ffmpeg, clip, sheet, fast=False)
        assert full == pytest.approx([sec + 0.5 for sec in wanted], abs=1.0)


def test_real_scan_sees_a_long_keyframe_gap_in_a_short_last_sheet(tmp_path: Path) -> None:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError as exc:
        pytest.skip(f"no ffmpeg binary resolvable on this host: {exc}")
    clip = tmp_path / "ramp.avi"
    _brightness_clip(engine.ffmpeg, clip, 201.9, keyframe_sec=8)
    source = CameraVideoSource(compute_quick_fp(clip).digest, clip, 201.9, 160, 90, 10.0, "hevc")
    last = plan_proxy_build_queue(FP, 201.9)[1]
    assert (last.kind, last.start_sec) == ("sprite_sheet", 200.0)
    gap = _service(tmp_path, ffmpeg_bin=None)._keyframe_gap(source, last)
    assert gap == pytest.approx(8.0, abs=0.01)


# --- Judge hardening (#6164) & project camera resolution ---------------------------------------


def test_source_accepts_min_fps_boundary(tmp_path: Path) -> None:
    source = CameraVideoSource(FP, tmp_path / "slow.mov", 10.0, 640, 360, fps=MIN_SOURCE_FPS)
    assert source.fps == MIN_SOURCE_FPS


@pytest.mark.parametrize("bad_active", [FP, b"abcd1234efgh", bytearray(b"abcd1234efgh"), 123, None])
def test_evict_and_storage_reject_non_iterable_or_bare_str_active_fps(
    tmp_path: Path, bad_active: Any
) -> None:
    service = _service(tmp_path)
    with pytest.raises(CodedValueError) as err1:
        service.evict_video_cache(active_quick_fps=bad_active)
    assert err1.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as err2:
        service.inspect_video_cache_storage(active_quick_fps=bad_active)
    assert err2.value.code == "invalid_arguments"


@pytest.mark.parametrize("bad_item", ["../escape", "short", 42])
def test_evict_and_storage_validate_each_active_quick_fp(tmp_path: Path, bad_item: Any) -> None:
    service = _service(tmp_path)
    with pytest.raises(CodedValueError) as err1:
        service.evict_video_cache(active_quick_fps=[bad_item])
    assert err1.value.code == "invalid_video_cache_key"
    with pytest.raises(CodedValueError) as err2:
        service.inspect_video_cache_storage(active_quick_fps=[bad_item])
    assert err2.value.code == "invalid_video_cache_key"


@pytest.mark.parametrize("bad_target", [True, False, -1, 1.5, "100"])
def test_evict_rejects_hostile_target_bytes(tmp_path: Path, bad_target: Any) -> None:
    service = _service(tmp_path)
    with pytest.raises(CodedValueError) as err:
        service.evict_video_cache(target_bytes=bad_target)
    assert err.value.code == "invalid_arguments"


def test_service_methods_reject_non_camera_video_source(tmp_path: Path) -> None:
    service = _service(tmp_path)
    bad: Any = SimpleNamespace(quick_fp=FP)
    for fn in (
        lambda: service.build_camera_proxies(bad),
        lambda: service.extract_full_res_still(bad, 1.0),
        lambda: service.build_camera_manifest(bad, "host"),
    ):
        with pytest.raises(CodedValueError) as err:
            fn()
        assert err.value.code == "invalid_arguments"


def _video_project(tmp_path: Path) -> EpisodeProject:
    project = EpisodeProject.create("Video Ep", str(tmp_path))
    project.timeline.tracks = [Track(id="t1", label="Host")]
    project.sources = [
        SourceRecording(
            id="s_cam1",
            path="raw/cam1.mov",
            duration_sec=25.0,
            video=VideoStreamInfo(
                codec="HEVC",
                width=1920,
                height=1080,
                fps_num=30000,
                fps_den=1001,
                duration_sec=25.0,
            ),
            storage=MediaStorage(mode="reference", quick_fp=FP),
        ),
        SourceRecording(
            id="s_cam2",
            path=str(tmp_path / "abs_cam2.mov"),
            duration_sec=None,
            video=VideoStreamInfo(
                codec="h264", width=1280, height=720, fps_num=24, fps_den=1, duration_sec=18.0
            ),
            storage=MediaStorage(mode="copy", quick_fp=FP_B),
        ),
        SourceRecording(
            id="s_bad_fp",
            path="raw/bad.mov",
            storage=MediaStorage(mode="copy", quick_fp="../bad"),
        ),
        SourceRecording(
            id="s_no_meta",
            path="raw/nometa.mov",
            storage=MediaStorage(mode="copy", quick_fp="nometa123456"),
        ),
        SourceRecording(
            id="s_zero_dur",
            path="raw/zero.mov",
            duration_sec=0.0,
            video=VideoStreamInfo(
                codec="h264", width=1280, height=720, fps_num=30, fps_den=1, duration_sec=0.0
            ),
            storage=MediaStorage(mode="copy", quick_fp="zerodur12345"),
        ),
        SourceRecording(
            id="s_unreferenced",
            path="raw/other.mov",
            video=VideoStreamInfo(
                codec="h264", width=1280, height=720, fps_num=30, fps_den=1, duration_sec=10.0
            ),
            storage=MediaStorage(mode="copy", quick_fp="unref1234567"),
        ),
    ]
    project.timeline.cameras = [
        Camera(
            id="cam1",
            label="Cam 1",
            follows_track_id="t1",
            media=[
                CameraMedia(id="cm1", source_id="s_cam1"),
                CameraMedia(id="cm2", source_id="s_cam2"),
                CameraMedia(id="cm3", source_id="s_bad_fp"),
                CameraMedia(id="cm4", source_id="s_no_meta"),
                CameraMedia(id="cm5", source_id="s_zero_dur"),
            ],
        )
    ]
    return project


def test_project_camera_helpers_and_resolution(tmp_path: Path) -> None:
    audio_only = EpisodeProject.create("Audio Ep", str(tmp_path))
    assert not project_has_cameras(audio_only)
    assert project_camera_quick_fps(audio_only) == ()
    with pytest.raises(CodedValueError) as no_vid:
        resolve_project_camera_source(audio_only, tmp_path, FP)
    assert no_vid.value.code == "no_video"

    project = _video_project(tmp_path)
    assert project_has_cameras(project)
    assert project_camera_quick_fps(project) == (FP, FP_B, "nometa123456", "zerodur12345")

    rel_source = resolve_project_camera_source(project, tmp_path, FP)
    assert rel_source.codec == "hevc"
    assert rel_source.source_path == tmp_path / "raw" / "cam1.mov"
    assert rel_source.duration_sec == 25.0
    assert (rel_source.width, rel_source.height) == (1920, 1080)
    assert abs(rel_source.fps - (30000 / 1001)) < 1e-6

    abs_source = resolve_project_camera_source(project, tmp_path, FP_B)
    assert abs_source.source_path == tmp_path / "abs_cam2.mov"
    assert abs_source.duration_sec == 18.0

    with pytest.raises(CodedValueError) as missing:
        resolve_project_camera_source(project, tmp_path, "unref1234567")
    assert missing.value.code == "camera_media_missing"

    for bad_meta_fp in ("nometa123456", "zerodur12345"):
        with pytest.raises(CodedValueError) as meta_err:
            resolve_project_camera_source(project, tmp_path, bad_meta_fp)
        assert meta_err.value.code == "video_metadata_missing"

    project.sources[0].path = "../escape.mov"
    with pytest.raises(CodedValueError) as bad_path:
        resolve_project_camera_source(project, tmp_path, FP)
    assert bad_path.value.code == "invalid_arguments"


def test_resolve_cached_video_asset_valid_and_hostile_paths(tmp_path: Path) -> None:
    svc = _service(tmp_path, probe=HW, runner=FakeRunner(lambda _argv: 256))
    src = _source(tmp_path, duration=8.0, fp=FP)
    svc.build_camera_proxies(src, playhead_sec=0.0, include_1080p_local=True)
    still = svc.extract_full_res_still(src, 1.0)
    manifest = svc.build_camera_manifest(src, audience="host")

    mp4_key = manifest.tiers["proxy_540p"][0].asset_key
    sprite_key = manifest.sprites[0].asset_key
    mp4_asset = svc.resolve_cached_video_asset(FP, mp4_key)
    assert mp4_asset.media_type == "video/mp4"
    assert mp4_asset.asset_key == mp4_key
    assert mp4_asset.size_bytes == 256
    assert mp4_asset.path.is_file()

    sprite_asset = svc.resolve_cached_video_asset(FP, sprite_key)
    assert sprite_asset.media_type == "image/jpeg"
    assert sprite_asset.size_bytes == 256

    still_asset = svc.resolve_cached_video_asset(FP, still.asset_key)
    assert still_asset.media_type == "image/jpeg"
    assert still_asset.path == still.path

    loc = svc.cache_location()
    for key, expected_mime in (
        ("stills/extra.jpeg", "image/jpeg"),
        ("stills/thumb.png", "image/png"),
        ("sprites/sheet_0001.webp", "image/webp"),
    ):
        target = loc.cache_root / FP / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"img-bytes")
        resolved = svc.resolve_cached_video_asset(FP, key)
        assert resolved.media_type == expected_mime
        assert resolved.size_bytes == 9

    with pytest.raises(CodedValueError) as bad_fp:
        svc.resolve_cached_video_asset("../bad", mp4_key)
    assert bad_fp.value.code == "invalid_video_cache_key"

    part_on_disk = loc.cache_root / FP / "proxies" / "540p" / "part-seg_00000-1234.mp4"
    part_on_disk.write_bytes(b"partial-staging-bytes")

    for bad_key in (
        "",
        "../secret.mp4",
        "proxies/540p/../../secret.mp4",
        "%2e%2e/secret.mp4",
        "proxies\\540p\\seg_00000.mp4",
        "/etc/passwd",
        "sprites/bad\x00.jpg",
        "https://evil.example/seg.mp4",
        "seg_00000.mp4",
        "other/seg_00000.mp4",
        "proxies/999p/seg_00000.mp4",
        "proxies/540p/nested/seg_00000.mp4",
        "sprites/manifest.json",
        "stills/notes.txt",
        "proxies/540p/run.py",
        "stills/noext",
        "proxies/540p/part-seg_00000-1234.mp4",
        "proxies/540p/PART-seg_00000-1234.mp4",
        "sprites/part-sheet_0000-99.jpg",
        "stills/part-still_1000-99.jpg",
    ):
        with pytest.raises(CodedValueError) as bad_key_err:
            svc.resolve_cached_video_asset(FP, bad_key)
        assert bad_key_err.value.code == "invalid_arguments", bad_key

    with pytest.raises(CodedValueError) as missing_err:
        svc.resolve_cached_video_asset(FP, "proxies/540p/seg_99999.mp4")
    assert missing_err.value.code == "not_found"

    dir_as_asset = loc.cache_root / FP / "proxies" / "540p" / "dir.mp4"
    dir_as_asset.mkdir(parents=True, exist_ok=True)
    with pytest.raises(CodedValueError) as dir_err:
        svc.resolve_cached_video_asset(FP, "proxies/540p/dir.mp4")
    assert dir_err.value.code == "invalid_arguments"

    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"secret")
    sym_asset = loc.cache_root / FP / "sprites" / "escape.jpg"
    sym_asset.symlink_to(outside)
    with pytest.raises(CodedValueError) as sym_err:
        svc.resolve_cached_video_asset(FP, "sprites/escape.jpg")
    assert sym_err.value.code == "unsafe_video_cache_path"


def test_resolve_guest_review_picture_asset_bucket_allowlist(tmp_path: Path) -> None:
    svc = _service(tmp_path, probe=HW, runner=FakeRunner(lambda _argv: 256))
    src = _source(tmp_path, duration=8.0, fp=FP)
    svc.build_camera_proxies(src, playhead_sec=0.0, include_1080p_local=True)
    still = svc.extract_full_res_still(src, 1.0)
    manifest = svc.build_camera_manifest(src, audience="host")

    key_360 = manifest.tiers["proxy_360p"][0].asset_key
    key_540 = manifest.tiers["proxy_540p"][0].asset_key
    key_1080 = manifest.tiers["proxy_1080p_local"][0].asset_key
    key_sprite = manifest.sprites[0].asset_key

    assert svc.resolve_guest_review_picture_asset(FP, key_360).media_type == "video/mp4"
    assert svc.resolve_guest_review_picture_asset(FP, key_540).media_type == "video/mp4"
    assert svc.resolve_guest_review_picture_asset(FP, still.asset_key).media_type == "image/jpeg"

    for blocked in (key_1080, key_sprite):
        with pytest.raises(CodedValueError) as exc:
            svc.resolve_guest_review_picture_asset(FP, blocked)
        assert exc.value.code == "forbidden", blocked

    for bad_key in (
        "raw/cam1.mp4",
        "../secret.mp4",
        "proxies/360p/part-seg_00000-1.mp4",
        "stills/note.txt",
    ):
        with pytest.raises(CodedValueError) as bad_exc:
            svc.resolve_guest_review_picture_asset(FP, bad_key)
        assert bad_exc.value.code == "invalid_arguments", bad_key

    outside = tmp_path / "outside_still.jpg"
    outside.write_bytes(b"secret")
    sym = svc.cache_location().cache_root / FP / "stills" / "sym.jpg"
    sym.symlink_to(outside)
    with pytest.raises(CodedValueError) as sym_exc:
        svc.resolve_guest_review_picture_asset(FP, "stills/sym.jpg")
    assert sym_exc.value.code == "unsafe_video_cache_path"

    with pytest.raises(CodedValueError) as missing_exc:
        svc.resolve_guest_review_picture_asset(FP, "stills/missing.jpg")
    assert missing_exc.value.code == "not_found"


def _assert_no_paths(rec: RecordingProgress, ws_root: Path) -> None:
    root_str = str(ws_root)
    for ev in rec.events:
        for text in (ev.label, ev.message or ""):
            assert root_str not in text
            assert "/" not in text and "\\" not in text


def test_build_camera_proxies_progress_cold_warm_and_max_jobs_capped(tmp_path: Path) -> None:
    runner = FakeRunner()
    ws_dir = tmp_path / "ws_prog"
    ws_dir.mkdir(parents=True, exist_ok=True)
    service = VideoProxyService(ws_dir, ffmpeg_bin="ffmpeg", probe=HW, runner=runner)
    src = _source(tmp_path, duration=5.0)

    # max_jobs=0 on empty cache emits honest 0/0 completion
    rec_zero = RecordingProgress()
    res_zero = service.build_camera_proxies(src, max_jobs=0, progress=rec_zero)
    assert (res_zero.built, res_zero.cached, res_zero.cancelled, len(runner.calls)) == (
        0,
        0,
        False,
        0,
    )
    assert rec_zero.events[0].kind == "start" and rec_zero.events[0].total == 0
    assert rec_zero.events[-1].kind == "end"

    # max_jobs=2 caps total=2 and reaches 2/2 (100%)
    rec_cap = RecordingProgress()
    res_cap = service.build_camera_proxies(src, max_jobs=2, progress=rec_cap)
    assert (res_cap.built, res_cap.cached, res_cap.cancelled) == (2, 0, False)
    assert rec_cap.events[0].kind == "start" and rec_cap.events[0].task_id == "video_proxies_build"
    assert rec_cap.events[0].total == 2
    updates_cap = [ev for ev in rec_cap.events if ev.kind == "update"]
    assert [ev.current for ev in updates_cap] == [1, 2]
    assert all(ev.total == 2 for ev in updates_cap)
    assert any("Built sprite sheet" in (ev.message or "") for ev in updates_cap)
    assert rec_cap.events[-1].kind == "end"
    _assert_no_paths(rec_cap, ws_dir)

    # bind_progress picks up 2 cached + 1 new uncached job -> total=3 -> [1, 2, 3]
    rec_rest = RecordingProgress()
    with bind_progress(rec_rest):
        res_rest = service.build_camera_proxies(src)
    assert (res_rest.cached, res_rest.built, len(runner.calls)) == (2, 1, 3)
    updates_rest = [ev for ev in rec_rest.events if ev.kind == "update"]
    assert [ev.current for ev in updates_rest] == [1, 2, 3]
    assert any("Cached " in (ev.message or "") for ev in updates_rest)
    assert any("Built " in (ev.message or "") for ev in updates_rest)
    assert rec_rest.events[-1].kind == "end"
    _assert_no_paths(rec_rest, ws_dir)

    # Fully warm cache run spawns 0 runner calls, coalesces phase transitions, and completes 3/3
    rec_warm = RecordingProgress()
    res_warm = service.build_camera_proxies(src, progress=rec_warm)
    assert (res_warm.cached, res_warm.built, len(runner.calls)) == (3, 0, 3)
    updates_warm = [ev for ev in rec_warm.events if ev.kind == "update"]
    assert updates_warm[0].current == 1 and updates_warm[-1].current == 3
    assert [ev.phase for ev in rec_warm.events if ev.kind == "message"] == ["sprites", "proxies"]
    assert rec_warm.events[-1].kind == "end"
    _assert_no_paths(rec_warm, ws_dir)


def test_build_camera_proxies_cancellation_via_should_cancel_and_ambient_scope(
    tmp_path: Path,
) -> None:
    runner1 = FakeRunner()
    ws1 = tmp_path / "ws_cancel1"
    ws1.mkdir(parents=True, exist_ok=True)
    svc1 = VideoProxyService(ws1, ffmpeg_bin="ffmpeg", probe=HW, runner=runner1)
    rec1 = RecordingProgress()
    res1 = svc1.build_camera_proxies(
        _source(tmp_path),
        should_cancel=lambda: len(runner1.calls) >= 2,
        progress=rec1,
    )
    assert res1.cancelled is True
    assert (res1.built, len(runner1.calls)) == (2, 2)
    assert [ev.current for ev in rec1.events if ev.kind == "update"] == [1, 2]
    assert rec1.events[-1].kind == "cancel"
    assert rec1.events[-1].task_id == "video_proxies_build"
    assert not any(ev.kind in ("end", "fail") for ev in rec1.events)
    _assert_no_paths(rec1, ws1)

    # Ambient cancel scope + bind_progress stops after 1 job and leaves prior output intact
    runner2 = FakeRunner()
    ws2 = tmp_path / "ws_cancel2"
    ws2.mkdir(parents=True, exist_ok=True)
    svc2 = VideoProxyService(ws2, ffmpeg_bin="ffmpeg", probe=HW, runner=runner2)
    rec2 = RecordingProgress()
    src2 = _source(tmp_path)
    with render_cancel_scope(lambda: len(runner2.calls) >= 1), bind_progress(rec2):
        res2 = svc2.build_camera_proxies(src2)
    assert res2.cancelled is True
    assert (res2.built, len(runner2.calls)) == (1, 1)
    assert [ev.current for ev in rec2.events if ev.kind == "update"] == [1]
    assert rec2.events[-1].kind == "cancel"
    assert rec2.events[-1].task_id == "video_proxies_build"
    assert not any(ev.kind in ("end", "fail") for ev in rec2.events)
    assert list(svc2.cache_location().cache_root.rglob("part-*")) == []
    _assert_no_paths(rec2, ws2)


def test_warm_cache_proxy_build_coalesces_duplicate_set_phase_calls(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws_warm_phases"
    ws_dir.mkdir(parents=True, exist_ok=True)
    runner = FakeRunner()
    service = VideoProxyService(ws_dir, ffmpeg_bin="ffmpeg", probe=HW, runner=runner)
    # 250s duration spans >= 2 sprite sheets (200s/sheet) and many proxy segments.
    src = _source(tmp_path, duration=250.0)

    first = service.build_camera_proxies(src)
    sprite_jobs = sum(1 for o in first.outcomes if o.tier is None)
    proxy_jobs = sum(1 for o in first.outcomes if o.tier is not None)
    assert sprite_jobs >= 2 and proxy_jobs >= 2
    assert first.built == len(first.outcomes)

    calls_before = len(runner.calls)
    rec_warm = RecordingProgress()
    warm = service.build_camera_proxies(src, progress=rec_warm)
    assert (warm.cached, warm.built, len(runner.calls)) == (len(first.outcomes), 0, calls_before)

    phase_messages = [ev for ev in rec_warm.events if ev.kind == "message"]
    assert [ev.phase for ev in phase_messages] == ["sprites", "proxies"]
    updates = [ev for ev in rec_warm.events if ev.kind == "update"]
    currents = [ev.current for ev in updates if ev.current is not None]
    assert currents[0] == 1 and currents[-1] == len(first.outcomes)
    assert currents == sorted(set(currents))
    assert rec_warm.events[-1].kind == "end"
    _assert_no_paths(rec_warm, ws_dir)

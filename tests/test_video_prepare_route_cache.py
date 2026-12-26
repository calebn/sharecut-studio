"""Route-level caching, invalidation, and latency tests for ``/api/video/prepare`` (#6854)."""

from __future__ import annotations

import statistics
import subprocess
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.disk_usage_fake import DiskUsage

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.gui.routes import video_proxies as _video_proxy_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    Overlay,
    Shot,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    load_project,
    save_project,
)
from podcast_mcp.models.video import MediaStorage
from podcast_mcp.services.collaboration import ReviewService, get_share_registry
from podcast_mcp.services.media import VideoProxyService, preview_places, video_prepare_queue

_HW = VideoEncoderProbe("hw", "h264_videotoolbox", "hw: h264_videotoolbox", (), (), "sha")
_FP_A = "aaaa1111bbbb"
_FP_B = "cccc2222dddd"


class _NoopRunner:
    def __call__(self, argv: Sequence[str]) -> None:
        raise subprocess.CalledProcessError(1, list(argv))


def _usage() -> Any:
    gib = 1024 * 1024 * 1024
    return lambda _path: DiskUsage(total=100 * gib, used=10 * gib, free=90 * gib)


@pytest.fixture(autouse=True)
def _stop_prepare_queue() -> Iterator[None]:
    yield
    video_prepare_queue().stop()


def _make_episode(
    workspace: Path,
    *,
    duration_sec: float = 120.0,
    word_count: int = 10,
    clip_count: int = 4,
    with_broll: bool = True,
) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    raw = workspace / "raw"
    raw.mkdir(exist_ok=True)
    if with_broll:
        (raw / "broll_city.mp4").write_bytes(b"broll-v1-content" * 32)

    proj = EpisodeProject.create("Prepare Cache Episode", str(workspace))
    proj.timeline.tracks = [
        Track(id="t1", label="Alice", role=TrackRole.DIALOGUE, speaker="Alice"),
        Track(id="t2", label="Bob", role=TrackRole.DIALOGUE, speaker="Bob"),
    ]
    sources = [
        SourceRecording(
            id="audio_host",
            path="raw/host.wav",
            speaker="Alice",
            duration_sec=duration_sec,
            sample_rate=48_000,
            channels=1,
        ),
        SourceRecording(
            id="s_cam1",
            path="raw/cam1.mov",
            duration_sec=duration_sec,
            video=VideoStreamInfo(
                codec="h264",
                width=1920,
                height=1080,
                fps_num=30,
                fps_den=1,
                duration_sec=duration_sec,
            ),
            storage=MediaStorage(mode="reference", quick_fp=_FP_A),
        ),
        SourceRecording(
            id="s_cam2",
            path="raw/cam2.mov",
            duration_sec=duration_sec,
            video=VideoStreamInfo(
                codec="h264",
                width=1920,
                height=1080,
                fps_num=30,
                fps_den=1,
                duration_sec=duration_sec,
            ),
            storage=MediaStorage(mode="copy", quick_fp=_FP_B),
        ),
    ]
    if with_broll:
        sources.append(
            SourceRecording(
                id="broll_city",
                path="raw/broll_city.mp4",
                duration_sec=90.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=90.0
                ),
            )
        )
    proj.sources = sources
    sync_ref = CameraSync(
        id="sync_1",
        lead_source_id="audio_host",
        offset_sec=0.0,
        method="timecode",
        confidence=5.0,
        confirmed=True,
    )
    proj.timeline.cameras = [
        Camera(
            id="cam1",
            label="Cam A",
            follows_track_id="t1",
            media=[CameraMedia(id="cm1", source_id="s_cam1", sync=[sync_ref])],
        ),
        Camera(
            id="cam2",
            label="Cam B",
            follows_track_id="t2",
            media=[CameraMedia(id="cm2", source_id="s_cam2", sync=[sync_ref])],
        ),
    ]
    seg_dur = duration_sec / max(1, clip_count)
    proj.timeline.clips = [
        Clip(
            id=f"c_{idx}",
            source_id="audio_host",
            track_id="t1",
            source_start=idx * seg_dur,
            source_end=(idx + 0.9) * seg_dur,
            timeline_start=idx * seg_dur,
        )
        for idx in range(clip_count)
    ]
    proj.timeline.duration_sec = duration_sec
    shot_count = max(2, clip_count // 2)
    shot_dur = duration_sec / shot_count
    proj.timeline.program.shots = [
        Shot(
            id=f"sh_{idx}",
            start=idx * shot_dur,
            end=(idx + 1) * shot_dur,
            cam="cam1" if idx % 2 == 0 else "cam2",
        )
        for idx in range(shot_count)
    ]
    if with_broll:
        proj.timeline.program.overlays = [
            Overlay(
                id="br_1", kind="broll", start=20.0, end=28.0, ref="broll_city", source_start=12.0
            ),
            Overlay(
                id="br_2", kind="broll", start=75.0, end=85.0, ref="broll_city", source_start=45.0
            ),
        ]
    step = duration_sec / max(1, word_count)
    proj.transcript_data.per_track = [
        Transcript(
            track_id="t1",
            source_id="audio_host",
            words=[
                TranscriptWord(text=f"word{idx}", start=idx * step, end=idx * step + 0.2)
                for idx in range(word_count)
            ],
        )
    ]
    return save_project(proj)


def _client_for(tmp_path: Path, project_path: Path) -> tuple[TestClient, Any]:
    app = create_app(served_project=project_path, host_mcp=False)
    app.state.video_proxy_service = VideoProxyService(
        project_path.parent,
        ffmpeg_bin="ffmpeg-fake",
        probe=_HW,
        runner=_NoopRunner(),
        local_cache_base=tmp_path / "local_cache",
        disk_usage=_usage(),
    )
    return TestClient(app), app


def test_repeated_prepare_reports_reuse_snapshot_and_track_playhead_places(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    project_path = _make_episode(tmp_path / "ep")
    expected_proj = load_project(project_path)

    load_calls: list[Path] = []
    real_load = _video_proxy_routes.load_project

    def counted_load(path: Path) -> EpisodeProject:
        load_calls.append(path)
        return real_load(path)

    shared_calls = 0
    real_shared = ReviewService.shared_picture_files

    def counted_shared(self: ReviewService) -> frozenset[str]:
        nonlocal shared_calls
        shared_calls += 1
        return real_shared(self)

    recorded_requests: list[tuple[float, dict[str, Any], frozenset[str]]] = []

    def spy_request(
        _svc: VideoProxyService,
        _sources: Sequence[Any],
        *,
        workspace: Any,
        playhead_sec: float = 0.0,
        places: Any = None,
        include_1080p: bool = False,
        retry: bool = False,
        also_keep: Any = (),
        screen: str = "",
    ) -> None:
        recorded_requests.append((playhead_sec, dict(places or {}), frozenset(also_keep)))

    monkeypatch.setattr(_video_proxy_routes, "load_project", counted_load)
    monkeypatch.setattr(ReviewService, "shared_picture_files", counted_shared)
    monkeypatch.setattr(video_prepare_queue(), "request", spy_request)

    client1, _app1 = _client_for(tmp_path, project_path)
    for sec in (5.0, 42.0, 80.0):
        res = client1.post("/api/video/prepare", json={"playhead_sec": sec})
        assert res.status_code == 200
        assert res.json()["visible"] is True

    assert client1.get("/api/video/prepare").status_code == 200
    assert client1.post("/api/video/prepare/cancel").status_code == 200
    assert len(load_calls) == 1
    assert shared_calls == 1

    for sec, places_seen, _also_keep in recorded_requests:
        expected_places = preview_places(expected_proj, project_path.parent, sec)
        assert places_seen == dict(expected_places)

    # A separate FastAPI app does not share cached snapshot state with client1.
    client2, _app2 = _client_for(tmp_path, project_path)
    assert client2.post("/api/video/prepare", json={"playhead_sec": 10.0}).status_code == 200
    assert len(load_calls) == 2
    assert shared_calls == 2


def test_prepare_cache_invalidates_on_project_broll_share_and_monkeypatch_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    project_path = _make_episode(tmp_path / "ep_inv")

    load_calls = 0
    real_load = _video_proxy_routes.load_project

    def counted_load(path: Path) -> EpisodeProject:
        nonlocal load_calls
        load_calls += 1
        return real_load(path)

    also_keep_seen: list[frozenset[str]] = []

    def spy_request(
        _svc: VideoProxyService,
        sources: Sequence[Any],
        *,
        workspace: Any,
        playhead_sec: float = 0.0,
        places: Any = None,
        include_1080p: bool = False,
        retry: bool = False,
        also_keep: Any = (),
        screen: str = "",
    ) -> None:
        also_keep_seen.append(frozenset(also_keep))

    monkeypatch.setattr(_video_proxy_routes, "load_project", counted_load)
    monkeypatch.setattr(video_prepare_queue(), "request", spy_request)

    client, _app = _client_for(tmp_path, project_path)
    assert client.post("/api/video/prepare", json={"playhead_sec": 5.0}).status_code == 200
    assert client.post("/api/video/prepare", json={"playhead_sec": 15.0}).status_code == 200
    assert load_calls == 1

    # 1. Modifying the b-roll file on disk without changing podcast.json invalidates immediately.
    broll_path = project_path.parent / "raw" / "broll_city.mp4"
    broll_path.write_bytes(b"broll-v2-longer-content" * 40)
    res_broll = client.post("/api/video/prepare", json={"playhead_sec": 22.0})
    assert res_broll.status_code == 200
    assert load_calls == 2
    assert len(res_broll.json()["cameras"]) == 3

    # 2. Mutating share_registry + shares.json invalidates immediately.
    review_dir = project_path.parent / "artifacts" / "review"
    review_dir.mkdir(parents=True, exist_ok=True)
    reg = get_share_registry()
    reg.claim_active(
        {
            "token": "valid-share-tok",
            "id": "sh_1",
            "project_workspace": str(project_path.parent.resolve()),
            "review_version_id": "v1",
            "created_at": "2026-12-26T00:00:00Z",
            "last_used_at": "2026-12-26T00:00:00Z",
            "expires_at": "2027-01-01T00:00:00Z",
            "capabilities": ["view", "play"],
        }
    )
    assert client.post("/api/video/prepare", json={"playhead_sec": 25.0}).status_code == 200
    assert load_calls == 3

    # 2b. Creating, mutating, and unlinking version & paused timeline.json snapshots invalidate.
    ver_tl = review_dir / "v1" / "timeline.json"
    ver_tl.parent.mkdir(parents=True, exist_ok=True)
    ver_tl.write_text('{"v": 1}', encoding="utf-8")
    assert client.post("/api/video/prepare", json={"playhead_sec": 26.0}).status_code == 200
    assert load_calls == 4

    ver_tl.write_text('{"v": 2, "edited": true}', encoding="utf-8")
    assert client.post("/api/video/prepare", json={"playhead_sec": 26.5}).status_code == 200
    assert load_calls == 5

    paused_dir = review_dir / "paused" / "sh_1"
    paused_dir.mkdir(parents=True, exist_ok=True)
    paused_tl = paused_dir / "timeline.json"
    paused_meta = paused_dir / "meta.json"
    paused_tl.write_text('{"paused": 1}', encoding="utf-8")
    paused_meta.write_text('{"review_version_id": "v1"}', encoding="utf-8")
    assert client.post("/api/video/prepare", json={"playhead_sec": 27.0}).status_code == 200
    assert load_calls == 6

    paused_tl.write_text('{"paused": 2, "updated": true}', encoding="utf-8")
    assert client.post("/api/video/prepare", json={"playhead_sec": 27.5}).status_code == 200
    assert load_calls == 7
    paused_tl.unlink()
    assert client.post("/api/video/prepare", json={"playhead_sec": 28.0}).status_code == 200
    assert load_calls == 8

    # 2c. Switching PODCAST_SHARE_REGISTRY or patching get_share_registry invalidates immediately.
    alt_reg_path = tmp_path / "alt_share_registry.sqlite"
    with monkeypatch.context() as mp:
        mp.setenv("PODCAST_SHARE_REGISTRY", str(alt_reg_path))
        assert client.post("/api/video/prepare", json={"playhead_sec": 28.5}).status_code == 200
        assert load_calls == 9
    assert client.post("/api/video/prepare", json={"playhead_sec": 29.0}).status_code == 200
    assert load_calls == 10

    import podcast_mcp.services.collaboration as _collab

    custom_reg = get_share_registry(tmp_path / "custom_reg.sqlite")
    try:
        with monkeypatch.context() as mp:
            mp.setattr(_collab, "get_share_registry", lambda: custom_reg)
            assert client.post("/api/video/prepare", json={"playhead_sec": 29.5}).status_code == 200
            assert load_calls == 11
    finally:
        custom_reg.close()

    # 3. Monkeypatching ReviewService.shared_picture_files invalidates immediately.
    monkeypatch.setattr(ReviewService, "shared_picture_files", lambda _self: frozenset({_FP_B}))
    assert client.post("/api/video/prepare", json={"playhead_sec": 30.0}).status_code == 200
    assert load_calls == 12
    assert also_keep_seen[-1] == frozenset({_FP_B})

    # 4. Saving an edit to podcast.json (removing cameras) invalidates immediately.
    edited = real_load(project_path)
    edited.timeline.cameras = []
    save_project(edited, project_path)
    assert client.get("/api/video/prepare").json()["visible"] is False
    assert load_calls == 13
    no_vid = client.post("/api/video/prepare", json={"playhead_sec": 35.0})
    assert no_vid.status_code == 409
    assert no_vid.headers["X-Sharecut-Error-Code"] == "no_video"
    assert load_calls == 13  # repeated check on unchanged no-camera file stays cached

    # 5. Corrupting or deleting podcast.json invalidates cache and fails cleanly.
    project_path.write_text("{not valid json", encoding="utf-8")
    corrupt_res = client.get("/api/video/prepare")
    assert corrupt_res.status_code >= 400
    assert load_calls == 14
    project_path.unlink()
    missing_res = client.get("/api/video/prepare")
    assert missing_res.status_code == 404


def test_mid_build_concurrent_mutation_never_poisons_snapshot_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    project_path = _make_episode(tmp_path / "ep_toctou")
    broll_path = project_path.parent / "raw" / "broll_city.mp4"
    load_calls = 0
    mutated_once = False
    real_load = _video_proxy_routes.load_project

    def counted_load(path: Path) -> EpisodeProject:
        nonlocal load_calls
        load_calls += 1
        return real_load(path)

    def mutating_shared(_self: ReviewService) -> frozenset[str]:
        nonlocal mutated_once
        if not mutated_once:
            mutated_once = True
            # Mutate b-roll after collect_preview_inputs ran so _still_matches_disk detects TOCTOU.
            broll_path.write_bytes(b"concurrent-broll-edit" * 50)
        return frozenset()

    monkeypatch.setattr(_video_proxy_routes, "load_project", counted_load)
    monkeypatch.setattr(ReviewService, "shared_picture_files", mutating_shared)
    monkeypatch.setattr(video_prepare_queue(), "request", lambda *_args, **_kwargs: None)

    client, _app = _client_for(tmp_path, project_path)
    assert client.post("/api/video/prepare", json={"playhead_sec": 5.0}).status_code == 200
    assert load_calls == 1
    # Because b-roll changed mid-build, the stale snapshot was NOT cached; next call reloads fresh.
    assert client.post("/api/video/prepare", json={"playhead_sec": 10.0}).status_code == 200
    assert load_calls == 2
    assert client.post("/api/video/prepare", json={"playhead_sec": 15.0}).status_code == 200
    assert load_calls == 2


def test_multi_hour_episode_playhead_reports_drop_to_milliseconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    project_path = _make_episode(
        tmp_path / "ep_2h",
        duration_sec=7200.0,
        word_count=8000,
        clip_count=200,
        with_broll=True,
    )
    monkeypatch.setattr(video_prepare_queue(), "request", lambda *_args, **_kwargs: None)

    load_calls = 0
    real_load = _video_proxy_routes.load_project

    def counted_load(path: Path) -> EpisodeProject:
        nonlocal load_calls
        load_calls += 1
        return real_load(path)

    monkeypatch.setattr(_video_proxy_routes, "load_project", counted_load)
    client, app = _client_for(tmp_path, project_path)

    cold_start = time.perf_counter()
    cold_res = client.post("/api/video/prepare", json={"playhead_sec": 100.0})
    cold_ms = (time.perf_counter() - cold_start) * 1000.0
    assert cold_res.status_code == 200
    assert load_calls == 1

    warm_latencies_ms: list[float] = []
    for idx in range(1, 16):
        sec = float(idx * 420)
        t0 = time.perf_counter()
        res = client.post("/api/video/prepare", json={"playhead_sec": sec})
        warm_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        assert res.status_code == 200
        assert res.json() == cold_res.json()

    median_warm_ms = statistics.median(warm_latencies_ms)
    print(f"\n[bench 2h 8000w] cold={cold_ms:.2f}ms warm_median={median_warm_ms:.2f}ms")
    assert load_calls == 1
    assert median_warm_ms < cold_ms * 0.5

    # Measure pure snapshot + places(playhead_sec) path directly (sub-millisecond on warm hit).
    cache_probe = app.state.video_prepare_snapshot_cache
    cache_probe.clear()
    app_state = app.state
    cold_snap_t0 = time.perf_counter()
    video_prepare_queue().snapshot_for_state(
        app_state,
        project_path,
        load_project_fn=_video_proxy_routes.load_project,
    )
    cold_snap_ms = (time.perf_counter() - cold_snap_t0) * 1000.0
    snap_warm_ms: list[float] = []
    for idx in range(15):
        s0 = time.perf_counter()
        snap = video_prepare_queue().snapshot_for_state(
            app_state,
            project_path,
            load_project_fn=_video_proxy_routes.load_project,
        )
        snap.places(float(idx * 450))
        snap_warm_ms.append((time.perf_counter() - s0) * 1000.0)
    median_snap_ms = statistics.median(snap_warm_ms)
    print(f"[bench snapshot] cold={cold_snap_ms:.2f}ms warm_median={median_snap_ms:.3f}ms")
    assert load_calls == 2
    assert median_snap_ms < 5.0
    assert median_snap_ms < cold_snap_ms * 0.1

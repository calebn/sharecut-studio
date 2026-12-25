"""Host HTTP route tests for video export readiness, hand-off, plan, and social clip routes."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.engines.video_export_presets import FrameRate
from podcast_mcp.gui.routes import video_export as ve_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    ChapterMarker,
    EpisodeProject,
    FrameBox,
    MediaStorage,
    Overlay,
    Program,
    Shot,
    SourceRecording,
    Track,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.services.app.workspace_quiescence import WorkspaceQuiescingError
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.media import SocialClipRenderResult, VideoRenderResult
from podcast_mcp.services.media import video_export as ve_svc
from podcast_mcp.util import host_platform
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


HW_PROBE = VideoEncoderProbe(
    tier="hw",
    encoder="h264_videotoolbox",
    hw_status="hw: h264_videotoolbox",
    candidates_listed=("h264_videotoolbox", "libopenh264"),
    failed_candidates=(),
    ffmpeg_sha256="a" * 64,
)
OPENH264_PROBE = VideoEncoderProbe(
    tier="openh264",
    encoder="libopenh264",
    hw_status="hw: none",
    candidates_listed=("libopenh264",),
    failed_candidates=(),
    ffmpeg_sha256="b" * 64,
)
NONE_PROBE = VideoEncoderProbe(
    tier="none",
    encoder=None,
    hw_status="hw: none",
    candidates_listed=(),
    failed_candidates=(),
    ffmpeg_sha256="",
)

_ALL_ROUTE_SPECS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("GET", "/api/video/export/readiness", None),
    ("POST", "/api/video/export/handoff", {"fmt": "otio"}),
    ("POST", "/api/video/export/plan", {"preset_id": "youtube_1080p"}),
    ("POST", "/api/video/export/render", {"preset_id": "youtube_1080p"}),
    (
        "POST",
        "/api/video/export/social-clip",
        {
            "clip_id": "hook_1",
            "start_sec": 5.0,
            "end_sec": 20.0,
            "preset_id": "social_vertical",
        },
    ),
    (
        "POST",
        "/api/video/export/social-clip/render",
        {
            "clip_id": "hook_1",
            "start_sec": 5.0,
            "end_sec": 20.0,
            "preset_id": "social_vertical",
        },
    ),
)


def _finished_result(client: TestClient, started: Any) -> dict[str, Any]:
    """The result of the job a render route started, once it is done."""
    assert started.status_code == 200, started.text
    jobs = cast(FastAPI, client.app).state.jobs
    job = jobs.wait(jobs.get_job(started.json()["job_id"]), timeout=60)
    assert job.status == "ok", job.error
    return job.snapshot()["result"]


def _disk_free(free_bytes: int):
    return lambda _path: SimpleNamespace(total=free_bytes * 2, used=free_bytes, free=free_bytes)


def _save_project_fixture(
    workspace: Path,
    *,
    with_video: bool,
    with_master_audio: bool = True,
    with_missing_media: bool = False,
    synced: bool = True,
    captions_enabled: bool = False,
) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Export Route Ep", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead",
            path="raw/lead.wav",
            speaker="Host",
            duration_sec=135.0,
            channels=1,
            sample_rate=48000,
        )
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=135.0),
        )
    ]
    proj.timeline.duration_sec = 135.0
    if with_master_audio:
        master = workspace / "artifacts" / "mastered.wav"
        master.parent.mkdir(parents=True, exist_ok=True)
        master.write_bytes(b"RIFF-fake-master-audio")

    if with_video:
        cam1_file = workspace / "raw" / "video" / "cam1.mp4"
        cam1_file.parent.mkdir(parents=True, exist_ok=True)
        if not with_missing_media:
            cam1_file.write_bytes(b"cam1-video-bytes")
        proj.sources.append(
            SourceRecording(
                id="cam1_src",
                path="raw/video/cam1.mp4",
                duration_sec=135.0,
                sample_rate=48000,
                channels=2,
                storage=MediaStorage(mode="copy", quick_fp="qfp_cam1"),
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=135.0,
                ),
            )
        )
        syncs = (
            [
                CameraSync(
                    id="sync1",
                    lead_source_id="lead",
                    offset_sec=0.0,
                    method="audio",
                    confidence=0.95,
                    confirmed=True,
                )
            ]
            if synced
            else []
        )
        proj.timeline.cameras = [
            Camera(
                id="cam1",
                label="Host Cam",
                follows_track_id="host",
                framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0)},
                media=[CameraMedia(id="m1", source_id="cam1_src", sync=syncs)],
            )
        ]
        proj.timeline.program = Program(
            shots=[
                Shot(
                    id="s1",
                    start=0.0,
                    end=65.0,
                    cam="cam1",
                    framing={"9:16": FrameBox(aspect="9:16", cx=0.45, cy=0.5, zoom=1.1)},
                ),
                Shot(id="s2", start=65.0, end=135.0, cam="cam1"),
            ],
            overlays=[
                Overlay(
                    id="ov1",
                    kind="lower_third",
                    start=10.0,
                    end=15.0,
                    ref="asset_lt",
                    z=1,
                )
            ],
        )
        proj.editorial.chapters = [ChapterMarker(time=0.0, title="Intro")]
        if captions_enabled:
            proj.timeline.program.captions.enabled = True
            proj.timeline.program.captions.style_id = "clean"
            proj.transcript_data.per_track = [
                Transcript(
                    track_id="host",
                    source_id="lead",
                    words=[
                        TranscriptWord(text="Hello", start=1.0, end=2.0),
                        TranscriptWord(text="world", start=70.0, end=71.0),
                    ],
                )
            ]

    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return proj_path


def _make_client(*, served_project: Path | None) -> TestClient:
    app = create_app(served_project=served_project)
    return TestClient(app)


def test_video_disabled_readiness_hidden_and_mutations_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_project_fixture(tmp_path / "ep_off", with_video=True)
    client = _make_client(served_project=proj_path)

    readiness = client.get("/api/video/export/readiness")
    assert readiness.status_code == 200
    assert readiness.json()["visible"] is False

    for method, url, payload in _ALL_ROUTE_SPECS[1:]:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 403, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "video_disabled"


def test_no_active_project_readiness_hidden_and_mutations_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = _make_client(served_project=None)

    readiness = client.get("/api/video/export/readiness")
    assert readiness.status_code == 200
    assert readiness.json()["visible"] is False

    for method, url, payload in _ALL_ROUTE_SPECS[1:]:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 400, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "no_active_project"


def test_audio_only_project_readiness_hidden_and_mutations_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "ep_audio", with_video=False)
    client = _make_client(served_project=proj_path)

    readiness = client.get("/api/video/export/readiness")
    assert readiness.status_code == 200
    body = readiness.json()
    assert body["visible"] is False
    assert body["encoder_tier"] == "none"
    assert body["duration_sec"] == 0.0

    for method, url, payload in _ALL_ROUTE_SPECS[1:]:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 409, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "no_video"


def test_readiness_endpoint_ready_warning_blocked_and_path_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(ve_svc, "probe_video_encoder_tier", lambda: HW_PROBE)
    monkeypatch.setattr(ve_svc.shutil, "disk_usage", _disk_free(10**11))
    proj_path = _save_project_fixture(tmp_path / "ep_ready", with_video=True)
    client = _make_client(served_project=proj_path)

    ready = client.get(
        "/api/video/export/readiness",
        params={"preset_id": "youtube_1080p", "path": str(proj_path)},
    )
    assert ready.status_code == 200
    data = ready.json()
    assert data["visible"] is True
    assert data["preset_id"] == "youtube_1080p"
    assert data["status"] == "ready"
    assert data["blockers"] == []
    assert data["warnings"] == []
    assert data["master_audio_present"] is True
    assert data["unsynced_cameras"] == 0
    assert data["missing_media_count"] == 0
    assert data["encoder_tier"] == "hw"
    assert data["encoder_name"] == "h264_videotoolbox"
    assert data["duration_sec"] == pytest.approx(135.0)
    assert data["fps"] == data["camera_fps"] == {"num": 30, "den": 1, "fps": 30.0}

    rate = {"outputs": [{"aspect": "16:9", "fps_num": 25}]}
    submit_host_command_result(proj_path, "SetOutputs", rate)
    uneven = client.get("/api/video/export/readiness").json()
    assert (uneven["status"], uneven["fps"]["fps"]) == ("warning", 25.0)
    assert "skips some frames" in uneven["warnings"][0]
    submit_host_command_result(
        proj_path, "SetOutputs", {"outputs": [{"aspect": "9:16", "fps_num": 24}]}
    )
    portrait = client.get(
        "/api/video/export/readiness", params={"preset_id": "social_portrait"}
    ).json()
    assert portrait["fps"]["fps"] == 24.0
    assert "skips some frames" in portrait["warnings"][0]
    submit_host_command_result(proj_path, "SetOutputs", {"clear": True})

    monkeypatch.setattr(ve_svc, "probe_video_encoder_tier", lambda: OPENH264_PROBE)
    warn = client.get("/api/video/export/readiness", params={"preset_id": "youtube_1080p"})
    assert warn.status_code == 200
    assert warn.json()["status"] == "warning"
    assert warn.json()["warnings"]

    blocked = client.get("/api/video/export/readiness", params={"preset_id": "youtube_4k"})
    assert blocked.status_code == 200
    assert blocked.json()["status"] == "blocked"
    assert blocked.json()["blockers"]

    # Scrub any host paths from readiness blockers/warnings if a lower layer ever emits one.
    monkeypatch.setattr(
        ve_routes,
        "check_video_export_readiness",
        lambda *_args, **_kwargs: ve_svc.VideoExportReadinessResult(
            preset_id="youtube_1080p",
            status="blocked",
            blockers=(f"Bad {tmp_path}/secret.wav",),
            warnings=(f"Warn {tmp_path}/warn.log",),
            master_audio_present=False,
            unsynced_cameras=0,
            missing_media_count=0,
            estimated_output_bytes=0,
            required_disk_bytes=0,
            available_disk_bytes=100,
            encoder_tier="hw",
            encoder_name="h264_videotoolbox",
            duration_sec=10.0,
            fps=FrameRate(30),
            camera_fps=None,
        ),
    )
    scrubbed = client.get("/api/video/export/readiness")
    assert scrubbed.status_code == 200
    assert scrubbed.json()["blockers"] == ["Blocker withheld"]
    assert scrubbed.json()["warnings"] == ["Warning withheld"]
    assert str(tmp_path) not in scrubbed.text


def test_handoff_export_otio_fcpxml_and_error_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_handoff"
    proj_path = _save_project_fixture(workspace, with_video=True)
    client = _make_client(served_project=proj_path)

    otio_resp = client.post("/api/video/export/handoff", json={"fmt": "otio"})
    assert otio_resp.status_code == 200
    otio_data = otio_resp.json()
    assert otio_data["format"] == "otio"
    assert otio_data["output_relpath"] == "export/handoff.otio"
    assert "output_path" not in otio_data
    assert str(workspace) not in otio_resp.text
    assert (workspace / "export" / "handoff.otio").is_file()
    assert otio_data["video_clip_count"] == 2
    assert otio_data["audio_clip_count"] == 1
    assert otio_data["marker_count"] == 2
    otio_doc = json.loads((workspace / "export" / "handoff.otio").read_text(encoding="utf-8"))
    marker_names = [m["name"] for m in otio_doc["tracks"]["children"][0]["markers"]]
    assert marker_names == ["Intro", "Lower Third: asset_lt"]

    fcpxml_resp = client.post(
        "/api/video/export/handoff",
        json={
            "fmt": "fcpxml",
            "output_path": "nle/cut.fcpxml",
            "master_audio_path": "artifacts/mastered.wav",
        },
    )
    assert fcpxml_resp.status_code == 200
    fcpxml_data = fcpxml_resp.json()
    assert fcpxml_data["format"] == "fcpxml"
    assert fcpxml_data["output_relpath"] == "export/nle/cut.fcpxml"
    assert "output_path" not in fcpxml_data
    assert (workspace / "export" / "nle" / "cut.fcpxml").is_file()

    # Escaping output_path fails closed as 400 invalid_path.
    escape = client.post(
        "/api/video/export/handoff",
        json={"fmt": "otio", "output_path": "../outside.otio"},
    )
    assert escape.status_code == 400
    assert escape.headers["X-Sharecut-Error-Code"] == "invalid_path"

    # Missing master audio maps to 404 missing_media when explicitly targeted.
    missing_master = client.post(
        "/api/video/export/handoff",
        json={"fmt": "otio", "master_audio_path": "export/absent.wav"},
    )
    assert missing_master.status_code == 404
    assert missing_master.headers["X-Sharecut-Error-Code"] == "missing_media"

    # Missing source camera media on disk also maps to 404 missing_media.
    missing_ws = tmp_path / "ep_missing"
    missing_proj = _save_project_fixture(missing_ws, with_video=True, with_missing_media=True)
    missing_client = _make_client(served_project=missing_proj)
    missing_cam = missing_client.post("/api/video/export/handoff", json={"fmt": "otio"})
    assert missing_cam.status_code == 404
    assert missing_cam.headers["X-Sharecut-Error-Code"] == "missing_media"


def test_export_plan_endpoint_chunks_ladder_cache_hits_and_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(ve_svc, "probe_video_encoder_tier", lambda: HW_PROBE)
    proj_path = _save_project_fixture(tmp_path / "ep_plan", with_video=True)
    client = _make_client(served_project=proj_path)

    resp = client.post(
        "/api/video/export/plan",
        json={"preset_id": "youtube_1080p", "allow_hevc_hardware": True},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["preset_id"] == "youtube_1080p"
    assert data["width"] == 1920
    assert data["height"] == 1080
    assert data["fps"] == {"num": 30, "den": 1, "fps": 30.0}
    assert data["total_chunks"] == 3
    assert data["cached_chunks"] == 0
    assert data["chunks_to_render"] == 3
    assert [c["codec"] for c in data["encoder_ladder"]] == ["hevc", "h264", "h264"]
    assert data["active_encoder"]["codec"] == "hevc"

    first_hash = data["render_plan"]["entries"][0]["chunk_hash"]

    # Cache hit via list[str]
    list_hit = client.post(
        "/api/video/export/plan",
        json={
            "preset_id": "youtube_1080p",
            "allow_hevc_hardware": True,
            "cached_chunk_hashes": [first_hash],
        },
    )
    assert list_hit.status_code == 200
    assert list_hit.json()["cached_chunks"] == 1
    assert list_hit.json()["chunks_to_render"] == 2
    assert list_hit.json()["render_plan"]["cache_hits"][0]["artifact_relpath"] == (
        f"cache/video_chunks/{first_hash}.mp4"
    )

    # Cache hit via dict[str, str]
    dict_hit = client.post(
        "/api/video/export/plan",
        json={
            "preset_id": "youtube_1080p",
            "allow_hevc_hardware": True,
            "cached_chunk_hashes": {first_hash: "cache/video_chunks/custom_hit.mp4"},
        },
    )
    assert dict_hit.status_code == 200
    assert dict_hit.json()["cached_chunks"] == 1
    assert (
        dict_hit.json()["render_plan"]["cache_hits"][0]["artifact_relpath"]
        == "cache/video_chunks/custom_hit.mp4"
    )

    # Hostile cache paths fail closed cleanly.
    bad_cache = client.post(
        "/api/video/export/plan",
        json={"cached_chunk_hashes": {first_hash: "/etc/passwd"}},
    )
    assert bad_cache.status_code == 400
    assert bad_cache.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    # Conflict code (`video_not_ready`) -> 409 and host-path leak scrubbed.
    monkeypatch.setattr(
        ve_routes,
        "plan_project_video_export",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            CodedValueError(f"Not ready: {tmp_path}/cam1.mp4", code="video_not_ready")
        ),
    )
    not_ready = client.post("/api/video/export/plan", json={"preset_id": "youtube_1080p"})
    assert not_ready.status_code == 409
    assert not_ready.headers["X-Sharecut-Error-Code"] == "video_not_ready"
    assert not_ready.json()["detail"] == "Request failed"


def test_social_clip_endpoint_plan_sidecar_and_path_scrubbing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(ve_svc, "probe_video_encoder_tier", lambda: HW_PROBE)
    workspace = tmp_path / "ep_social"
    proj_path = _save_project_fixture(workspace, with_video=True, captions_enabled=True)
    client = _make_client(served_project=proj_path)

    dry = client.post(
        "/api/video/export/social-clip",
        json={
            "clip_id": "hook_1",
            "start_sec": 5.0,
            "end_sec": 25.0,
            "preset_id": "social_vertical",
            "write_sidecar": False,
        },
    )
    assert dry.status_code == 200
    dry_data = dry.json()
    assert dry_data["clip_id"] == "hook_1"
    assert dry_data["video_relpath"] == "export/clips/hook_1.mp4"
    assert dry_data["sidecar_relpath"] == "export/clips/hook_1.json"
    assert dry_data["sidecar_written"] is False
    assert "sidecar_path" not in dry_data
    assert str(workspace) not in dry.text
    assert dry_data["plan"]["sidecar"]["captions_format"] == "burned_in"
    assert not (workspace / "export" / "clips" / "hook_1.json").exists()

    written = client.post(
        "/api/video/export/social-clip",
        json={
            "clip_id": "hook_2",
            "start_sec": 0.0,
            "end_sec": 30.0,
            "preset_id": "social_square",
            "write_sidecar": True,
        },
    )
    assert written.status_code == 200
    written_data = written.json()
    assert written_data["sidecar_written"] is True
    assert written_data["sidecar_relpath"] == "export/clips/hook_2.json"
    assert "sidecar_path" not in written_data
    assert str(workspace) not in written.text
    sidecar_file = workspace / "export" / "clips" / "hook_2.json"
    assert sidecar_file.is_file()
    assert json.loads(sidecar_file.read_text(encoding="utf-8")) == written_data["plan"]["sidecar"]

    # Invalid clip_id or out-of-range times -> 400 invalid_arguments.
    bad_id = client.post(
        "/api/video/export/social-clip",
        json={"clip_id": "../evil", "start_sec": 0.0, "end_sec": 10.0},
    )
    assert bad_id.status_code == 400
    assert bad_id.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    oob = client.post(
        "/api/video/export/social-clip",
        json={"clip_id": "hook_oob", "start_sec": 0.0, "end_sec": 500.0},
    )
    assert oob.status_code == 400
    assert oob.headers["X-Sharecut-Error-Code"] == "invalid_arguments"


def test_scrub_relpath_strips_host_prefixes_and_traversal(tmp_path: Path) -> None:
    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    inside = workspace / "export" / "handoff.otio"
    outside = tmp_path / "elsewhere" / "secret.mp4"

    assert ve_routes._scrub_relpath("", workspace) == ""
    assert ve_routes._scrub_relpath(str(inside), workspace) == "export/handoff.otio"
    assert ve_routes._scrub_relpath(str(outside), workspace) == "secret.mp4"
    assert ve_routes._scrub_relpath("C:\\Users\\alice\\evil.otio", workspace) == "evil.otio"
    assert ve_routes._scrub_relpath("~/secret.json", workspace) == "secret.json"
    assert ve_routes._scrub_relpath("../escape/clip.mp4", workspace) == "clip.mp4"
    assert ve_routes._scrub_relpath("export/clips/clip.mp4", workspace) == "export/clips/clip.mp4"


@pytest.mark.parametrize(
    ("method", "url", "raw_body"),
    [
        (
            "POST",
            "/api/video/export/handoff",
            json.dumps({"fmt": "aaf"}),
        ),
        (
            "POST",
            "/api/video/export/handoff",
            json.dumps({"fmt": "otio", "unexpected": 1}),
        ),
        (
            "POST",
            "/api/video/export/plan",
            json.dumps({"preset_id": "8k_ultra"}),
        ),
        (
            "POST",
            "/api/video/export/plan",
            json.dumps({"allow_hevc_hardware": "yes"}),
        ),
        (
            "POST",
            "/api/video/export/plan",
            json.dumps({"cached_chunk_hashes": [True]}),
        ),
        (
            "POST",
            "/api/video/export/social-clip",
            json.dumps({"clip_id": "", "start_sec": 0.0, "end_sec": 5.0}),
        ),
        (
            "POST",
            "/api/video/export/social-clip",
            json.dumps({"clip_id": "c1", "start_sec": True, "end_sec": 5.0}),
        ),
        (
            "POST",
            "/api/video/export/social-clip",
            '{"clip_id":"c1","start_sec":0.0,"end_sec":NaN}',
        ),
        (
            "POST",
            "/api/video/export/social-clip",
            json.dumps({"clip_id": "c1", "start_sec": 0.0, "end_sec": 5.0, "write_sidecar": 1}),
        ),
        (
            "POST",
            "/api/video/export/social-clip",
            json.dumps({"clip_id": "c1", "start_sec": 0.0, "end_sec": 5.0, "extra": "no"}),
        ),
        (
            "POST",
            "/api/video/export/render",
            json.dumps({"preset_id": "8k_ultra"}),
        ),
        (
            "POST",
            "/api/video/export/render",
            json.dumps({"allow_hevc_hardware": "yes"}),
        ),
        (
            "POST",
            "/api/video/export/render",
            json.dumps({"require_master_audio": True, "unexpected": 1}),
        ),
        (
            "POST",
            "/api/video/export/social-clip/render",
            json.dumps({"clip_id": "", "start_sec": 0.0, "end_sec": 5.0}),
        ),
        (
            "POST",
            "/api/video/export/social-clip/render",
            json.dumps({"clip_id": "c1", "start_sec": True, "end_sec": 5.0}),
        ),
        (
            "POST",
            "/api/video/export/social-clip/render",
            '{"clip_id":"c1","start_sec":0.0,"end_sec":NaN}',
        ),
        (
            "POST",
            "/api/video/export/social-clip/render",
            json.dumps({"clip_id": "c1", "start_sec": 0.0, "end_sec": 5.0, "burn_captions": 1}),
        ),
        (
            "POST",
            "/api/video/export/social-clip/render",
            json.dumps({"clip_id": "c1", "start_sec": 0.0, "end_sec": 5.0, "extra": "no"}),
        ),
    ],
)
def test_hostile_request_payloads_rejected_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, url: str, raw_body: str
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "ep_422", with_video=True)
    client = _make_client(served_project=proj_path)

    resp = client.request(
        method, url, content=raw_body, headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert resp.headers["X-Sharecut-Error-Code"] == "invalid_request"


def test_host_binding_authz_untrusted_session_and_project_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(ve_svc, "probe_video_encoder_tier", lambda: HW_PROBE)
    proj_a = _save_project_fixture(tmp_path / "ep_a", with_video=True)
    proj_b = _save_project_fixture(tmp_path / "ep_b", with_video=True)
    client = _make_client(served_project=proj_a)

    # Project pinning refuses another project's path across GET and POST routes.
    for method, url, payload in _ALL_ROUTE_SPECS:
        pinned = client.request(method, url, params={"path": str(proj_b)}, json=payload)
        assert pinned.status_code == 403, (method, url)
        assert pinned.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"

    # Evil Origin / Host / X-Sharecut-Relayed blocked across all 4 routes.
    for method, url, payload in _ALL_ROUTE_SPECS:
        evil_origin = client.request(
            method, url, json=payload, headers={"Origin": "https://evil.example"}
        )
        assert evil_origin.status_code == 403, (method, url)

        evil_host = client.request(method, url, json=payload, headers={"Host": "evil.example"})
        assert evil_host.status_code == 400, (method, url)

        relayed = client.request(method, url, json=payload, headers={"X-Sharecut-Relayed": "1"})
        assert relayed.status_code == 403, (method, url)
        assert relayed.headers["X-Sharecut-Error-Code"] == "authz_denied"

    # Strict host session token enforcement for remote peers.
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "host-secret-token")
    remote_client = TestClient(client.app, client=("203.0.113.10", 50000))

    no_tok = remote_client.post("/api/video/export/plan", json={"preset_id": "youtube_1080p"})
    assert no_tok.status_code == 403
    assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    guest_tok = remote_client.post(
        "/api/video/export/plan",
        json={"preset_id": "youtube_1080p"},
        headers={"X-Podcast-Token": "guest-share-token"},
    )
    assert guest_tok.status_code == 403
    assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    host_tok = remote_client.post(
        "/api/video/export/plan",
        json={"preset_id": "youtube_1080p"},
        headers={"X-Podcast-Token": "host-secret-token"},
    )
    assert host_tok.status_code == 200
    assert host_tok.json()["total_chunks"] == 3

    # Untrusted loopback requires an owner session cookie.
    untrusted_platform = type(
        "_Untrusted",
        (),
        {
            "loopback_is_trusted": False,
            "kernel": host_platform.current().kernel,
        },
    )()
    monkeypatch.setattr(host_platform, "current", lambda: untrusted_platform)
    untrusted_client = _make_client(served_project=proj_a)
    no_cookie = untrusted_client.get("/api/video/export/readiness")
    assert no_cookie.status_code == 403
    assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"
    no_cookie_render = untrusted_client.post(
        "/api/video/export/render", json={"preset_id": "youtube_1080p"}
    )
    assert no_cookie_render.status_code == 403
    assert no_cookie_render.headers["X-Sharecut-Error-Code"] == "authz_denied"


def test_render_routes_mocked_roundtrip_scrubbing_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_render_mock"
    proj_path = _save_project_fixture(workspace, with_video=True)
    client = _make_client(served_project=proj_path)

    captured_video_opts: list[Any] = []
    render = "podcast_mcp.services.media.video_render.VideoRenderService"
    for check in ("check_project_video", "check_project_social_clip"):
        monkeypatch.setattr(f"{render}.{check}", lambda *_a, **_kw: None)

    def _fake_render_video(
        _self: Any, _ws: Any, options: Any = None, **_kw: Any
    ) -> VideoRenderResult:
        captured_video_opts.append(options)
        return VideoRenderResult(
            preset_id="youtube_4k",
            output_relpath="export/custom.mp4",
            total_chunks=3,
            cache_hits=2,
            chunks_rendered=1,
            encoder_tier="hw",
            encoder_used="h264_videotoolbox",
            plan_digest="digest-video-123",
            bytes_written=4096,
            duration_sec=135.0,
            master_audio_muxed=True,
            warnings=("The picture is black.",),
        )

    monkeypatch.setattr(f"{render}.render_project_video", _fake_render_video)
    vid_resp = client.post(
        "/api/video/export/render",
        json={
            "preset_id": "youtube_4k",
            "output_path": "custom.mp4",
            "master_audio_path": "artifacts/mastered.wav",
            "cache_dir_rel": "cache/custom",
            "allow_hevc_hardware": True,
            "require_master_audio": False,
        },
    )
    vid_data = _finished_result(client, vid_resp)
    assert vid_resp.json()["job"]["kind"] == "video_export"
    assert len(captured_video_opts) == 1
    assert captured_video_opts[0].preset_id == "youtube_4k"
    assert captured_video_opts[0].output_path == "custom.mp4"
    assert captured_video_opts[0].cache_dir_rel == "cache/custom"
    assert captured_video_opts[0].allow_hevc_hardware is True
    assert captured_video_opts[0].require_master_audio is False
    assert vid_data == {
        "preset_id": "youtube_4k",
        "output_relpath": "export/custom.mp4",
        "total_chunks": 3,
        "cache_hits": 2,
        "chunks_rendered": 1,
        "encoder_tier": "hw",
        "encoder_used": "h264_videotoolbox",
        "plan_digest": "digest-video-123",
        "bytes_written": 4096,
        "duration_sec": 135.0,
        "master_audio_muxed": True,
        "warnings": ["The picture is black."],
    }

    captured_clip: list[tuple[str, float, float, Any]] = []

    def _fake_render_clip(
        _self: Any,
        _ws: Any,
        *,
        clip_id: str,
        start_sec: float,
        end_sec: float,
        options: Any = None,
        **_kw: Any,
    ) -> SocialClipRenderResult:
        captured_clip.append((clip_id, start_sec, end_sec, options))
        return SocialClipRenderResult(
            clip_id=clip_id,
            preset_id="social_square",
            video_relpath=f"export/clips/{clip_id}.mp4",
            sidecar_relpath=None,
            captions_burned_in=True,
            encoder_used="libopenh264",
            plan_digest="digest-clip-456",
            bytes_written=2048,
            duration_sec=10.0,
            master_audio_muxed=False,
            warnings=(),
        )

    monkeypatch.setattr(f"{render}.render_project_social_clip", _fake_render_clip)
    clip_resp = client.post(
        "/api/video/export/social-clip/render",
        json={
            "clip_id": "hook_99",
            "start_sec": 5.0,
            "end_sec": 15.0,
            "preset_id": "social_square",
            "burn_captions": True,
            "highlight_active_word": True,
            "write_sidecar": False,
            "require_master_audio": False,
            "allow_hevc_hardware": True,
        },
    )
    clip_result = _finished_result(client, clip_resp)
    assert captured_clip[0][0] == "hook_99"
    assert captured_clip[0][1] == 5.0
    assert captured_clip[0][2] == 15.0
    assert captured_clip[0][3].burn_captions is True
    assert captured_clip[0][3].highlight_active_word is True
    assert captured_clip[0][3].write_sidecar is False
    assert clip_result == {
        "clip_id": "hook_99",
        "preset_id": "social_square",
        "video_relpath": "export/clips/hook_99.mp4",
        "sidecar_relpath": None,
        "captions_burned_in": True,
        "encoder_used": "libopenh264",
        "plan_digest": "digest-clip-456",
        "bytes_written": 2048,
        "duration_sec": 10.0,
        "master_audio_muxed": False,
        "warnings": [],
    }

    # Error mapping & host path scrubbing across render routes.
    def _raise_missing(*_args: Any, **_kwargs: Any) -> Any:
        raise CodedValueError(f"Missing media under {workspace}/raw/cam1.mp4", code="missing_media")

    monkeypatch.setattr(f"{render}.check_project_video", _raise_missing)
    err_missing = client.post("/api/video/export/render", json={"preset_id": "youtube_1080p"})
    assert err_missing.status_code == 404
    assert err_missing.headers["X-Sharecut-Error-Code"] == "missing_media"
    assert err_missing.json()["detail"] == "Request failed"
    assert str(workspace) not in err_missing.text

    def _raise_bad_clip(*_args: Any, **_kwargs: Any) -> Any:
        raise CodedValueError("Clip end_sec must exceed start_sec.", code="invalid_arguments")

    monkeypatch.setattr(f"{render}.check_project_social_clip", _raise_bad_clip)
    err_range = client.post(
        "/api/video/export/social-clip/render",
        json={"clip_id": "hook_bad", "start_sec": 20.0, "end_sec": 10.0},
    )
    assert err_range.status_code == 400
    assert err_range.headers["X-Sharecut-Error-Code"] == "invalid_arguments"


def test_render_routes_live_ffmpeg_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_live_routes"
    proj_path = _save_project_fixture(workspace, with_video=True, with_master_audio=False)
    proj = EpisodeProject.model_validate_json(proj_path.read_text(encoding="utf-8"))
    proj.timeline.duration_sec = 0.5
    proj.sources[0].duration_sec = 0.5
    proj.sources[1].duration_sec = 0.5
    assert proj.sources[1].video is not None
    proj.sources[1].video.width = 320
    proj.sources[1].video.height = 240
    proj.sources[1].video.duration_sec = 0.5
    proj.timeline.tracks[0].media.duration_sec = 0.5
    proj.timeline.program.shots = [Shot(id="s1", start=0.0, end=0.5, cam="cam1")]
    proj.timeline.program.overlays = []
    save_project(proj, proj_path)

    raw_cam = workspace / "raw" / "video" / "cam1.mp4"
    master_wav = workspace / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:r=30:d=0.5",
            "-c:v",
            live_probe.encoder or "libopenh264",
            "-pix_fmt",
            "yuv420p",
            str(raw_cam),
        ],
        check=True,
        timeout=30,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.5",
            "-c:a",
            "pcm_s16le",
            str(master_wav),
        ],
        check=True,
        timeout=30,
    )

    client = _make_client(served_project=proj_path)
    first = client.post(
        "/api/video/export/render",
        json={"preset_id": "youtube_1080p", "output_path": "live_ep.mp4"},
    )
    first_data = _finished_result(client, first)
    assert first_data["output_relpath"] == "export/live_ep.mp4"
    assert first_data["total_chunks"] == 1
    assert first_data["chunks_rendered"] == 1
    assert first_data["cache_hits"] == 0
    assert first_data["bytes_written"] > 0
    assert first_data["master_audio_muxed"] is True
    assert (workspace / first_data["output_relpath"]).is_file()

    second = client.post(
        "/api/video/export/render",
        json={"preset_id": "youtube_1080p", "output_path": "live_ep.mp4"},
    )
    second_data = _finished_result(client, second)
    assert second_data["cache_hits"] == 1
    assert second_data["chunks_rendered"] == 0

    clip = client.post(
        "/api/video/export/social-clip/render",
        json={
            "clip_id": "live_clip",
            "start_sec": 0.0,
            "end_sec": 0.4,
            "preset_id": "social_vertical",
            "burn_captions": False,
            "write_sidecar": True,
        },
    )
    clip_data = _finished_result(client, clip)
    assert clip_data["clip_id"] == "live_clip"
    assert clip_data["bytes_written"] > 0
    assert clip_data["master_audio_muxed"] is True
    assert (workspace / clip_data["video_relpath"]).is_file()
    assert clip_data["sidecar_relpath"] is not None
    assert (workspace / clip_data["sidecar_relpath"]).is_file()


def test_a_busy_project_keeps_its_own_status_on_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = _make_client(served_project=_save_project_fixture(tmp_path / "ep", with_video=True))

    def busy(*_args: Any, **_kwargs: Any) -> None:
        raise WorkspaceQuiescingError

    monkeypatch.setattr(
        "podcast_mcp.services.media.video_render.VideoRenderService.check_project_video", busy
    )
    refused = client.post("/api/video/export/render", json={})

    assert refused.status_code == 503
    assert refused.headers["X-Sharecut-Error-Code"] == "project_busy"


def test_a_second_render_is_refused_while_one_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = _make_client(served_project=_save_project_fixture(tmp_path / "ep", with_video=True))
    reached, release = threading.Event(), threading.Event()

    def hold(*_args: Any, **_kwargs: Any) -> None:
        reached.set()
        release.wait(30)
        raise CodedValueError("Stopped by the test.", code="missing_media")

    service = "podcast_mcp.services.media.video_render.VideoRenderService"
    monkeypatch.setattr(f"{service}.check_project_video", lambda *_a, **_k: None)
    monkeypatch.setattr(f"{service}.render_project_video", hold)
    started = client.post("/api/video/export/render", json={})
    try:
        assert started.status_code == 200, started.text
        assert reached.wait(30)
        refused = client.post("/api/video/export/render", json={})
        assert refused.status_code == 409
        assert "still running" in refused.json()["detail"]
    finally:
        release.set()
    jobs = cast(FastAPI, client.app).state.jobs
    ended = jobs.wait(jobs.get_job(started.json()["job_id"]), timeout=30)
    assert ended.status == "error"

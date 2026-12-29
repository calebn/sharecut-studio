"""HTTP adapter tests for host-only ``GET /api/project/topology`` (#5839 Slice 1)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient
from tests.test_bleed_diagnose import _make_two_track_project
from tests.test_debleed_candidates import SR
from tests.test_track_topology import _scene

from podcast_mcp.gui.middleware_host_binding import path_requires_host_binding
from podcast_mcp.gui.server import create_app
from podcast_mcp.models.episode import EpisodeProject, load_project, save_project
from podcast_mcp.models.timeline import Clip, SourceRecording, Track, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TrackTopologyService
from podcast_mcp.util.coded_error import guest_message_for_code
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER
from podcast_mcp.util.redact import mentions_host_path


def _combined_project(tmp_path: Path, name: str = "ep") -> Path:
    tracks = _scene("combined", 0.0)
    proj_dir = tmp_path / name
    proj_dir.mkdir(parents=True, exist_ok=True)
    path = _make_two_track_project(proj_dir, tracks["guest"], tracks["host"], sample_rate=SR)
    return path


def test_topology_route_matches_service_report(tmp_path: Path) -> None:
    path = _combined_project(tmp_path)
    expected = TrackTopologyService(ProjectWorkspace.open(path)).report()

    client = TestClient(create_app())
    res = client.get("/api/project/topology", params={"path": str(path)})

    assert res.status_code == 200
    body = res.json()
    assert body == expected
    assert body["schema"] == "track_topology.v1"
    assert body["findings"][0]["kind"] == "combined_call_recording"
    assert body["findings"][0]["preview"]["track_id"] == "victim"


def test_topology_route_forwards_start_and_end_and_rejects_bad_bounds(tmp_path: Path) -> None:
    path = _combined_project(tmp_path)
    client = TestClient(create_app())

    bounded = client.get(
        "/api/project/topology",
        params={"path": str(path), "start": 0.0, "end": 20.0},
    )
    assert bounded.status_code == 200
    assert bounded.json()["window"] == {
        "clock": "timeline",
        "start": 0.0,
        "end": 20.0,
        "truncated": False,
    }

    bad = client.get(
        "/api/project/topology",
        params={"path": str(path), "start": -1.0, "end": 10.0},
    )
    assert bad.status_code == 400
    assert bad.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    inverted = client.get(
        "/api/project/topology",
        params={"path": str(path), "start": 10.0, "end": 5.0},
    )
    assert inverted.status_code == 400
    assert inverted.headers["X-Sharecut-Error-Code"] == "invalid_arguments"


@pytest.mark.parametrize("bad_param", ["inf", "-inf", "nan"])
def test_topology_route_rejects_non_finite_bounds_even_on_single_track(
    tmp_path: Path, bad_param: str
) -> None:
    proj_dir = tmp_path / "single-bad-bounds"
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = EpisodeProject.create("Single", str(proj_dir))
    project.timeline.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE)]
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0)
    ]
    proj_path = proj_dir / "episode.sharecut"
    save_project(project, proj_path)

    client = TestClient(create_app())
    for key in ("start", "end"):
        res = client.get("/api/project/topology", params={"path": str(proj_path), key: bad_param})
        assert res.status_code == 400
        assert res.headers["X-Sharecut-Error-Code"] == "invalid_arguments"


def test_topology_route_returns_empty_report_for_single_track(tmp_path: Path) -> None:
    proj_dir = tmp_path / "single"
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = EpisodeProject.create("Single", str(proj_dir))
    project.timeline.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE)]
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0)
    ]
    proj_path = proj_dir / "episode.sharecut"
    save_project(project, proj_path)

    client = TestClient(create_app())
    res = client.get("/api/project/topology", params={"path": str(proj_path)})
    assert res.status_code == 200
    assert res.json()["pairs"] == []
    assert res.json()["findings"] == []
    assert res.json()["summary"] == {"pair_count": 0, "finding_count": 0}


def test_topology_route_maps_missing_media_and_decode_errors_without_path_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _combined_project(tmp_path)
    (path.parent / "raw" / "victim.wav").unlink()

    client = TestClient(create_app())
    res = client.get("/api/project/topology", params={"path": str(path)})
    assert res.status_code in (400, 404)
    assert res.headers["X-Sharecut-Error-Code"] == "missing_media"
    assert "victim.wav is missing" in res.json()["detail"]
    assert str(tmp_path) not in res.text
    assert not mentions_host_path(res.json()["detail"])

    # Missing source_id file exercises FileNotFoundError -> 404 audio_file_missing cleanly.
    proj_missing = _combined_project(tmp_path, "missing-source")
    loaded = load_project(proj_missing)
    loaded.sources.append(
        SourceRecording(id="missing_source_id", path="raw/missing.wav", duration_sec=26.0)
    )
    loaded.timeline.clips[0].source_id = "missing_source_id"
    save_project(loaded, proj_missing)
    not_found = client.get("/api/project/topology", params={"path": str(proj_missing)})
    assert not_found.status_code == 404
    assert not_found.headers["X-Sharecut-Error-Code"] == "audio_file_missing"
    assert not_found.json() == {"detail": "Audio file is missing."}

    # Corrupt/undecodable audio (CalledProcessError / SPAWN_ERRORS) -> 400 invalid_audio, no paths.
    proj_corrupt = _combined_project(tmp_path, "corrupt")

    def boom(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise CalledProcessError(1, ["ffmpeg", "-i", str(tmp_path / "secret.wav")], b"", b"boom")

    monkeypatch.setattr(TrackTopologyService, "report", boom)
    corrupt = client.get("/api/project/topology", params={"path": str(proj_corrupt)})
    assert corrupt.status_code == 400
    assert corrupt.headers["X-Sharecut-Error-Code"] == "invalid_audio"
    assert corrupt.json() == {"detail": "Audio could not be decoded."}

    # ValueError carrying a host path is scrubbed cleanly.
    def bad_path_value(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise ValueError(f"no audio decoded from {tmp_path / 'secret.wav'}")

    monkeypatch.setattr(TrackTopologyService, "report", bad_path_value)
    scrubbed = client.get("/api/project/topology", params={"path": str(proj_corrupt)})
    assert scrubbed.status_code == 400
    assert scrubbed.headers["X-Sharecut-Error-Code"] == "topology_invalid"
    assert scrubbed.json() == {"detail": "Audio could not be decoded."}


def test_topology_route_enforces_host_isolation_and_project_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert path_requires_host_binding("/api/project/topology")

    path = _combined_project(tmp_path, "one")
    other = _combined_project(tmp_path, "two")

    monkeypatch.setenv("PODCAST_EXTENSIONS", "collaboration")
    app = create_app(served_project=path)
    topology_paths = [p for p in app.openapi()["paths"] if "topology" in p]
    assert topology_paths == ["/api/project/topology"]

    client = TestClient(app, client=("127.0.0.1", 50000))
    relayed = client.get(
        "/api/project/topology",
        params={"path": str(path)},
        headers={RELAYED_REQUEST_HEADER: "1"},
    )
    assert relayed.status_code == 403
    assert relayed.headers["X-Sharecut-Error-Code"] == "authz_denied"
    assert relayed.json() == {"detail": guest_message_for_code("authz_denied")}

    mismatch = client.get("/api/project/topology", params={"path": str(other)})
    assert mismatch.status_code == 403
    assert mismatch.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"


def test_topology_finding_preview_streams_through_existing_audio_route(tmp_path: Path) -> None:
    path = _combined_project(tmp_path)
    client = TestClient(create_app())

    res = client.get("/api/project/topology", params={"path": str(path)})
    assert res.status_code == 200
    preview = res.json()["findings"][0]["preview"]

    audio = client.get(
        "/api/audio",
        params={"path": str(path), "kind": "raw", "track_id": preview["track_id"]},
    )
    assert audio.status_code == 200
    assert audio.headers["content-type"].startswith("audio/")

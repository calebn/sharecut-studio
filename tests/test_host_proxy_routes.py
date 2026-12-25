"""Host proxy manifest and chunk routes (#5713): the share's chunks, read by project path."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import host_proxy
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import MediaAsset, ProcessingChain, ProcessingEffect, Track, TrackRole
from podcast_mcp.models.episode import ProjectUnreadableError
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewService, ShareService
from podcast_mcp.services.media import proxy_media as pm
from podcast_mcp.util.hashing import sha256_file

CODE = "X-Sharecut-Error-Code"


@pytest.fixture
def project(minimal_project, monkeypatch):
    monkeypatch.setattr(pm, "load_object_store_config", lambda config_path=None: None)

    def encode(_engine, wav, output, start, duration, **_kwargs):
        output.write_bytes(f"{sha256_file(wav)}:{start}:{duration}".encode())

    monkeypatch.setattr(pm, "_encode_chunk", encode)
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    return minimal_project


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _manifest(client, project, **params):
    return client.get("/api/proxy/manifest", params={"path": str(project), **params})


def _rechain(project, frequency):
    ws = ProjectWorkspace.open(project)
    with write_grant(WriteGrantKind.DISPATCHER), ws.transaction():
        ws.project.processing_chains = [
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="highpass", params={"frequency": frequency})],
            )
        ]
        ws.save()


def test_host_manifest_points_at_host_chunks_by_project_path(client, project):
    res = _manifest(client, project)
    assert res.status_code == 200, res.text
    entry = res.json()["tracks"]["host"]
    assert entry["chunk_count"] == len(entry["urls"]) >= 1
    url = entry["urls"][0]
    assert url.startswith(f"/api/proxy/host/{entry['hash']}/0?path=")
    chunk = client.get(url)
    assert chunk.status_code == 200
    assert chunk.headers["content-type"].startswith("audio/mpeg")
    assert chunk.headers["accept-ranges"] == "bytes"
    # The hash in the URL names the bytes, so the browser may keep the chunk.
    assert chunk.headers["cache-control"] == "private, max-age=31536000, immutable"
    part = client.get(url, headers={"Range": "bytes=0-3"})
    assert part.status_code == 206
    assert part.content == chunk.content[:4]


@pytest.mark.usefixtures("live_review_view")
def test_host_and_guest_read_the_same_generation_and_guest_urls_are_unchanged(
    client, project, sample_wav
):
    ws = ProjectWorkspace.open(project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        version = ReviewService(ws).publish(label="Host and guest")
        share = ShareService(ws).create(
            review_version_id=version["id"], capabilities=["play", "view"]
        )
    token = share["token"]
    host = _manifest(client, project).json()
    guest = client.get(f"/api/review/{token}/daw/proxy/manifest")
    assert guest.status_code == 200, guest.text
    guest_body = guest.json()
    # The host body says which variant it lists; the guest body is unchanged.
    assert host.pop("mode") == "edited"
    assert "mode" not in guest_body

    def shape(body):
        def geometry(descriptor):
            return {
                k: v for k, v in descriptor.items() if k not in {"hash", "chunk_hashes", "urls"}
            }

        return {
            "project_basis": body["project_basis"],
            "tracks": {k: geometry(v) for k, v in body["tracks"].items()},
            "occurrences": {
                k: {**v, "artifactId": geometry(body["artifacts"][v["artifactId"]])}
                for k, v in body["occurrences"].items()
            },
        }

    assert shape(host) == shape(guest_body)
    entry = guest_body["tracks"]["host"]
    assert entry["urls"] == [
        f"/api/review/{token}/daw/proxy/host/{chunk}/{i}"
        for i, chunk in enumerate(entry["chunk_hashes"])
    ]
    assert (
        client.get(entry["urls"][0]).content
        == client.get(host["tracks"]["host"]["urls"][0]).content
    )


def test_a_hash_from_an_edit_the_project_moved_past_is_refused(client, project):
    stale = _manifest(client, project).json()["tracks"]["host"]["urls"][0]
    for frequency in (100, 200):
        _rechain(project, frequency)
        assert _manifest(client, project).status_code == 200
    res = client.get(stale)
    assert res.status_code == 404  # as the guest route answers it
    assert res.headers[CODE] == "proxy_generation_unavailable"


@pytest.mark.parametrize(
    ("track", "hash_", "index"),
    [("host", "nothex", 0), ("nobody", "a" * 64, 0), ("host", None, 99)],
)
def test_unknown_chunks_are_coded_404(client, project, track, hash_, index):
    entry = _manifest(client, project).json()["tracks"]["host"]
    res = client.get(
        f"/api/proxy/{track}/{hash_ or entry['hash']}/{index}", params={"path": str(project)}
    )
    assert res.status_code == 404
    assert res.headers[CODE] == "proxy_not_found"


def test_errors_the_app_handles_keep_their_own_answer(client, project, monkeypatch):
    def unreadable(_ws):
        raise ProjectUnreadableError("The project file is damaged and could not be read.")

    monkeypatch.setattr(host_proxy, "ensure_proxy_manifest", unreadable)
    res = _manifest(client, project)
    assert res.status_code == 500
    assert res.headers[CODE] == "project_unreadable"
    assert res.headers["cache-control"] == "no-store"


def test_an_unknown_mode_is_refused(client, project):
    assert _manifest(client, project, mode="raw").status_code == 422


def test_host_proxy_routes_refuse_a_foreign_origin(client, project):
    res = client.get(
        "/api/proxy/manifest",
        params={"path": str(project)},
        headers={"Origin": "https://evil.example"},
    )
    assert res.status_code == 403

"""The host's Original proxy variant (#5713): raw recordings, the edit kept."""

from __future__ import annotations

import re
import shutil
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
)
from podcast_mcp.models.timeline import ClipBleedRestore, SourceRecording, SourceSpan
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewService, ShareService
from podcast_mcp.services.media import proxy_media as pm
from podcast_mcp.services.media import proxy_original as po
from podcast_mcp.services.media import proxy_variants as pv
from podcast_mcp.util.hashing import sha256_file

CODE = "X-Sharecut-Error-Code"
IMMUTABLE = "private, max-age=31536000, immutable"
HEX64 = re.compile(r"[0-9a-f]{64}")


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


def _manifest(client, project, mode="original"):
    res = client.get("/api/proxy/manifest", params={"path": str(project), "mode": mode})
    assert res.status_code == 200, res.text
    return res.json()


def _root(project):
    return ProjectWorkspace.open(project).project.artifacts_dir() / "proxy-original"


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


def _replace_media(project, wav):
    (project.parent / "raw/host.wav").write_bytes(wav.read_bytes())


def test_original_manifest_points_at_original_chunks_that_play(client, project):
    saved = project.read_bytes()
    body = _manifest(client, project)
    # Building the variant records nothing in the project file.
    assert project.read_bytes() == saved
    assert body["mode"] == "original"
    assert body["artifacts"] == {} and body["occurrences"] == {}
    edited = _manifest(client, project, mode="edited")
    assert edited["mode"] == "edited"
    # The same basis, so the client's freshness check matches either variant.
    for key in ("render_hashes", "clips"):
        assert body["project_basis"][key] == edited["project_basis"][key]
    assert body["revision"] != edited["revision"]
    entry = body["tracks"]["host"]
    assert HEX64.fullmatch(entry["hash"])
    assert entry["hash"] != edited["tracks"]["host"]["hash"]
    assert entry["chunk_count"] == len(entry["urls"]) >= 1
    url = entry["urls"][0]
    assert url.startswith(f"/api/proxy/original/host/{entry['hash']}/0?path=")
    chunk = client.get(url)
    assert chunk.status_code == 200
    assert chunk.headers["content-type"].startswith("audio/mpeg")
    assert chunk.headers["accept-ranges"] == "bytes"
    assert chunk.headers["cache-control"] == IMMUTABLE
    part = client.get(url, headers={"Range": "bytes=0-3"})
    assert part.status_code == 206
    assert part.content == chunk.content[:4]
    directory = _root(project) / entry["hash"]
    assert sorted(p.name for p in directory.iterdir()) == ["00000.mp3", "descriptor.json"]


def test_editing_the_chain_moves_the_edited_hash_but_not_the_original(client, project):
    edited = _manifest(client, project, mode="edited")["tracks"]["host"]["hash"]
    original = _manifest(client, project)["tracks"]["host"]
    _rechain(project, 120)
    assert _manifest(client, project, mode="edited")["tracks"]["host"]["hash"] != edited
    again = _manifest(client, project)["tracks"]["host"]
    assert again["hash"] == original["hash"]
    assert client.get(original["urls"][0]).status_code == 200


def test_replacing_the_media_moves_the_original_hash_and_retires_the_old_one(
    client, project, ten_second_silence_wav
):
    old = _manifest(client, project)["tracks"]["host"]
    _replace_media(project, ten_second_silence_wav)
    new = _manifest(client, project)["tracks"]["host"]
    assert new["hash"] != old["hash"]
    assert client.get(new["urls"][0]).status_code == 200
    stale = client.get(old["urls"][0])
    assert stale.status_code == 404
    assert stale.headers[CODE] == "proxy_generation_unavailable"
    # Only the current recording's directory is kept.
    assert sorted(p.name for p in _root(project).iterdir()) == [new["hash"]]


def test_another_source_binds_through_occurrences_and_restored_clips_play_the_lane(
    client, project, ten_second_silence_wav
):
    workspace = project.parent
    (workspace / "raw/take.wav").write_bytes(ten_second_silence_wav.read_bytes())
    ws = ProjectWorkspace.open(project)
    ws.project.sources = [SourceRecording(id="take", path="raw/take.wav")]
    ws.project.clips = [
        Clip(
            id="other",
            track_id="host",
            source_id="take",
            source_start=0,
            source_end=1,
            timeline_start=0,
        ),
        Clip(
            id="restored",
            track_id="host",
            source_start=0.2,
            source_end=1.4,
            timeline_start=3,
            bleed_restore=ClipBleedRestore(
                source_sha256=sha256_file(workspace / "raw/host.wav"),
                regions=[SourceSpan(start_s=0.4, end_s=0.8)],
            ),
        ),
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    body = _manifest(client, project)
    binding = body["occurrences"]["other"]
    assert binding["outputTrackId"] == "host"
    assert binding["bakesMutes"] is False
    artifact = body["artifacts"][binding["artifactId"]]
    assert artifact["hash"] == binding["artifactId"] != body["tracks"]["host"]["hash"]
    assert artifact["urls"][0].startswith(f"/api/proxy/original/host/{artifact['hash']}/0?")
    take = client.get(artifact["urls"][0])
    lane = client.get(body["tracks"]["host"]["urls"][0])
    assert take.status_code == lane.status_code == 200
    assert take.content != lane.content
    # Restore is bypassed: the restored clip plays the raw lane, unbound.
    assert "restored" not in body["occurrences"]
    assert "restored" in _manifest(client, project, mode="edited")["occurrences"]
    assert set(body["project_basis"]["clips"]) == {"other", "restored"}


def test_the_edited_sweep_leaves_current_originals_alone(client, project):
    original = _manifest(client, project)["tracks"]["host"]
    directory = _root(project) / original["hash"]
    for frequency in (100, 200, 300):
        _rechain(project, frequency)
        _manifest(client, project, mode="edited")
    pv._sweep_evicted(ProjectWorkspace.open(project))
    assert directory.is_dir()
    assert client.get(original["urls"][0]).status_code == 200


def test_a_leftover_build_and_a_stale_directory_are_removed(client, project):
    root = _root(project)
    root.mkdir(parents=True)
    stale = root / ("e" * 64)
    stale.mkdir()
    (stale / "00000.mp3").write_bytes(b"old")
    leftover = root / ".proxy-original-build-x"
    leftover.mkdir()
    (leftover / "00000.mp3").write_bytes(b"half")
    current = _manifest(client, project)["tracks"]["host"]["hash"]
    assert sorted(p.name for p in root.iterdir()) == [current]


@pytest.mark.usefixtures("live_review_view")
def test_the_guest_manifest_body_has_no_mode(client, project, sample_wav):
    ws = ProjectWorkspace.open(project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        version = ReviewService(ws).publish(label="Guest body")
        share = ShareService(ws).create(
            review_version_id=version["id"], capabilities=["play", "view"]
        )
    _manifest(client, project)
    guest = client.get(f"/api/review/{share['token']}/daw/proxy/manifest")
    assert guest.status_code == 200, guest.text
    body = guest.json()
    assert "mode" not in body
    host = _manifest(client, project, mode="edited")
    assert host.pop("mode") == "edited"
    assert body["project_basis"] == host["project_basis"]
    for field in ("chunk_sec", "overlap_ms", "chunk_count", "duration_sec"):
        assert body["tracks"]["host"][field] == host["tracks"]["host"][field]


@pytest.mark.parametrize(
    ("track", "hash_", "index"),
    [("host", "nothex", 0), ("host", "a" * 16, 0), ("nobody", "a" * 64, 0), ("host", None, 99)],
)
def test_unknown_chunks_are_coded_404(client, project, track, hash_, index):
    entry = _manifest(client, project)["tracks"]["host"]
    res = client.get(
        f"/api/proxy/original/{track}/{hash_ or entry['hash']}/{index}",
        params={"path": str(project)},
    )
    assert res.status_code == 404
    assert res.headers[CODE] == "proxy_not_found"


def test_a_hash_the_track_does_not_read_is_unavailable(client, project):
    _manifest(client, project)
    res = client.get("/api/proxy/original/host/" + "a" * 64 + "/0", params={"path": str(project)})
    assert res.status_code == 404
    assert res.headers[CODE] == "proxy_generation_unavailable"


@pytest.mark.parametrize("damage", ["tamper", "sweep"])
def test_a_damaged_or_swept_current_hash_asks_for_a_refetch_that_rebuilds_it(
    client, project, damage
):
    entry = _manifest(client, project)["tracks"]["host"]
    directory = _root(project) / entry["hash"]
    good = (directory / "00000.mp3").read_bytes()
    if damage == "tamper":
        (directory / "00000.mp3").write_bytes(b"tampered")
    else:
        shutil.rmtree(directory)
    res = client.get(entry["urls"][0])
    # The hash is still current, so the client refetches the manifest, which rebuilds it.
    assert res.status_code == 404
    assert res.headers[CODE] == "proxy_generation_unavailable"
    again = _manifest(client, project)["tracks"]["host"]
    assert again["hash"] == entry["hash"]
    assert client.get(again["urls"][0]).content == good


def test_a_recording_on_two_lanes_shares_one_directory(client, project):
    ws = ProjectWorkspace.open(project)
    with write_grant(WriteGrantKind.DISPATCHER), ws.transaction():
        host = ws.project.track_by_id("host")
        ws.project.tracks.append(
            Track(id="guest", label="Guest", role=TrackRole.DIALOGUE, media=host.media.model_copy())
        )
        ws.save()
    tracks = _manifest(client, project)["tracks"]
    assert tracks["host"]["hash"] == tracks["guest"]["hash"]
    assert [p.name for p in _root(project).iterdir()] == [tracks["host"]["hash"]]
    for tid in ("host", "guest"):
        assert tracks[tid]["urls"][0].startswith(f"/api/proxy/original/{tid}/")
        assert client.get(tracks[tid]["urls"][0]).status_code == 200


def test_a_hash_one_lane_drops_stays_while_another_reads_it(
    client, project, ten_second_silence_wav
):
    ws = ProjectWorkspace.open(project)
    with write_grant(WriteGrantKind.DISPATCHER), ws.transaction():
        guest = ws.project.track_by_id("host").media.model_copy()
        ws.project.tracks.append(
            Track(id="guest", label="Guest", role=TrackRole.DIALOGUE, media=guest)
        )
        ws.save()
    shared = _manifest(client, project)["tracks"]["guest"]
    (project.parent / "raw/guest.wav").write_bytes((project.parent / "raw/host.wav").read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER), ws.transaction():
        ws.project.track_by_id("guest").media.path = "raw/guest.wav"
        ws.save()
    _replace_media(project, ten_second_silence_wav)
    tracks = _manifest(client, project)["tracks"]
    assert tracks["guest"]["hash"] == shared["hash"] != tracks["host"]["hash"]
    assert sorted(p.name for p in _root(project).iterdir()) == sorted(
        [tracks["host"]["hash"], shared["hash"]]
    )
    assert client.get(shared["urls"][0]).status_code == 200


def test_an_eviction_left_behind_does_not_block_a_rebuild(client, project):
    entry = _manifest(client, project)["tracks"]["host"]
    directory = _root(project) / entry["hash"]
    leftover = _root(project) / f".proxy-original-evicted-{entry['hash']}"
    leftover.mkdir()
    (leftover / ".DS_Store").write_bytes(b"x")
    (directory / "00000.mp3").write_bytes(b"tampered")
    assert client.get(entry["urls"][0]).headers[CODE] == "proxy_generation_unavailable"
    again = _manifest(client, project)["tracks"]["host"]
    assert client.get(again["urls"][0]).status_code == 200


def test_the_digest_cache_is_skipped_off_posix(project, monkeypatch):
    recording = ProjectWorkspace.open(project).project.workspace_path() / "raw" / "host.wav"
    calls = []
    real = po.sha256_file

    def counted(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(po, "sha256_file", counted)
    po._DIGESTS.clear()
    for posix, expected in ((True, 1), (False, 3)):
        monkeypatch.setattr(
            po.host_platform, "current", lambda posix=posix: SimpleNamespace(is_posix=posix)
        )
        calls.clear()
        po._DIGESTS.clear()
        for _ in range(3):
            po._file_digest(recording)
        assert len(calls) == expected
        # The chunk route's currency check never rehashes an unchanged recording.
        calls.clear()
        po._DIGESTS.clear()
        for _ in range(3):
            po._file_digest(recording, trust_stamp=True)
        assert len(calls) == 1

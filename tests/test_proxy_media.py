"""Host proxy media: FX source-clock chunks + object storage upload."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.play_audit import proxy_render_hash
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackProxy,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.timeline import SegmentRef, SourceRecording
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.proxy_media import (
    chunk_count_for,
    chunk_window,
    delete_all_proxies_if_unused,
    delete_proxy_objects_if_unused,
    ensure_and_upload_all_proxies,
    ensure_track_proxy,
    local_proxy_chunk_path,
    presigned_proxy_urls,
    proxy_chunk_key,
    proxy_dir,
    proxy_object_prefix,
    upload_track_proxy_to_object_store,
)
from podcast_mcp.util.object_store import ObjectStoreConfig
from podcast_mcp.util.workspace_admission import StaleWorkspaceError


def _seed_track(minimal_project) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    if not any(t.id == "host" for t in proj.tracks):
        proj.tracks.append(
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
            )
        )
        save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def test_chunk_window_math():
    start0, dur0 = chunk_window(0, 125.0, chunk_sec=60.0, overlap_ms=200)
    assert start0 == 0.0
    assert dur0 == pytest.approx(60.2)
    start1, dur1 = chunk_window(1, 125.0, chunk_sec=60.0, overlap_ms=200)
    assert start1 == pytest.approx(59.8)
    assert dur1 == pytest.approx(60.4)
    start2, dur2 = chunk_window(2, 125.0, chunk_sec=60.0, overlap_ms=200)
    assert start2 == pytest.approx(119.8)
    assert start2 + dur2 == pytest.approx(125.0)


def test_chunk_count_for():
    assert chunk_count_for(0.0) == 1
    assert chunk_count_for(30.0) == 1
    assert chunk_count_for(60.0) == 1
    assert chunk_count_for(60.1) == 2
    assert chunk_count_for(125.0) == 3


def test_proxy_render_hash_stable_across_edits(minimal_project):
    ws = _seed_track(minimal_project)
    track_id = "host"
    h1 = proxy_render_hash(ws.project, track_id, defaults=load_defaults())

    def mutate(p):
        p.edit_decisions.append(
            EditDecision(
                id="e1",
                type=EditDecisionType.REMOVE,
                start=0.1,
                end=0.2,
                track_id=track_id,
                applied=True,
            )
        )
        return {}

    ws.mutate("before", "after", mutate)
    assert proxy_render_hash(ws.project, track_id, defaults=load_defaults()) == h1


def test_proxy_render_hash_changes_with_chain(minimal_project):
    ws = _seed_track(minimal_project)
    track_id = "host"
    h1 = proxy_render_hash(ws.project, track_id, defaults=load_defaults())

    def mutate(p):
        p.processing_chains.append(
            ProcessingChain(
                track_id=track_id,
                effects=[
                    ProcessingEffect(effect="highpass", params={"frequency": 100}, bypass=False)
                ],
            )
        )
        return {}

    ws.mutate("before chain", "after chain", mutate)
    assert proxy_render_hash(ws.project, track_id, defaults=load_defaults()) != h1


def test_ensure_track_proxy_creates_chunks(minimal_project, monkeypatch):
    import podcast_mcp.services.media.proxy_media as pm

    monkeypatch.setattr(pm, "CHUNK_SEC", 0.5)
    ws = _seed_track(minimal_project)
    track_id = "host"
    proxy = ensure_track_proxy(ws, track_id)
    assert proxy.chunk_count >= 1
    out = proxy_dir(ws, track_id, proxy.hash)
    files = sorted(out.glob("*.mp3"))
    assert len(files) == proxy.chunk_count
    again = ensure_track_proxy(ws, track_id)
    assert again.hash == proxy.hash
    from podcast_mcp.services.media.proxy_variants import ensure_proxy_manifest

    ensure_proxy_manifest(ws)
    assert local_proxy_chunk_path(ws, track_id, 0, expected_hash=proxy.hash).is_file()


def test_upload_and_presign_proxy(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    track_id = "host"
    fake = MagicMock()
    fake.upload_fileobj = MagicMock()
    fake.presigned_get_url = MagicMock(
        side_effect=lambda key, expires_in: f"https://cdn.test/{key}?e={expires_in}"
    )
    fake.delete_object = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    prefix = upload_track_proxy_to_object_store(ws, track_id, object_store=cfg)
    assert prefix == proxy_object_prefix(track_id, ws.project.track_by_id(track_id).proxy.hash)
    assert fake.upload_fileobj.called
    urls = presigned_proxy_urls(ws.project, track_id, object_store=cfg)
    assert urls is not None
    assert len(urls) == ws.project.track_by_id(track_id).proxy.chunk_count
    fake.upload_fileobj.reset_mock()
    upload_track_proxy_to_object_store(ws, track_id, object_store=cfg)
    assert not fake.upload_fileobj.called


def test_proxy_upload_reads_pinned_chunk_after_path_swap(minimal_project, monkeypatch):
    import podcast_mcp.services.media.proxy_media as proxy_media

    ws = _seed_track(minimal_project)
    proxy = ensure_track_proxy(ws, "host")
    chunk = proxy_dir(ws, "host", proxy.hash) / "00000.mp3"
    original = chunk.read_bytes()
    real_open = proxy_media.open_pinned_media

    def swap_after_open(path):
        source = real_open(path)
        if path == chunk:
            chunk.rename(chunk.with_suffix(".old"))
            chunk.symlink_to(chunk.with_suffix(".old"))
        return source

    uploaded = []
    fake = MagicMock()
    fake.upload_fileobj.side_effect = lambda source, _key: uploaded.append(source.read())
    monkeypatch.setattr(proxy_media, "ensure_track_proxy", lambda _ws, _tid: proxy)
    monkeypatch.setattr(proxy_media, "open_pinned_media", swap_after_open)
    upload_track_proxy_to_object_store(ws, "host", object_store=fake)
    assert uploaded[0] == original
    assert not fake.upload_file.called


def test_proxy_upload_reads_chunks_on_pinned_media_fallback(minimal_project, monkeypatch, request):
    import podcast_mcp.services.media.proxy_media as proxy_media

    ws = _seed_track(minimal_project)
    proxy = ensure_track_proxy(ws, "host")
    chunks = [proxy_dir(ws, "host", proxy.hash) / f"{i:05d}.mp3" for i in range(proxy.chunk_count)]
    request.getfixturevalue("pinned_media_fallback")
    uploaded = []
    fake = MagicMock()
    fake.upload_fileobj.side_effect = lambda source, _key: uploaded.append(source.read())
    monkeypatch.setattr(proxy_media, "ensure_track_proxy", lambda _ws, _tid: proxy)
    upload_track_proxy_to_object_store(ws, "host", object_store=fake)
    assert uploaded == [chunk.read_bytes() for chunk in chunks]


def test_stale_upload_refuses_before_sending_proxy_chunks(minimal_project, monkeypatch):
    import podcast_mcp.services.media.proxy_media as proxy_media

    ws = _seed_track(minimal_project)
    proxy = ensure_track_proxy(ws, "host")
    ProjectWorkspace.create(ws.project.workspace_path(), name="replacement")
    fake = MagicMock()
    monkeypatch.setattr(proxy_media, "ensure_track_proxy", lambda _ws, _tid: proxy)

    with pytest.raises(StaleWorkspaceError):
        upload_track_proxy_to_object_store(ws, "host", object_store=fake)
    fake.upload_fileobj.assert_not_called()


def test_delete_proxy_when_no_shares(minimal_project, monkeypatch, tmp_workspace):
    ws = _seed_track(minimal_project)
    track_id = "host"
    fake = MagicMock()
    fake.upload_fileobj = MagicMock()
    fake.presigned_get_url = MagicMock(return_value="https://x")
    fake.delete_object = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    upload_track_proxy_to_object_store(ws, track_id, object_store=cfg)
    assert delete_proxy_objects_if_unused(ws, track_id, object_store=cfg) is True
    assert fake.delete_object.called
    t = ws.project.track_by_id(track_id)
    assert t.proxy.object_store_prefix is None


def test_proxy_chunk_key_format():
    assert proxy_chunk_key("host", "abc123", 3) == "proxy/host/abc123/00003.mp3"


def test_proxy_publication_removes_unreferenced_old_directories(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    first = ensure_track_proxy(ws, "host")
    old = proxy_dir(ws, "host", first.hash)
    ws.project.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"frequency": 100})],
        )
    ]
    ws.save()
    second = ensure_track_proxy(ws, "host")
    assert second.hash != first.hash
    assert not old.exists()
    assert proxy_dir(ws, "host", second.hash).is_dir()


def test_upload_no_object_store_config(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    assert upload_track_proxy_to_object_store(ws, "host") is None
    assert presigned_proxy_urls(ws.project, "host") is None


def test_presign_requires_prefix(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    ensure_track_proxy(ws, "host")
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    assert presigned_proxy_urls(ws.project, "host", object_store=cfg) is None


def test_presign_no_client_after_prefix(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    ensure_track_proxy(ws, "host")

    def mutate(p):
        t = p.track_by_id("host")
        assert t and t.proxy
        t.proxy.object_store_prefix = "proxy/host/h/"
        t.proxy.object_store_uploaded_at = "2020-01-01T00:00:00+00:00"
        return {}

    ws.mutate("before", "after", mutate)
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    assert presigned_proxy_urls(ws.project, "host") is None


def test_upload_missing_chunk_raises(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    proxy = ensure_track_proxy(ws, "host")
    out = proxy_dir(ws, "host", proxy.hash)
    for f in out.glob("*.mp3"):
        f.unlink()
    # Avoid re-render; exercise the missing-file branch inside upload.
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ensure_track_proxy",
        lambda _ws, _tid: proxy,
    )
    fake = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    with pytest.raises(FileNotFoundError, match="missing proxy chunk"):
        upload_track_proxy_to_object_store(ws, "host", object_store=cfg)


def test_delete_skips_when_active_share(minimal_project, monkeypatch, tmp_workspace, sample_wav):
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    ws = _seed_track(minimal_project)
    art = ws.project.artifacts_dir()
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    ver = ReviewService(ws).publish(label="Proxy")
    ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["view", "play"],
    )
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    ensure_track_proxy(ws, "host")

    def mutate(p):
        t = p.track_by_id("host")
        assert t and t.proxy
        t.proxy.object_store_prefix = "proxy/host/h/"
        t.proxy.object_store_uploaded_at = "2020-01-01T00:00:00+00:00"
        return {}

    ws.mutate("before", "after", mutate)
    fake = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    assert delete_proxy_objects_if_unused(ws, "host", object_store=cfg) is False
    assert not fake.delete_object.called


def test_delete_no_prefix_or_client(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    ensure_track_proxy(ws, "host")
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    assert delete_proxy_objects_if_unused(ws, "host", object_store=cfg) is False

    def mutate(p):
        t = p.track_by_id("host")
        assert t and t.proxy
        t.proxy.object_store_prefix = "proxy/host/h/"
        t.proxy.object_store_uploaded_at = "2020-01-01T00:00:00+00:00"
        return {}

    ws.mutate("before", "after", mutate)
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    assert delete_proxy_objects_if_unused(ws, "host") is False


def test_delete_object_failure(minimal_project, monkeypatch, tmp_workspace):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    ensure_track_proxy(ws, "host")

    def mutate(p):
        t = p.track_by_id("host")
        assert t and t.proxy
        t.proxy.object_store_prefix = "proxy/host/h/"
        t.proxy.object_store_uploaded_at = "2020-01-01T00:00:00+00:00"
        return {}

    ws.mutate("before", "after", mutate)
    fake = MagicMock()
    fake.delete_object = MagicMock(side_effect=RuntimeError("boom"))
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    assert delete_proxy_objects_if_unused(ws, "host", object_store=cfg) is False


def test_ensure_and_upload_all_and_delete_all(minimal_project, monkeypatch, tmp_workspace):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    fake = MagicMock()
    fake.upload_fileobj = MagicMock()
    fake.delete_object = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: cfg,
    )
    ensure_and_upload_all_proxies(ws)
    assert ws.project.track_by_id("host").proxy is not None
    assert fake.upload_fileobj.called
    delete_all_proxies_if_unused(ws)
    assert fake.delete_object.called


def test_ensure_upload_all_swallows_errors(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ensure_track_proxy",
        MagicMock(side_effect=RuntimeError("nope")),
    )
    ensure_and_upload_all_proxies(ws)
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.delete_proxy_objects_if_unused",
        MagicMock(side_effect=RuntimeError("nope")),
    )
    delete_all_proxies_if_unused(ws)


def test_local_proxy_chunk_path_errors(minimal_project, monkeypatch):
    from podcast_mcp.services.media.proxy_variants import ensure_proxy_manifest

    ws = _seed_track(minimal_project)
    with pytest.raises(KeyError, match="not available"):
        local_proxy_chunk_path(ws, "host", 0)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    proxy = ensure_proxy_manifest(ws).tracks["host"]
    with pytest.raises(KeyError, match="not available"):
        local_proxy_chunk_path(ws, "host", proxy.chunk_count + 5, expected_hash=proxy.hash)
    path = local_proxy_chunk_path(ws, "host", 0, expected_hash=proxy.hash)
    path.unlink()
    with pytest.raises(KeyError, match="not available"):
        local_proxy_chunk_path(ws, "host", 0, expected_hash=proxy.hash)


def test_delete_mutate_failure_still_returns_true(minimal_project, monkeypatch, tmp_workspace):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    ensure_track_proxy(ws, "host")

    def mutate(p):
        t = p.track_by_id("host")
        assert t and t.proxy
        t.proxy.object_store_prefix = "proxy/host/h/"
        t.proxy.object_store_uploaded_at = "2020-01-01T00:00:00+00:00"
        return {}

    ws.mutate("before", "after", mutate)
    fake = MagicMock()
    fake.delete_object = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    monkeypatch.setattr(
        ws,
        "mutate",
        MagicMock(side_effect=RuntimeError("mutate fail")),
    )
    assert delete_proxy_objects_if_unused(ws, "host", object_store=cfg) is True
    assert fake.delete_object.called


def test_object_store_client_from_config_object(minimal_project, monkeypatch):
    ws = _seed_track(minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    fake = MagicMock()
    fake.upload_fileobj = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake,
    )
    prefix = upload_track_proxy_to_object_store(ws, "host", object_store=cfg)
    assert prefix is not None
    # Pass an already-constructed ObjectStoreClient
    fake2 = MagicMock()
    fake2.upload_fileobj = MagicMock()
    # Already uploaded - short-circuit
    assert upload_track_proxy_to_object_store(ws, "host", object_store=fake2) is not None
    assert not fake2.upload_fileobj.called


def test_delete_skips_while_a_revoked_share_is_still_restorable(
    minimal_project, monkeypatch, tmp_workspace, sample_wav
):
    from datetime import UTC, datetime

    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    ws = _seed_track(minimal_project)
    art = ws.project.artifacts_dir()
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    ver = ReviewService(ws).publish(label="Proxy")
    share = ShareService(ws).create(review_version_id=ver["id"], capabilities=["view", "play"])
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.CHUNK_SEC", 0.5)
    ensure_track_proxy(ws, "host")

    def mutate(p):
        t = p.track_by_id("host")
        assert t and t.proxy
        t.proxy.object_store_prefix = "proxy/host/h/"
        t.proxy.object_store_uploaded_at = "2020-01-01T00:00:00+00:00"
        return {}

    ws.mutate("before", "after", mutate)
    fake = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr("podcast_mcp.services.media.proxy_media.ObjectStoreClient", lambda _c: fake)
    ShareService(ws).revoke(share["token"], restorable_for=10.0, now=datetime.now(UTC))
    assert delete_proxy_objects_if_unused(ws, "host", object_store=cfg) is False
    assert not fake.delete_object.called


def test_ensure_and_delete_all_proxies_skip_media_none_dialogue_segment_lanes(
    minimal_project, monkeypatch, caplog
):
    import podcast_mcp.services.media.proxy_media as pm

    ws = _seed_track(minimal_project)
    raw = ws.project.workspace_path() / "raw"
    (raw / "s_seg.wav").write_bytes((raw / "host.wav").read_bytes())
    ws.project.sources.append(SourceRecording(id="s_seg", path="raw/s_seg.wav"))
    ws.project.tracks.append(
        Track(id="sponsor", label="Sponsor", role=TrackRole.DIALOGUE, media=None)
    )
    ws.project.clips.append(
        Clip(
            id="c_seg",
            track_id="sponsor",
            source_id="s_seg",
            source_start=0.0,
            source_end=1.0,
            timeline_start=2.0,
            segment_ref=SegmentRef(segment_id="sponsor-read", version=1, content_sha256="a" * 64),
        )
    )
    ws.save()

    monkeypatch.setattr(pm, "CHUNK_SEC", 0.5)
    fake = MagicMock()
    fake.upload_fileobj = MagicMock()
    fake.delete_object = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(pm, "ObjectStoreClient", lambda _cfg: fake)
    monkeypatch.setattr(pm, "load_object_store_config", lambda config_path=None: cfg)

    ensured_tracks: list[str] = []
    uploaded_tracks: list[str] = []
    deleted_tracks: list[str] = []
    real_ensure = pm.ensure_track_proxy
    real_upload = pm.upload_track_proxy_to_object_store
    real_delete = pm.delete_proxy_objects_if_unused

    def spy_ensure(workspace, track_id):
        ensured_tracks.append(track_id)
        return real_ensure(workspace, track_id)

    def spy_upload(workspace, track_id, **kwargs):
        uploaded_tracks.append(track_id)
        return real_upload(workspace, track_id, **kwargs)

    def spy_delete(workspace, track_id, **kwargs):
        deleted_tracks.append(track_id)
        return real_delete(workspace, track_id, **kwargs)

    monkeypatch.setattr(pm, "ensure_track_proxy", spy_ensure)
    monkeypatch.setattr(pm, "upload_track_proxy_to_object_store", spy_upload)
    monkeypatch.setattr(pm, "delete_proxy_objects_if_unused", spy_delete)

    with caplog.at_level(logging.WARNING, logger="podcast_mcp.services.media.proxy_media"):
        ensure_and_upload_all_proxies(ws)
        delete_all_proxies_if_unused(ws)

    assert ensured_tracks == ["host", "host"]
    assert uploaded_tracks == ["host"]
    assert deleted_tracks == ["host"]
    assert [r for r in caplog.records if r.name == "podcast_mcp.services.media.proxy_media"] == []
    assert len(ws.project.render.proxy_manifests) == 1
    manifest = ws.project.render.proxy_manifests[0]
    assert set(manifest.tracks) == {"host"}
    assert manifest.occurrences["c_seg"].output_track_id == "sponsor"

    def attach_stale_proxy(p):
        t = p.track_by_id("sponsor")
        assert t is not None
        t.proxy = TrackProxy(
            hash="f" * 64,
            chunk_sec=60.0,
            overlap_ms=200,
            chunk_count=1,
            duration_sec=1.0,
            object_store_prefix=f"proxy/sponsor/{'f' * 64}/",
            object_store_uploaded_at="2020-01-01T00:00:00+00:00",
        )
        return {}

    ws.mutate("before stale proxy", "after stale proxy", attach_stale_proxy)
    deleted_tracks.clear()
    delete_all_proxies_if_unused(ws)
    assert deleted_tracks == ["host", "sponsor"]
    assert ws.project.track_by_id("sponsor").proxy.object_store_prefix is None

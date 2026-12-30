"""A guest reads stored media through share routes, which sign a short address per request."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_page import render_share_spa_html
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.media import object_store_cors, proxy_media, review_media
from podcast_mcp.util.object_store import ObjectStoreConfig
from podcast_mcp.util.project_state import project_commit_lock

RELAYED = {"X-ShareCut-Relayed": "1"}


class _Store:
    def upload_fileobj(self, source, *_args, **_kwargs) -> None:
        assert source.read(1)

    def presigned_get_url(self, object_key: str, *, expires_in: int) -> str:
        return (
            f"https://store.example.test/{object_key}?X-Amz-Expires={expires_in}&X-Amz-Signature=x"
        )

    def delete_object(self, *_args) -> None:
        return None


@pytest.fixture
def store(monkeypatch):
    config = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    fake = _Store()
    for module in (proxy_media, review_media):
        monkeypatch.setattr(module, "load_object_store_config", lambda *_: config)
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _cfg: fake)
    return fake


@pytest.fixture
def world(tmp_path, tmp_workspace, store) -> AlignedShareWorld:
    built = build_aligned_share_world(
        tmp_path,
        {role: capabilities_for_role(role) for role in ("editor", "viewer")},
        unpinned={"editor"},
    )
    built.client.follow_redirects = False
    return built


def _manifest(world: AlignedShareWorld, token: str, headers=RELAYED) -> dict:
    res = world.client.get(f"/api/review/{token}/daw/proxy/manifest", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _chunk_url(world: AlignedShareWorld, token: str, headers=RELAYED) -> str:
    return _manifest(world, token, headers)["tracks"]["reference"]["urls"][0]


def _lifetime(url: str) -> int:
    return int(parse_qs(urlsplit(url).query)["X-Amz-Expires"][0])


def test_manifest_names_share_routes_and_each_chunk_request_is_signed(world) -> None:
    token = world.tokens["editor"]
    urls = [u for t in _manifest(world, token)["tracks"].values() for u in t["urls"]]
    assert urls
    assert all(u.startswith(f"/api/review/{token}/daw/proxy/") for u in urls)

    res = world.client.get(_chunk_url(world, token), headers=RELAYED)
    assert res.status_code == 302
    assert res.headers["location"].startswith("https://store.example.test/guest-proxy/")
    assert 0 < _lifetime(res.headers["location"]) <= 900
    assert res.headers["cache-control"] == "private, no-store"


def test_a_signed_address_never_outlasts_the_link(world) -> None:
    soon = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        token = ShareService(ws).create(
            review_version_id=get_share_registry().get_active(world.tokens["editor"])[
                "review_version_id"
            ],
            capabilities=["play", "view", "edit"],
            expires_at=soon,
            follow_latest=True,
        )["token"]
    res = world.client.get(_chunk_url(world, token), headers=RELAYED)
    assert 0 < _lifetime(res.headers["location"]) <= 60


@pytest.mark.parametrize("case", ["loopback", "cors_blocked", "not_uploaded", "paused"])
def test_chunk_route_serves_bytes_when_the_store_cannot(world, monkeypatch, case) -> None:
    token = world.tokens["editor"]
    headers = RELAYED
    if case == "loopback":
        world.client.base_url = "http://127.0.0.1:8765"
        headers = {}
    url = _chunk_url(world, token, headers)
    if case == "cors_blocked":
        blocked = object_store_cors.CorsProbe("blocked", "https://store.example.test")
        monkeypatch.setattr("podcast_mcp.services.media.cached_guest_cors", lambda *_: blocked)
    elif case == "not_uploaded":
        monkeypatch.setattr(
            "podcast_mcp.services.media.guest_proxy.uploaded_keys", lambda _project: set()
        )
    elif case == "paused":
        with write_grant(WriteGrantKind.DISPATCHER):
            ShareService(ProjectWorkspace.open(world.path)).set_paused(token, paused=True)
        url = _chunk_url(world, token)

    res = world.client.get(url, headers=headers)
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "audio/mpeg"
    assert res.headers["cache-control"] == "private, no-store"


def test_a_revoked_link_signs_nothing(world) -> None:
    token = world.tokens["editor"]
    url = _chunk_url(world, token)
    with write_grant(WriteGrantKind.DISPATCHER):
        ShareService(ProjectWorkspace.open(world.path)).revoke(token)
    res = world.client.get(url, headers=RELAYED)
    assert res.status_code == 404
    assert "location" not in res.headers


def test_several_guests_seeking_many_tracks_are_not_rate_limited(world) -> None:
    """Five guests, six tracks, four uncached chunks each, all at once."""
    token = world.tokens["editor"]
    url = _chunk_url(world, token)
    assert {world.client.get(url, headers=RELAYED).status_code for _ in range(5 * 6 * 4)} == {302}
    assert world.client.get(f"/api/review/{token}/project", headers=RELAYED).status_code == 200


def test_audio_redirect_is_short_lived(world) -> None:
    res = world.client.get(f"/api/review/{world.tokens['viewer']}/audio", headers=RELAYED)
    assert res.status_code == 302
    assert 0 < _lifetime(res.headers["location"]) <= 900
    assert res.headers["cache-control"] == "private, no-store"


def test_share_page_names_the_audio_route_not_a_signed_address(world) -> None:
    token = world.tokens["viewer"]
    html = render_share_spa_html(
        token,
        index_html="<html><head></head><body></body></html>",
        public_origin="https://share.example.test",
    )
    assert f"https://share.example.test/api/review/{token}/audio" in html
    assert "X-Amz-Signature" not in html


def test_a_pinned_link_gets_no_live_chunk_address(world) -> None:
    live = _chunk_url(world, world.tokens["editor"])
    pinned = live.replace(world.tokens["editor"], world.tokens["viewer"])

    res = world.client.get(pinned, headers=RELAYED)

    assert res.status_code == 403, res.text
    assert "location" not in res.headers


def test_an_uploaded_chunk_that_is_no_longer_current_is_not_signed(world, monkeypatch) -> None:
    current = _chunk_url(world, world.tokens["editor"])
    stale = current.replace(current.split("/")[-2], "0" * 64)

    class _Everything:
        def __contains__(self, _key: object) -> bool:
            return True

    monkeypatch.setattr(
        "podcast_mcp.services.media.guest_proxy.uploaded_keys", lambda _project: _Everything()
    )

    res = world.client.get(stale, headers=RELAYED)

    assert res.status_code == 404, res.text
    assert "location" not in res.headers


def test_a_busy_project_still_answers_the_question_that_tells_it_from_an_absent_host(
    world: AlignedShareWorld,
) -> None:
    url = f"/api/review/{world.tokens['editor']}/daw/meta"
    with ThreadPoolExecutor(max_workers=1) as pool, project_commit_lock(load_project(world.path)):
        res = pool.submit(world.client.get, url, headers=RELAYED).result(timeout=10)
    assert res.status_code == 200, res.text

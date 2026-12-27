"""Guest's-eye CORS check for object-store media (#1759)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_versions import (
    TIMELINE_SNAPSHOT_NAME,
    review_artifacts_dir,
)
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import ReviewRole, capabilities_for_role
from podcast_mcp.services.media import object_store_cors as cors
from podcast_mcp.util.coded_error import guest_message_for_code
from podcast_mcp.util.object_store import ObjectStoreConfig
from test_review_share import _seed_premix, _seed_track_for_proxy

ORIGIN = "https://share.example.test"
URL = "https://object-store.example.test/proxy/host/h/00000.mp3?sig=1"


def _headers(**h: str):
    return lambda url, origin: {k.lower().replace("_", "-"): v for k, v in h.items()}


def test_probe_ok_when_origin_allowed() -> None:
    probe = cors.probe_guest_cors(URL, ORIGIN, fetch=_headers(Access_Control_Allow_Origin=ORIGIN))
    assert probe.status == "ok"


def test_probe_ok_for_wildcard() -> None:
    assert (
        cors.probe_guest_cors(URL, ORIGIN, fetch=_headers(Access_Control_Allow_Origin="*")).status
        == "ok"
    )


def test_probe_blocked_without_header() -> None:
    probe = cors.probe_guest_cors(URL, ORIGIN, fetch=_headers(Content_Type="audio/mpeg"))
    assert probe.blocked
    assert "no Access-Control-Allow-Origin" in probe.detail


def test_probe_blocked_for_other_origin() -> None:
    probe = cors.probe_guest_cors(
        URL, ORIGIN, fetch=_headers(Access_Control_Allow_Origin="https://other.example.test")
    )
    assert probe.blocked


def test_probe_unknown_when_store_unreachable() -> None:
    assert cors.probe_guest_cors(URL, ORIGIN, fetch=lambda u, o: None).status == "unknown"


def test_cached_probe_asks_the_store_once_per_host_and_origin() -> None:
    calls: list[str] = []

    def fetch(url: str, origin: str):
        calls.append(url)
        return {}

    t = [0.0]
    for _ in range(3):
        cors.cached_guest_cors(URL, ORIGIN, fetch=fetch, now=lambda: t[0])
    assert len(calls) == 1
    t[0] = 1000.0
    cors.cached_guest_cors(URL, ORIGIN, fetch=fetch, now=lambda: t[0])
    assert len(calls) == 2


def test_rule_and_message_name_the_origin() -> None:
    rule = cors.cors_rule(ORIGIN)
    assert rule[0]["AllowedOrigins"] == [ORIGIN]
    assert rule[0]["AllowedMethods"] == ["GET", "HEAD", "PUT"]
    assert "Content-Type" in rule[0]["AllowedHeaders"]
    assert "ETag" in rule[0]["ExposeHeaders"]
    assert ORIGIN in cors.cors_blocked_message(ORIGIN)


def test_probe_put_cors_requires_origin_put_method_and_content_type_header() -> None:
    ok = cors.probe_guest_put_cors(
        URL,
        ORIGIN,
        fetch=_headers(
            Access_Control_Allow_Origin=ORIGIN,
            Access_Control_Allow_Methods="GET, HEAD, PUT",
            Access_Control_Allow_Headers="Range, Content-Type",
        ),
    )
    assert ok.status == "ok"

    wildcard = cors.probe_guest_put_cors(
        URL,
        ORIGIN,
        fetch=_headers(
            Access_Control_Allow_Origin="*",
            Access_Control_Allow_Methods="*",
            Access_Control_Allow_Headers="*",
        ),
    )
    assert wildcard.status == "ok"

    mixed_case_header = cors.probe_guest_put_cors(
        URL,
        ORIGIN,
        fetch=_headers(
            Access_Control_Allow_Origin=ORIGIN,
            Access_Control_Allow_Methods="put",
            Access_Control_Allow_Headers="X-Custom, CONTENT-TYPE",
        ),
    )
    assert mixed_case_header.status == "ok"

    missing_allow_headers = cors.probe_guest_put_cors(
        URL,
        ORIGIN,
        fetch=_headers(
            Access_Control_Allow_Origin=ORIGIN,
            Access_Control_Allow_Methods="GET, HEAD, PUT",
        ),
    )
    assert missing_allow_headers.blocked
    assert "Content-Type" in missing_allow_headers.detail

    without_content_type = cors.probe_guest_put_cors(
        URL,
        ORIGIN,
        fetch=_headers(
            Access_Control_Allow_Origin=ORIGIN,
            Access_Control_Allow_Methods="GET, HEAD, PUT",
            Access_Control_Allow_Headers="Range, Authorization",
        ),
    )
    assert without_content_type.blocked
    assert "Content-Type" in without_content_type.detail

    get_only = cors.probe_guest_put_cors(
        URL,
        ORIGIN,
        fetch=_headers(
            Access_Control_Allow_Origin=ORIGIN,
            Access_Control_Allow_Methods="GET, HEAD",
            Access_Control_Allow_Headers="content-type",
        ),
    )
    assert get_only.blocked
    assert "PUT" in get_only.detail

    wrong_origin = cors.probe_guest_put_cors(
        URL,
        ORIGIN,
        fetch=_headers(
            Access_Control_Allow_Origin="https://other.example.test",
            Access_Control_Allow_Methods="PUT",
            Access_Control_Allow_Headers="content-type",
        ),
    )
    assert wrong_origin.blocked

    unknown = cors.probe_guest_put_cors(URL, ORIGIN, fetch=lambda _u, _o: None)
    assert unknown.status == "unknown"


def test_cached_put_probe_caches_separately_from_get(monkeypatch) -> None:
    put_url = "https://put-cache.example.test/obj"
    calls: list[str] = []

    def fetch_put(url: str, _origin: str):
        calls.append(url)
        return {
            "access-control-allow-origin": ORIGIN,
            "access-control-allow-methods": "GET, HEAD",
            "access-control-allow-headers": "content-type",
        }

    assert (
        cors.cached_guest_cors(
            put_url, ORIGIN, fetch=lambda _u, _o: {"access-control-allow-origin": ORIGIN}
        ).status
        == "ok"
    )
    t = [0.0]
    assert (
        cors.cached_guest_put_cors(put_url, ORIGIN, fetch=fetch_put, now=lambda: t[0]) == "blocked"
    )
    assert (
        cors.cached_guest_put_cors(put_url, ORIGIN, fetch=fetch_put, now=lambda: t[0]) == "blocked"
    )
    assert len(calls) == 1
    t[0] = cors._FAIL_TTL_SEC + 1.0
    assert (
        cors.cached_guest_put_cors(
            put_url,
            ORIGIN,
            fetch=lambda _u, _o: {
                "access-control-allow-origin": ORIGIN,
                "access-control-allow-methods": "PUT",
                "access-control-allow-headers": "content-type",
            },
            now=lambda: t[0],
        )
        == "ok"
    )

    monkeypatch.undo()
    monkeypatch.setattr(
        "urllib.request.urlopen",
        _raise_http(
            403,
            {
                "Access-Control-Allow-Origin": ORIGIN,
                "Access-Control-Allow-Methods": "GET, PUT",
                "Access-Control-Allow-Headers": "Range, Content-Type",
            },
        ),
    )
    assert cors.probe_guest_put_cors(URL, ORIGIN, timeout_s=1.0).status == "ok"


def _store(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )

    class _Fake:
        def upload_fileobj(self, source, *a, **k):
            return None

        def presigned_get_url(self, object_key, *, expires_in):
            return f"https://object-store.example.test/{object_key}?e={expires_in}"

        def delete_object(self, *a, **k):
            return None

    for mod in ("proxy_media", "review_media"):
        monkeypatch.setattr(
            f"podcast_mcp.services.media.{mod}.load_object_store_config",
            lambda config_path=None: cfg,
        )
        monkeypatch.setattr(
            f"podcast_mcp.services.media.{mod}.ObjectStoreClient", lambda _cfg: _Fake()
        )
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_page.share_public_origin",
        lambda request_base=None: ORIGIN,
    )


def _share(
    minimal_project,
    sample_wav,
    *,
    role: ReviewRole = ReviewRole.VIEWER,
    legacy_version: bool = False,
    follow_latest: bool = False,
):
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    ver = ReviewService(ws).publish(label="Cors")
    if legacy_version:
        (review_artifacts_dir(ws.project) / ver["id"] / TIMELINE_SNAPSHOT_NAME).unlink()
    return ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role(role),
        follow_latest=follow_latest,
    )


def test_manifest_serves_chunks_through_the_share_when_the_bucket_blocks_guests(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)
    monkeypatch.setattr(cors, "_fetch_headers", lambda url, origin: {})
    share = _share(minimal_project, sample_wav, follow_latest=True)
    body = TestClient(create_app()).get(f"/api/review/{share['token']}/daw/proxy/manifest").json()
    urls = body["tracks"]["host"]["urls"]
    assert urls[0].startswith(f"/api/review/{share['token']}/daw/proxy/host/")
    assert body["object_store_cors"] == {"status": "blocked", "origin": ORIGIN}
    assert len(urls) == body["tracks"]["host"]["chunk_count"]


def test_manifest_keeps_bucket_urls_when_cors_is_in_place(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)
    monkeypatch.setattr(
        cors, "_fetch_headers", lambda url, origin: {"access-control-allow-origin": origin}
    )
    share = _share(minimal_project, sample_wav, follow_latest=True)
    body = TestClient(create_app()).get(f"/api/review/{share['token']}/daw/proxy/manifest").json()
    assert body["tracks"]["host"]["urls"][0].startswith("https://object-store.example.test/")
    assert "object_store_cors" not in body


@pytest.mark.parametrize("role", [ReviewRole.VIEWER, ReviewRole.COMMENTER])
def test_create_frozen_share_keeps_only_the_online_availability_warning(
    role, minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)
    monkeypatch.setattr(cors, "_fetch_headers", lambda url, origin: {})
    share = _share(minimal_project, sample_wav, role=role)
    assert [warning["code"] for warning in share["warnings"]] == ["online_sharing_not_set_up"]


@pytest.mark.parametrize("role", [ReviewRole.VIEWER, ReviewRole.COMMENTER])
def test_follow_latest_share_warns_when_guest_proxies_fall_back_to_the_host(
    role, minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)
    monkeypatch.setattr(cors, "_fetch_headers", lambda url, origin: {})
    share = _share(minimal_project, sample_wav, role=role, legacy_version=True, follow_latest=True)
    token = share["token"]
    response = TestClient(create_app()).get(f"/api/review/{token}/daw/proxy/manifest")
    assert response.status_code == 200
    manifest = response.json()
    assert manifest["object_store_cors"] == {"status": "blocked", "origin": ORIGIN}
    assert manifest["tracks"]["host"]["urls"][0].startswith(f"/api/review/{token}/daw/proxy/")
    assert [warning["code"] for warning in share["warnings"]] == [
        "object_store_cors",
        "online_sharing_not_set_up",
    ]


@pytest.mark.parametrize("role", [ReviewRole.VIEWER, ReviewRole.COMMENTER])
def test_legacy_pinned_share_refuses_proxy_manifest_without_cors_probe(
    role, minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)

    def unexpected_probe(*_args, **_kwargs):
        pytest.fail("A pinned link without its published timeline must not probe live proxies")

    monkeypatch.setattr("podcast_mcp.services.media.cached_guest_cors", unexpected_probe)
    share = _share(minimal_project, sample_wav, role=role, legacy_version=True)
    assert [warning["code"] for warning in share["warnings"]] == ["online_sharing_not_set_up"]

    token = share["token"]
    response = TestClient(create_app()).get(f"/api/review/{token}/daw/proxy/manifest")
    code = "frozen_review_view_unavailable"
    assert response.status_code == 409
    assert response.headers["x-sharecut-error-code"] == code
    assert response.json() == {"detail": guest_message_for_code(code)}


def test_create_follow_latest_warning_uses_the_served_review_version(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)
    monkeypatch.setattr(cors, "_fetch_headers", lambda url, origin: {})
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    review = ReviewService(ws)
    legacy = review.publish(label="Legacy")
    (review_artifacts_dir(ws.project) / legacy["id"] / TIMELINE_SNAPSHOT_NAME).unlink()
    current = review.publish(label="Current")

    unpinned = ShareService(ws).create(
        review_version_id=legacy["id"],
        capabilities=capabilities_for_role(ReviewRole.VIEWER),
        follow_latest=True,
    )
    assert [warning["code"] for warning in unpinned["warnings"]] == [
        "object_store_cors",
        "online_sharing_not_set_up",
    ]

    pinned = ShareService(ws).create(
        review_version_id=current["id"],
        capabilities=capabilities_for_role(ReviewRole.VIEWER),
        follow_latest=False,
    )
    assert [warning["code"] for warning in pinned["warnings"]] == ["online_sharing_not_set_up"]


def test_create_warns_the_host_when_the_bucket_blocks_editors(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)
    monkeypatch.setattr(cors, "_fetch_headers", lambda url, origin: {})
    share = _share(minimal_project, sample_wav, role=ReviewRole.EDITOR)
    (warning,) = [w for w in share["warnings"] if w["code"] == "object_store_cors"]
    assert warning["origin"] == ORIGIN
    assert warning["rule"][0]["AllowedOrigins"] == [ORIGIN]
    assert ORIGIN in warning["message"]


@pytest.mark.parametrize("headers", [{"access-control-allow-origin": ORIGIN}, None])
def test_create_has_no_bucket_warning_when_cors_is_in_place_or_unknown(
    headers, minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    _store(monkeypatch)
    monkeypatch.setattr(cors, "_fetch_headers", lambda url, origin: headers)
    share = _share(minimal_project, sample_wav, role=ReviewRole.EDITOR)
    assert [w["code"] for w in share.get("warnings", [])] == ["online_sharing_not_set_up"]


def _raise_http(code: int, headers: dict[str, str]):
    import email.message
    import urllib.error

    msg = email.message.Message()
    for k, v in headers.items():
        msg[k] = v

    def urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, code, "x", msg, None)

    return urlopen


@pytest.mark.parametrize("code", [429, 502, 503])
def test_gateway_errors_are_unknown_not_blocked(monkeypatch, code) -> None:
    monkeypatch.undo()  # conftest stubs _fetch_headers; exercise the real one
    monkeypatch.setattr("urllib.request.urlopen", _raise_http(code, {}))
    assert cors.probe_guest_cors(URL, ORIGIN).status == "unknown"


def test_forbidden_without_cors_header_is_blocked_and_with_it_ok(monkeypatch) -> None:
    monkeypatch.undo()
    monkeypatch.setattr("urllib.request.urlopen", _raise_http(403, {}))
    assert cors.probe_guest_cors(URL, ORIGIN).blocked
    monkeypatch.setattr(
        "urllib.request.urlopen", _raise_http(403, {"Access-Control-Allow-Origin": ORIGIN})
    )
    assert cors.probe_guest_cors(URL, ORIGIN).status == "ok"


def test_cached_probe_keeps_a_failure_for_a_shorter_time_than_a_success() -> None:
    ok_calls: list[str] = []
    blocked_calls: list[str] = []

    def ok(url: str, origin: str):
        ok_calls.append(url)
        return {"access-control-allow-origin": "*"}

    def blocked(url: str, origin: str):
        blocked_calls.append(url)
        return {}

    ok_url = "https://ok.example.test/a"
    blocked_url = "https://blocked.example.test/a"
    t = [0.0]

    def now() -> float:
        return t[0]

    for _ in range(2):
        cors.cached_guest_cors(ok_url, ORIGIN, fetch=ok, now=now)
        cors.cached_guest_cors(blocked_url, ORIGIN, fetch=blocked, now=now)
    assert (len(ok_calls), len(blocked_calls)) == (1, 1)

    t[0] = cors._FAIL_TTL_SEC + 0.1
    cors.cached_guest_cors(ok_url, ORIGIN, fetch=ok, now=now)
    cors.cached_guest_cors(blocked_url, ORIGIN, fetch=blocked, now=now)
    assert (len(ok_calls), len(blocked_calls)) == (1, 2)


def _configure_store(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    values = {
        "endpoint_url": "https://nyc3.store.example.test",
        "region": "nyc3",
        "bucket": "media",
        "access_key_id": "test-key",
        "secret_access_key": "test-secret",
        **overrides,
    }
    for name, value in values.items():
        monkeypatch.setenv(f"PODCAST_OBJECT_STORE_{name.upper()}", value)


@pytest.mark.parametrize(
    ("overrides", "origins"),
    [
        ({}, ["https://nyc3.store.example.test"]),
        (
            {"cdn_endpoint": "https://media.cdn.example.test"},
            ["https://media.cdn.example.test", "https://nyc3.store.example.test"],
        ),
        (
            {"endpoint_url": "https://Store.Example.TEST:9000"},
            ["https://store.example.test:9000"],
        ),
    ],
    ids=["endpoint", "cdn", "port-and-case"],
)
def test_guest_store_origins_are_the_ones_the_signed_urls_name(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str], origins: list[str]
) -> None:
    _configure_store(monkeypatch, **overrides)

    assert cors.guest_store_origins() == origins


def test_guest_store_origins_are_empty_without_a_store() -> None:
    assert cors.guest_store_origins() == []


def test_a_broken_store_config_declares_nothing_and_logs_no_secret(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY", "do-not-log-me")

    assert cors.guest_store_origins() == []

    assert "RuntimeConfigError" in caplog.text
    assert "do-not-log-me" not in caplog.text

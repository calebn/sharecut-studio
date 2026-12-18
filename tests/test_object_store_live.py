from __future__ import annotations

import hashlib
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.fake_s3_server import put_url, synthetic_bytes, synthetic_sha256

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.services.media.bucket_setup import (
    AdminCredentials,
    check_bucket_lifecycle,
    make_admin_client,
    setup_bucket_lifecycle,
)
from podcast_mcp.services.media.streamed_download import download_object_to_file
from podcast_mcp.util.object_store import (
    MULTIPART_PART_BYTES,
    ObjectStoreClient,
    PartChecksumMode,
    part_checksum_b64,
    upload_part_headers,
)

ENV_NAMES = (
    "PODCAST_TEST_OBJECT_STORE_ENDPOINT_URL",
    "PODCAST_TEST_OBJECT_STORE_REGION",
    "PODCAST_TEST_OBJECT_STORE_BUCKET",
    "PODCAST_TEST_OBJECT_STORE_ACCESS_KEY_ID",
    "PODCAST_TEST_OBJECT_STORE_SECRET_ACCESS_KEY",
)
PART = MULTIPART_PART_BYTES
SIZE = 2 * PART + 1_234_567

pytestmark = [
    pytest.mark.live_object_store,
    pytest.mark.skipif(
        not all(os.environ.get(name) for name in ENV_NAMES),
        reason="set the PODCAST_TEST_OBJECT_STORE_* variables to run against a real bucket",
    ),
]


@pytest.fixture
def cfg() -> ObjectStoreConfig:
    env = {name: os.environ[name] for name in ENV_NAMES}
    return ObjectStoreConfig(
        endpoint_url=env[ENV_NAMES[0]],
        region=env[ENV_NAMES[1]],
        bucket=env[ENV_NAMES[2]],
        access_key_id=env[ENV_NAMES[3]],
        secret_access_key=env[ENV_NAMES[4]],
    )


@pytest.fixture
def key() -> Iterator[str]:
    yield f"rec-uploads/live-test/video/p_a/0/{uuid.uuid4().hex[:16]}.mp4"


def upload_all(client: ObjectStoreClient, key: str, seed: str, mode: PartChecksumMode) -> str:
    upload_id = client.create_multipart(key, checksum=mode)
    for number in range(1, -(-SIZE // PART) + 1):
        start = (number - 1) * PART
        data = synthetic_bytes(seed, start, min(PART, SIZE - start))
        digest = part_checksum_b64(mode, data)
        kwargs = (
            {"checksum_sha256_b64": digest} if mode == "sha256" else {"content_md5_b64": digest}
        )
        url = client.presign_upload_part(
            key, upload_id, number, expires_in=900, content_length=len(data), **kwargs
        )
        assert put_url(url, data, upload_part_headers(**kwargs)) == 200
    return upload_id


def test_multipart_round_trip_and_streamed_download(
    cfg: ObjectStoreConfig, key: str, tmp_path: Path
) -> None:
    client = ObjectStoreClient(cfg)
    mode = client.probe_part_checksum_mode()
    seed = "live"
    upload_id = upload_all(client, key, seed, mode)
    try:
        parts = client.list_parts(key, upload_id)
        assert [p.size for p in parts] == [PART, PART, SIZE - 2 * PART]
        client.complete(key, upload_id, parts, expected_size=SIZE)
    except BaseException:
        client.abort(key, upload_id)
        raise
    acked: list[str] = []
    result = download_object_to_file(
        client,
        key,
        tmp_path / "seg.mp4",
        expected_size=SIZE,
        expected_sha256=synthetic_sha256(seed, SIZE),
        max_bytes=SIZE,
        ack=lambda r: acked.append(r.sha256),
    )
    assert hashlib.sha256(result.path.read_bytes()).hexdigest() == synthetic_sha256(seed, SIZE)
    assert acked == [result.sha256]
    assert client.head_object(key) is None


def test_resume_uploads_only_the_parts_the_store_is_missing(
    cfg: ObjectStoreConfig, key: str
) -> None:
    client = ObjectStoreClient(cfg)
    mode = client.probe_part_checksum_mode()
    upload_id = client.create_multipart(key, checksum=mode)
    try:
        data = synthetic_bytes("live-resume", 0, PART)
        digest = part_checksum_b64(mode, data)
        kwargs = (
            {"checksum_sha256_b64": digest} if mode == "sha256" else {"content_md5_b64": digest}
        )
        url = client.presign_upload_part(
            key, upload_id, 1, expires_in=900, content_length=len(data), **kwargs
        )
        assert put_url(url, data, upload_part_headers(**kwargs)) == 200
        assert [p.part_number for p in client.list_parts(key, upload_id)] == [1]
        assert key in {
            r.object_key for r in client.list_multipart_uploads("rec-uploads/live-test/")
        }
    finally:
        client.abort(key, upload_id)


def test_lifecycle_rules_are_set_and_read_back(cfg: ObjectStoreConfig) -> None:
    if not os.environ.get("PODCAST_TEST_OBJECT_STORE_ADMIN_KEY_ID"):
        pytest.skip(
            "set PODCAST_TEST_OBJECT_STORE_ADMIN_KEY_ID and _ADMIN_SECRET to test lifecycle"
        )
    creds = AdminCredentials(
        os.environ["PODCAST_TEST_OBJECT_STORE_ADMIN_KEY_ID"],
        os.environ["PODCAST_TEST_OBJECT_STORE_ADMIN_SECRET"],
    )
    admin = make_admin_client(cfg, creds)
    setup_bucket_lifecycle(admin, cfg.bucket)
    assert check_bucket_lifecycle(admin, cfg.bucket) == []

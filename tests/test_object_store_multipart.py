from __future__ import annotations

import http.client
import io
import os
import urllib.error
from dataclasses import replace

import pytest
from botocore.exceptions import ClientError
from tests.fake_s3_server import (
    MIB,
    FakeS3Server,
    put_url,
    synthetic_bytes,
    synthetic_sha256,
)

from podcast_mcp.util.object_store import (
    MULTIPART_PART_BYTES,
    MultipartIncompleteError,
    MultipartPart,
    MultipartPartSizeError,
    MultipartUploadGoneError,
    ObjectChangedError,
    ObjectStoreClient,
    PartChecksumMode,
    RangeReadError,
    part_checksum_b64,
    upload_part_headers,
)

PART = MULTIPART_PART_BYTES
KEY = "rec-uploads/s1/video/p_a/0/0-0123456789abcdef.mp4"
PRESIGN_TTL = 900


def put_part(
    client: ObjectStoreClient,
    key: str,
    upload_id: str,
    number: int,
    data: bytes,
    mode: PartChecksumMode,
) -> int:
    digest = part_checksum_b64(mode, data)
    kwargs = {"checksum_sha256_b64": digest} if mode == "sha256" else {"content_md5_b64": digest}
    url = client.presign_upload_part(
        key,
        upload_id,
        number,
        expires_in=PRESIGN_TTL,
        content_length=len(data),
        **kwargs,
    )
    return put_url(url, data, upload_part_headers(**kwargs))


def segment_part(seed: str, number: int, total: int) -> bytes:
    start = (number - 1) * PART
    return synthetic_bytes(seed, start, min(PART, total - start))


def part_count(total: int) -> int:
    return -(-total // PART)


def upload_with_resume(
    client: ObjectStoreClient,
    key: str,
    seed: str,
    total: int,
    mode: PartChecksumMode,
    *,
    max_rounds: int = 20,
) -> str:
    upload_id = client.create_multipart(key, checksum=mode)
    for _ in range(max_rounds):
        have = {p.part_number for p in client.list_parts(key, upload_id)}
        todo = [n for n in range(1, part_count(total) + 1) if n not in have]
        if not todo:
            client.complete(key, upload_id, client.list_parts(key, upload_id), expected_size=total)
            return upload_id
        for number in todo:
            try:
                status = put_part(
                    client, key, upload_id, number, segment_part(seed, number, total), mode
                )
            except (OSError, http.client.HTTPException, urllib.error.URLError):
                break
            assert status == 200
    raise AssertionError("upload did not finish")


def put_attempts(server: FakeS3Server) -> dict[int, int]:
    counts: dict[int, int] = {}
    for method, target in server.requests:
        if method == "PUT" and "partNumber=" in target:
            number = int(target.split("partNumber=")[1].split("&")[0])
            counts[number] = counts.get(number, 0) + 1
    return counts


def test_round_trip_with_per_part_sha256(s3: FakeS3Server) -> None:
    client = s3.client()
    seed = "round-trip"
    total = PART + 123_456
    upload_id = client.create_multipart(KEY)
    assert put_part(client, KEY, upload_id, 1, segment_part(seed, 1, total), "sha256") == 200
    assert put_part(client, KEY, upload_id, 2, segment_part(seed, 2, total), "sha256") == 200
    parts = client.list_parts(KEY, upload_id)
    assert [p.part_number for p in parts] == [1, 2]
    assert [p.size for p in parts] == [PART, 123_456]
    assert all(p.checksum_sha256 for p in parts)
    etag = client.complete(KEY, upload_id, parts, expected_size=total)
    assert etag.strip('"').endswith("-2")
    assert client.head_object_size(KEY) == total
    assert s3.objects[KEY].sha256_hex == synthetic_sha256(seed, total)
    assert s3.open_uploads() == []


def test_presigned_part_url_ignores_the_cdn_endpoint(s3: FakeS3Server) -> None:
    cfg = replace(s3.config(), cdn_endpoint="https://cdn.example.test")
    client = ObjectStoreClient(cfg)
    upload_id = client.create_multipart(KEY)
    data = b"x" * 10
    url = client.presign_upload_part(
        KEY,
        upload_id,
        1,
        expires_in=60,
        content_length=len(data),
        checksum_sha256_b64=part_checksum_b64("sha256", data),
    )
    assert url.startswith(s3.endpoint_url)
    assert "x-amz-checksum-sha256" in url


def test_exactly_one_integrity_argument_is_required(s3: FakeS3Server) -> None:
    client = s3.client()
    with pytest.raises(ValueError):
        client.presign_upload_part(KEY, "u", 1, expires_in=60, content_length=1)
    with pytest.raises(ValueError):
        client.presign_upload_part(
            KEY,
            "u",
            1,
            expires_in=60,
            content_length=1,
            checksum_sha256_b64="a",
            content_md5_b64="b",
        )
    assert upload_part_headers(content_md5_b64="b") == {"Content-MD5": "b"}


def test_a_wrong_digest_is_refused_by_the_store(s3: FakeS3Server) -> None:
    client = s3.client()
    upload_id = client.create_multipart(KEY)
    data = b"y" * 64
    url = client.presign_upload_part(
        KEY,
        upload_id,
        1,
        expires_in=60,
        content_length=len(data),
        checksum_sha256_b64=part_checksum_b64("sha256", b"other"),
    )
    status = put_url(
        url, data, upload_part_headers(checksum_sha256_b64=part_checksum_b64("sha256", b"other"))
    )
    assert status == 400
    assert client.list_parts(KEY, upload_id) == []


def test_probe_reports_sha256_where_the_store_echoes_it(s3: FakeS3Server) -> None:
    client = s3.client()
    assert client.probe_part_checksum_mode() == "sha256"
    assert s3.open_uploads() == []
    before = len(s3.requests)
    assert client.probe_part_checksum_mode() == "sha256"
    assert len(s3.requests) == before


def test_probe_falls_back_to_md5_when_the_store_does_not_echo() -> None:
    with FakeS3Server("minio") as server:
        client = server.client()
        assert client.probe_part_checksum_mode() == "md5"
        assert server.open_uploads() == []


def test_probe_falls_back_to_md5_when_the_algorithm_is_refused() -> None:
    with FakeS3Server("s3") as server:
        server.reject_checksum_algorithm = True
        client = server.client()
        assert client.probe_part_checksum_mode() == "md5"
        assert server.open_uploads() == []


@pytest.mark.parametrize("status", [403, 500, 503])
def test_probe_does_not_turn_a_refusal_or_server_error_into_md5(status: int) -> None:
    with FakeS3Server("s3") as server:
        server.inject(
            method="POST", path_contains="uploads", kind="status", status=status, times=50
        )
        client = server.client()
        with pytest.raises(ClientError):
            client.probe_part_checksum_mode()
        server.faults.clear()
        assert client.probe_part_checksum_mode() == "sha256"
        assert server.open_uploads() == []


def test_probe_does_not_cache_a_failure_and_still_answers_md5_for_a_plain_store() -> None:
    with FakeS3Server("minio") as server:
        server.inject(method="PUT", path_contains="partNumber", kind="status", status=500, times=50)
        client = server.client()
        with pytest.raises(ClientError):
            client.probe_part_checksum_mode()
        assert server.open_uploads() == []
        server.faults.clear()
        assert client.probe_part_checksum_mode() == "md5"


@pytest.mark.parametrize("number", [0, -1, 10_001, True])
def test_presign_upload_part_refuses_a_part_number_outside_the_s3_range(
    s3: FakeS3Server, number: int
) -> None:
    client = s3.client()
    with pytest.raises(MultipartPartSizeError, match="part number"):
        client.presign_upload_part(
            KEY,
            "upload",
            number,
            expires_in=PRESIGN_TTL,
            content_length=10,
            checksum_sha256_b64=part_checksum_b64("sha256", b"x"),
        )


@pytest.mark.parametrize("length", [0, -1, PART + 1])
def test_presign_upload_part_refuses_a_part_longer_than_16_mib_or_empty(
    s3: FakeS3Server, length: int
) -> None:
    client = s3.client()
    with pytest.raises(MultipartPartSizeError, match="a part must be"):
        client.presign_upload_part(
            KEY,
            "upload",
            1,
            expires_in=PRESIGN_TTL,
            content_length=length,
            checksum_sha256_b64=part_checksum_b64("sha256", b"x"),
        )
    client.presign_upload_part(
        KEY,
        "upload",
        10_000,
        expires_in=PRESIGN_TTL,
        content_length=PART,
        checksum_sha256_b64=part_checksum_b64("sha256", b"x"),
    )


def test_probe_does_not_swallow_an_unreachable_store() -> None:
    server = FakeS3Server("s3").start()
    client = server.client()
    server.stop()
    with pytest.raises(Exception) as err:
        client.probe_part_checksum_mode()
    assert not isinstance(getattr(err.value, "response", None), dict)


def test_md5_mode_round_trip_on_the_minio_profile() -> None:
    with FakeS3Server("minio") as server:
        client = server.client()
        mode = client.probe_part_checksum_mode()
        seed = "md5-path"
        total = PART + 99
        upload_with_resume(client, KEY, seed, total, mode)
        assert server.objects[KEY].sha256_hex == synthetic_sha256(seed, total)


def test_md5_mode_rejects_a_corrupted_part() -> None:
    with FakeS3Server("minio") as server:
        client = server.client()
        upload_id = client.create_multipart(KEY, checksum="md5")
        data = b"z" * 32
        url = client.presign_upload_part(
            KEY,
            upload_id,
            1,
            expires_in=60,
            content_length=len(data),
            content_md5_b64=part_checksum_b64("md5", data),
        )
        headers = upload_part_headers(content_md5_b64=part_checksum_b64("md5", data))
        assert put_url(url, b"Z" * 32, headers) == 400


def test_list_parts_paginates_in_order_without_duplicates() -> None:
    with FakeS3Server("s3", list_page_size=2) as server:
        client = server.client()
        upload_id = client.create_multipart(KEY)
        for number in (5, 1, 3, 2, 4, 3):
            data = bytes([number]) * 7
            assert put_part(client, KEY, upload_id, number, data, "sha256") == 200
        parts = client.list_parts(KEY, upload_id)
        assert [p.part_number for p in parts] == [1, 2, 3, 4, 5]
        pages = [t for m, t in server.requests if m == "GET" and "part-number-marker" in t]
        assert len(pages) >= 2


def test_list_multipart_uploads_and_pending_bytes_paginate() -> None:
    with FakeS3Server("s3", list_page_size=2) as server:
        client = server.client()
        ids = []
        for index in range(3):
            key = f"rec-uploads/s1/video/p_a/0/{index}-0123456789abcdef.mp4"
            upload_id = client.create_multipart(key)
            ids.append((key, upload_id))
            put_part(client, key, upload_id, 1, b"a" * (10 + index), "sha256")
        other = client.create_multipart("review/other.mp4")
        put_part(client, "review/other.mp4", other, 1, b"b" * 1000, "sha256")
        refs = client.list_multipart_uploads("rec-uploads/s1/video/")
        assert {(r.object_key, r.upload_id) for r in refs} == set(ids)
        assert client.pending_multipart_bytes("rec-uploads/s1/video/") == 10 + 11 + 12
        assert client.pending_multipart_bytes("rec-uploads/none/") == 0


def full_part(number: int, size: int = PART) -> MultipartPart:
    return MultipartPart(number, size, f"etag{number}", None)


def test_complete_refuses_unequal_gapped_or_empty_part_lists(s3: FakeS3Server) -> None:
    client = s3.client()
    with pytest.raises(MultipartIncompleteError) as empty:
        client.complete(KEY, "u", [])
    assert empty.value.missing == [1]
    with pytest.raises(MultipartIncompleteError) as gap:
        client.complete(KEY, "u", [full_part(1), full_part(4, 5)])
    assert gap.value.missing == [2, 3]
    with pytest.raises(MultipartIncompleteError):
        client.complete(KEY, "u", [full_part(2, 5)])
    with pytest.raises(MultipartPartSizeError):
        client.complete(KEY, "u", [full_part(1, PART - 1), full_part(2, 5)])
    with pytest.raises(MultipartPartSizeError):
        client.complete(KEY, "u", [full_part(1), full_part(2, PART + 1)])
    with pytest.raises(MultipartPartSizeError):
        client.complete(KEY, "u", [full_part(1), full_part(1)])
    with pytest.raises(MultipartPartSizeError):
        client.complete(KEY, "u", [full_part(1), full_part(2, 5)], expected_size=PART + 6)
    assert not [t for m, t in s3.requests if m == "POST"]


def test_complete_checks_the_declared_size_against_the_parts(s3: FakeS3Server) -> None:
    client = s3.client()
    upload_id = client.create_multipart(KEY)
    put_part(client, KEY, upload_id, 1, b"q" * 100, "sha256")
    parts = client.list_parts(KEY, upload_id)
    with pytest.raises(MultipartPartSizeError):
        client.complete(KEY, upload_id, parts, expected_size=101)
    assert client.complete(KEY, upload_id, parts, expected_size=100)


def test_an_upload_the_store_forgot_is_reported_as_gone(s3: FakeS3Server) -> None:
    client = s3.client()
    upload_id = client.create_multipart(KEY)
    put_part(client, KEY, upload_id, 1, b"q" * 100, "sha256")
    parts = client.list_parts(KEY, upload_id)
    client.abort(KEY, upload_id)
    client.abort(KEY, upload_id)
    with pytest.raises(MultipartUploadGoneError):
        client.list_parts(KEY, upload_id)
    with pytest.raises(MultipartUploadGoneError):
        client.complete(KEY, upload_id, parts)


def test_three_forced_drops_resume_through_list_parts(s3: FakeS3Server) -> None:
    client = s3.client()
    seed = "forced-drops"
    total = 3 * PART + 3 * MIB
    s3.inject(method="PUT", path_contains="partNumber=2", kind="drop", after_bytes=MIB)
    s3.inject(method="PUT", path_contains="partNumber=3", kind="drop", after_bytes=0)
    s3.inject(method="PUT", path_contains="partNumber=4", kind="drop", after_bytes=MIB // 2)
    upload_with_resume(client, KEY, seed, total, "sha256")
    assert put_attempts(s3) == {1: 1, 2: 2, 3: 2, 4: 2}
    assert s3.objects[KEY].size == total
    assert s3.objects[KEY].sha256_hex == synthetic_sha256(seed, total)
    assert s3.open_uploads() == []


def test_a_server_error_part_is_retried_alone(s3: FakeS3Server) -> None:
    client = s3.client()
    total = PART + 5
    s3.inject(method="PUT", path_contains="partNumber=1", kind="status", status=503)
    upload_id = client.create_multipart(KEY)
    assert put_part(client, KEY, upload_id, 1, segment_part("e5", 1, total), "sha256") == 503
    assert client.list_parts(KEY, upload_id) == []
    assert put_part(client, KEY, upload_id, 1, segment_part("e5", 1, total), "sha256") == 200


def test_an_expired_presign_is_refused_and_a_fresh_one_for_that_part_works(
    s3: FakeS3Server,
) -> None:
    client = s3.client()
    upload_id = client.create_multipart(KEY)
    data = b"t" * 50
    kwargs = {"checksum_sha256_b64": part_checksum_b64("sha256", data)}
    stale = client.presign_upload_part(
        KEY, upload_id, 1, expires_in=60, content_length=len(data), **kwargs
    )
    real_clock = s3.clock
    s3.clock = lambda: real_clock() + 3600
    assert put_url(stale, data, upload_part_headers(**kwargs)) == 403
    s3.clock = real_clock
    fresh = client.presign_upload_part(
        KEY, upload_id, 1, expires_in=60, content_length=len(data), **kwargs
    )
    assert put_url(fresh, data, upload_part_headers(**kwargs)) == 200
    assert [p.part_number for p in client.list_parts(KEY, upload_id)] == [1]


def test_r2_profile_refuses_unequal_parts_the_client_never_makes() -> None:
    with FakeS3Server("r2") as server:
        client = server.client()
        upload_id = client.create_multipart(KEY)
        put_part(client, KEY, upload_id, 1, b"a" * (6 * MIB), "sha256")
        put_part(client, KEY, upload_id, 2, b"b" * (7 * MIB), "sha256")
        put_part(client, KEY, upload_id, 3, b"c" * 10, "sha256")
        listed = client.list_parts(KEY, upload_id)
        with pytest.raises(MultipartPartSizeError):
            client.complete(KEY, upload_id, listed)
        raw_parts = [
            {"PartNumber": p.part_number, "ETag": p.etag, "ChecksumSHA256": p.checksum_sha256}
            for p in listed
        ]
        with pytest.raises(Exception) as err:
            client._client.complete_multipart_upload(
                Bucket=server.bucket,
                Key=KEY,
                UploadId=upload_id,
                MultipartUpload={"Parts": raw_parts},
            )
        assert err.value.response["Error"]["Code"] == "InvalidPart"  # type: ignore[attr-defined]


def test_r2_profile_needs_checksums_at_complete_and_the_client_sends_them() -> None:
    with FakeS3Server("r2") as server:
        client = server.client()
        upload_id = client.create_multipart(KEY)
        put_part(client, KEY, upload_id, 1, b"a" * 10, "sha256")
        listed = client.list_parts(KEY, upload_id)
        bare = [MultipartPart(p.part_number, p.size, p.etag, None) for p in listed]
        with pytest.raises(Exception) as err:
            client.complete(KEY, upload_id, bare)
        assert err.value.response["Error"]["Code"] == "InvalidRequest"  # type: ignore[attr-defined]
        assert client.complete(KEY, upload_id, listed, expected_size=10)


def test_the_client_never_sends_trailing_checksums() -> None:
    for name in ("r2", "minio"):
        with FakeS3Server(name) as server:
            client = server.client()
            client.upload_fileobj(io.BytesIO(b"hello"), "review/a.bin")
            assert server.objects["review/a.bin"].size == 5
            assert client.head_object_size("review/a.bin") == 5
            assert client.download_bytes("review/a.bin", max_bytes=100) == b"hello"
            assert client.object_exists("review/a.bin")
            client.delete_object("review/a.bin")
            assert not client.object_exists("review/a.bin")


def test_the_default_botocore_checksums_would_break_r2_and_minio() -> None:
    import boto3
    import botocore.exceptions
    from botocore.client import Config

    for name in ("r2", "minio"):
        with FakeS3Server(name) as server:
            cfg = server.config()
            raw = boto3.client(
                "s3",
                endpoint_url=cfg.endpoint_url,
                region_name=cfg.region,
                aws_access_key_id=cfg.access_key_id,
                aws_secret_access_key=cfg.secret_access_key,
                config=Config(signature_version="s3v4"),
            )
            with pytest.raises(botocore.exceptions.ClientError):
                raw.upload_fileobj(io.BytesIO(b"hello"), cfg.bucket, "review/a.bin")


@pytest.mark.slow
@pytest.mark.skipif(
    not os.environ.get("PODCAST_TEST_FULL_UPLOAD"),
    reason="set PODCAST_TEST_FULL_UPLOAD to the segment count (24 for 2 h)",
)
def test_two_hour_4k_set_with_three_drops_lands_complete() -> None:
    with FakeS3Server("r2", keep_object_bytes=False) as server:
        client = server.client()
        total = 1_300_000_000
        for index in range(int(os.environ.get("PODCAST_TEST_FULL_UPLOAD", "24"))):
            key = f"rec-uploads/s1/video/p_a/0/{index}-0123456789abcdef.mp4"
            if index in (0, 1, 2):
                server.inject(method="PUT", path_contains=f"{key}?partNumber=7", kind="drop")
            seed = f"seg{index}"
            upload_with_resume(client, key, seed, total, "sha256")
            assert server.objects[key].size == total
            assert server.objects[key].sha256_hex == synthetic_sha256(seed, total)


def test_head_object_reports_size_and_etag_or_none(s3: FakeS3Server) -> None:
    client = s3.client()
    obj = s3.add_generated_object(KEY, 1234, "head")
    head = client.head_object(KEY)
    assert head is not None
    assert head.size == 1234
    assert head.etag.strip('"') == obj.etag
    assert client.head_object("rec-uploads/none") is None


def test_get_range_fills_the_buffer_and_pins_the_etag(s3: FakeS3Server) -> None:
    client = s3.client()
    s3.add_generated_object(KEY, 5 * MIB, "range")
    head = client.head_object(KEY)
    assert head is not None
    buffer = bytearray(2 * MIB)
    got = client.get_range(KEY, MIB, 2 * MIB + 99, if_match=head.etag, into=memoryview(buffer))
    assert got.length == MIB + 100
    assert got.total == 5 * MIB
    assert got.etag == head.etag
    assert bytes(buffer[: got.length]) == synthetic_bytes("range", MIB, MIB + 100)
    with pytest.raises(ObjectChangedError):
        client.get_range(KEY, 0, 9, if_match='"stale"', into=memoryview(buffer))
    with pytest.raises(ValueError):
        client.get_range(KEY, 0, 3 * MIB, if_match=head.etag, into=memoryview(buffer))
    with pytest.raises(FileNotFoundError):
        client.get_range("rec-uploads/none", 0, 9, if_match=head.etag, into=memoryview(buffer))


def test_get_range_reports_a_dropped_body_as_retryable(s3: FakeS3Server) -> None:
    client = s3.client()
    s3.add_generated_object(KEY, 3 * MIB, "drop")
    head = client.head_object(KEY)
    assert head is not None
    s3.inject(method="GET", path_contains=KEY, kind="drop", after_bytes=MIB)
    with pytest.raises(RangeReadError):
        client.get_range(
            KEY, 0, 2 * MIB - 1, if_match=head.etag, into=memoryview(bytearray(2 * MIB))
        )

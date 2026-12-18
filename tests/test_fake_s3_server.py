from __future__ import annotations

import http.client
import urllib.request

import pytest
from tests.fake_s3_server import MIB, PROFILES, FakeS3Server, synthetic_bytes, synthetic_sha256

from podcast_mcp.util.object_store import ObjectStoreClient

LIFECYCLE_FILTERED = {
    "Rules": [
        {
            "ID": "r",
            "Status": "Enabled",
            "Filter": {"Prefix": "rec-uploads/"},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
        }
    ]
}
LIFECYCLE_LEGACY = {
    "Rules": [
        {
            "ID": "r",
            "Status": "Enabled",
            "Prefix": "rec-uploads/",
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
        }
    ]
}


def raw(server: FakeS3Server):
    return ObjectStoreClient(server.config())._client


def test_the_three_profiles_pin_the_documented_differences() -> None:
    assert set(PROFILES) == {"s3", "r2", "minio"}
    assert PROFILES["s3"].echoes_part_checksums and not PROFILES["s3"].equal_parts
    assert PROFILES["r2"].equal_parts and PROFILES["r2"].lifecycle_needs_filter
    assert not PROFILES["minio"].echoes_part_checksums
    assert not PROFILES["s3"].lifecycle_needs_filter


@pytest.mark.parametrize("profile", ["s3", "r2", "minio"])
def test_lifecycle_round_trips_a_filtered_rule(profile: str) -> None:
    with FakeS3Server(profile) as server:
        client = raw(server)
        with pytest.raises(Exception) as missing:
            client.get_bucket_lifecycle_configuration(Bucket=server.bucket)
        assert missing.value.response["Error"]["Code"] == "NoSuchLifecycleConfiguration"  # type: ignore[attr-defined]
        client.put_bucket_lifecycle_configuration(
            Bucket=server.bucket, LifecycleConfiguration=LIFECYCLE_FILTERED
        )
        got = client.get_bucket_lifecycle_configuration(Bucket=server.bucket)["Rules"]
        assert got[0]["Filter"] == {"Prefix": "rec-uploads/"}
        assert got[0]["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 3}


def test_only_the_r2_profile_refuses_a_legacy_prefix_rule() -> None:
    with FakeS3Server("r2") as server, pytest.raises(Exception) as err:
        raw(server).put_bucket_lifecycle_configuration(
            Bucket=server.bucket, LifecycleConfiguration=LIFECYCLE_LEGACY
        )
    assert err.value.response["Error"]["Code"] == "MalformedXML"  # type: ignore[attr-defined]
    with FakeS3Server("s3") as server:
        raw(server).put_bucket_lifecycle_configuration(
            Bucket=server.bucket, LifecycleConfiguration=LIFECYCLE_LEGACY
        )


def test_range_get_if_match_and_delete_over_a_generated_object() -> None:
    with FakeS3Server("s3") as server:
        server.add_generated_object("big", 5 * MIB, "seed")
        client = ObjectStoreClient(server.config())
        etag = server.objects["big"].etag
        resp = raw(server).get_object(
            Bucket=server.bucket, Key="big", Range="bytes=100-199", IfMatch=f'"{etag}"'
        )
        assert resp["Body"].read() == synthetic_bytes("seed", 100, 100)
        assert resp["ContentRange"] == f"bytes 100-199/{5 * MIB}"
        with pytest.raises(Exception) as err:
            raw(server).get_object(Bucket=server.bucket, Key="big", IfMatch='"other"')
        assert err.value.response["ResponseMetadata"]["HTTPStatusCode"] == 412  # type: ignore[attr-defined]
        assert client.head_object_size("big") == 5 * MIB
        assert synthetic_sha256("seed", 5 * MIB) == server.objects["big"].sha256_hex
        client.delete_object("big")
        assert client.head_object_size("big") is None


def test_a_dropped_get_is_short() -> None:
    with FakeS3Server("s3") as server:
        server.add_generated_object("big", 3 * MIB, "seed")
        server.inject(method="GET", path_contains="/big", kind="drop", after_bytes=MIB)
        url = ObjectStoreClient(server.config()).presigned_get_url("big", expires_in=60)
        with (
            urllib.request.urlopen(url, timeout=10) as resp,
            pytest.raises(http.client.IncompleteRead),
        ):
            resp.read()
        assert server.count("GET", "/big") == 1

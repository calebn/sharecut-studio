from __future__ import annotations

import pytest
from tests.fake_s3_server import FakeS3Server, put_url

from podcast_mcp.gui.routes.record_upload_http import record_upload_body_limit
from podcast_mcp.services.record import upload, upload_direct
from podcast_mcp.services.record import video_upload_caps as caps
from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.util.body_limits import RECORD_UPLOAD_MAX_PART_BYTES
from podcast_mcp.util.object_store import (
    MULTIPART_PART_BYTES,
    ObjectStoreClient,
    part_checksum_b64,
    upload_part_headers,
)

SHA = "a1" * 32
SESSION = "s1"
PID = "p_abc"
GIB = 1024**3
MIB = 1024**2


def test_video_caps_constants() -> None:
    assert caps.VIDEO_SEGMENT_MAX_BYTES == 4 * GIB
    assert caps.VIDEO_PART_BYTES == MULTIPART_PART_BYTES == 16 * MIB
    assert caps.VIDEO_MAX_PARTS == 256
    assert caps.VIDEO_PENDING_QUOTA_FACTOR == 2
    assert caps.VIDEO_PRESIGN_TTL_S == 900
    assert caps.video_pending_quota(10 * GIB) == 20 * GIB


def test_audio_caps_are_pinned_and_untouched_by_video() -> None:
    assert upload.RECORD_UPLOAD_MAX_PARTS == 256
    assert upload.RECORD_UPLOAD_MAX_ASSEMBLED == 512 * MIB
    assert upload.RECORD_UPLOAD_PENDING_QUOTA == 2 * 512 * MIB
    assert RECORD_UPLOAD_MAX_PART_BYTES == 5 * MIB
    assert upload_direct.DIRECT_UPLOAD_PRESIGN_TTL_S == 600
    assert record_upload_body_limit(None) == 5 * MIB
    assert record_upload_body_limit("keeper") == 5 * MIB


def test_the_audio_key_helper_still_refuses_video() -> None:
    with pytest.raises(RecordUploadError, match="invalid kind"):
        upload_direct.direct_upload_object_key(SESSION, "video", PID, 0, 0, 0, SHA)
    assert {upload.UPLOAD_KIND_KEEPER, upload.UPLOAD_KIND_ROOM_TONE} == upload_direct._VALID_KINDS


def test_a_segment_at_the_limit_passes_and_one_byte_more_is_refused() -> None:
    quota_room = 100 * GIB
    caps.check_video_segment(
        caps.VIDEO_SEGMENT_MAX_BYTES, pending_bytes=0, projected_bytes=quota_room
    )
    with pytest.raises(RecordUploadError, match="video segment too large"):
        caps.check_video_segment(
            caps.VIDEO_SEGMENT_MAX_BYTES + 1, pending_bytes=0, projected_bytes=quota_room
        )


def test_pending_plus_declared_over_twice_projected_is_refused() -> None:
    caps.check_video_segment(GIB, pending_bytes=GIB, projected_bytes=GIB)
    with pytest.raises(RecordUploadError, match="pending upload quota exceeded"):
        caps.check_video_segment(GIB + 1, pending_bytes=GIB, projected_bytes=GIB)


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "7"])
def test_declared_size_must_be_a_positive_integer(bad: object) -> None:
    with pytest.raises(RecordUploadError, match="invalid"):
        caps.check_video_segment(bad, pending_bytes=0, projected_bytes=GIB)  # type: ignore[arg-type]


def test_part_count_rounds_up() -> None:
    assert caps.video_part_count(1) == 1
    assert caps.video_part_count(16 * MIB) == 1
    assert caps.video_part_count(16 * MIB + 1) == 2
    assert caps.video_part_count(caps.VIDEO_SEGMENT_MAX_BYTES) == caps.VIDEO_MAX_PARTS


def test_video_key_is_built_and_verified() -> None:
    key = upload_direct.video_segment_object_key(SESSION, PID, 2, 7, SHA)
    assert key == f"rec-uploads/s1/video/p_abc/2/7-{SHA[:16]}.mp4"
    assert key.startswith(upload_direct.video_session_prefix(SESSION))
    kwargs = {
        "session_id": SESSION,
        "participant_id": PID,
        "take_index": 2,
        "segment_index": 7,
        "sha256": SHA,
    }
    assert upload_direct.verify_video_segment_key(key, **kwargs)
    assert not upload_direct.verify_video_segment_key(key + "x", **kwargs)
    assert not upload_direct.verify_video_segment_key(None, **kwargs)  # type: ignore[arg-type]
    assert not upload_direct.verify_video_segment_key(key, **{**kwargs, "sha256": "zz"})


@pytest.mark.parametrize(
    "args",
    [
        ("../x", PID, 0, 0, SHA),
        (SESSION, "bad", 0, 0, SHA),
        (SESSION, PID, -1, 0, SHA),
        (SESSION, PID, 0, True, SHA),
        (SESSION, PID, 0, 0, "short"),
    ],
)
def test_video_key_refuses_bad_fields(args: tuple[str, str, int, int, str]) -> None:
    with pytest.raises(RecordUploadError):
        upload_direct.video_segment_object_key(*args)


def plan(
    client: ObjectStoreClient, *, segment: int = 0, declared: int = 40 * MIB, projected: int = GIB
):
    return upload_direct.plan_video_multipart(
        client, SESSION, PID, 0, segment, declared, projected, SHA
    )


def test_plan_opens_one_multipart_upload_with_the_probed_checksum() -> None:
    with FakeS3Server("minio") as server:
        client = server.client()
        result = plan(client)
        assert result.checksum == "md5"
        assert result.part_bytes == 16 * MIB
        assert result.part_count == 3
        assert result.presign_ttl_s == 900
        assert not result.resumed
        assert [u.key for u in server.open_uploads()] == [result.object_key]


def test_plan_for_the_same_segment_resumes_the_open_upload() -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        first = plan(client)
        again = plan(client)
        assert again.resumed
        assert again.upload_id == first.upload_id
        assert len(server.open_uploads()) == 1


def test_pending_bytes_come_from_the_store_and_count_against_the_quota() -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        first = plan(client, segment=0, declared=3 * MIB, projected=3 * MIB)
        url = client.presign_upload_part(
            first.object_key,
            first.upload_id,
            1,
            expires_in=60,
            content_length=3 * MIB,
            checksum_sha256_b64=part_checksum_b64("sha256", b"x" * (3 * MIB)),
        )
        headers = upload_part_headers(
            checksum_sha256_b64=part_checksum_b64("sha256", b"x" * (3 * MIB))
        )
        assert put_url(url, b"x" * (3 * MIB), headers) == 200
        assert (
            client.pending_multipart_bytes(upload_direct.video_session_prefix(SESSION)) == 3 * MIB
        )
        plan(client, segment=1, declared=3 * MIB, projected=3 * MIB)
        with pytest.raises(RecordUploadError, match="pending upload quota exceeded"):
            plan(client, segment=2, declared=3 * MIB + 1, projected=3 * MIB)
        assert len(server.open_uploads()) == 2


def test_a_refused_plan_opens_nothing() -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        with pytest.raises(RecordUploadError, match="too large"):
            plan(client, declared=caps.VIDEO_SEGMENT_MAX_BYTES + 1, projected=100 * GIB)
        assert server.open_uploads() == []


def put_bytes(client: ObjectStoreClient, planned: upload_direct.VideoMultipartPlan, size: int):
    data = b"x" * size
    digest = part_checksum_b64("sha256", data)
    url = client.presign_upload_part(
        planned.object_key,
        planned.upload_id,
        1,
        expires_in=60,
        content_length=size,
        checksum_sha256_b64=digest,
    )
    assert put_url(url, data, upload_part_headers(checksum_sha256_b64=digest)) == 200


def test_a_resume_cannot_declare_more_than_the_segment_cap() -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        first = plan(client, declared=MIB, projected=GIB)
        for declared in (100 * GIB, caps.VIDEO_SEGMENT_MAX_BYTES + 1):
            with pytest.raises(RecordUploadError, match="video segment too large"):
                plan(client, declared=declared, projected=1000 * GIB)
        again = plan(client, declared=caps.VIDEO_SEGMENT_MAX_BYTES, projected=1000 * GIB)
        assert again.resumed
        assert again.upload_id == first.upload_id
        assert again.part_count == caps.VIDEO_MAX_PARTS


@pytest.mark.parametrize("bad", [0, -1, True])
def test_a_resume_must_declare_a_positive_size(bad: int) -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        plan(client, declared=MIB, projected=GIB)
        with pytest.raises(RecordUploadError, match="invalid declared_bytes"):
            plan(client, declared=bad, projected=GIB)
        assert len(server.open_uploads()) == 1


def test_a_resume_counts_pending_bytes_minus_its_own_against_the_quota() -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        first = plan(client, segment=0, declared=3 * MIB, projected=3 * MIB)
        put_bytes(client, first, 3 * MIB)
        other = plan(client, segment=1, declared=3 * MIB, projected=3 * MIB)
        put_bytes(client, other, 3 * MIB)
        again = plan(client, segment=0, declared=3 * MIB, projected=3 * MIB)
        assert again.resumed
        with pytest.raises(RecordUploadError, match="pending upload quota exceeded"):
            plan(client, segment=0, declared=3 * MIB + 1, projected=3 * MIB)
        assert len(server.open_uploads()) == 2

"""The host's folder for guest video looks like a bucket to the upload services (#6041)."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.services.record.upload_direct import (
    verify_video_segment_key,
    video_segment_object_key,
)
from podcast_mcp.services.record.video_peer_store import (
    STORE_DIR_NAME,
    PeerVideoStore,
    peer_segment_key,
)
from podcast_mcp.util.object_store import (
    MULTIPART_PART_BYTES,
    MultipartIncompleteError,
    MultipartPartSizeError,
    MultipartUploadGoneError,
    ObjectChangedError,
    ObjectRange,
    RangeReadError,
)

SLOT = ("s1", "p_ava", 2, 3, "ab" * 32)
KEY = video_segment_object_key(*SLOT, peer=True)
TAIL = b"tail"


@pytest.fixture
def store(tmp_path: Path) -> PeerVideoStore:
    return PeerVideoStore(tmp_path)


def fill(store: PeerVideoStore, upload_id: str, *, tail: bytes = TAIL) -> int:
    first = store.part_path(KEY, upload_id, 1)
    with first.open("wb") as handle:
        handle.truncate(MULTIPART_PART_BYTES)
        handle.seek(MULTIPART_PART_BYTES - 4)
        handle.write(b"head")
    store.part_path(KEY, upload_id, 2).write_bytes(tail)
    return MULTIPART_PART_BYTES + len(tail)


def completed(store: PeerVideoStore, *, tail: bytes = TAIL) -> tuple[str, int]:
    upload_id = store.create_multipart(KEY)
    size = fill(store, upload_id, tail=tail)
    store.complete(KEY, upload_id, store.list_parts(KEY, upload_id), expected_size=size)
    return upload_id, size


def test_a_key_names_its_store_and_its_slot() -> None:
    assert f"peer-uploads/s1/video/p_ava/2/3-{'ab' * 8}.mp4" == KEY
    assert peer_segment_key(KEY) == ("s1", 2, "p_ava", 3)
    names = dict(
        zip(
            ("session_id", "participant_id", "take_index", "segment_index", "sha256"),
            SLOT,
            strict=True,
        )
    )
    assert verify_video_segment_key(KEY, **names)
    assert not verify_video_segment_key(KEY, **{**names, "take_index": 1})


@pytest.mark.parametrize(
    "key",
    [
        KEY.replace("peer-", "rec-"),
        KEY.replace("s1", "../s1"),
        KEY.replace("p_ava", ".."),
        KEY + "/x",
    ],
)
def test_a_key_of_another_shape_reaches_no_file(store: PeerVideoStore, key: str) -> None:
    with pytest.raises(RecordUploadError):
        store.create_multipart(key)


def test_parts_are_listed_whole_and_an_ended_upload_is_gone(store: PeerVideoStore) -> None:
    upload_id = store.create_multipart(KEY)
    assert [ref.upload_id for ref in store.list_multipart_uploads(KEY)] == [upload_id]
    path = store.part_path(KEY, upload_id, 2)
    path.write_bytes(TAIL)
    path.with_name("00001.part.0.partial").write_bytes(b"half")
    assert [(p.part_number, p.size) for p in store.list_parts(KEY, upload_id)] == [(2, 4)]
    with pytest.raises(MultipartIncompleteError):
        store.complete(KEY, upload_id, store.list_parts(KEY, upload_id))
    store.abort(KEY, upload_id)
    store.abort(KEY, upload_id)
    with pytest.raises(MultipartUploadGoneError):
        store.list_parts(KEY, upload_id)


def test_a_completed_upload_reads_across_its_parts(store: PeerVideoStore) -> None:
    upload_id, size = completed(store)
    with pytest.raises(MultipartUploadGoneError):
        store.list_parts(KEY, upload_id)
    head = store.head_object(KEY)
    assert head is not None and (head.size, head.etag) == (size, upload_id)
    into = memoryview(bytearray(16))
    edge = MULTIPART_PART_BYTES
    got = store.get_range(KEY, edge - 4, edge + 3, if_match=head.etag, into=into)
    assert (got, bytes(into[:8])) == (ObjectRange(8, upload_id, size), b"headtail")
    got = store.get_range(KEY, edge + 1, edge + 2, if_match=head.etag, into=into)
    assert bytes(into[: got.length]) == b"ai"
    with pytest.raises(ValueError, match="range"):
        store.get_range(KEY, 0, 16, if_match=head.etag, into=into)
    with pytest.raises(RangeReadError):
        store.get_range(KEY, size - 1, size, if_match=head.etag, into=into)
    with pytest.raises(ObjectChangedError):
        store.get_range(KEY, 0, 1, if_match="other", into=into)
    store.delete_object(KEY)
    assert store.head_object(KEY) is None
    with pytest.raises(FileNotFoundError):
        store.get_range(KEY, 0, 1, if_match=head.etag, into=into)


def test_a_later_upload_takes_the_place_of_the_object_before(
    store: PeerVideoStore, tmp_path: Path
) -> None:
    first, _size = completed(store)
    second, size = completed(store, tail=b"other tail")
    head = store.head_object(KEY)
    assert head is not None and (head.size, head.etag) == (size, second) != (size, first)
    [folder] = (record_artifacts_dir(tmp_path) / STORE_DIR_NAME).iterdir()
    assert [entry.name for entry in folder.iterdir()] == [f"object-{second}"]


def test_completing_twice_says_the_upload_is_gone_and_keeps_the_object(
    store: PeerVideoStore,
) -> None:
    upload_id = store.create_multipart(KEY)
    size = fill(store, upload_id)
    parts = store.list_parts(KEY, upload_id)
    with pytest.raises(MultipartPartSizeError):
        store.complete(KEY, upload_id, parts, expected_size=size + 1)
    store.complete(KEY, upload_id, parts, expected_size=size)
    with pytest.raises(MultipartUploadGoneError):
        store.complete(KEY, upload_id, parts, expected_size=size)
    head = store.head_object(KEY)
    assert head is not None and head.size == size


def test_deleting_finishes_what_a_crash_left_half_deleted(
    store: PeerVideoStore, tmp_path: Path
) -> None:
    completed(store)
    root = record_artifacts_dir(tmp_path) / STORE_DIR_NAME
    [folder] = root.iterdir()
    (folder / "trash-1").mkdir()
    (folder / "trash-1" / "00001.part").write_bytes(TAIL)
    store.delete_object(KEY)
    assert list(root.iterdir()) == []


def test_a_sweep_lists_the_folders_before_it_asks_what_is_held(
    store: PeerVideoStore, tmp_path: Path
) -> None:
    store.sweep(lambda: pytest.fail("nothing to ask for"))
    completed(store)
    late = video_segment_object_key("s1", "p_ava", 2, 4, "cd" * 32, peer=True)

    def held() -> set[str]:
        store.create_multipart(late)
        return set()

    store.sweep(held)
    assert store.head_object(KEY) is None
    assert len(store.list_multipart_uploads(late)) == 1


def test_open_key_builds_parses_and_verifies() -> None:
    open_key = video_segment_object_key("s1", "p_ava", 2, 3, None, peer=True)
    assert open_key == "peer-uploads/s1/video/p_ava/2/3-open.mp4"
    assert video_segment_object_key("s1", "p_ava", 2, 3, "", peer=True) == open_key
    assert peer_segment_key(open_key) == ("s1", 2, "p_ava", 3)
    slot = {"session_id": "s1", "participant_id": "p_ava", "take_index": 2, "segment_index": 3}
    assert verify_video_segment_key(open_key, **slot, sha256=None)
    assert verify_video_segment_key(open_key, **slot, sha256="")
    assert verify_video_segment_key(open_key, **slot, sha256="ab" * 32, allow_open=True)
    assert not verify_video_segment_key(open_key, **slot, sha256="ab" * 32, allow_open=False)
    assert not verify_video_segment_key(open_key, **{**slot, "segment_index": 4}, sha256=None)
    assert not verify_video_segment_key(KEY, **slot, sha256=None)


def test_complete_drops_stale_tail_parts_after_shrink(
    store: PeerVideoStore, tmp_path: Path
) -> None:
    open_key = video_segment_object_key("s1", "p_ava", 2, 3, None, peer=True)
    upload_id = store.create_multipart(open_key)
    for part_num, byte in ((1, b"a"), (2, b"b"), (3, b"c")):
        store.part_path(open_key, upload_id, part_num).write_bytes(byte * MULTIPART_PART_BYTES)
    trimmed_tail = b"trimmed-end"
    store.part_path(open_key, upload_id, 2).write_bytes(trimmed_tail)
    expected_size = MULTIPART_PART_BYTES + len(trimmed_tail)
    keep_parts = [part for part in store.list_parts(open_key, upload_id) if part.part_number <= 2]
    store.complete(open_key, upload_id, keep_parts, expected_size=expected_size)
    head = store.head_object(open_key)
    assert head is not None and head.size == expected_size
    [folder] = (record_artifacts_dir(tmp_path) / STORE_DIR_NAME).iterdir()
    done = folder / f"object-{upload_id}"
    assert sorted(entry.name for entry in done.iterdir()) == ["00001.part", "00002.part"]
    into = memoryview(bytearray(len(trimmed_tail)))
    got = store.get_range(
        open_key, MULTIPART_PART_BYTES, expected_size - 1, if_match=head.etag, into=into
    )
    assert (got.length, bytes(into)) == (len(trimmed_tail), trimmed_tail)

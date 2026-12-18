"""Unit tests for the pure multipart upload, streamed download, and lifecycle engine (#6032)."""

from __future__ import annotations

import base64
import hashlib
import math
from collections.abc import Callable
from typing import Any, get_args

import pytest

from podcast_mcp.engines.video_multipart import (
    DOWNLOAD_RANGE_BYTES,
    DOWNLOAD_WINDOW_RANGES,
    INCOMPLETE_MULTIPART_ABORT_DAYS,
    MAX_MULTIPART_PARTS,
    MULTIPART_PART_SIZE_BYTES,
    REC_UPLOADS_EXPIRE_DAYS,
    REC_UPLOADS_PREFIX,
    SESSION_QUOTA_MULTIPLIER,
    VIDEO_SEGMENT_MAX_BYTES,
    ChecksumMode,
    DownloadLifecycleState,
    DownloadPauseSnapshot,
    DownloadRangeSpec,
    MediaKind,
    MultipartPartSpec,
    MultipartUploadPlan,
    SessionQuotaDecision,
    StreamedDownloadWindow,
    UploadedPartRecord,
    build_bucket_lifecycle_rules,
    build_complete_parts_manifest,
    evaluate_session_quota,
    plan_download_ranges,
    plan_missing_parts,
    plan_multipart_upload,
    select_part_checksum_mode,
)
from podcast_mcp.util.coded_error import CodedValueError

MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def _md5_hex(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _md5_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode("ascii")


def _state(window: StreamedDownloadWindow) -> DownloadLifecycleState:
    return window.state


class TestConstantsAndTypes:
    def test_canonical_constants_match_issue_6032(self) -> None:
        assert MULTIPART_PART_SIZE_BYTES == 16 * MIB
        assert MAX_MULTIPART_PARTS == 10_000
        assert VIDEO_SEGMENT_MAX_BYTES == 4 * GIB
        assert SESSION_QUOTA_MULTIPLIER == 2.0
        assert DOWNLOAD_RANGE_BYTES == 64 * MIB
        assert DOWNLOAD_WINDOW_RANGES == 2
        assert DOWNLOAD_RANGE_BYTES * DOWNLOAD_WINDOW_RANGES == 128 * MIB
        assert DOWNLOAD_RANGE_BYTES * DOWNLOAD_WINDOW_RANGES < 300 * MIB
        assert INCOMPLETE_MULTIPART_ABORT_DAYS == 3
        assert REC_UPLOADS_EXPIRE_DAYS == 14
        assert REC_UPLOADS_PREFIX == "rec-uploads/"

    def test_literal_type_aliases(self) -> None:
        assert get_args(MediaKind) == ("video", "audio")
        assert get_args(ChecksumMode) == ("sha256", "content_md5")
        assert get_args(DownloadLifecycleState) == (
            "downloading",
            "paused_disk_full",
            "verifying_sha256",
            "fsync_partial",
            "atomic_rename",
            "ack",
            "delete_remote",
            "completed",
            "failed",
        )


class TestChecksumModeAndUploadPlanner:
    def test_select_part_checksum_mode(self) -> None:
        assert select_part_checksum_mode(True) == "sha256"
        assert select_part_checksum_mode(False) == "content_md5"

    @pytest.mark.parametrize("bad", [1, 0, "true", None, []])
    def test_select_part_checksum_mode_rejects_non_bool(self, bad: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            select_part_checksum_mode(bad)
        assert exc_info.value.code == "invalid_arguments"

    def test_video_exact_4gib_boundary_produces_256_exact_16mib_parts(self) -> None:
        plan = plan_multipart_upload(VIDEO_SEGMENT_MAX_BYTES)
        assert plan.total_bytes == 4 * GIB
        assert plan.part_size_bytes == 16 * MIB
        assert plan.media_kind == "video"
        assert plan.checksum_mode == "sha256"
        assert plan.part_count == 256
        assert plan.parts[0] == MultipartPartSpec(1, 0, 16 * MIB - 1, 16 * MIB)
        assert plan.parts[-1] == MultipartPartSpec(256, 4 * GIB - 16 * MIB, 4 * GIB - 1, 16 * MIB)
        assert sum(p.size_bytes for p in plan.parts) == VIDEO_SEGMENT_MAX_BYTES

        for prev, curr in zip(plan.parts, plan.parts[1:], strict=False):
            assert curr.part_number == prev.part_number + 1
            assert curr.start_byte == prev.end_byte_inclusive + 1
            assert curr.end_byte_inclusive == curr.start_byte + curr.size_bytes - 1

        as_dict = plan.to_dict()
        assert as_dict["part_count"] == 256
        assert as_dict["parts"][0] == plan.parts[0].to_dict()

    def test_video_above_4gib_rejected_with_quota_exceeded(self) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            plan_multipart_upload(VIDEO_SEGMENT_MAX_BYTES + 1, media_kind="video")
        assert exc_info.value.code == "quota_exceeded"

    def test_audio_above_4gib_allowed_and_supports_md5_fallback(self) -> None:
        plan = plan_multipart_upload(
            VIDEO_SEGMENT_MAX_BYTES + 1,
            media_kind="audio",
            bucket_supports_sha256=False,
        )
        assert plan.media_kind == "audio"
        assert plan.checksum_mode == "content_md5"
        assert plan.part_count == 257
        assert plan.parts[-1] == MultipartPartSpec(
            257, VIDEO_SEGMENT_MAX_BYTES, VIDEO_SEGMENT_MAX_BYTES, 1
        )

    def test_explicit_max_segment_bytes_override(self) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            plan_multipart_upload(200, media_kind="audio", max_segment_bytes=100)
        assert exc_info.value.code == "quota_exceeded"

        plan = plan_multipart_upload(
            VIDEO_SEGMENT_MAX_BYTES + 1024,
            media_kind="video",
            max_segment_bytes=VIDEO_SEGMENT_MAX_BYTES + 1024,
        )
        assert plan.part_count == 257

    def test_max_multipart_parts_boundary(self) -> None:
        exact = plan_multipart_upload(MAX_MULTIPART_PARTS, media_kind="audio", part_size_bytes=1)
        assert exact.part_count == MAX_MULTIPART_PARTS

        with pytest.raises(CodedValueError) as exc_info:
            plan_multipart_upload(MAX_MULTIPART_PARTS + 1, media_kind="audio", part_size_bytes=1)
        assert exc_info.value.code == "invalid_arguments"

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"total_bytes": 0},
            {"total_bytes": -1},
            {"total_bytes": True},
            {"total_bytes": 100, "part_size_bytes": 0},
            {"total_bytes": 100, "part_size_bytes": False},
            {"total_bytes": 100, "media_kind": "subtitle"},
            {"total_bytes": 100, "bucket_supports_sha256": 1},
            {"total_bytes": 100, "max_segment_bytes": 0},
            {"total_bytes": 100, "max_segment_bytes": True},
        ],
    )
    def test_plan_multipart_upload_validation(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            plan_multipart_upload(**kwargs)
        assert exc_info.value.code == "invalid_arguments"


class TestMultipartResumeAndManifest:
    def test_two_hour_4k_segment_forced_drops_and_corrupted_parts_resume(self) -> None:
        # ~3.6 GiB synthetic segment (225 exact 16 MiB parts)
        total_bytes = 225 * MULTIPART_PART_SIZE_BYTES
        plan = plan_multipart_upload(total_bytes, media_kind="video", bucket_supports_sha256=True)
        assert plan.part_count == 225

        expected_checksums = {
            spec.part_number: _sha256_hex(f"4k-part-{spec.part_number}".encode())
            for spec in plan.parts
        }
        dropped_parts = {17, 112, 225}
        wrong_checksum_part = 42
        malformed_checksum_part = 43
        size_mismatch_part = 88
        wrong_mode_part = 90
        empty_etag_part = 91
        ctrl_etag_part = 92
        missing_checksum_part = 93

        uploaded: list[UploadedPartRecord] = []
        for spec in plan.parts:
            num = spec.part_number
            if num in dropped_parts:
                continue
            etag = f'"etag-{num}"'
            size = spec.size_bytes
            checksum: str | None = expected_checksums[num]
            mode: ChecksumMode | None = "sha256"

            if num == wrong_checksum_part:
                checksum = "0" * 64
            elif num == malformed_checksum_part:
                checksum = "not-a-valid-sha256"
            elif num == size_mismatch_part:
                size = spec.size_bytes - 1
            elif num == wrong_mode_part:
                mode = "content_md5"
            elif num == empty_etag_part:
                etag = '""'
            elif num == ctrl_etag_part:
                etag = '"etag-92\n"'
            elif num == missing_checksum_part:
                checksum = None
            elif num == 1:
                # Uppercase hex with spaces should still match normalized expected digest
                checksum = f"  {expected_checksums[num].upper()}  "
            elif num == 2:
                # Canonical base64 SHA-256 should match hex expected digest
                checksum = _sha256_b64(f"4k-part-{num}".encode())
                etag = f"etag-{num}"

            uploaded.append(
                UploadedPartRecord(
                    part_number=num,
                    size_bytes=size,
                    etag=etag,
                    checksum=checksum,
                    checksum_mode=mode,
                )
            )

        expected_missing = sorted(
            dropped_parts
            | {
                wrong_checksum_part,
                malformed_checksum_part,
                size_mismatch_part,
                wrong_mode_part,
                empty_etag_part,
                ctrl_etag_part,
                missing_checksum_part,
            }
        )
        missing = plan_missing_parts(plan, uploaded, expected_checksums=expected_checksums)
        assert [spec.part_number for spec in missing] == expected_missing

        # Manifest must fail closed until every missing/corrupted part is repaired
        with pytest.raises(CodedValueError) as exc_info:
            build_complete_parts_manifest(plan, uploaded, expected_checksums=expected_checksums)
        assert exc_info.value.code == "invalid_arguments"

        # Repair ONLY the returned missing/corrupted parts (idempotent resume)
        missing_nums = {spec.part_number for spec in missing}
        repaired = [rec for rec in uploaded if rec.part_number not in missing_nums]
        for spec in missing:
            repaired.append(
                UploadedPartRecord(
                    part_number=spec.part_number,
                    size_bytes=spec.size_bytes,
                    etag=f"repaired-etag-{spec.part_number}",
                    checksum=expected_checksums[spec.part_number],
                    checksum_mode="sha256",
                )
            )

        assert plan_missing_parts(plan, repaired, expected_checksums=expected_checksums) == ()
        manifest = build_complete_parts_manifest(
            plan, repaired, expected_checksums=expected_checksums
        )
        assert len(manifest) == 225
        assert [item["PartNumber"] for item in manifest] == list(range(1, 226))
        assert manifest[0] == {
            "PartNumber": 1,
            "ETag": '"etag-1"',
            "ChecksumSHA256": _sha256_b64(b"4k-part-1"),
        }
        assert manifest[1] == {
            "PartNumber": 2,
            "ETag": '"etag-2"',
            "ChecksumSHA256": _sha256_b64(b"4k-part-2"),
        }
        assert manifest[16] == {
            "PartNumber": 17,
            "ETag": '"repaired-etag-17"',
            "ChecksumSHA256": _sha256_b64(b"4k-part-17"),
        }

    def test_content_md5_mode_manifest_and_base64_validation(self) -> None:
        plan = plan_multipart_upload(
            30,
            media_kind="audio",
            bucket_supports_sha256=False,
            part_size_bytes=15,
        )
        expected = {
            1: _md5_b64(b"first-15-bytes!"),
            2: _md5_hex(b"second-15-bytes"),
        }
        uploaded = [
            UploadedPartRecord(1, 15, '"e1"', _md5_hex(b"first-15-bytes!"), "content_md5"),
            UploadedPartRecord(2, 15, "e2", _md5_b64(b"second-15-bytes"), "content_md5"),
        ]
        assert plan_missing_parts(plan, uploaded, expected_checksums=expected) == ()
        manifest = build_complete_parts_manifest(plan, uploaded, expected_checksums=expected)
        assert manifest == [
            {"PartNumber": 1, "ETag": '"e1"'},
            {"PartNumber": 2, "ETag": '"e2"'},
        ]

        # Non-canonical base64 padding bits (last char 'B' instead of 'A' for 0x00*16) rejected
        bad_b64_md5 = "AAAAAAAAAAAAAAAAAAAAAB=="
        with pytest.raises(CodedValueError) as exc_info:
            plan_missing_parts(plan, uploaded, expected_checksums={1: bad_b64_md5})
        assert exc_info.value.code == "invalid_arguments"

    def test_manifest_without_expected_checksums_rejects_malformed_record_checksum(self) -> None:
        plan = plan_multipart_upload(10, part_size_bytes=10)
        uploaded = [UploadedPartRecord(1, 10, '"e1"', checksum="corrupt")]
        assert [p.part_number for p in plan_missing_parts(plan, uploaded)] == [1]
        with pytest.raises(CodedValueError) as exc_info:
            build_complete_parts_manifest(plan, uploaded)
        assert exc_info.value.code == "invalid_arguments"

        clean_uploaded = [UploadedPartRecord(1, 10, '"e1"')]
        assert build_complete_parts_manifest(plan, clean_uploaded) == [
            {"PartNumber": 1, "ETag": '"e1"'}
        ]

    def test_resume_input_validation_errors(self) -> None:
        plan = plan_multipart_upload(20, part_size_bytes=10)
        good_rec = UploadedPartRecord(1, 10, '"e1"')

        # Duplicate part_number
        with pytest.raises(CodedValueError) as exc_info:
            plan_missing_parts(plan, [good_rec, UploadedPartRecord(1, 10, '"e1b"')])
        assert exc_info.value.code == "invalid_arguments"

        rec_ctor: Any = UploadedPartRecord
        bad_records: list[Any] = [
            "not-a-record",
            UploadedPartRecord(0, 10, '"e"'),
            UploadedPartRecord(3, 10, '"e"'),
            UploadedPartRecord(True, 10, '"e"'),
            UploadedPartRecord(1, -1, '"e"'),
            UploadedPartRecord(1, True, '"e"'),
            rec_ctor(1, 10, 123),
            rec_ctor(1, 10, '"e"', checksum=123),
            rec_ctor(1, 10, '"e"', checksum_mode="sha1"),
        ]
        for bad in bad_records:
            with pytest.raises(CodedValueError) as exc_info:
                plan_missing_parts(plan, [bad])
            assert exc_info.value.code == "invalid_arguments"

        bad_expected_maps: list[Any] = [
            "not-a-mapping",
            {0: "a" * 64},
            {3: "a" * 64},
            {True: "a" * 64},
            {1: "a" * 64 + "\n"},
            {1: "a" * 63},
            {1: "   "},
            {1: "a" * 64 + "\x00"},
            {1: 12345},
        ]
        for bad_map in bad_expected_maps:
            with pytest.raises(CodedValueError) as exc_info:
                plan_missing_parts(plan, [], expected_checksums=bad_map)
            assert exc_info.value.code == "invalid_arguments"

        bad_plan: Any = MultipartUploadPlan(10, 10, "video", "sha256", ())
        with pytest.raises(CodedValueError) as exc_info:
            plan_missing_parts(bad_plan, [])
        assert exc_info.value.code == "invalid_arguments"

        # Internal quote in ETag is treated as invalid/corrupted
        inner_quote = [UploadedPartRecord(1, 10, '"ab"cd"')]
        assert [p.part_number for p in plan_missing_parts(plan, inner_quote)] == [1, 2]


class TestDownloadRangesAndStreamedWindow:
    def test_plan_download_ranges_64mib_and_resume_offset(self) -> None:
        ranges = plan_download_ranges(VIDEO_SEGMENT_MAX_BYTES)
        assert len(ranges) == 64
        assert ranges[0] == DownloadRangeSpec(0, 0, 64 * MIB - 1, 64 * MIB)
        assert ranges[0].http_range_header == f"bytes=0-{64 * MIB - 1}"
        assert ranges[0].to_dict()["http_range_header"] == ranges[0].http_range_header
        assert ranges[-1] == DownloadRangeSpec(63, 4 * GIB - 64 * MIB, 4 * GIB - 1, 64 * MIB)

        resumed = plan_download_ranges(100, range_size_bytes=30, start_offset_bytes=35)
        assert resumed == (
            DownloadRangeSpec(0, 35, 64, 30),
            DownloadRangeSpec(1, 65, 94, 30),
            DownloadRangeSpec(2, 95, 99, 5),
        )
        assert plan_download_ranges(100, range_size_bytes=30, start_offset_bytes=100) == ()

        for kwargs in (
            {"total_bytes": 0},
            {"total_bytes": True},
            {"total_bytes": 100, "range_size_bytes": 0},
            {"total_bytes": 100, "start_offset_bytes": -1},
            {"total_bytes": 100, "start_offset_bytes": 101},
        ):
            with pytest.raises(CodedValueError) as exc_info:
                plan_download_ranges(**kwargs)
            assert exc_info.value.code == "invalid_arguments"

    def test_streamed_window_default_memory_cap_under_300mib(self) -> None:
        window = StreamedDownloadWindow(
            VIDEO_SEGMENT_MAX_BYTES,
            expected_sha256="A" * 64,
        )
        assert window.total_bytes == VIDEO_SEGMENT_MAX_BYTES
        assert window.range_size_bytes == 64 * MIB
        assert window.max_buffered_ranges == 2
        assert window.max_window_bytes == 128 * MIB
        assert window.max_window_bytes < 300 * MIB
        assert len(window.ranges) == 64
        assert window.state == "downloading"
        assert window.project_mutated is False
        assert window.pause_snapshot is None
        assert len(window.next_requestable_ranges()) == 2

    def test_in_order_and_out_of_order_streaming_within_2_range_window(self) -> None:
        payload = bytes((i * 31 + 7) % 256 for i in range(45))
        expected = _sha256_hex(payload)
        window = StreamedDownloadWindow(
            len(payload),
            expected_sha256=expected.upper(),
            range_size_bytes=10,
            max_buffered_ranges=2,
        )

        written = bytearray()
        # Out-of-order: range 1 arrives before range 0
        assert window.accept_range(1, bytearray(payload[10:20])) == ()
        assert window.buffered_bytes == 10
        assert window.flushed_bytes == 0
        assert [r.range_index for r in window.next_requestable_ranges()] == [0]

        # Range 2 is outside active window [0, 2)
        with pytest.raises(CodedValueError) as exc_info:
            window.accept_range(2, payload[20:30])
        assert exc_info.value.code == "invalid_arguments"

        # Range 0 arrives -> flushes 0 and 1 in order
        ready = window.accept_range(0, memoryview(payload[0:10]))
        assert ready == (payload[0:10], payload[10:20])
        for chunk in ready:
            written.extend(chunk)
        assert window.buffered_bytes == 0
        assert window.flushed_bytes == 20
        assert window.next_flush_index == 2
        assert window.peak_buffered_bytes == 20
        assert window.peak_buffered_bytes <= window.max_window_bytes

        # In-order range 2, then out-of-order range 4 before range 3
        written.extend(b"".join(window.accept_range(2, payload[20:30])))
        assert window.accept_range(4, payload[40:45]) == ()
        written.extend(b"".join(window.accept_range(3, payload[30:40])))

        assert bytes(written) == payload
        assert _state(window) == "verifying_sha256"
        assert window.next_requestable_ranges() == ()
        assert window.peak_buffered_bytes <= window.max_window_bytes
        assert window.project_mutated is False

        digest = window.verify_sha256()
        assert digest == expected
        assert window.verified_sha256 == expected
        assert _state(window) == "fsync_partial"
        assert window.project_mutated is False

        window.mark_fsync_partial()
        assert _state(window) == "atomic_rename"
        assert window.project_mutated is False

        window.mark_atomic_rename()
        assert _state(window) == "ack"
        assert window.project_mutated is False

        window.mark_ack()
        assert _state(window) == "delete_remote"
        assert window.project_mutated is True

        window.mark_delete_remote()
        assert _state(window) == "completed"
        assert window.project_mutated is True

    def test_corrupted_sha256_fails_without_mutating_project(self) -> None:
        payload = b"0123456789abcdef"
        wrong_sha = _sha256_hex(b"different-bytes")
        window = StreamedDownloadWindow(len(payload), expected_sha256=wrong_sha, range_size_bytes=8)
        window.accept_range(0, payload[:8])
        window.accept_range(1, payload[8:])
        assert _state(window) == "verifying_sha256"

        with pytest.raises(CodedValueError) as exc_info:
            window.verify_sha256()
        assert exc_info.value.code == "checksum_mismatch"
        assert _state(window) == "failed"
        assert window.verified_sha256 is None
        assert window.project_mutated is False

        invalid_calls: tuple[Callable[[], Any], ...] = (
            lambda: window.accept_range(0, payload[:8]),
            window.pause_on_disk_full,
            window.resume_from_pause,
            window.verify_sha256,
            window.mark_fsync_partial,
            window.mark_atomic_rename,
            window.mark_ack,
            window.mark_delete_remote,
        )
        for fn in invalid_calls:
            with pytest.raises(CodedValueError) as err:
                fn()
            assert err.value.code == "invalid_state"

    def test_out_of_order_lifecycle_calls_rejected_at_every_stage(self) -> None:
        payload = b"abcdefgh"
        window = StreamedDownloadWindow(
            len(payload),
            expected_sha256=_sha256_hex(payload),
            range_size_bytes=8,
        )

        def assert_invalid_state(calls: tuple[Callable[[], Any], ...]) -> None:
            for call in calls:
                with pytest.raises(CodedValueError) as err:
                    call()
                assert err.value.code == "invalid_state"

        # During downloading: none of the post-download transitions or resume are valid
        assert_invalid_state(
            (
                window.resume_from_pause,
                window.verify_sha256,
                window.mark_fsync_partial,
                window.mark_atomic_rename,
                window.mark_ack,
                window.mark_delete_remote,
            )
        )

        window.accept_range(0, payload)
        assert_invalid_state(
            (
                window.mark_fsync_partial,
                window.mark_atomic_rename,
                window.mark_ack,
                window.mark_delete_remote,
            )
        )

        window.verify_sha256()
        assert_invalid_state(
            (window.mark_atomic_rename, window.mark_ack, window.mark_delete_remote)
        )

        window.mark_fsync_partial()
        assert_invalid_state(
            (window.pause_on_disk_full, window.mark_ack, window.mark_delete_remote)
        )

        window.mark_atomic_rename()
        assert_invalid_state((window.pause_on_disk_full, window.mark_delete_remote))

        window.mark_ack()
        assert_invalid_state((window.pause_on_disk_full, window.mark_ack))

        window.mark_delete_remote()
        assert_invalid_state((window.pause_on_disk_full,))

    def test_mid_download_pause_on_disk_full_and_resume_completes_cleanly(self) -> None:
        payload = bytes((i * 13 + 3) % 256 for i in range(35))
        expected = _sha256_hex(payload)
        window = StreamedDownloadWindow(
            len(payload),
            expected_sha256=expected,
            range_size_bytes=10,
            max_buffered_ranges=2,
        )

        written = bytearray()
        written.extend(b"".join(window.accept_range(0, payload[0:10])))
        # Buffer range 2 out-of-order before hitting disk full
        assert window.accept_range(2, payload[20:30]) == ()
        assert window.buffered_bytes == 10

        snapshot = window.pause_on_disk_full("disk_full_enospc")
        assert snapshot == DownloadPauseSnapshot(
            resume_from_byte=10,
            next_range_index=1,
            remaining_bytes=25,
            project_mutated=False,
            reason="disk_full_enospc",
        )
        assert snapshot.to_dict() == {
            "resume_from_byte": 10,
            "next_range_index": 1,
            "remaining_bytes": 25,
            "project_mutated": False,
            "reason": "disk_full_enospc",
        }
        assert window.pause_snapshot == snapshot
        assert _state(window) == "paused_disk_full"
        assert window.buffered_bytes == 0
        assert window.project_mutated is False
        assert window.next_requestable_ranges() == ()

        resumed = window.resume_from_pause()
        assert _state(window) == "downloading"
        assert [r.range_index for r in resumed] == [1, 2]

        for r in plan_download_ranges(len(payload), range_size_bytes=10)[1:]:
            written.extend(
                b"".join(
                    window.accept_range(
                        r.range_index, payload[r.start_byte : r.end_byte_inclusive + 1]
                    )
                )
            )
        assert bytes(written) == payload
        assert _state(window) == "verifying_sha256"

        # Pause from fsync_partial and resume back to verifying_sha256
        assert window.verify_sha256() == expected
        assert _state(window) == "fsync_partial"
        post_verify_pause = window.pause_on_disk_full("fsync_enospc")
        assert post_verify_pause.remaining_bytes == 0
        assert post_verify_pause.project_mutated is False
        assert window.verified_sha256 is None
        assert window.resume_from_pause() == ()
        assert _state(window) == "verifying_sha256"

        assert window.verify_sha256() == expected
        window.mark_fsync_partial()
        window.mark_atomic_rename()
        window.mark_ack()
        window.mark_delete_remote()
        assert _state(window) == "completed"
        assert window.project_mutated is True

    def test_accept_range_and_constructor_validation_matrix(self) -> None:
        valid_sha = "a" * 64
        window_ctor: Any = StreamedDownloadWindow
        bad_shas: list[Any] = ["a" * 63, "a" * 64 + "\n", "g" * 64, "a" * 63 + "\x00", 123]
        for bad_sha in bad_shas:
            with pytest.raises(CodedValueError) as exc_info:
                window_ctor(10, expected_sha256=bad_sha)
            assert exc_info.value.code == "invalid_arguments"

        window = StreamedDownloadWindow(20, expected_sha256=valid_sha, range_size_bytes=10)
        window.accept_range(1, b"1234567890")
        # Duplicate buffered range
        with pytest.raises(CodedValueError) as exc_info:
            window.accept_range(1, b"1234567890")
        assert exc_info.value.code == "invalid_arguments"

        # Truncated / oversized / non-bytes / bool index
        accept_any: Any = window.accept_range
        bad_inputs: list[tuple[Any, Any]] = [
            (0, b"short"),
            (0, b"too-long-payload"),
            (0, "string-not-bytes"),
            (False, b"1234567890"),
        ]
        for bad_idx, bad_payload in bad_inputs:
            with pytest.raises(CodedValueError) as exc_info:
                accept_any(bad_idx, bad_payload)
            assert exc_info.value.code == "invalid_arguments"

        # Invalid pause reasons
        pause_any: Any = window.pause_on_disk_full
        bad_reasons: list[Any] = ["", "   ", "disk\nfull", 123]
        for bad_reason in bad_reasons:
            with pytest.raises(CodedValueError) as exc_info:
                pause_any(bad_reason)
            assert exc_info.value.code == "invalid_arguments"


class TestBucketLifecycleRulesAndSessionQuota:
    def test_bucket_lifecycle_rules_defaults_and_custom(self) -> None:
        default_rules = build_bucket_lifecycle_rules()
        assert default_rules == {
            "Rules": [
                {
                    "ID": "sharecut-abort-incomplete-multipart",
                    "Status": "Enabled",
                    "Filter": {"Prefix": "rec-uploads/"},
                    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
                },
                {
                    "ID": "sharecut-expire-rec-uploads",
                    "Status": "Enabled",
                    "Filter": {"Prefix": "rec-uploads/"},
                    "Expiration": {"Days": 14},
                },
            ]
        }

        custom = build_bucket_lifecycle_rules(
            prefix="tenant-a/rec-uploads/",
            abort_incomplete_days=2,
            expire_days=2,
        )
        assert custom["Rules"][0]["Filter"] == {"Prefix": "tenant-a/rec-uploads/"}
        assert custom["Rules"][0]["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] == 2
        assert custom["Rules"][1]["Expiration"]["Days"] == 2

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"prefix": ""},
            {"prefix": "/rec-uploads/"},
            {"prefix": "rec-uploads"},
            {"prefix": "rec-uploads/../escape/"},
            {"prefix": "rec\\uploads/"},
            {"prefix": "rec-uploads/\n"},
            {"prefix": "rec-uploads//"},
            {"prefix": " rec-uploads/"},
            {"prefix": 123},
            {"abort_incomplete_days": 0},
            {"abort_incomplete_days": True},
            {"expire_days": 0},
            {"abort_incomplete_days": 5, "expire_days": 4},
        ],
    )
    def test_bucket_lifecycle_rules_validation(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            build_bucket_lifecycle_rules(**kwargs)
        assert exc_info.value.code == "invalid_arguments"

    def test_session_quota_video_allow_exact_boundary_and_denials(self) -> None:
        projected = 3 * GIB
        # Exact 4 GiB segment fitting within 2x * 3 GiB = 6 GiB
        ok = evaluate_session_quota(
            projected_session_bytes=projected,
            committed_bytes=1 * GIB,
            in_flight_bytes=1 * GIB,
            candidate_segment_bytes=VIDEO_SEGMENT_MAX_BYTES,
            media_kind="video",
        )
        assert ok == SessionQuotaDecision(
            allowed=True,
            reason="ok",
            media_kind="video",
            quota_bytes=6 * GIB,
            used_bytes=2 * GIB,
            candidate_bytes=4 * GIB,
            remaining_bytes=0,
        )
        assert ok.to_dict()["allowed"] is True

        # Exceeds 4 GiB segment cap even though session quota has headroom
        seg_cap = evaluate_session_quota(
            projected_session_bytes=10 * GIB,
            committed_bytes=0,
            in_flight_bytes=0,
            candidate_segment_bytes=VIDEO_SEGMENT_MAX_BYTES + 1,
            media_kind="video",
        )
        assert seg_cap.allowed is False
        assert seg_cap.reason == "segment_cap_exceeded"
        assert seg_cap.remaining_bytes == 20 * GIB

        # Fits segment cap but exceeds 2x session quota by 1 byte
        sess_cap = evaluate_session_quota(
            projected_session_bytes=projected,
            committed_bytes=2 * GIB,
            in_flight_bytes=1,
            candidate_segment_bytes=4 * GIB,
            media_kind="video",
        )
        assert sess_cap.allowed is False
        assert sess_cap.reason == "session_quota_exceeded"
        assert sess_cap.remaining_bytes == 4 * GIB - 1

        # Fractional multiplier uses math.floor
        frac = evaluate_session_quota(
            projected_session_bytes=5,
            committed_bytes=0,
            in_flight_bytes=0,
            candidate_segment_bytes=7,
            media_kind="video",
            multiplier=1.5,
        )
        assert frac.allowed is True
        assert frac.quota_bytes == 7
        assert frac.remaining_bytes == 0

    def test_session_quota_audio_unchanged_and_optional_caps(self) -> None:
        # Audio ignores video 4 GiB cap and 2x projected session cap by default
        passthrough = evaluate_session_quota(
            projected_session_bytes=0,
            committed_bytes=10 * GIB,
            in_flight_bytes=0,
            candidate_segment_bytes=VIDEO_SEGMENT_MAX_BYTES + 1024,
            media_kind="audio",
        )
        assert passthrough == SessionQuotaDecision(
            allowed=True,
            reason="ok",
            media_kind="audio",
            quota_bytes=None,
            used_bytes=10 * GIB,
            candidate_bytes=VIDEO_SEGMENT_MAX_BYTES + 1024,
            remaining_bytes=None,
        )

        # Optional audio caps are enforced when explicitly passed
        ok_capped = evaluate_session_quota(
            projected_session_bytes=0,
            committed_bytes=100,
            in_flight_bytes=50,
            candidate_segment_bytes=50,
            media_kind="audio",
            audio_segment_max_bytes=100,
            audio_session_cap_bytes=250,
        )
        assert ok_capped.allowed is True
        assert ok_capped.remaining_bytes == 50

        seg_denied = evaluate_session_quota(
            projected_session_bytes=0,
            committed_bytes=0,
            in_flight_bytes=0,
            candidate_segment_bytes=101,
            media_kind="audio",
            audio_segment_max_bytes=100,
        )
        assert seg_denied.allowed is False
        assert seg_denied.reason == "segment_cap_exceeded"
        assert seg_denied.remaining_bytes is None

        sess_denied = evaluate_session_quota(
            projected_session_bytes=0,
            committed_bytes=200,
            in_flight_bytes=1,
            candidate_segment_bytes=50,
            media_kind="audio",
            audio_session_cap_bytes=250,
        )
        assert sess_denied.allowed is False
        assert sess_denied.reason == "session_quota_exceeded"
        assert sess_denied.remaining_bytes == 49

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"projected_session_bytes": 0, "media_kind": "video"},
            {"projected_session_bytes": True, "media_kind": "video"},
            {"committed_bytes": -1},
            {"in_flight_bytes": False},
            {"candidate_segment_bytes": 0},
            {"multiplier": math.nan},
            {"multiplier": math.inf},
            {"multiplier": -math.inf},
            {"multiplier": 0.99},
            {"multiplier": True},
            {"video_segment_max_bytes": 0},
            {"audio_segment_max_bytes": 0, "media_kind": "audio"},
            {"audio_session_cap_bytes": 0, "media_kind": "audio"},
            {"media_kind": "unknown"},
        ],
    )
    def test_session_quota_validation_matrix(self, kwargs: dict[str, Any]) -> None:
        base: dict[str, Any] = {
            "projected_session_bytes": 1000,
            "committed_bytes": 0,
            "in_flight_bytes": 0,
            "candidate_segment_bytes": 100,
        }
        base.update(kwargs)
        with pytest.raises(CodedValueError) as exc_info:
            evaluate_session_quota(**base)
        assert exc_info.value.code == "invalid_arguments"

    def test_hardening_base64_manifest_etag_prefix_and_exact_quota_math(self) -> None:
        # 1. Exact arbitrary-precision quota math (no float64 rounding or OverflowError)
        huge = 2**60 + 1
        decision = evaluate_session_quota(
            projected_session_bytes=huge,
            committed_bytes=0,
            in_flight_bytes=0,
            candidate_segment_bytes=1024,
            multiplier=2.0,
        )
        assert decision.allowed is True
        assert decision.quota_bytes == 2 * huge

        # 2. Single-dot lifecycle prefix segments rejected
        for bad_prefix in ("./", "rec-uploads/./"):
            with pytest.raises(CodedValueError) as exc_info:
                build_bucket_lifecycle_rules(prefix=bad_prefix)
            assert exc_info.value.code == "invalid_arguments"

        # 3. ETags with whitespace, backslashes, unbalanced/multi quotes, or C1 controls rejected
        plan = plan_multipart_upload(10, part_size_bytes=10)
        for bad_etag in (
            "etag with space",
            r"etag\slash",
            '"etag1',
            'etag1"',
            '""etag1""',
            "etag\x80evil",
        ):
            missing = plan_missing_parts(plan, [UploadedPartRecord(1, 10, bad_etag)])
            assert [p.part_number for p in missing] == [1]

        # 4. C1 control chars rejected in lifecycle prefix; huge float multiplier raises CodedValueError
        with pytest.raises(CodedValueError) as exc_c1:
            build_bucket_lifecycle_rules(prefix="rec-uploads\x85/")
        assert exc_c1.value.code == "invalid_arguments"
        with pytest.raises(CodedValueError) as exc_ovf:
            evaluate_session_quota(
                projected_session_bytes=1000,
                committed_bytes=0,
                in_flight_bytes=0,
                candidate_segment_bytes=100,
                multiplier=10**400,
            )
        assert exc_ovf.value.code == "invalid_arguments"

        # 5. Forged/deserialized MultipartUploadPlan and non-sequence uploaded_parts rejected
        p1 = MultipartPartSpec(1, 0, 4, 5)
        p2 = MultipartPartSpec(2, 5, 9, 5)
        bad_parts: Any = "ab"
        forged_plans: list[Any] = [
            MultipartUploadPlan(10, 5, "video", "sha256", (p1, p1)),  # duplicate part_number
            MultipartUploadPlan(10, 5, "video", "sha256", (p2, p1)),  # out-of-order
            MultipartUploadPlan(10, 5, "video", "sha256", (p1, MultipartPartSpec(2, 6, 9, 4))),
            MultipartUploadPlan(11, 5, "video", "sha256", (p1, p2)),  # total mismatch
            MultipartUploadPlan(5, 5, "video", "sha256", (MultipartPartSpec(5, 0, 4, 5),)),
            MultipartUploadPlan(5, 5, "video", "sha256", bad_parts),
        ]
        for bad_plan in forged_plans:
            with pytest.raises(CodedValueError) as exc_p:
                plan_missing_parts(bad_plan, [])
            assert exc_p.value.code == "invalid_arguments"
            with pytest.raises(CodedValueError) as exc_m:
                build_complete_parts_manifest(bad_plan, [])
            assert exc_m.value.code == "invalid_arguments"
        bad_uploaded: Any = None
        with pytest.raises(CodedValueError) as exc_seq:
            plan_missing_parts(plan, bad_uploaded)
        assert exc_seq.value.code == "invalid_arguments"

        # 6. Released memoryview and non-byte itemsize memoryview raise CodedValueError
        from array import array

        raw = b"01234567"
        win = StreamedDownloadWindow(len(raw), expected_sha256=_sha256_hex(raw), range_size_bytes=8)
        released_mv = memoryview(bytearray(raw))
        released_mv.release()
        with pytest.raises(CodedValueError) as exc_rel:
            win.accept_range(0, released_mv)
        assert exc_rel.value.code == "invalid_arguments"
        int_mv = memoryview(array("I", [1, 2]))
        with pytest.raises(CodedValueError) as exc_item:
            win.accept_range(0, int_mv)
        assert exc_item.value.code == "invalid_arguments"

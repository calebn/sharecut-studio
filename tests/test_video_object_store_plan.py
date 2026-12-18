"""Unit tests for pure S3/R2/MinIO bucket-check, lifecycle diff, range guards, and keys (#6138)."""

from __future__ import annotations

from typing import Any, get_args

import pytest

from podcast_mcp.engines.video_multipart import (
    INCOMPLETE_MULTIPART_ABORT_DAYS,
    MAX_MULTIPART_PARTS,
    MULTIPART_PART_SIZE_BYTES,
    REC_UPLOADS_EXPIRE_DAYS,
    REC_UPLOADS_PREFIX,
    DownloadRangeSpec,
    build_bucket_lifecycle_rules,
    plan_download_ranges,
)
from podcast_mcp.engines.video_object_store_plan import (
    DEFAULT_MAX_PART_SIZE_BYTES,
    DEFAULT_MIN_PART_SIZE_BYTES,
    MAX_SEGMENT_INDEX,
    REQUIRED_CORS_METHODS,
    BucketCapabilityReport,
    BucketLifecycleDiff,
    BucketPartLimits,
    LifecycleDiffStatus,
    ObjectStoreProvider,
    ParsedRecordingUploadKey,
    RangeResponseValidation,
    build_range_request_headers,
    build_recording_upload_key,
    evaluate_bucket_capabilities,
    normalize_etag,
    parse_recording_upload_key,
    plan_bucket_lifecycle_diff,
    validate_range_response,
)
from podcast_mcp.util.coded_error import CodedValueError

MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024


def _forged_part_limits(
    max_part_count: Any = MAX_MULTIPART_PARTS,
    min_part_size_bytes: Any = DEFAULT_MIN_PART_SIZE_BYTES,
    max_part_size_bytes: Any = DEFAULT_MAX_PART_SIZE_BYTES,
) -> BucketPartLimits:
    obj = object.__new__(BucketPartLimits)
    object.__setattr__(obj, "max_part_count", max_part_count)
    object.__setattr__(obj, "min_part_size_bytes", min_part_size_bytes)
    object.__setattr__(obj, "max_part_size_bytes", max_part_size_bytes)
    return obj


def _forged_range_spec(
    range_index: Any = 0,
    start_byte: Any = 0,
    end_byte_inclusive: Any = 9,
    size_bytes: Any = 10,
) -> DownloadRangeSpec:
    obj = object.__new__(DownloadRangeSpec)
    object.__setattr__(obj, "range_index", range_index)
    object.__setattr__(obj, "start_byte", start_byte)
    object.__setattr__(obj, "end_byte_inclusive", end_byte_inclusive)
    object.__setattr__(obj, "size_bytes", size_bytes)
    return obj


class TestConstantsAndTypes:
    def test_constants_and_literal_aliases(self) -> None:
        assert DEFAULT_MIN_PART_SIZE_BYTES == 5 * MIB
        assert DEFAULT_MAX_PART_SIZE_BYTES == 5 * GIB
        assert REQUIRED_CORS_METHODS == ("PUT", "GET", "HEAD")
        assert MAX_SEGMENT_INDEX == 99_999
        assert get_args(ObjectStoreProvider) == ("s3", "r2", "minio", "custom")
        assert get_args(LifecycleDiffStatus) == ("up_to_date", "needs_update")

    def test_bucket_part_limits_defaults_and_to_dict(self) -> None:
        limits = BucketPartLimits()
        assert limits.to_dict() == {
            "max_part_count": MAX_MULTIPART_PARTS,
            "min_part_size_bytes": DEFAULT_MIN_PART_SIZE_BYTES,
            "max_part_size_bytes": DEFAULT_MAX_PART_SIZE_BYTES,
        }

    @pytest.mark.parametrize(
        ("kwargs",),
        [
            ({"max_part_count": 0},),
            ({"max_part_count": -1},),
            ({"max_part_count": True},),
            ({"min_part_size_bytes": 0},),
            ({"min_part_size_bytes": False},),
            ({"max_part_size_bytes": 0},),
            ({"max_part_size_bytes": True},),
            ({"min_part_size_bytes": 100, "max_part_size_bytes": 99},),
            ({"min_part_size_bytes": "5"},),
        ],
    )
    def test_bucket_part_limits_rejects_invalid_values(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            BucketPartLimits(**kwargs)
        assert exc_info.value.code == "invalid_arguments"


class TestNormalizeEtag:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ('"abc123"', "abc123"),
            ("abc123", "abc123"),
            ('  "d41d8cd98f00b204e9800998ecf8427e-16"  ', "d41d8cd98f00b204e9800998ecf8427e-16"),
            ("  etag-token_01  ", "etag-token_01"),
        ],
    )
    def test_accepts_strong_etags(self, raw: str, expected: str) -> None:
        assert normalize_etag(raw) == expected

    @pytest.mark.parametrize(
        "bad",
        [
            None,
            123,
            b'"abc"',
            "",
            "   ",
            'W/"abc"',
            'w/"abc"',
            "W/abc",
            "w/abc",
            '"',
            '"abc',
            'abc"',
            '""',
            '""abc""',
            'a"b',
            '"a b"',
            "a b",
            "a\u00a0b",
            "a\\b",
            '"abc\x00"',
            '"abc\r\n"',
            '"abc\t"',
            '"abc\x7f"',
            '"abc\x85"',
            '"abc\x9f"',
        ],
    )
    def test_rejects_malformed_weak_or_control_etags(self, bad: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            normalize_etag(bad)
        assert exc_info.value.code == "invalid_arguments"


class TestPlanBucketLifecycleDiff:
    def test_none_or_empty_reports_both_missing_and_is_idempotent(self) -> None:
        diff = plan_bucket_lifecycle_diff(None)
        assert isinstance(diff, BucketLifecycleDiff)
        assert diff.status == "needs_update"
        assert diff.prefix == REC_UPLOADS_PREFIX
        assert diff.missing_rule_ids == (
            "sharecut-abort-incomplete-multipart",
            "sharecut-expire-rec-uploads",
        )
        assert diff.drifted_rule_ids == ()
        assert diff.preserved_rule_count == 0
        assert diff.merged_rules == build_bucket_lifecycle_rules()

        again = plan_bucket_lifecycle_diff(diff.merged_rules)
        assert again.status == "up_to_date"
        assert again.missing_rule_ids == ()
        assert again.drifted_rule_ids == ()
        assert again.preserved_rule_count == 0
        assert again.merged_rules == diff.merged_rules

        as_dict = again.to_dict()
        as_dict["merged_rules"]["Rules"].append({"ID": "mutated"})
        assert len(again.merged_rules["Rules"]) == 2

    def test_accepts_sequence_and_preserves_unrelated_rules_via_deepcopy(self) -> None:
        user_other: dict[str, Any] = {
            "ID": "user-archive-other",
            "Status": "Enabled",
            "Filter": {"Prefix": "archives/"},
            "Expiration": {"Days": 365},
            "Nested": {"tags": ["keep"]},
        }
        user_same_prefix_transition: dict[str, Any] = {
            "ID": "user-rec-transition",
            "Status": "Enabled",
            "Filter": {"Prefix": REC_UPLOADS_PREFIX},
            "Transitions": [{"Days": 7, "StorageClass": "GLACIER"}],
        }
        user_whole_bucket: dict[str, Any] = {
            "ID": "user-bucket-wide",
            "Status": "Enabled",
            "Filter": {},
            "NoncurrentVersionExpiration": {"NoncurrentDays": 30},
        }
        existing: list[dict[str, Any]] = [
            user_other,
            user_same_prefix_transition,
            user_whole_bucket,
        ]
        diff = plan_bucket_lifecycle_diff(existing)
        assert diff.status == "needs_update"
        assert diff.preserved_rule_count == 3
        assert len(diff.merged_rules["Rules"]) == 5
        assert diff.merged_rules["Rules"][:3] == existing

        user_other["Nested"]["tags"].append("mutated")
        assert diff.merged_rules["Rules"][0]["Nested"]["tags"] == ["keep"]

        second = plan_bucket_lifecycle_diff(diff.merged_rules)
        assert second.status == "up_to_date"
        assert second.preserved_rule_count == 3
        assert len(second.merged_rules["Rules"]) == 5

    def test_recognizes_legacy_prefix_and_custom_ids(self) -> None:
        legacy_rules: list[dict[str, Any]] = [
            {
                "ID": "ops-abort",
                "Status": "Enabled",
                "Prefix": REC_UPLOADS_PREFIX,
                "AbortIncompleteMultipartUpload": {
                    "DaysAfterInitiation": INCOMPLETE_MULTIPART_ABORT_DAYS
                },
            },
            {
                "ID": None,
                "Status": "Enabled",
                "Prefix": REC_UPLOADS_PREFIX,
                "Expiration": {"Days": REC_UPLOADS_EXPIRE_DAYS},
            },
        ]
        diff = plan_bucket_lifecycle_diff(legacy_rules)
        assert diff.status == "up_to_date"
        assert diff.missing_rule_ids == ()
        assert diff.drifted_rule_ids == ()
        assert diff.preserved_rule_count == 0
        assert diff.merged_rules == {"Rules": legacy_rules}

    def test_distinguishes_drifted_vs_missing_and_keeps_valid_custom_rule(self) -> None:
        valid_abort = {
            "ID": "custom-valid-abort",
            "Status": "Enabled",
            "Filter": {"Prefix": REC_UPLOADS_PREFIX},
            "AbortIncompleteMultipartUpload": {
                "DaysAfterInitiation": INCOMPLETE_MULTIPART_ABORT_DAYS
            },
        }
        user_rule = {
            "ID": "user-keep",
            "Status": "Enabled",
            "Prefix": "logs/",
            "Expiration": {"Days": 90},
        }
        diff = plan_bucket_lifecycle_diff([user_rule, valid_abort])
        assert diff.status == "needs_update"
        assert diff.missing_rule_ids == ("sharecut-expire-rec-uploads",)
        assert diff.drifted_rule_ids == ()
        assert diff.preserved_rule_count == 1
        assert diff.merged_rules["Rules"][0] == user_rule
        assert diff.merged_rules["Rules"][1] == valid_abort
        assert diff.merged_rules["Rules"][2]["ID"] == "sharecut-expire-rec-uploads"

        assert plan_bucket_lifecycle_diff(diff.merged_rules).status == "up_to_date"

    @pytest.mark.parametrize(
        "drifted_abort",
        [
            {
                "ID": "sharecut-abort-incomplete-multipart",
                "Status": "Disabled",
                "Filter": {"Prefix": REC_UPLOADS_PREFIX},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
            },
            {
                "ID": "sharecut-abort-incomplete-multipart",
                "Status": "Enabled",
                "Filter": {"Prefix": REC_UPLOADS_PREFIX},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
            },
            {
                "ID": "sharecut-abort-incomplete-multipart",
                "Status": "Enabled",
                "Filter": {"Prefix": "other/"},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
            },
            {
                "ID": "sharecut-abort-incomplete-multipart",
                "Status": "Enabled",
                "Filter": {"Prefix": REC_UPLOADS_PREFIX, "ObjectSizeGreaterThan": 1024},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
            },
            {
                "ID": "sharecut-abort-incomplete-multipart",
                "Status": "Enabled",
                "Filter": {"Prefix": REC_UPLOADS_PREFIX},
                "AbortIncompleteMultipartUpload": "not-a-mapping",
            },
            {
                "ID": "ops-abort",
                "Status": "Enabled",
                "Filter": {"Prefix": REC_UPLOADS_PREFIX},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": True},
            },
        ],
    )
    def test_detects_drifted_abort_variants_including_bool_trap(
        self, drifted_abort: dict[str, Any]
    ) -> None:
        valid_expire = build_bucket_lifecycle_rules(abort_incomplete_days=1, expire_days=14)[
            "Rules"
        ][1]
        diff = plan_bucket_lifecycle_diff(
            [drifted_abort, valid_expire], abort_incomplete_days=1, expire_days=14
        )
        assert diff.status == "needs_update"
        assert diff.missing_rule_ids == ()
        assert diff.drifted_rule_ids == ("sharecut-abort-incomplete-multipart",)
        assert diff.preserved_rule_count == 0
        assert (
            plan_bucket_lifecycle_diff(
                diff.merged_rules, abort_incomplete_days=1, expire_days=14
            ).status
            == "up_to_date"
        )

    def test_combined_rule_drifting_on_one_action_replaces_both_without_loss(self) -> None:
        combined = {
            "ID": "combined-rec",
            "Status": "Enabled",
            "Filter": {"Prefix": REC_UPLOADS_PREFIX},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
            "Expiration": {"Days": 99},
        }
        diff = plan_bucket_lifecycle_diff([combined])
        assert diff.status == "needs_update"
        assert diff.missing_rule_ids == ()
        assert diff.drifted_rule_ids == ("sharecut-expire-rec-uploads",)
        assert diff.merged_rules == build_bucket_lifecycle_rules()
        assert plan_bucket_lifecycle_diff(diff.merged_rules).status == "up_to_date"

    def test_filter_present_takes_precedence_over_legacy_prefix(self) -> None:
        rule = {
            "ID": "dual-prefix",
            "Status": "Enabled",
            "Filter": {"Prefix": "other/"},
            "Prefix": REC_UPLOADS_PREFIX,
            "Expiration": {"Days": 14},
        }
        diff = plan_bucket_lifecycle_diff([rule])
        assert diff.preserved_rule_count == 1
        assert diff.missing_rule_ids == (
            "sharecut-abort-incomplete-multipart",
            "sharecut-expire-rec-uploads",
        )

    @pytest.mark.parametrize(
        "bad_existing",
        [
            "not-a-sequence",
            b"bytes",
            123,
            {},
            {"Rules": "not-a-seq"},
            {"Rules": b"bytes"},
            {"Rules\x00": []},
            [123],
            [{1: "bad-key"}],
            [{"ID\x07": "x"}],
            [{"ID": 42}],
            [{"ID": "bad\x85id"}],
            [{"ID": "r1", "Filter": "not-a-mapping"}],
            [{"ID": "r1", "Filter": {"Prefix\x1f": "rec-uploads/"}}],
            [{"ID": "r1", "Filter": {"Prefix": "rec-uploads/\x00"}}],
            [{"ID": "r1", "Filter": {"Prefix": 99}}],
            [{"ID": "r1", "Prefix": "rec-uploads/\x7f"}],
        ],
    )
    def test_rejects_malformed_existing_rules(self, bad_existing: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            plan_bucket_lifecycle_diff(bad_existing)
        assert exc_info.value.code == "invalid_arguments"


class TestEvaluateBucketCapabilities:
    def test_ready_s3_bucket_with_sha256_and_canonical_lifecycle(self) -> None:
        report = evaluate_bucket_capabilities(
            provider="s3",
            supports_multipart=True,
            supports_sha256_checksum=True,
            supports_content_md5=True,
            cors_allowed_methods=["put", "GET", " head "],
            cors_expose_headers=["ETag", "x-amz-request-id"],
            cors_allowed_origins=["https://studio.example"],
            lifecycle_rules_present=build_bucket_lifecycle_rules(),
        )
        assert isinstance(report, BucketCapabilityReport)
        assert report.provider == "s3"
        assert report.ready is True
        assert report.checksum_mode == "sha256"
        assert report.cors_ok is True
        assert report.lifecycle_ok is True
        assert report.part_size_ok is True
        assert report.blockers == ()
        assert report.warnings == ()

        as_dict = report.to_dict()
        assert as_dict["provider"] == "s3"
        assert as_dict["ready"] is True
        assert as_dict["lifecycle_diff"]["status"] == "up_to_date"
        as_dict["lifecycle_diff"]["merged_rules"]["Rules"].clear()
        assert len(report.lifecycle_diff.merged_rules["Rules"]) == 2

    def test_r2_minio_custom_warnings_do_not_block_readiness(self) -> None:
        report = evaluate_bucket_capabilities(
            provider="r2",
            supports_multipart=True,
            supports_sha256_checksum=False,
            supports_content_md5=True,
            cors_allowed_methods=("PUT", "GET", "HEAD", "OPTIONS"),
            cors_expose_headers=("etag",),
            cors_allowed_origins=("*",),
            lifecycle_rules_present=None,
            part_limits=BucketPartLimits(max_part_count=5_000),
        )
        assert report.provider == "r2"
        assert report.ready is True
        assert report.checksum_mode == "content_md5"
        assert report.cors_ok is True
        assert report.lifecycle_ok is False
        assert report.part_size_ok is True
        assert report.blockers == ()
        assert report.warnings == (
            "sha256_checksum_unavailable_using_content_md5",
            "cors_wildcard_origin",
            "reduced_max_part_count",
            "lifecycle_rules_need_setup",
        )

    def test_blockers_accumulate_cleanly(self) -> None:
        report = evaluate_bucket_capabilities(
            provider="minio",
            supports_multipart=False,
            supports_sha256_checksum=False,
            supports_content_md5=False,
            cors_allowed_methods=["GET"],
            cors_expose_headers=["Content-Length"],
            cors_allowed_origins=[],
            lifecycle_rules_present=build_bucket_lifecycle_rules(),
            part_limits=BucketPartLimits(
                max_part_count=MAX_MULTIPART_PARTS,
                min_part_size_bytes=MULTIPART_PART_SIZE_BYTES + 1,
                max_part_size_bytes=DEFAULT_MAX_PART_SIZE_BYTES,
            ),
        )
        assert report.provider == "minio"
        assert report.ready is False
        assert report.checksum_mode is None
        assert report.cors_ok is False
        assert report.lifecycle_ok is True
        assert report.part_size_ok is False
        assert report.blockers == (
            "multipart_uploads_unsupported",
            "no_supported_part_checksum",
            "cors_missing_required_methods",
            "cors_missing_etag_expose_header",
            "cors_missing_allowed_origins",
            "part_size_16mib_out_of_bucket_limits",
        )
        assert report.warnings == ()

    def test_custom_provider_and_blank_origin_and_max_part_size_too_small(self) -> None:
        report = evaluate_bucket_capabilities(
            provider="custom",
            supports_multipart=True,
            supports_sha256_checksum=True,
            supports_content_md5=False,
            cors_allowed_methods=["PUT", "GET", "HEAD"],
            cors_expose_headers=["ETag"],
            cors_allowed_origins=["https://app.example", "   "],
            lifecycle_rules_present=build_bucket_lifecycle_rules(),
            part_limits=BucketPartLimits(
                min_part_size_bytes=MIB,
                max_part_size_bytes=8 * MIB,
            ),
        )
        assert report.provider == "custom"
        assert report.ready is False
        assert report.cors_ok is False
        assert report.part_size_ok is False
        assert report.blockers == (
            "cors_missing_allowed_origins",
            "part_size_16mib_out_of_bucket_limits",
        )

    @pytest.mark.parametrize(
        "overrides",
        [
            {"provider": "gcs"},
            {"provider": 123},
            {"supports_multipart": 1},
            {"supports_sha256_checksum": "yes"},
            {"supports_content_md5": 0},
            {"cors_allowed_methods": "PUT"},
            {"cors_allowed_methods": b"PUT"},
            {"cors_allowed_methods": ["PUT", 42]},
            {"cors_allowed_methods": ["PUT\r\n"]},
            {"cors_expose_headers": "ETag"},
            {"cors_expose_headers": ["ETag\x80"]},
            {"cors_allowed_origins": "https://a.example"},
            {"cors_allowed_origins": ["https://a.example\x00"]},
            {"part_limits": "not-limits"},
            {"part_limits": _forged_part_limits(min_part_size_bytes=100, max_part_size_bytes=50)},
            {"part_limits": _forged_part_limits(max_part_count=True)},
        ],
    )
    def test_rejects_invalid_capability_inputs(self, overrides: dict[str, Any]) -> None:
        base: dict[str, Any] = {
            "provider": "s3",
            "supports_multipart": True,
            "supports_sha256_checksum": True,
            "supports_content_md5": True,
            "cors_allowed_methods": ["PUT", "GET", "HEAD"],
            "cors_expose_headers": ["ETag"],
            "cors_allowed_origins": ["https://studio.example"],
        }
        base.update(overrides)
        with pytest.raises(CodedValueError) as exc_info:
            evaluate_bucket_capabilities(**base)
        assert exc_info.value.code == "invalid_arguments"


class TestRangeRequestAndResponseGuards:
    def test_build_range_request_headers_with_and_without_etag(self) -> None:
        specs = plan_download_ranges(100, range_size_bytes=64)
        assert build_range_request_headers(specs[0]) == {"Range": "bytes=0-63"}
        assert build_range_request_headers(specs[1], expected_etag="abc-2") == {
            "Range": "bytes=64-99",
            "If-Match": '"abc-2"',
        }
        assert build_range_request_headers(specs[1], expected_etag='"abc-2"') == {
            "Range": "bytes=64-99",
            "If-Match": '"abc-2"',
        }

    @pytest.mark.parametrize(
        "bad_spec",
        [
            "not-a-spec",
            _forged_range_spec(range_index=-1),
            _forged_range_spec(range_index=True),
            _forged_range_spec(start_byte=-1),
            _forged_range_spec(start_byte=10, end_byte_inclusive=9, size_bytes=1),
            _forged_range_spec(start_byte=0, end_byte_inclusive=9, size_bytes=0),
            _forged_range_spec(start_byte=0, end_byte_inclusive=9, size_bytes=11),
            _forged_range_spec(start_byte=0, end_byte_inclusive=True, size_bytes=2),
        ],
    )
    def test_rejects_forged_or_non_spec_download_range(self, bad_spec: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            build_range_request_headers(bad_spec)
        assert exc_info.value.code == "invalid_arguments"

    def test_validate_range_response_success_and_to_dict(self) -> None:
        spec = plan_download_ranges(100, range_size_bytes=64)[0]
        res = validate_range_response(
            spec,
            status_code=206,
            content_range_header="bytes 0-63/100",
            response_etag='"etag-hex-1"',
            expected_etag="etag-hex-1",
            expected_total_bytes=100,
            body_len_bytes=64,
        )
        assert isinstance(res, RangeResponseValidation)
        assert res.to_dict() == {
            "status_code": 206,
            "start_byte": 0,
            "end_byte_inclusive": 63,
            "total_bytes": 100,
            "body_len_bytes": 64,
            "etag": "etag-hex-1",
        }

    @pytest.mark.parametrize(
        ("overrides", "expected_code", "substr"),
        [
            (
                {
                    "status_code": 412,
                    "content_range_header": None,
                    "response_etag": None,
                    "body_len_bytes": 0,
                },
                "conflict",
                "precondition_failed_object_mutated",
            ),
            ({"status_code": 200}, "invalid_arguments", "server_ignored_range_header"),
            ({"status_code": 416}, "invalid_arguments", "unexpected_range_status_416"),
            ({"status_code": 99}, "invalid_arguments", "status_code"),
            ({"status_code": 600}, "invalid_arguments", "status_code"),
            ({"status_code": True}, "invalid_arguments", "status_code"),
            ({"expected_total_bytes": 63}, "invalid_arguments", "expected_total_bytes"),
            ({"body_len_bytes": -1}, "invalid_arguments", "body_len_bytes"),
            ({"content_range_header": None}, "invalid_arguments", "content_range_header"),
            ({"content_range_header": 123}, "invalid_arguments", "content_range_header"),
            (
                {"content_range_header": "bytes 0-63/100\r\n"},
                "invalid_arguments",
                "content_range_header",
            ),
            ({"content_range_header": "bytes 0-63/*"}, "invalid_arguments", "content_range_header"),
            ({"content_range_header": "bytes */100"}, "invalid_arguments", "content_range_header"),
            (
                {"content_range_header": "bytes \u0660-\u0666\u0663/\u0661\u0660\u0660"},
                "invalid_arguments",
                "content_range_header",
            ),
            (
                {"content_range_header": " bytes 0-63/100"},
                "invalid_arguments",
                "content_range_header",
            ),
            (
                {"content_range_header": "bytes 0-63/101"},
                "conflict",
                "content_range_total_mismatch_object_mutated",
            ),
            (
                {"content_range_header": "bytes 1-63/100"},
                "invalid_arguments",
                "content_range_bounds_mismatch",
            ),
            (
                {"content_range_header": "bytes 0-62/100"},
                "invalid_arguments",
                "content_range_bounds_mismatch",
            ),
            ({"body_len_bytes": 63}, "invalid_arguments", "range_body_length_mismatch"),
            ({"response_etag": None}, "invalid_arguments", "response_etag"),
            ({"response_etag": 'W/"etag-1"'}, "invalid_arguments", "weak"),
            ({"response_etag": '"etag-other"'}, "conflict", "etag_mismatch_object_mutated"),
        ],
    )
    def test_validate_range_response_error_codes(
        self, overrides: dict[str, Any], expected_code: str, substr: str
    ) -> None:
        spec = plan_download_ranges(100, range_size_bytes=64)[0]
        kwargs: dict[str, Any] = {
            "status_code": 206,
            "content_range_header": "bytes 0-63/100",
            "response_etag": '"etag-1"',
            "expected_etag": '"etag-1"',
            "expected_total_bytes": 100,
            "body_len_bytes": 64,
        }
        kwargs.update(overrides)
        with pytest.raises(CodedValueError) as exc_info:
            validate_range_response(spec, **kwargs)
        assert exc_info.value.code == expected_code
        assert substr in str(exc_info.value)


class TestRecordingUploadKeys:
    def test_build_and_parse_roundtrip_default_and_custom_prefix(self) -> None:
        key = build_recording_upload_key(
            session_id="sess_01",
            participant_id="part-A",
            take_id="take9",
            segment_index=42,
            ext="mp4",
        )
        assert key == "rec-uploads/sess_01/part-A/take9/seg-00042.mp4"
        parsed = parse_recording_upload_key(key)
        assert isinstance(parsed, ParsedRecordingUploadKey)
        assert parsed.to_dict() == {
            "prefix": REC_UPLOADS_PREFIX,
            "session_id": "sess_01",
            "participant_id": "part-A",
            "take_id": "take9",
            "segment_index": 42,
            "ext": "mp4",
            "key": key,
        }

        edge_key = build_recording_upload_key(
            session_id="S" * 64,
            participant_id="0",
            take_id="t_1-2",
            segment_index=MAX_SEGMENT_INDEX,
            ext="webm1234",
            prefix="tenant-a/rec-uploads/",
        )
        parsed_edge = parse_recording_upload_key(edge_key, prefix="tenant-a/rec-uploads/")
        assert parsed_edge.segment_index == MAX_SEGMENT_INDEX
        assert parsed_edge.ext == "webm1234"
        assert parsed_edge.prefix == "tenant-a/rec-uploads/"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"prefix": 123},
            {"prefix": "rec-uploads"},
            {"prefix": "/rec-uploads/"},
            {"prefix": "rec-uploads/../x/"},
            {"prefix": "rec%20uploads/"},
            {"prefix": "rec?uploads/"},
            {"prefix": "rec#uploads/"},
            {"prefix": "rec\\uploads/"},
            {"prefix": "rec uploads/"},
            {"prefix": "rec-uploads/\x00/"},
            {"session_id": ""},
            {"session_id": "-bad"},
            {"session_id": "_bad"},
            {"session_id": "a" * 65},
            {"session_id": "a/b"},
            {"session_id": ".."},
            {"session_id": 123},
            {"participant_id": "bad.id"},
            {"take_id": "bad\x00take"},
            {"segment_index": -1},
            {"segment_index": MAX_SEGMENT_INDEX + 1},
            {"segment_index": True},
            {"segment_index": "0"},
            {"ext": ""},
            {"ext": "MP4"},
            {"ext": "a" * 9},
            {"ext": "mp.4"},
            {"ext": 4},
        ],
    )
    def test_build_recording_upload_key_rejects_invalid_inputs(
        self, overrides: dict[str, Any]
    ) -> None:
        base: dict[str, Any] = {
            "session_id": "sess1",
            "participant_id": "part1",
            "take_id": "take1",
            "segment_index": 0,
            "ext": "mp4",
        }
        base.update(overrides)
        with pytest.raises(CodedValueError) as exc_info:
            build_recording_upload_key(**base)
        assert exc_info.value.code == "invalid_arguments"

    @pytest.mark.parametrize(
        "bad_key",
        [
            None,
            123,
            "/rec-uploads/s/p/t/seg-00001.mp4",
            "other-prefix/s/p/t/seg-00001.mp4",
            "rec-uploads/s/p/t/seg-00001.mp4\x00",
            "rec-uploads/s/p/t/seg-00001.mp4\x85",
            "rec-uploads/s/p/t/seg-00001.mp4?x=1",
            "rec-uploads/s/p/t/seg-00001.mp4#frag",
            "rec-uploads/s/p/t/seg-%30%30%30%30%31.mp4",
            "rec-uploads/s\\p/t/seg-00001.mp4",
            "rec-uploads/s/p/seg-00001.mp4",
            "rec-uploads/s/p/t/extra/seg-00001.mp4",
            "rec-uploads/../p/t/seg-00001.mp4",
            "rec-uploads/s/-p/t/seg-00001.mp4",
            "rec-uploads/s/p/t/seg-1.mp4",
            "rec-uploads/s/p/t/seg-100000.mp4",
            "rec-uploads/s/p/t/seg-\u0660\u0660\u0660\u0660\u0661.mp4",
            "rec-uploads/s/p/t/seg-00001.MP4",
            "rec-uploads/s/p/t/chunk-00001.mp4",
        ],
    )
    def test_parse_recording_upload_key_rejects_malformed_or_traversal_keys(
        self, bad_key: Any
    ) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            parse_recording_upload_key(bad_key)
        assert exc_info.value.code == "invalid_arguments"

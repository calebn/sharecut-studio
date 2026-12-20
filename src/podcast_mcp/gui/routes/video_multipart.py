"""Host-only HTTP adapter for video multipart upload plan and bucket evaluation (VID-05)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.services.media import (
    BucketEvaluationRequest,
    BucketPartLimits,
    MultipartRecordingKeySpec,
    MultipartUploadRequest,
    UploadedPartRecord,
    evaluate_recording_bucket,
    plan_recording_multipart_upload,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_CONFLICT_CODES = frozenset({"quota_exceeded", "conflict"})
_PART_KEY_RE = re.compile(r"\A[1-9][0-9]{0,5}\Z")
_DEFAULT_PART_SIZE_BYTES = 16 * 1024 * 1024
_DEFAULT_MIN_PART_BYTES = 5 * 1024 * 1024
_DEFAULT_MAX_PART_BYTES = 5 * 1024 * 1024 * 1024

MediaKindLiteral = Literal["video", "audio"]
ChecksumModeLiteral = Literal["sha256", "content_md5"]
ObjectStoreProviderLiteral = Literal["s3", "r2", "minio", "custom"]
LifecycleStatusLiteral = Literal["up_to_date", "needs_update"]


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UploadedPartPayload(_StrictInput):
    part_number: StrictInt = Field(..., ge=1)
    size_bytes: StrictInt = Field(..., ge=0)
    etag: StrictStr
    checksum: StrictStr | None = None
    checksum_mode: ChecksumModeLiteral | None = None


class MultipartUploadPlanRequest(_StrictInput):
    session_id: StrictStr = Field(..., min_length=1)
    participant_id: StrictStr = Field(..., min_length=1)
    take_id: StrictStr = Field(..., min_length=1)
    segment_index: StrictInt = Field(..., ge=0)
    ext: StrictStr = "mp4"
    prefix: StrictStr = "rec-uploads/"
    total_bytes: StrictInt = Field(..., ge=1)
    projected_session_bytes: StrictInt = Field(..., ge=0)
    committed_bytes: StrictInt = Field(default=0, ge=0)
    in_flight_bytes: StrictInt = Field(default=0, ge=0)
    media_kind: MediaKindLiteral = "video"
    bucket_supports_sha256: StrictBool = True
    part_size_bytes: StrictInt = Field(default=_DEFAULT_PART_SIZE_BYTES, ge=1)
    max_segment_bytes: StrictInt | None = Field(default=None, ge=1)
    uploaded_parts: list[UploadedPartPayload] = Field(default_factory=list)
    expected_checksums: dict[StrictStr, StrictStr] | None = None
    enforce_quota: StrictBool = True


class MultipartPartPlanResponse(_FromAttr):
    part_number: int
    start_byte: int
    end_byte_inclusive: int
    size_bytes: int


class CompleteMultipartPartResponse(_FromAttr):
    part_number: int
    etag: str
    checksum_sha256: str | None = None


class MultipartSessionQuotaResponse(_FromAttr):
    allowed: bool
    reason: str
    media_kind: MediaKindLiteral
    quota_bytes: int | None = None
    used_bytes: int
    candidate_bytes: int
    remaining_bytes: int | None = None


class RecordingMultipartPlanResponse(_FromAttr):
    object_key: str
    media_kind: MediaKindLiteral
    checksum_mode: ChecksumModeLiteral
    total_bytes: int
    part_size_bytes: int
    part_count: int
    quota: MultipartSessionQuotaResponse
    parts: list[MultipartPartPlanResponse]
    missing_parts: list[MultipartPartPlanResponse]
    ready_to_complete: bool
    complete_manifest: list[CompleteMultipartPartResponse]


class BucketPartLimitsPayload(_StrictInput):
    max_part_count: StrictInt = Field(default=10_000, ge=1)
    min_part_size_bytes: StrictInt = Field(default=_DEFAULT_MIN_PART_BYTES, ge=1)
    max_part_size_bytes: StrictInt = Field(default=_DEFAULT_MAX_PART_BYTES, ge=1)


class BucketEvaluateRequest(_StrictInput):
    provider: ObjectStoreProviderLiteral
    supports_multipart: StrictBool
    supports_sha256_checksum: StrictBool
    supports_content_md5: StrictBool
    cors_allowed_methods: list[StrictStr]
    cors_expose_headers: list[StrictStr]
    cors_allowed_origins: list[StrictStr]
    existing_lifecycle_rules: list[dict[StrictStr, Any]] | dict[StrictStr, Any] | None = None
    part_limits: BucketPartLimitsPayload | None = None
    prefix: StrictStr = "rec-uploads/"
    abort_incomplete_days: StrictInt = Field(default=3, ge=1)
    expire_days: StrictInt = Field(default=14, ge=1)


class BucketLifecycleRuleSummaryResponse(_FromAttr):
    rule_id: str
    status: str
    prefix: str
    days_after_initiation: int | None = None
    expiration_days: int | None = None


class RecordingBucketEvaluationResponse(_FromAttr):
    provider: ObjectStoreProviderLiteral
    ready: bool
    checksum_mode: ChecksumModeLiteral | None = None
    cors_ok: bool
    lifecycle_ok: bool
    part_size_ok: bool
    blockers: list[str]
    warnings: list[str]
    lifecycle_status: LifecycleStatusLiteral
    lifecycle_prefix: str
    missing_rule_ids: list[str]
    drifted_rule_ids: list[str]
    preserved_rule_count: int
    expected_rules: list[BucketLifecycleRuleSummaryResponse]
    merged_rule_ids: list[str]
    merged_rules_count: int


def _coded_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = "Request failed" if mentions_host_path(raw) else raw
    status = 409 if exc.code in _CONFLICT_CODES else 400
    return coded_http_error(status, detail, code=exc.code)


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except CodedValueError as exc:
        raise _coded_error(exc) from exc


def _require_video_and_pin(request: Request, path: str | None) -> None:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    if path is not None:
        resolve_project(path, request)


def _parse_expected_checksums(
    raw: dict[str, str] | None,
) -> dict[int, str] | None:
    if raw is None:
        return None
    parsed: dict[int, str] = {}
    for raw_k, raw_v in raw.items():
        if _PART_KEY_RE.fullmatch(raw_k) is None:
            raise CodedValueError(
                "expected_checksums keys must be canonical positive ASCII part numbers",
                code="invalid_arguments",
            )
        parsed[int(raw_k)] = raw_v
    return parsed


@router.post("/api/video/multipart/plan", response_model=RecordingMultipartPlanResponse)
def video_multipart_plan_post(
    body: MultipartUploadPlanRequest,
    request: Request,
    path: str | None = Query(None),
) -> RecordingMultipartPlanResponse:
    _require_video_and_pin(request, path)
    target = MultipartRecordingKeySpec(
        session_id=body.session_id,
        participant_id=body.participant_id,
        take_id=body.take_id,
        segment_index=int(body.segment_index),
        ext=body.ext,
        prefix=body.prefix,
    )
    uploaded = tuple(
        UploadedPartRecord(
            part_number=int(p.part_number),
            size_bytes=int(p.size_bytes),
            etag=p.etag,
            checksum=p.checksum,
            checksum_mode=p.checksum_mode,
        )
        for p in body.uploaded_parts
    )

    def _run() -> RecordingMultipartPlanResponse:
        expected = _parse_expected_checksums(body.expected_checksums)
        req = MultipartUploadRequest(
            total_bytes=int(body.total_bytes),
            projected_session_bytes=int(body.projected_session_bytes),
            committed_bytes=int(body.committed_bytes),
            in_flight_bytes=int(body.in_flight_bytes),
            media_kind=body.media_kind,
            bucket_supports_sha256=bool(body.bucket_supports_sha256),
            part_size_bytes=int(body.part_size_bytes),
            max_segment_bytes=(
                int(body.max_segment_bytes) if body.max_segment_bytes is not None else None
            ),
            uploaded_parts=uploaded,
            expected_checksums=expected,
        )
        res = plan_recording_multipart_upload(target, req, enforce_quota=bool(body.enforce_quota))
        return RecordingMultipartPlanResponse.model_validate(res)

    return _call(_run)


@router.post(
    "/api/video/multipart/bucket/evaluate",
    response_model=RecordingBucketEvaluationResponse,
)
def video_multipart_bucket_evaluate_post(
    body: BucketEvaluateRequest,
    request: Request,
    path: str | None = Query(None),
) -> RecordingBucketEvaluationResponse:
    _require_video_and_pin(request, path)

    def _run() -> RecordingBucketEvaluationResponse:
        limits = (
            BucketPartLimits(
                max_part_count=int(body.part_limits.max_part_count),
                min_part_size_bytes=int(body.part_limits.min_part_size_bytes),
                max_part_size_bytes=int(body.part_limits.max_part_size_bytes),
            )
            if body.part_limits is not None
            else None
        )
        req = BucketEvaluationRequest(
            provider=body.provider,
            supports_multipart=bool(body.supports_multipart),
            supports_sha256_checksum=bool(body.supports_sha256_checksum),
            supports_content_md5=bool(body.supports_content_md5),
            cors_allowed_methods=body.cors_allowed_methods,
            cors_expose_headers=body.cors_expose_headers,
            cors_allowed_origins=body.cors_allowed_origins,
            existing_lifecycle_rules=body.existing_lifecycle_rules,
            part_limits=limits,
            prefix=body.prefix,
            abort_incomplete_days=int(body.abort_incomplete_days),
            expire_days=int(body.expire_days),
        )
        res = evaluate_recording_bucket(req)
        return RecordingBucketEvaluationResponse.model_validate(res)

    return _call(_run)

"""Video multipart direct-upload, resumable download, and bucket lifecycle service (VID-05)."""

from __future__ import annotations

import contextlib
import hmac
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines import video_multipart as _eng
from podcast_mcp.engines import video_object_store_plan as _obj
from podcast_mcp.engines.video_multipart import UploadedPartRecord as UploadedPartRecord
from podcast_mcp.engines.video_object_store_plan import BucketPartLimits as BucketPartLimits
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.write_failure import is_disk_full

DownloadExecutionStatus = Literal["completed", "paused"]


def _err(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


class _DictResult:
    def to_dict(self: Any) -> Mapping[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            return [p(x) for x in v] if isinstance(v, tuple) else v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class MultipartRecordingKeySpec:
    """Validated bucket key coordinates for one recorded video/audio segment."""

    session_id: str
    participant_id: str
    take_id: str
    segment_index: int
    ext: str = "mp4"
    prefix: str = _eng.REC_UPLOADS_PREFIX


@dataclass(frozen=True)
class MultipartUploadRequest:
    """Sizing, quota, checksum, and resume options for planning a recording multipart upload."""

    total_bytes: int
    projected_session_bytes: int
    committed_bytes: int = 0
    in_flight_bytes: int = 0
    media_kind: _eng.MediaKind = "video"
    bucket_supports_sha256: bool = True
    part_size_bytes: int = _eng.MULTIPART_PART_SIZE_BYTES
    max_segment_bytes: int | None = None
    uploaded_parts: tuple[UploadedPartRecord, ...] = ()
    expected_checksums: Mapping[int, str] | None = None


@dataclass(frozen=True)
class MultipartPartPlanResult(_DictResult):
    """Planned 1-indexed multipart upload chunk specification."""

    part_number: int
    start_byte: int
    end_byte_inclusive: int
    size_bytes: int


@dataclass(frozen=True)
class CompleteMultipartPartResult(_DictResult):
    """Validated S3 CompleteMultipartUpload entry with unquoted/quoted ETag and optional SHA-256."""

    part_number: int
    etag: str
    checksum_sha256: str | None = None


@dataclass(frozen=True)
class MultipartSessionQuotaResult(_DictResult):
    """Session quota evaluation snapshot attached to a multipart upload plan."""

    allowed: bool
    reason: str
    media_kind: _eng.MediaKind
    quota_bytes: int | None
    used_bytes: int
    candidate_bytes: int
    remaining_bytes: int | None


@dataclass(frozen=True)
class RecordingMultipartPlanResult(_DictResult):
    """Full multipart upload plan, missing-part diff, and completion manifest."""

    object_key: str
    media_kind: _eng.MediaKind
    checksum_mode: _eng.ChecksumMode
    total_bytes: int
    part_size_bytes: int
    part_count: int
    quota: MultipartSessionQuotaResult
    parts: tuple[MultipartPartPlanResult, ...]
    missing_parts: tuple[MultipartPartPlanResult, ...]
    ready_to_complete: bool
    complete_manifest: tuple[CompleteMultipartPartResult, ...]


@dataclass(frozen=True)
class StreamedDownloadSpec:
    """Integrity, containment, and chunking specification for a streamed Range download."""

    total_bytes: int
    expected_sha256: str
    expected_etag: str
    range_size_bytes: int = _eng.DOWNLOAD_RANGE_BYTES
    max_buffered_ranges: int = _eng.DOWNLOAD_WINDOW_RANGES
    overwrite: bool = True


@dataclass(frozen=True)
class RangeChunkResponse:
    """One injected HTTP 206 Range response returned by a caller-supplied chunk fetcher."""

    status_code: int
    content_range_header: str | None
    response_etag: str | None
    payload: bytes | bytearray | memoryview


@dataclass(frozen=True)
class DownloadPauseSnapshotResult(_DictResult):
    """Serialized pause checkpoint when streamed download pauses before completion."""

    resume_from_byte: int
    next_range_index: int
    remaining_bytes: int
    project_mutated: bool
    reason: str


@dataclass(frozen=True)
class StreamedDownloadServiceResult(_DictResult):
    """Result of verified streamed Range download and atomic staging/promotion."""

    status: DownloadExecutionStatus
    relpath: str
    total_bytes: int
    verified_sha256: str | None
    etag: str
    state: _eng.DownloadLifecycleState
    ranges_planned: int
    ranges_fetched: int
    peak_buffered_bytes: int
    project_mutated: bool
    pause_snapshot: DownloadPauseSnapshotResult | None = None


@dataclass(frozen=True)
class BucketEvaluationRequest:
    """Read-only capability and lifecycle inputs for evaluating a recording bucket."""

    provider: _obj.ObjectStoreProvider
    supports_multipart: bool
    supports_sha256_checksum: bool
    supports_content_md5: bool
    cors_allowed_methods: Sequence[str]
    cors_expose_headers: Sequence[str]
    cors_allowed_origins: Sequence[str]
    existing_lifecycle_rules: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None
    part_limits: BucketPartLimits | None = None
    prefix: str = _eng.REC_UPLOADS_PREFIX
    abort_incomplete_days: int = _eng.INCOMPLETE_MULTIPART_ABORT_DAYS
    expire_days: int = _eng.REC_UPLOADS_EXPIRE_DAYS


@dataclass(frozen=True)
class BucketLifecycleRuleSummary(_DictResult):
    """Typed summary of one canonical ShareCut recording bucket lifecycle rule."""

    rule_id: str
    status: str
    prefix: str
    days_after_initiation: int | None = None
    expiration_days: int | None = None


@dataclass(frozen=True)
class RecordingBucketEvaluationResult(_DictResult):
    """Read-only typed capability and lifecycle reconciliation report without credentials."""

    provider: _obj.ObjectStoreProvider
    ready: bool
    checksum_mode: _eng.ChecksumMode | None
    cors_ok: bool
    lifecycle_ok: bool
    part_size_ok: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    lifecycle_status: _obj.LifecycleDiffStatus
    lifecycle_prefix: str
    missing_rule_ids: tuple[str, ...]
    drifted_rule_ids: tuple[str, ...]
    preserved_rule_count: int
    expected_rules: tuple[BucketLifecycleRuleSummary, ...]
    merged_rule_ids: tuple[str, ...]
    merged_rules_count: int


RangeChunkFetcher = Callable[
    [_eng.DownloadRangeSpec, Mapping[str, str]],
    RangeChunkResponse | None,
]


def _part_views(parts: Sequence[_eng.MultipartPartSpec]) -> tuple[MultipartPartPlanResult, ...]:
    return tuple(MultipartPartPlanResult(**asdict(p)) for p in parts)


def plan_recording_multipart_upload(
    target: MultipartRecordingKeySpec,
    request: MultipartUploadRequest,
    *,
    enforce_quota: bool = True,
) -> RecordingMultipartPlanResult:
    """Validate object key, enforce session quota, plan parts, and compute resume/complete state."""
    if not isinstance(target, MultipartRecordingKeySpec):
        raise _err("target must be a MultipartRecordingKeySpec.")
    if not isinstance(request, MultipartUploadRequest):
        raise _err("request must be a MultipartUploadRequest.")
    if not isinstance(enforce_quota, bool):
        raise _err("enforce_quota must be a bool.")

    key = _obj.build_recording_upload_key(
        session_id=target.session_id,
        participant_id=target.participant_id,
        take_id=target.take_id,
        segment_index=target.segment_index,
        ext=target.ext,
        prefix=target.prefix,
    )
    seg_max_vid = (
        request.max_segment_bytes
        if request.max_segment_bytes is not None
        else _eng.VIDEO_SEGMENT_MAX_BYTES
    )
    quota = _eng.evaluate_session_quota(
        projected_session_bytes=request.projected_session_bytes,
        committed_bytes=request.committed_bytes,
        in_flight_bytes=request.in_flight_bytes,
        candidate_segment_bytes=request.total_bytes,
        media_kind=request.media_kind,
        video_segment_max_bytes=seg_max_vid,
        audio_segment_max_bytes=request.max_segment_bytes,
    )
    if enforce_quota and not quota.allowed:
        raise _err(f"Recording upload quota rejected: {quota.reason}.", "quota_exceeded")

    mode = _eng.select_part_checksum_mode(request.bucket_supports_sha256)
    plan = _eng.plan_multipart_upload(
        request.total_bytes,
        media_kind=request.media_kind,
        bucket_supports_sha256=request.bucket_supports_sha256,
        part_size_bytes=request.part_size_bytes,
        max_segment_bytes=request.max_segment_bytes,
    )
    missing = _eng.plan_missing_parts(
        plan, request.uploaded_parts, expected_checksums=request.expected_checksums
    )
    manifest: tuple[CompleteMultipartPartResult, ...] = ()
    if not missing:
        raw = _eng.build_complete_parts_manifest(
            plan, request.uploaded_parts, expected_checksums=request.expected_checksums
        )
        manifest = tuple(
            CompleteMultipartPartResult(
                part_number=int(entry["PartNumber"]),
                etag=str(entry["ETag"]),
                checksum_sha256=(
                    str(entry["ChecksumSHA256"]) if "ChecksumSHA256" in entry else None
                ),
            )
            for entry in raw
        )
    return RecordingMultipartPlanResult(
        object_key=key,
        media_kind=plan.media_kind,
        checksum_mode=mode,
        total_bytes=plan.total_bytes,
        part_size_bytes=plan.part_size_bytes,
        part_count=plan.part_count,
        quota=MultipartSessionQuotaResult(**asdict(quota)),
        parts=_part_views(plan.parts),
        missing_parts=_part_views(missing),
        ready_to_complete=not missing,
        complete_manifest=manifest,
    )


def _paused_download_result(
    window: _eng.StreamedDownloadWindow,
    relpath: str,
    etag: str,
    ranges_planned: int,
    fetched: int,
    snap: _eng.DownloadPauseSnapshot,
) -> StreamedDownloadServiceResult:
    return StreamedDownloadServiceResult(
        status="paused",
        relpath=relpath,
        total_bytes=window.total_bytes,
        verified_sha256=None,
        etag=etag,
        state=window.state,
        ranges_planned=ranges_planned,
        ranges_fetched=fetched,
        peak_buffered_bytes=window.peak_buffered_bytes,
        project_mutated=window.project_mutated,
        pause_snapshot=DownloadPauseSnapshotResult(**asdict(snap)),
    )


def _validate_download_inputs(
    ws: ProjectWorkspace,
    target_path: Path | str,
    spec: StreamedDownloadSpec,
    fetch_range: RangeChunkFetcher,
) -> tuple[Path, str, str]:
    if not isinstance(ws, ProjectWorkspace):
        raise _err("ws must be a ProjectWorkspace.")
    if not isinstance(spec, StreamedDownloadSpec):
        raise _err("spec must be a StreamedDownloadSpec.")
    if not isinstance(spec.overwrite, bool):
        raise _err("overwrite must be a bool.")
    if not callable(fetch_range):
        raise _err("fetch_range must be callable.")
    ws_root = ws.path.parent.expanduser().resolve()
    dest = _resolve_contained_path(ws_root, target_path, label="target_path")
    if not spec.overwrite and dest.exists():
        raise _err("Target file already exists and overwrite is disabled.", "conflict")
    rel = dest.relative_to(ws_root).as_posix()
    etag = _obj.normalize_etag(spec.expected_etag)
    return dest, rel, etag


def _stream_chunks_into_handle(
    window: _eng.StreamedDownloadWindow,
    spec: StreamedDownloadSpec,
    etag: str,
    fetch_range: RangeChunkFetcher,
    handle: Any,
) -> tuple[int, _eng.DownloadPauseSnapshot | None]:
    fetched = 0
    while pending := window.next_requestable_ranges():
        for rng in pending:
            headers = _obj.build_range_request_headers(rng, expected_etag=etag)
            try:
                chunk_resp = fetch_range(rng, headers)
            except OSError as exc:
                if is_disk_full(exc):
                    return fetched, window.pause_on_disk_full("disk_full")
                raise _err("Streamed range download failed.", "download_range_failed") from exc
            if chunk_resp is None:
                return fetched, window.pause_on_disk_full("interrupted")
            if not isinstance(chunk_resp, RangeChunkResponse):
                raise _err("fetch_range must return a RangeChunkResponse or None.")
            _obj.validate_range_response(
                rng,
                status_code=chunk_resp.status_code,
                content_range_header=chunk_resp.content_range_header,
                response_etag=chunk_resp.response_etag,
                expected_etag=etag,
                expected_total_bytes=spec.total_bytes,
                body_len_bytes=len(chunk_resp.payload),
            )
            for ready in window.accept_range(rng.range_index, chunk_resp.payload):
                handle.write(ready)
            fetched += 1
    return fetched, None


def verify_and_assemble_streamed_download(
    ws: ProjectWorkspace,
    *,
    target_path: Path | str,
    spec: StreamedDownloadSpec,
    fetch_range: RangeChunkFetcher,
    on_ack: Callable[[Path, str], None] | None = None,
    on_delete_remote: Callable[[], None] | None = None,
) -> StreamedDownloadServiceResult:
    """Download via Range windows into workspace temp storage, verify SHA-256, and promote."""
    dest, rel, etag = _validate_download_inputs(ws, target_path, spec, fetch_range)
    if (on_ack is not None and not callable(on_ack)) or (
        on_delete_remote is not None and not callable(on_delete_remote)
    ):
        raise _err("on_ack and on_delete_remote must be callable or None.")
    planned = _eng.plan_download_ranges(spec.total_bytes, range_size_bytes=spec.range_size_bytes)
    window = _eng.StreamedDownloadWindow(
        spec.total_bytes,
        expected_sha256=spec.expected_sha256,
        range_size_bytes=spec.range_size_bytes,
        max_buffered_ranges=spec.max_buffered_ranges,
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w+b", dir=dest.parent, prefix=".vdl-", suffix=".part", delete=False
        ) as handle:
            temp_path = Path(handle.name)
            fetched, paused = _stream_chunks_into_handle(window, spec, etag, fetch_range, handle)
            if paused is not None:
                return _paused_download_result(window, rel, etag, len(planned), fetched, paused)
            handle.flush()

        rolling_sha = window.verify_sha256()
        disk_sha = sha256_file(temp_path).lower()
        if temp_path.stat().st_size != spec.total_bytes or not hmac.compare_digest(
            disk_sha, rolling_sha
        ):
            raise _err("Staged download SHA-256 verification failed.", "checksum_mismatch")

        publish_completed_file(temp_path, dest, before_replace=window.mark_fsync_partial)
        window.mark_atomic_rename()
        if on_ack is not None:
            on_ack(dest, rel)
        window.mark_ack()
        if on_delete_remote is not None:
            on_delete_remote()
        window.mark_delete_remote()
        return StreamedDownloadServiceResult(
            status="completed",
            relpath=rel,
            total_bytes=spec.total_bytes,
            verified_sha256=rolling_sha,
            etag=etag,
            state=window.state,
            ranges_planned=len(planned),
            ranges_fetched=fetched,
            peak_buffered_bytes=window.peak_buffered_bytes,
            project_mutated=window.project_mutated,
            pause_snapshot=None,
        )
    finally:
        if temp_path is not None and temp_path.exists():
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)


def evaluate_recording_bucket(request: BucketEvaluationRequest) -> RecordingBucketEvaluationResult:
    """Evaluate bucket capabilities and lifecycle rules read-only with zero secret output."""
    if not isinstance(request, BucketEvaluationRequest):
        raise _err("request must be a BucketEvaluationRequest.")

    cap = _obj.evaluate_bucket_capabilities(
        provider=request.provider,
        supports_multipart=request.supports_multipart,
        supports_sha256_checksum=request.supports_sha256_checksum,
        supports_content_md5=request.supports_content_md5,
        cors_allowed_methods=request.cors_allowed_methods,
        cors_expose_headers=request.cors_expose_headers,
        cors_allowed_origins=request.cors_allowed_origins,
        lifecycle_rules_present=request.existing_lifecycle_rules,
        part_limits=request.part_limits,
    )
    canonical = _eng.build_bucket_lifecycle_rules(
        prefix=request.prefix,
        abort_incomplete_days=request.abort_incomplete_days,
        expire_days=request.expire_days,
    )
    diff = _obj.plan_bucket_lifecycle_diff(
        request.existing_lifecycle_rules,
        prefix=request.prefix,
        abort_incomplete_days=request.abort_incomplete_days,
        expire_days=request.expire_days,
    )
    lifecycle_ok = diff.status == "up_to_date"
    warnings = [w for w in cap.warnings if w != "lifecycle_rules_need_setup"]
    if not lifecycle_ok:
        warnings.append("lifecycle_rules_need_setup")

    expected = tuple(
        BucketLifecycleRuleSummary(
            rule_id=str(rule["ID"]),
            status=str(rule["Status"]),
            prefix=str(rule["Filter"]["Prefix"]),
            days_after_initiation=(
                int(rule["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"])
                if "AbortIncompleteMultipartUpload" in rule
                else None
            ),
            expiration_days=int(rule["Expiration"]["Days"]) if "Expiration" in rule else None,
        )
        for rule in canonical["Rules"]
    )
    merged_rules = diff.merged_rules["Rules"]
    merged_ids = tuple(
        str(rule["ID"]) for rule in merged_rules if isinstance(rule, Mapping) and "ID" in rule
    )
    return RecordingBucketEvaluationResult(
        provider=cap.provider,
        ready=cap.ready,
        checksum_mode=cap.checksum_mode,
        cors_ok=cap.cors_ok,
        lifecycle_ok=lifecycle_ok,
        part_size_ok=cap.part_size_ok,
        blockers=cap.blockers,
        warnings=tuple(warnings),
        lifecycle_status=diff.status,
        lifecycle_prefix=diff.prefix,
        missing_rule_ids=diff.missing_rule_ids,
        drifted_rule_ids=diff.drifted_rule_ids,
        preserved_rule_count=diff.preserved_rule_count,
        expected_rules=expected,
        merged_rule_ids=merged_ids,
        merged_rules_count=len(merged_rules),
    )

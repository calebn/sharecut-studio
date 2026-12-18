"""Pure S3/R2/MinIO bucket-check capability evaluator, lifecycle diff, range guards, and key helpers (#6138)."""

from __future__ import annotations

import copy
import hmac
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from podcast_mcp.engines.video_multipart import (
    INCOMPLETE_MULTIPART_ABORT_DAYS,
    MAX_MULTIPART_PARTS,
    MULTIPART_PART_SIZE_BYTES,
    REC_UPLOADS_EXPIRE_DAYS,
    REC_UPLOADS_PREFIX,
    ChecksumMode,
    DownloadRangeSpec,
    build_bucket_lifecycle_rules,
    select_part_checksum_mode,
)
from podcast_mcp.util.coded_error import CodedValueError

ObjectStoreProvider = Literal["s3", "r2", "minio", "custom"]
LifecycleDiffStatus = Literal["up_to_date", "needs_update"]

DEFAULT_MIN_PART_SIZE_BYTES: int = 5 * 1024 * 1024
DEFAULT_MAX_PART_SIZE_BYTES: int = 5 * 1024 * 1024 * 1024
REQUIRED_CORS_METHODS: tuple[str, ...] = ("PUT", "GET", "HEAD")
MAX_SEGMENT_INDEX: int = 99_999

_VALID_PROVIDERS: dict[str, ObjectStoreProvider] = {
    "s3": "s3",
    "r2": "r2",
    "minio": "minio",
    "custom": "custom",
}
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_CONTENT_RANGE_RE = re.compile(r"\Abytes ([0-9]+)-([0-9]+)/([0-9]+)\Z")
_SLUG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_EXT_RE = re.compile(r"\A[a-z0-9]{1,8}\Z")
_SEGMENT_FILENAME_RE = re.compile(r"\Aseg-([0-9]{5})\.([a-z0-9]{1,8})\Z")


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _conflict(message: str) -> CodedValueError:
    return CodedValueError(message, code="conflict")


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{name} must be a bool")
    return value


def _require_int(value: object, name: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}")
    if maximum is not None and value > maximum:
        raise _invalid(f"{name} must be <= {maximum}")
    return value


def _is_exact_int(value: object, expected: int) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value == expected


def _check_clean_str(value: object, name: str) -> str:
    if not isinstance(value, str) or _CTRL_RE.search(value) is not None:
        raise _invalid(f"{name} must be a clean string without control characters")
    return value


def _check_mapping_keys(mapping: Mapping[Any, Any], name: str) -> None:
    for key in mapping:
        _check_clean_str(key, f"{name} key")


def _require_clean_str_seq(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise _invalid(f"{name} must be a sequence of strings")
    return tuple(_check_clean_str(item, f"{name} entry") for item in value)


def _validate_part_limits_fields(
    max_part_count: object, min_part_size_bytes: object, max_part_size_bytes: object
) -> None:
    _require_int(max_part_count, "max_part_count", minimum=1)
    min_size = _require_int(min_part_size_bytes, "min_part_size_bytes", minimum=1)
    max_size = _require_int(max_part_size_bytes, "max_part_size_bytes", minimum=1)
    if max_size < min_size:
        raise _invalid("max_part_size_bytes must be >= min_part_size_bytes")


@dataclass(frozen=True)
class BucketPartLimits:
    max_part_count: int = MAX_MULTIPART_PARTS
    min_part_size_bytes: int = DEFAULT_MIN_PART_SIZE_BYTES
    max_part_size_bytes: int = DEFAULT_MAX_PART_SIZE_BYTES

    def __post_init__(self) -> None:
        _validate_part_limits_fields(
            self.max_part_count, self.min_part_size_bytes, self.max_part_size_bytes
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_etag(etag: str) -> str:
    """Validate and return an unquoted strong ETag token."""
    raw = _check_clean_str(etag, "etag")
    stripped = raw.strip(" ")
    if not stripped:
        raise _invalid("etag must not be empty or whitespace")
    if stripped.startswith(("W/", "w/")):
        raise _invalid("weak ETags are rejected; a strong ETag is required")
    if stripped.startswith('"') or stripped.endswith('"'):
        if len(stripped) < 2 or not (stripped.startswith('"') and stripped.endswith('"')):
            raise _invalid("etag has unbalanced quotes")
        stripped = stripped[1:-1]
    if not stripped or any(ch.isspace() or ch in '"\\' for ch in stripped):
        raise _invalid("etag must be a non-empty token without quotes, whitespace, or backslashes")
    return stripped


@dataclass(frozen=True)
class _CanonicalLifecycleSpec:
    rule_id: str
    action_key: str
    days_key: str
    expected_days: int
    canonical_rule: dict[str, Any]


@dataclass(frozen=True)
class BucketLifecycleDiff:
    status: LifecycleDiffStatus
    prefix: str
    missing_rule_ids: tuple[str, ...]
    drifted_rule_ids: tuple[str, ...]
    preserved_rule_count: int
    merged_rules: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "prefix": self.prefix,
            "missing_rule_ids": self.missing_rule_ids,
            "drifted_rule_ids": self.drifted_rule_ids,
            "preserved_rule_count": self.preserved_rule_count,
            "merged_rules": copy.deepcopy(self.merged_rules),
        }


def _extract_existing_rules(
    existing_rules: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    if existing_rules is None:
        return []
    if isinstance(existing_rules, Mapping):
        _check_mapping_keys(existing_rules, "existing_rules")
        raw_seq = existing_rules.get("Rules")
        if not isinstance(raw_seq, Sequence) or isinstance(raw_seq, (str, bytes, bytearray)):
            raise _invalid("existing_rules mapping must contain a 'Rules' sequence")
    elif isinstance(existing_rules, Sequence) and not isinstance(
        existing_rules, (str, bytes, bytearray)
    ):
        raw_seq = existing_rules
    else:
        raise _invalid("existing_rules must be None, a sequence of rules, or a {'Rules': ...} dict")
    validated: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_seq):
        if not isinstance(entry, Mapping):
            raise _invalid(f"existing_rules[{idx}] must be a mapping")
        _check_mapping_keys(entry, f"existing_rules[{idx}]")
        if "ID" in entry and entry["ID"] is not None:
            _check_clean_str(entry["ID"], f"existing_rules[{idx}].ID")
        validated.append(copy.deepcopy(dict(entry)))
    return validated


def _extract_rule_prefix(rule: Mapping[str, Any], idx: int) -> str | None:
    if "Filter" in rule:
        flt = rule["Filter"]
        if not isinstance(flt, Mapping):
            raise _invalid(f"existing_rules[{idx}].Filter must be a mapping")
        _check_mapping_keys(flt, f"existing_rules[{idx}].Filter")
        raw_prefix = flt.get("Prefix")
    else:
        raw_prefix = rule.get("Prefix")
    if raw_prefix is None:
        return None
    return _check_clean_str(raw_prefix, f"existing_rules[{idx}] prefix")


def _collides_with_spec(
    rule: Mapping[str, Any],
    rule_prefix: str | None,
    spec: _CanonicalLifecycleSpec,
    target_prefix: str,
) -> bool:
    return rule.get("ID") == spec.rule_id or (
        rule_prefix == target_prefix and spec.action_key in rule
    )


def _satisfies_lifecycle_spec(
    rule: Mapping[str, Any],
    rule_prefix: str | None,
    spec: _CanonicalLifecycleSpec,
    target_prefix: str,
) -> bool:
    if rule_prefix != target_prefix or rule.get("Status") != "Enabled":
        return False
    if "Filter" in rule and len(rule["Filter"]) != 1:
        return False
    action_cfg = rule.get(spec.action_key)
    if not isinstance(action_cfg, Mapping):
        return False
    return _is_exact_int(action_cfg.get(spec.days_key), spec.expected_days)


def plan_bucket_lifecycle_diff(
    existing_rules: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None,
    *,
    prefix: str = REC_UPLOADS_PREFIX,
    abort_incomplete_days: int = INCOMPLETE_MULTIPART_ABORT_DAYS,
    expire_days: int = REC_UPLOADS_EXPIRE_DAYS,
) -> BucketLifecycleDiff:
    """Compute an idempotent diff between existing lifecycle rules and canonical ShareCut rules."""
    canonical = build_bucket_lifecycle_rules(
        prefix=prefix,
        abort_incomplete_days=abort_incomplete_days,
        expire_days=expire_days,
    )
    abort_rule, expire_rule = canonical["Rules"]
    specs = (
        _CanonicalLifecycleSpec(
            abort_rule["ID"],
            "AbortIncompleteMultipartUpload",
            "DaysAfterInitiation",
            abort_incomplete_days,
            abort_rule,
        ),
        _CanonicalLifecycleSpec(
            expire_rule["ID"],
            "Expiration",
            "Days",
            expire_days,
            expire_rule,
        ),
    )
    rules = _extract_existing_rules(existing_rules)
    prefixes = [_extract_rule_prefix(r, i) for i, r in enumerate(rules)]

    missing: list[str] = []
    drifted: list[str] = []
    colliding_by_spec: list[list[int]] = []
    for spec in specs:
        hits = [i for i, r in enumerate(rules) if _collides_with_spec(r, prefixes[i], spec, prefix)]
        colliding_by_spec.append(hits)
        if not hits:
            missing.append(spec.rule_id)
        elif not all(_satisfies_lifecycle_spec(rules[i], prefixes[i], spec, prefix) for i in hits):
            drifted.append(spec.rule_id)

    all_colliding = {i for hits in colliding_by_spec for i in hits}
    preserved = [copy.deepcopy(r) for i, r in enumerate(rules) if i not in all_colliding]

    if not missing and not drifted:
        return BucketLifecycleDiff(
            status="up_to_date",
            prefix=prefix,
            missing_rule_ids=(),
            drifted_rule_ids=(),
            preserved_rule_count=len(preserved),
            merged_rules={"Rules": copy.deepcopy(rules)},
        )

    drifted_set = set(drifted)
    dropped_indices = {
        i
        for spec, hits in zip(specs, colliding_by_spec, strict=True)
        if spec.rule_id in drifted_set
        for i in hits
    }
    merged_list: list[dict[str, Any]] = list(preserved)
    for spec, hits in zip(specs, colliding_by_spec, strict=True):
        kept = [i for i in hits if i not in dropped_indices]
        if kept:
            for idx in kept:
                merged_list.append(copy.deepcopy(rules[idx]))
        else:
            merged_list.append(copy.deepcopy(spec.canonical_rule))

    return BucketLifecycleDiff(
        status="needs_update",
        prefix=prefix,
        missing_rule_ids=tuple(missing),
        drifted_rule_ids=tuple(drifted),
        preserved_rule_count=len(preserved),
        merged_rules={"Rules": merged_list},
    )


@dataclass(frozen=True)
class BucketCapabilityReport:
    provider: ObjectStoreProvider
    ready: bool
    checksum_mode: ChecksumMode | None
    cors_ok: bool
    lifecycle_ok: bool
    part_size_ok: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    lifecycle_diff: BucketLifecycleDiff

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "lifecycle_diff": self.lifecycle_diff.to_dict()}


def evaluate_bucket_capabilities(
    *,
    provider: ObjectStoreProvider,
    supports_multipart: bool,
    supports_sha256_checksum: bool,
    supports_content_md5: bool,
    cors_allowed_methods: Sequence[str],
    cors_expose_headers: Sequence[str],
    cors_allowed_origins: Sequence[str],
    lifecycle_rules_present: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
    part_limits: BucketPartLimits | None = None,
) -> BucketCapabilityReport:
    """Evaluate S3/R2/MinIO/custom bucket capabilities for ShareCut video uploads."""
    if not isinstance(provider, str) or provider not in _VALID_PROVIDERS:
        raise _invalid("provider must be one of 's3', 'r2', 'minio', or 'custom'")
    prov = _VALID_PROVIDERS[provider]
    multipart_ok = _require_bool(supports_multipart, "supports_multipart")
    sha256_ok = _require_bool(supports_sha256_checksum, "supports_sha256_checksum")
    md5_ok = _require_bool(supports_content_md5, "supports_content_md5")
    methods = _require_clean_str_seq(cors_allowed_methods, "cors_allowed_methods")
    expose_headers = _require_clean_str_seq(cors_expose_headers, "cors_expose_headers")
    origins = _require_clean_str_seq(cors_allowed_origins, "cors_allowed_origins")
    if part_limits is None:
        limits = BucketPartLimits()
    else:
        if not isinstance(part_limits, BucketPartLimits):
            raise _invalid("part_limits must be a BucketPartLimits instance or None")
        _validate_part_limits_fields(
            part_limits.max_part_count,
            part_limits.min_part_size_bytes,
            part_limits.max_part_size_bytes,
        )
        limits = part_limits

    blockers: list[str] = []
    warnings: list[str] = []
    if not multipart_ok:
        blockers.append("multipart_uploads_unsupported")

    checksum_mode: ChecksumMode | None
    if sha256_ok:
        checksum_mode = select_part_checksum_mode(True)
    elif md5_ok:
        checksum_mode = select_part_checksum_mode(False)
        warnings.append("sha256_checksum_unavailable_using_content_md5")
    else:
        checksum_mode = None
        blockers.append("no_supported_part_checksum")

    cors_blockers: list[str] = []
    norm_methods = {m.strip().upper() for m in methods}
    if not all(req in norm_methods for req in REQUIRED_CORS_METHODS):
        cors_blockers.append("cors_missing_required_methods")
    norm_expose = {h.strip().lower() for h in expose_headers}
    if "etag" not in norm_expose:
        cors_blockers.append("cors_missing_etag_expose_header")
    norm_origins = [o.strip() for o in origins]
    if not norm_origins or any(not o for o in norm_origins):
        cors_blockers.append("cors_missing_allowed_origins")
    elif "*" in norm_origins:
        warnings.append("cors_wildcard_origin")
    cors_ok = not cors_blockers
    blockers.extend(cors_blockers)

    part_size_ok = (
        limits.min_part_size_bytes <= MULTIPART_PART_SIZE_BYTES <= limits.max_part_size_bytes
    )
    if not part_size_ok:
        blockers.append("part_size_16mib_out_of_bucket_limits")
    if limits.max_part_count < MAX_MULTIPART_PARTS:
        warnings.append("reduced_max_part_count")

    lifecycle_diff = plan_bucket_lifecycle_diff(lifecycle_rules_present)
    lifecycle_ok = lifecycle_diff.status == "up_to_date"
    if not lifecycle_ok:
        warnings.append("lifecycle_rules_need_setup")

    return BucketCapabilityReport(
        provider=prov,
        ready=not blockers,
        checksum_mode=checksum_mode,
        cors_ok=cors_ok,
        lifecycle_ok=lifecycle_ok,
        part_size_ok=part_size_ok,
        blockers=tuple(blockers),
        warnings=tuple(warnings),
        lifecycle_diff=lifecycle_diff,
    )


@dataclass(frozen=True)
class RangeResponseValidation:
    status_code: int
    start_byte: int
    end_byte_inclusive: int
    total_bytes: int
    body_len_bytes: int
    etag: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _validate_download_range_spec(range_spec: object) -> DownloadRangeSpec:
    if not isinstance(range_spec, DownloadRangeSpec):
        raise _invalid("range_spec must be a DownloadRangeSpec instance")
    _require_int(range_spec.range_index, "range_spec.range_index", minimum=0)
    start = _require_int(range_spec.start_byte, "range_spec.start_byte", minimum=0)
    end = _require_int(
        range_spec.end_byte_inclusive, "range_spec.end_byte_inclusive", minimum=start
    )
    size = _require_int(range_spec.size_bytes, "range_spec.size_bytes", minimum=1)
    if size != end - start + 1:
        raise _invalid("range_spec.size_bytes must equal end_byte_inclusive - start_byte + 1")
    return range_spec


def build_range_request_headers(
    range_spec: DownloadRangeSpec,
    *,
    expected_etag: str | None = None,
) -> dict[str, str]:
    """Build HTTP Range (and optional strong If-Match) request headers for a range download."""
    spec = _validate_download_range_spec(range_spec)
    headers = {"Range": f"bytes={spec.start_byte}-{spec.end_byte_inclusive}"}
    if expected_etag is not None:
        headers["If-Match"] = f'"{normalize_etag(expected_etag)}"'
    return headers


def validate_range_response(
    expected_range: DownloadRangeSpec,
    *,
    status_code: int,
    content_range_header: str | None,
    response_etag: str | None,
    expected_etag: str,
    expected_total_bytes: int,
    body_len_bytes: int,
) -> RangeResponseValidation:
    """Validate an HTTP 206 range response against expected bounds, total size, and strong ETag."""
    spec = _validate_download_range_spec(expected_range)
    status = _require_int(status_code, "status_code", minimum=100, maximum=599)
    expected_norm = normalize_etag(expected_etag)
    exp_total = _require_int(
        expected_total_bytes, "expected_total_bytes", minimum=spec.end_byte_inclusive + 1
    )
    body_len = _require_int(body_len_bytes, "body_len_bytes", minimum=0)

    if status == 412:
        raise _conflict("precondition_failed_object_mutated: remote object changed during download")
    if status == 200:
        raise _invalid("server_ignored_range_header: received 200 instead of 206 Partial Content")
    if status != 206:
        raise _invalid(f"unexpected_range_status_{status}: expected 206 Partial Content")

    if (
        not isinstance(content_range_header, str)
        or _CTRL_RE.search(content_range_header) is not None
    ):
        raise _invalid("content_range_header must be a clean string")
    match = _CONTENT_RANGE_RE.fullmatch(content_range_header)
    if match is None:
        raise _invalid("content_range_header must match 'bytes <start>-<end>/<total>'")
    start, end, total = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if total != exp_total:
        raise _conflict(
            f"content_range_total_mismatch_object_mutated: got {total}, expected {exp_total}"
        )
    if start != spec.start_byte or end != spec.end_byte_inclusive:
        raise _invalid(
            f"content_range_bounds_mismatch: got {start}-{end}, "
            f"expected {spec.start_byte}-{spec.end_byte_inclusive}"
        )
    if body_len != spec.size_bytes:
        raise _invalid(f"range_body_length_mismatch: got {body_len}, expected {spec.size_bytes}")

    if response_etag is None:
        raise _invalid("response_etag is required")
    actual_etag = normalize_etag(response_etag)
    if not hmac.compare_digest(actual_etag, expected_norm):
        raise _conflict("etag_mismatch_object_mutated: remote object ETag changed mid-download")

    return RangeResponseValidation(
        status_code=206,
        start_byte=start,
        end_byte_inclusive=end,
        total_bytes=total,
        body_len_bytes=body_len,
        etag=actual_etag,
    )


@dataclass(frozen=True)
class ParsedRecordingUploadKey:
    prefix: str
    session_id: str
    participant_id: str
    take_id: str
    segment_index: int
    ext: str
    key: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _validate_upload_prefix(prefix: str) -> str:
    if not isinstance(prefix, str) or any(ch.isspace() or ch in "%?#\\" for ch in prefix):
        raise _invalid("prefix must be a clean relative slash-terminated bucket key prefix")
    build_bucket_lifecycle_rules(prefix=prefix)
    return prefix


def _require_slug(value: object, name: str) -> str:
    if not isinstance(value, str) or _SLUG_RE.fullmatch(value) is None:
        raise _invalid(f"{name} must match [A-Za-z0-9][A-Za-z0-9_-]{{0,63}}")
    return value


def build_recording_upload_key(
    *,
    session_id: str,
    participant_id: str,
    take_id: str,
    segment_index: int,
    ext: str,
    prefix: str = REC_UPLOADS_PREFIX,
) -> str:
    """Build a safe deterministic rec-uploads/ object key."""
    clean_prefix = _validate_upload_prefix(prefix)
    sess = _require_slug(session_id, "session_id")
    part = _require_slug(participant_id, "participant_id")
    take = _require_slug(take_id, "take_id")
    idx = _require_int(segment_index, "segment_index", minimum=0, maximum=MAX_SEGMENT_INDEX)
    if not isinstance(ext, str) or _EXT_RE.fullmatch(ext) is None:
        raise _invalid("ext must match [a-z0-9]{1,8}")
    return f"{clean_prefix}{sess}/{part}/{take}/seg-{idx:05d}.{ext}"


def parse_recording_upload_key(
    key: str,
    *,
    prefix: str = REC_UPLOADS_PREFIX,
) -> ParsedRecordingUploadKey:
    """Parse and validate a rec-uploads/ object key into structured components."""
    clean_prefix = _validate_upload_prefix(prefix)
    if (
        not isinstance(key, str)
        or _CTRL_RE.search(key) is not None
        or key.startswith("/")
        or any(ch in key for ch in "%?#\\")
        or not key.startswith(clean_prefix)
    ):
        raise _invalid("key must be a clean object key under the expected prefix")
    parts = key[len(clean_prefix) :].split("/")
    if len(parts) != 4:
        raise _invalid("key must have exactly 4 path segments after prefix")
    sess = _require_slug(parts[0], "session_id")
    part = _require_slug(parts[1], "participant_id")
    take = _require_slug(parts[2], "take_id")
    match = _SEGMENT_FILENAME_RE.fullmatch(parts[3])
    if match is None:
        raise _invalid("segment filename must match seg-<5-digit-index>.<ext>")
    return ParsedRecordingUploadKey(
        prefix=clean_prefix,
        session_id=sess,
        participant_id=part,
        take_id=take,
        segment_index=int(match.group(1)),
        ext=match.group(2),
        key=key,
    )

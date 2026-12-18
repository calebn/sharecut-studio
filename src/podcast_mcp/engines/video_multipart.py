"""Pure multipart upload, streamed 64 MiB range download, and lifecycle engine (#6032)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Any, Literal

from podcast_mcp.util.coded_error import CodedValueError

MULTIPART_PART_SIZE_BYTES: int = 16 * 1024 * 1024
MAX_MULTIPART_PARTS: int = 10_000
VIDEO_SEGMENT_MAX_BYTES: int = 4 * 1024 * 1024 * 1024
SESSION_QUOTA_MULTIPLIER: float = 2.0
DOWNLOAD_RANGE_BYTES: int = 64 * 1024 * 1024
DOWNLOAD_WINDOW_RANGES: int = 2
INCOMPLETE_MULTIPART_ABORT_DAYS: int = 3
REC_UPLOADS_EXPIRE_DAYS: int = 14
REC_UPLOADS_PREFIX: str = "rec-uploads/"

MediaKind = Literal["video", "audio"]
ChecksumMode = Literal["sha256", "content_md5"]
DownloadLifecycleState = Literal[
    "downloading",
    "paused_disk_full",
    "verifying_sha256",
    "fsync_partial",
    "atomic_rename",
    "ack",
    "delete_remote",
    "completed",
    "failed",
]

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SHA256_HEX_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z")
_MD5_HEX_RE = re.compile(r"\A[0-9a-fA-F]{32}\Z")
_SHA256_B64_RE = re.compile(r"\A[A-Za-z0-9+/]{43}=\Z")
_MD5_B64_RE = re.compile(r"\A[A-Za-z0-9+/]{22}==\Z")
_PAUSABLE_STATES = frozenset({"downloading", "verifying_sha256", "fsync_partial"})


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _bad_state(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_state")


def _is_seq(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _require_int(value: object, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}")
    return value


def _optional_int(value: object, name: str, *, minimum: int = 1) -> int | None:
    return None if value is None else _require_int(value, name, minimum=minimum)


def _require_finite_float(value: object, name: str, *, minimum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number")
    try:
        result = float(value)
    except OverflowError as exc:
        raise _invalid(f"{name} must be a finite number >= {minimum}") from exc
    if not math.isfinite(result) or result < minimum:
        raise _invalid(f"{name} must be a finite number >= {minimum}")
    return result


def _require_media_kind(media_kind: object) -> MediaKind:
    if media_kind in ("video", "audio"):
        return "video" if media_kind == "video" else "audio"
    raise _invalid("media_kind must be 'video' or 'audio'")


def _require_checksum_mode(mode: object, name: str = "checksum_mode") -> ChecksumMode:
    if mode in ("sha256", "content_md5"):
        return "sha256" if mode == "sha256" else "content_md5"
    raise _invalid(f"{name} must be 'sha256' or 'content_md5'")


def _require_sha256_hex(value: object, name: str = "expected_sha256") -> str:
    if not isinstance(value, str) or _SHA256_HEX_RE.fullmatch(value) is None:
        raise _invalid(f"{name} must be a 64-char hex SHA-256")
    return value.lower()


def _parse_part_checksum(value: object, mode: ChecksumMode) -> tuple[str, str] | None:
    if not isinstance(value, str) or _CTRL_RE.search(value) is not None:
        return None
    cleaned = value.strip(" ")
    hex_re, b64_re, digest_len = (
        (_SHA256_HEX_RE, _SHA256_B64_RE, 32) if mode == "sha256" else (_MD5_HEX_RE, _MD5_B64_RE, 16)
    )
    if hex_re.fullmatch(cleaned) is not None:
        raw = bytes.fromhex(cleaned)
        return base64.b64encode(raw).decode("ascii"), raw.hex()
    if b64_re.fullmatch(cleaned) is not None:
        try:
            raw = base64.b64decode(cleaned, validate=True)
        except binascii.Error:
            return None
        if len(raw) == digest_len and base64.b64encode(raw).decode("ascii") == cleaned:
            return cleaned, raw.hex()
    return None


def _clean_etag(etag: object) -> str | None:
    if not isinstance(etag, str) or _CTRL_RE.search(etag) is not None:
        return None
    s = etag.strip()
    if s.startswith('"') or s.endswith('"'):
        if len(s) < 2 or not (s.startswith('"') and s.endswith('"')):
            return None
        s = s[1:-1]
    return None if not s or any(ch.isspace() or ch in '"\\' for ch in s) else s


@dataclass(frozen=True)
class MultipartPartSpec:
    part_number: int
    start_byte: int
    end_byte_inclusive: int
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class MultipartUploadPlan:
    total_bytes: int
    part_size_bytes: int
    media_kind: MediaKind
    checksum_mode: ChecksumMode
    parts: tuple[MultipartPartSpec, ...]

    @property
    def part_count(self) -> int:
        return len(self.parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "part_count": self.part_count,
            "parts": [p.to_dict() for p in self.parts],
        }


@dataclass(frozen=True)
class UploadedPartRecord:
    part_number: int
    size_bytes: int
    etag: str
    checksum: str | None = None
    checksum_mode: ChecksumMode | None = None


def select_part_checksum_mode(bucket_supports_sha256: bool) -> ChecksumMode:
    """Select SHA-256 part checksums when supported by the bucket, else Content-MD5."""
    if not isinstance(bucket_supports_sha256, bool):
        raise _invalid("bucket_supports_sha256 must be a bool")
    return "sha256" if bucket_supports_sha256 else "content_md5"


def plan_multipart_upload(
    total_bytes: int,
    *,
    media_kind: MediaKind = "video",
    bucket_supports_sha256: bool = True,
    part_size_bytes: int = MULTIPART_PART_SIZE_BYTES,
    max_segment_bytes: int | None = None,
) -> MultipartUploadPlan:
    """Build an exact 1-indexed contiguous multipart upload plan."""
    total, part_size = (
        _require_int(total_bytes, "total_bytes", minimum=1),
        _require_int(part_size_bytes, "part_size_bytes", minimum=1),
    )
    kind, checksum_mode = (
        _require_media_kind(media_kind),
        select_part_checksum_mode(bucket_supports_sha256),
    )
    explicit_max = _optional_int(max_segment_bytes, "max_segment_bytes")
    cap = VIDEO_SEGMENT_MAX_BYTES if (explicit_max is None and kind == "video") else explicit_max
    if cap is not None and total > cap:
        raise CodedValueError(
            f"{kind} segment size {total} exceeds cap {cap}", code="quota_exceeded"
        )
    if (part_count := (total + part_size - 1) // part_size) > MAX_MULTIPART_PARTS:
        raise _invalid(f"multipart upload requires {part_count} parts > max {MAX_MULTIPART_PARTS}")
    parts = tuple(
        MultipartPartSpec(i + 1, s, min(s + part_size, total) - 1, min(part_size, total - s))
        for i, s in enumerate(range(0, total, part_size))
    )
    return MultipartUploadPlan(total, part_size, kind, checksum_mode, parts)


def _validate_plan_structure(plan: object) -> MultipartUploadPlan:
    if (
        not isinstance(plan, MultipartUploadPlan)
        or not _is_seq(plan.parts)
        or not (1 <= len(plan.parts) <= MAX_MULTIPART_PARTS)
    ):
        raise _invalid("plan must be a valid MultipartUploadPlan with 1..MAX_MULTIPART_PARTS parts")
    total = _require_int(plan.total_bytes, "plan.total_bytes", minimum=1)
    _require_int(plan.part_size_bytes, "plan.part_size_bytes", minimum=1)
    _require_media_kind(plan.media_kind)
    _require_checksum_mode(plan.checksum_mode, "plan.checksum_mode")
    cursor = 0
    for expected_num, spec in enumerate(plan.parts, start=1):
        if not isinstance(spec, MultipartPartSpec):
            raise _invalid("plan.parts entries must be MultipartPartSpec instances")
        pnum = _require_int(spec.part_number, "part_number", minimum=1)
        size = _require_int(spec.size_bytes, "size_bytes", minimum=1)
        s0 = _require_int(spec.start_byte, "start")
        e0 = _require_int(spec.end_byte_inclusive, "end")
        if pnum != expected_num or s0 != cursor or e0 != cursor + size - 1:
            raise _invalid("plan.parts must be contiguous 1..N specs matching total_bytes")
        cursor += size
    if cursor != total:
        raise _invalid("plan.parts sizes must sum to plan.total_bytes")
    return plan


def _validate_resume_inputs(
    plan: MultipartUploadPlan,
    uploaded_parts: Sequence[UploadedPartRecord],
    expected_checksums: Mapping[int, str] | None,
) -> tuple[dict[int, UploadedPartRecord], dict[int, tuple[str, str]]]:
    valid_plan = _validate_plan_structure(plan)
    if not _is_seq(uploaded_parts):
        raise _invalid("uploaded_parts must be a sequence of UploadedPartRecord")
    norm_exp: dict[int, tuple[str, str]] = {}
    if expected_checksums is not None:
        if not isinstance(expected_checksums, Mapping):
            raise _invalid("expected_checksums must be a mapping")
        for part_num, raw_cs in expected_checksums.items():
            idx = _require_int(part_num, "expected_checksums key", minimum=1)
            parsed = _parse_part_checksum(raw_cs, valid_plan.checksum_mode)
            if idx > valid_plan.part_count or parsed is None:
                raise _invalid(f"expected checksum for part {idx} is invalid")
            norm_exp[idx] = parsed
    by_part: dict[int, UploadedPartRecord] = {}
    for rec in uploaded_parts:
        if not isinstance(rec, UploadedPartRecord):
            raise _invalid("uploaded_parts entries must be UploadedPartRecord instances")
        pnum = _require_int(rec.part_number, "uploaded_part.part_number", minimum=1)
        if pnum > valid_plan.part_count or pnum in by_part:
            raise _invalid(f"invalid or duplicate uploaded part_number {pnum}")
        _require_int(rec.size_bytes, "uploaded_part.size_bytes")
        if not isinstance(rec.etag, str) or (
            rec.checksum is not None and not isinstance(rec.checksum, str)
        ):
            raise _invalid("uploaded_part.etag and checksum must be strings")
        if rec.checksum_mode is not None:
            _require_checksum_mode(rec.checksum_mode, "uploaded_part.checksum_mode")
        by_part[pnum] = rec
    return by_part, norm_exp


def _is_uploaded_part_valid(
    spec: MultipartPartSpec,
    rec: UploadedPartRecord | None,
    checksum_mode: ChecksumMode,
    expected: tuple[str, str] | None,
) -> tuple[bool, str | None, str | None]:
    if rec is None or rec.size_bytes != spec.size_bytes:
        return False, None, None
    clean_etag = _clean_etag(rec.etag)
    if clean_etag is None or (rec.checksum_mode is not None and rec.checksum_mode != checksum_mode):
        return False, None, None
    if rec.checksum is None:
        return (expected is None), clean_etag, None
    parsed = _parse_part_checksum(rec.checksum, checksum_mode)
    if parsed is None:
        return False, None, None
    normalized_checksum, canonical_hex = parsed
    if expected is not None and not hmac.compare_digest(canonical_hex, expected[1]):
        return False, None, None
    return True, clean_etag, normalized_checksum


def plan_missing_parts(
    plan: MultipartUploadPlan,
    uploaded_parts: Sequence[UploadedPartRecord],
    *,
    expected_checksums: Mapping[int, str] | None = None,
) -> tuple[MultipartPartSpec, ...]:
    """Return missing, size-mismatched, or checksum-mismatched parts in ascending order."""
    by_part, exp = _validate_resume_inputs(plan, uploaded_parts, expected_checksums)
    m = plan.checksum_mode
    return tuple(
        s
        for s in plan.parts
        if not _is_uploaded_part_valid(s, by_part.get(s.part_number), m, exp.get(s.part_number))[0]
    )


def build_complete_parts_manifest(
    plan: MultipartUploadPlan,
    uploaded_parts: Sequence[UploadedPartRecord],
    *,
    expected_checksums: Mapping[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Build an ascending CompleteMultipartUpload manifest, failing closed on any gap."""
    by_part, exp = _validate_resume_inputs(plan, uploaded_parts, expected_checksums)
    out: list[dict[str, Any]] = []
    bad: list[int] = []
    mode = plan.checksum_mode
    for s in plan.parts:
        ok, etag, cs = _is_uploaded_part_valid(
            s, by_part.get(s.part_number), mode, exp.get(s.part_number)
        )
        if not ok or etag is None:
            bad.append(s.part_number)
            continue
        item: dict[str, Any] = {"PartNumber": s.part_number, "ETag": f'"{etag}"'}
        if mode == "sha256" and cs is not None:
            item["ChecksumSHA256"] = cs
        out.append(item)
    if bad:
        raise _invalid(f"cannot complete multipart upload; invalid parts: {bad[:5]}")
    return out


@dataclass(frozen=True)
class DownloadRangeSpec:
    range_index: int
    start_byte: int
    end_byte_inclusive: int
    size_bytes: int

    @property
    def http_range_header(self) -> str:
        return f"bytes={self.start_byte}-{self.end_byte_inclusive}"

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "http_range_header": self.http_range_header}


@dataclass(frozen=True)
class DownloadPauseSnapshot:
    resume_from_byte: int
    next_range_index: int
    remaining_bytes: int
    project_mutated: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def plan_download_ranges(
    total_bytes: int,
    *,
    range_size_bytes: int = DOWNLOAD_RANGE_BYTES,
    start_offset_bytes: int = 0,
) -> tuple[DownloadRangeSpec, ...]:
    """Plan exact 0-indexed contiguous HTTP byte ranges covering ``[start_offset_bytes, total_bytes)``."""
    total = _require_int(total_bytes, "total_bytes", minimum=1)
    rsize = _require_int(range_size_bytes, "range_size_bytes", minimum=1)
    start_off = _require_int(start_offset_bytes, "start_offset_bytes")
    if start_off > total:
        raise _invalid(f"start_offset_bytes {start_off} exceeds total_bytes {total}")
    return tuple(
        DownloadRangeSpec(i, s, min(s + rsize, total) - 1, min(rsize, total - s))
        for i, s in enumerate(range(start_off, total, rsize))
    )


class StreamedDownloadWindow:
    """Bounded-memory range download buffer and crash-safe landing state machine."""

    def __init__(
        self,
        total_bytes: int,
        *,
        expected_sha256: str,
        range_size_bytes: int = DOWNLOAD_RANGE_BYTES,
        max_buffered_ranges: int = DOWNLOAD_WINDOW_RANGES,
    ) -> None:
        t = _require_int(total_bytes, "total_bytes", minimum=1)
        rs = _require_int(range_size_bytes, "range_size_bytes", minimum=1)
        mb = _require_int(max_buffered_ranges, "max_buffered_ranges", minimum=1)
        self._total_bytes, self._range_size_bytes, self._max_buffered_ranges = t, rs, mb
        self._expected_sha256 = _require_sha256_hex(expected_sha256, "expected_sha256")
        self._ranges = plan_download_ranges(t, range_size_bytes=rs)
        self._state: DownloadLifecycleState = "downloading"
        self._project_mutated = False
        self._next_flush_index = self._flushed_bytes = self._buffered_bytes = 0
        self._peak_buffered_bytes = 0
        self._buffer: dict[int, bytes] = {}
        self._hasher = hashlib.sha256()
        self._verified_sha256: str | None = None
        self._pause_snapshot: DownloadPauseSnapshot | None = None

    @property
    def total_bytes(self) -> int:
        return self._total_bytes

    @property
    def range_size_bytes(self) -> int:
        return self._range_size_bytes

    @property
    def max_buffered_ranges(self) -> int:
        return self._max_buffered_ranges

    @property
    def max_window_bytes(self) -> int:
        return self._max_buffered_ranges * self._range_size_bytes

    @property
    def ranges(self) -> tuple[DownloadRangeSpec, ...]:
        return self._ranges

    @property
    def state(self) -> DownloadLifecycleState:
        return self._state

    @property
    def project_mutated(self) -> bool:
        return self._project_mutated

    @property
    def next_flush_index(self) -> int:
        return self._next_flush_index

    @property
    def flushed_bytes(self) -> int:
        return self._flushed_bytes

    @property
    def buffered_bytes(self) -> int:
        return self._buffered_bytes

    @property
    def peak_buffered_bytes(self) -> int:
        return self._peak_buffered_bytes

    @property
    def verified_sha256(self) -> str | None:
        return self._verified_sha256

    @property
    def pause_snapshot(self) -> DownloadPauseSnapshot | None:
        return self._pause_snapshot

    def next_requestable_ranges(self) -> tuple[DownloadRangeSpec, ...]:
        """Return unbuffered, unflushed ranges inside the active sliding window."""
        if self._state != "downloading":
            return ()
        end = min(len(self._ranges), self._next_flush_index + self._max_buffered_ranges)
        return tuple(
            self._ranges[i] for i in range(self._next_flush_index, end) if i not in self._buffer
        )

    def _extract_chunk(self, payload: bytes | bytearray | memoryview) -> bytes:
        if not isinstance(payload, (bytes, bytearray, memoryview)):
            raise _invalid("payload must be bytes-like")
        if not isinstance(payload, memoryview):
            return bytes(payload)
        try:
            if payload.ndim != 1 or payload.itemsize != 1:
                raise _invalid("memoryview payload must be 1-D byte-sized")
            return payload.tobytes()
        except ValueError as exc:
            raise _invalid("memoryview payload is released or invalid") from exc

    def accept_range(
        self, range_index: int, payload: bytes | bytearray | memoryview
    ) -> tuple[bytes, ...]:
        """Accept one in-window range and return contiguous chunks ready for sequential write."""
        if self._state != "downloading":
            raise _bad_state(f"cannot accept range in state {self._state!r}")
        idx = _require_int(range_index, "range_index", minimum=0)
        end = min(len(self._ranges), self._next_flush_index + self._max_buffered_ranges)
        if not (self._next_flush_index <= idx < end) or idx in self._buffer:
            raise _invalid(f"range_index {idx} outside window or already buffered")
        chunk = self._extract_chunk(payload)
        expected_size = self._ranges[idx].size_bytes
        if len(chunk) != expected_size:
            raise _invalid(f"range {idx} length {len(chunk)} != expected {expected_size}")
        self._buffer[idx] = chunk
        self._buffered_bytes += len(chunk)
        self._peak_buffered_bytes = max(self._peak_buffered_bytes, self._buffered_bytes)
        ready: list[bytes] = []
        while self._next_flush_index in self._buffer:
            chunk_i = self._buffer.pop(self._next_flush_index)
            self._buffered_bytes -= len(chunk_i)
            self._hasher.update(chunk_i)
            self._flushed_bytes += len(chunk_i)
            self._next_flush_index += 1
            ready.append(chunk_i)
        if self._flushed_bytes == self._total_bytes:
            self._state = "verifying_sha256"
        return tuple(ready)

    def pause_on_disk_full(self, reason: str = "disk_full") -> DownloadPauseSnapshot:
        """Release buffered ranges and pause without mutating project state."""
        if self._state not in _PAUSABLE_STATES:
            raise _bad_state(f"cannot pause download in state {self._state!r}")
        if not isinstance(reason, str) or _CTRL_RE.search(reason) is not None or not reason.strip():
            raise _invalid("reason must be a clean non-empty string")
        self._buffer.clear()
        self._buffered_bytes, self._verified_sha256, self._state = 0, None, "paused_disk_full"
        rem = self._total_bytes - self._flushed_bytes
        self._pause_snapshot = DownloadPauseSnapshot(
            self._flushed_bytes, self._next_flush_index, rem, False, reason.strip()
        )
        return self._pause_snapshot

    def resume_from_pause(self) -> tuple[DownloadRangeSpec, ...]:
        """Resume from ``paused_disk_full`` while preserving flushed progress and rolling SHA-256."""
        if self._state != "paused_disk_full":
            raise _bad_state(f"cannot resume download from state {self._state!r}")
        if self._flushed_bytes == self._total_bytes:
            self._state = "verifying_sha256"
            return ()
        self._state = "downloading"
        return self.next_requestable_ranges()

    def verify_sha256(self) -> str:
        """Verify the rolling SHA-256 digest after all bytes have been flushed."""
        if self._state != "verifying_sha256" or self._flushed_bytes != self._total_bytes:
            raise _bad_state(f"cannot verify SHA-256 in state {self._state!r}")
        actual = self._hasher.hexdigest()
        if not hmac.compare_digest(actual, self._expected_sha256):
            self._state = "failed"
            raise CodedValueError("downloaded payload SHA-256 mismatch", code="checksum_mismatch")
        self._verified_sha256 = actual
        self._state = "fsync_partial"
        return actual

    def _check_transition(
        self, expected: DownloadLifecycleState, target: DownloadLifecycleState
    ) -> None:
        if self._state != expected:
            raise _bad_state(f"cannot mark {expected} in state {self._state!r}")
        self._state = target

    def mark_fsync_partial(self) -> None:
        self._check_transition("fsync_partial", "atomic_rename")

    def mark_atomic_rename(self) -> None:
        self._check_transition("atomic_rename", "ack")

    def mark_ack(self) -> None:
        self._check_transition("ack", "delete_remote")
        self._project_mutated = True

    def mark_delete_remote(self) -> None:
        self._check_transition("delete_remote", "completed")


def build_bucket_lifecycle_rules(
    *,
    prefix: str = REC_UPLOADS_PREFIX,
    abort_incomplete_days: int = INCOMPLETE_MULTIPART_ABORT_DAYS,
    expire_days: int = REC_UPLOADS_EXPIRE_DAYS,
) -> dict[str, Any]:
    """Build portable S3/R2/MinIO lifecycle rules for aborting and expiring uploads."""
    if (
        not isinstance(prefix, str)
        or not prefix.endswith("/")
        or prefix.startswith("/")
        or prefix.strip() != prefix
        or _CTRL_RE.search(prefix) is not None
        or "\\" in prefix
        or any(seg in ("", ".", "..") for seg in prefix[:-1].split("/"))
    ):
        raise _invalid("prefix must be a relative slash-terminated bucket key prefix")
    abort_days = _require_int(abort_incomplete_days, "abort_incomplete_days", minimum=1)
    exp_days = _require_int(expire_days, "expire_days", minimum=1)
    if exp_days < abort_days:
        raise _invalid("expire_days must be >= abort_incomplete_days")
    a_id, e_id = "sharecut-abort-incomplete-multipart", "sharecut-expire-rec-uploads"
    specs = (
        (a_id, "AbortIncompleteMultipartUpload", {"DaysAfterInitiation": abort_days}),
        (e_id, "Expiration", {"Days": exp_days}),
    )
    return {
        "Rules": [
            {"ID": rid, "Status": "Enabled", "Filter": {"Prefix": prefix}, a: c}
            for rid, a, c in specs
        ]
    }


@dataclass(frozen=True)
class SessionQuotaDecision:
    allowed: bool
    reason: str
    media_kind: MediaKind
    quota_bytes: int | None
    used_bytes: int
    candidate_bytes: int
    remaining_bytes: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_session_quota(
    *,
    projected_session_bytes: int,
    committed_bytes: int,
    in_flight_bytes: int,
    candidate_segment_bytes: int,
    media_kind: MediaKind = "video",
    multiplier: float = SESSION_QUOTA_MULTIPLIER,
    video_segment_max_bytes: int = VIDEO_SEGMENT_MAX_BYTES,
    audio_segment_max_bytes: int | None = None,
    audio_session_cap_bytes: int | None = None,
) -> SessionQuotaDecision:
    """Evaluate whether a candidate segment fits within per-segment and per-session caps."""
    kind = _require_media_kind(media_kind)
    p_min = 1 if kind == "video" else 0
    projected = _require_int(projected_session_bytes, "projected_session_bytes", minimum=p_min)
    used = _require_int(committed_bytes, "committed_bytes")
    used += _require_int(in_flight_bytes, "in_flight_bytes")
    cand = _require_int(candidate_segment_bytes, "candidate_segment_bytes", minimum=1)
    mult = _require_finite_float(multiplier, "multiplier", minimum=1.0)
    vid_cap = _require_int(video_segment_max_bytes, "video_segment_max_bytes", minimum=1)
    aud_seg = _optional_int(audio_segment_max_bytes, "audio_segment_max_bytes")
    aud_cap = _optional_int(audio_session_cap_bytes, "audio_session_cap_bytes")
    seg_cap = vid_cap if kind == "video" else aud_seg
    quota = int(projected * Fraction(str(mult))) if kind == "video" else aud_cap
    rem0 = None if quota is None else max(0, quota - used)
    if seg_cap is not None and cand > seg_cap:
        return SessionQuotaDecision(False, "segment_cap_exceeded", kind, quota, used, cand, rem0)
    if quota is not None and used + cand > quota:
        return SessionQuotaDecision(False, "session_quota_exceeded", kind, quota, used, cand, rem0)
    rem1 = None if quota is None else quota - (used + cand)
    return SessionQuotaDecision(True, "ok", kind, quota, used, cand, rem1)

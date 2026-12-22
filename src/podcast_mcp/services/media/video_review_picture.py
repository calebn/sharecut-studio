"""Backend Guest Review Picture manifest, 10 s segment diff, pinning & egress service (VID-17)."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal
from urllib.parse import unquote

from podcast_mcp.util.coded_error import CodedValueError

GUEST_SAFE_PICTURE_TIERS: frozenset[str] = frozenset({"proxy_360p", "proxy_540p", "full_res_still"})
REVIEW_SEGMENT_DURATION_SEC: float = 10.0

_MAX_URI_DECODE_ROUNDS = 8
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_BAD_PCT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_SCHEME_OR_DRIVE_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|[a-z]:[\\/])", re.IGNORECASE)
_HOST_ROOT_RE = re.compile(
    r"^/(?:Users|home|Volumes|var|tmp|private|etc|opt|root|mnt|media|srv)(?:/|$)",
    re.IGNORECASE,
)
_SAFE_SHARE_ABS_PREFIXES: tuple[str, ...] = ("/api/share/", "/api/review/")
_LISTEN_ONLY_MODES: frozenset[str] = frozenset({"deliver_listen", "listen"})

EgressBudgetReason = Literal[
    "within_budget",
    "egress_cap_reached",
    "segment_exceeds_remaining_cap",
]
ReviewPictureAspectRatio = Literal["16:9", "9:16", "1:1", "4:5"]
REVIEW_PICTURE_ASPECT_RATIOS: tuple[ReviewPictureAspectRatio, ...] = ("16:9", "9:16", "1:1", "4:5")


def _validate_aspect_ratio(raw: object) -> ReviewPictureAspectRatio:
    if isinstance(raw, str):
        for ratio in REVIEW_PICTURE_ASPECT_RATIOS:
            if ratio == raw:
                return ratio
    raise CodedValueError(
        "aspect_ratio must be one of 16:9, 9:16, 1:1, or 4:5.", code="invalid_input"
    )


def _req_non_empty_id(raw: object, field: str, *, code: str = "invalid_input") -> str:
    if not isinstance(raw, str):
        raise CodedValueError(f"{field} must be a non-empty string.", code=code)
    cleaned = raw.strip()
    if not cleaned or _CTRL_RE.search(cleaned):
        raise CodedValueError(f"{field} must be a safe non-empty string.", code=code)
    return cleaned


def _req_int(raw: object, field: str, *, min_value: int = 0) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise CodedValueError(f"{field} must be an integer.", code="invalid_input")
    if raw < min_value:
        raise CodedValueError(f"{field} must be >= {min_value}.", code="invalid_input")
    return raw


def _req_finite_number(
    raw: object, field: str, *, min_value: float = 0.0, strict_gt: bool = False
) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise CodedValueError(f"{field} must be a finite number.", code="invalid_input")
    val = float(raw)
    if not math.isfinite(val):
        raise CodedValueError(f"{field} must be finite.", code="invalid_input")
    if strict_gt and val <= min_value:
        raise CodedValueError(f"{field} must be > {min_value}.", code="invalid_input")
    if not strict_gt and val < min_value:
        raise CodedValueError(f"{field} must be >= {min_value}.", code="invalid_input")
    return val


def _is_clean_relative_target(candidate: str) -> bool:
    collapsed = re.sub(r"/+", "/", candidate)
    path_only = re.split(r"[?#]", collapsed, maxsplit=1)[0]
    if "\\" in candidate or _HOST_ROOT_RE.match(path_only):
        return False
    segments = [seg for part in re.split(r"[?#]", collapsed) for seg in part.split("/")]
    if "." in segments or ".." in segments:
        return False
    if path_only.startswith("/"):
        return any(
            path_only.startswith(prefix) and len(path_only) > len(prefix)
            for prefix in _SAFE_SHARE_ABS_PREFIXES
        )
    return bool(path_only)


def is_safe_guest_picture_uri(raw_uri: object) -> bool:
    """Return True when *raw_uri* is a traversal-free share/review relative URI."""
    if not isinstance(raw_uri, str):
        return False
    current = raw_uri.strip()
    if not current:
        return False
    for step in range(_MAX_URI_DECODE_ROUNDS + 1):
        if not current or _CTRL_RE.search(current) or _SCHEME_OR_DRIVE_RE.match(current):
            return False
        if "%" not in current:
            return _is_clean_relative_target(current)
        if step == _MAX_URI_DECODE_ROUNDS or _BAD_PCT_RE.search(current):
            return False
        try:
            decoded_raw = unquote(current, encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            return False
        if _CTRL_RE.search(decoded_raw):
            return False
        current = decoded_raw.strip()
    return False


@dataclass(frozen=True)
class ReviewPictureManifestEntry:
    """One picture tier manifest item before or after guest sanitization.

    ``start_sec`` and ``end_sec`` are on the edited timeline. The file plays from
    ``media_start_sec`` at ``media_rate`` there; rate 0 holds that frame.
    """

    tier: str
    uri: str
    segment_index: int | None = None
    segment_hash: str | None = None
    bytes: int | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    media_start_sec: float | None = None
    media_rate: float | None = None
    camera_id: str | None = None
    local_only: bool = False

    def to_wire(self) -> Mapping[str, Any]:
        """Serialize into the camelCase ``GuestReviewPictureManifestEntry`` wire shape."""
        payload: dict[str, Any] = {"tier": self.tier, "uri": self.uri}
        if self.segment_index is not None:
            payload["segmentIndex"] = self.segment_index
        if self.segment_hash is not None:
            payload["segmentHash"] = self.segment_hash
        if self.bytes is not None:
            payload["bytes"] = self.bytes
        if self.start_sec is not None:
            payload["startSec"] = self.start_sec
        if self.end_sec is not None:
            payload["endSec"] = self.end_sec
        if self.media_start_sec:
            payload["mediaStartSec"] = self.media_start_sec
        if self.media_rate is not None and self.media_rate != 1.0:
            payload["mediaRate"] = self.media_rate
        if self.camera_id is not None:
            payload["cameraId"] = self.camera_id
        return payload


@dataclass(frozen=True)
class SanitizedGuestPictureManifest:
    """Guest-safe picture manifest with local-only, proxy-1080p, and unsafe URIs stripped."""

    manifest_version: str
    entries: tuple[ReviewPictureManifestEntry, ...]
    stripped_count: int

    def to_wire(self) -> Mapping[str, Any]:
        """Serialize into ``GuestReviewPicturePayload['manifest']``."""
        return {
            "manifestVersion": self.manifest_version,
            "entries": [entry.to_wire() for entry in self.entries],
        }


@dataclass(frozen=True)
class ReviewSegmentDescriptor:
    """One content-addressed 10 s picture review segment."""

    index: int
    hash: str
    bytes: int
    start_sec: float
    end_sec: float

    def to_wire(self) -> Mapping[str, Any]:
        """Serialize into ``GuestReviewPictureSegment``."""
        return {
            "index": self.index,
            "hash": self.hash,
            "bytes": self.bytes,
            "startSec": self.start_sec,
            "endSec": self.end_sec,
        }


@dataclass(frozen=True)
class VersionedReviewPictureManifest:
    """Versioned segment list carried as ``frozenManifest`` or ``liveManifest``."""

    manifest_version: str
    segments: tuple[ReviewSegmentDescriptor, ...]
    version_id: str | None = None

    def to_wire(self) -> Mapping[str, Any]:
        """Serialize into ``frozenManifest`` / ``liveManifest`` wire mapping."""
        payload: dict[str, Any] = {
            "manifestVersion": self.manifest_version,
            "segments": [seg.to_wire() for seg in self.segments],
        }
        if self.version_id is not None:
            payload["versionId"] = self.version_id
        return payload


@dataclass(frozen=True)
class ReviewSegmentDiff:
    """Incremental 10 s content-addressed diff between frozen and live segment manifests."""

    reused_hashes: tuple[str, ...]
    reused_segments: tuple[ReviewSegmentDescriptor, ...]
    changed_segments: tuple[ReviewSegmentDescriptor, ...]
    removed_indices: tuple[int, ...]
    reused_bytes: int
    delta_bytes: int
    total_live_bytes: int
    saved_bytes: int


@dataclass(frozen=True)
class PinnedReviewPictureVersion:
    """Pinned ``ReviewMixVersion`` integrity contract for frozen guest picture links."""

    version_id: str
    manifest_version: str
    expected_segment_hashes: tuple[str, ...]
    version_label: str | None = None

    def to_wire(self) -> Mapping[str, Any]:
        """Serialize into ``GuestReviewPicturePayload['pinnedVersion']``."""
        payload: dict[str, Any] = {
            "versionId": self.version_id,
            "manifestVersion": self.manifest_version,
            "expectedSegmentHashes": list(self.expected_segment_hashes),
        }
        if self.version_label is not None:
            payload["versionLabel"] = self.version_label
        return payload


@dataclass(frozen=True)
class ReviewEgressBudgetDecision:
    """Result of per-link egress cap evaluation."""

    cap_bytes: int
    consumed_bytes: int
    next_segment_bytes: int | None
    remaining_bytes: int
    allowed: bool
    egress_exhausted: bool
    reason: EgressBudgetReason

    def to_wire(self) -> Mapping[str, Any]:
        """Serialize into ``GuestReviewPicturePayload['egressBudget']``."""
        payload: dict[str, Any] = {
            "capBytes": self.cap_bytes,
            "consumedBytes": self.consumed_bytes,
        }
        if self.next_segment_bytes is not None:
            payload["nextSegmentBytes"] = self.next_segment_bytes
        return payload


@dataclass(frozen=True)
class GuestReviewPictureRequest:
    """Input bundle for ``build_guest_review_picture_payload``."""

    video_enabled: bool
    deliver_listen: bool = False
    picture_enabled: bool = True
    manifest_version: str = ""
    entries: Sequence[ReviewPictureManifestEntry] = ()
    guest_mode: str | None = None
    share_capabilities: Sequence[str] | None = None
    pinned_version: PinnedReviewPictureVersion | None = None
    frozen_review: bool = False
    frozen_manifest: VersionedReviewPictureManifest | None = None
    live_manifest: VersionedReviewPictureManifest | None = None
    camera_id: str | None = None
    aspect_ratio: ReviewPictureAspectRatio | None = None
    egress_budget: ReviewEgressBudgetDecision | None = None


@dataclass(frozen=True)
class GuestReviewPicturePayloadResult:
    """Validated guest Review-with-Picture payload descriptor ready for wire projection."""

    enabled: bool
    deliver_listen: bool
    manifest: SanitizedGuestPictureManifest
    pinned_version: PinnedReviewPictureVersion | None = None
    frozen_manifest: VersionedReviewPictureManifest | None = None
    live_manifest: VersionedReviewPictureManifest | None = None
    camera_id: str | None = None
    aspect_ratio: ReviewPictureAspectRatio | None = None
    egress_budget: ReviewEgressBudgetDecision | None = None
    egress_exhausted: bool | None = None

    def to_wire(self) -> Mapping[str, Any]:
        """Serialize into ``GuestReviewPicturePayload`` camelCase shape."""
        payload: dict[str, Any] = {
            "enabled": self.enabled,
            "deliver_listen": self.deliver_listen,
            "manifest": self.manifest.to_wire(),
        }
        if self.pinned_version is not None:
            payload["pinnedVersion"] = self.pinned_version.to_wire()
        versioned: dict[str, Any] = {}
        if self.frozen_manifest is not None:
            versioned["frozenManifest"] = self.frozen_manifest.to_wire()
        if self.live_manifest is not None:
            versioned["liveManifest"] = self.live_manifest.to_wire()
        if versioned:
            payload["versionedManifests"] = versioned
        if self.camera_id is not None:
            payload["cameraId"] = self.camera_id
        if self.aspect_ratio is not None:
            payload["aspectRatio"] = self.aspect_ratio
        if self.egress_budget is not None:
            payload["egressBudget"] = self.egress_budget.to_wire()
        if self.egress_exhausted is not None:
            payload["egressExhausted"] = self.egress_exhausted
        return payload


def _sanitize_entry(raw: ReviewPictureManifestEntry) -> ReviewPictureManifestEntry | None:
    if (
        raw.local_only
        or raw.tier not in GUEST_SAFE_PICTURE_TIERS
        or not is_safe_guest_picture_uri(raw.uri)
    ):
        return None
    seg_idx = (
        _req_int(raw.segment_index, "entry.segment_index")
        if raw.segment_index is not None
        else None
    )
    seg_hash = (
        _req_non_empty_id(raw.segment_hash, "entry.segment_hash")
        if raw.segment_hash is not None
        else None
    )
    seg_bytes = _req_int(raw.bytes, "entry.bytes") if raw.bytes is not None else None
    start_sec = (
        _req_finite_number(raw.start_sec, "entry.start_sec") if raw.start_sec is not None else None
    )
    end_sec = _req_finite_number(raw.end_sec, "entry.end_sec") if raw.end_sec is not None else None
    if start_sec is not None and end_sec is not None and end_sec < start_sec:
        raise CodedValueError("entry.end_sec cannot be less than start_sec.", code="invalid_input")
    media_start = (
        _req_finite_number(raw.media_start_sec, "entry.media_start_sec")
        if raw.media_start_sec is not None
        else None
    )
    media_rate = (
        _req_finite_number(raw.media_rate, "entry.media_rate")
        if raw.media_rate is not None
        else None
    )
    camera_id = (
        _req_non_empty_id(raw.camera_id, "entry.camera_id") if raw.camera_id is not None else None
    )
    return ReviewPictureManifestEntry(
        tier=raw.tier,
        uri=raw.uri.strip(),
        segment_index=seg_idx,
        segment_hash=seg_hash,
        bytes=seg_bytes,
        start_sec=start_sec,
        end_sec=end_sec,
        media_start_sec=media_start,
        media_rate=media_rate,
        camera_id=camera_id,
        local_only=False,
    )


def sanitize_guest_picture_manifest(
    manifest_version: str,
    entries: Sequence[ReviewPictureManifestEntry],
) -> SanitizedGuestPictureManifest:
    """Strip local-only tiers/flags and unsafe URIs, deduplicating per ``(tier, segmentIndex)``."""
    clean_version = _req_non_empty_id(manifest_version, "manifest_version")
    kept: list[ReviewPictureManifestEntry] = []
    seen_segments: set[tuple[str, int]] = set()
    stripped = 0
    for item in entries:
        clean = _sanitize_entry(item)
        if clean is None:
            stripped += 1
            continue
        if clean.segment_index is not None:
            key = (clean.tier, clean.segment_index)
            if key in seen_segments:
                stripped += 1
                continue
            seen_segments.add(key)
        kept.append(clean)
    return SanitizedGuestPictureManifest(
        manifest_version=clean_version,
        entries=tuple(kept),
        stripped_count=stripped,
    )


def plan_review_segments(
    duration_sec: float,
    segment_bytes: Sequence[int],
    *,
    content_tokens: Sequence[str | bytes] | None = None,
    segment_duration_sec: float = REVIEW_SEGMENT_DURATION_SEC,
) -> tuple[ReviewSegmentDescriptor, ...]:
    """Partition *duration_sec* into 10 s content-addressed segments with SHA-256 digests."""
    total_dur = _req_finite_number(duration_sec, "duration_sec", strict_gt=True)
    step_dur = _req_finite_number(segment_duration_sec, "segment_duration_sec", strict_gt=True)
    total_frac = Fraction(str(total_dur))
    step_frac = Fraction(str(step_dur))
    quot, rem = divmod(total_frac, step_frac)
    count = int(quot) + (1 if rem > 0 else 0)
    if len(segment_bytes) != count:
        raise CodedValueError(
            f"segment_bytes length ({len(segment_bytes)}) must match planned segments ({count}).",
            code="invalid_input",
        )
    if content_tokens is not None and len(content_tokens) != count:
        raise CodedValueError(
            f"content_tokens length ({len(content_tokens)}) must match planned segments ({count}).",
            code="invalid_input",
        )
    descriptors: list[ReviewSegmentDescriptor] = []
    for idx in range(count):
        seg_size = _req_int(segment_bytes[idx], f"segment_bytes[{idx}]", min_value=1)
        start_val = round(float(Fraction(idx) * step_frac), 6)
        end_val = round(min(total_dur, float(Fraction(idx + 1) * step_frac)), 6)
        raw_token = (
            content_tokens[idx]
            if content_tokens is not None
            else f"seg:{idx}:{start_val:.6f}-{end_val:.6f}:{seg_size}"
        )
        token_bytes = raw_token.encode("utf-8") if isinstance(raw_token, str) else raw_token
        if not token_bytes:
            raise CodedValueError(f"content_tokens[{idx}] cannot be empty.", code="invalid_input")
        digest = hashlib.sha256(token_bytes).hexdigest()
        descriptors.append(
            ReviewSegmentDescriptor(
                index=idx,
                hash=digest,
                bytes=seg_size,
                start_sec=start_val,
                end_sec=end_val,
            )
        )
    return tuple(descriptors)


def _validate_segment_sequence(
    segments: Sequence[ReviewSegmentDescriptor],
    label: str,
) -> tuple[ReviewSegmentDescriptor, ...]:
    seen_indices: set[int] = set()
    validated: list[ReviewSegmentDescriptor] = []
    for item in segments:
        idx = _req_int(item.index, f"{label}.index")
        if idx in seen_indices:
            raise CodedValueError(
                f"{label} contains duplicate segment index {idx}.", code="invalid_input"
            )
        seen_indices.add(idx)
        seg_hash = _req_non_empty_id(item.hash, f"{label}.hash")
        seg_bytes = _req_int(item.bytes, f"{label}.bytes")
        start_sec = _req_finite_number(item.start_sec, f"{label}.start_sec")
        end_sec = _req_finite_number(item.end_sec, f"{label}.end_sec")
        if end_sec < start_sec:
            raise CodedValueError(f"{label}.end_sec < start_sec.", code="invalid_input")
        validated.append(
            ReviewSegmentDescriptor(
                index=idx,
                hash=seg_hash,
                bytes=seg_bytes,
                start_sec=start_sec,
                end_sec=end_sec,
            )
        )
    validated.sort(key=lambda s: s.index)
    return tuple(validated)


def _segments_from_input(
    source: VersionedReviewPictureManifest | Sequence[ReviewSegmentDescriptor],
    label: str,
) -> tuple[ReviewSegmentDescriptor, ...]:
    raw_segments = source.segments if isinstance(source, VersionedReviewPictureManifest) else source
    return _validate_segment_sequence(raw_segments, label)


def diff_review_segment_manifests(
    frozen: VersionedReviewPictureManifest | Sequence[ReviewSegmentDescriptor],
    live: VersionedReviewPictureManifest | Sequence[ReviewSegmentDescriptor],
) -> ReviewSegmentDiff:
    """Compute reused hashes, changed/new segments, removed indices, and byte delta."""
    frozen_segs = _segments_from_input(frozen, "frozen")
    live_segs = _segments_from_input(live, "live")
    frozen_hashes = {seg.hash for seg in frozen_segs}
    live_indices = {seg.index for seg in live_segs}
    reused: list[ReviewSegmentDescriptor] = []
    changed: list[ReviewSegmentDescriptor] = []
    reused_bytes = 0
    delta_bytes = 0
    for seg in live_segs:
        if seg.hash in frozen_hashes:
            reused.append(seg)
            reused_bytes += seg.bytes
        else:
            changed.append(seg)
            delta_bytes += seg.bytes
    removed = tuple(seg.index for seg in frozen_segs if seg.index not in live_indices)
    return ReviewSegmentDiff(
        reused_hashes=tuple(seg.hash for seg in reused),
        reused_segments=tuple(reused),
        changed_segments=tuple(changed),
        removed_indices=removed,
        reused_bytes=reused_bytes,
        delta_bytes=delta_bytes,
        total_live_bytes=reused_bytes + delta_bytes,
        saved_bytes=reused_bytes,
    )


def build_pinned_review_version(
    *,
    version_id: str,
    manifest_version: str,
    segments: Sequence[ReviewSegmentDescriptor],
    version_label: str | None = None,
    manifest: SanitizedGuestPictureManifest | None = None,
) -> PinnedReviewPictureVersion:
    """Construct a pinned ``ReviewMixVersion`` integrity contract failing closed on mismatch."""
    clean_vid = _req_non_empty_id(version_id, "version_id", code="frozen_review_view_unavailable")
    clean_mver = _req_non_empty_id(
        manifest_version, "manifest_version", code="frozen_review_view_unavailable"
    )
    clean_label = (
        _req_non_empty_id(version_label, "version_label", code="frozen_review_view_unavailable")
        if version_label is not None
        else None
    )
    if manifest is not None and manifest.manifest_version != clean_mver:
        raise CodedValueError(
            "Pinned manifest_version does not match guest manifest_version.",
            code="frozen_review_view_unavailable",
        )
    ordered = _validate_segment_sequence(segments, "pinned.segments")
    if any(seg.index != pos for pos, seg in enumerate(ordered)):
        raise CodedValueError(
            "Pinned segments must form a contiguous 0..N-1 sequence.",
            code="frozen_review_view_unavailable",
        )
    return PinnedReviewPictureVersion(
        version_id=clean_vid,
        manifest_version=clean_mver,
        expected_segment_hashes=tuple(seg.hash for seg in ordered),
        version_label=clean_label,
    )


def evaluate_review_egress_budget(
    cap_bytes: int,
    consumed_bytes: int,
    next_segment_bytes: int | None = None,
) -> ReviewEgressBudgetDecision:
    """Evaluate remaining per-link egress cap without affecting audio delivery."""
    cap = _req_int(cap_bytes, "cap_bytes")
    consumed = _req_int(consumed_bytes, "consumed_bytes")
    nxt = (
        _req_int(next_segment_bytes, "next_segment_bytes")
        if next_segment_bytes is not None
        else None
    )
    remaining = max(0, cap - consumed)
    next_val = 0 if nxt is None else nxt
    reason: EgressBudgetReason
    if cap == 0 or remaining == 0:
        reason = "egress_cap_reached"
    elif next_val > remaining:
        reason = "segment_exceeds_remaining_cap"
    else:
        reason = "within_budget"
    allowed = reason == "within_budget"
    return ReviewEgressBudgetDecision(
        cap_bytes=cap,
        consumed_bytes=consumed,
        next_segment_bytes=nxt,
        remaining_bytes=remaining,
        allowed=allowed,
        egress_exhausted=not allowed,
        reason=reason,
    )


def _is_deliver_listen_excluded(request: GuestReviewPictureRequest) -> bool:
    if request.deliver_listen:
        return True
    if request.guest_mode is not None and request.guest_mode.strip().lower() in _LISTEN_ONLY_MODES:
        return True
    return request.share_capabilities is not None and "view" not in {
        cap.strip() for cap in request.share_capabilities
    }


def _validate_versioned_manifest(
    manifest: VersionedReviewPictureManifest,
    label: str,
) -> VersionedReviewPictureManifest:
    ver = _req_non_empty_id(manifest.manifest_version, f"{label}.manifest_version")
    vid = (
        _req_non_empty_id(manifest.version_id, f"{label}.version_id")
        if manifest.version_id is not None
        else None
    )
    segs = _validate_segment_sequence(manifest.segments, f"{label}.segments")
    return VersionedReviewPictureManifest(manifest_version=ver, segments=segs, version_id=vid)


def _validate_pin_alignment(
    sanitized: SanitizedGuestPictureManifest,
    pin: PinnedReviewPictureVersion,
    frozen_manifest: VersionedReviewPictureManifest | None,
) -> PinnedReviewPictureVersion:
    fc = "frozen_review_view_unavailable"
    pin_vid = _req_non_empty_id(pin.version_id, "pinned_version.version_id", code=fc)
    pin_mver = _req_non_empty_id(pin.manifest_version, "pinned_version.manifest_version", code=fc)
    clean_label = (
        _req_non_empty_id(pin.version_label, "pinned_version.version_label", code=fc)
        if pin.version_label is not None
        else None
    )
    expected_hashes = tuple(
        _req_non_empty_id(h, "pinned_version.expected_segment_hashes", code=fc)
        for h in pin.expected_segment_hashes
    )
    if pin_mver != sanitized.manifest_version:
        raise CodedValueError(
            "pinned_version.manifest_version does not match guest manifest_version.", code=fc
        )
    if frozen_manifest is None:
        raise CodedValueError("frozen_manifest is required when pinned_version is set.", code=fc)
    if frozen_manifest.manifest_version != pin_mver:
        raise CodedValueError(
            "frozen_manifest.manifest_version does not match pinned_version.manifest_version.",
            code=fc,
        )
    if frozen_manifest.version_id is not None and frozen_manifest.version_id != pin_vid:
        raise CodedValueError(
            "frozen_manifest.version_id does not match pinned_version.version_id.", code=fc
        )
    hashes = tuple(seg.hash for seg in frozen_manifest.segments)
    contiguous = all(seg.index == idx for idx, seg in enumerate(frozen_manifest.segments))
    if not contiguous or hashes != expected_hashes:
        raise CodedValueError(
            "frozen_manifest segments do not match pinned_version.expected_segment_hashes.",
            code="frozen_review_view_unavailable",
        )
    return PinnedReviewPictureVersion(
        version_id=pin_vid,
        manifest_version=pin_mver,
        expected_segment_hashes=expected_hashes,
        version_label=clean_label,
    )


def build_guest_review_picture_result(
    request: GuestReviewPictureRequest,
) -> GuestReviewPicturePayloadResult | None:
    """Validate gating, sanitize guest tiers/URIs, and build the typed payload result or ``None``."""
    if (
        not request.video_enabled
        or _is_deliver_listen_excluded(request)
        or not request.picture_enabled
        or (
            request.frozen_review
            and (request.pinned_version is None or request.frozen_manifest is None)
        )
    ):
        return None
    if not request.manifest_version.strip():
        return None
    sanitized = sanitize_guest_picture_manifest(request.manifest_version, request.entries)
    if not sanitized.entries:
        return None
    frozen_validated = (
        _validate_versioned_manifest(request.frozen_manifest, "frozen_manifest")
        if request.frozen_manifest is not None
        else None
    )
    live_validated = (
        _validate_versioned_manifest(request.live_manifest, "live_manifest")
        if request.live_manifest is not None
        else None
    )
    if frozen_validated is not None and request.pinned_version is None:
        raise CodedValueError(
            "pinned_version is required when frozen_manifest is present.",
            code="frozen_review_view_unavailable",
        )
    normalized_pin = (
        _validate_pin_alignment(sanitized, request.pinned_version, frozen_validated)
        if request.pinned_version is not None
        else None
    )
    camera_id = (
        _req_non_empty_id(request.camera_id, "camera_id") if request.camera_id is not None else None
    )
    aspect_ratio = (
        _validate_aspect_ratio(request.aspect_ratio) if request.aspect_ratio is not None else None
    )
    re_evaluated_budget = (
        evaluate_review_egress_budget(
            request.egress_budget.cap_bytes,
            request.egress_budget.consumed_bytes,
            request.egress_budget.next_segment_bytes,
        )
        if request.egress_budget is not None
        else None
    )
    egress_exhausted = (
        re_evaluated_budget.egress_exhausted if re_evaluated_budget is not None else None
    )
    return GuestReviewPicturePayloadResult(
        enabled=True,
        deliver_listen=False,
        manifest=sanitized,
        pinned_version=normalized_pin,
        frozen_manifest=frozen_validated,
        live_manifest=live_validated,
        camera_id=camera_id,
        aspect_ratio=aspect_ratio,
        egress_budget=re_evaluated_budget,
        egress_exhausted=egress_exhausted,
    )


def build_guest_review_picture_payload(
    request: GuestReviewPictureRequest,
) -> Mapping[str, Any] | None:
    """Serialize ``GuestReviewPicturePayload`` wire mapping, or ``None`` when omitted."""
    result = build_guest_review_picture_result(request)
    return result.to_wire() if result is not None else None


__all__ = [
    "GUEST_SAFE_PICTURE_TIERS",
    "REVIEW_PICTURE_ASPECT_RATIOS",
    "REVIEW_SEGMENT_DURATION_SEC",
    "EgressBudgetReason",
    "GuestReviewPicturePayloadResult",
    "GuestReviewPictureRequest",
    "PinnedReviewPictureVersion",
    "ReviewEgressBudgetDecision",
    "ReviewPictureAspectRatio",
    "ReviewPictureManifestEntry",
    "ReviewSegmentDescriptor",
    "ReviewSegmentDiff",
    "SanitizedGuestPictureManifest",
    "VersionedReviewPictureManifest",
    "build_guest_review_picture_payload",
    "build_guest_review_picture_result",
    "build_pinned_review_version",
    "diff_review_segment_manifests",
    "evaluate_review_egress_budget",
    "is_safe_guest_picture_uri",
    "plan_review_segments",
    "sanitize_guest_picture_manifest",
]

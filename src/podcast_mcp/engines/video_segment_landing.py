"""Pure video segment landing and multi-rung continuity engine (#6108)."""

from __future__ import annotations

import hashlib
import hmac
import math
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from statistics import median
from typing import Any, Literal

from podcast_mcp.util.coded_error import CodedValueError

DEFAULT_SEGMENT_DURATION_SEC: float = 300.0
CONTINUITY_GAP_EPSILON_SEC: float = 1e-3
SEGMENT_OVERLAP_MAX_SEC: float = 0.25
"""How far a segment may run into the next one: browsers give the last frame a guessed length,
up to a frame at the few pictures a second of a webcam in the dark."""

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SHA256_HEX_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z")
_QUICK_FP_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_FPS_TRANSITION_EPS: float = 1e-6


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _conflict(message: str) -> CodedValueError:
    return CodedValueError(message, code="conflict")


def _is_seq(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{name} must be a boolean")
    return value


def _require_int(value: object, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}")
    return value


def _require_float(
    value: object, name: str, *, minimum: float | None = None, strictly_positive: bool = False
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number")
    try:
        out = float(value)
    except OverflowError as exc:
        raise _invalid(f"{name} must be a finite number") from exc
    if not math.isfinite(out) or (strictly_positive and out <= 0.0):
        raise _invalid(f"{name} must be a finite number{'' if not strictly_positive else ' > 0'}")
    if minimum is not None and out < minimum:
        raise _invalid(f"{name} must be >= {minimum}")
    return 0.0 if out == 0.0 else out


def _optional_clean_str(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _CTRL_RE.search(value) is not None:
        raise _invalid(f"{name} must be a clean string or None")
    return value.strip()


def _require_clean_str(value: object, name: str) -> str:
    cleaned = _optional_clean_str(value, name)
    if not cleaned:
        raise _invalid(f"{name} must be a clean non-empty string")
    return cleaned


def _require_sha256(value: object, name: str = "sha256") -> str:
    if not isinstance(value, str) or _SHA256_HEX_RE.fullmatch(value) is None:
        raise _invalid(f"{name} must be a 64-char hex SHA-256")
    return value.lower()


def _jsonify(obj: Any) -> Any:
    if isinstance(obj, tuple):
        return [_jsonify(v) for v in obj]
    return {k: _jsonify(v) for k, v in obj.items()} if isinstance(obj, dict) else obj


@dataclass(frozen=True)
class _Record:
    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = _jsonify(asdict(self))
        return result


@dataclass(frozen=True)
class SegmentLedgerAnchor(_Record):
    media_pts_sec: float
    lead_sec: float


@dataclass(frozen=True)
class SegmentLandingInput(_Record):
    take_id: str
    participant_id: str
    camera_id: str
    segment_index: int
    rung_id: str
    width: int
    height: int
    fps: float
    start_session_sec: float
    duration_sec: float
    durable_bytes: int
    sha256: str
    quick_fp: str
    lead_source_id: str = "lead_audio"
    ledger_anchors: tuple[SegmentLedgerAnchor, ...] = ()


@dataclass(frozen=True)
class CameraMediaDescriptor(_Record):
    media_id: str
    take_id: str
    participant_id: str
    camera_id: str
    segment_index: int
    rung_id: str
    width: int
    height: int
    fps: float
    start_session_sec: float
    duration_sec: float
    durable_bytes: int
    sha256: str
    quick_fp: str
    remux_required: bool = False


@dataclass(frozen=True)
class CameraSyncRow(_Record):
    media_id: str
    lead_source_id: str
    offset_sec: float
    method: Literal["ledger", "session_clock"]
    confidence: float
    status: Literal["synced", "unsynced"]
    anchors: tuple[SegmentLedgerAnchor, ...]


@dataclass(frozen=True)
class SegmentLandingPlan(_Record):
    media: CameraMediaDescriptor
    sync: CameraSyncRow
    remux_required: bool = False


@dataclass(frozen=True)
class SegmentReconcileResult(_Record):
    newly_landed: tuple[SegmentLandingPlan, ...]
    deduplicated_media_ids: tuple[str, ...]
    landed_by_segment: dict[int, SegmentLandingPlan]
    missing_segment_indices: tuple[int, ...]


@dataclass(frozen=True)
class ContinuitySpan(_Record):
    segment_index: int
    media_id: str
    rung_id: str
    width: int
    height: int
    fps: float
    timeline_start_sec: float
    timeline_end_sec: float
    is_rung_transition: bool
    gap_before_sec: float


@dataclass(frozen=True)
class TakeContinuityPlan(_Record):
    take_id: str
    camera_id: str
    spans: tuple[ContinuitySpan, ...]
    rung_sequence: tuple[str, ...]
    rung_transition_count: int
    missing_segment_indices: tuple[int, ...]
    has_gaps: bool
    total_playable_duration_sec: float
    remux_required: bool = False


def _validate_anchors(value: object, name: str) -> tuple[SegmentLedgerAnchor, ...]:
    if not _is_seq(value):
        raise _invalid(f"{name} must be a sequence of SegmentLedgerAnchor")
    assert isinstance(value, Sequence)
    cleaned: list[SegmentLedgerAnchor] = []
    for idx, anchor in enumerate(value):
        if not isinstance(anchor, SegmentLedgerAnchor):
            raise _invalid(f"{name}[{idx}] must be a SegmentLedgerAnchor")
        pts = _require_float(anchor.media_pts_sec, f"{name}[{idx}].media_pts_sec", minimum=0.0)
        cleaned.append(
            SegmentLedgerAnchor(pts, _require_float(anchor.lead_sec, f"{name}[{idx}].lead_sec"))
        )
    return tuple(cleaned)


def _build_validated_media(
    src: SegmentLandingInput | CameraMediaDescriptor, *, media_id: str | None = None
) -> CameraMediaDescriptor:
    take, cam = (
        _require_clean_str(src.take_id, "take_id"),
        _require_clean_str(src.camera_id, "camera_id"),
    )
    idx, sha = _require_int(src.segment_index, "segment_index"), _require_sha256(src.sha256)
    if not isinstance(src.quick_fp, str) or _QUICK_FP_RE.fullmatch(src.quick_fp) is None:
        raise _invalid("quick_fp must be a clean non-empty identifier")
    mid = (
        derive_segment_media_id(take, cam, idx, sha)
        if media_id is None
        else _require_clean_str(media_id, "media.media_id")
    )
    return CameraMediaDescriptor(
        mid,
        take,
        _require_clean_str(src.participant_id, "participant_id"),
        cam,
        idx,
        _require_clean_str(src.rung_id, "rung_id"),
        _require_int(src.width, "width", minimum=1),
        _require_int(src.height, "height", minimum=1),
        _require_float(src.fps, "fps", strictly_positive=True),
        _require_float(src.start_session_sec, "start_session_sec", minimum=0.0),
        _require_float(src.duration_sec, "duration_sec", strictly_positive=True),
        _require_int(src.durable_bytes, "durable_bytes", minimum=1),
        sha,
        src.quick_fp,
        False,
    )


_SYNC_METHODS: dict[object, Literal["ledger", "session_clock"]] = {
    "ledger": "ledger",
    "session_clock": "session_clock",
}
_SYNC_STATUSES: dict[object, Literal["synced", "unsynced"]] = {
    "synced": "synced",
    "unsynced": "unsynced",
}


def _validate_sync_row(sync: object, expected_media_id: str) -> CameraSyncRow:
    if not isinstance(sync, CameraSyncRow):
        raise _invalid("sync must be a CameraSyncRow")
    mid = _require_clean_str(sync.media_id, "sync.media_id")
    method, status = _SYNC_METHODS.get(sync.method), _SYNC_STATUSES.get(sync.status)
    if mid != expected_media_id or method is None or status is None:
        raise _invalid("sync row media_id, method, or status is invalid")
    return CameraSyncRow(
        mid,
        _require_clean_str(sync.lead_source_id, "sync.lead_source_id"),
        _require_float(sync.offset_sec, "sync.offset_sec"),
        method,
        _require_float(sync.confidence, "sync.confidence", minimum=0.0),
        status,
        _validate_anchors(sync.anchors, "sync.anchors"),
    )


def _validate_existing_plan(plan: object) -> SegmentLandingPlan:
    if not isinstance(plan, SegmentLandingPlan) or not isinstance(
        plan.media, CameraMediaDescriptor
    ):
        raise _invalid("plan must be a SegmentLandingPlan with CameraMediaDescriptor")
    if _require_bool(plan.remux_required, "remux_required") or _require_bool(
        plan.media.remux_required, "media.remux_required"
    ):
        raise _invalid("landed segment plans must have remux_required=False")
    media = _build_validated_media(plan.media, media_id=plan.media.media_id)
    return SegmentLandingPlan(media, _validate_sync_row(plan.sync, media.media_id), False)


def _check_scope(scope: tuple[str, str] | None, plan: SegmentLandingPlan) -> tuple[str, str]:
    cur = (plan.media.take_id, plan.media.camera_id)
    if scope is not None and cur != scope:
        raise _invalid(f"segments must share one (take_id, camera_id); got {cur!r} vs {scope!r}")
    return cur


def derive_segment_media_id(take_id: str, camera_id: str, segment_index: int, sha256: str) -> str:
    """Derive a deterministic, collision-resistant media ID for one landed video segment."""
    t, c = _require_clean_str(take_id, "take_id"), _require_clean_str(camera_id, "camera_id")
    idx, sha = _require_int(segment_index, "segment_index"), _require_sha256(sha256)
    raw = f"{t}\x1f{c}\x1f{idx}\x1f{sha}".encode()
    return f"camseg-{hashlib.sha256(raw).hexdigest()[:16]}"


def plan_segment_landing(item: SegmentLandingInput) -> SegmentLandingPlan:
    """Build a per-segment ``CameraMedia`` + ``CameraSync`` landing plan with no remux."""
    if not isinstance(item, SegmentLandingInput):
        raise _invalid("item must be a SegmentLandingInput")
    media = _build_validated_media(item)
    lead_id = _require_clean_str(item.lead_source_id, "lead_source_id")
    anchors = _validate_anchors(item.ledger_anchors, "ledger_anchors")
    if anchors:
        ordered = tuple(sorted(anchors, key=lambda a: (a.media_pts_sec, a.lead_sec)))
        offsets = [a.lead_sec - a.media_pts_sec for a in ordered]
        med = (
            float(median(offsets)) if all(math.isfinite(offset) for offset in offsets) else math.inf
        )
        if not math.isfinite(med):
            raise _invalid("ledger_anchors offset must be finite")
        sync = CameraSyncRow(
            media.media_id, lead_id, 0.0 if med == 0.0 else med, "ledger", 10.0, "synced", ordered
        )
    else:
        s0 = media.start_session_sec
        sync = CameraSyncRow(
            media.media_id,
            lead_id,
            s0,
            "session_clock",
            3.0,
            "synced",
            (SegmentLedgerAnchor(0.0, s0),),
        )
    return SegmentLandingPlan(media, sync, False)


def _index_existing_plans(
    plans: Sequence[SegmentLandingPlan], *, allow_identical_dup: bool
) -> tuple[tuple[str, str] | None, dict[int, SegmentLandingPlan]]:
    scope: tuple[str, str] | None = None
    by_index: dict[int, SegmentLandingPlan] = {}
    for raw_plan in plans:
        plan = _validate_existing_plan(raw_plan)
        scope = _check_scope(scope, plan)
        idx = plan.media.segment_index
        if idx in by_index:
            prev = by_index[idx]
            same = (
                allow_identical_dup
                and hmac.compare_digest(prev.media.sha256, plan.media.sha256)
                and prev.media.media_id == plan.media.media_id
            )
            if not same:
                raise _conflict(f"conflicting duplicate segment_index {idx}")
            continue
        by_index[idx] = plan
    return scope, by_index


def _expected_count(value: int | None) -> int:
    return 0 if value is None else _require_int(value, "expected_segment_count", minimum=1)


def reconcile_landed_segments(
    existing: Sequence[SegmentLandingPlan],
    incoming: Sequence[SegmentLandingInput],
    *,
    expected_segment_count: int | None = None,
) -> SegmentReconcileResult:
    """Idempotently reconcile existing and newly arriving video segments for one camera take."""
    if not _is_seq(existing) or not _is_seq(incoming):
        raise _invalid("existing and incoming must be sequences")
    expected = _expected_count(expected_segment_count)
    scope, landed = _index_existing_plans(existing, allow_identical_dup=True)
    newly: dict[int, SegmentLandingPlan] = {}
    dedup_ids: list[str] = []
    for item in incoming:
        candidate = plan_segment_landing(item)
        scope = _check_scope(scope, candidate)
        idx = candidate.media.segment_index
        if idx in landed:
            if hmac.compare_digest(landed[idx].media.sha256, candidate.media.sha256):
                dedup_ids.append(landed[idx].media.media_id)
                continue
            raise _conflict(f"conflicting sha256 for segment_index {idx}")
        landed[idx] = newly[idx] = candidate
    ordered = dict(sorted(landed.items()))
    target = max(expected, (max(ordered) + 1) if ordered else 0)
    missing = tuple(i for i in range(target) if i not in ordered)
    return SegmentReconcileResult(
        tuple(newly[i] for i in sorted(newly)), tuple(dedup_ids), ordered, missing
    )


def build_take_continuity_plan(
    landed: Sequence[SegmentLandingPlan],
    *,
    expected_segment_count: int | None = None,
    gap_epsilon_sec: float = CONTINUITY_GAP_EPSILON_SEC,
) -> TakeContinuityPlan:
    """Resolve ordered multi-rung timeline continuity across landed camera segments.

    A segment that runs a little into the next one ends where that one starts.
    """
    if not _is_seq(landed) or len(landed) == 0:
        raise _invalid("landed must be a non-empty sequence of SegmentLandingPlan")
    expected = _expected_count(expected_segment_count)
    eps = _require_float(gap_epsilon_sec, "gap_epsilon_sec", minimum=0.0)
    scope, by_index = _index_existing_plans(landed, allow_identical_dup=False)
    assert scope is not None
    ordered_plans = [by_index[idx] for idx in sorted(by_index)]
    target = max(expected, ordered_plans[-1].media.segment_index + 1)
    missing = tuple(i for i in range(target) if i not in by_index)
    spans: list[ContinuitySpan] = []
    for plan in ordered_plans:
        m = plan.media
        start, end = m.start_session_sec, m.start_session_sec + m.duration_sec
        if not math.isfinite(end):
            raise _invalid(f"segment {m.segment_index} timeline end is not finite")
        if not spans:
            gap_before, is_transition = 0.0, False
        else:
            prev = spans[-1]
            raw_gap = start - prev.timeline_end_sec
            if -raw_gap > max(eps, SEGMENT_OVERLAP_MAX_SEC) or start <= prev.timeline_start_sec:
                raise _conflict(f"segment {m.segment_index} overlaps segment {prev.segment_index}")
            if raw_gap < 0:
                spans[-1] = replace(prev, timeline_end_sec=start)
            gap_before = 0.0 if raw_gap <= eps else raw_gap
            is_transition = (m.rung_id, m.width, m.height) != (
                prev.rung_id,
                prev.width,
                prev.height,
            ) or abs(m.fps - prev.fps) > _FPS_TRANSITION_EPS
        spans.append(
            ContinuitySpan(
                m.segment_index,
                m.media_id,
                m.rung_id,
                m.width,
                m.height,
                m.fps,
                start,
                end,
                is_transition,
                gap_before,
            )
        )
    sp = tuple(spans)
    has_gaps = bool(missing) or any(s.gap_before_sec > eps for s in sp)
    playable = sum(s.timeline_end_sec - s.timeline_start_sec for s in sp)
    return TakeContinuityPlan(
        scope[0],
        scope[1],
        sp,
        tuple(s.rung_id for s in sp),
        sum(1 for s in sp if s.is_rung_transition),
        missing,
        has_gaps,
        playable,
        False,
    )

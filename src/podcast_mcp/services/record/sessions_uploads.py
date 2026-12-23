"""Where one participant's audio uploads stand in a record session's list."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from podcast_mcp.services.record.recovery_results import RecoveryStatus


@dataclass
class UploadRowSet:
    land_failed: set[tuple[int, int]] = field(default_factory=set)
    sending: set[tuple[int, int]] = field(default_factory=set)
    landed: set[tuple[int, int]] = field(default_factory=set)
    have_max_by_take: dict[int, int] = field(default_factory=dict)
    conflict_reason: str | None = None


def classify_upload_rows(rows: Sequence[Mapping[str, Any]]) -> UploadRowSet:
    """Sort one participant's upload rows into failed, sending and landed segments."""
    out = UploadRowSet()
    for seg in rows:
        take_idx = int(seg["take_index"])
        seg_idx = int(seg["segment_index"])
        out.have_max_by_take[take_idx] = max(out.have_max_by_take.get(take_idx, -1), seg_idx)
        if seg.get("land_failed"):
            out.land_failed.add((take_idx, seg_idx))
            if out.conflict_reason is None and seg.get("land_conflict_reason"):
                out.conflict_reason = str(seg["land_conflict_reason"])
        elif seg.get("landed"):
            out.landed.add((take_idx, seg_idx))
        elif seg.get("file_ack") or seg.get("acked_parts"):
            out.sending.add((take_idx, seg_idx))
    return out


def recovery_status(
    land_failed_takes: list[int],
    sending_takes: list[int],
    missing_takes: list[int],
    not_recorded_takes: list[int],
) -> RecoveryStatus:
    """Pick the worst state across a participant's takes."""
    if land_failed_takes:
        return "needs_attention"
    if sending_takes:
        return "sending"
    if missing_takes:
        return "incomplete"
    if not_recorded_takes:
        return "not_recorded"
    return "received"

"""Append-only writers for ``editorial.edit_log`` records."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from podcast_mcp.models import (
    AppliedEditInverse,
    AppliedEditRecord,
    EditDecision,
    EpisodeProject,
)
from podcast_mcp.project.history.author import current_history_author


def _new_log_id() -> str:
    return f"alog_{uuid.uuid4().hex[:8]}"


def archive_decision(
    project: EpisodeProject,
    decision: EditDecision,
    *,
    operation: str,
    timeline_start: float | None = None,
    timeline_end: float | None = None,
    params: dict[str, Any] | None = None,
    track_ids: list[str] | None = None,
    inverse: AppliedEditInverse | None = None,
) -> AppliedEditRecord:
    """Append an ``AppliedEditRecord`` for a single approved ``EditDecision``."""
    ids = (
        list(track_ids)
        if track_ids is not None
        else ([decision.track_id] if decision.track_id else [])
    )
    record = AppliedEditRecord(
        id=_new_log_id(),
        applied_at=datetime.now(UTC).isoformat(),
        operation=operation,
        decision_ids=[decision.id],
        track_ids=ids,
        source_start=(params or {}).get("source_start", decision.start)
        if decision.exact_range is None
        else None,
        source_end=(params or {}).get("source_end", decision.end)
        if decision.exact_range is None
        else None,
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        reason=decision.reason,
        applied_by=current_history_author(),
        crossfade_ms=(params or {}).get("crossfade_ms", decision.crossfade_ms),
        boundary_mode=decision.boundary_mode,
        cut_confidence=decision.cut_confidence,
        params=params or {},
        inverse=inverse,
        triage_rationale=decision.triage_rationale,
        triage_source=decision.triage_source,
    )
    project.editorial.edit_log.append(record)
    return record


def archive_timeline_op(
    project: EpisodeProject,
    *,
    operation: str,
    track_ids: list[str],
    timeline_start: float | None = None,
    timeline_end: float | None = None,
    source_start: float | None = None,
    source_end: float | None = None,
    reason: str | None = None,
    params: dict[str, Any] | None = None,
    inverse: AppliedEditInverse | None = None,
) -> AppliedEditRecord:
    """Append an ``AppliedEditRecord`` for a timeline-level operation."""
    record = AppliedEditRecord(
        id=_new_log_id(),
        applied_at=datetime.now(UTC).isoformat(),
        operation=operation,
        track_ids=track_ids,
        source_start=source_start,
        source_end=source_end,
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        reason=reason,
        applied_by=current_history_author(),
        params=params or {},
        inverse=inverse,
    )
    project.editorial.edit_log.append(record)
    return record

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Annotated, Any, Literal

from pydantic import Field

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.cut_speech import (
    CutSpeechConfirmation,
    LaneSourceExtent,
    RecordingSourceExtent,
    SourceExtent,
)
from podcast_mcp.edits.edit_impact import ImpactKind, logged_impacts
from podcast_mcp.edits.pending_ops import HeldEdit as HeldEdit
from podcast_mcp.edits.pending_ops import is_pending_op
from podcast_mcp.engines.clips_ops import clips_abut, clips_for_track
from podcast_mcp.engines.main_play import source_span_timeline_bounds
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    EditDecision,
    EditDecisionType,
    EpisodeProject,
)
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.review import reject_by_id


def edit_timeline_range(
    project: EpisodeProject, edit: EditDecision, timeline: SessionTimeline | None = None
) -> tuple[float, float] | None:
    """The timeline range a clip plays ``edit``'s source span at; ``None`` when none does."""
    if edit.track_id is None:
        return None
    start, end = source_span_timeline_bounds(
        timeline or SessionTimeline(project), edit.track_id, edit.start, edit.end
    )
    return (start, end) if start is not None and end is not None else None


def _plays_source_span(edit: EditDecision) -> bool:
    """Whether ``edit`` names source seconds that a clip has to play for it to apply."""
    return (
        not edit.applied
        and edit.track_id is not None
        and edit.timebase == "source"
        and edit.exact_range is None
        and edit.type in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
    )


def unplayed_pending_ids(project: EpisodeProject, ids: set[str] | None = None) -> list[str]:
    """Ids of pending remove/mute proposals whose source span no clip plays any more.

    ``ids`` limits the check to those proposals; ``None`` checks every pending one.
    """
    candidates = [
        e for e in project.edit_decisions if _plays_source_span(e) and (ids is None or e.id in ids)
    ]
    if not candidates:
        return []
    timeline = SessionTimeline(project, frozen=True)
    return [e.id for e in candidates if edit_timeline_range(project, e, timeline) is None]


def _nothing_left(edit: EditDecision) -> bool:
    """Whether the time that a pending cut or mute names on the timeline was cut out whole."""
    return (
        not edit.applied
        and edit.timebase == "timeline"
        and edit.type in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        and edit.end <= edit.start
    )


def retire_unplayed_pending(project: EpisodeProject) -> int:
    """Drop pending proposals whose audio was cut away, so none is offered for approval (#1487).

    Every edit that changes the sound ends with this, by hand (``project/history/session.py``) or
    in a pipeline step that cuts (``pipeline/step_publish.py``).
    """
    stale = set(unplayed_pending_ids(project))
    stale |= {edit.id for edit in project.edit_decisions if _nothing_left(edit)}
    if not stale:
        return 0
    project.edit_decisions = [e for e in project.edit_decisions if e.id not in stale]
    return len(stale)


def list_edit_decisions(
    project: EpisodeProject,
    *,
    applied: bool | None = None,
    review_required: bool | None = None,
    reason_prefix: str | None = None,
) -> list[EditDecision]:
    out: list[EditDecision] = []
    for e in project.edit_decisions:
        if applied is not None and e.applied != applied:
            continue
        if review_required is not None and e.review_required != review_required:
            continue
        if reason_prefix and not (e.reason or "").startswith(reason_prefix):
            continue
        out.append(e)
    return out


def _near(a: SourceExtent, b: SourceExtent, gap: float = 0.5) -> bool:
    """Whether two source spans overlap or sit within ``gap`` seconds of each other."""
    return a.start - gap <= b.end and b.start - gap <= a.end


def _near_on_timeline(
    a: tuple[float, float] | None, b: tuple[float, float] | None, gap: float = 0.5
) -> bool:
    """Whether two timeline spans overlap or sit within ``gap`` seconds; unmapped counts as near."""
    if a is None or b is None:
        return True
    return a[0] - gap <= b[1] and b[0] - gap <= a[1]


def _source_extents(removes: list[EditDecision]) -> dict[str, SourceExtent]:
    return {
        e.id: (
            RecordingSourceExtent(e.track_id, e.start, e.end, e.source_id)
            if e.source_timeline_span is not None
            else LaneSourceExtent(e.track_id, e.start, e.end)
        )
        for e in removes
        if e.track_id is not None
    }


def pre_pad_fade_out_ms(defaults: EffectiveConfig) -> int:
    return int(defaults.get("tighten", {}).get("filler_pre_pad_fade_out_ms", 5))


def reject_edits(project: EpisodeProject, ids: list[str]) -> int:
    kept, removed = reject_by_id(
        project.edit_decisions,
        ids,
        get_id=lambda e: e.id,
    )
    project.edit_decisions = kept
    return removed


@dataclass(frozen=True)
class AskedEdits:
    """Pending cuts Approve all left for a confirmation, and the ask to show."""

    edit_ids: tuple[str, ...]
    confirmation: CutSpeechConfirmation


UNSURE_WORD_REASON = "unsure_word"
"""``HeldEdit.reason`` of a cut the ``skip_unsure`` bulk guard left pending (`edits/unsure_words.py`)."""


@dataclass(frozen=True)
class PendingEditBaseline:
    """The saved identity and bounds a pending-edit update was based on."""

    track_id: Annotated[str, Field(min_length=1)]
    type: EditDecisionType
    timebase: Literal["source", "timeline"]
    start: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    end: Annotated[float, Field(ge=0, allow_inf_nan=False)]


class PendingEditChangedError(CodedError, ValueError):
    """The saved pending decision no longer matches the editor's baseline."""

    code = "pending_edit_changed"


def require_pending_edit_baseline(
    project: EpisodeProject, edit_id: str, expected: PendingEditBaseline
) -> None:
    edit = next((item for item in project.edit_decisions if item.id == edit_id), None)
    if (
        edit is None
        or edit.applied
        or (edit.track_id, edit.type, edit.timebase, edit.start, edit.end)
        != (expected.track_id, expected.type, expected.timebase, expected.start, expected.end)
    ):
        raise PendingEditChangedError(
            "This pending edit changed since you reviewed it. Reload its current bounds "
            "before applying timing."
        )


def _impact_segment(
    segment_id: str,
    track_id: str,
    start: float,
    end: float,
    duration_sec: float,
    reason: str | None,
    *,
    applied: bool,
    review_required: bool,
) -> dict[str, Any]:
    return {
        "id": segment_id,
        "track_id": track_id,
        "start": start,
        "end": end,
        "duration_sec": duration_sec,
        "reason": reason,
        "applied": applied,
        "review_required": review_required,
    }


def edit_impact_report(project: EpisodeProject) -> dict[str, Any]:
    """Net timeline seconds shortened and edits applied, from ``edit_decisions`` plus the edit log.

    Approval archives decisions into ``editorial.edit_log`` and drops them from
    ``edit_decisions``, so both sources count without overlap. Mutes count as
    applied edits but remove no time.
    """
    by_track: dict[str, float] = {}
    pending = 0
    applied = 0
    segments: list[dict[str, Any]] = []
    clip_count = len(project.clips)
    timeline_end = 0.0
    gap_count = 0
    for clip in project.clips:
        timeline_end = max(timeline_end, clip.timeline_end)
    for tid in {t.id for t in project.tracks}:
        track_clips = clips_for_track(project, tid)
        gap_count += sum(not clips_abut(left, right) for left, right in pairwise(track_clips))
    total_removed = 0.0
    for e in project.edit_decisions:
        if is_pending_op(e):
            if not e.applied and e.review_required:
                pending += 1
            continue
        if e.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE) or e.track_id is None:
            continue
        if e.applied:
            applied += 1
            if e.type == EditDecisionType.REMOVE:
                dur = max(0.0, e.end - e.start)
                by_track[e.track_id] = by_track.get(e.track_id, 0.0) + dur
                total_removed += dur
        elif e.review_required:
            pending += 1
        else:
            continue
        segments.append(
            _impact_segment(
                e.id,
                e.track_id,
                e.start,
                e.end,
                max(0.0, e.end - e.start),
                e.reason,
                applied=e.applied,
                review_required=e.review_required,
            )
        )
    for record, impact in logged_impacts(project.editorial.edit_log):
        applied += 1
        if impact.kind is ImpactKind.CUT:
            total_removed += impact.net_sec
            for tid in impact.spans_by_track:
                by_track[tid] = by_track.get(tid, 0.0) + impact.net_track_sec(tid)
        spans = [s for spans in impact.spans_by_track.values() for s in spans]
        if spans:
            segments.append(
                _impact_segment(
                    record.id,
                    ", ".join(impact.spans_by_track),
                    min(start for start, _ in spans),
                    max(end for _, end in spans),
                    impact.net_sec if impact.kind is ImpactKind.CUT else impact.span_sec,
                    record.reason,
                    applied=True,
                    review_required=False,
                )
            )
    return {
        "total_removed_sec": total_removed,
        "by_track_sec": by_track,
        "applied_count": applied,
        "pending_review_count": pending,
        "segments": segments,
        "clip_count": clip_count,
        "timeline_duration_sec": timeline_end,
        "gap_count": gap_count,
    }


def format_edit_impact_markdown(report: Mapping[str, Any]) -> str:
    lines = [
        "# Edit impact",
        f"- Total removed (applied): **{report['total_removed_sec']:.1f}s**",
        f"- Applied edits: {report['applied_count']}",
        f"- Pending review: {report['pending_review_count']}",
        "",
    ]
    for tid, sec in report.get("by_track_sec", {}).items():
        lines.append(f"- {tid}: {sec:.1f}s")
    if report.get("segments"):
        lines.append("\n## Segments\n")
        for s in report["segments"][:50]:
            flag = "pending" if s.get("review_required") else "applied"
            lines.append(
                f"- [{flag}] {s['track_id']} {s['start']:.1f}-{s['end']:.1f}s "
                f"({s['duration_sec']:.1f}s) {s.get('reason', '')}"
            )
    return "\n".join(lines)

"""Batch audition_context windows with shared metadata, prosody hint dedup, and top-level verdict."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audition_context import (
    DEFAULT_SKEW_WARN_SEC,
    AuditionOptions,
    build_audition_context,
)
from podcast_mcp.edits.range_target import range_is_current
from podcast_mcp.edits.reinsert import locate_seam
from podcast_mcp.edits.seam_copies import SeamConflict
from podcast_mcp.edits.timeline_span import (
    source_remove_timeline_spans,
    validated_source_edit_span,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import (
    AppliedEditRecord,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    ReinsertClips,
    RejoinSplit,
    UnmuteSource,
)
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.timebase import SourceSec

if TYPE_CHECKING:
    from podcast_mcp.engines.prosody import ProsodyParams

BATCH_SCHEMA_ID = "audition_context_batch.v1"
MAX_BATCH_WINDOWS = 20
DEFAULT_EDIT_PAD_SEC = 0.5
MAX_EDIT_PAD_SEC = 10.0

AuditionVerdict = Literal["clean", "needs_attention", "stale_blind"]

_STALENESS_CODES = frozenset({"stale_render", "stale_reconciliation"})
_ATTENTION_HYPOTHESIS_CODES = frozenset(
    {
        "speech_crosses_cut",
        "echo_risk",
        "clip_skew",
        "clipping_in_window",
        "hum_in_window",
        "muted_track_speaking",
        "dsp_unavailable",
        "acoustic_gap_filler",
        "suppressed_only_track",
    }
)
_STALE_ACTIVITY_REASONS = frozenset({"stale_stem", "missing_stem"})


def compute_audition_verdict(
    report: Mapping[str, Any],
) -> tuple[AuditionVerdict, list[dict[str, Any]]]:
    """Summarize one audition_context report into a crisp verdict + compact actionable issues."""
    issues: list[dict[str, Any]] = []
    has_stale_hyp = False
    for hyp in report.get("hypotheses") or ():
        code = str(hyp.get("code") or "")
        if code in _STALENESS_CODES:
            has_stale_hyp = True
            continue
        severity = str(hyp.get("severity") or "info")
        if severity in ("warn", "error") or code in _ATTENTION_HYPOTHESIS_CODES:
            nxt = hyp.get("next") or {}
            issues.append(
                {
                    "code": code,
                    "severity": severity,
                    "tracks": list(hyp.get("tracks") or ()),
                    "summary": str(hyp.get("meaning") or code),
                    "tools": list(nxt.get("tools") or ()),
                }
            )
    for join in report.get("join_continuity") or ():
        jverdict = str(join.get("verdict") or "")
        if jverdict in ("review", "fail"):
            tid = str(join.get("track_id") or "")
            jsec = join.get("join_sec")
            risk = join.get("risk")
            issues.append(
                {
                    "code": f"join_continuity_{jverdict}",
                    "severity": "error" if jverdict == "fail" else "warn",
                    "tracks": [tid] if tid else [],
                    "summary": f"{tid} join at {jsec}s: {jverdict} (risk {risk})",
                    "tools": ["trim_clip_edge_tool"],
                }
            )
    for pending in (report.get("edits") or {}).get("pending") or ():
        check = pending.get("audio_check")
        if isinstance(check, Mapping) and check.get("status") == "held":
            tid = str(pending.get("track_id") or "")
            reason = str(check.get("reason") or "held by audio check")
            issues.append(
                {
                    "code": "pending_edit_held",
                    "severity": "warn",
                    "tracks": [tid] if tid else [],
                    "summary": f"pending edit {pending.get('id')}: {reason}",
                    "tools": ["play_pending_preview_tool"],
                }
            )
    if issues:
        return "needs_attention", issues

    render_status = report.get("render_status") or {}
    limits = set(report.get("limits") or ())
    has_stale_activity = any(
        isinstance(t.get("speech_activity"), Mapping)
        and t["speech_activity"].get("status") == "unavailable"
        and t["speech_activity"].get("reason") in _STALE_ACTIVITY_REASONS
        for t in (report.get("tracks") or ())
    )
    if (
        has_stale_hyp
        or "needs_rerender" in limits
        or "echo_check_needs_fresh_stems" in limits
        or bool(render_status.get("needs_rerender"))
        or bool(render_status.get("reconciliation_stale"))
        or has_stale_activity
    ):
        return "stale_blind", []
    return "clean", []


def _validate_pad(pad_sec: float) -> float:
    if isinstance(pad_sec, bool) or not isinstance(pad_sec, (int, float)):
        raise CodedValueError("pad_sec must be a finite number.", code="invalid_pad")
    val = float(pad_sec)
    if not math.isfinite(val) or val < 0.0 or val > MAX_EDIT_PAD_SEC:
        raise CodedValueError(
            f"pad_sec must be between 0 and {MAX_EDIT_PAD_SEC:g} seconds.",
            code="invalid_pad",
        )
    return val


def _validate_span(start_val: Any, end_val: Any) -> tuple[float, float]:
    if (
        isinstance(start_val, bool)
        or isinstance(end_val, bool)
        or not isinstance(start_val, (int, float))
        or not isinstance(end_val, (int, float))
    ):
        raise CodedValueError("Window bounds must be finite numbers.", code="invalid_range")
    start, end = float(start_val), float(end_val)
    if not (math.isfinite(start) and math.isfinite(end) and end > start):
        raise CodedValueError("timeline_end must be after timeline_start", code="invalid_range")
    return start, end


def _map_source_to_current_timeline(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_id: str,
    source_id: str | None,
    start: float,
    end: float,
) -> list[tuple[float, float]]:
    placements = project.equivalent_source_ids(track_id, source_id)
    if timeline.lane_clips(track_id):
        mapped = timeline.map_placements_source_span(
            track_id, placements, SourceSec(start), SourceSec(end)
        )
    elif None in placements:
        mapped = timeline.map_source_span(track_id, SourceSec(start), SourceSec(end))
    else:
        mapped = []
    return [(float(a), float(b)) for a, b in mapped]


def _resolve_pending_edit_span(
    project: EpisodeProject,
    timeline: SessionTimeline,
    decision: EditDecision,
) -> tuple[float, float]:
    if decision.exact_range is not None:
        if not range_is_current(project, decision.exact_range):
            raise CodedValueError(
                f"Edit {decision.id!r} selection is stale on the current timeline.",
                code="edit_outside_timeline",
            )
        ivs = decision.exact_range.intervals
        return min(float(iv.start) for iv in ivs), max(float(iv.end) for iv in ivs)
    if decision.type == EditDecisionType.SPLIT or decision.timebase == "timeline":
        return float(decision.start), float(decision.end)
    if decision.track_id is None:
        raise CodedValueError(
            f"Edit {decision.id!r} has no track placement on the timeline.",
            code="edit_outside_timeline",
        )
    if decision.source_timeline_span is not None:
        placement = validated_source_edit_span(project, decision)
        if placement is None:
            raise CodedValueError(
                f"Edit {decision.id!r} is no longer on the current timeline.",
                code="edit_outside_timeline",
            )
        return float(placement[0]), float(placement[1])
    if decision.type == EditDecisionType.REMOVE:
        spans = source_remove_timeline_spans(project, decision)
        if not spans:
            raise CodedValueError(
                f"Edit {decision.id!r} is no longer on the timeline.",
                code="edit_outside_timeline",
            )
        return float(spans[0]["start"]), float(spans[-1]["end"])
    mapped = _map_source_to_current_timeline(
        project,
        timeline,
        decision.track_id,
        decision.source_id,
        float(decision.start),
        float(decision.end),
    )
    if not mapped:
        raise CodedValueError(
            f"Edit {decision.id!r} is no longer on the timeline.",
            code="edit_outside_timeline",
        )
    return min(a for a, _ in mapped), max(b for _, b in mapped)


def _resolve_single_applied_record(
    project: EpisodeProject,
    timeline: SessionTimeline,
    record: AppliedEditRecord,
) -> tuple[float, float]:
    inv = record.inverse
    if isinstance(inv, ReinsertClips):
        seam = locate_seam(project, record, inv)
        if isinstance(seam, SeamConflict):
            raise CodedValueError(seam.message, code="edit_outside_timeline")
        a = b = float(seam.time)
        if inv.pad is not None:
            pad_start = float(seam.time) + float(inv.pad.offset_from_seam)
            pad_end = pad_start + float(inv.pad.sec)
            a, b = min(a, pad_start), max(b, pad_end)
        return a, b
    if isinstance(inv, UnmuteSource):
        mapped: list[tuple[float, float]] = []
        for span in inv.spans:
            mapped.extend(
                _map_source_to_current_timeline(
                    project,
                    timeline,
                    span.track_id,
                    span.source_id,
                    float(span.start),
                    float(span.end),
                )
            )
        if not mapped:
            raise CodedValueError(
                f"Applied mute {record.id!r} is no longer on the current timeline.",
                code="edit_outside_timeline",
            )
        return min(a for a, _ in mapped), max(b for _, b in mapped)
    if isinstance(inv, RejoinSplit):
        by_id = {c.id: c for c in project.clips}
        pts: list[float] = []
        for pair in inv.pairs:
            if (left := by_id.get(pair.left_clip_id)) is not None:
                pts.append(float(left.timeline_end))
            if (right := by_id.get(pair.right_clip_id)) is not None:
                pts.append(float(right.timeline_start))
        if not pts:
            raise CodedValueError(
                f"Applied split {record.id!r} is no longer on the current timeline.",
                code="edit_outside_timeline",
            )
        return min(pts), max(pts)
    if record.timeline_start is None or record.timeline_end is None:
        raise CodedValueError(
            f"Applied edit {record.id!r} has no timeline span.",
            code="edit_outside_timeline",
        )
    return float(record.timeline_start), float(record.timeline_end)


def _pad_and_round_window(
    a: float, b: float, pad_sec: float, total_duration: float
) -> tuple[float, float]:
    start = round(max(0.0, a - pad_sec), 4)
    end = round(b + pad_sec, 4)
    if total_duration > 0.0:
        end = round(min(total_duration, end), 4)
    if end <= start:
        fallback = max(0.1, round(pad_sec, 4))
        end = round(start + fallback, 4)
        if total_duration > 0.0 and end > total_duration:
            end = round(total_duration, 4)
            start = round(max(0.0, end - fallback), 4)
    if end <= start:
        end = round(start + 0.1, 4)
    return start, end


def _resolve_edit_span(
    project: EpisodeProject,
    timeline: SessionTimeline,
    edit_id: str,
    pad_sec: float,
    total_duration: float,
) -> tuple[float, float]:
    decision = next((e for e in project.edit_decisions if e.id == edit_id), None)
    if decision is not None:
        a, b = _resolve_pending_edit_span(project, timeline, decision)
        return _pad_and_round_window(a, b, pad_sec, total_duration)

    records = [
        r for r in project.editorial.edit_log if r.id == edit_id or edit_id in r.decision_ids
    ]
    if not records:
        raise CodedValueError(f"Unknown edit_id {edit_id!r}.", code="edit_not_found")
    spans = [_resolve_single_applied_record(project, timeline, rec) for rec in records]
    return _pad_and_round_window(
        min(a for a, _ in spans),
        max(b for _, b in spans),
        pad_sec,
        total_duration,
    )


def _resolve_batch_specs(
    project: EpisodeProject,
    windows: Sequence[Mapping[str, Any] | tuple[float, float]] | None,
    edit_ids: Sequence[str] | None,
    pad_sec: float,
) -> list[tuple[float, float, str | None]]:
    if windows is not None and isinstance(windows, (str, bytes, Mapping)):
        raise CodedValueError(
            "windows must be a sequence of window entries, not a bare string or mapping.",
            code="invalid_batch_window",
        )
    if edit_ids is not None and isinstance(edit_ids, (str, bytes, Mapping)):
        raise CodedValueError(
            "edit_ids must be a sequence of edit ID strings, not a bare string or mapping.",
            code="invalid_batch_window",
        )
    default_pad = _validate_pad(pad_sec)
    timeline = SessionTimeline(project)
    total_duration = timeline_duration_sec(project)
    specs: list[tuple[float, float, str | None]] = []

    for item in windows or ():
        if isinstance(item, (tuple, list)) and len(item) == 2:
            start, end = _validate_span(item[0], item[1])
            specs.append((start, end, None))
            continue
        if not isinstance(item, Mapping):
            raise CodedValueError(
                "Each batch window must be a (start, end) pair or mapping.",
                code="invalid_batch_window",
            )
        if "edit_id" in item and item["edit_id"] is not None:
            eid = str(item["edit_id"])
            item_pad = _validate_pad(item["pad_sec"]) if "pad_sec" in item else default_pad
            start, end = _resolve_edit_span(project, timeline, eid, item_pad, total_duration)
            specs.append((start, end, eid))
            continue
        start_val = item.get("start_sec", item.get("start"))
        end_val = item.get("end_sec", item.get("end"))
        start, end = _validate_span(start_val, end_val)
        specs.append((start, end, None))

    for eid in edit_ids or ():
        start, end = _resolve_edit_span(project, timeline, str(eid), default_pad, total_duration)
        specs.append((start, end, str(eid)))

    if not specs:
        raise CodedValueError(
            "Provide at least one window or edit_id for batch audition_context.",
            code="batch_windows_empty",
        )
    if len(specs) > MAX_BATCH_WINDOWS:
        raise CodedValueError(
            f"Batch audition_context accepts at most {MAX_BATCH_WINDOWS} windows per call.",
            code="batch_too_large",
        )
    return specs


def _dedup_prosody(
    prosody: Mapping[str, Any],
    hint_to_id: dict[str, str],
    prosody_hints: dict[str, str],
) -> dict[str, Any]:
    out = dict(prosody)
    hint = out.get("hint")
    if isinstance(hint, str) and hint:
        ref = hint_to_id.get(hint)
        if ref is None:
            ref = f"h{len(hint_to_id) + 1}"
            hint_to_id[hint] = ref
            prosody_hints[ref] = hint
        out.pop("hint", None)
        out["hint_ref"] = ref
    return out


def _compact_window_report(
    index: int,
    edit_id: str | None,
    report: Mapping[str, Any],
    *,
    hint_to_id: dict[str, str],
    prosody_hints: dict[str, str],
) -> tuple[dict[str, Any], AuditionVerdict, list[dict[str, Any]]]:
    verdict, issues = compute_audition_verdict(report)
    win = report["window"]
    tracks_compact: list[dict[str, Any]] = []
    for tr in report.get("tracks") or ():
        row = {k: v for k, v in tr.items() if k != "effects"}
        if isinstance(row.get("prosody"), Mapping):
            row["prosody"] = _dedup_prosody(row["prosody"], hint_to_id, prosody_hints)
        tracks_compact.append(row)

    hyps_compact: list[dict[str, Any]] = []
    for hyp in report.get("hypotheses") or ():
        if hyp.get("window") == win:
            hyps_compact.append({k: v for k, v in hyp.items() if k != "window"})
        else:
            hyps_compact.append(dict(hyp))

    entry: dict[str, Any] = {
        "index": index,
        "window": win,
        "verdict": verdict,
        "actionable_issues": issues,
        "tracks": tracks_compact,
        "word_timeline": report["word_timeline"],
        "auxiliary_tracks": report["auxiliary_tracks"],
        "clip_skew": report["clip_skew"],
        "comments": report["comments"],
        "edits": report["edits"],
        "hypotheses": hyps_compact,
        "suggested_listen": report["suggested_listen"],
        "summary": report["summary"],
        "prosody_notes": report["prosody_notes"],
    }
    if edit_id is not None:
        entry["edit_id"] = edit_id
    for optional_key in ("speaker_roles", "visuals", "combined_waveform", "join_continuity"):
        if optional_key in report:
            entry[optional_key] = report[optional_key]
    return entry, verdict, issues


def build_audition_batch(
    project: EpisodeProject,
    *,
    windows: Sequence[Mapping[str, Any] | tuple[float, float]] | None = None,
    edit_ids: Sequence[str] | None = None,
    pad_sec: float = DEFAULT_EDIT_PAD_SEC,
    skew_warn_sec: float = DEFAULT_SKEW_WARN_SEC,
    detail: str = "summary",
    include_dsp: bool = True,
    prosody_params: ProsodyParams | None = None,
    post_process: Callable[[Sequence[dict[str, Any]]], None] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Run audition_context across multiple windows with shared metadata and top-level verdict."""
    specs = _resolve_batch_specs(project, windows, edit_ids, pad_sec)
    raw_reports: list[dict[str, Any]] = []
    with batch_scope():
        for start, end, _edit_id in specs:
            raw_reports.append(
                build_audition_context(
                    project,
                    start,
                    end,
                    detail=detail,
                    options=AuditionOptions(
                        skew_warn_sec=skew_warn_sec,
                        include_dsp=include_dsp,
                        prosody_params=prosody_params,
                    ),
                    defaults=defaults,
                )
            )
    if post_process is not None:
        post_process(raw_reports)

    first = raw_reports[0]
    effects_by_track = {
        str(tr["track_id"]): list(tr.get("effects") or ()) for tr in first.get("tracks") or ()
    }
    shared_limits: list[str] = []
    for rep in raw_reports:
        for lim in rep.get("limits") or ():
            if lim not in shared_limits:
                shared_limits.append(lim)

    hint_to_id: dict[str, str] = {}
    prosody_hints: dict[str, str] = {}
    compact_windows: list[dict[str, Any]] = []
    all_issues: list[dict[str, Any]] = []
    any_attention = False
    any_stale_blind = False

    for idx, ((_start, _end, edit_id), rep) in enumerate(zip(specs, raw_reports, strict=True)):
        compact, verdict, issues = _compact_window_report(
            idx,
            edit_id,
            rep,
            hint_to_id=hint_to_id,
            prosody_hints=prosody_hints,
        )
        compact_windows.append(compact)
        if verdict == "needs_attention":
            any_attention = True
        elif verdict == "stale_blind":
            any_stale_blind = True
        for issue in issues:
            all_issues.append({"window_index": idx, **issue})

    overall_verdict: AuditionVerdict = (
        "needs_attention" if any_attention else "stale_blind" if any_stale_blind else "clean"
    )
    return {
        "schema": BATCH_SCHEMA_ID,
        "detail": detail,
        "window_count": len(compact_windows),
        "verdict": overall_verdict,
        "actionable_issues": all_issues,
        "shared": {
            "render_status": first["render_status"],
            "effects_by_track": effects_by_track,
            "limits": shared_limits,
            "prosody_hints": prosody_hints,
        },
        "windows": compact_windows,
    }


__all__ = [
    "BATCH_SCHEMA_ID",
    "DEFAULT_EDIT_PAD_SEC",
    "MAX_BATCH_WINDOWS",
    "MAX_EDIT_PAD_SEC",
    "AuditionVerdict",
    "build_audition_batch",
    "compute_audition_verdict",
]

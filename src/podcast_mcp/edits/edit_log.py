from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.edit_log_archive import archive_decision as archive_decision
from podcast_mcp.edits.edit_log_archive import archive_timeline_op as archive_timeline_op
from podcast_mcp.edits.pipeline_restorers import (
    TrackStateConflict,
    apply_clear_extracted_bed,
    apply_restore_debleed,
    apply_restore_gate_fill,
    apply_restore_track_levels,
    plan_clear_extracted_bed,
    plan_restore_debleed,
    plan_restore_gate_fill,
    plan_restore_track_levels,
)
from podcast_mcp.edits.reinsert import apply_reinsert, locate_seam
from podcast_mcp.edits.seam_copies import SeamConflict
from podcast_mcp.edits.seam_lanes import SeamLanes
from podcast_mcp.edits.split_restorer import (
    SplitConflict,
    apply_rejoin_split,
    plan_rejoin_split,
)
from podcast_mcp.edits.timeline_moves import watching_moves
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    update_timeline_duration,
)
from podcast_mcp.engines.mute_regions import (
    mute_regions_overlapping,
    spans_touch,
    subtract_source_mute,
)
from podcast_mcp.engines.session_timeline import (
    clip_timeline_overlap_to_source,
    seam_source_clocks_over_clips,
)
from podcast_mcp.engines.split_lanes import mend_hand_overs, without_given, without_left_name
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EpisodeProject,
    ReinsertClips,
    UnmuteSource,
    UnmuteSpan,
)
from podcast_mcp.models.editorial import ExactRangeTarget, RejoinSplit
from podcast_mcp.util.change_summary import change_summary
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import subtract_intervals

LOCAL_RESTORE_REQUIRES_HISTORY = "local_restore_requires_history"
LOCAL_RESTORE_MESSAGE = (
    "This edit cannot be restored individually. "
    "Use History Undo to restore the whole action. "
    "History Undo also undoes the other edits in that action. "
    "You may need to undo later actions first."
)
RANGE_MUTE_OPERATION = "edit_selected_range"
RANGE_MUTE_SOURCE_SPANS = "range_mute_source_spans"
OVERLAPPED_BY_UNRESTORABLE_MUTE = "overlapped_by_unrestorable_mute"
UNRESTORABLE_MUTE_MESSAGE = (
    "A later mute that can't be undone on its own covers some of this audio. "
    "Use History Undo to take that mute back first."
)
GUEST_UNRESTORABLE_MUTE_MESSAGE = (
    "A later mute covers some of this audio and can't be put back on its own. Ask the host."
)
GUEST_LOCAL_RESTORE_MESSAGE = (
    "This cut can't be put back on its own. "
    "Undo takes back your own latest change; for anything else, ask the host."
)


def seam_source_by_track(
    clips_by_track: Mapping[str, Sequence[Clip]],
    timeline_start: float,
    timeline_end: float,
) -> dict[str, list[float]]:
    """``params['per_track_source']``: each track's source clocks on either side of a cut.

    Read from the **pre-edit** clips in timeline order (see
    :func:`seam_source_clocks_over_clips`), so a span crossing a moved clip still
    records the joins the cut makes. The GUI projects applied ticks through the
    current clips from these clocks (#527). They are display data and do not
    identify removed clip material.
    Tracks with no material in the span are omitted.
    """
    out: dict[str, list[float]] = {}
    for tid, clips in clips_by_track.items():
        pair = seam_source_clocks_over_clips(clips, timeline_start, timeline_end)
        if pair is not None:
            out[str(tid)] = [float(pair[0]), float(pair[1])]
    return out


def list_applied_edits(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    timeline_start: float | None = None,
    timeline_end: float | None = None,
) -> list[AppliedEditRecord]:
    out: list[AppliedEditRecord] = []
    for record in project.editorial.edit_log:
        if track_id and track_id not in record.track_ids:
            continue
        if timeline_start is not None and timeline_end is not None:
            if record.timeline_start is None or record.timeline_end is None:
                continue
            if record.timeline_end <= timeline_start or record.timeline_start >= timeline_end:
                continue
        out.append(record)
    return out


def get_applied_edit(project: EpisodeProject, record_id: str) -> AppliedEditRecord:
    for record in project.editorial.edit_log:
        if record.id == record_id:
            return record
    raise KeyError(f"applied edit not found: {record_id}")


class RestoreConflict(BaseModel):
    code: str
    record_id: str
    message: str
    track_id: str | None = None
    blocked_by: list[str] = Field(default_factory=list)


class RestoreState(BaseModel):
    state: Literal["ready", "blocked", "history_only"]
    code: str | None = None
    message: str | None = None
    blocked_by: list[str] = Field(default_factory=list)


class RestoreResult(BaseModel):
    status: Literal["restored", "planned", "conflict"]
    conflicts: list[RestoreConflict] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class RestorePlan:
    record_id: str
    track_ids: tuple[str, ...]


@dataclass(frozen=True)
class _Restorer:
    plan: Callable[[EpisodeProject, AppliedEditRecord, Any, frozenset[str]], RestoreConflict | None]
    apply: Callable[
        [EpisodeProject, AppliedEditRecord, Any, EffectiveConfig, Sequence[AppliedEditRecord]], None
    ]
    track_ids: Callable[[AppliedEditRecord, Any], tuple[str, ...]]


def _off_speaker(record: AppliedEditRecord) -> bool:
    return False


def _unmute_spans(record: AppliedEditRecord) -> list[tuple[UnmuteSpan, bool]]:
    """``record``'s spans."""
    if not isinstance(record.inverse, UnmuteSource):
        return []
    return [(span, False) for span in record.inverse.spans]


def span_clips(project: EpisodeProject, record: AppliedEditRecord, span: UnmuteSpan) -> list[Clip]:
    """The clips ``span`` was written to.

    A range mute writes only clips of the span's own source (``None`` included), which its
    exactness check relies on. Older records name one source for every equivalent clip of
    the recording, so they take the whole track. A clip that was dragged to another track
    since then took its part of the mute along.
    """
    clips = clips_for_track(project, span.track_id)
    if record.operation == RANGE_MUTE_OPERATION:
        clips = [clip for clip in clips if clip.source_id == span.source_id]
    return clips + _dragged_away(project, record, span)


def is_muted(clip: Clip, span: UnmuteSpan) -> bool:
    return (
        clip.source_start < span.end
        and clip.source_end > span.start
        and bool(mute_regions_overlapping(clip.mute_regions, span.start, span.end))
    )


def _dragged_away(
    project: EpisodeProject, record: AppliedEditRecord, span: UnmuteSpan
) -> list[Clip]:
    """Clips that left the span's track after *record* with its mute, and no other mute of theirs."""
    away = {
        clip.id: clip
        for clip in project.clips
        if clip.track_id != span.track_id and clip.source_id is not None and is_muted(clip, span)
    }
    if not away:
        return []
    log = project.editorial.edit_log
    later = log[next((i for i, r in enumerate(log) if r.id == record.id), len(log)) + 1 :]
    been_on: dict[str, set[str]] = {}
    for done in later:
        for move in done.params["clips"] if done.operation == "move_clips" else ():
            if move["clip_id"] in been_on or move["previous_track_id"] == span.track_id:
                been_on.setdefault(move["clip_id"], set()).add(move["track_id"])
        for pair in done.inverse.pairs if isinstance(done.inverse, RejoinSplit) else ():
            for half in (pair.left_clip_id, pair.right_clip_id):
                if pair.original_clip_id in been_on:
                    been_on[half] = set(been_on[pair.original_clip_id])
    if not been_on:
        return []
    names = project.equivalent_source_ids(span.track_id, span.source_id)
    return [
        away[clip_id]
        for clip_id, tracks in been_on.items()
        if clip_id in away
        and away[clip_id].source_id in names
        and not any(_mutes_there(r, tracks, away[clip_id], span) for r in log if r.id != record.id)
    ]


def _mutes_there(record: AppliedEditRecord, tracks: set[str], clip: Clip, span: UnmuteSpan) -> bool:
    """Whether *record* muted some of the span on one of the tracks that the clip has been on."""
    return any(
        s.track_id in tracks and s.start < span.end and s.end > span.start
        for s, _off in _unmute_spans(record)
    ) or any(
        _later_mute_may_cover(
            record,
            span.model_copy(update={"track_id": track_id, "source_id": clip.source_id}),
            _off_speaker(record),
        )
        for track_id in tracks
    )


def _shares_source(
    record: AppliedEditRecord, span: UnmuteSpan, other: AppliedEditRecord, other_span: UnmuteSpan
) -> bool:
    """False when two range-mute spans sit on different recordings (``None`` matches only ``None``).

    Older records name one source for the whole track, so any pair that includes one is shared.
    """
    if not (record.operation == other.operation == RANGE_MUTE_OPERATION):
        return True
    return span.source_id == other_span.source_id


def _span_is_muted(
    project: EpisodeProject, record: AppliedEditRecord, span: UnmuteSpan, off_speaker: bool
) -> bool:
    _ = off_speaker
    return any(is_muted(clip, span) for clip in span_clips(project, record, span))


def recorded_source_spans(
    record: AppliedEditRecord, track_id: str
) -> list[tuple[float, float, str | None]] | None:
    """Source seconds a mute or a one-track cut covered on ``track_id``; None when it cannot be told."""
    if record.operation == RANGE_MUTE_OPERATION and RANGE_MUTE_SOURCE_SPANS in record.params:
        stored = record.params[RANGE_MUTE_SOURCE_SPANS]
        if not isinstance(stored, list) or not stored:
            return None
        try:
            written = [UnmuteSpan.model_validate(row) for row in stored]
        except ValidationError:
            return None
        return [
            (span.start, span.end, span.source_id) for span in written if span.track_id == track_id
        ]
    exact = record.params.get("exact_range")
    if exact is not None:
        try:
            target = ExactRangeTarget.model_validate(exact)
        except ValidationError:
            return None
        spans: list[tuple[float, float, str | None]] = []
        for clip in target.clips:
            if clip.track_id != track_id:
                continue
            for interval in target.intervals:
                a, b = (
                    max(interval.start, clip.timeline_start),
                    min(interval.end, clip.timeline_end),
                )
                mapped = clip_timeline_overlap_to_source(clip, a, b) if b > a else None
                if mapped is not None:
                    spans.append((mapped[0], mapped[1], clip.source_id))
        return spans
    per_track = record.params.get("per_track_source")
    if isinstance(per_track, dict) and isinstance(per_track.get(track_id), list | tuple):
        lo, hi = per_track[track_id]
        return [(float(lo), float(hi), record.params.get("source_id"))]
    return None


def unmute_source(
    project: EpisodeProject, track_id: str, source_id: str | None, span: tuple[float, float]
) -> UnmuteSource | None:
    """What takes back a mute of source ``span`` that ``project`` doesn't have yet.

    Not what a speaker split mutes on this lane: that plays on another one, and opening it
    here would play it twice. ``None`` when nothing else is left to open.
    """
    opens = without_given(project, track_id, [span]) if source_id is None else [span]
    spans = [
        UnmuteSpan(track_id=track_id, source_id=source_id, start=start, end=end)
        for start, end in opens
    ]
    return UnmuteSource(spans=spans) if spans else None


def history_only_mute_spans(record: AppliedEditRecord) -> list[UnmuteSpan]:
    """What a range mute that Restore can't take back wrote; empty for any other record."""
    if record.inverse is not None or record.operation != RANGE_MUTE_OPERATION:
        return []
    if record.params.get("action") != "mute":
        return []
    return [
        UnmuteSpan(track_id=track_id, source_id=source_id, start=start, end=end)
        for track_id in record.track_ids
        for start, end, source_id in recorded_source_spans(record, track_id) or []
    ]


def _later_mute_may_cover(record: AppliedEditRecord, span: UnmuteSpan, off_speaker: bool) -> bool:
    """True when a later mute with no inverse of its own may cover ``span``'s audio.

    Restoring ``span`` would unmute what that mute also silenced, and it cannot be taken
    back on its own, so anything not provably disjoint in source seconds counts.
    Mutes written with no record (a speaker split's lane moves) are not seen here, so they
    cannot block a restore.
    """
    params = record.params
    # "action" is written by range edits, "mute" by the approved-mute path (_apply_mute_edit).
    if record.inverse is not None or not (params.get("action") == "mute" or params.get("mute")):
        return False
    if _off_speaker(record) != off_speaker:
        return False
    exact = params.get("exact_range")
    tracks = set(record.track_ids)
    if isinstance(exact, dict):
        tracks.update(exact.get("track_ids") or [])
    if span.track_id not in tracks:
        return False
    spans = recorded_source_spans(record, span.track_id)
    if spans is None:
        return True
    return any(
        (span.source_id is None or sid is None or sid == span.source_id)
        and spans_touch(lo, hi, span.start, span.end)
        for lo, hi, sid in spans
    )


def history_only_mute_covers(
    project: EpisodeProject, record: AppliedEditRecord, span: UnmuteSpan
) -> bool:
    """Whether a mute after *record* that only History can take back may cover *span*."""
    log = project.editorial.edit_log
    after = log[next((i for i, r in enumerate(log) if r.id == record.id), len(log)) + 1 :]
    return any(_later_mute_may_cover(done, span, _off_speaker(record)) for done in after)


def _later_cut_overlaps(record: AppliedEditRecord, spans: Sequence[UnmuteSpan]) -> bool:
    """True when a restorable later cut took out material that overlaps ``spans`` in source seconds."""
    if not isinstance(record.inverse, ReinsertClips):
        return False
    return any(
        removed.track_id == span.track_id
        and (span.source_id is None or removed.source_id == span.source_id)
        and removed.source_start < span.end
        and removed.source_end > span.start
        for seam in record.inverse.tracks
        for removed in seam.removed
        for span in spans
    )


def _plan_unmute(
    project: EpisodeProject, record: AppliedEditRecord, inverse: UnmuteSource, batch: frozenset[str]
) -> RestoreConflict | None:
    for span in inverse.spans:
        if project.track_by_id(span.track_id) is None:
            return RestoreConflict(
                code="track_missing",
                record_id=record.id,
                track_id=span.track_id,
                message=f"Track {span.track_id} is no longer in the project.",
            )
    log = project.editorial.edit_log
    later = log[next(i for i, r in enumerate(log) if r.id == record.id) + 1 :]
    blocked_by = [
        r.id
        for r in later
        if r.id not in batch
        and any(
            (m.track_id, off) == (s.track_id, _off_speaker(record))
            and _shares_source(r, m, record, s)
            and m.start < s.end
            and m.end > s.start
            for m, off in _unmute_spans(r)
            for s in inverse.spans
        )
    ]
    # A later cut keeps the mute in the clips it took out, so restoring the cut first matters;
    # a cut in the batch still blocks so that it restores first.
    blocked_by += [
        r.id for r in later if r.id not in blocked_by and _later_cut_overlaps(r, inverse.spans)
    ]
    if blocked_by:
        return RestoreConflict(
            code="overlapped_by_later",
            record_id=record.id,
            track_id=inverse.spans[0].track_id,
            blocked_by=blocked_by,
            message=(
                "A later edit mutes or cuts some of the same audio. "
                f"Restore {', '.join(blocked_by)} first, or restore them together."
            ),
        )
    off_speaker = _off_speaker(record)
    if any(
        r.id not in batch and _later_mute_may_cover(r, s, off_speaker)
        for r in later
        for s in inverse.spans
    ):
        return RestoreConflict(
            code=OVERLAPPED_BY_UNRESTORABLE_MUTE,
            record_id=record.id,
            track_id=inverse.spans[0].track_id,
            message=UNRESTORABLE_MUTE_MESSAGE,
        )
    if not any(_span_is_muted(project, record, s, off_speaker) for s in inverse.spans):
        return RestoreConflict(
            code="span_not_present",
            record_id=record.id,
            track_id=inverse.spans[0].track_id,
            message="The audio this edit muted is no longer in the project.",
        )
    return None


def _apply_unmute(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: UnmuteSource,
    _defaults: EffectiveConfig,
    kept: Sequence[AppliedEditRecord],
) -> None:
    """Take back the spans the record wrote, except what a record that stays still claims.

    An off-speaker span is one exact region, so it is removed whole rather than carved.
    """
    for span in inverse.spans:
        claimed = [
            (m.start, m.end)
            for r in kept
            for m, _off in _unmute_spans(r)
            if m.track_id == span.track_id and _shares_source(r, m, record, span)
        ]
        for lo, hi in subtract_intervals([(span.start, span.end)], claimed):
            for clip in span_clips(project, record, span):
                if subtract_source_mute(clip, lo, hi):
                    mend_hand_overs(project, clip)


def _to_restore_conflict(record: AppliedEditRecord, conflict: object) -> RestoreConflict | None:
    if not isinstance(conflict, SeamConflict | TrackStateConflict | SplitConflict):
        return None
    return RestoreConflict(
        code=conflict.code,
        record_id=record.id,
        message=conflict.message,
        track_id=conflict.track_id,
        blocked_by=list(conflict.blocked_by),
    )


def _plan_reinsert(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    _batch: frozenset[str],
    lanes: SeamLanes | None = None,
) -> RestoreConflict | None:
    return _to_restore_conflict(record, locate_seam(project, record, inverse, lanes))


_RESTORERS: dict[str, _Restorer] = {
    "unmute": _Restorer(
        _plan_unmute,
        _apply_unmute,
        lambda _record, inverse: tuple(dict.fromkeys(s.track_id for s in inverse.spans)),
    ),
    "reinsert_clips": _Restorer(
        _plan_reinsert,
        lambda project, record, inverse, defaults, _kept: apply_reinsert(
            project, record, inverse, defaults=defaults
        ),
        lambda record, _inverse: tuple(record.track_ids),
    ),
    "restore_track_levels": _Restorer(
        lambda project, record, inverse, _batch: _to_restore_conflict(
            record, plan_restore_track_levels(project, inverse)
        ),
        lambda project, _record, inverse, _defaults, _kept: apply_restore_track_levels(
            project, inverse
        ),
        lambda _record, inverse: tuple(dict.fromkeys(e.track_id for e in inverse.tracks)),
    ),
    "clear_extracted_bed": _Restorer(
        lambda project, record, inverse, batch: _to_restore_conflict(
            record, plan_clear_extracted_bed(project, record, inverse, batch)
        ),
        lambda project, _record, inverse, _defaults, _kept: apply_clear_extracted_bed(
            project, inverse
        ),
        lambda _record, inverse: tuple(dict.fromkeys(e.track_id for e in inverse.tracks)),
    ),
    "restore_gate_fill": _Restorer(
        lambda project, record, inverse, _batch: _to_restore_conflict(
            record, plan_restore_gate_fill(project, inverse)
        ),
        lambda project, _record, inverse, _defaults, _kept: apply_restore_gate_fill(
            project, inverse
        ),
        lambda _record, inverse: tuple(dict.fromkeys(e.track_id for e in inverse.tracks)),
    ),
    "restore_debleed": _Restorer(
        lambda project, record, inverse, _batch: _to_restore_conflict(
            record, plan_restore_debleed(project, inverse)
        ),
        lambda project, _record, inverse, _defaults, _kept: apply_restore_debleed(project, inverse),
        lambda _record, inverse: tuple(dict.fromkeys(e.track_id for e in inverse.tracks)),
    ),
    "rejoin_split": _Restorer(
        lambda project, record, inverse, batch: _to_restore_conflict(
            record, plan_rejoin_split(project, record, inverse, batch)
        ),
        lambda project, _record, inverse, _defaults, _kept: apply_rejoin_split(project, inverse),
        lambda _record, inverse: tuple(dict.fromkeys(p.track_id for p in inverse.pairs)),
    ),
}


def plan_restore(
    project: EpisodeProject,
    record: AppliedEditRecord,
    batch: frozenset[str] = frozenset(),
    *,
    lanes: SeamLanes | None = None,
) -> RestorePlan | RestoreConflict:
    """Plan restoring ``record`` alongside the other records in ``batch``; never raises.

    Pass one ``lanes`` when planning many records of an unchanging project.
    """
    inverse = record.inverse
    if inverse is None:
        return RestoreConflict(
            code=LOCAL_RESTORE_REQUIRES_HISTORY,
            record_id=record.id,
            message=LOCAL_RESTORE_MESSAGE,
        )
    restorer = _RESTORERS[inverse.kind]
    conflict = (
        _plan_reinsert(project, record, inverse, batch, lanes)
        if isinstance(inverse, ReinsertClips)
        else restorer.plan(project, record, inverse, batch | {record.id})
    )
    if conflict is not None:
        named = {"message": without_left_name(conflict.message)}
        if conflict.track_id is not None:
            named["track_id"] = without_left_name(conflict.track_id)
        return conflict.model_copy(update=named)
    return RestorePlan(record.id, restorer.track_ids(record, inverse))


def restore_state(
    project: EpisodeProject, record: AppliedEditRecord, lanes: SeamLanes | None = None
) -> RestoreState:
    plan = plan_restore(project, record, lanes=lanes)
    if isinstance(plan, RestoreConflict):
        return RestoreState(
            state="history_only" if plan.code == LOCAL_RESTORE_REQUIRES_HISTORY else "blocked",
            code=plan.code,
            message=plan.message,
            blocked_by=plan.blocked_by,
        )
    return RestoreState(state="ready")


def _restore_one(
    project: EpisodeProject,
    record: AppliedEditRecord,
    done: frozenset[str],
    defaults: EffectiveConfig,
) -> None:
    """Apply one inverse and drop its record; ``done`` is every id the batch restores."""
    if record.inverse is None:
        raise CodedValueError(
            f"applied edit {record.id} has no inverse to apply",
            code="restore_without_inverse",
        )
    kept = [r for r in project.editorial.edit_log if r.id not in done]
    _RESTORERS[record.inverse.kind].apply(project, record, record.inverse, defaults, kept)
    project.editorial.edit_log = [r for r in project.editorial.edit_log if r.id != record.id]


def plan_restores(
    project: EpisodeProject, ids: Sequence[str], *, defaults: EffectiveConfig
) -> tuple[list[RestorePlan], list[RestoreConflict]]:
    """Plan ``ids`` in an order that works: newest first, and what blocks another before it.

    Several ids are planned on a scratch copy, applying each as it becomes ready, so a
    record blocked only by another in the set is still ready. No partial result: any
    record left blocked, or unknown, is a conflict and nothing restores.
    """
    by_id = {r.id: r for r in project.editorial.edit_log}
    batch = frozenset(ids)
    unique = list(dict.fromkeys(ids))
    conflicts = [
        RestoreConflict(
            code="applied_edit_not_found",
            record_id=record_id,
            message=f"Applied edit {record_id} is not in this project.",
        )
        for record_id in unique
        if record_id not in by_id
    ]
    pending = [record_id for record_id in reversed(by_id) if record_id in batch]
    if len(pending) == 1:
        return _planned(project, pending, batch, conflicts, defaults)
    scratch = project.model_copy(deep=True)
    with watching_moves(scratch):  # so that a later seam is looked for where the ones before put it
        return _planned(scratch, pending, batch, conflicts, defaults)


def _planned(
    scratch: EpisodeProject,
    pending: list[str],
    batch: frozenset[str],
    conflicts: list[RestoreConflict],
    defaults: EffectiveConfig,
) -> tuple[list[RestorePlan], list[RestoreConflict]]:
    several = len(pending) > 1
    plans: list[RestorePlan] = []
    blocked: dict[str, RestoreConflict] = {}
    while pending:
        progressed = False
        for record_id in list(pending):
            record = next(r for r in scratch.editorial.edit_log if r.id == record_id)
            planned = plan_restore(scratch, record, batch)
            if isinstance(planned, RestoreConflict):
                blocked[record_id] = planned
                continue
            blocked.pop(record_id, None)
            plans.append(planned)
            pending.remove(record_id)
            progressed = True
            if several:
                _restore_one(scratch, record, batch, defaults)
        if not progressed:
            conflicts.extend(blocked[record_id] for record_id in pending)
            break
    return ([], conflicts) if conflicts else (plans, [])


def planned_summary(plans: Sequence[RestorePlan]) -> dict[str, Any]:
    tracks = list(dict.fromkeys(t for p in plans for t in p.track_ids))
    return {
        "operation": "revert_applied_edit",
        "ids": [p.record_id for p in plans],
        "affected_tracks": tracks,
    }


def apply_restores(
    project: EpisodeProject, plans: Sequence[RestorePlan], *, defaults: EffectiveConfig
) -> dict[str, Any]:
    done = frozenset(p.record_id for p in plans)
    for plan in plans:
        record = next(r for r in project.editorial.edit_log if r.id == plan.record_id)
        _restore_one(project, record, done, defaults)
    update_timeline_duration(project)
    summary = planned_summary(plans)
    return change_summary(
        project,
        duration_sec=0.0,
        track_ids=summary["affected_tracks"],
        **summary,
    )

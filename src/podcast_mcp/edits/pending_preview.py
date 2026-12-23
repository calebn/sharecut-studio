"""Pending-edit preview windows and the approved result the Suggested side plays."""

from __future__ import annotations

import hashlib
import math
from contextlib import suppress
from dataclasses import dataclass

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import verdict_cache
from podcast_mcp.edits.audio_check_override import audio_check_override
from podcast_mcp.edits.timeline_span import (
    map_source_span_fields,
    source_remove_matches_approval_placement,
    source_remove_timeline_spans,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import AppliedEditRecord, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError

DEFAULT_PAD_SEC = 0.5
# A staged session's preview plays more around the change: the Review window is 3 s in all.
DEFAULT_SESSION_PAD_SEC = 1.5
DEFAULT_AB_GAP_SEC = 0.4
# The audition window is the edit plus ``pad_sec`` on each side. The Review card's A and B
# each play 3 s before the change through 3 s after it.
REVIEW_PAD_SEC = 3.0
MIN_PAD_SEC = 0.0
MAX_PAD_SEC = 10.0

# Holds from the cut-position and join checks: approving anyway is a person's call, so the
# preview plays what it would give. Pause-policy and project-integrity holds stay unavailable.
_PREVIEWABLE_HOLDS = frozenset({"acoustic_edge", "peer_speech", "speaker_bleed"})

SUGGEST_REASON_SPLIT = "A split does not change the mix until you delete a side."
SUGGEST_REASON_CHAPTER = "A chapter marker does not change the audio."
SUGGEST_REASON_UNMAPPED = "This cut is not on the current timeline."
SUGGEST_REASON_NOTHING_LEFT = "Nothing is left to play around this edit once it is applied."
MIN_SUGGESTED_SEC = 0.05
SUGGEST_REASON_STALE_RANGE = "Selected audio changed. Select the range again."
_ZERO_SHIFT_OPERATIONS = frozenset({"add_chapter", "apply_ducking", "set_envelope"})


def validate_pad_sec(pad_sec: float) -> float:
    """Return ``pad_sec`` when it is a finite number of seconds the window can pad by."""
    if isinstance(pad_sec, bool) or not isinstance(pad_sec, int | float):
        raise CodedValueError(
            f"pad_sec must be a number of seconds from {MIN_PAD_SEC:g} to {MAX_PAD_SEC:g}",
            code="pending_preview_pad_out_of_range",
        )
    if not math.isfinite(pad_sec) or not MIN_PAD_SEC <= pad_sec <= MAX_PAD_SEC:
        raise CodedValueError(
            f"pad_sec must be from {MIN_PAD_SEC:g} to {MAX_PAD_SEC:g} seconds",
            code="pending_preview_pad_out_of_range",
        )
    return float(pad_sec)


@dataclass(frozen=True)
class PendingPreviewSpan:
    """Where one rendered audition file sits, so a player can place its playheads.

    ``start_sec`` / ``end_sec`` are the file's first and last second on the timeline it
    was rendered from: the current timeline for ``current``, the timeline after the edit
    for ``suggested`` (the cut span is gone, so the join sits at ``edit_start_sec``).
    ``edit_start_sec`` / ``edit_end_sec`` are the edit's span on the current timeline,
    so on ``current`` the edit sits ``edit_start_sec - start_sec`` into the file.
    ``ab`` is one file of both sides, so its ``end_sec`` is the current side's.
    ``suggested_at_sec`` is where in the file the suggested side starts (its end when it
    has none), and ``shift_sec`` how much later than now that side plays what follows the
    edit: less than 0 when the edit takes time out.
    """

    edit_id: str
    mode: str
    pad_sec: float
    start_sec: float
    end_sec: float
    edit_start_sec: float
    edit_end_sec: float
    suggested_at_sec: float
    shift_sec: float


@dataclass(frozen=True)
class PendingPreviewWindow:
    """Current-timeline window around one pending edit.

    ``suggest_reason`` says why the rendered Suggested side is unavailable (None when
    it renders).
    """

    edit_id: str
    timeline_start: float
    timeline_end: float
    play_start: float
    play_end: float
    suggest_reason: str | None
    pad_sec: float = DEFAULT_PAD_SEC


def _timeline_span(
    project: EpisodeProject, edit: EditDecision, timeline: SessionTimeline
) -> tuple[float, float, bool]:
    if edit.exact_range is not None:
        from podcast_mcp.edits.range_target import range_is_current

        target = edit.exact_range
        return (
            target.intervals[0].start,
            target.intervals[-1].end,
            range_is_current(project, target),
        )
    type_val = edit.type.value if hasattr(edit.type, "value") else str(edit.type)
    if type_val == EditDecisionType.SPLIT.value or edit.timebase == "timeline":
        start = float(edit.start)
        end = float(edit.end)
        return start, end, True
    if (
        type_val == EditDecisionType.REMOVE.value
        and edit.timebase == "source"
        and (edit.source_id is not None or edit.source_timeline_span is not None)
    ):
        spans = source_remove_timeline_spans(project, edit, timeline)
        if spans is None:
            return 0.0, 0.0, False
        return spans[0]["start"], spans[-1]["end"], True
    if decision_track_id := edit.track_id:
        mappable, _spans, mapped_start, mapped_end = map_source_span_fields(
            timeline, decision_track_id, edit.start, edit.end
        )
        if not mappable or mapped_start is None or mapped_end is None:
            return 0.0, 0.0, False
        return mapped_start, mapped_end, True
    return 0.0, 0.0, False


def resolve_pending_preview(
    project: EpisodeProject,
    edit_id: str,
    *,
    pad_sec: float = DEFAULT_PAD_SEC,
) -> PendingPreviewWindow:
    pad_sec = validate_pad_sec(pad_sec)
    edit = next((e for e in project.edit_decisions if e.id == edit_id), None)
    if edit is None:
        raise CodedKeyError(f"pending edit not found: {edit_id}", code="edit_not_found")
    return preview_window_for_edit(project, edit, pad_sec=pad_sec)


def preview_window_for_edit(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    pad_sec: float = DEFAULT_PAD_SEC,
) -> PendingPreviewWindow:
    pad_sec = validate_pad_sec(pad_sec)
    tl_start, tl_end, mappable = _timeline_span(project, edit, SessionTimeline(project))
    # Whole milliseconds: a whole number of samples at any common rate, which every reader of
    # the timeline (ffmpeg -ss, atrim, the premix) maps to the same first sample.
    play_start = max(0.0, math.floor((tl_start - pad_sec) * 1000 + 1e-6) / 1000)
    play_end = math.ceil((tl_end + pad_sec) * 1000 - 1e-6) / 1000
    # Past the last audio there is nothing to play; the window ends with the timeline.
    timeline_end = timeline_duration_sec(project)
    if timeline_end > 0:
        play_end = min(play_end, max(timeline_end, tl_end))
    play_end = max(play_start + 0.05, play_end)
    return PendingPreviewWindow(
        edit_id=edit.id,
        timeline_start=tl_start,
        timeline_end=tl_end,
        play_start=play_start,
        play_end=play_end,
        suggest_reason=_suggest_reason(edit, mappable),
        pad_sec=pad_sec,
    )


def pending_suggest_reason(
    project: EpisodeProject, edit: EditDecision, timeline: SessionTimeline
) -> str | None:
    """Why ``edit``'s Suggested side cannot render, without working out its preview window."""
    return _suggest_reason(edit, _timeline_span(project, edit, timeline)[2])


def _suggest_reason(edit: EditDecision, mappable: bool) -> str | None:
    if edit.exact_range is not None:
        return None if mappable else SUGGEST_REASON_STALE_RANGE
    type_val = edit.type.value if hasattr(edit.type, "value") else str(edit.type)
    if type_val == EditDecisionType.SPLIT.value:
        return SUGGEST_REASON_SPLIT
    if type_val == EditDecisionType.ADD_CHAPTER.value:
        return SUGGEST_REASON_CHAPTER
    if not mappable:
        return SUGGEST_REASON_UNMAPPED
    return None


def suggested_transcript_digest(
    project: EpisodeProject,
    edit: EditDecision,
    window: PendingPreviewWindow,
    defaults: EffectiveConfig,
) -> str:
    """The live approval and render transcript dependencies of a cached Suggested WAV."""
    local_words = None
    if window.suggest_reason is None and any(clip.source_id is not None for clip in project.clips):
        span = (window.timeline_start, window.timeline_end)
        # A project with unresolved geometry still uses the full transcript.
        with suppress(OSError, ValueError, KeyError):
            # Resolving a witnessed window already checks placement. A legacy
            # preview can span several placements even though approval cannot.
            if edit.source_timeline_span is not None or source_remove_matches_approval_placement(
                project, edit, span
            ):
                local_words = verdict_cache.suggested_preview_words(project, edit, span, defaults)
    if local_words is None:
        return hashlib.sha256(project.transcript_data.model_dump_json().encode()).hexdigest()

    # Corrections also change recognition scores and set user_edited. The scores
    # remain keyed in full at the approval edges. user_edited is used when
    # replacing transcripts, and the combined transcript is rebuilt output.
    # Keep all active words' other fields and the whole archive: outside this
    # window they can still affect the level profile, gate, and room-tone pad.
    wide = project.transcript_data.model_dump_json(
        exclude={
            "per_track": {
                "__all__": {
                    "user_edited": True,
                    "words": {"__all__": {"text", "confidence", "alignment_score", "text_source"}},
                },
            },
            "combined": True,
        },
        exclude_defaults=True,
    )
    digest = hashlib.sha256(wide.encode())
    for word in local_words:
        digest.update(word.model_dump_json().encode())
    return digest.hexdigest()


def apply_for_suggested(
    project: EpisodeProject, window: PendingPreviewWindow, *, defaults: EffectiveConfig
) -> float:
    """Approve ``window``'s edit on ``project`` (a snapshot) and return the Suggested end.

    The edit applies through ``approve_edits``, so the snapshot carries the same ripple,
    paced pad and fades that approving ships. The window's post-roll moves with the
    timeline after the edit.
    """
    from podcast_mcp.edits.cut_application import approve_edits
    from podcast_mcp.edits.source_removals import ScopeChangedAtApproval

    logged = len(project.editorial.edit_log)
    # Suggested plays what Approve gives. A cut the audio checks hold plays as it would
    # if approved anyway (the snapshot is discarded), so the person can hear it first.
    try:
        try:
            approve_edits(project, [window.edit_id], defaults=defaults)
        except ScopeChangedAtApproval as held:
            if not all(h.reason in _PREVIEWABLE_HOLDS for h in held.held):
                raise
            with audio_check_override("preview", "preview"):
                approve_edits(project, [window.edit_id], defaults=defaults)
    except ScopeChangedAtApproval as held:
        raise held.for_delivery("suggested") from held
    applied = project.editorial.edit_log[logged:]
    if not applied:
        raise CodedValueError(SUGGEST_REASON_UNMAPPED, code="pending_preview_unavailable")
    play_end = window.play_end - _timeline_shift(applied[0])
    if play_end <= window.play_start + MIN_SUGGESTED_SEC:
        raise CodedValueError(SUGGEST_REASON_NOTHING_LEFT, code="pending_preview_unavailable")
    return play_end


def _timeline_shift(record: AppliedEditRecord) -> float:
    """Seconds the timeline after ``record``'s span moved earlier when it applied.

    Mutes, track punches, exact ranges, chapters, ducking and volume envelopes leave
    timeline length unchanged. A session ripple closes its span and opens the paced pad
    (``replace_gap_sec``) in its place.
    """
    if record.operation in _ZERO_SHIFT_OPERATIONS:
        return 0.0
    params = record.params
    if params.get("mute") or params.get("scope") == "track" or "exact_range" in params:
        return 0.0
    if record.timeline_start is None or record.timeline_end is None:
        raise CodedValueError(
            "applied edit lacks timeline bounds. Refresh the pending edit and try again.",
            code="pending_preview_unavailable",
        )
    pad = float(params.get("replace_gap_sec") or 0.0)
    return (record.timeline_end - record.timeline_start) - pad

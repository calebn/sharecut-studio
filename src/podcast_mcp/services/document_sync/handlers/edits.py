"""Document-plane edit-decision command handlers."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import nullcontext
from typing import Any

from pydantic import TypeAdapter

from podcast_mcp.edits.audio_check_override import active_override, mcp_host_override
from podcast_mcp.edits.bleed_restore_targets import BleedRestoreTarget
from podcast_mcp.edits.clip_auto_reduction import ClipAutoReductionBaseline
from podcast_mcp.edits.clip_fades import ClipFadeBaseline, ClipFadeEdit
from podcast_mcp.edits.clip_gain import ClipGainBaseline
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation
from podcast_mcp.edits.decisions import AskedEdits, HeldEdit, PendingEditBaseline
from podcast_mcp.edits.edit_log import RestoreResult
from podcast_mcp.edits.range_edits import RangeEditResult
from podcast_mcp.models import CutIntent, EditMode, FadeCurve
from podcast_mcp.models.actor import is_guest_author
from podcast_mcp.models.clipboard import CopiedLevels
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    AnalysisService,
    EditService,
    ReconcileTranscriptPreview,
    ReconcileTranscriptResult,
    RoomToneBedReply,
    RoomToneBedService,
    SuppressBleedApplied,
    SuppressLowAudibilityResult,
    TimelineService,
    insert_saved_segment,
    require_approval_room_tone,
    update_saved_segment,
)
from podcast_mcp.services.document_sync.edit_handler_results import (
    ApplyAutoEditsResult,
    ApplyEditPlanResult,
    ApproveEditsConfirmationResult,
    ApproveEditsReportResult,
    ApproveEditsResult,
    HeldEditSummary,
    RejectEditsResult,
    StageCutResult,
    StageIndexedCutResult,
    StageTextMatchCutResult,
    UpdatePendingEditResult,
)
from podcast_mcp.services.document_sync.staged_replies import apply_now, staged_reply
from podcast_mcp.util.coded_error import CodedValueError


def _held_summary(held: HeldEdit) -> HeldEditSummary:
    item: HeldEditSummary = {
        "id": held.edit_id,
        "label": held.label,
        "reason": held.reason,
    }
    if held.code:
        item["code"] = held.code
    return item


def approve_edits(ws: ProjectWorkspace, p: dict[str, Any]) -> ApproveEditsResult:
    require_approval_room_tone(ws.project)
    ids = list(p["ids"])
    hold_blocked = p.get("hold_blocked") is True
    skip_unsure = p.get("skip_unsure") is True
    report = hold_blocked or skip_unsure
    known = {e.id for e in ws.project.edit_decisions} | {
        i for record in ws.project.editorial.edit_log for i in record.decision_ids
    }
    unknown_ids = [i for i in dict.fromkeys(ids) if i not in known]
    held: list[HeldEdit] = []
    unsure_held: list[HeldEdit] = []
    asked: list[AskedEdits] = []
    dropped_chapters: list[str] = []
    before = {e.id for e in ws.project.edit_decisions}
    outcome = EditService(ws).approve(
        ids,
        allow_exact=p.get("_allow_exact") is True,
        application_intent=CutIntent(p.get("_boundary_intent", CutIntent.PROGRAMMATIC)),
        held_out=held if hold_blocked else None,
        asked_out=asked if hold_blocked else None,
        unsure_out=unsure_held if skip_unsure else None,
        dropped_chapters_out=dropped_chapters,
    )
    if isinstance(outcome, CutSpeechConfirmation):
        base = outcome.result("approve_edits")
        confirmation: ApproveEditsConfirmationResult = {
            "operation": base["operation"],
            "unchanged": base["unchanged"],
            "needs_confirmation": base["needs_confirmation"],
            "apply_anyway": base["apply_anyway"],
        }
        if report:
            confirmation["unknown_ids"] = unknown_ids
        return confirmation
    if not report:
        if dropped_chapters:
            return {"count": outcome, "dropped_chapter_titles": dropped_chapters}
        return {"count": outcome}
    held = [*held, *unsure_held]
    # The history commit retires unplayed pending cuts, so a held stale cut can vanish unapplied.
    held_or_asked = {h.edit_id for h in held} | {i for a in asked for i in a.edit_ids}
    after = {e.id for e in ws.project.edit_decisions}
    result: ApproveEditsReportResult = {
        "count": outcome,
        "held": [_held_summary(h) for h in held],
        "unknown_ids": unknown_ids,
        # dict.fromkeys dedupes the requested ids and keeps their order.
        "approved_ids": [
            i
            for i in dict.fromkeys(ids)
            if i in before and i not in after and i not in held_or_asked
        ],
    }
    if asked:
        result["needs_confirmation"] = asked[0].confirmation.model_dump(mode="json")
        result["confirm_ids"] = list(asked[0].edit_ids)
    if dropped_chapters:
        result["dropped_chapter_titles"] = dropped_chapters
    return result


def apply_suggested_actions(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    require_approval_room_tone(ws.project)
    ids = p.get("ids")
    return (
        EditService(ws)
        .apply_suggested_actions(
            list(ids) if ids is not None else None,
            overrides=dict(p.get("overrides") or {}),
            revise=p.get("revise") is True,
            application_intent=p["_boundary_intent"],
            skip_unsure=p.get("skip_unsure") is True,
        )
        .model_dump()
    )


def reject_edits(ws: ProjectWorkspace, p: dict[str, Any]) -> RejectEditsResult:
    ids = list(p["ids"])
    with ws.transaction() as project:
        pending = {e.id for e in project.edit_decisions}
        count = EditService(ws).reject(ids, allow_exact=p.get("_allow_exact") is True)
    return {"count": count, "unknown_ids": [i for i in dict.fromkeys(ids) if i not in pending]}


def update_pending_edit(ws: ProjectWorkspace, p: dict[str, Any]) -> UpdatePendingEditResult:
    track_ids = p.get("track_ids")
    edit = EditService(ws).update_pending(
        p["id"],
        start=float(p["start"]),
        end=float(p["end"]),
        snap=bool(p.get("snap", True)),
        track_ids=[str(t) for t in track_ids] if track_ids is not None else None,
        expected=PendingEditBaseline(**p["expected"]),
        boundary_intent=CutIntent(p.get("_boundary_intent", CutIntent.PROGRAMMATIC)),
    )
    return {"edit": edit.model_dump(exclude={"bound_pad"})}


def preview_restore_applied_edit(
    ws: ProjectWorkspace, p: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """Plan a ``RestoreAppliedEdit`` without mutating or journaling on dry-run or conflict."""
    planned = RestoreResult.model_validate(EditService(ws).revert_applied(p["ids"], dry_run=True))
    if p.get("dry_run") or planned.status == "conflict":
        return planned.model_dump()
    return None


def restore_applied_edit(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return EditService(ws).revert_applied(p["ids"], dry_run=bool(p.get("dry_run", False)))


def restore_clip_bleed(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).restore_clip_bleed(BleedRestoreTarget.model_validate(p["target"]))


_FADE_BASELINE = TypeAdapter(ClipFadeBaseline)


def _fade_curve(raw: str | None) -> FadeCurve | None:
    return None if raw is None else FadeCurve(raw)


def set_clip_fade(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .set_clip_fade(
            p["clip_id"],
            int(p["fade_in_ms"]),
            int(p["fade_out_ms"]),
            expected=_FADE_BASELINE.validate_python(p["expected"]),
            fade_in_curve=_fade_curve(p.get("fade_in_curve")),
            fade_out_curve=_fade_curve(p.get("fade_out_curve")),
        )
        .model_dump()
    )


def set_clip_gain(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).set_clip_gain(
        p["clip_id"], float(p["gain_db"]), expected=ClipGainBaseline(**p["expected"])
    )


def set_join_fade_limit(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    ms = p["ms"]
    return TimelineService(ws).set_join_fade_limit(None if ms is None else int(ms))


def set_clips_gain(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).set_clips_gain(
        [(g["clip_id"], float(g["gain_db"]), ClipGainBaseline(**g["expected"])) for g in p["gains"]]
    )


def set_clip_auto_reduction(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).set_clip_auto_reduction(
        p["clip_id"],
        bool(p["auto_reduction"]),
        expected=ClipAutoReductionBaseline(**p["expected"]),
    )


def set_clips_fade(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).set_clips_fade(
        [
            ClipFadeEdit(
                f["clip_id"],
                int(f["fade_in_ms"]),
                int(f["fade_out_ms"]),
                _FADE_BASELINE.validate_python(f["expected"]),
                _fade_curve(f.get("fade_in_curve")),
                _fade_curve(f.get("fade_out_curve")),
            )
            for f in p["fades"]
        ]
    )


def trim_clip_edge(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .trim_clip_edge(
            p["clip_id"],
            p["edge"],
            float(p["source_sec"]),
            mode=EditMode(p["mode"]),
            expected_token=str(p["expected_token"]),
            application_intent=CutIntent(p.get("_boundary_intent", CutIntent.PROGRAMMATIC)),
        )
        .model_dump()
    )


def roll_clip_join(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .roll_clip_join(
            str(p["left_clip_id"]),
            str(p["right_clip_id"]),
            float(p["delta_sec"]),
            expected_token=str(p["expected_token"]),
        )
        .model_dump()
    )


def set_join_mode(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).set_join_mode(p["clip_id"], str(p["join_in_mode"])).model_dump()


def set_clip_join(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    length = p.get("length_ms")
    return (
        TimelineService(ws)
        .set_clip_join(
            str(p["left_clip_id"]),
            str(p["right_clip_id"]),
            str(p["mode"]),
            int(length) if length is not None else None,
        )
        .model_dump()
    )


def apply_fade_recommendations(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    track_id = p.get("track_id")
    return (
        AnalysisService(ws)
        .apply_fade_recommendations_for_track(
            track_id=str(track_id) if track_id else None,
        )
        .model_dump()
    )


def apply_fade_recommendation_list(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return AnalysisService(ws).apply_fade_recommendations(p["recommendations"]).model_dump()


def stage_time_range_cut(ws: ProjectWorkspace, p: dict[str, Any]) -> StageCutResult:
    kwargs = {"reason": p["reason"]} if p.get("reason") is not None else {}
    cuts = EditService(ws).cut_time_range(
        str(p["track_id"]),
        float(p["start"]),
        float(p["end"]),
        review_required=p.get("review_required") is not False,
        use_inaudible_opt=p.get("use_inaudible_opt"),
        apply_now=apply_now(p),
        **kwargs,
    )
    return staged_reply(ws, cuts)


def stage_text_match_cut(ws: ProjectWorkspace, p: dict[str, Any]) -> StageTextMatchCutResult:
    cuts = EditService(ws).cut_text_match(
        str(p["query"]),
        track_id=p.get("track_id"),
        speaker=p.get("speaker"),
        match_all=p.get("match_all") is True,
        review_required=p.get("review_required") is not False,
        use_inaudible_opt=p.get("use_inaudible_opt"),
        apply_now=apply_now(p),
    )
    if not cuts:
        return {"edits": [], "unchanged": True}
    return {"edits": [e.model_dump(exclude={"bound_pad"}) for e in cuts], **staged_reply(ws, cuts)}


def stage_utterance_cut(ws: ProjectWorkspace, p: dict[str, Any]) -> StageIndexedCutResult:
    svc, index = EditService(ws), int(p["utterance_index"])
    with ws.transaction():
        text = svc.utterance_to_cut(index, p.get("expected_text"))
        cuts = svc.cut_utterance(
            index,
            review_required=p.get("review_required") is not False,
            use_inaudible_opt=p.get("use_inaudible_opt"),
            apply_now=apply_now(p),
        )
    return {**staged_reply(ws, cuts), "text": text}


def stage_words_cut(ws: ProjectWorkspace, p: dict[str, Any]) -> StageIndexedCutResult:
    svc, source_id = EditService(ws), p.get("source_id")
    words = str(p["track_id"]), int(p["start_word_index"]), int(p["end_word_index"])
    with ws.transaction():
        text = svc.words_to_cut(*words, source_id, p.get("expected_text"))
        cuts = svc.cut_words(
            *words,
            source_id=source_id,
            review_required=p.get("review_required") is not False,
            use_inaudible_opt=p.get("use_inaudible_opt"),
            apply_now=apply_now(p),
        )
    return {**staged_reply(ws, cuts), "text": text}


def add_effect(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        AnalysisService(ws)
        .add_effect(
            track_id=str(p["track_id"]),
            preset=p.get("preset"),
            effect=p.get("effect"),
            params=p.get("params"),
        )
        .model_dump()
    )


def reconcile_transcript(
    ws: ProjectWorkspace, p: dict[str, Any]
) -> ReconcileTranscriptPreview | ReconcileTranscriptResult:
    return AnalysisService(ws).reconcile_transcript(
        track_id=p.get("track_id"),
        speaker=p.get("speaker"),
        dry_run=p.get("dry_run"),
        start_sec=p.get("start_sec"),
        end_sec=p.get("end_sec"),
    )


def suppress_bleed(ws: ProjectWorkspace, p: dict[str, Any]) -> SuppressBleedApplied:
    return AnalysisService(ws).suppress_bleed(
        track_id=p.get("track_id"),
        speaker=p.get("speaker"),
        word_keys=p.get("words"),
        exclude_word_keys=p.get("exclude_words"),
        start_sec=p.get("start_sec"),
        end_sec=p.get("end_sec"),
        apply=True,
    )


def suppress_low_audibility(ws: ProjectWorkspace, p: dict[str, Any]) -> SuppressLowAudibilityResult:
    return AnalysisService(ws).suppress_low_audibility(
        track_id=p.get("track_id"), speaker=p.get("speaker"), word_keys=p.get("words")
    )


def remove_effect(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    result = (
        AnalysisService(ws)
        .remove_effect(
            track_id=str(p["track_id"]),
            effect=p.get("effect"),
            effect_index=p.get("effect_index"),
            effect_params=p.get("effect_params"),
        )
        .model_dump()
    )
    return result if result["removed"] else {**result, "unchanged": True}


def set_effect_bypass(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        AnalysisService(ws)
        .set_effect_bypass(
            track_id=str(p["track_id"]),
            effect_index=int(p["effect_index"]),
            bypass=bool(p["bypass"]),
            effect=p.get("effect"),
            effect_params=p.get("effect_params"),
        )
        .model_dump()
    )


def split_at_time(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync.policy import (
        StructuralMutationMode,
        structural_mode_from_payload,
    )

    mode = structural_mode_from_payload(p)
    track_ids = p.get("track_ids")
    tids = [str(t) for t in track_ids] if track_ids is not None else None
    reason = str(p["reason"]) if p.get("reason") is not None else None
    extra = p.get("extra_at_times")
    result = TimelineService(ws).split_at_time(
        float(p["at_time"]),
        tids,
        propose=mode is StructuralMutationMode.PROPOSE,
        reason=reason,
        author=p.get("_author"),
        extra_at_times=[float(t) for t in extra] if extra else None,
    )
    return result.model_dump()


def delete_clip(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync.policy import (
        StructuralMutationMode,
        structural_mode_from_payload,
    )

    structural = structural_mode_from_payload(p)
    clip_ids = p.get("clip_ids")
    if clip_ids is None and p.get("clip_id") is not None:
        clip_ids = [p["clip_id"]]
    if not clip_ids:
        raise CodedValueError("clip_id or clip_ids required", code="clip_ids_required")
    reason = str(p["reason"]) if p.get("reason") is not None else None
    result = TimelineService(ws).delete_clips(
        [str(c) for c in clip_ids],
        mode=EditMode(p["mode"]),
        propose=structural is StructuralMutationMode.PROPOSE,
        reason=reason,
        author=p.get("_author"),
        application_intent=CutIntent(p.get("_boundary_intent", CutIntent.PROGRAMMATIC)),
    )
    return result.model_dump()


def duplicate_segment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .duplicate_segment(
            float(p["source_start"]),
            float(p["source_end"]),
            float(p["insert_at"]),
        )
        .model_dump()
    )


def move_segment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .move_segment(
            float(p["source_start"]),
            float(p["source_end"]),
            float(p["insert_at"]),
        )
        .model_dump()
    )


def insert_segment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    version = p.get("version")
    at = p["at"]
    inserted = insert_saved_segment(
        ws,
        str(p["segment_id"]),
        at if isinstance(at, str) else float(at),
        version=None if version is None else int(version),
        placement=p.get("placement", "ripple"),
        expected_revision=p.get("expected_revision"),
    )
    return inserted.journal()


def update_segment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    clip_id, version = str(p["clip_id"]), int(p["version"])
    expected = str(p["expected_revision"])
    return ws.mutate(
        "before update segment",
        "after update segment",
        lambda project: update_saved_segment(project, clip_id, version, expected_revision=expected),
        operation="update_segment",
        params={"clip_id": clip_id, "version": version},
    ).model_dump()


def insert_gap(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .insert_gap(float(p["at_time"]), float(p.get("duration_sec", 1.0)))
        .model_dump()
    )


def fill_room_tone(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    start, end = p.get("start_sec"), p.get("end_sec")
    return (
        TimelineService(ws)
        .fill_room_tone(
            track_id=p.get("track_id"),
            speaker=p.get("speaker"),
            within=(float(start), float(end)) if start is not None and end is not None else None,
        )
        .model_dump()
    )


def extract_room_tone_bed(ws: ProjectWorkspace, p: dict[str, Any]) -> RoomToneBedReply:
    return RoomToneBedService(ws).extract_room_tone_bed(track_id=p["track_id"])


def clear_extracted_room_tone_bed(ws: ProjectWorkspace, p: dict[str, Any]) -> RoomToneBedReply:
    return RoomToneBedService(ws).clear_extracted_room_tone_bed(track_id=p["track_id"])


def replace_room_tone_bed(ws: ProjectWorkspace, p: dict[str, Any]) -> RoomToneBedReply:
    return RoomToneBedService(ws).replace_room_tone_bed(
        session_id=p["session_id"],
        participant_id=p["participant_id"],
        track_id=p.get("track_id"),
    )


def keep_room_tone_bed(ws: ProjectWorkspace, p: dict[str, Any]) -> RoomToneBedReply:
    return RoomToneBedService(ws).keep_room_tone_bed(
        session_id=p["session_id"], participant_id=p["participant_id"]
    )


def apply_auto_edits(ws: ProjectWorkspace, p: dict[str, Any]) -> ApplyAutoEditsResult:
    return {"operation": "apply_auto_edits", "applied_count": EditService(ws).apply_auto()}


def propose_tighten(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        EditService(ws)
        .propose_tighten_unchecked(edit_mode=p.get("edit_mode"), intensity=p.get("intensity"))
        .to_payload()
    )


def apply_edit_plan(ws: ProjectWorkspace, p: dict[str, Any]) -> ApplyEditPlanResult:
    review_required = p.get("review_required") is not False
    rows = EditService(ws).apply_plan(
        p["edits"],
        review_required=review_required,
        use_inaudible_opt=p["use_inaudible_opt"],
        leave_held_pending=apply_now(p),
    )
    staged = staged_reply(ws, rows)
    return {
        "operation": "apply_edit_plan",
        "entries_added": len(staged["edit_ids"]),
        **staged,
        "review_required": review_required,
        "use_inaudible_opt": p["use_inaudible_opt"],
    }


def shorten_word_gaps(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    current = active_override()
    override = (
        nullcontext()
        if is_guest_author(p.get("_author")) or (current is not None and current.surface == "cli")
        else mcp_host_override(enabled=p["override_audio_checks"])
    )
    with override:
        return (
            TimelineService(ws)
            .shorten_word_gaps(p["max_gap_sec"], use_inaudible_opt=p["use_inaudible_opt"])
            .model_dump(mode="json")
        )


def strip_silence(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        AnalysisService(ws)
        .strip_silence(
            track_id=p.get("track_id"),
            speaker=p.get("speaker"),
            over_voice_floor_db=p["over_voice_floor_db"],
            min_duration_sec=p["min_duration_sec"],
        )
        .model_dump()
    )


def fade_joins(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .fade_joins(track_id=p.get("track_id"), speaker=p.get("speaker"), fade_ms=p.get("fade_ms"))
        .model_dump()
    )


def crossfade_joins(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .crossfade_joins(
            track_id=p.get("track_id"), speaker=p.get("speaker"), fade_ms=p.get("fade_ms")
        )
        .model_dump()
    )


def move_by_text(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .move_by_text(
            str(p["source_query"]),
            str(p["destination_query"]),
            str(p.get("position", "after")),
            at=(p.get("source_at"), p.get("destination_at")),
        )
        .model_dump()
    )


def move_clips(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    raw = p.get("clips") or []
    if not isinstance(raw, list):
        raise CodedValueError("clips must be a list", code="clips_not_list")
    clips = [dict(x) if not isinstance(x, dict) else x for x in raw]
    return TimelineService(ws).move_clips(clips, p.get("times_head_id")).model_dump()


def paste_segment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    extracts = p.get("extracts") or []
    if not isinstance(extracts, list):
        raise CodedValueError("extracts must be a list", code="extracts_not_list")
    return (
        TimelineService(ws)
        .paste_segment(
            float(p["insert_at"]),
            float(p["duration"]),
            [dict(x) for x in extracts],
            mode=EditMode(p["mode"]),
            levels=CopiedLevels.model_validate(p["levels"]) if p.get("levels") else None,
        )
        .model_dump()
    )


def cut_range(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    """Cut a timeline range (clipboard cut) in the payload's edit mode. Apply-only."""
    return (
        EditService(ws)
        .cut_range(
            float(p["start"]),
            float(p["end"]),
            mode=EditMode(p["mode"]),
            track_ids=[str(t) for t in p.get("track_ids") or []],
            use_inaudible_opt=p.get("use_inaudible_opt"),
            application_intent=CutIntent(p.get("_boundary_intent", CutIntent.PROGRAMMATIC)),
        )
        .model_dump()
    )


def ripple_delete_text(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        EditService(ws)
        .ripple_delete_text(
            p["query"], at=p.get("at"), use_inaudible_opt=p.get("use_inaudible_opt")
        )
        .model_dump()
    )


def edit_selected_range(ws: ProjectWorkspace, p: dict[str, Any]) -> RangeEditResult:
    from podcast_mcp.models.editorial import ExactRangeTarget

    return EditService(ws).edit_selected_range(
        [ExactRangeTarget.model_validate(t) for t in p["targets"]],
        "mute_words" if p.get("words") else p["action"],
        mode=EditMode(p.get("mode", EditMode.GAP)),
        propose=p.get("_range_policy") != "apply",
        reason=p.get("_range_reason", "agent:range"),
        action_id=p["_action_id"],
        author=p.get("_author"),
        boundary_intent=CutIntent(p.get("_boundary_intent", CutIntent.PROGRAMMATIC)),
    )

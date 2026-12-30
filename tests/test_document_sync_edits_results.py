from __future__ import annotations

import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

import test_service_result_types as guard
from pending_baseline import pending_baseline
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation
from podcast_mcp.edits.range_edits import RangeEditResult
from podcast_mcp.models import (
    Clip,
    CutIntent,
    CutSpeech,
    CutSpeechTrack,
    EditDecision,
    EditDecisionType,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import document_sync as document_sync_facade
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    ReconcileTranscriptPreview,
    ReconcileTranscriptResult,
    RoomToneBedReply,
    SuppressBleedApplied,
    SuppressLowAudibilityResult,
)
from podcast_mcp.services.document_sync import (
    ApplyAutoEditsResult,
    ApplyEditPlanResult,
    ApproveEditsConfirmationResult,
    ApproveEditsCountResult,
    ApproveEditsReportResult,
    ApproveEditsResult,
    HeldEditSummary,
    RejectEditsResult,
    StageCutResult,
    StageIndexedCutResult,
    StageTextMatchCutResult,
    UpdatePendingEditResult,
)
from podcast_mcp.services.document_sync import edit_handler_results as results_mod
from podcast_mcp.services.document_sync.handlers import edits as edits_mod


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def _build_edit_project(minimal_project: Path, ten_second_silence_wav: Path) -> Path:
    project = load_project(minimal_project)
    raw_wav = Path(project.workspace_dir) / "raw" / "host.wav"
    raw_wav.write_bytes(ten_second_silence_wav.read_bytes())
    project.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=str(raw_wav), duration_sec=10.0),
        )
    ]
    project.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            speaker="Host",
            words=[
                TranscriptWord(text="hello", start=0.2, end=0.6),
                TranscriptWord(text="um", start=1.0, end=1.4, confidence=0.1),
                TranscriptWord(text="world", start=2.0, end=2.5),
                TranscriptWord(text="again", start=3.0, end=3.5),
            ],
        )
    ]
    project.edit_decisions = [
        EditDecision(
            id="e-auto",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=4.5,
            end=4.7,
            reason="filler:um",
            review_required=False,
        ),
        EditDecision(
            id="e-reject",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=4.8,
            end=5.0,
            reason="nl:range",
            review_required=True,
        ),
        EditDecision(
            id="e-update",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=5.1,
            end=5.4,
            reason="nl:range",
            review_required=True,
            applied=False,
        ),
    ]
    return save_project(project)


def test_public_edit_handler_result_types_exported_from_document_sync_facade() -> None:
    exported = (
        ("ApplyAutoEditsResult", ApplyAutoEditsResult),
        ("ApplyEditPlanResult", ApplyEditPlanResult),
        ("ApproveEditsConfirmationResult", ApproveEditsConfirmationResult),
        ("ApproveEditsCountResult", ApproveEditsCountResult),
        ("ApproveEditsReportResult", ApproveEditsReportResult),
        ("HeldEditSummary", HeldEditSummary),
        ("RejectEditsResult", RejectEditsResult),
        ("StageCutResult", StageCutResult),
        ("StageTextMatchCutResult", StageTextMatchCutResult),
        ("UpdatePendingEditResult", UpdatePendingEditResult),
    )
    for name, cls in exported:
        assert name in document_sync_facade.__all__
        assert document_sync_facade._MODULE_BY_NAME[name] == "edit_handler_results"
        assert getattr(document_sync_facade, name) is cls
        assert getattr(results_mod, name) is cls

    assert "ApproveEditsResult" in document_sync_facade.__all__
    assert document_sync_facade._MODULE_BY_NAME["ApproveEditsResult"] == "edit_handler_results"
    assert document_sync_facade.ApproveEditsResult == ApproveEditsResult
    assert results_mod.ApproveEditsResult == ApproveEditsResult


def test_no_bare_dict_returns_remain_in_document_sync_edits() -> None:
    counts = guard._counts()
    assert "document_sync/handlers/edits.py" not in counts
    assert "document_sync/edit_handler_results.py" not in counts


def test_typeddict_required_and_optional_keys() -> None:
    assert HeldEditSummary.__required_keys__ == frozenset({"id", "label", "reason"})
    assert HeldEditSummary.__optional_keys__ == frozenset({"code"})

    assert ApproveEditsCountResult.__required_keys__ == frozenset({"count"})
    assert ApproveEditsCountResult.__optional_keys__ == frozenset({"dropped_chapter_titles"})

    assert ApproveEditsConfirmationResult.__required_keys__ == frozenset(
        {"operation", "unchanged", "needs_confirmation", "apply_anyway"}
    )
    assert ApproveEditsConfirmationResult.__optional_keys__ == frozenset({"unknown_ids"})

    assert ApproveEditsReportResult.__required_keys__ == frozenset(
        {"count", "held", "unknown_ids", "approved_ids"}
    )
    assert ApproveEditsReportResult.__optional_keys__ == frozenset(
        {"needs_confirmation", "confirm_ids", "dropped_chapter_titles"}
    )

    assert RejectEditsResult.__required_keys__ == frozenset({"count", "unknown_ids"})
    assert RejectEditsResult.__optional_keys__ == frozenset()

    assert UpdatePendingEditResult.__required_keys__ == frozenset({"edit"})
    assert UpdatePendingEditResult.__optional_keys__ == frozenset()

    assert StageCutResult.__required_keys__ == frozenset({"status", "edit_ids"})
    assert StageCutResult.__optional_keys__ == frozenset()

    assert StageTextMatchCutResult.__required_keys__ == frozenset({"edits"})
    assert StageTextMatchCutResult.__optional_keys__ == frozenset(
        {"unchanged", "status", "edit_ids"}
    )

    assert ApplyAutoEditsResult.__required_keys__ == frozenset({"operation", "applied_count"})
    assert ApplyAutoEditsResult.__optional_keys__ == frozenset()

    assert ApplyEditPlanResult.__required_keys__ == frozenset(
        {"operation", "entries_added", "status", "edit_ids", "review_required", "use_inaudible_opt"}
    )
    assert ApplyEditPlanResult.__optional_keys__ == frozenset()


def test_document_sync_edits_runtime_type_hints() -> None:
    assert typing.get_type_hints(edits_mod.approve_edits)["return"] == ApproveEditsResult
    assert typing.get_type_hints(edits_mod.reject_edits)["return"] is RejectEditsResult
    assert typing.get_type_hints(edits_mod.update_pending_edit)["return"] is UpdatePendingEditResult
    assert typing.get_type_hints(edits_mod.stage_time_range_cut)["return"] is StageCutResult
    assert (
        typing.get_type_hints(edits_mod.stage_text_match_cut)["return"] is StageTextMatchCutResult
    )
    assert typing.get_type_hints(edits_mod.stage_utterance_cut)["return"] is StageIndexedCutResult
    assert typing.get_type_hints(edits_mod.stage_words_cut)["return"] is StageIndexedCutResult
    assert typing.get_type_hints(edits_mod.apply_auto_edits)["return"] is ApplyAutoEditsResult
    assert typing.get_type_hints(edits_mod.apply_edit_plan)["return"] is ApplyEditPlanResult

    assert typing.get_type_hints(edits_mod.reconcile_transcript)["return"] == (
        ReconcileTranscriptPreview | ReconcileTranscriptResult
    )
    assert typing.get_type_hints(edits_mod.edit_selected_range)["return"] is RangeEditResult
    assert typing.get_type_hints(edits_mod.suppress_bleed)["return"] is SuppressBleedApplied
    assert (
        typing.get_type_hints(edits_mod.suppress_low_audibility)["return"]
        is SuppressLowAudibilityResult
    )
    assert typing.get_type_hints(edits_mod.extract_room_tone_bed)["return"] is RoomToneBedReply
    assert (
        typing.get_type_hints(edits_mod.clear_extracted_room_tone_bed)["return"] is RoomToneBedReply
    )

    mapping_handlers = (
        edits_mod.apply_suggested_actions,
        edits_mod.restore_applied_edit,
        edits_mod.restore_clip_bleed,
        edits_mod.set_clip_fade,
        edits_mod.set_clip_gain,
        edits_mod.set_join_fade_limit,
        edits_mod.set_clips_gain,
        edits_mod.set_clip_auto_reduction,
        edits_mod.set_clips_fade,
        edits_mod.trim_clip_edge,
        edits_mod.roll_clip_join,
        edits_mod.set_join_mode,
        edits_mod.set_clip_join,
        edits_mod.apply_fade_recommendations,
        edits_mod.apply_fade_recommendation_list,
        edits_mod.add_effect,
        edits_mod.remove_effect,
        edits_mod.set_effect_bypass,
        edits_mod.split_at_time,
        edits_mod.delete_clip,
        edits_mod.duplicate_segment,
        edits_mod.move_segment,
        edits_mod.insert_segment,
        edits_mod.insert_gap,
        edits_mod.fill_room_tone,
        edits_mod.propose_tighten,
        edits_mod.shorten_word_gaps,
        edits_mod.strip_silence,
        edits_mod.fade_joins,
        edits_mod.crossfade_joins,
        edits_mod.move_by_text,
        edits_mod.move_clips,
        edits_mod.paste_segment,
        edits_mod.cut_range,
        edits_mod.ripple_delete_text,
    )
    for fn in mapping_handlers:
        assert typing.get_type_hints(fn)["return"] == Mapping[str, Any], fn.__name__


def test_edit_handler_typeddicts_strict_validation_and_runtime_wire_parity(
    minimal_project: Path, ten_second_silence_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path = _build_edit_project(minimal_project, ten_second_silence_wav)
    ws = ProjectWorkspace.open(project_path)

    with write_grant(WriteGrantKind.DISPATCHER):
        staged_range = edits_mod.stage_time_range_cut(
            ws, {"track_id": "host", "start": 3.6, "end": 3.8, "use_inaudible_opt": False}
        )
        assert type(staged_range) is dict
        _strict_validate(StageCutResult, staged_range)

        staged_utt = edits_mod.stage_utterance_cut(
            ws, {"utterance_index": 0, "use_inaudible_opt": False}
        )
        assert type(staged_utt) is dict
        _strict_validate(StageIndexedCutResult, staged_utt)

        staged_words = edits_mod.stage_words_cut(
            ws,
            {
                "track_id": "host",
                "start_word_index": 3,
                "end_word_index": 3,
                "use_inaudible_opt": False,
            },
        )
        assert type(staged_words) is dict
        _strict_validate(StageIndexedCutResult, staged_words)

        staged_text_hit = edits_mod.stage_text_match_cut(
            ws, {"query": "um", "track_id": "host", "use_inaudible_opt": False}
        )
        assert type(staged_text_hit) is dict
        assert "unchanged" not in staged_text_hit
        _strict_validate(StageTextMatchCutResult, staged_text_hit)

        staged_text_miss = edits_mod.stage_text_match_cut(
            ws, {"query": "notpresent", "track_id": "host", "use_inaudible_opt": False}
        )
        assert staged_text_miss == {"edits": [], "unchanged": True}
        _strict_validate(StageTextMatchCutResult, staged_text_miss)

        auto_res = edits_mod.apply_auto_edits(ws, {})
        assert type(auto_res) is dict
        _strict_validate(ApplyAutoEditsResult, auto_res)

        rejected = edits_mod.reject_edits(ws, {"ids": ["e-reject"]})
        assert type(rejected) is dict
        _strict_validate(RejectEditsResult, rejected)

        updated = edits_mod.update_pending_edit(
            ws,
            {
                "id": "e-update",
                "start": 5.15,
                "end": 5.35,
                "snap": False,
                "expected": pending_baseline(ws.project, "e-update"),
            },
        )
        assert type(updated) is dict
        _strict_validate(UpdatePendingEditResult, updated)

        plan_res = edits_mod.apply_edit_plan(
            ws,
            {
                "edits": [{"track_id": "host", "start": 6.0, "end": 6.2, "reason": "plan"}],
                "review_required": True,
                "use_inaudible_opt": False,
            },
        )
        assert type(plan_res) is dict
        _strict_validate(ApplyEditPlanResult, plan_res)

        pending_ids = [e.id for e in load_project(project_path).edit_decisions]
        assert len(pending_ids) >= 3
        approved_count = edits_mod.approve_edits(
            ws, {"ids": [pending_ids[0]], "_boundary_intent": CutIntent.HUMAN_BOUNDARIES.value}
        )
        assert type(approved_count) is dict
        _strict_validate(ApproveEditsCountResult, approved_count)
        _strict_validate(ApproveEditsResult, approved_count)

        unsure_edit_id = staged_text_hit["edits"][0]["id"]
        approved_report = edits_mod.approve_edits(
            ws,
            {
                "ids": [pending_ids[1], unsure_edit_id, "missing-id"],
                "hold_blocked": True,
                "skip_unsure": True,
                "_boundary_intent": CutIntent.HUMAN_BOUNDARIES.value,
            },
        )
        assert type(approved_report) is dict
        assert approved_report["unknown_ids"] == ["missing-id"]
        assert approved_report["held"]
        _strict_validate(ApproveEditsReportResult, approved_report)
        _strict_validate(ApproveEditsResult, approved_report)

    confirmation = CutSpeechConfirmation(
        message="Would cut guest speech",
        speech=CutSpeech(
            spans=[RangeInterval(start=1.0, end=2.0)],
            tracks=[CutSpeechTrack(track_id="guest", speaker="Guest")],
        ),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.document.EditService.approve",
        lambda *_args, **_kwargs: confirmation,
    )
    confirm_plain = edits_mod.approve_edits(ws, {"ids": ["x"]})
    _strict_validate(ApproveEditsConfirmationResult, confirm_plain)
    _strict_validate(ApproveEditsResult, confirm_plain)
    assert "unknown_ids" not in confirm_plain

    confirm_report = edits_mod.approve_edits(ws, {"ids": ["x"], "hold_blocked": True})
    _strict_validate(ApproveEditsConfirmationResult, confirm_report)
    _strict_validate(ApproveEditsResult, confirm_report)
    assert confirm_report["unknown_ids"] == ["x"]


def test_edit_handler_typeddicts_reject_extra_and_invalid_fields() -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(StageCutResult).validate_python({"unexpected": 1}, strict=True, extra="forbid")
    with pytest.raises(ValidationError):
        TypeAdapter(StageTextMatchCutResult).validate_python(
            {"edits": [], "unchanged": False}, strict=True, extra="forbid"
        )
    with pytest.raises(ValidationError):
        TypeAdapter(ApplyAutoEditsResult).validate_python(
            {"operation": "wrong", "applied_count": 1}, strict=True, extra="forbid"
        )
    with pytest.raises(ValidationError):
        TypeAdapter(ApproveEditsReportResult).validate_python(
            {
                "count": 0,
                "held": [{"id": "e1", "label": "um", "reason": "peer_speech", "extra": True}],
                "unknown_ids": [],
                "approved_ids": [],
            },
            strict=True,
            extra="forbid",
        )

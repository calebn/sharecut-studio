"""Tests for #1811 typed results in services/collaboration/guest_*.py."""

from __future__ import annotations

import ast
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter
from tests.test_service_result_types import _is_dict

from guest_helpers import seed_transcript_project
from podcast_mcp.edits.review_gate import ShareSource
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EditDecision,
    MediaAsset,
    SocialClipCandidate,
    SpeakerSplit,
    SpeakerTurnRecord,
    Track,
    TrackRole,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import collaboration as collaboration_facade
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    GuestEditImpactResult,
    GuestEditImpactView,
    GuestEditSegment,
    GuestExportFileEntry,
    GuestExportTranscriptView,
    GuestJobEnvelope,
    GuestLaneMuteRegion,
    GuestMarkdownView,
    GuestMoveLaneSpanResult,
    GuestRefineView,
    GuestSocialClipCandidate,
    GuestSocialClipsView,
    GuestTranscriptPreviewTurn,
    GuestVocabularyView,
    guest_cancel_job,
    guest_edit_impact_view,
    guest_export_transcript,
    guest_insight_ops,
    guest_job_status_view,
    guest_move_lane_span,
    guest_only_keys,
    guest_project_ops,
    guest_projected_job,
    guest_refine_done,
    guest_refine_status,
    guest_refine_waive,
    guest_replacement_preview,
    guest_save_vocabulary,
    guest_social_clip_view,
    guest_start_export,
    guest_start_pipeline_run,
    guest_start_speaker_split,
    guest_transcript_ops,
    guest_vocabulary,
    guest_word_timing_context,
)
from podcast_mcp.services.collaboration import guest_results as results_mod
from podcast_mcp.services.collaboration.guest_progress import guest_progress_payload
from podcast_mcp.services.jobs import GUEST_EXPORT_KINDS, GUEST_PIPELINE_KINDS, GuestJobsStatus
from podcast_mcp.util.progress import ProgressEvent


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_guest_result_types_exported_from_collaboration_facade() -> None:
    exported = (
        ("GuestEditImpactResult", GuestEditImpactResult),
        ("GuestEditImpactView", GuestEditImpactView),
        ("GuestEditSegment", GuestEditSegment),
        ("GuestExportFileEntry", GuestExportFileEntry),
        ("GuestExportTranscriptView", GuestExportTranscriptView),
        ("GuestJobEnvelope", GuestJobEnvelope),
        ("GuestLaneMuteRegion", GuestLaneMuteRegion),
        ("GuestMarkdownView", GuestMarkdownView),
        ("GuestMoveLaneSpanResult", GuestMoveLaneSpanResult),
        ("GuestRefineView", GuestRefineView),
        ("GuestSocialClipCandidate", GuestSocialClipCandidate),
        ("GuestSocialClipsView", GuestSocialClipsView),
        ("GuestTranscriptPreviewTurn", GuestTranscriptPreviewTurn),
        ("GuestVocabularyView", GuestVocabularyView),
    )
    for name, cls in exported:
        assert getattr(collaboration_facade, name) is cls
        assert getattr(results_mod, name) is cls


def test_guest_modules_have_zero_bare_dict_returns() -> None:
    collab_dir = Path(results_mod.__file__).resolve().parent
    bare_dicts: list[str] = []
    for filename in (
        "guest_insight_ops.py",
        "guest_progress.py",
        "guest_project_ops.py",
        "guest_transcript_ops.py",
    ):
        tree = ast.parse((collab_dir / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _is_dict(node.returns):
                bare_dicts.append(f"{filename}:{node.lineno}:{node.name}")
    assert bare_dicts == []


def test_guest_result_typeddict_required_and_optional_keys() -> None:
    assert GuestEditSegment.__required_keys__ == frozenset(
        {"id", "track_id", "start", "end", "duration_sec", "reason", "applied", "review_required"}
    )
    assert GuestEditSegment.__optional_keys__ == frozenset()

    assert GuestMarkdownView.__required_keys__ == frozenset({"markdown"})
    assert GuestMarkdownView.__optional_keys__ == frozenset()

    assert GuestEditImpactView.__required_keys__ == frozenset(
        {
            "total_removed_sec",
            "by_track_sec",
            "applied_count",
            "pending_review_count",
            "clip_count",
            "gap_count",
            "timeline_duration_sec",
            "segments",
            "segments_total",
        }
    )
    assert GuestEditImpactView.__optional_keys__ == frozenset()

    assert GuestSocialClipCandidate.__required_keys__ == frozenset(
        {
            "id",
            "track_id",
            "start",
            "end",
            "score",
            "reasons",
            "title_suggestion",
            "caption_suggestion",
            "transcript_excerpt",
            "speaker",
            "review_required",
            "approved",
            "exported",
        }
    )
    assert GuestSocialClipCandidate.__optional_keys__ == frozenset()

    assert GuestSocialClipsView.__required_keys__ == frozenset({"clips", "total"})
    assert GuestSocialClipsView.__optional_keys__ == frozenset()

    assert GuestJobEnvelope.__required_keys__ == frozenset({"job"})
    assert GuestJobEnvelope.__optional_keys__ == frozenset()

    assert GuestLaneMuteRegion.__required_keys__ == frozenset(
        {"start_s", "end_s", "fade_out_ms", "fade_in_ms"}
    )
    assert GuestLaneMuteRegion.__optional_keys__ == frozenset()

    assert GuestMoveLaneSpanResult.__required_keys__ == frozenset(
        {
            "from_lane",
            "to_lane",
            "source_start",
            "source_end",
            "mute_region",
            "words_moved",
            "history_head_id",
        }
    )
    assert GuestMoveLaneSpanResult.__optional_keys__ == frozenset()

    assert GuestVocabularyView.__required_keys__ == frozenset(
        {"terms", "guest_names", "prompt_limit", "revision", "needs_retranscription"}
    )
    assert GuestVocabularyView.__optional_keys__ == frozenset()

    assert GuestRefineView.__required_keys__ == frozenset(
        {
            "status",
            "clear",
            "stale",
            "mode",
            "fingerprint",
            "source",
            "notes",
            "updated_at",
            "hint",
            "low_confidence_words",
            "low_confidence_threshold",
        }
    )
    assert GuestRefineView.__optional_keys__ == frozenset()

    assert GuestTranscriptPreviewTurn.__required_keys__ == frozenset(
        {"speaker", "start_sec", "text"}
    )
    assert GuestTranscriptPreviewTurn.__optional_keys__ == frozenset()

    assert GuestExportFileEntry.__required_keys__ == frozenset(
        {"format", "name", "bytes", "language", "written", "current"}
    )
    assert GuestExportFileEntry.__optional_keys__ == frozenset()

    assert GuestExportTranscriptView.__required_keys__ == frozenset(
        {"language", "turns", "duration_sec", "preview", "cue_sample", "files", "text"}
    )
    assert GuestExportTranscriptView.__optional_keys__ == frozenset()


def test_guest_ops_runtime_type_hints() -> None:
    assert typing.get_type_hints(guest_insight_ops._segment)["return"] is GuestEditSegment
    assert typing.get_type_hints(guest_insight_ops._by_track)["return"] == Mapping[str, float]
    assert typing.get_type_hints(guest_edit_impact_view)["return"] == GuestEditImpactResult
    assert typing.get_type_hints(guest_social_clip_view)["return"] is GuestSocialClipsView

    assert typing.get_type_hints(guest_progress_payload)["return"] == Mapping[str, Any]

    assert typing.get_type_hints(guest_only_keys)["return"] == Mapping[str, Any]
    for fn in (
        guest_projected_job,
        guest_cancel_job,
        guest_start_pipeline_run,
        guest_start_export,
        guest_start_speaker_split,
    ):
        assert typing.get_type_hints(fn)["return"] is GuestJobEnvelope
    assert typing.get_type_hints(guest_job_status_view)["return"] is GuestJobsStatus
    assert typing.get_type_hints(guest_move_lane_span)["return"] is GuestMoveLaneSpanResult

    for fn in (
        guest_transcript_ops._refine_view,
        guest_refine_status,
        guest_refine_done,
        guest_refine_waive,
    ):
        assert typing.get_type_hints(fn)["return"] is GuestRefineView
    assert typing.get_type_hints(guest_vocabulary)["return"] is GuestVocabularyView
    assert typing.get_type_hints(guest_save_vocabulary)["return"] is GuestVocabularyView
    assert typing.get_type_hints(guest_replacement_preview)["return"] == Mapping[str, Any]
    assert typing.get_type_hints(guest_word_timing_context)["return"] == Mapping[str, Any]
    assert typing.get_type_hints(guest_export_transcript)["return"] is GuestExportTranscriptView


def test_guest_insight_and_progress_wire_parity(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = [Track(id="room", label="Room", role=TrackRole.DIALOGUE)]
    ws.project.clips = [
        Clip(id="clip_room", track_id="room", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    ws.project.edit_decisions = [
        EditDecision(id="cut1", track_id="room", start=1.0, end=2.0, reason="filler:um"),
        EditDecision(
            id="cut2",
            track_id="room",
            start=4.0,
            end=5.0,
            reason=None,
            applied=False,
            review_required=True,
        ),
    ]
    ws.project.editorial.edit_log = [
        AppliedEditRecord(
            id="log1",
            applied_at="2026-01-01T00:00:00Z",
            operation="ripple_delete",
            track_ids=["room"],
            timeline_start=6.0,
            timeline_end=6.5,
            reason="/opt/host/secret.wav",
        )
    ]
    ws.project.social_clip_candidates = [
        SocialClipCandidate(
            id="sc1",
            track_id="room",
            start=1.0,
            end=5.0,
            score=0.9,
            reasons=["hook", "/opt/host/secret.wav"],
            title_suggestion="Great moment",
            exported_path="/opt/host/exports/sc1.mp4",
        )
    ]
    save_project(ws.project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    impact_json = guest_edit_impact_view(ws, markdown=False)
    assert type(impact_json) is dict
    _strict_validate(GuestEditImpactView, impact_json)
    _strict_validate(GuestEditImpactResult, impact_json)

    impact_md = guest_edit_impact_view(ws, markdown=True)
    assert type(impact_md) is dict
    assert list(impact_md) == ["markdown"]
    _strict_validate(GuestMarkdownView, impact_md)
    _strict_validate(GuestEditImpactResult, impact_md)

    clips_view = guest_social_clip_view(ws, approved=None, review_required=None)
    assert type(clips_view) is dict
    assert list(clips_view) == ["clips", "total"]
    _strict_validate(GuestSocialClipsView, clips_view)

    progress_view = guest_progress_payload(
        ProgressEvent(
            kind="update",
            task_id="guest_export",
            label="Export",
            current=1,
            total=2,
            elapsed_sec=0.25,
            message="Exporting",
        )
    )
    assert type(progress_view) is dict
    assert progress_view["plane"] == "progress"
    assert progress_view["status"] == "running"


def test_guest_project_ops_wire_parity(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    wav = ws.project.raw_dir() / "room.wav"
    wav.write_bytes(sample_wav.read_bytes())
    ws.project.tracks = [
        Track(
            id="room",
            label="Room",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/room.wav", duration_sec=5.0),
        ),
        Track(
            id="room_ana",
            label="Ana",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/room.wav", duration_sec=5.0),
        ),
    ]
    ws.project.clips = [
        Clip(id="c_room", track_id="room", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(
            id="c_ana",
            track_id="room_ana",
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
        ),
    ]
    ws.project.editorial.speaker_splits = [
        SpeakerSplit(
            id="split-1",
            media_path="raw/room.wav",
            lanes=["room", "room_ana"],
            crosstalk_mode="owner",
            turns=[SpeakerTurnRecord(start_s=0.0, end_s=5.0, speakers=["room"], confidence=0.9)],
            backend="stub",
            method="cluster",
        )
    ]
    save_project(ws.project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    class FakeJob:
        def __init__(self, job_id: str, kind: str, status: str = "running") -> None:
            self.id = job_id
            self.kind = kind
            self.project_path = str(ws.path)
            self.status = status
            self.error = None
            self.share_id = None

        def snapshot(self) -> dict[str, Any]:
            return {
                "id": self.id,
                "kind": self.kind,
                "project_path": self.project_path,
                "status": self.status,
                "current": 0,
                "total": 1,
                "message": "working" if self.status == "running" else None,
                "error": None,
            }

    class FakeJobs:
        def __init__(self) -> None:
            self._job = FakeJob("job-1", "export")
            self._pipe = FakeJob("job-2", "pipeline")
            self._split = FakeJob("job-3", "split_speakers")
            self._by_id = {j.id: j for j in (self._job, self._pipe, self._split)}

        def get_job(self, job_id: str) -> FakeJob | None:
            return self._by_id.get(job_id)

        def status(self) -> dict[str, Any]:
            return {"jobs": [j.snapshot() for j in self._by_id.values()]}

        def cancel(self, job_id: str) -> FakeJob | None:
            job = self._by_id.get(job_id)
            if job is not None:
                job.status = "cancelled"
            return job

        def start(self, *_args: Any, **_kwargs: Any) -> FakeJob:
            return self._pipe

        def start_export(self, *_args: Any, **_kwargs: Any) -> FakeJob:
            return self._job

        def start_split_speakers(self, *_args: Any, **_kwargs: Any) -> FakeJob:
            return self._split

    jobs: Any = FakeJobs()
    projected = guest_projected_job(jobs._job, ws, GUEST_EXPORT_KINDS)
    assert type(projected) is dict
    _strict_validate(GuestJobEnvelope, projected)

    started_export = guest_start_export(jobs, ws, "share:s1", None)
    _strict_validate(GuestJobEnvelope, started_export)

    started_split = guest_start_speaker_split(
        jobs,
        ws,
        "share:s1",
        track_id="room",
        speaker_count=2,
        names=["Room", "Ana"],
        enrollment=None,
    )
    _strict_validate(GuestJobEnvelope, started_split)

    monkeypatch.setattr(guest_project_ops, "ensure_whisper_cached_for_run", lambda **_kwargs: None)
    monkeypatch.setattr(
        guest_project_ops, "ensure_word_aligner_for_run", lambda *_args, **_kwargs: None
    )
    started_pipeline = guest_start_pipeline_run(
        jobs,
        ws,
        from_step=None,
        only_step=None,
        skip_steps=None,
        force_transcribe=False,
        retime_words=False,
    )
    _strict_validate(GuestJobEnvelope, started_pipeline)

    status_view = guest_job_status_view(jobs, ws, GUEST_PIPELINE_KINDS)
    assert type(status_view) is dict
    _strict_validate(GuestJobsStatus, status_view)

    cancelled = guest_cancel_job(jobs, ws, jobs._job, GUEST_EXPORT_KINDS)
    _strict_validate(GuestJobEnvelope, cancelled)

    moved = guest_move_lane_span(
        ws,
        "share:s1",
        from_lane="room",
        to_lane="room_ana",
        timeline_start=0.5,
        timeline_end=1.5,
    )
    assert type(moved) is dict
    assert list(moved) == list(guest_project_ops.GUEST_MOVE_LANE_SPAN_KEYS)
    _strict_validate(GuestMoveLaneSpanResult, moved)


def test_guest_transcript_ops_wire_parity(minimal_project: Path, sample_wav: Path) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = seed_transcript_project(minimal_project, sample_wav, with_take=True)

    vocab_before = guest_vocabulary(ws)
    assert type(vocab_before) is dict
    assert list(vocab_before) == list(guest_transcript_ops.GUEST_VOCABULARY_KEYS)
    _strict_validate(GuestVocabularyView, vocab_before)

    vocab_saved = guest_save_vocabulary(
        ws,
        "share:s1",
        terms=["Sharecut"],
        guest_names=["Ana"],
        base_revision=vocab_before["revision"],
    )
    assert type(vocab_saved) is dict
    _strict_validate(GuestVocabularyView, vocab_saved)

    refine_status = guest_refine_status(ws)
    assert type(refine_status) is dict
    assert list(refine_status) == list(guest_transcript_ops.GUEST_REFINE_KEYS)
    _strict_validate(GuestRefineView, refine_status)

    refine_waived = guest_refine_waive(ws, ShareSource("share:s1"), reason="Cut anyway")
    assert type(refine_waived) is dict
    assert refine_waived["source"] == "guest"
    _strict_validate(GuestRefineView, refine_waived)

    refine_done = guest_refine_done(
        ws,
        ShareSource("share:s1"),
        notes="Checked",
        expected_fingerprint=refine_waived["fingerprint"],
    )
    assert type(refine_done) is dict
    assert refine_done["source"] == "guest"
    assert refine_done["notes"] == ""
    _strict_validate(GuestRefineView, refine_done)

    preview = guest_replacement_preview(ws, search="there", replacement="here", match_case=False)
    assert type(preview) is dict
    assert preview["count"] == 1

    timing = guest_word_timing_context(
        ws,
        target={"track_id": "host", "source_id": None, "word_index": 1},
        expected_text="there",
        expected_start=0.5,
        expected_end=0.9,
    )
    assert type(timing) is dict
    assert timing["target"]["word_index"] == 1

    exported_dry = guest_export_transcript(
        ws, "share:s1", formats=["md"], dry_run=True, with_text=False
    )
    assert type(exported_dry) is dict
    assert list(exported_dry) == list(guest_transcript_ops.GUEST_EXPORT_KEYS)
    _strict_validate(GuestExportTranscriptView, exported_dry)

    with write_grant(WriteGrantKind.DISPATCHER):
        exported_written = guest_export_transcript(
            ws, "share:s1", formats=["md"], dry_run=False, with_text=True
        )
    assert type(exported_written) is dict
    assert len(exported_written["files"]) == 1
    _strict_validate(GuestExportTranscriptView, exported_written)

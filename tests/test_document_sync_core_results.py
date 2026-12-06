"""Tests for #1811 typed results in document_sync core and small handler modules."""

from __future__ import annotations

import ast
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import patch

from pydantic import TypeAdapter

import test_service_result_types as guard
from podcast_mcp.edits.transcript_replace import plan_transcript_replacement
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    SocialClipCandidate,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import document_sync as document_sync_facade
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import (
    ApproveSocialClipsResult,
    CorrectTranscriptPhraseResult,
    CorrectTranscriptWordResult,
    DeleteSocialClipResult,
    DocumentCommand,
    DocumentCommandRow,
    InsertedUtterance,
    ListDelta,
    ProposePendingOpResult,
    ProposeSocialClipsResult,
    RecordHistoryResult,
    RejectSocialClipsResult,
    SetEnvelopeResult,
    SpliceOp,
    TranscriptCleanupResult,
    TranscriptReplacedResult,
    TranscriptVerifiedResult,
    UtteranceTextLiteral,
    UtteranceTextSpan,
    host_command_result,
    list_delta,
    submit_host_command_result,
    submit_host_document_command,
    validate_payload,
)
from podcast_mcp.services.document_sync import capabilities as capabilities_mod
from podcast_mcp.services.document_sync import commands as commands_mod
from podcast_mcp.services.document_sync import host_submit as host_submit_mod
from podcast_mcp.services.document_sync import payloads as payloads_mod
from podcast_mcp.services.document_sync import projection_delta as projection_delta_mod
from podcast_mcp.services.document_sync import registry as registry_mod
from podcast_mcp.services.document_sync import results as results_mod
from podcast_mcp.services.document_sync import snapshot_cache as snapshot_cache_mod
from podcast_mcp.services.document_sync.handlers import comments as comments_mod
from podcast_mcp.services.document_sync.handlers import episode as episode_mod
from podcast_mcp.services.document_sync.handlers import feed as feed_mod
from podcast_mcp.services.document_sync.handlers import history as history_mod
from podcast_mcp.services.document_sync.handlers import markers as markers_mod
from podcast_mcp.services.document_sync.handlers import transcript as transcript_mod

_DOCUMENT_SYNC_MODULES = (
    "capabilities.py",
    "commands.py",
    "host_submit.py",
    "payloads.py",
    "proposal_payloads.py",
    "projection_delta.py",
    "registry.py",
    "snapshot_cache.py",
    "handlers/comments.py",
    "handlers/episode.py",
    "handlers/feed.py",
    "handlers/history.py",
    "handlers/markers.py",
    "handlers/transcript.py",
)


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_result_types_exported_from_document_sync_facade() -> None:
    exported = (
        ("ApproveSocialClipsResult", ApproveSocialClipsResult),
        ("CorrectTranscriptPhraseResult", CorrectTranscriptPhraseResult),
        ("CorrectTranscriptWordResult", CorrectTranscriptWordResult),
        ("DeleteSocialClipResult", DeleteSocialClipResult),
        ("DocumentCommandRow", DocumentCommandRow),
        ("InsertedUtterance", InsertedUtterance),
        ("ListDelta", ListDelta),
        ("ProposePendingOpResult", ProposePendingOpResult),
        ("ProposeSocialClipsResult", ProposeSocialClipsResult),
        ("RecordHistoryResult", RecordHistoryResult),
        ("RejectSocialClipsResult", RejectSocialClipsResult),
        ("SetEnvelopeResult", SetEnvelopeResult),
        ("SpliceOp", SpliceOp),
        ("TranscriptCleanupResult", TranscriptCleanupResult),
        ("TranscriptReplacedResult", TranscriptReplacedResult),
        ("TranscriptVerifiedResult", TranscriptVerifiedResult),
        ("UtteranceTextLiteral", UtteranceTextLiteral),
        ("UtteranceTextSpan", UtteranceTextSpan),
    )
    for name, cls in exported:
        assert getattr(document_sync_facade, name) is cls
        assert getattr(results_mod, name) is cls


def test_document_sync_core_and_small_handlers_have_zero_bare_dict_returns() -> None:
    doc_sync_dir = Path(results_mod.__file__).resolve().parent
    bare_dicts: list[str] = []
    for rel in _DOCUMENT_SYNC_MODULES:
        tree = ast.parse((doc_sync_dir / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and guard._is_dict(
                node.returns
            ):
                bare_dicts.append(f"{rel}:{node.lineno}:{node.name}")
    assert bare_dicts == []


def test_typeddict_required_and_optional_keys() -> None:
    assert DocumentCommandRow.__required_keys__ == frozenset(
        {"command_id", "client_id", "client_seq", "role", "type", "payload", "causation_id"}
    )
    assert DocumentCommandRow.__optional_keys__ == frozenset()

    assert SpliceOp.__required_keys__ == frozenset({"index", "delete", "insert"})
    assert SpliceOp.__optional_keys__ == frozenset()

    assert UtteranceTextLiteral.__required_keys__ == frozenset({"literal"})
    assert UtteranceTextLiteral.__optional_keys__ == frozenset()

    assert UtteranceTextSpan.__required_keys__ == frozenset({"row", "index", "count"})
    assert UtteranceTextSpan.__optional_keys__ == frozenset()

    assert InsertedUtterance.__required_keys__ == frozenset({"header", "text"})
    assert InsertedUtterance.__optional_keys__ == frozenset({"words"})

    assert ListDelta.__required_keys__ == frozenset({"before_count", "splices", "updates"})
    assert ListDelta.__optional_keys__ == frozenset({"row_encoding"})

    assert RecordHistoryResult.__required_keys__ == frozenset({"id_label"})
    assert ProposeSocialClipsResult.__required_keys__ == frozenset({"proposed", "ids"})
    assert ApproveSocialClipsResult.__required_keys__ == frozenset({"approved", "ids"})
    assert RejectSocialClipsResult.__required_keys__ == frozenset({"rejected", "ids"})
    assert DeleteSocialClipResult.__required_keys__ == frozenset({"deleted", "id"})
    assert SetEnvelopeResult.__required_keys__ == frozenset({"track_id", "count"})
    assert ProposePendingOpResult.__required_keys__ == frozenset(
        {"decision_id", "operation", "type", "status", "pending", "decision"}
    )
    assert ProposePendingOpResult.__optional_keys__ == frozenset(
        {"chapter", "plan_token", "affected_tracks", "track_id", "count"}
    )
    assert TranscriptReplacedResult.__required_keys__ == frozenset({"replaced"})
    assert CorrectTranscriptWordResult.__required_keys__ == frozenset(
        {"track_id", "source_id", "word_index", "text"}
    )
    assert CorrectTranscriptPhraseResult.__required_keys__ == frozenset(
        {"track_id", "source_id", "start_word_index", "end_word_index", "text"}
    )
    assert TranscriptCleanupResult.__required_keys__ == frozenset({"track_id", "applied"})
    assert TranscriptVerifiedResult.__required_keys__ == frozenset({"verified"})


def test_runtime_type_hints_for_core_and_small_handlers() -> None:
    assert (
        typing.get_type_hints(commands_mod.DocumentCommand.to_row)["return"] is DocumentCommandRow
    )
    assert (
        typing.get_type_hints(capabilities_mod.stamp_guest_payload)["return"] == Mapping[str, Any]
    )
    assert (
        typing.get_type_hints(snapshot_cache_mod.SnapshotCache.get)["return"]
        == Mapping[str, Any] | None
    )
    assert typing.get_type_hints(registry_mod.apply_command)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(payloads_mod.document_command_json_schema)["return"]
        == Mapping[str, Any]
    )
    assert typing.get_type_hints(payloads_mod.validate_payload)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(projection_delta_mod.split)["return"]
        == Mapping[tuple[str, str | None], Any]
    )
    assert typing.get_type_hints(projection_delta_mod.splice)["return"] is SpliceOp
    assert typing.get_type_hints(projection_delta_mod.row_update)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(projection_delta_mod.inserted_utterance)["return"]
        is InsertedUtterance
    )
    assert typing.get_type_hints(projection_delta_mod.list_delta)["return"] is ListDelta
    assert (
        typing.get_type_hints(host_submit_mod.submit_host_document_command)["return"]
        == Mapping[str, Any]
    )
    assert typing.get_type_hints(host_submit_mod.host_command_result)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(host_submit_mod.submit_host_command_result)["return"]
        == Mapping[str, Any]
    )
    assert (
        typing.get_type_hints(host_submit_mod.submit_paste_segment)["return"] == Mapping[str, Any]
    )

    for fn in (
        comments_mod.add_comment,
        comments_mod.update_comment,
        comments_mod.resolve_comment,
        comments_mod.delete_comment,
        comments_mod.add_reply,
        comments_mod.set_action_done,
        comments_mod.add_action,
        episode_mod.add_track,
        episode_mod.rename_project,
        episode_mod.set_record_session_name,
        episode_mod.set_track_media,
        episode_mod.set_track_meta,
        episode_mod.set_track_volume,
        episode_mod.set_track_mute,
        episode_mod.remove_track,
        episode_mod.reorder_track,
        feed_mod.set_feed_field,
        feed_mod.clear_feed_field,
        feed_mod.set_feed_show,
        history_mod.undo_history,
        history_mod.redo_history,
        history_mod.goto_history,
        markers_mod.add_chapter,
        markers_mod.update_chapter,
        markers_mod.delete_chapter,
        markers_mod.add_social_clip,
        markers_mod.update_social_clip,
        markers_mod.update_social_clip_details,
        markers_mod.plan_ducking_dry_run,
        markers_mod.apply_ducking,
        transcript_mod.set_transcript_word_suppressed,
        transcript_mod.set_transcript_word_automatic,
        transcript_mod.set_transcript_words_ignored,
        transcript_mod.set_transcript_word_timing,
    ):
        assert typing.get_type_hints(fn)["return"] == Mapping[str, Any], fn.__name__

    assert typing.get_type_hints(history_mod.record_history)["return"] is RecordHistoryResult
    assert (
        typing.get_type_hints(markers_mod.propose_social_clips)["return"]
        is ProposeSocialClipsResult
    )
    assert (
        typing.get_type_hints(markers_mod.approve_social_clips)["return"]
        is ApproveSocialClipsResult
    )
    assert (
        typing.get_type_hints(markers_mod.reject_social_clips)["return"] is RejectSocialClipsResult
    )
    assert typing.get_type_hints(markers_mod.delete_social_clip)["return"] is DeleteSocialClipResult
    assert typing.get_type_hints(markers_mod.set_envelope)["return"] is SetEnvelopeResult
    for propose_fn in (
        markers_mod.handle_propose_chapter,
        markers_mod.handle_propose_ducking,
        markers_mod.handle_propose_envelope,
    ):
        assert typing.get_type_hints(propose_fn)["return"] is ProposePendingOpResult
    assert (
        typing.get_type_hints(transcript_mod.replace_transcript_matches)["return"]
        is TranscriptReplacedResult
    )
    assert (
        typing.get_type_hints(transcript_mod.correct_transcript_word)["return"]
        is CorrectTranscriptWordResult
    )
    assert (
        typing.get_type_hints(transcript_mod.correct_transcript_phrase)["return"]
        is CorrectTranscriptPhraseResult
    )
    assert (
        typing.get_type_hints(transcript_mod.apply_transcript_cleanup)["return"]
        is TranscriptCleanupResult
    )
    assert (
        typing.get_type_hints(transcript_mod.verify_transcript)["return"]
        is TranscriptVerifiedResult
    )


def test_core_wire_parity_with_strict_type_adapters() -> None:
    cmd = DocumentCommand(
        type="AddComment",
        payload={"body": "hi", "author": "alice", "timeline_start": 1.0},
        client_id="host-1",
        role="viewer",
        client_seq=1,
    )
    row = _strict_validate(DocumentCommandRow, cmd.to_row())
    assert row["type"] == "AddComment"

    text_splice = _strict_validate(
        SpliceOp, projection_delta_mod.splice("hello world", "hello there")
    )
    assert text_splice == {"index": 6, "delete": 5, "insert": "there"}
    list_splice = _strict_validate(SpliceOp, projection_delta_mod.splice([1, 2, 3], [1, 4, 3]))
    assert list_splice == {"index": 1, "delete": 1, "insert": [4]}

    prior_utt = {
        "track_id": "host",
        "text": "hello world",
        "words": [{"text": "hello"}, {"text": "world"}],
    }
    inserted_lit = _strict_validate(
        InsertedUtterance,
        projection_delta_mod.inserted_utterance(
            {"track_id": "host", "text": "brand new"}, [prior_utt], {}, [100]
        ),
    )
    assert inserted_lit["text"] == {"literal": "brand new"}
    inserted_span = _strict_validate(
        InsertedUtterance,
        projection_delta_mod.inserted_utterance(
            {"track_id": "host", "text": "world", "words": [{"text": "world"}]},
            [prior_utt],
            {projection_delta_mod.fingerprint({"text": "world"}): (0, 1)},
            [100],
        ),
    )
    assert inserted_span["text"] == {"row": 0, "index": 6, "count": 5}
    assert inserted_span["words"] == [{"row": 0, "index": 1, "count": 1}]

    chapter_delta = _strict_validate(
        ListDelta,
        list_delta("chapters", [{"time": 0, "title": "Intro"}], [{"time": 0, "title": "Opening"}]),
    )
    assert "row_encoding" not in chapter_delta

    utt_delta = _strict_validate(
        ListDelta,
        list_delta(
            "utterances",
            [{"track_id": "host", "start": 0.0, "end": 1.0, "text": "hello"}],
            [{"track_id": "host", "start": 0.0, "end": 1.0, "text": "world"}],
        ),
    )
    assert utt_delta["row_encoding"] == "predecessor-spans"

    assert capabilities_mod.stamp_guest_payload(
        "SetFeedField", {"key": "episode.title", "value": "x"}
    ) == {
        "key": "episode.title",
        "value": "x",
        "by": "guest",
    }
    validated = validate_payload("RenameProject", {"name": "New Name"})
    assert validated == {"name": "New Name"}


def test_handler_results_wire_parity_with_strict_type_adapters(minimal_project: Path) -> None:
    submit_host_command_result(minimal_project, "AddTrack", {"track_id": "host"})

    rec = _strict_validate(
        RecordHistoryResult,
        submit_host_command_result(minimal_project, "RecordHistory", {"label": "snap"}),
    )
    assert isinstance(rec["id_label"], str)

    candidate = SocialClipCandidate(id="clip-1", track_id="host", start=0.0, end=1.0, score=0.9)
    with patch.object(markers_mod.ClipService, "propose", return_value=[candidate]):
        proposed = _strict_validate(
            ProposeSocialClipsResult,
            submit_host_command_result(minimal_project, "ProposeSocialClips", {"max_clips": 1}),
        )
    assert proposed == {"proposed": 1, "ids": ["clip-1"]}

    added_clip = submit_host_command_result(
        minimal_project,
        "AddSocialClip",
        {"track_id": "host", "start": 0.0, "end": 1.0, "title": "Hook"},
    )
    clip_id = added_clip["id"]

    approved = _strict_validate(
        ApproveSocialClipsResult,
        submit_host_command_result(minimal_project, "ApproveSocialClips", {"ids": [clip_id]}),
    )
    assert approved == {"approved": 1, "ids": [clip_id]}

    rejected = _strict_validate(
        RejectSocialClipsResult,
        submit_host_command_result(minimal_project, "RejectSocialClips", {"ids": [clip_id]}),
    )
    assert rejected == {"rejected": 1, "ids": [clip_id]}

    added_clip_2 = submit_host_command_result(
        minimal_project,
        "AddSocialClip",
        {"track_id": "host", "start": 1.0, "end": 2.0, "title": "Hook 2"},
    )
    clip_id_2 = added_clip_2["id"]
    deleted = _strict_validate(
        DeleteSocialClipResult,
        submit_host_command_result(minimal_project, "DeleteSocialClip", {"id": clip_id_2}),
    )
    assert deleted == {"deleted": 1, "id": clip_id_2}

    env = _strict_validate(
        SetEnvelopeResult,
        submit_host_command_result(
            minimal_project,
            "SetEnvelope",
            {
                "track_id": "host",
                "points": [{"id": "p1", "time": 0.0, "value": -3.0}],
                "expected_points": [],
            },
        ),
    )
    assert env == {"track_id": "host", "count": 1}

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(minimal_project)
        project = ws.project
        project.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=5.0)
        project.clips = [
            Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0)
        ]
        project.transcripts = [
            Transcript(
                track_id="host",
                words=[
                    TranscriptWord(text="hello", start=0.0, end=0.5),
                    TranscriptWord(text="wrld", start=0.5, end=1.0),
                ],
            )
        ]
        save_project(project)

    word_res = _strict_validate(
        CorrectTranscriptWordResult,
        submit_host_command_result(
            minimal_project,
            "CorrectTranscriptWord",
            {"track_id": "host", "word_index": 1, "text": "world"},
        ),
    )
    assert word_res == {"track_id": "host", "source_id": None, "word_index": 1, "text": "world"}

    phrase_res = _strict_validate(
        CorrectTranscriptPhraseResult,
        submit_host_command_result(
            minimal_project,
            "CorrectTranscriptPhrase",
            {
                "track_id": "host",
                "start_word_index": 0,
                "end_word_index": 1,
                "text": "hi earth",
            },
        ),
    )
    assert phrase_res == {
        "track_id": "host",
        "source_id": None,
        "start_word_index": 0,
        "end_word_index": 1,
        "text": "hi earth",
    }

    plan = plan_transcript_replacement(
        ProjectWorkspace.open(minimal_project).project, "earth", "mars", match_case=False
    )
    replaced_res = _strict_validate(
        TranscriptReplacedResult,
        submit_host_command_result(
            minimal_project,
            "ReplaceTranscriptMatches",
            {
                "search": "earth",
                "replacement": "mars",
                "preview_token": plan.token,
                "match_case": False,
            },
        ),
    )
    assert replaced_res == {"replaced": 1}

    cleanup_res = _strict_validate(
        TranscriptCleanupResult,
        submit_host_command_result(
            minimal_project,
            "ApplyTranscriptCleanup",
            {"track_id": "host", "words": [{"word_index": 0, "text": "hello"}]},
        ),
    )
    assert cleanup_res == {"track_id": "host", "applied": 1}

    verified_res = _strict_validate(
        TranscriptVerifiedResult,
        submit_host_command_result(
            minimal_project,
            "VerifyTranscript",
            {"track_id": "host", "corrections": [{"word_index": 0, "text": "hello"}]},
        ),
    )
    assert verified_res == {"verified": 1}

    reply = submit_host_document_command(minimal_project, "RenameProject", {"name": "Typed"})
    assert host_command_result(reply) == {"name": "Typed"}
    assert submit_host_command_result(minimal_project, "RenameProject", {"name": "Typed 2"}) == {
        "name": "Typed 2"
    }

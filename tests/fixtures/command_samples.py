from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pause_policy_public_helpers import room, write_wav
from podcast_mcp.edits.range_target import range_geometry, range_media_seal
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EditDecision,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    ReviewMixVersion,
    SocialClipCandidate,
    TimelineComment,
    Track,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.actor import HostPerson
from podcast_mcp.models.comment_parts import CommentActionItem
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.models.timeline import AutomationEnvelope, AutomationPoint
from podcast_mcp.services.collaboration import ReviewService
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService

TRACK_IDS = ("a", "b", "c")
COMMENT_ID = "seed-comment"
ACTION_ID = "seed-action"
GUEST_COMMENT_ID = "guest-comment"
GUEST_ACTION_ID = "guest-action"
APPROVED_CLIP = "social-approved"
TIGHTEN_HIT = "tighten-hit"
OWN_EDIT = "own-edit"
OTHER_EDIT = "other-edit"
OWN_AUTHOR = "share:matrix-guest"
SNAPSHOT_NAME = "matrix"
REVIEW_VERSION = "v1"
REVIEW_AUDIO = "artifacts/review/v1/mix.wav"
Sample = Callable[[EpisodeProject], dict[str, Any]]


def fixture_baseline(edit_id: str) -> dict[str, Any]:
    start = 1.0 if edit_id == OWN_EDIT else 2.0
    return {
        "track_id": "c",
        "type": "remove",
        "timebase": "source",
        "start": start,
        "end": start + 0.5,
    }


def build_fixture_project(root: Path) -> Path:
    project = EpisodeProject.create("matrix_episode", str(root))
    project.ensure_dirs()
    project.tracks = [Track(id=t, label=t) for t in TRACK_IDS]
    project.clips = [
        Clip(id="first", track_id="a", source_start=0, source_end=10, timeline_start=0),
        Clip(id="touch", track_id="a", source_start=10, source_end=14, timeline_start=10),
        Clip(id="moved", track_id="b", source_start=0, source_end=20, timeline_start=0),
        Clip(id="other", track_id="c", source_start=0, source_end=20, timeline_start=0),
    ]
    project.timeline.duration_sec = 20
    for index, track in enumerate(project.tracks):
        write_wav(project.raw_dir() / f"{track.id}.wav", room(seconds=35, seed=1700 + index))
        track.media = MediaAsset(path=f"raw/{track.id}.wav", duration_sec=35)
    words = [
        TranscriptWord(text=w, start=i * 0.5, end=i * 0.5 + 0.4)
        for i, w in enumerate(
            ["hello", "there", "and", "welcome", "to", "the", "show", "today", "we", "talk"]
        )
    ]
    project.transcript_data.per_track = [
        Transcript(track_id=t, words=[w.model_copy() for w in words]) for t in ("a", "b")
    ]
    project.editorial.chapters = [ChapterMarker(time=2.0, title="Intro")]
    project.social.clip_candidates = [
        SocialClipCandidate(id="social-1", track_id="a", start=1.0, end=4.0),
        SocialClipCandidate(
            id=APPROVED_CLIP,
            track_id="a",
            start=5.0,
            end=8.0,
            title_suggestion="Keep",
            review_required=False,
            approved=True,
        ),
    ]
    project.mix.automation_envelopes = [
        AutomationEnvelope(track_id="a", points=[AutomationPoint(id="p1", time=1.0, value=1.0)])
    ]
    project.mix.processing_chains = [
        ProcessingChain(track_id="a", effects=[ProcessingEffect(effect="highpass")])
    ]
    for edit_id, start, author in ((OWN_EDIT, 1.0, OWN_AUTHOR), (OTHER_EDIT, 2.0, None)):
        project.edit_decisions.append(
            EditDecision(
                id=edit_id,
                track_id="c",
                start=start,
                end=start + 0.5,
                reason="guest:suggest",
                author=author,
                review_required=True,
                applied=False,
            )
        )
    project.edit_decisions.append(
        EditDecision(
            id=TIGHTEN_HIT,
            track_id="a",
            start=3.0,
            end=3.3,
            reason="filler",
            review_required=True,
            applied=False,
        )
    )
    write_wav(project.workspace_path() / REVIEW_AUDIO, room(seconds=2))
    project.review.versions = [
        ReviewMixVersion(
            id=REVIEW_VERSION,
            label="v1",
            created_at="2026-01-01T00:00:00Z",
            audio_relpath=REVIEW_AUDIO,
        )
    ]
    project.review.active_version_id = REVIEW_VERSION
    project.review.comments = [
        TimelineComment(
            id=COMMENT_ID,
            body="seed",
            author="host",
            created_at="2026-01-01T00:00:00Z",
            timeline_start=1.0,
            action_items=[CommentActionItem(id=ACTION_ID, text="do")],
        ),
        TimelineComment(
            id=GUEST_COMMENT_ID,
            body="please check",
            author=OWN_AUTHOR,
            created_at="2026-01-01T00:00:00Z",
            timeline_start=2.0,
            action_items=[CommentActionItem(id=GUEST_ACTION_ID, text="fix")],
        ),
    ]
    path = save_project(project)
    svc = DocumentSyncService.open(path)
    svc.submit(
        DocumentCommand(
            type="RenameProject",
            payload={"name": "Seeded"},
            client_id="seed",
            role="viewer",
            client_seq=None,
        ),
        actor=HostPerson("studio", "seed"),
        intent="apply",
    )
    HistoryService(svc.ws).save_snapshot(SNAPSHOT_NAME)
    return path


def _range_target(project: EpisodeProject) -> dict[str, Any]:
    spans = [RangeInterval(start=11, end=12), RangeInterval(start=13, end=14)]
    tracks = ["a", "b"]
    target = ExactRangeTarget(
        intervals=spans,
        track_ids=tracks,
        clips=range_geometry(project, spans, tracks),
        media_seals={t: range_media_seal(project, t) for t in tracks},
    )
    return target.model_dump(mode="json")


def _static(**payload: Any) -> Sample:
    return lambda _project: dict(payload)


def _head(project: EpisodeProject) -> str:
    return project.history.head_id()


def _snapshot(project: EpisodeProject) -> str:
    return project.history.snapshots[0].id


SAMPLES: dict[str, Sample] = {
    "AddComment": _static(body="note", author="host", timeline_start=1.0),
    "UpdateComment": _static(comment_id=COMMENT_ID, body="edited"),
    "ResolveComment": _static(comment_id=COMMENT_ID, by="host"),
    "DeleteComment": _static(comment_id=COMMENT_ID),
    "AddReply": _static(comment_id=COMMENT_ID, body="reply", author="host"),
    "SetActionDone": _static(comment_id=COMMENT_ID, action_id=ACTION_ID, by="host"),
    "AddAction": _static(comment_id=COMMENT_ID, text="another"),
    "UndoHistory": lambda p: {"expected_head_id": _head(p)},
    "RedoHistory": lambda p: {"expected_head_id": _head(p)},
    "RestoreHistory": lambda p: {
        "target": {"entry_id": p.history.entries[0].id},
        "expected_head_id": _head(p),
    },
    "SaveSnapshot": _static(name="checkpoint"),
    "RenameSnapshot": lambda p: {"name": "renamed", "snapshot_id": _snapshot(p)},
    "DeleteSnapshot": lambda p: {"snapshot_id": _snapshot(p)},
    "UndeleteSnapshot": lambda p: {"snapshot_id": _snapshot(p)},
    "ApproveEdits": _static(ids=[OTHER_EDIT]),
    "RejectEdits": _static(ids=[OTHER_EDIT]),
    "ApplySuggestedActions": _static(),
    "UpdatePendingEdit": _static(
        id=OWN_EDIT, start=1.0, end=1.4, expected=fixture_baseline(OWN_EDIT)
    ),
    "RestoreAppliedEdit": _static(ids=["missing"]),
    "SetClipFade": _static(
        clip_id="first",
        fade_in_ms=5,
        fade_out_ms=5,
        expected={"fade_in_ms": 0, "fade_out_ms": 0},
    ),
    "SetClipsFade": _static(
        fades=[
            {
                "clip_id": "first",
                "fade_in_ms": 5,
                "fade_out_ms": 5,
                "expected": {"fade_in_ms": 0, "fade_out_ms": 0},
            }
        ]
    ),
    "SetClipGain": _static(clip_id="first", gain_db=-3.0, expected={"gain_db": 0.0}),
    "SetClipsGain": _static(
        gains=[{"clip_id": "first", "gain_db": -3.0, "expected": {"gain_db": 0.0}}]
    ),
    "SetClipAutoReduction": _static(
        clip_id="first", auto_reduction=False, expected={"auto_reduction": True}
    ),
    "SetJoinFadeLimit": _static(ms=30),
    "SetJoinMode": _static(clip_id="touch", join_in_mode="cut"),
    "SetClipJoin": _static(left_clip_id="first", right_clip_id="touch", mode="cut"),
    "ApplyFadeRecommendations": _static(),
    "ApplyFadeRecommendationList": _static(recommendations=[]),
    "SetEffectBypass": _static(track_id="a", effect_index=0, bypass=True),
    "AddEffect": _static(track_id="a", effect="highpass", params={"frequency": 80}),
    "ChangeEffect": _static(
        track_id="a", effect_index=0, effect="highpass", effect_params={}, params={"frequency": 90}
    ),
    "RemoveEffect": _static(track_id="a"),
    "ApplyWordList": _static(dry_run=False),
    "ReconcileTranscript": _static(),
    "SuppressBleed": _static(),
    "SuppressLowAudibility": _static(),
    "CorrectTranscriptWord": _static(track_id="a", word_index=0, text="Hello"),
    "ApplyTranscriptCleanup": _static(track_id="a"),
    "VerifyTranscript": _static(track_id="a", corrections=[{"word_index": 0, "text": "Hello"}]),
    "CorrectTranscriptPhrase": _static(
        track_id="a", start_word_index=0, end_word_index=1, text="Hello there"
    ),
    "SetTranscriptWordSuppressed": _static(track_id="a", word_index=0, suppressed=True),
    "SetTranscriptWordAutomatic": _static(track_id="a", word_index=0),
    "SetTranscriptWordsIgnored": _static(
        track_id="a", start_word_index=0, end_word_index=1, ignored=True
    ),
    "PrecorrectTranscript": _static(),
    "LabelSpeakerWindow": _static(track_id="a", start_sec=0.0, end_sec=1.0),
    "AddChapter": _static(time=5.0, title="Next"),
    "ProposeChapter": _static(time=5.0, title="Next"),
    "UpdateChapter": _static(old_time=2.0, old_title="Intro", time=3.0, title="Intro"),
    "DeleteChapter": _static(time=2.0, title="Intro"),
    "SetFeedField": _static(key="item.title", value="Matrix"),
    "ClearFeedField": _static(key="item.title"),
    "AddSocialClip": _static(track_id="a", start=1.0, end=4.0),
    "UpdateSocialClip": _static(id="social-1", start=1.0, end=3.0),
    "ProposeSocialClips": _static(),
    "ApproveSocialClips": _static(ids=["social-1"]),
    "RejectSocialClips": _static(ids=["social-1"]),
    "UpdateSocialClipDetails": _static(id="social-1", title="Clip"),
    "DeleteSocialClip": _static(id="social-1"),
    "SetEnvelope": _static(
        track_id="a",
        points=[{"id": "p1", "time": 1.0, "value": 0.5}],
        expected_points=[{"id": "p1", "time": 1.0, "value": 1.0}],
    ),
    "ProposeEnvelope": _static(track_id="a"),
    "ApplyDucking": _static(),
    "ProposeDucking": _static(),
    "EditSelectedRange": lambda p: {"action": "cut", "targets": [_range_target(p)]},
    "SuggestPendingEdit": _static(track_id="c", start=5.0, end=5.5),
    "StageTimeRangeCut": _static(track_id="c", start=5.0, end=5.5),
    "StageTextMatchCut": _static(query="welcome"),
    "StageUtteranceCut": _static(utterance_index=0),
    "StageWordsCut": _static(track_id="a", start_word_index=1, end_word_index=2),
    "SplitAtTime": _static(at_time=2.0),
    "DeleteClip": _static(clip_id="touch", mode="gap"),
    "DuplicateSegment": _static(source_start=0.0, source_end=1.0, insert_at=6.0),
    "MoveSegment": _static(source_start=0.0, source_end=1.0, insert_at=6.0),
    "InsertGap": _static(at_time=6.0),
    "FillRoomTone": _static(track_id="a", start_sec=1.0, end_sec=2.0),
    "ApplyAutoEdits": _static(),
    "ProposeTighten": _static(),
    "ApplyEditPlan": _static(edits=[{"track_id": "c", "start": 5.0, "end": 5.5}]),
    "ShortenWordGaps": _static(),
    "StripSilence": _static(track_id="a"),
    "FadeJoins": _static(),
    "CrossfadeJoins": _static(),
    "MoveByText": _static(source_query="welcome", destination_query="show"),
    "MoveClips": _static(clips=[{"clip_id": "moved", "timeline_start": 12.0, "track_id": "b"}]),
    "PasteSegment": _static(insert_at=6.0, duration=1.0, mode="gap"),
    "CutRange": _static(start=6.0, end=7.0, mode="gap"),
    "RippleDeleteText": _static(query="welcome"),
    "RenameProject": _static(name="Renamed"),
    "SetAgentReview": _static(mode="off"),
    "SetRoomToneExtract": _static(enabled=False),
    "StampReviewGate": lambda p: {
        "gate": "refine",
        "status": "done",
        "text": "checked",
        "expected_fingerprint": REFINE_GATE.fingerprint(p),
    },
    "SetTranscriptVocabulary": _static(terms=["Wazzu"], guest_names=[], base_revision=None),
    "AddGlossaryEntry": _static(heard="wazoo", corrected="Wazzu"),
    "RemoveGlossaryEntry": _static(entry_id="gone", match="wazoo", replace="Wazzu"),
    "SetExpectedSpeakerCount": _static(count=2),
    "DebleedTracks": _static(force=False),
    "SetTrackDebleed": _static(track_id="a", enabled=False),
    "RunPipeline": _static(
        from_step=None,
        only_step="ingest_tracks",
        skip_steps=[],
        steps=["ingest_tracks"],
        settings={},
    ),
    "ApplySpeakerPlan": _static(
        kind="gate",
        plan_digest="0" * 64,
        counts={"words": 1, "tracks": [{"track": "a", "words": 1}]},
    ),
    "SplitSpeakers": _static(
        track_id="a",
        plan_digest="0" * 64,
        counts={"speakers": 2, "turns": 2},
        names=["A", "B"],
        crosstalk_mode="owner",
        room_tone_fill=False,
    ),
    "MoveLaneSpan": _static(from_lane="a", to_lane="b", source_start=0.0, source_end=1.0),
    "MergeSpeakerLane": _static(from_lane="a", to_lane="b"),
    "SetActiveReviewVersion": lambda project: dict(ReviewService.version_plan(project, None)),
    "WriteFeed": _static(show_id="missing", show_title="Missing"),
    "ExportTranscript": _static(formats=["md"], files=["missing.md"]),
    "ExportSocialClips": _static(ids=["missing"], files=["missing.wav"]),
    "ExportAudio": _static(settings={}, files=["missing.wav"]),
    "ExportPart": _static(start_s=0.0, end_s=1.0, name="missing", settings={}, files=[]),
    "ExportVideo": _static(
        preset="youtube_1080p",
        clip_id=None,
        start_s=None,
        end_s=None,
        burn_captions=False,
        mark_word=True,
        range=None,
        files=["missing.mp4"],
    ),
    "TransferOriginals": _static(
        direction="copy", profile="missing", bucket_id="missing", files=1, bytes=1
    ),
    "ClearReviewApproval": _static(
        approvals=[
            {"share_id": "missing", "approved_at": "2026-01-01T00:00:00Z", "reviewer": "Dana"}
        ]
    ),
    "AssignRecordTrack": _static(
        session_id="missing",
        participant_id="missing",
        person="Ava",
        track="new",
        from_track_id="a",
        from_track="a",
        to_track_id="b",
        to_track="b",
        staged=False,
        follows=False,
    ),
    "OpenNetworkViewer": _static(host="192.0.2.1", port=8765, open_browser=False),
    "ProposeCommand": _static(
        command_type="RenameProject",
        proposed_command_id="held-sample",
        payload={"name": "Renamed"},
        summary="Rename the project",
    ),
    "SetRecordSessionName": _static(session_id="missing", name="Take"),
    "AcceptSessionSuggestion": _static(suggestion_id="missing"),
    "SkipSessionSuggestion": _static(suggestion_id="missing"),
    "SelectSessionTake": _static(suggestion_id="missing", take_index=0),
    "AddTrack": _static(),
    "SetTrackFader": _static(track_id="a", fader_db=-3.0),
    "SetTrackMute": _static(track_id="a", muted=True),
    "RemoveTrack": _static(track_id="c"),
    "ReorderTrack": _static(track_id="c", index=0),
    "SetTrackMeta": _static(track_id="a", label="Alpha"),
    "ExtractRoomToneBed": _static(track_id="a"),
    "ClearExtractedRoomToneBed": _static(track_id="a"),
    "ReplaceRoomToneBed": _static(
        session_id="rec-aaaaaaaaaaaa-0001", participant_id="p_host", track_id="a"
    ),
    "KeepRoomToneBed": _static(session_id="rec-aaaaaaaaaaaa-0001", participant_id="p_host"),
    "SetProgramMode": _static(mode="manual"),
    "SetCameraWide": _static(camera_id="camA", wide=True),
    "SetCameraFollows": _static(camera_id="camA", track_id="a"),
    "SetCameraLabel": _static(camera_id="camA", label="Wide"),
    "SetDirectorParams": _static(recut_window_sec=10.0),
    "PinShot": _static(cam="camA", start=1.0, end=2.0),
    "UnpinShots": _static(shot_ids=["shot-0001"]),
    "SetShotAngle": _static(shot_id="shot-0001", cam="camA"),
    "MarkShotsReviewed": _static(),
    "AddOverlay": _static(kind="lower_third", ref="a", start=1.0, end=3.0),
    "MoveOverlay": _static(overlay_id="ov-1", start=1.0),
    "TrimOverlay": _static(overlay_id="ov-1", end=2.0),
    "UpdateOverlay": _static(overlay_id="ov-1", ref="b"),
    "RemoveOverlay": _static(overlay_id="ov-1"),
    "SetShotFraming": _static(shot_id="shot-0001", framing={"aspect": "9:16", "zoom": 1.5}),
    "SetCameraFraming": _static(camera_id="camA", clear="9:16"),
    "AutoFrameShots": _static(
        aspect="9:16", cameras=[{"camera_id": "camA", "framing": {"aspect": "9:16", "cx": 0.3}}]
    ),
    "SetCaptions": _static(enabled=True),
    "SetVideoColors": _static(text="#112233"),
    "SetVideoFont": _static(font="nunito"),
    "SetOutputs": _static(outputs=[{"aspect": "16:9", "fps_num": 25}]),
    "SetTrackMedia": _static(track_id="a", rel_path="raw/b.wav"),
    "ImportMediaBatch": _static(batch_id="00000000", items=[{"stage_id": "00000000/00000001"}]),
    "InsertSegment": _static(segment_id="missing", at="end"),
    "UpdateSegment": _static(clip_id="first", version=1, expected_revision="missing"),
    "SetFeedShow": _static(show_id=None),
    "SetDeliverSkip": _static(output="chapters", skip=True),
    "TrimClipEdge": _static(
        clip_id="other", edge="out", source_sec=15.0, mode="gap", expected_token="stale"
    ),
    "RollClipJoin": _static(
        left_clip_id="first", right_clip_id="touch", delta_sec=0.1, expected_token="stale"
    ),
    "ReplaceTranscriptMatches": _static(search="hello", replacement="hi", preview_token="0" * 64),
    "SetTranscriptWordTiming": _static(
        target={"track_id": "a", "source_id": None, "word_index": 0},
        expected_token="stale",
        start=0.0,
        end=0.3,
    ),
    "RestoreClipBleed": lambda p: {
        "target": {
            "track_id": "a",
            "occurrence_kind": "explicit",
            "clip": p.clips[0].model_dump(mode="json"),
            "kind": "late_gate",
            "region": {"start_s": 0.0, "end_s": 1.0},
            "media_seal": "seal",
            "source_sha256": "0" * 64,
            "dependencies_digest": "digest",
            "plan_digest": "digest",
            "expected_head_id": _head(p),
        }
    },
}

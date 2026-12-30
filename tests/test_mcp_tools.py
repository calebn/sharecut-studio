from __future__ import annotations

import json
import wave
from pathlib import Path
from unittest.mock import patch

import pytest

import join_quality_fixtures
from actors import HOST_PERSON
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    EditDecision,
    EditDecisionType,
    Track,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.document import EditService, JoinLabelResult, TimelineService
from podcast_mcp.services.pipeline import AudioExportResult

pytestmark = pytest.mark.usefixtures("mcp_acts_as_host")


def test_comment_tools_mcp(tmp_path):
    path = mcp_server.episode_create(str(tmp_path / "cmt_ws"), name="cmt_ep")
    created = json.loads(
        mcp_server.add_comment_tool(
            path,
            body="Trim intro",
            author="agent",
            timeline_start=10.0,
            timeline_end=15.0,
            action_texts=["Cut filler"],
        )
    )
    assert created["author"] == "agent"
    cid = created["id"]
    aid = created["action_items"][0]["id"]

    listed = json.loads(mcp_server.list_comments_tool(path, include_resolved=False))
    assert len(listed) == 1
    got = json.loads(mcp_server.get_comment_tool(path, cid))
    assert got["body"] == "Trim intro"

    updated = json.loads(mcp_server.update_comment_tool(path, cid, body="Trim intro hard"))
    assert updated["body"] == "Trim intro hard"

    added = json.loads(mcp_server.add_comment_action_tool(path, cid, "Check levels"))
    assert added["action_item"]["text"] == "Check levels"

    done = json.loads(
        mcp_server.set_comment_action_done_tool(path, cid, aid, by="agent", done=True)
    )
    assert done["action_item"]["completed_by"] == "agent"

    resolved = json.loads(mcp_server.resolve_comment_tool(path, cid, by="agent", resolved=True))
    assert resolved["resolved"] is True
    assert resolved["resolved_by"] == "agent"

    open_rows = json.loads(mcp_server.list_comments_tool(path, include_resolved=False))
    assert open_rows == []
    removed_rows = json.loads(mcp_server.list_comments_tool(path, audio_removed_only=True))
    assert removed_rows == []

    deleted = json.loads(mcp_server.delete_comment_tool(path, cid))
    assert deleted["deleted"] is True


def test_set_words_ignored_tool_mcp(tmp_path):
    path = mcp_server.episode_create(str(tmp_path / "ws"), name="ignore_ep")
    project = load_project(Path(path))
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="so", start=0.0, end=0.4, confidence=0.9),
                TranscriptWord(text="um", start=0.5, end=0.9, confidence=0.9),
            ],
        )
    ]
    save_project(project, Path(path))

    out = json.loads(mcp_server.set_words_ignored_tool(path, "host", 0, 1, True))
    assert out == {
        "track_id": "host",
        "source_id": None,
        "start_word_index": 0,
        "end_word_index": 1,
        "ignored": True,
        "changed": 2,
    }
    reloaded = load_project(Path(path))
    assert all(w.ignored for w in reloaded.transcripts[0].words)

    restored = json.loads(mcp_server.set_words_ignored_tool(path, "host", 0, 1, False))
    assert restored["changed"] == 2
    reloaded2 = load_project(Path(path))
    assert not any(w.ignored for w in reloaded2.transcripts[0].words)


def test_episode_create_and_track_add(tmp_path, sample_wav, mcp_acts_as_host):
    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws), name="mcp_ep")
    assert path.endswith("episode.sharecut")
    msg = mcp_server.track_add(
        path,
        "host",
        str(sample_wav),
        role="dialogue",
        speaker="Host",
    )
    assert "host" in msg
    data = json.loads(mcp_server.get_transcript(path, format="json"))
    assert data["tracks"] == []
    status = json.loads(mcp_server.history_status_tool(path))
    assert isinstance(status, dict)
    listed = json.loads(mcp_server.history_list(path))
    assert "entries" in listed
    saved = json.loads(mcp_server.history_snapshot_save_tool(path, name="session-test"))
    assert saved["name"] == "session-test"
    exported = json.loads(mcp_server.export_transcript(path, dry_run=True))
    assert exported["turns"] == 0
    diff = json.loads(mcp_server.history_diff_tool(path))
    assert isinstance(diff, dict)
    undone = json.loads(mcp_server.history_undo(path))
    assert isinstance(undone, dict)
    redone = json.loads(mcp_server.history_redo(path))
    assert isinstance(redone, dict)
    clips = json.loads(mcp_server.list_social_clips_tool(path))
    assert isinstance(clips, list)
    report = mcp_server.social_clip_report_tool(path)
    assert isinstance(report, str)
    proposed = json.loads(mcp_server.propose_social_clips_tool(path))
    assert isinstance(proposed, list)
    approved = mcp_server.approve_social_clips_tool(path, [])
    assert "Approved" in approved
    rejected = mcp_server.reject_social_clips_tool(path, [])
    assert "Rejected" in rejected
    from unittest.mock import patch

    with patch("podcast_mcp.mcp.tools.clips.ClipService") as clip_svc:
        clip_svc.return_value.export.return_value = []
        exported = json.loads(mcp_server.export_social_clips_tool(path))
        assert exported == []
    with patch("podcast_mcp.mcp.tools.transcript.TranscriptPrecorrectService") as pre:
        pre.return_value.precorrect.return_value = {"ok": True}
        pre_out = json.loads(mcp_server.precorrect_transcript_tool(path, dry_run=True))
        assert pre_out["ok"] is True
    with patch("podcast_mcp.mcp.tools.transcript.TranscriptService") as tr:
        tr.return_value.transcribe.return_value = ["host"]
        with acting_as(HOST_PERSON):
            ids = json.loads(mcp_server.transcribe_track(path, "host"))
        assert ids == ["host"]
    with patch("podcast_mcp.mcp.tools.pipeline.PipelineService") as pipe:
        pipe.return_value.render_preview.return_value = {"path": "/tmp/p.wav"}
        pipe.return_value.render_final.return_value = Path("/tmp/f.wav")
        pipe.return_value.export_audio.return_value = AudioExportResult([Path("/tmp/e.wav")], None)
        prev = json.loads(mcp_server.render_preview(path))
        assert "path" in prev
        with acting_as(HOST_PERSON):
            assert str(mcp_server.render_final(path)).endswith("f.wav")
            ex = json.loads(mcp_server.export_audio_tool(path))
        assert ex == {"paths": ["/tmp/e.wav"], "master": None}
        ex2 = json.loads(mcp_server.export_audio_tool(path, formats=[{"format": "mp3"}]))
        assert ex2["paths"] == ["/tmp/e.wav"]
    with patch("podcast_mcp.mcp.tools.speaker.SpeakerService") as sp:
        sp.return_value.attribute.return_value = {"ok": True}
        # speaker tools may not all be re-exported; skip if missing
        if hasattr(mcp_server, "attribute_speakers_tool"):
            json.loads(mcp_server.attribute_speakers_tool(path, dry_run=True))


def test_set_envelope(tmp_path):
    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    project = load_project(Path(path))
    project.timeline.tracks.append(Track(id="music", label="Music"))
    project.timeline.duration_sec = 30.0
    save_project(project)
    points = [{"time": 0, "value": 0}, {"time": 1, "value": 1}]
    result = json.loads(mcp_server.set_envelope(path, "music", points))
    assert result["pending"] is True
    assert result["type"] == "set_envelope"
    assert load_project(Path(path)).volume_envelope_for("music") is None


def test_set_envelope_goes_through_document_log_and_baseline(tmp_path):
    from podcast_mcp.services.document_sync import (
        DocumentSyncService,
        submit_host_command_result,
    )
    from podcast_mcp.services.document_sync.errors import DocumentConflictError

    path = mcp_server.episode_create(str(tmp_path / "workspace"))
    project = load_project(Path(path))
    project.timeline.tracks.append(Track(id="music", label="Music"))
    save_project(project)
    first = [{"id": "a", "time": 0, "value": 1}]
    submit_host_command_result(
        path, "SetEnvelope", {"track_id": "music", "points": first, "expected_points": []}
    )
    svc = DocumentSyncService.open(path)
    assert svc.store.get_snapshot()["last_type"] == "SetEnvelope"

    # A peer edit landed after the agent read ``first``: conflict, no overwrite.
    peer = [{"id": "a", "time": 0, "value": 0.25}]
    submit_host_command_result(
        path,
        "SetEnvelope",
        {"track_id": "music", "points": peer, "expected_points": first},
    )
    with pytest.raises(DocumentConflictError, match="not applied"):
        submit_host_command_result(
            path,
            "SetEnvelope",
            {
                "track_id": "music",
                "points": [{"id": "a", "time": 0, "value": 0.9}],
                "expected_points": first,
            },
        )
    stored = load_project(Path(path)).volume_envelope_for("music")
    assert stored is not None
    assert [(p.id, p.value) for p in stored.points] == [("a", 0.25)]


def test_propose_and_apply_edits(tmp_path, monkeypatch):
    from podcast_mcp.config.defaults import load_defaults
    from source_review_helpers import finite_primary_recording

    defaults = load_defaults()
    defaults["tighten"]["breath_handling"]["enabled"] = False
    monkeypatch.setattr("podcast_mcp.services.pipeline.config.load_defaults", lambda: defaults)
    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    proj = load_project(Path(path))
    finite_primary_recording(proj)
    raw = proj.workspace_path() / "raw" / "host.wav"
    with wave.open(str(raw), "rb") as source:
        params, frames = source.getparams(), bytearray(source.readframes(source.getnframes()))
    # A noise gate holds the track at digital zero around the filler and the word after it:
    # a track is only quiet against the level it speaks at.
    for lo, hi in ((0.0, 0.4), (0.62, 1.0), (1.4, params.nframes / params.framerate)):
        first, last = (round(t * params.framerate) * params.sampwidth for t in (lo, hi))
        frames[first:last] = bytes(len(frames[first:last]))
    with wave.open(str(raw), "wb") as out:
        out.setparams(params)
        out.writeframes(bytes(frames))
    proj.transcripts.append(
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="um", start=0.5, end=0.6),
                TranscriptWord(text="so", start=1.0, end=1.3),
            ],
        )
    )
    save_project(proj, Path(path))
    muted = json.loads(mcp_server.propose_edits(path, edit_mode="mute"))
    assert muted["operation"] == "propose_edits"
    assert muted["edits"]
    assert all(e["type"] == "mute" for e in muted["edits"])
    light = json.loads(mcp_server.propose_edits(path, intensity="light"))
    assert light["operation"] == "propose_edits"
    with pytest.raises(ValueError):
        mcp_server.propose_edits(path, intensity="extreme")
    out = mcp_server.propose_edits(path)
    proposed = json.loads(out)
    assert proposed["operation"] == "propose_edits"
    assert "edits" in proposed
    assert "skip_counts" in proposed
    assert "summary" in proposed
    assert any("um" in str(e) or "filler" in str(e) for e in proposed["edits"])
    applied = json.loads(mcp_server.apply_edits(path))
    assert applied["operation"] == "apply_auto_edits"
    assert applied["applied_count"] >= 0
    assert set(applied) == {"operation", "applied_count"}


def test_update_pending_and_revert_mcp_tools(tmp_path, monkeypatch):
    from podcast_mcp.models import EditDecision

    path = mcp_server.episode_create(str(tmp_path / "pending_ws"))
    expected = {
        "track_id": "host",
        "type": "remove",
        "timebase": "source",
        "start": 0.2,
        "end": 0.4,
    }
    fake = EditDecision(id="e1", track_id="host", start=0.2, end=0.4, reason="filler:um")

    def _update(self, edit_id, start, end, snap=True, **_):
        assert edit_id == "e1"
        return fake.model_copy(update={"start": start, "end": end})

    monkeypatch.setattr(
        "podcast_mcp.mcp.tools.edits.EditService.update_pending",
        _update,
    )
    monkeypatch.setattr(
        "podcast_mcp.mcp.tools.edits.EditService.revert_applied",
        lambda self, ids, dry_run=False: {"status": "restored", "summary": {"ids": ids}},
    )
    updated = json.loads(
        mcp_server.update_pending_edit_tool(path, "e1", 0.25, 0.55, expected, snap=False)
    )
    assert updated["operation"] == "update_pending_edit"
    assert updated["edit"]["start"] == 0.25
    reverted = json.loads(mcp_server.revert_applied_edit_tool(path, ["alog_1"]))
    assert reverted == {"status": "restored", "summary": {"ids": ["alog_1"]}}


def test_mcp_update_and_revert_mute(tmp_path):
    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    proj = load_project(Path(path))
    proj.edit_decisions.append(
        EditDecision(
            id="e1",
            track_id="host",
            type=EditDecisionType.MUTE,
            start=0.2,
            end=0.5,
            reason="filler:um",
            review_required=True,
            applied=False,
        )
    )
    save_project(proj, Path(path))
    expected = {"track_id": "host", "type": "mute", "timebase": "source", "start": 0.2, "end": 0.5}
    updated = json.loads(
        mcp_server.update_pending_edit_tool(path, "e1", 0.25, 0.55, expected, snap=False)
    )
    assert updated["edit"]["type"] == "mute"
    assert updated["edit"]["start"] == pytest.approx(0.25)
    with patch.object(
        EditService,
        "revert_applied",
        lambda self, ids, dry_run=False: {"status": "restored", "summary": {"ids": ids}},
    ):
        reverted = json.loads(mcp_server.revert_applied_edit_tool(path, ["alog_1"]))
    assert reverted["status"] == "restored"
    with patch.object(
        TimelineService,
        "join_label",
        return_value=JoinLabelResult(
            label={"ok": True}, played=False, features=join_quality_fixtures.report()
        ),
    ):
        labeled = json.loads(
            mcp_server.join_label_tool(path, join_sec=1.0, verdict="pass", track_id="host")
        )
    assert labeled["label"]["ok"] is True


def test_build_edit_context_mcp(tmp_path):
    from podcast_mcp.models import CombinedTranscript, CombinedUtterance

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    proj = load_project(Path(path))
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="Hi",
            )
        ]
    )
    save_project(proj, Path(path))
    out = mcp_server.build_edit_context(path)
    assert "tools_hint" in out
    past = json.loads(mcp_server.build_edit_context(path, max_utterances=1, offset=1))
    assert past["transcript_excerpt"] == []
    assert past["transcript_page"] == {"total": 1, "truncated": False, "next_offset": None}


def test_search_and_cut_mcp(tmp_path):
    from podcast_mcp.models import CombinedTranscript, CombinedUtterance
    from source_review_helpers import finite_primary_recording

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    proj = load_project(Path(path))
    finite_primary_recording(proj)
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=1.0,
                end=3.0,
                text="talking about coffee beans",
            )
        ]
    )
    save_project(proj, Path(path))
    found = json.loads(mcp_server.search_transcript_tool(path, "coffee"))
    assert [match["text"] for match in found["matches"]] == ["talking about coffee beans"]
    assert (found["total"], found["truncated"], found["next_offset"]) == (1, False, None)
    rest = json.loads(mcp_server.search_transcript_tool(path, "coffee", offset=1))
    assert (rest["matches"], rest["total"]) == ([], 1)
    mcp_server.cut_text_match_tool(path, "coffee")
    proj2 = load_project(Path(path))
    assert any(e.reason.startswith("nl:match") for e in proj2.edit_decisions)


def test_play_transcript_query_mcp(tmp_path):
    from unittest.mock import patch

    from podcast_mcp.models import CombinedTranscript, CombinedUtterance
    from podcast_mcp.services.document.play import PlayResult, PlayService

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    proj = load_project(Path(path))
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=2.0,
                end=5.0,
                text="talking about family",
            )
        ]
    )
    save_project(proj, Path(path))
    fake = PlayResult(
        wav_path=Path("/tmp/x.wav"),
        player_cmd=None,
        source_label="processed:host",
        start_sec=1.0,
        end_sec=6.0,
        tier="segment_render",
    )
    with patch.object(PlayService, "play", return_value=fake):
        out = mcp_server.play_transcript_query_tool(path, "family", dry_run=True)
    data = json.loads(out)
    assert data["ok"] is True
    assert data["match"]["text"] == "talking about family"
    assert data["play"]["tier"] == "segment_render"


def test_play_transcript_query_requires_keyword_boolean_options() -> None:
    from podcast_mcp.mcp.tools.play import play_transcript_query_tool

    with pytest.raises(TypeError, match="positional"):
        play_transcript_query_tool("episode.json", "hello", 0, 1.5, True)


def test_play_audio_mcp(tmp_path):
    from unittest.mock import patch

    from podcast_mcp.services.document.play import PlayResult

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    fake = PlayResult(
        wav_path=Path("/tmp/y.wav"),
        player_cmd=None,
        source_label="premix",
        start_sec=0.0,
        end_sec=2.0,
        tier="premix",
        compare_segments=[{"track_id": "host"}],
    )
    with patch("podcast_mcp.mcp.tools.play.PlayService") as svc:
        svc.return_value.play.return_value = fake
        out = mcp_server.play_audio_tool(
            path,
            source="premix",
            start_sec=0.0,
            end_sec=2.0,
            dry_run=True,
        )
    data = json.loads(out)
    assert data["source"] == "premix"
    assert data["tier"] == "premix"
    assert data["wav"].endswith("y.wav")
    assert data["compare_segments"]


def test_play_compose_mcp(tmp_path):
    from unittest.mock import patch

    from podcast_mcp.services.document.play import PlayResult

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    fake = PlayResult(
        wav_path=Path("/tmp/compose.wav"),
        player_cmd=None,
        source_label="compose:processed:host,guest",
        start_sec=1.0,
        end_sec=4.0,
        tier="compose",
    )
    with patch("podcast_mcp.mcp.tools.play.PlayService") as svc:
        svc.return_value.play_compose.return_value = fake
        out = mcp_server.play_compose_tool(
            path,
            track_ids=["host", "guest"],
            start_sec=1.0,
            end_sec=4.0,
            dry_run=True,
        )
    data = json.loads(out)
    assert data["tier"] == "compose"
    assert data["track_ids"] == ["host", "guest"]
    svc.return_value.play_compose.assert_called_once()


def test_play_ab_mcp_tools(tmp_path, sample_wav):
    from unittest.mock import patch

    from podcast_mcp.services.document.play import PlayResult

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    fake = PlayResult(
        wav_path=Path("/tmp/ab.wav"),
        player_cmd=None,
        source_label="ab",
        start_sec=1.0,
        end_sec=2.0,
        tier="ab_concat",
        compare_segments=[{"label": "A"}],
    )
    with patch("podcast_mcp.mcp.tools.play.PlayService") as svc:
        svc.return_value.play_history_ab.return_value = fake
        out = json.loads(
            mcp_server.play_ab_tool(
                path,
                before_index=1,
                after_index=2,
                source="track:host",
                start_sec=1.0,
                end_sec=2.0,
                dry_run=True,
            )
        )
    assert out["tier"] == "ab_concat"
    assert out["before_index"] == 1
    assert out["after_index"] == 2
    assert out["compare_segments"]

    with patch("podcast_mcp.mcp.tools.play.PlayService") as svc:
        svc.return_value.play_ab_wavs.return_value = fake
        out2 = json.loads(
            mcp_server.play_ab_wavs_tool(
                path,
                wav_a=str(sample_wav),
                wav_b=str(sample_wav),
                gap_sec=0.2,
                dry_run=True,
            )
        )
    assert out2["tier"] == "ab_concat"
    assert out2["gap_sec"] == 0.2


def test_play_pending_preview_mcp(tmp_path):
    from unittest.mock import patch

    from podcast_mcp.services.document.play import PlayResult

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    fake = PlayResult(
        wav_path=Path("/tmp/pending.wav"),
        player_cmd=None,
        source_label="pending:suggested",
        start_sec=0.5,
        end_sec=1.5,
        tier="pending_suggested",
    )
    with patch("podcast_mcp.mcp.tools.play.PlayService") as svc:
        svc.return_value.play_pending_preview.return_value = fake
        out = json.loads(
            mcp_server.play_pending_preview_tool(
                path, edit_id="cut1", mode="suggested", pad_sec=3.0, dry_run=True
            )
        )
    assert out["tier"] == "pending_suggested"
    assert out["edit_id"] == "cut1"
    svc.return_value.play_pending_preview.assert_called_once()
    # The pad goes to the one service that validates and windows it.
    assert svc.return_value.play_pending_preview.call_args.kwargs["pad_sec"] == 3.0


def test_play_transcript_query_errors_mcp(tmp_path):
    from podcast_mcp.models import CombinedTranscript, CombinedUtterance

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    none = json.loads(mcp_server.play_transcript_query_tool(path, "zzz", dry_run=True))
    assert none["ok"] is False
    assert none["error_code"] == "no_transcript_matches"
    assert "search_transcript_tool" in none["error"]

    proj = load_project(Path(path))
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=2.0,
                end=5.0,
                text="hello world",
            )
        ]
    )
    save_project(proj, Path(path))
    bad_idx = json.loads(
        mcp_server.play_transcript_query_tool(path, "hello", match_index=9, dry_run=True)
    )
    assert bad_idx["ok"] is False
    assert bad_idx["error_code"] == "match_index_out_of_range"
    assert bad_idx["match_index"] == 9
    assert "0..0" in bad_idx["error"]
    assert "search_transcript_tool" in bad_idx["error"]
    assert "match_index" in bad_idx["error"]


def test_play_transcript_query_removed_timeline_mcp(tmp_path, sample_wav):
    from shutil import copyfile
    from unittest.mock import patch

    from podcast_mcp.edits.transcript_search import TranscriptMatch
    from podcast_mcp.models import MediaAsset, Track

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    proj = load_project(Path(path))
    raw_dest = ws / "raw" / "host.wav"
    raw_dest.parent.mkdir(parents=True, exist_ok=True)
    copyfile(sample_wav, raw_dest)
    proj.timeline.tracks.append(
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))
    )
    save_project(proj, Path(path))

    match = TranscriptMatch(
        track_id="host",
        source_id=None,
        start=0.1,
        end=0.4,
        text="gone",
        speaker="Host",
        timeline_start=None,
        timeline_end=None,
    )
    with patch("podcast_mcp.mcp.tools.play.EditService") as edit_cls:
        edit_cls.return_value.search.return_value = [match]
        out = json.loads(mcp_server.play_transcript_query_tool(path, "gone", dry_run=True))
        raw_out = json.loads(
            mcp_server.play_transcript_query_tool(
                path, "gone", padding_sec=0.05, processed=False, dry_run=True
            )
        )
    assert out["ok"] is False
    assert out["error_code"] == "match_removed_from_timeline"
    assert "removed" in out["error"]
    assert "processed=False" in out["error"]
    assert "search_transcript_tool" in out["error"]
    assert raw_out["ok"] is True
    assert raw_out["play"]["tier"] == "raw"
    assert raw_out["play"]["source"] == "track:host"
    assert Path(raw_out["play"]["wav"]).is_file()


def test_session_state_mcp_tools(tmp_path):
    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    missing = json.loads(mcp_server.get_session_state_tool(path))
    assert missing["available"] is False
    empty_presence = json.loads(mcp_server.get_session_presence_tool(path))
    assert empty_presence["available"] is True
    assert empty_presence["clients"] == []
    assert "hint" in empty_presence

    seeked = json.loads(mcp_server.seek_session_tool(path, 42.0))
    assert seeked["playhead_sec"] == 42.0
    assert seeked["origin"] == "agent"

    region = json.loads(mcp_server.set_session_region_tool(path, 10.0, 20.0, playing=True))
    assert region["region"]["start_sec"] == 10.0
    assert region["is_playing"] is True

    mode = json.loads(mcp_server.set_session_mode_tool(path, "raw"))
    assert mode["audition_mode"] == "raw"

    stopped = json.loads(mcp_server.stop_session_tool(path))
    assert stopped["is_playing"] is False
    assert stopped["region"] is None

    got = json.loads(mcp_server.get_session_state_tool(path))
    assert got["available"] is True
    assert got["playhead_sec"] == 10.0

    presence = json.loads(mcp_server.get_session_presence_tool(path))
    assert presence["available"] is True
    assert "clients" in presence
    names = {c.get("display_name") for c in presence["clients"]}
    assert "Agent" in names or any(c.get("role") == "agent" for c in presence["clients"])

    playing = json.loads(mcp_server.set_session_playing_tool(path, False))
    assert playing["is_playing"] is False


def test_ingest_suggest_alignment_mcp(tmp_path, sample_wav):
    import shutil

    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    ref = audio_dir / "ref.wav"
    guest = audio_dir / "guest.wav"
    shutil.copy(sample_wav, ref)
    shutil.copy(sample_wav, guest)
    manifest = tmp_path / "ingest.yaml"
    manifest.write_text(
        """
session:
  reference_speaker: Ref
speakers:
  - name: Ref
    sources: [ref.wav]
  - name: Guest
    sources: [guest.wav]
""",
        encoding="utf-8",
    )
    out = mcp_server.ingest_suggest_alignment_tool(
        str(audio_dir),
        str(manifest),
        analysis_duration_sec=1.5,
        sweep_start_max=0.5,
        sweep_step=0.5,
        waveform_top_n=0,
    )
    data = json.loads(out)
    assert data["reference_speaker"] == "Ref"
    assert "recommended_session_starts" in data
    assert "yaml_snippet" in data


def test_play_compare_mcp(tmp_path, sample_wav, mcp_acts_as_host):
    from unittest.mock import patch

    from podcast_mcp.services.document.play import PlayResult

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    mcp_server.track_add(path, "host", str(sample_wav), speaker="Host")
    fake = PlayResult(
        wav_path=Path("/tmp/x.wav"),
        player_cmd=None,
        source_label="compare",
        start_sec=0.0,
        end_sec=5.0,
        tier="compare",
        compare_segments=[{"source": "track:host", "wav": "/tmp/a.wav"}],
    )
    with patch("podcast_mcp.mcp.tools.ingest.PlayService") as svc:
        svc.return_value.play.return_value = fake
        out = mcp_server.play_compare_tool(path, start_sec=0.0, end_sec=5.0, dry_run=True)
    data = json.loads(out)
    assert data["source"] == "compare"
    assert data["compare_segments"]


def test_cut_utterance_and_words_mcp(tmp_path):
    from podcast_mcp.models import CombinedTranscript, CombinedUtterance, Transcript, TranscriptWord
    from source_review_helpers import finite_primary_recording

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    proj = load_project(Path(path))
    finite_primary_recording(proj)
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="remove me",
            )
        ]
    )
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="remove", start=0.0, end=0.4),
                TranscriptWord(text="me", start=0.5, end=0.9),
            ],
        )
    ]
    save_project(proj, Path(path))
    out = mcp_server.cut_utterance_tool(path, 0)
    assert json.loads(out)["operation"] == "cut_utterance"
    out2 = mcp_server.cut_words_tool(path, "host", 0, 0)
    assert json.loads(out2)["operation"] == "cut_words"


def test_apply_edit_plan_mcp(tmp_path):
    from source_review_helpers import finite_primary_recording

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws))
    project = load_project(Path(path))
    finite_primary_recording(project)
    save_project(project, Path(path))
    plan = [
        {
            "track_id": "host",
            "type": "remove",
            "start": 0.0,
            "end": 0.5,
            "reason": "test",
        }
    ]
    out = mcp_server.apply_edit_plan_tool(path, plan)
    data = json.loads(out)
    assert data["operation"] == "apply_edit_plan"
    assert data["entries_added"] >= 1
    assert set(data) == {
        "operation",
        "entries_added",
        "status",
        "edit_ids",
        "review_required",
        "use_inaudible_opt",
    }


def test_export_transcript_mcp(tmp_path):
    from podcast_mcp.models import CombinedTranscript, CombinedUtterance

    ws = tmp_path / "workspace"
    path = mcp_server.episode_create(str(ws), name="show")
    proj = load_project(Path(path))
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="Line",
            )
        ]
    )
    save_project(proj, Path(path))
    out = json.loads(mcp_server.export_transcript(path))
    assert [f["format"] for f in out["files"]] == ["md", "srt"]
    assert out["files"][0]["name"] == "show.md"


def test_history_undo_mcp_surfaces_merge_conflict(minimal_project):
    from podcast_mcp.project.merge import ConflictAdvice, ProjectMergeConflict

    with patch("podcast_mcp.services.document_sync.handlers.history.HistoryService") as svc:
        svc.return_value.undo.side_effect = ProjectMergeConflict(
            ["tracks[host].gain_db"], advice=ConflictAdvice(retry="re-render the preview")
        )
        with pytest.raises(ProjectMergeConflict, match="re-render the preview"):
            mcp_server.history_undo(str(minimal_project), rerender=True)


def test_render_final_mcp_surfaces_merge_conflict(minimal_project):
    from podcast_mcp.project.merge import ProjectMergeConflict

    with patch("podcast_mcp.mcp.tools.pipeline.PipelineService") as pipe:
        pipe.return_value.render_final.side_effect = ProjectMergeConflict(["tracks[host].gain_db"])
        with pytest.raises(ProjectMergeConflict, match="Run it again"):
            mcp_server.render_final(str(minimal_project))


def test_lock_timeout_cause_walks_the_chain():
    from filelock import Timeout

    from podcast_mcp.util.tool_refusal import lock_timeout_cause

    inner = Timeout("/artifacts/episode.sharecut.lock")
    middle = RuntimeError("wrapped")
    middle.__cause__ = inner
    outer = RuntimeError("outer")
    outer.__cause__ = middle

    assert lock_timeout_cause(outer) is inner
    assert lock_timeout_cause(inner) is inner
    assert lock_timeout_cause(RuntimeError("no cause")) is None


def test_install_tool_errors_is_idempotent():
    from podcast_mcp.mcp.tool_errors import install_tool_errors

    class FakeServer:
        def __init__(self) -> None:
            self.call_tool = "original"

    server = FakeServer()
    install_tool_errors(server)
    wrapped = server.call_tool
    assert wrapped != "original"
    install_tool_errors(server)
    assert server.call_tool is wrapped


@pytest.mark.asyncio
async def test_install_tool_errors_forwards_extra_call_tool_args():
    from podcast_mcp.mcp.tool_errors import install_tool_errors

    seen = []

    class FakeServer:
        async def call_tool(self, name, arguments, context=None, *args, **kwargs):
            seen.append((name, arguments, context, args, kwargs))
            return "ok"

    server = FakeServer()
    install_tool_errors(server)
    assert await server.call_tool("t", {"a": 1}, None, "extra", flag=True) == "ok"
    assert seen == [("t", {"a": 1}, None, ("extra",), {"flag": True})]


@pytest.mark.asyncio
async def test_history_undo_mcp_tool_call_returns_structured_busy_error(minimal_project):
    pytest.importorskip("mcp.client")
    from mcp.client import Client

    from podcast_mcp.util.project_state import ProjectBusyError

    def _busy(self, **kwargs):
        raise ProjectBusyError("/artifacts/episode.sharecut.lock")

    with patch("podcast_mcp.services.document.history.HistoryService.undo", _busy):
        async with Client(mcp_server.mcp) as client:
            result = await client.call_tool("history_undo", {"project_path": str(minimal_project)})
    assert result.is_error is True
    assert result.structured_content["ok"] is False
    assert result.structured_content["error_code"] == "project_busy"
    assert "/artifacts" not in result.structured_content["error"]


@pytest.mark.asyncio
async def test_render_preview_mcp_tool_call_returns_structured_busy_error(minimal_project):
    pytest.importorskip("mcp.client")
    from mcp.client import Client

    from podcast_mcp.util.project_state import RenderBusyError

    def _busy(self, **kwargs):
        raise RenderBusyError("/artifacts/render.lock")

    with patch("podcast_mcp.services.pipeline.service.PipelineService.render_preview", _busy):
        async with Client(mcp_server.mcp) as client:
            result = await client.call_tool(
                "render_preview", {"project_path": str(minimal_project)}
            )
    assert result.is_error is True
    assert result.structured_content["error_code"] == "project_busy"
    assert "another render of this project is in progress" in result.structured_content["error"]


@pytest.mark.asyncio
async def test_plain_runtime_error_stays_generic(minimal_project):
    pytest.importorskip("mcp.client")
    from mcp.client import Client

    def _boom(self, **kwargs):
        raise RuntimeError("boom")

    with patch("podcast_mcp.services.document.history.HistoryService.undo", _boom):
        async with Client(mcp_server.mcp) as client:
            result = await client.call_tool("history_undo", {"project_path": str(minimal_project)})
    assert result.is_error is True
    assert result.structured_content is None or "project_busy" not in json.dumps(
        result.structured_content
    )


@pytest.mark.asyncio
async def test_publish_review_version_without_a_mix_returns_the_no_mix_code(minimal_project):
    pytest.importorskip("mcp.client")
    from mcp.client import Client

    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            "publish_review_version_tool",
            {"project_path": str(minimal_project), "label": "v1", "set_active": False},
        )
    assert result.is_error is True
    assert result.structured_content["ok"] is False
    assert result.structured_content["error_code"] == "no_mix"
    assert "no mix yet" in result.structured_content["error"]


@pytest.mark.asyncio
async def test_publish_review_version_with_a_stale_mix_returns_the_stale_mix_code(minimal_project):
    pytest.importorskip("mcp.client")
    from mcp.client import Client

    from podcast_mcp.services.collaboration.review_versions import StaleMixError

    def _stale(self, **kwargs):
        raise StaleMixError("premix.wav is out of date; Refresh", code="stale_mix")

    with patch("podcast_mcp.services.collaboration.review.ReviewService.publish", _stale):
        async with Client(mcp_server.mcp) as client:
            result = await client.call_tool(
                "publish_review_version_tool",
                {"project_path": str(minimal_project), "label": "v1", "set_active": False},
            )
    assert result.is_error is True
    assert result.structured_content == {
        "ok": False,
        "error": "premix.wav is out of date; Refresh",
        "error_code": "stale_mix",
    }


def test_transcript_vocabulary_parity_roundtrip_and_conflict(tmp_path):
    from podcast_mcp.services.media.transcript_precorrect import VocabularyConflictError

    path = mcp_server.episode_create(str(tmp_path / "vocab"), name="Vocabulary")
    base = json.loads(mcp_server.get_transcript_vocabulary_tool(path))
    saved = json.loads(
        mcp_server.set_transcript_vocabulary_tool(
            path, terms=[" Ada ", "Ada"], guest_names=["Caleb"], base_revision=base["revision"]
        )
    )
    assert saved["terms"] == ["Ada"]
    assert saved["guest_names"] == ["Caleb"]
    assert saved["revision"] != base["revision"]
    with pytest.raises(VocabularyConflictError):
        mcp_server.set_transcript_vocabulary_tool(
            path, terms=["Wrong"], guest_names=[], base_revision=base["revision"]
        )
    assert json.loads(mcp_server.get_transcript_vocabulary_tool(path)) == saved
    cleared = json.loads(
        mcp_server.set_transcript_vocabulary_tool(
            path, terms=[], guest_names=[], base_revision=saved["revision"]
        )
    )
    assert cleared["terms"] == [] and cleared["guest_names"] == []


def test_transcript_vocabulary_parity_registered_schema_requires_revision():
    from mcp.server import MCPServer

    from podcast_mcp.mcp.tools import register_all

    server = MCPServer("vocabulary-parity")
    register_all(server)
    tools = {tool.name: tool for tool in server._tool_manager.list_tools()}
    assert "get_transcript_vocabulary_tool" in tools
    setter = tools["set_transcript_vocabulary_tool"]
    assert set(setter.parameters["required"]) == {
        "project_path",
        "terms",
        "guest_names",
        "base_revision",
    }


def test_transcript_vocabulary_parity_rejects_overflow_and_preserves_context(tmp_path):
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    path = mcp_server.episode_create(str(tmp_path / "vocab-limits"), name="Vocabulary")
    svc = TranscriptPrecorrectService(ProjectWorkspace.open(path))
    svc.update_context(values={"show_title": "My Show", "preserve_tokens": ["keep"]})
    base = json.loads(mcp_server.get_transcript_vocabulary_tool(path))
    with pytest.raises(ValueError, match="prompt"):
        mcp_server.set_transcript_vocabulary_tool(
            path,
            terms=["A" * 100, "B" * 100, "C" * 100, "D" * 100],
            guest_names=[],
            base_revision=base["revision"],
        )
    assert json.loads(mcp_server.get_transcript_vocabulary_tool(path)) == base
    saved = json.loads(
        mcp_server.set_transcript_vocabulary_tool(
            path, terms=["New"], guest_names=[], base_revision=base["revision"]
        )
    )
    assert saved["terms"] == ["New"]
    assert svc.get_context()["show_title"] == "My Show"
    assert svc.get_context()["preserve_tokens"] == ["keep"]


def test_set_envelope_refuses_a_time_past_the_timeline_end(tmp_path):
    path = mcp_server.episode_create(str(tmp_path / "workspace"))
    project = load_project(Path(path))
    project.timeline.tracks.append(Track(id="music", label="Music"))
    project.timeline.duration_sec = 30.0
    save_project(project)
    assert json.loads(mcp_server.set_envelope(path, "music", [{"time": 30, "value": 1}]))["pending"]
    with pytest.raises(ValueError, match="from 0 to 30 seconds, the end of the timeline"):
        mcp_server.set_envelope(path, "music", [{"time": 31, "value": 1}])


def test_clip_not_found_mcp_tools_suggest_list_clips(tmp_path):
    from podcast_mcp.mcp.tools.bleed import set_clip_auto_reduction_tool
    from podcast_mcp.mcp.tools.timeline import (
        set_clip_fade_tool,
        set_clip_gain_tool,
        set_clips_fade_tool,
        set_clips_gain_tool,
    )
    from podcast_mcp.util.coded_error import CodedValueError

    path = mcp_server.episode_create(str(tmp_path / "clip-hints"))
    calls = (
        lambda: set_clip_fade_tool(path, "missing", fade_in_ms=10, fade_out_ms=20),
        lambda: set_clips_fade_tool(path, ["missing"], fade_in_delta_ms=10),
        lambda: set_clip_gain_tool(path, "missing", -3.0),
        lambda: set_clips_gain_tool(path, ["missing"], -3.0),
        lambda: set_clip_auto_reduction_tool(path, "missing", True),
    )
    for call in calls:
        with pytest.raises(CodedValueError) as raised:
            call()
        assert raised.value.code == "clip_not_found"
        assert "; call list_clips_tool to see valid clip IDs" in str(raised.value)

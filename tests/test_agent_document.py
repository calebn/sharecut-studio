"""Host MCP document-plane submit helper."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import edits as mcp_edits
from podcast_mcp.mcp.tools import timeline as mcp_timeline
from podcast_mcp.mcp.tools import transcript as mcp_transcript
from podcast_mcp.mcp.tools.transcript import transcript_refine_waive_tool
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.document_sync import DocumentSyncService, submit_host_document_command


def _seed(path: str, sample_wav) -> None:
    proj = load_project(Path(path))
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path=str(sample_wav), duration_sec=10.0),
        )
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, Path(path))


def test_submit_host_document_split_logs_command(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed(path, sample_wav)
    result = submit_host_document_command(
        path,
        "SplitAtTime",
        {"at_time": 1.5, "track_ids": ["host"]},
    )
    assert result["ok"] is True
    assert result["command"]["type"] == "SplitAtTime"
    svc = DocumentSyncService.open(path)
    rows = svc.store.commands_after(0)
    assert any(r["type"] == "SplitAtTime" for r in rows)


def test_split_clip_tool_uses_document_plane(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed(path, sample_wav)
    out = json.loads(mcp_timeline.split_clip_tool(path, 2.0, track_id="host"))
    assert out["operation"] == "split_clips_at"
    svc = DocumentSyncService.open(path)
    rows = svc.store.commands_after(0)
    assert any(r["type"] == "SplitAtTime" for r in rows)


def test_host_document_commands_use_server_assigned_sequences(tmp_path):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    body = {"author": "a", "timeline_start": 1.0}
    one = submit_host_document_command(path, "AddComment", {**body, "body": "one"})
    two = submit_host_document_command(path, "AddComment", {**body, "body": "two"})
    assert one["ok"] and two["ok"]
    assert one["command"]["client_seq"] < 0
    assert one["command"]["client_seq"] != two["command"]["client_seq"]
    assert len(load_project(Path(path)).comments) == 2


def _seed_two_clips(path: str, sample_wav) -> None:
    proj = load_project(Path(path))
    media_path = Path(path).parent / "raw" / "host.wav"
    shutil.copyfile(sample_wav, media_path)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=6.0, source_end=10.0, timeline_start=4.0),
    ]
    save_project(proj, Path(path))


def _clip_starts(path: str) -> dict[str, float]:
    return {c.id: c.timeline_start for c in load_project(Path(path)).clips}


def _seed_transcribed(path: str, sample_wav) -> None:
    from test_mcp_timeline_extended import _seed_project

    _seed_project(path, sample_wav)


def _journal_seq(path: str) -> int:
    rows = DocumentSyncService.open(path).store.commands_after(0)
    return max((int(r["server_seq"]) for r in rows), default=0)


def _journal_types(path: str, *, after: int = 0) -> list[str]:
    return [r["type"] for r in DocumentSyncService.open(path).store.commands_after(after)]


def test_delete_clips_tool_leaves_a_gap_through_the_document_plane(
    tmp_path, ten_second_silence_wav
):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    mcp_timeline.delete_clips_tool(path, ["c1"])
    assert _clip_starts(path) == {"c2": 4.0}
    assert _journal_types(path) == ["DeleteClip"]


def test_delete_clips_tool_ripple_closes_the_gap(tmp_path, ten_second_silence_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    mcp_timeline.delete_clips_tool(path, ["c1"], mode="ripple")
    assert _clip_starts(path) == {"c2": 0.0}
    assert _journal_types(path) == ["DeleteClip"]


def _seed_two_lanes(path: str, sample_wav) -> None:
    _seed_two_clips(path, sample_wav)
    proj = load_project(Path(path))
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=10.0),
        )
    )
    shutil.copyfile(sample_wav, Path(path).parent / "raw" / "guest.wav")
    proj.clips.append(
        Clip(id="g1", track_id="guest", source_start=0.0, source_end=8.0, timeline_start=0.0)
    )
    save_project(proj, Path(path))


def _layout(path: str) -> list[tuple[str, float, float, float]]:
    return sorted(
        (c.track_id, round(c.timeline_start, 6), c.source_start, c.source_end)
        for c in load_project(Path(path)).clips
    )


def test_paste_segment_tool_pastes_one_track_copy_twice(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_lanes(path, sample_wav)
    clipboard = json.loads(mcp_timeline.copy_segment_tool(path, 1.0, 3.0, ["host"]))
    mcp_timeline.paste_segment_tool(path, 4.0, clipboard)
    mcp_timeline.paste_segment_tool(path, 4.0, clipboard)
    assert _layout(path) == [
        ("guest", 0.0, 0.0, 4.0),
        ("guest", 8.0, 4.0, 8.0),
        ("host", 0.0, 0.0, 4.0),
        ("host", 4.0, 1.0, 3.0),
        ("host", 6.0, 1.0, 3.0),
        ("host", 8.0, 6.0, 10.0),
    ]
    assert _journal_types(path) == ["PasteSegment", "PasteSegment"]


def test_paste_segment_tool_gap_mode_pastes_over_in_place(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_lanes(path, sample_wav)
    clipboard = json.loads(mcp_timeline.copy_segment_tool(path, 1.0, 3.0, ["host"]))
    mcp_timeline.paste_segment_tool(path, 5.0, clipboard, mode="gap")
    assert _layout(path) == [
        ("guest", 0.0, 0.0, 8.0),
        ("host", 0.0, 0.0, 4.0),
        ("host", 4.0, 6.0, 7.0),
        ("host", 5.0, 1.0, 3.0),
        ("host", 7.0, 9.0, 10.0),
    ]
    assert _journal_types(path) == ["PasteSegment"]


def _on_disk(path: str) -> tuple[bytes, list[str], dict]:
    """Everything a paste could write: the project file, the command journal, the history index."""
    return (
        Path(path).read_bytes(),
        _journal_types(path),
        load_project(Path(path)).history.model_dump(mode="json"),
    )


_BAD_CLIPBOARDS = {
    "paste_unknown_track": {"track_id": "ghost", "source_start": 1.0, "source_end": 3.0},
    "paste_unknown_source": {
        "track_id": "host",
        "source_id": "ghost",
        "source_start": 1.0,
        "source_end": 3.0,
    },
    "paste_bad_range": {"track_id": "host", "source_start": 1.0, "source_end": 99.0},
}


@pytest.mark.parametrize("code", sorted(_BAD_CLIPBOARDS))
def test_paste_segment_tool_rejects_a_bad_clipboard_and_writes_nothing(tmp_path, sample_wav, code):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, sample_wav)
    before = _on_disk(path)
    clipboard = {"duration": 2.0, "extracts": [_BAD_CLIPBOARDS[code]]}
    with pytest.raises(ValueError, match=f"^{code}: "):
        mcp_timeline.paste_segment_tool(path, 4.0, clipboard)
    assert _on_disk(path) == before


def test_cli_paste_segment_rejects_a_bad_clipboard_and_writes_nothing(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, sample_wav)
    before = _on_disk(path)
    clipboard = json.dumps({"duration": 2.0, "extracts": [_BAD_CLIPBOARDS["paste_unknown_track"]]})
    result = CliRunner().invoke(
        app,
        ["edit", "paste-segment", "--project", path, "--at", "4", "--clipboard", "-"],
        input=clipboard,
    )
    assert result.exit_code != 0
    assert "paste_unknown_track: " in result.output
    assert _on_disk(path) == before


def test_paste_segment_document_command_rejects_a_bad_clipboard_and_writes_nothing(
    tmp_path, sample_wav
):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, sample_wav)
    before = _on_disk(path)
    payload = {
        "insert_at": 4.0,
        "duration": 2.0,
        "extracts": [_BAD_CLIPBOARDS["paste_bad_range"]],
        "mode": "ripple",
    }
    with pytest.raises(ValueError, match="paste_bad_range: "):
        submit_host_document_command(path, "PasteSegment", payload)
    assert _on_disk(path) == before


def test_cli_copy_then_paste_segment_is_undoable(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, sample_wav)
    before = _layout(path)
    runner = CliRunner()
    copied = runner.invoke(
        app, ["edit", "copy-segment", "--project", path, "--start", "1", "--end", "3"]
    )
    assert copied.exit_code == 0, copied.output
    pasted = runner.invoke(
        app,
        ["edit", "paste-segment", "--project", path, "--at", "8", "--clipboard", "-"],
        input=copied.output,
    )
    assert pasted.exit_code == 0, pasted.output
    assert json.loads(pasted.output)["operation"] == "paste_segment"
    assert _layout(path) == [*before, ("host", 8.0, 1.0, 3.0)]
    assert _journal_types(path) == ["PasteSegment"]
    assert runner.invoke(app, ["undo", "--project", path]).exit_code == 0
    assert _layout(path) == before


@pytest.mark.parametrize("role", [TrackRole.MUSIC, TrackRole.SFX])
def test_cli_gap_paste_reuses_auxiliary_media_without_moving_dialogue(
    tmp_path, ten_second_silence_wav, role
):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_lanes(path, ten_second_silence_wav)
    project_path = Path(path)
    project = load_project(project_path)
    shutil.copyfile(ten_second_silence_wav, project_path.parent / "raw" / "cue.wav")
    project.tracks.append(Track(id="cue", label="Cue", role=role))
    project.sources.append(SourceRecording(id="cue-source", path="raw/cue.wav", duration_sec=10))
    project.clips.append(
        Clip(
            id="original-cue",
            track_id="cue",
            source_id="cue-source",
            source_start=1,
            source_end=2,
            timeline_start=0,
        )
    )
    save_project(project, project_path)
    before = _layout(path)
    runner = CliRunner()
    copied = runner.invoke(
        app,
        [
            "edit",
            "copy-segment",
            "--project",
            path,
            "--tracks",
            "cue",
            "--start",
            "0",
            "--end",
            "1",
        ],
    )
    assert copied.exit_code == 0, copied.output

    def paste(at, mode):
        return runner.invoke(
            app,
            [
                "edit",
                "paste-segment",
                "--project",
                path,
                "--at",
                at,
                "--clipboard",
                "-",
                "--mode",
                mode,
            ],
            input=copied.stdout,
        )

    before_refusal = _on_disk(path)
    ripple = paste("3", "ripple")
    assert ripple.exit_code != 0
    assert "paste_unknown_track" in ripple.output
    assert _on_disk(path) == before_refusal

    first = paste("3", "gap")
    assert first.exit_code == 0, first.output
    after_first = sorted([*before, ("cue", 3.0, 1.0, 2.0)])
    assert _layout(path) == after_first
    second = paste("6", "gap")
    assert second.exit_code == 0, second.output
    assert _layout(path) == sorted([*after_first, ("cue", 6.0, 1.0, 2.0)])
    placements = [clip for clip in load_project(project_path).clips if clip.track_id == "cue"]
    assert {clip.source_id for clip in placements} == {"cue-source"}
    assert len({clip.id for clip in placements}) == 3
    assert _journal_types(path) == ["PasteSegment", "PasteSegment"]

    assert runner.invoke(app, ["undo", "--project", path]).exit_code == 0
    assert _layout(path) == after_first
    assert runner.invoke(app, ["undo", "--project", path]).exit_code == 0
    assert _layout(path) == before


def test_cli_delete_clips_is_undoable(tmp_path, ten_second_silence_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    runner = CliRunner()
    result = runner.invoke(
        app, ["edit", "delete-clips", "--project", path, "--ids", "c1", "--mode", "ripple"]
    )
    assert result.exit_code == 0, result.output
    assert _clip_starts(path) == {"c2": 0.0}
    assert _journal_types(path) == ["DeleteClip"]
    assert runner.invoke(app, ["undo", "--project", path]).exit_code == 0
    assert _clip_starts(path) == {"c1": 0.0, "c2": 4.0}


def test_timeline_edit_tools_journal_through_the_document_plane(tmp_path, ten_second_silence_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    mcp_timeline.set_join_mode_tool(path, "c2", "cut")
    mcp_timeline.set_clip_join_tool(path, "c1", "c2", "fade", 20)
    mcp_timeline.add_chapter_tool(path, 2.0, "Intro")
    mcp_timeline.move_segment_tool(path, 0.0, 1.0, 3.0)
    mcp_timeline.duplicate_segment_tool(path, 0.0, 1.0, 5.0)
    mcp_timeline.add_effect_tool(path, track_id="host", effect="agate")
    mcp_timeline.set_effect_bypass_tool(path, 0, True, track_id="host")
    mcp_timeline.remove_effect_tool(path, track_id="host", effect="agate")
    mcp_transcript.apply_low_audibility_suppression_tool(path, words=[])
    assert _journal_types(path) == [
        "SetJoinMode",
        "SetClipJoin",
        "ProposeChapter",
        "MoveSegment",
        "DuplicateSegment",
        "AddEffect",
        "SetEffectBypass",
        "RemoveEffect",
        "SuppressLowAudibility",
    ]
    assert load_project(Path(path)).chapters == []
    assert [e.chapter_proposal.title for e in load_project(Path(path)).edit_decisions] == ["Intro"]


def test_ripple_delete_and_insert_gap_journal_through_the_document_plane(
    tmp_path, ten_second_silence_wav
):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    gap = json.loads(mcp_timeline.insert_gap_tool(path, 1.0, 0.5))
    cut = json.loads(mcp_timeline.ripple_delete_tool(path, 3.0, 4.0, use_inaudible_opt=False))
    assert gap["operation"] == "insert_gap"
    assert cut["operation"] == "ripple_delete"
    assert _journal_types(path) == ["InsertGap", "CutRange"]


def test_move_by_text_journals_through_the_document_plane(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_transcribed(path, sample_wav)
    moved = json.loads(mcp_timeline.move_by_text_tool(path, "hello", "world", position="before"))
    assert moved["operation"] == "move_segment"
    assert _journal_types(path) == ["MoveByText"]


def test_transcript_batch_tools_journal_and_keep_their_codes(tmp_path, sample_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_transcribed(path, sample_wav)
    transcript_refine_waive_tool(path, "probe")
    before_seq = _journal_seq(path)
    cleaned = json.loads(
        mcp_transcript.apply_transcript_cleanup_tool(
            path, "host", {"words": [{"word_index": 0, "text": "hi"}]}
        )
    )
    verified = json.loads(
        mcp_transcript.verify_transcript_tool(path, "host", [{"word_index": 1, "text": "earth"}])
    )
    assert cleaned == {"track_id": "host", "applied": 1}
    assert verified == {"verified": 1}
    assert _journal_types(path, after=before_seq) == [
        "ApplyTranscriptCleanup",
        "VerifyTranscript",
    ]
    with pytest.raises(ValueError) as caught:
        mcp_transcript.apply_transcript_cleanup_tool(
            path, "host", {"words": [{"word_index": 99, "text": "x"}]}
        )
    assert caught.value.code == "word_index_out_of_range"
    with pytest.raises(ValueError) as bad_item:
        mcp_transcript.verify_transcript_tool(path, "host", [{"word_index": 1}])
    assert "text" in str(bad_item.value)
    assert _journal_types(path, after=before_seq) == [
        "ApplyTranscriptCleanup",
        "VerifyTranscript",
    ]


def test_ripple_delete_keeps_its_coded_errors(tmp_path, ten_second_silence_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    with pytest.raises(ValueError) as caught:
        mcp_timeline.ripple_delete_tool(path, 2.0, 1.0)
    assert caught.value.code == "range_end_before_start"
    with pytest.raises(ValueError) as nan_caught:
        mcp_timeline.ripple_delete_tool(path, float("nan"), 1.0)
    assert nan_caught.value.code == "range_end_before_start"
    assert _journal_types(path) == []


@pytest.mark.parametrize(
    "call",
    [
        lambda path: mcp_timeline.set_join_mode_tool(path, "nope", "cut"),
        lambda path: mcp_timeline.set_clip_join_tool(path, "nope", "c2", "cut"),
        lambda path: mcp_timeline.delete_clips_tool(path, ["nope"]),
    ],
)
def test_document_plane_keeps_the_handlers_error_code(tmp_path, ten_second_silence_wav, call):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    with pytest.raises(ValueError) as caught:
        call(path)
    assert getattr(caught.value, "code", None) == "clip_not_found"


def test_staged_cut_tools_journal_through_the_document_plane(tmp_path, ten_second_silence_wav):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    mcp_edits.cut_time_range_tool(path, "host", 1.0, 2.0)
    assert _journal_types(path) == ["StageTimeRangeCut"]
    pending = load_project(Path(path)).edit_decisions
    assert [e.track_id for e in pending] == ["host"]


def test_cut_text_match_returns_its_own_staged_cut_when_another_writer_commits_after_it(
    tmp_path, ten_second_silence_wav, monkeypatch
):
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _seed_two_clips(path, ten_second_silence_wav)
    project = load_project(Path(path))
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="beta" if i % 3 == 0 else "word", start=i + 0.1, end=i + 0.5)
                for i in range(8)
            ],
        )
    ]
    save_project(project, Path(path))
    transcript_refine_waive_tool(path, "probe")
    submit = mcp_edits.submit_host_command_result

    def submit_then_other_writer(*args, **kwargs):
        result = submit(*args, **kwargs)
        for i in range(5):
            submit(
                path,
                "StageTimeRangeCut",
                {
                    "track_id": "host",
                    "start": 0.7 + i * 1.7,
                    "end": 0.9 + i * 1.7,
                    "reason": "OTHER",
                },
            )
        return result

    monkeypatch.setattr(mcp_edits, "submit_host_command_result", submit_then_other_writer)
    returned = json.loads(
        mcp_edits.cut_text_match_tool(path, "beta", track_id="host", use_inaudible_opt=False)
    )
    assert any(e["reason"].startswith("nl:match") for e in returned["edits"])


@pytest.mark.asyncio
async def test_episode_create_unknown_user_names_the_user(tmp_path):
    from mcp.client import Client

    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool("episode_create", {"workspace_dir": "~baduser2168q/x"})
    assert result.is_error is True
    assert result.structured_content["error_code"] == "project_path_invalid"
    assert "baduser2168q" in result.structured_content["error"]


@pytest.mark.asyncio
async def test_episode_create_refuses_relative_workspace_dir(tmp_path, monkeypatch):
    from mcp.client import Client

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool("episode_create", {"workspace_dir": "relative/dir"})
    assert result.is_error is True
    assert result.structured_content["ok"] is False
    assert result.structured_content["error_code"] == "project_path_invalid"
    assert "relative/dir" in result.structured_content["error"]
    assert list(cwd.iterdir()) == []

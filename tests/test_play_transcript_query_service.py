"""Unit and characterization tests for ``services.document.play.play_transcript_query``."""

from __future__ import annotations

from pathlib import Path
from shutil import copyfile
from unittest.mock import patch

from podcast_mcp.edits.transcript_search import TranscriptMatch
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    MediaAsset,
    Track,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, PlayRequest, PlayService
from podcast_mcp.services.document.play import PlayResult


class _StubEditService:
    def __init__(self, matches: list[TranscriptMatch]) -> None:
        self._matches = matches

    def search(self, _query: str) -> list[TranscriptMatch]:
        return self._matches


def test_play_transcript_query_service_error_paths(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)

    missing = svc.play_transcript_query("absent", dry_run=True)
    assert missing == {
        "ok": False,
        "query": "absent",
        "error_code": "no_transcript_matches",
        "error": (
            "no transcript matches for 'absent'; "
            "try broader keywords or call search_transcript_tool first"
        ),
    }

    proj = load_project(minimal_project)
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
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)

    neg_idx = svc.play_transcript_query("hello", match_index=-1, dry_run=True)
    assert neg_idx["ok"] is False
    assert neg_idx["error_code"] == "match_index_out_of_range"
    assert neg_idx["match_index"] == -1
    assert neg_idx["match_count"] == 1

    hi_idx = svc.play_transcript_query("hello", match_index=3, dry_run=True)
    assert hi_idx["ok"] is False
    assert hi_idx["error_code"] == "match_index_out_of_range"
    assert hi_idx["match_index"] == 3
    assert hi_idx["match_count"] == 1


def test_play_transcript_query_service_removed_and_timeline_spans(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws_dir = minimal_project.parent
    raw_dest = ws_dir / "raw" / "host.wav"
    raw_dest.parent.mkdir(parents=True, exist_ok=True)
    copyfile(sample_wav, raw_dest)
    proj = load_project(minimal_project)
    proj.timeline.tracks.append(
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))
    )
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)

    removed_match = TranscriptMatch(
        track_id="host",
        source_id=None,
        start=0.01,
        end=0.02,
        text="cut line",
        speaker="Host",
        timeline_start=None,
        timeline_end=None,
    )
    refused = svc.play_transcript_query(
        "cut",
        dry_run=True,
        edit_service=_StubEditService([removed_match]),
    )
    assert refused["ok"] is False
    assert refused["error_code"] == "match_removed_from_timeline"
    assert refused["match_count"] == 1

    raw_played = svc.play_transcript_query(
        "cut",
        padding_sec=0.05,
        processed=False,
        dry_run=True,
        edit_service=_StubEditService([removed_match]),
    )
    assert raw_played["ok"] is True
    assert raw_played["play"]["tier"] == "raw"
    assert raw_played["play"]["source"] == "track:host"
    assert Path(raw_played["play"]["wav"]).is_file()

    placed_match = TranscriptMatch(
        track_id="host",
        source_id=None,
        start=1.0,
        end=2.5,
        text="kept line",
        speaker="Host",
        timeline_start=0.5,
        timeline_end=2.0,
    )
    fake_result = PlayResult(
        wav_path=Path("/tmp/kept.wav"),
        player_cmd=None,
        source_label="track:host",
        start_sec=0.0,
        end_sec=3.5,
        tier="raw",
        render_busy=False,
    )
    with patch.object(PlayService, "play", return_value=fake_result) as mock_play:
        played = svc.play_transcript_query(
            "kept",
            padding_sec=1.5,
            processed=False,
            dry_run=True,
            rerender=True,
            edit_service=EditService(ws),
        )
        # Exercise direct placed-match call with stubbed search.
        played_placed = svc.play_transcript_query(
            "kept",
            padding_sec=1.5,
            processed=False,
            dry_run=True,
            rerender=True,
            edit_service=_StubEditService([placed_match]),
        )
    assert played["ok"] is False and played["error_code"] == "no_transcript_matches"
    assert played_placed["ok"] is True
    assert played_placed["play"]["source"] == "track:host"
    mock_play.assert_called_once_with(
        PlayRequest(
            source="track:host",
            start_sec=0.0,
            end_sec=3.5,
            raw=True,
            rerender=True,
        ),
        dry_run=True,
    )

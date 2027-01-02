from pathlib import Path

import pytest

from combined_contract_helpers import (
    STALE_COMBINED,
    State,
    build_project,
    head_snapshot_combined,
    merged,
    open_workspace,
    saved_combined,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import TimelineService, TranscriptService
from podcast_mcp.services.document_sync.projection_assembler import _raw_transcript


@pytest.mark.parametrize("state", [State.STALE, State.NONE])
def test_insert_gap_preserves_stored_transcript(
    tmp_path: Path, ten_second_silence_wav: Path, state: State
) -> None:
    ws = open_workspace(tmp_path / "ep", ten_second_silence_wav, state)
    before = ws.project.combined_transcript
    with write_grant(WriteGrantKind.DISPATCHER):
        TimelineService(ws).insert_gap(2.0, 1.0)
    assert ws.project.combined_transcript == before
    assert saved_combined(ws) == before
    assert head_snapshot_combined(ws) == before


def test_foreign_words_do_not_repair_this_project(
    tmp_path: Path, ten_second_silence_wav: Path
) -> None:
    ws = open_workspace(tmp_path / "ep", ten_second_silence_wav, State.STALE)
    foreign = build_project(tmp_path / "other", ten_second_silence_wav, State.FRESH)

    def change(project: EpisodeProject) -> None:
        project.timeline.clips[0].timeline_start = 0.0
        foreign.transcripts[0].words[0].text = "elsewhere"

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "after", change)
    assert ws.project.combined_transcript == STALE_COMBINED
    assert saved_combined(ws) == STALE_COMBINED
    assert head_snapshot_combined(ws) == STALE_COMBINED


def test_read_projection_never_initializes_missing_combined(
    tmp_path: Path, ten_second_silence_wav: Path
) -> None:
    ws = open_workspace(tmp_path / "ep", ten_second_silence_wav, State.NONE)
    expected = merged(ws.project)
    view = _raw_transcript(ws)
    assert view is not None
    assert [x["text"] for x in view["utterances"]] == [x.text for x in expected.utterances]
    assert ws.project.combined_transcript is None
    assert saved_combined(ws) is None


def test_export_does_not_repair_stored_stale_combined(
    tmp_path: Path, ten_second_silence_wav: Path
) -> None:
    ws = open_workspace(tmp_path / "ep", ten_second_silence_wav, State.STALE)
    with write_grant(WriteGrantKind.DISPATCHER):
        result = TranscriptService(ws).export(["readable.txt"], with_text=True)
    assert result.text and "hello there friend" in result.text
    assert ws.project.combined_transcript == STALE_COMBINED
    assert saved_combined(ws) == STALE_COMBINED


def test_last_source_removal_publishes_explicit_empty(
    tmp_path: Path, ten_second_silence_wav: Path
) -> None:
    ws = open_workspace(tmp_path / "ep", ten_second_silence_wav, State.STALE)

    def change(project: EpisodeProject) -> None:
        project.transcripts = []

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "after", change)
    combined = ws.project.combined_transcript
    assert combined is not None and not combined.utterances
    assert saved_combined(ws) == combined
    assert head_snapshot_combined(ws) == combined


def test_explicit_pipeline_merge_initializes_and_mirrors(
    tmp_path: Path, ten_second_silence_wav: Path
) -> None:
    from podcast_mcp.services.pipeline import PipelineService

    ws = open_workspace(tmp_path / "ep", ten_second_silence_wav, State.NONE)
    with write_grant(WriteGrantKind.DISPATCHER):
        PipelineService(ws).run(only_step="merge_transcript")
    expected = merged(ws.project)
    assert ws.project.combined_transcript == expected
    assert saved_combined(ws) == expected
    assert head_snapshot_combined(ws) == expected


def test_pipeline_merge_preserves_legacy_combined_only(
    tmp_path: Path, ten_second_silence_wav: Path
) -> None:
    from podcast_mcp.services.pipeline import PipelineService

    ws = open_workspace(
        tmp_path / "ep",
        ten_second_silence_wav,
        State.STALE,
        arrange=lambda project: setattr(project, "transcripts", []),
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        PipelineService(ws).run(only_step="merge_transcript")
    assert ws.project.combined_transcript == STALE_COMBINED
    assert saved_combined(ws) == STALE_COMBINED
    assert head_snapshot_combined(ws) == STALE_COMBINED

"""The Part range on the CLI and MCP export tools; real-ffmpeg CLI output is in test_export_part."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import ANY, patch

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.export.part import PartExport
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
from podcast_mcp.services.pipeline import AudioExportResult
from podcast_mcp.util.coded_error import CodedValueError

runner = CliRunner()

pytestmark = pytest.mark.unscoped_ok


def _part(tmp_path: Path) -> PartExport:
    return PartExport(
        2,
        10.0,
        70.0,
        [tmp_path / "Show - Part 2.mp3"],
        {"integrated_lufs": -16.0},
        [],
        MasterTarget(),
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return Path(mcp_server.episode_create(str(tmp_path / "ws")))


def test_cli_start_and_end_export_a_part_and_none_exports_the_episode(tmp_path, project) -> None:
    with patch("podcast_mcp.cli.pipeline.PipelineService") as service:
        service.return_value.export_part.return_value = _part(tmp_path)
        service.return_value.export_audio.return_value = AudioExportResult(
            [tmp_path / "out.mp3"], None
        )
        base = ["pipeline", "export-audio", "--project", str(project)]
        part = runner.invoke(app, [*base, "--start", "10", "--end", "70"])
        whole = runner.invoke(app, base)

    assert part.exit_code == 0 and whole.exit_code == 0
    service.return_value.export_part.assert_called_once_with(10.0, 70.0, None, cancel_check=ANY)
    service.return_value.export_audio.assert_called_once()
    assert json.loads(part.stdout)["part"]["number"] == 2


@pytest.mark.parametrize("flags", [["--start", "10"], ["--end", "70"]])
def test_cli_one_of_start_and_end_is_refused(project, flags) -> None:
    with patch("podcast_mcp.cli.pipeline.PipelineService") as service:
        result = runner.invoke(app, ["pipeline", "export-audio", "--project", str(project), *flags])

    assert result.exit_code == 2
    assert "both a start and an end" in result.output
    service.return_value.export_part.assert_not_called()
    service.return_value.export_audio.assert_not_called()


def test_mcp_start_and_end_reach_export_part(tmp_path, project) -> None:
    with patch("podcast_mcp.mcp.tools.pipeline.PipelineService") as service:
        service.return_value.export_part.return_value = _part(tmp_path)
        out = json.loads(
            mcp_pipeline.export_audio_tool(
                str(project), formats=[{"ext": "mp3"}], start_s=10.0, end_s=70.0
            )
        )

    service.return_value.export_part.assert_called_once_with(
        10.0, 70.0, [{"ext": "mp3"}], cancel_check=ANY
    )
    service.return_value.export_audio.assert_not_called()
    assert out["part"]["start_s"] == 10.0
    assert out["file_ids"] == ["Show - Part 2.mp3"]


@pytest.mark.parametrize("given", [{"start_s": 10.0}, {"end_s": 70.0}])
def test_mcp_one_of_start_and_end_is_refused(project, given) -> None:
    with patch("podcast_mcp.mcp.tools.pipeline.PipelineService") as service:
        with pytest.raises(CodedValueError) as refused:
            mcp_pipeline.export_audio_tool(str(project), **given)

    assert refused.value.code == "export_range_invalid"
    service.return_value.export_part.assert_not_called()
    service.return_value.export_audio.assert_not_called()

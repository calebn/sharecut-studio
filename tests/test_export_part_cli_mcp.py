"""The Part range on the CLI and MCP export tools; real-ffmpeg CLI output is in test_export_part."""

from __future__ import annotations

import json
import re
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
from podcast_mcp.util.coded_error import CodedFileExistsError, CodedValueError

runner = CliRunner()

pytestmark = pytest.mark.unscoped_ok

_BASE = ["pipeline", "export-audio", "--project"]


def _part(tmp_path: Path) -> PartExport:
    return PartExport(
        2,
        "Show - Part 2",
        10.0,
        70.0,
        [tmp_path / "Show - Part 2.mp3"],
        {"integrated_lufs": -16.0},
        [],
        MasterTarget(),
        [],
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
    service.return_value.export_part.assert_called_once_with(
        10.0, 70.0, None, name=None, overwrite=False, cancel_check=ANY, replaceable=None
    )
    service.return_value.export_audio.assert_called_once()
    assert json.loads(part.stdout)["part"]["number"] == 2


@pytest.mark.parametrize("flags", [["--start", "10"], ["--end", "70"]])
def test_cli_one_of_start_and_end_is_refused(project, flags) -> None:
    with patch("podcast_mcp.cli.pipeline.PipelineService") as service:
        result = runner.invoke(app, ["pipeline", "export-audio", "--project", str(project), *flags])

    assert result.exit_code == 2
    assert "both a start and an end" in _flat(result.output)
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
        10.0, 70.0, [{"ext": "mp3"}], name=None, overwrite=False, cancel_check=ANY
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


def test_cli_name_and_overwrite_reach_export_part(tmp_path, project) -> None:
    with patch("podcast_mcp.cli.pipeline.PipelineService") as service:
        service.return_value.export_part.return_value = _part(tmp_path)
        result = runner.invoke(
            app,
            [
                *_BASE,
                str(project),
                "--start",
                "10",
                "--end",
                "70",
                "--name",
                "Interview",
                "--overwrite",
            ],
        )

    assert result.exit_code == 0
    service.return_value.export_part.assert_called_once_with(
        10.0, 70.0, None, name="Interview", overwrite=True, cancel_check=ANY, replaceable=None
    )


@pytest.fixture(autouse=True)
def _wide_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wide terminal, so rich does not wrap the error box mid-phrase."""
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("TERMINAL_WIDTH", "200")


def _flat(output: str) -> str:
    """The error box's text on one line, without colour codes or its border."""
    plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
    return " ".join(plain.replace("\u2502", " ").split())


@pytest.mark.parametrize("flags", [["--name", "X"], ["--overwrite"]])
def test_cli_name_or_overwrite_without_a_range_is_a_bad_parameter(project, flags) -> None:
    with patch("podcast_mcp.cli.pipeline.PipelineService") as service:
        result = runner.invoke(app, ["pipeline", "export-audio", "--project", str(project), *flags])

    assert result.exit_code == 2
    shown = _flat(result.output)
    assert "give a start and an end" in shown
    assert "--start and --end: " not in shown
    assert "Missing --start and --end" in shown
    service.return_value.export_part.assert_not_called()
    service.return_value.export_audio.assert_not_called()


def test_cli_half_a_range_names_the_missing_flag(project) -> None:
    result = runner.invoke(
        app, ["pipeline", "export-audio", "--project", str(project), "--start", "5"]
    )

    assert result.exit_code == 2
    shown = _flat(result.output)
    assert "Give both a start and an end" in shown
    assert "Missing --end" in shown


def test_mcp_name_and_overwrite_reach_export_part(tmp_path, project) -> None:
    with patch("podcast_mcp.mcp.tools.pipeline.PipelineService") as service:
        service.return_value.export_part.return_value = _part(tmp_path)
        mcp_pipeline.export_audio_tool(
            str(project), start_s=10.0, end_s=70.0, name="Interview", overwrite=True
        )

    service.return_value.export_part.assert_called_once_with(
        10.0, 70.0, None, name="Interview", overwrite=True, cancel_check=ANY
    )


@pytest.mark.parametrize("given", [{"name": "X"}, {"overwrite": True}])
def test_mcp_name_or_overwrite_without_a_range_is_refused(project, given) -> None:
    with patch("podcast_mcp.mcp.tools.pipeline.PipelineService") as service:
        with pytest.raises(CodedValueError) as refused:
            mcp_pipeline.export_audio_tool(str(project), **given)

    assert refused.value.code == "export_part_options_need_range"
    service.return_value.export_part.assert_not_called()


def test_cli_and_mcp_report_the_same_code_for_an_existing_name(project) -> None:
    taken = CodedFileExistsError("exists", code="export_part_name_exists")
    with patch("podcast_mcp.cli.pipeline.PipelineService") as service:
        service.return_value.export_part.side_effect = taken
        result = runner.invoke(
            app,
            [*_BASE, str(project), "--start", "10", "--end", "70", "--name", "X"],
        )
    with patch("podcast_mcp.mcp.tools.pipeline.PipelineService") as service:
        service.return_value.export_part.side_effect = taken
        with pytest.raises(CodedFileExistsError) as refused:
            mcp_pipeline.export_audio_tool(str(project), start_s=10.0, end_s=70.0, name="X")

    assert result.exit_code != 0
    assert "(code export_part_name_exists)" in _flat(result.output)
    assert refused.value.code == "export_part_name_exists"

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage, RemoteCopy
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.util.coded_error import CodedFileNotFoundError

SHA = "a" * 64


@pytest.fixture(autouse=True)
def _dispatcher_grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _freed_project(tmp_path: Path, sample_wav: Path, *, released: bool) -> tuple[str, Path]:
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    mcp_server.track_add(path, "host", str(sample_wav), role="dialogue")
    made = load_project(Path(path))
    clip = made.clips[0]
    remote = RemoteCopy(
        profile="studio",
        key="originals/x/a.wav",
        sha256=SHA,
        size_bytes=4,
        released=released,
        verified_at="2026-01-01T00:00:00+00:00",
    )
    gone = made.raw_dir() / "gone.wav"
    source = SourceRecording(
        id="gone",
        path=f"raw/{gone.name}",
        storage=MediaStorage(mode="copy", sha256=SHA, size_bytes=4, remote=remote),
    )
    made.sources.append(source)
    clip.source_id = "gone"
    save_project(made)
    return path, gone


def test_bounce_of_a_freed_source_is_a_coded_error_in_the_cli_and_mcp(
    tmp_path: Path, sample_wav: Path
) -> None:
    path, _ = _freed_project(tmp_path, sample_wav, released=True)

    with pytest.raises(CodedFileNotFoundError) as raised:
        mcp_pipeline.bounce_audio_tool(path, formats=["wav"])
    assert raised.value.code == "source_released"
    assert "restore-local" in str(raised.value)

    result = CliRunner().invoke(app, ["pipeline", "bounce", "--project", path, "--tracks", "host"])
    assert result.exit_code != 0
    assert "source_released" in result.output or "restore-local" in result.output
    assert "Traceback" not in result.output


def test_an_ordinary_missing_source_keeps_the_plain_file_error(
    tmp_path: Path, sample_wav: Path
) -> None:
    path, _ = _freed_project(tmp_path, sample_wav, released=False)

    with pytest.raises(FileNotFoundError, match="is missing") as raised:
        mcp_pipeline.bounce_audio_tool(path, formats=["wav"])
    assert not isinstance(raised.value, CodedFileNotFoundError)
    assert json.dumps(str(raised.value))

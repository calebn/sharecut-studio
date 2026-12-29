"""Unit tests for ``podcast_mcp.services.support.setup_ops``."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.services.support import (
    GlobalSkillsMissingError,
    WhisperPreferenceError,
    WhisperPreferenceWriteError,
    build_doctor_bundle,
    collect_setup_environment,
    link_global_skills,
    save_whisper_preference,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError


def test_save_whisper_preference_maps_validation_and_os_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    assert save_whisper_preference("small.en") == "small.en"

    with pytest.raises(WhisperPreferenceError):
        save_whisper_preference("not-a-model")

    def deny(_model: str) -> str:
        raise PermissionError(13, "denied")

    monkeypatch.setattr("podcast_mcp.services.support.setup_ops.persist_whisper_model", deny)
    with pytest.raises(WhisperPreferenceWriteError, match="Couldn't save the Whisper model"):
        save_whisper_preference("small.en")


def test_collect_setup_environment_handles_missing_ffprobe_and_mcp_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    repo = tmp_path / "repo"
    (repo / ".agents").mkdir(parents=True)
    mcp_json = repo / ".agents" / "mcp.json"
    mcp_json.write_text("{}", encoding="utf-8")

    with (
        patch("podcast_mcp.services.support.setup_ops.repo_root", return_value=repo),
        patch(
            "podcast_mcp.services.support.setup_ops.FFmpegEngine.check_available",
            side_effect=FFmpegPairResolutionError("ffprobe pair broken"),
        ),
    ):
        report = collect_setup_environment()

    assert report.cache_path == tmp_path / "cache"
    assert report.ffmpeg_ok is False
    assert "ffprobe pair broken" in report.ffmpeg_message
    assert report.mcp_config_path == mcp_json
    assert any(entry.model_id == "whisper" for entry in report.models)

    mcp_json.unlink()
    with (
        patch("podcast_mcp.services.support.setup_ops.repo_root", return_value=repo),
        patch(
            "podcast_mcp.services.support.setup_ops.FFmpegEngine.check_available",
            return_value=(True, "ffmpeg 9.0.2"),
        ),
    ):
        without_cfg = collect_setup_environment()
    assert without_cfg.ffmpeg_ok is True
    assert without_cfg.mcp_config_path is None


def test_link_global_skills_missing_and_replacement(tmp_path: Path) -> None:
    empty_repo = tmp_path / "empty-repo"
    empty_repo.mkdir()
    with (
        patch("podcast_mcp.services.support.setup_ops.repo_root", return_value=empty_repo),
        pytest.raises(GlobalSkillsMissingError, match="No skills to link"),
    ):
        link_global_skills(home=tmp_path / "home")

    repo = tmp_path / "repo"
    skill_dir = repo / ".agents" / "skills" / "sample-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("ok", encoding="utf-8")
    (repo / ".agents" / "skills" / "README.md").write_text("skip", encoding="utf-8")

    home = tmp_path / "home"
    stale_dir = home / ".agents" / "skills"
    stale_dir.mkdir(parents=True)
    (stale_dir / "sample-skill").symlink_to(tmp_path / "nowhere")

    with patch("podcast_mcp.services.support.setup_ops.repo_root", return_value=repo):
        linked = link_global_skills(home=home)

    assert len(linked) == 1
    assert linked[0].is_symlink()
    assert linked[0].resolve() == skill_dir.resolve()
    assert not (stale_dir / "README.md").exists()


def test_build_doctor_bundle_with_and_without_project(
    minimal_project: Path,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "bundles"
    without_project = build_doctor_bundle(None, out=out_dir)
    assert without_project.path.is_file()

    with_project = build_doctor_bundle(minimal_project, out=out_dir)
    assert with_project.path.is_file()

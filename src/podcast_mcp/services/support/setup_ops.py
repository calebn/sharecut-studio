"""Support-layer orchestration for setup probing, global skills linking, and doctor bundles."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import cache_dir, repo_root
from podcast_mcp.engines import FFmpegEngine
from podcast_mcp.services.pipeline import (
    MODELS,
    model_status,
    persist_whisper_model,
    resolve_whisper_model,
    video_models,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedError, CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.support.diagnostics import BundleReport


class WhisperPreferenceError(CodedValueError):
    """Whisper model preference name is invalid."""

    code = "invalid_whisper_model"


class WhisperPreferenceWriteError(CodedError):
    """Machine Whisper model preference could not be written."""

    code = "whisper_preference_write_failed"


class GlobalSkillsMissingError(CodedError):
    """Repository skill sources are absent in this installation."""

    code = "global_skills_missing"


@dataclass(frozen=True, slots=True)
class SetupModelEntry:
    """One model readiness entry collected for ``podcast setup``."""

    model_id: str
    purpose: str
    status: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class SetupEnvironmentReport:
    """Collected environment state reported by ``podcast setup``."""

    cache_path: Path
    python_version: str
    ffmpeg_ok: bool
    ffmpeg_message: str
    models: tuple[SetupModelEntry, ...]
    mcp_config_path: Path | None


def save_whisper_preference(whisper_model: str) -> str:
    """Ensure cache directory exists and persist the machine Whisper model preference."""
    cache_dir()
    try:
        return persist_whisper_model(whisper_model)
    except ValueError as exc:
        raise WhisperPreferenceError(str(exc)) from exc
    except OSError as exc:
        raise WhisperPreferenceWriteError(
            f"Couldn't save the Whisper model preference: {exc}"
        ) from exc


def collect_setup_environment() -> SetupEnvironmentReport:
    """Probe cache, FFmpeg availability, model readiness, and repo MCP config."""
    cache_path = cache_dir()
    try:
        ffmpeg_ok, ffmpeg_message = FFmpegEngine().check_available()
    except FFmpegPairResolutionError as exc:
        ffmpeg_ok, ffmpeg_message = False, str(exc)

    whisper = resolve_whisper_model()
    models = tuple(
        SetupModelEntry(
            model_id=spec.id,
            purpose=spec.purpose,
            status=model_status(spec.id, whisper if spec.id == "whisper" else None),
        )
        for spec in (*MODELS, *video_models())
    )
    mcp_config = repo_root() / ".agents" / "mcp.json"
    return SetupEnvironmentReport(
        cache_path=cache_path,
        python_version=sys.version.split()[0],
        ffmpeg_ok=ffmpeg_ok,
        ffmpeg_message=ffmpeg_message,
        models=models,
        mcp_config_path=mcp_config if mcp_config.is_file() else None,
    )


def link_global_skills(*, home: Path | None = None) -> tuple[Path, ...]:
    """Symlink repository skills into ``~/.agents/skills/`` (replacing stale links)."""
    src_root = repo_root() / ".agents" / "skills"
    if not src_root.is_dir():
        raise GlobalSkillsMissingError(
            "No skills to link: skills ship with the repository checkout, not the installed package."
        )
    dest_root = (home if home is not None else Path.home()) / ".agents" / "skills"
    dest_root.mkdir(parents=True, exist_ok=True)
    linked: list[Path] = []
    for skill_dir in src_root.iterdir():
        if not skill_dir.is_dir():
            continue
        dest = dest_root / skill_dir.name
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        dest.symlink_to(skill_dir.resolve())
        linked.append(dest)
    return tuple(linked)


def build_doctor_bundle(project: Path | None, *, out: Path | None = None) -> BundleReport:
    """Open *project* if supplied and write a sanitized support diagnostics zip."""
    from podcast_mcp.project.io import adopt_retired_entry_file, open_project
    from podcast_mcp.services.support.diagnostics import DiagnosticsService, default_bundle_dir

    ep = None
    if project is not None:
        _, ep = open_project(adopt_retired_entry_file(project))
    return DiagnosticsService().build_bundle(
        ep,
        out_dir=out.expanduser() if out is not None else default_bundle_dir(),
    )

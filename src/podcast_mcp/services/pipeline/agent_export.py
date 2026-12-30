"""An assistant's pipeline run while the host is not reviewing its edits.

Its steps apply at once. Its export runs afterwards in the caller, where the actor is still
the assistant, and replaces nothing: a taken name waits for the host. A Studio job writes as
``System``, so it never exports for an assistant.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.export.episode import episode_destinations
from podcast_mcp.export.names import on_disk
from podcast_mcp.models.actor import agent_slug_of, must_ask
from podcast_mcp.models.irreversible import IRREVERSIBLE, Effect
from podcast_mcp.pipeline.meta import set_by_path
from podcast_mcp.pipeline.runner import select_pipeline_steps
from podcast_mcp.pipeline.steps import export_qc_path, write_export_qc
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.config import merge_project_config, run_defaults_for
from podcast_mcp.services.pipeline.held_export import held_audio_request
from podcast_mcp.services.pipeline.run_result import format_export_qc_lines
from podcast_mcp.services.pipeline.service import PipelineService
from podcast_mcp.services.pipeline.staged_limits import (
    GATES,
    refuse_agent_extra_args,
    weakened_settings,
)
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.dicts import get_by_path

EXPORT_STEP = "export_deliverables"


@dataclass(frozen=True)
class AgentSplitRun:
    """One run split in two: the steps that apply at once, then the export."""

    config: dict[str, Any]
    #: The settings before the gates were required, as an export asked for by itself has them.
    export_config: dict[str, Any]
    skip_steps: list[str]
    runs_steps: bool
    exports: bool


@dataclass(frozen=True)
class AgentExport:
    paths: list[Path]
    qc: Mapping[str, Any]
    qc_lines: list[str]


def _selected(from_step: str | None, only_step: str | None, skip: set[str]) -> set[str]:
    return {name for name, _ in select_pipeline_steps(from_step, only_step, skip)}


def split_agent_run(
    ws: ProjectWorkspace,
    run_config: Mapping[str, Any] | None,
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> AgentSplitRun | None:
    """``None`` for a run that is not an assistant's, or is held whole at ``required``.

    A review setting the run's config weakens keeps its current value. A gate that would waive
    itself in an unattended run is required instead: Batch mode, ``PODCAST_BATCH`` and
    ``unattended`` would each sign the review for the assistant.
    """
    if not must_ask(Effect.REPLACE_FILE) or ws.project.meta.agent_review == "required":
        return None
    current = run_defaults_for(ws.path)
    config = copy.deepcopy(
        dict(merge_project_config(ws.path, run_config) if run_config is not None else current)
    )
    for path in weakened_settings(current, config):
        # A large align move's threshold outlives the run, in the align artifact.
        set_by_path(config, path, get_by_path(current, path))
    skip = set(skip_steps or ())
    exports = EXPORT_STEP in _selected(from_step, only_step, skip)
    if exports:
        refuse_agent_extra_args(config)
        skip.add(EXPORT_STEP)
    export_config = copy.deepcopy(config)
    for gate in GATES.values():
        if gate.mode(config) == "waive_unattended":
            set_by_path(config, f"{gate.mode_key}.mode", "require")
    return AgentSplitRun(
        config,
        export_config,
        sorted(skip),
        bool(_selected(from_step, only_step, skip)),
        exports,
    )


def export_split_run(
    project_path: Path,
    run: AgentSplitRun,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> AgentExport:
    """Export what the run produced. Raises ``ExportFilesExistError`` rather than replace."""
    ws = ProjectWorkspace.open(project_path)
    result = PipelineService(ws).export_audio(
        replaceable=(), run_defaults=run.export_config, cancel_check=cancel_check
    )
    qc = write_export_qc(ws.project, defaults=run.export_config)
    return AgentExport(result.paths, qc, format_export_qc_lines(qc, export_qc_path(ws.project)))


def queue_split_export(project_path: Path, run: AgentSplitRun) -> str:
    """Queue the run's export for the host and say what it would replace."""
    from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result

    ws = ProjectWorkspace.open(project_path)
    written, removed = episode_destinations(ws.project, run.export_config.get("export", {}))
    names = ", ".join(path.name for path in on_disk([*written, *removed]))
    request = held_audio_request(ws.project, run.export_config, None)
    try:
        submit_host_command_result(ws.path, "ExportAudio", request, client_id="mcp:host")
    except HeldForHost as held:
        ids = ", ".join(held.envelope["proposal_ids"])
        return (
            f"The export waits for the host: it would replace {names} (proposal {ids}). "
            "Do not run it again."
        )
    raise AssertionError("ExportAudio is held for every assistant")


def refuse_agent_export_job(
    author: str | None,
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> None:
    if agent_slug_of(author) is None:
        return
    if EXPORT_STEP in _selected(from_step, only_step, set(skip_steps or ())):
        raise CodedPermissionError(
            f"A background run cannot export for an assistant: {IRREVERSIBLE[Effect.REPLACE_FILE]}",
            code="actor_not_permitted",
        )

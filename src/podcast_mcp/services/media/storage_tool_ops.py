"""Orchestration helpers for host/MCP storage operations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.models.actor import agent_is_held
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result
from podcast_mcp.services.media.held_transfer import HeldTransfer
from podcast_mcp.services.media.storage_collect import collect_media
from podcast_mcp.services.media.storage_modes import (
    SetModeResult,
    parse_mode,
    parse_target,
    set_mode,
)
from podcast_mcp.services.media.storage_release import release_local
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import sync_project

HELD_TRANSFER_NOTE = (
    " It starts when the host approves. An assistant connected through ShareCut Studio can then "
    "see how it went in `held_runs` of pipeline_get_config_tool; storage_status_tool shows where "
    "the files are."
)


@dataclass(frozen=True)
class StorageToolOutcome:
    """Serialized wire payload and failure count returned by a storage operation."""

    wire: Mapping[str, Any]
    failures: int


def held_for_host(project_path: str) -> bool:
    """Return True when assistant actions on *project_path* wait for host approval."""
    return agent_is_held(ProjectWorkspace.open(project_path, adopt=False).project)


def submit_held_transfer(
    project_path: str,
    request: Mapping[str, Any],
    *,
    client_id: str = "mcp:host",
) -> StorageToolOutcome:
    """Submit a ``TransferOriginals`` request and annotate the held message for MCP callers."""
    try:
        reply = submit_host_command_result(
            project_path, "TransferOriginals", dict(request), client_id=client_id
        )
    except HeldForHost as held:
        held.envelope["message"] += HELD_TRANSFER_NOTE
        raise
    return StorageToolOutcome(wire=reply, failures=0)


def run_storage_set_mode(
    project_path: str,
    *,
    mode: str,
    target: str = "hosted",
    byo_profile: str | None = None,
    apply: bool = False,
) -> SetModeResult:
    """Parse storage mode/target inputs and apply or preview ``set_mode``."""
    return set_mode(
        project_path,
        parse_mode(mode),
        target=parse_target(target),
        byo_profile=byo_profile,
        apply=apply,
    )


def run_storage_sync(
    project_path: str,
    *,
    verify_only: bool = False,
    client_id: str = "mcp:host",
) -> StorageToolOutcome:
    """Sync originals to the bucket, holding copy requests when assistant actions wait on host."""
    if not verify_only and held_for_host(project_path):
        request = HeldTransfer.plan(project_path, "copy")
        if request is not None:
            return submit_held_transfer(project_path, request, client_id=client_id)
    wire = sync_project(project_path, verify_only=verify_only).wire()
    return StorageToolOutcome(wire=wire, failures=wire["failed"])


def run_storage_restore(
    project_path: str,
    *,
    verify_only: bool = False,
    client_id: str = "mcp:host",
) -> StorageToolOutcome:
    """Restore freed/missing originals, holding fetches when needed or verifying when nothing to fetch."""
    if not verify_only and held_for_host(project_path):
        if (request := HeldTransfer.plan(project_path, "fetch")) is not None:
            return submit_held_transfer(project_path, request, client_id=client_id)
        verify_only = True
    wire = restore_local(project_path, verify_only=verify_only).wire()
    return StorageToolOutcome(wire=wire, failures=wire["failures"])


def run_storage_release(
    project_path: str,
    *,
    sources: list[str] | None = None,
    apply: bool = False,
) -> StorageToolOutcome:
    """Release verified local originals (or preview dry-run)."""
    result = release_local(project_path, sources=sources, apply=apply)
    return StorageToolOutcome(wire=result.wire(), failures=int(result.failed_run))


def run_storage_collect(
    project_path: str,
    *,
    apply: bool = False,
) -> StorageToolOutcome:
    """Collect outside/referenced originals into the project (or preview dry-run)."""
    result = collect_media(project_path, apply=apply)
    return StorageToolOutcome(wire=result.wire(), failures=int(result.failed_run))

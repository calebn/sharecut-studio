"""Review sign-offs in a test's project file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.store import WriteGrantKind, load_project, save_project, write_grant

_GATES = {"align": ALIGN_GATE, "refine": REFINE_GATE}


def keep(project: EpisodeProject) -> None:
    """Save a sign-off a gate recorded on ``project``, as the command that stamps it does."""
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


def saved(path: Path, gate: str = "refine") -> dict[str, Any] | None:
    """The sign-off the project at ``path`` holds now."""
    return _GATES[gate].load(load_project(path))


def drop(path: Path, gate: str = "refine") -> None:
    project = load_project(path)
    rest = {name: row for name, row in project.setup.sign_offs.items() if name != gate}
    project.setup = project.setup.model_copy(update={"sign_offs": rest})
    keep(project)

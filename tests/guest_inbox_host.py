"""A real project with an ended record session and seeded host inbox keys, for pickup tests."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from podcast_mcp.engines.guest_inbox_capability import Revocation
from podcast_mcp.engines.guest_inbox_wire import CapabilityId
from podcast_mcp.models import EpisodeProject, save_project

SESSION = "room1"
GUEST = "p_aa"


@dataclass
class FakeRevocations:
    facts: list[Revocation] = field(default_factory=list)

    def for_capability(self, capability_id: CapabilityId) -> tuple[Revocation, ...]:
        return tuple(self.facts)


def participant(pid: str = GUEST, **extra: object) -> dict:
    return {
        "participant_id": pid,
        "role": "guest",
        "display_name": "Ada",
        "consented": True,
        "consented_wall_ms": 1_000,
        "joined_wall_ms": 500,
        "removed": False,
        **extra,
    }


def take(index: int = 0, consented: Sequence[str] = (GUEST,)) -> dict:
    return {
        "take_index": index,
        "recording_ms": 60_000,
        "session_start_wall_ms": 10_000 + index * 100_000,
        "session_start_iso": "2026-01-01T00:00:00Z",
        "stopped_wall_ms": 70_000 + index * 100_000,
        "consented_participant_ids": list(consented),
    }


def write_session(
    project: EpisodeProject,
    *,
    participants: Sequence[dict] | None = None,
    takes: Sequence[dict] | None = None,
) -> None:
    """The saved summary of an ended session."""
    path = project.workspace_path() / "artifacts" / "record_session_summaries.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "participants": list(participants if participants is not None else [participant()]),
        "takes": list(takes if takes is not None else [take()]),
    }
    path.write_text(json.dumps({SESSION: row}))


def make_project(folder: Path) -> EpisodeProject:
    project = EpisodeProject.create("test_episode", str(folder))
    project.ensure_dirs()
    save_project(project)
    write_session(project)
    return project

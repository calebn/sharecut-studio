"""Durable detailed results for explicit precorrection edits, outside edit snapshots."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic


class PrecorrectReportReference(TypedDict):
    report_id: str
    report_version: Literal[1]


def precorrect_report_reference(command_id: str) -> PrecorrectReportReference:
    return {"report_id": sha256(command_id.encode()).hexdigest(), "report_version": 1}


def precorrect_report_path(project: EpisodeProject, command_id: str) -> Path:
    ref = precorrect_report_reference(command_id)
    return project.artifacts_dir() / "precorrect" / "reports" / "v1" / f"{ref['report_id']}.json"


def save_precorrect_report(
    project: EpisodeProject, command_id: str, outcome: dict[str, Any]
) -> PrecorrectReportReference:
    ref = precorrect_report_reference(command_id)
    write_json_atomic(
        precorrect_report_path(project, command_id),
        {**ref, "outcome": {k: v for k, v in outcome.items() if k != "report_path"}},
        compact=True,
    )
    return ref


def load_precorrect_report(project: EpisodeProject, command_id: str) -> dict[str, Any] | None:
    ref = precorrect_report_reference(command_id)
    path = precorrect_report_path(project, command_id)
    data = load_json_object(path)
    if data is None:
        return None
    if any(data.get(k) != v for k, v in ref.items()) or not isinstance(data.get("outcome"), dict):
        raise ValueError("Invalid correction report")
    return {**data["outcome"], "report_path": str(path)}

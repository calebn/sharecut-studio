"""The Part export record: which edit head each Part's files were rendered from."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from podcast_mcp.export.render_record import file_stamps, valid_stamps
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic

RECORD_NAME = "export_parts.json"
RECORD_VERSION = 1


def export_parts_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / RECORD_NAME


def _valid_part(part: object) -> bool:
    if not isinstance(part, dict) or not isinstance(part.get("edit_head_id"), str):
        return False
    for key in ("start_s", "end_s"):
        value = part.get(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
    return valid_stamps(part.get("files"))


def read_export_parts(project: EpisodeProject) -> dict[int, dict[str, Any]]:
    """The valid Parts by number; empty when the record is missing, unreadable or of another version.

    A Part entry that is malformed is left out, so its files read as not current.
    """
    try:
        record = load_json_object(export_parts_path(project))
    except (ValueError, RecursionError):
        return {}
    if record is None:
        return {}
    version = record.get("version")
    parts = record.get("parts")
    if isinstance(version, bool) or version != RECORD_VERSION or not isinstance(parts, dict):
        return {}
    return {
        int(number): part
        for number, part in parts.items()
        if number.isdecimal() and _valid_part(part)
    }


def write_export_part(
    project: EpisodeProject,
    number: int,
    head: str,
    start_s: float,
    end_s: float,
    paths: Iterable[Path],
) -> None:
    """Record Part *number*: the edit head, its range and the size and mtime of each file.

    Callers hold ``render_lock``, so two Parts never rewrite the record together.
    """
    parts = read_export_parts(project)
    parts[number] = {
        "edit_head_id": head,
        "start_s": start_s,
        "end_s": end_s,
        "files": file_stamps(paths),
    }
    target = export_parts_path(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        target,
        {
            "version": RECORD_VERSION,
            "parts": {str(n): parts[n] for n in sorted(parts)},
        },
    )

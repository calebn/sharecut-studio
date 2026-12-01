"""The export render record: which edit head the canonical audio was rendered from."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.fingerprint import file_stamp

RECORD_NAME = "export_render.json"
RECORD_VERSION = 1


def export_render_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / RECORD_NAME


def file_stamps(paths: Iterable[Path]) -> dict[str, list[int]]:
    """The ``[size, mtime_ns]`` stamp of each of *paths*, by file name."""
    return {path.name: list(file_stamp(path).content) for path in paths}


def valid_stamps(files: object) -> bool:
    """Whether *files* maps names to ``[size, mtime_ns]`` integer pairs."""
    return isinstance(files, dict) and all(
        isinstance(stamp, list)
        and len(stamp) == 2
        and all(isinstance(part, int) and not isinstance(part, bool) for part in stamp)
        for stamp in files.values()
    )


def read_export_render(project: EpisodeProject) -> dict[str, Any] | None:
    """The valid record, or None when it is missing, unreadable, malformed or of another version."""
    try:
        record = load_json_object(export_render_path(project))
    except (ValueError, RecursionError):
        return None
    if record is None:
        return None
    version = record.get("version")
    if isinstance(version, bool) or version != RECORD_VERSION:
        return None
    if not isinstance(record.get("edit_head_id"), str):
        return None
    if not valid_stamps(record.get("files")):
        return None
    return record


def write_export_render(project: EpisodeProject, head: str, audio_paths: Iterable[Path]) -> None:
    """Record *head* and the size and mtime of each of *audio_paths*.

    Files an earlier export at the same head wrote, and that are still as it left them, stay.
    """
    files = file_stamps(audio_paths)
    previous = read_export_render(project)
    if previous is not None and previous["edit_head_id"] == head:
        for name, stamp in previous["files"].items():
            if name in files:
                continue
            try:
                kept = list(file_stamp(project.export_dir() / name).content)
            except OSError:
                continue
            if kept == stamp:
                files[name] = stamp
    target = export_render_path(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        target,
        {"version": RECORD_VERSION, "edit_head_id": head, "files": files},
    )

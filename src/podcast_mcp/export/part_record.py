"""The Part export record: which edit head each Part's files were rendered from."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import count, product
from pathlib import Path
from typing import Any

from podcast_mcp.export.names import (
    CAPTION_FILE_ASPECTS,
    CAPTION_FILE_FORMATS,
    caption_file_name,
    name_key,
)
from podcast_mcp.export.render_record import file_stamps, valid_stamps
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic

RECORD_NAME = "export_parts.json"
# A file of another version reads as empty, so its Parts list as not current.
RECORD_VERSION = 2


def export_parts_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / RECORD_NAME


def _valid_part(part: object) -> bool:
    if not isinstance(part, dict) or not isinstance(part.get("edit_head_id"), str):
        return False
    number = part.get("number")
    if number is not None and (isinstance(number, bool) or not isinstance(number, int)):
        return False
    for key in ("start_s", "end_s"):
        value = part.get(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
    return valid_stamps(part.get("files"))


def _load_parts(project: EpisodeProject) -> dict[str, dict[str, Any]]:
    """The valid entries by stem as written; empty when the record is missing, unreadable or of
    another version. A malformed entry is left out, so its files read as not current."""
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
        stem: part
        for stem, part in parts.items()
        if isinstance(stem, str) and stem and _valid_part(part)
    }


def read_export_parts(project: EpisodeProject) -> dict[str, dict[str, Any]]:
    """The valid Parts by ``name_key`` of their stem, each carrying the stem as ``"name"``."""
    return {name_key(stem): {**part, "name": stem} for stem, part in _load_parts(project).items()}


def caption_file_names(project: EpisodeProject) -> dict[tuple[str, str], str]:
    """The name of the video studio's caption file by shape and format, past a Part's own files.

    A Part could be called ``<Episode> captions`` before that name was the episode's own, and it
    can come to be when the episode is renamed. Its files stay the Part's.
    """
    taken = {name_key(file) for part in _load_parts(project).values() for file in part["files"]}
    return {
        (aspect, fmt): next(
            name
            for nth in count(1)
            if name_key(name := caption_file_name(project.name, fmt, aspect, nth=nth)) not in taken
        )
        for aspect, fmt in product(CAPTION_FILE_ASPECTS, CAPTION_FILE_FORMATS)
    }


def write_export_part(
    project: EpisodeProject,
    stem: str,
    number: int | None,
    head: str,
    start_s: float,
    end_s: float,
    paths: Iterable[Path],
) -> None:
    """Record the Part *stem*: its number (``None`` for a custom name), the edit head, its range
    and the size and mtime of each file.

    Callers hold ``render_lock``, so two Parts never rewrite the record together.
    """
    entries = {
        name: part
        for name, part in _load_parts(project).items()
        if name_key(name) != name_key(stem)
    }
    entries[stem] = {
        "number": number,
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
            "parts": {name: entries[name] for name in sorted(entries, key=name_key)},
        },
    )

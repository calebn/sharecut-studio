"""Whether a Part may be asked for, before and under the render lock."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.export.names import (
    classify_part_name,
    validate_part_name,
)
from podcast_mcp.export.part import check_part_target, validate_part_range
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.export_variant import ExportTarget
from podcast_mcp.util.coded_error import CodedFileExistsError


def existing_part_files(
    export_dir: Path, episode_name: str, stem: str, overwrite: bool
) -> list[Path]:
    """The earlier files of Part *stem*; ``export_part_name_exists`` when there are some and
    *overwrite* is off, ``export_part_name_reserved`` when the name is not the Part's to take."""
    existing = classify_part_name(export_dir, episode_name, stem)
    if existing and not overwrite:
        names = ", ".join(path.name for path in existing)
        raise CodedFileExistsError(
            f"A part named '{stem}' already exists ({names}). "
            "Choose another name, or overwrite to replace it.",
            code="export_part_name_exists",
        )
    return existing


def validate_part_request(
    project_path: Path,
    start_s: float,
    end_s: float,
    target: ExportTarget | None,
    name: str | None = None,
    overwrite: bool = False,
) -> str | None:
    """Raise a coded error unless a Part of this range and name is allowed for this project.

    ``export_range_target_conflict`` with a named target; ``export_range_invalid`` for a range
    that is not finite, ends before it starts, is under a second or leaves the timeline;
    ``export_part_name_invalid`` for a name that cannot be a file name. The name check against
    the export folder (``export_part_name_exists``, ``export_part_name_reserved``) is advisory
    here; ``PipelineService.export_part`` repeats it under the render lock. Returns the
    normalised name, or ``None`` when none was given.
    """
    check_part_target(target)
    ws = ProjectWorkspace.open(project_path, adopt=False)
    validate_part_range(start_s, end_s, timeline_duration_sec(ws.project))
    if name is None:
        return None
    stem = validate_part_name(name, ws.project.name)
    existing_part_files(ws.project.export_dir(), ws.project.name, stem, overwrite)
    return stem

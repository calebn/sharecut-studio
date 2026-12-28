"""What an approved held export would write, for its card."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.clips import clip_outputs
from podcast_mcp.export.names import on_disk, transcript_files
from podcast_mcp.export.transcript import TRANSCRIPT_FORMATS
from podcast_mcp.models import CommandProposal, EditDecisionType, EpisodeProject

CLIP_GONE = "A clip in this request no longer exists. Reject it and ask again."
CLIP_MISSING = (
    "A clip in this export no longer exists. Nothing was replaced. Ask for the export again."
)
NAMES_CHANGED = "This would now replace a file it was not asked for. Reject it and ask again."
NAMES_TAKEN = (
    "Another file now has one of these names. Nothing was replaced. Ask for the export again."
)
NO_CLIP_APPROVED = (
    "No clip is approved now, so there is nothing to export. Approve the clips to export first."
)
_NAMES_PER_LINE = 8
USES_NOW = "Uses the episode as it is when you approve."


def transcript_request(project: EpisodeProject, wanted: Collection[str]) -> dict[str, Any]:
    """The ``ExportTranscript`` payload: the formats and the file names they have now."""
    formats = [fmt for fmt in TRANSCRIPT_FORMATS if fmt in wanted]
    return {"formats": formats, "files": [p.name for p in transcript_files(project, formats)]}


def clips_request(project: EpisodeProject, ids: list[str] | None) -> dict[str, Any]:
    """The ``ExportSocialClips`` payload: the clip ids and the file names they have now."""
    outputs = clip_outputs(project, ids)
    return {
        "ids": [output.clip.id for output in outputs],
        "files": [path.name for output in outputs for path in output.files],
    }


def missing_clips(project: EpisodeProject, ids: list[str]) -> set[str]:
    return set(ids) - {clip.id for clip in project.social_clip_candidates}


def _files(project: EpisodeProject, command_type: str, payload: Mapping[str, Any]) -> list[Path]:
    if command_type == "ExportTranscript":
        return transcript_files(project, payload["formats"])
    return [path for output in clip_outputs(project, payload["ids"]) for path in output.files]


def names_line(verb: str, paths: list[Path]) -> str:
    named = ", ".join(path.name for path in paths[:_NAMES_PER_LINE])
    more = len(paths) - _NAMES_PER_LINE
    return f"{verb} {named} and {more} more." if more > 0 else f"{verb} {named}."


def export_details(project: EpisodeProject, held: CommandProposal) -> list[str]:
    """Which of the files the export writes are on disk now, and which are not."""
    if held.command_type == "ExportSocialClips" and missing_clips(project, held.payload["ids"]):
        return [CLIP_GONE]
    try:
        files = _files(project, held.command_type, held.payload)
    except ValueError as exc:
        return [str(exc)]
    taken = on_disk(files)
    if any(path.name not in held.payload["files"] for path in taken):
        return [NAMES_CHANGED]
    new = [path for path in files if path not in taken]
    lines = [
        names_line(verb, paths) for verb, paths in (("Replaces", taken), ("New:", new)) if paths
    ]
    return [*lines, USES_NOW]


def held_export_files(project: EpisodeProject) -> set[Path]:
    """The files the held exports' cards read, for the snapshot key.

    The key follows links, so a link to a missing file that appears or goes does not change it.
    """
    paths: set[Path] = set()
    for decision in project.edit_decisions:
        held = decision.command_proposal
        if decision.type != EditDecisionType.COMMAND or held is None:
            continue
        if held.command_type in ("ExportTranscript", "ExportSocialClips"):
            try:
                paths.update(_files(project, held.command_type, held.payload))
            except ValueError:
                continue
    return paths

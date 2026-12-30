"""An assistant's audio or video export that would replace a file: the request the host
approves, its card and the check the job runs first."""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.clips import clip_outputs
from podcast_mcp.config.defaults import EffectiveConfig, load_defaults
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.export.episode import episode_destinations
from podcast_mcp.export.held_exports import (
    CLIP_GONE,
    NAMES_CHANGED,
    NO_CLIP_APPROVED,
    USES_NOW,
    missing_clips,
    names_line,
)
from podcast_mcp.export.names import (
    MAX_FILENAME_COMPONENT_BYTES,
    classify_part_name,
    is_plain_file_name,
    name_key,
    on_disk,
    transcript_files,
    validate_part_name,
)
from podcast_mcp.export.part import part_files, validate_part_range
from podcast_mcp.models import CommandProposal, EditDecisionType, EpisodeProject
from podcast_mcp.services.media import (
    VideoExportRequest,
    check_held_range,
    video_export_files,
)
from podcast_mcp.services.pipeline.agent_runs import settings_lines
from podcast_mcp.services.pipeline.config import merge_pipeline_config
from podcast_mcp.services.pipeline.export_config import canonical_export_defaults
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dicts import config_diff

EXPORT_COMMANDS = ("ExportAudio", "ExportPart", "ExportVideo")
_FEED = "Refreshes the feed file and the show's artwork copy too, if the listing is ready."


def _settings(defaults: EffectiveConfig, formats: list[dict[str, Any]] | None) -> Mapping[str, Any]:
    """What the run's config changes from the shipped one; the job may be another process."""
    return config_diff(canonical_export_defaults(defaults, formats), load_defaults())


def held_run_defaults(payload: Mapping[str, Any]) -> EffectiveConfig:
    """The config the request was made with."""
    return dict(merge_pipeline_config(payload["settings"]))


def _nameable(written: list[Path], removed: list[Path]) -> tuple[list[Path], list[Path]]:
    """Refuse a file name the disk cannot take: the card and snapshot key stat every name."""
    for name in (path.name for path in (*written, *removed)):
        if not is_plain_file_name(name) or len(os.fsencode(name)) > MAX_FILENAME_COMPONENT_BYTES:
            raise CodedValueError(
                "This export cannot be held: a file name it writes is too long"
                " or has a control character.",
                code="export_file_name_invalid",
            )
    return written, removed


def held_audio_request(
    project: EpisodeProject, defaults: EffectiveConfig, formats: list[dict[str, Any]] | None
) -> Mapping[str, Any]:
    """The ``ExportAudio`` payload: the settings and the file names the export has now."""
    settings = _settings(defaults, formats)
    export_cfg = merge_pipeline_config(settings).get("export", {})
    written, removed = _nameable(*episode_destinations(project, export_cfg))
    return {"settings": settings, "files": [p.name for p in (*written, *removed)]}


def held_part_request(
    project: EpisodeProject,
    defaults: EffectiveConfig,
    formats: list[dict[str, Any]] | None,
    *,
    start_s: float,
    end_s: float,
    name: str,
) -> Mapping[str, Any]:
    """The ``ExportPart`` payload: the range, the settings and the files that name has now."""
    stem = validate_part_name(name, project.name)
    existing = classify_part_name(project.export_dir(), project.name, stem)
    settings = _settings(defaults, formats)
    # A request that could never run is refused here, not held.
    export_cfg = merge_pipeline_config(settings).get("export", {})
    _nameable(part_files(project, export_cfg, stem, start_s, end_s).paths, [])
    return {
        "start_s": start_s,
        "end_s": end_s,
        "name": stem,
        "settings": settings,
        "files": [path.name for path in existing],
    }


def held_video_request(
    project: EpisodeProject, asked: Mapping[str, Any], request: VideoExportRequest
) -> Mapping[str, Any]:
    """The ``ExportVideo`` payload: what ``export_video_tool`` was asked, what played in its
    range then, and the files."""
    written, _ = _nameable(_video_files(project, asked), [])
    clip = request.clip
    span = None if clip is None or clip.asked is None else clip.asked.record()
    return {**asked, "range": span, "files": [path.name for path in written]}


def _video_files(project: EpisodeProject, asked: Mapping[str, Any]) -> list[Path]:
    # A request from before all clips could be asked for doesn't have the field.
    all_clips = bool(asked.get("all_clips"))
    return video_export_files(project, asked["preset"], asked["clip_id"], all_clips=all_clips)


def _outputs(
    project: EpisodeProject, command_type: str, payload: Mapping[str, Any]
) -> tuple[list[Path], list[Path]]:
    """The files the export writes, and those it only removes.

    A Part overwrite removes every earlier file of its name that it does not write again.
    """
    if command_type == "ExportSocialClips":
        return _nameable(
            [path for output in clip_outputs(project, payload["ids"]) for path in output.files],
            [],
        )
    if command_type == "ExportVideo":
        files = _video_files(project, payload)
        if not files:
            raise CodedValueError(NO_CLIP_APPROVED, code="social_clip_not_found")
        return _nameable(files, [])
    if command_type == "ExportPart":
        name = payload["name"]
        export_cfg = held_run_defaults(payload).get("export", {})
        written = part_files(project, export_cfg, name, payload["start_s"], payload["end_s"]).paths
        earlier = classify_part_name(project.export_dir(), project.name, name)
        return _nameable(written, [path for path in earlier if path not in written])
    return _nameable(*episode_destinations(project, held_run_defaults(payload).get("export", {})))


def _taken(written: list[Path], removed: list[Path]) -> list[Path]:
    """The written names already there.

    A disk that ignores letter case also finds a removed file under the new spelling.
    """
    other = {name_key(path.name) for path in removed}
    return [
        path
        for path in on_disk(written)
        if name_key(path.name) not in other or path.name in os.listdir(path.parent)
    ]


def _unasked(written: list[Path], removed: list[Path], asked: Collection[str]) -> bool:
    return any(path.name not in asked for path in (*_taken(written, removed), *on_disk(removed)))


def admit_export(project: EpisodeProject, payload: Mapping[str, Any], *, command_type: str) -> None:
    """Keep the item if the export would now replace a file it was not asked for."""
    if command_type == "ExportSocialClips" and missing_clips(project, payload["ids"]):
        raise CodedValueError(CLIP_GONE, code="social_clip_not_found")
    if command_type == "ExportPart":
        validate_part_range(payload["start_s"], payload["end_s"], timeline_duration_sec(project))
    if command_type == "ExportVideo":
        check_held_range(project, payload)
    written, removed = _outputs(project, command_type, payload)
    if _unasked(written, removed, payload["files"]):
        raise CodedValueError(NAMES_CHANGED, code="export_names_changed")


def _range_lines(payload: Mapping[str, Any]) -> list[str]:
    """The range a clip video asked for by its times is rendered from."""
    if payload["start_s"] is None and payload["end_s"] is None:
        return []
    span = payload["range"]
    if span["saved_clip_id"] is not None:
        return [f"Follows the saved clip '{span['saved_clip_id']}', at its times when you approve."]
    return [f"Starts at {span['start_sec']:g} s.", f"Ends at {span['end_sec']:g} s."]


def _clip_lines(payload: Mapping[str, Any]) -> list[str]:
    """What a clip video was asked for beyond its file."""
    lines = _range_lines(payload)
    if payload["burn_captions"]:
        mark = "" if payload["mark_word"] else ", without marking the word being said"
        lines.append(f"Burns in captions{mark}.")
    return lines


def export_run_details(project: EpisodeProject, held: CommandProposal) -> list[str]:
    """Which files the export replaces, removes and adds now, and the settings it runs with."""
    payload = held.payload
    try:
        if held.command_type == "ExportVideo":
            check_held_range(project, payload)
        written, removed = _outputs(project, held.command_type, payload)
    except (ValueError, OSError) as exc:
        return [str(exc)]
    if _unasked(written, removed, payload["files"]):
        return [NAMES_CHANGED]
    taken = _taken(written, removed)
    rows = (
        ("Replaces", taken),
        ("Removes", on_disk(removed)),
        ("New:", [path for path in written if path not in taken]),
    )
    lines = [names_line(verb, paths) for verb, paths in rows if paths]
    lines += settings_lines(payload.get("settings", {}))
    if held.command_type == "ExportVideo":
        lines += _clip_lines(payload)
    if held.command_type == "ExportAudio":
        lines.append(_FEED)
    return [*lines, USES_NOW]


def held_export_run_files(project: EpisodeProject) -> set[Path]:
    """The files these cards read, for the snapshot key."""
    paths: set[Path] = set()
    # Whether an export writes vtt and txt again depends on the episode's own being there.
    sidecars = transcript_files(project, ("vtt", "txt"))
    for decision in project.edit_decisions:
        held = decision.command_proposal
        if decision.type != EditDecisionType.COMMAND or held is None:
            continue
        if held.command_type not in EXPORT_COMMANDS:
            continue
        try:
            written, removed = _outputs(project, held.command_type, held.payload)
        except (ValueError, OSError):
            continue
        paths.update(written, removed, sidecars)
        if held.command_type == "ExportPart":
            paths.update(project.export_dir() / name for name in held.payload["files"])
    return paths

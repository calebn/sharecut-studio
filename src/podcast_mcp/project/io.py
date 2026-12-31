from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

from podcast_mcp.models.agent_review_choice import keep_chosen_review
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME, EpisodeProject, project_not_found
from podcast_mcp.models.episode_setup import take_source_setup, without_align_sign_off
from podcast_mcp.models.history import ProjectHistory
from podcast_mcp.project.object_sweep import is_same_file, other_project_files
from podcast_mcp.project.store import ProjectStore, TranscriptVocabularyState
from podcast_mcp.util.atomic_file import read_text_shared, retry_windows_sharing
from podcast_mcp.util.atomic_json import copy_file_atomic, write_json_atomic
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION
from podcast_mcp.util.workspace_admission import WorkspaceRef, copying, operation

log = logging.getLogger(__name__)

WORKSPACE_COPY_IGNORE = ("artifacts", "history", "_build", ".git")
WORKSPACE_COPY_KEEP = (
    "artifacts/deliver/grounded_copy.json",
    "artifacts/export_held_audio.json",
    "artifacts/transcript_refine_status.json",
)
"""What a copy takes from an ignored folder, because nothing makes it again: accepted texts,
what the exported files that it takes along hold, and the transcript check that a person has done,
which no longer counts when the words have changed."""
WORKSPACE_COPY_TRACK_FILES = ("debleed", "gate_fill")
"""Track fields that name a file in an ignored folder which the track plays."""
RETIRED_PROJECT_FILENAME = "episode.project.json"
_WARNED_STRANDED: set[Path] = set()


def _retired_name_refusal() -> CodedValueError:
    return CodedValueError(
        f"{RETIRED_PROJECT_FILENAME} could not be renamed automatically. "
        f"Rename it to {EPISODE_PROJECT_FILENAME} by hand and open it again.",
        code="project_old_filename",
    )


def resolve_project_path(path: Path | str) -> Path:
    """The entry path *path* names. Never renames: see :func:`adopt_retired_entry_file`."""
    p = Path(path).expanduser().resolve()
    if p.is_dir():
        return p / EPISODE_PROJECT_FILENAME
    if p.name == RETIRED_PROJECT_FILENAME:
        return p.with_name(EPISODE_PROJECT_FILENAME)
    return p


def adopt_retired_entry_file(location: Path | str, *, require_utf8: bool = False) -> Path:
    """Rename a workspace's retired ``episode.project.json`` to ``episode.sharecut``.

    *location* is the workspace folder or either entry path. The bytes are untouched.
    When ``episode.sharecut`` already exists it wins and the retired file is left alone,
    with a warning when the retired file is newer (an older build saved after the rename).
    Losing a race to another process doing the same rename counts as success. A brief
    Windows sharing violation is retried for up to 2 s; a rename that still fails raises
    ``project_old_filename``. With ``require_utf8``, validate the target
    before renaming.
    """
    entry = resolve_project_path(location)
    if entry.name != EPISODE_PROJECT_FILENAME:
        return entry
    retired = entry.with_name(RETIRED_PROJECT_FILENAME)
    if not retired.is_file():
        return entry
    with operation(entry.parent):
        if entry.exists():
            _warn_if_retired_is_newer(entry, retired)
            return entry
        if not retired.is_file():
            return entry
        if require_utf8:
            ensure_utf8_path(entry)
        try:
            # rename, not replace: a file another process put there first is never overwritten.
            retry_windows_sharing(lambda: os.rename(retired, entry))
        except OSError as exc:
            if entry.exists():
                return entry
            raise _retired_name_refusal() from exc
        log.info("renamed %s to %s", retired, entry)
        return entry


def _warn_if_retired_is_newer(entry: Path, retired: Path) -> None:
    if retired in _WARNED_STRANDED:
        return
    try:
        newer = retired.stat().st_mtime > entry.stat().st_mtime
    except OSError:
        return
    if newer:
        _WARNED_STRANDED.add(retired)
        log.warning(
            "%s is newer than %s and is ignored; edits saved by an older build are not loaded",
            retired,
            entry,
        )


def ensure_utf8_path(path: Path | str) -> None:
    """Raise ``ValueError`` when *path* cannot be written as UTF-8 (a non-UTF-8 folder name)."""
    try:
        str(path).encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(
            f"project path is not valid UTF-8; rename the folder: {str(path)!a}"
        ) from None


def require_episode_project_file(path: Path | str, *, require_utf8: bool = False) -> Path:
    """Resolve *path* (file or workspace dir) and require episode.sharecut basename.

    Used by host GUI ``POST /api/project/open`` and ``pick`` and by the copy operations,
    so it adopts a retired entry file name (see :func:`adopt_retired_entry_file`). CLI
    ``--project``, MCP, and :func:`open_project` still load any project file path the
    caller passes. With ``require_utf8``, validate the resolved path before adoption.
    """
    original = Path(path).expanduser()
    resolved = resolve_project_path(path)
    if resolved.name != EPISODE_PROJECT_FILENAME:
        code = "project_not_a_folder"
        if not original.exists():
            code = "project_folder_missing"
        elif (
            resolved.suffix.lower() == f".{PROJECT_FILE_EXTENSION}"
            and (main := resolved.parent / EPISODE_PROJECT_FILENAME).is_file()
            and not is_same_file(resolved, main)
        ):
            code = "project_other_version"  # such as a synced folder's conflicted copy
        raise CodedValueError(
            f"expected {EPISODE_PROJECT_FILENAME}, got {resolved.name!r}", code=code
        )
    adopt_retired_entry_file(resolved, require_utf8=require_utf8)
    if not resolved.is_file():
        if original.is_dir():
            raise CodedFileNotFoundError(
                f"no {EPISODE_PROJECT_FILENAME} in {original.resolve()}",
                code="project_not_found",
            )
        raise project_not_found(resolved)
    if require_utf8:
        ensure_utf8_path(resolved)
    return resolved


def open_project(path: Path | str) -> tuple[Path, EpisodeProject]:
    """Read the project at *path* without adopting it. Openers call :func:`adopt_retired_entry_file` first."""
    resolved = resolve_project_path(path)
    return resolved, ProjectStore(resolved).load()


def read_transcript_vocabulary_state(path: Path | str) -> TranscriptVocabularyState:
    """Cached, metadata-only vocabulary state of the project at *path*; never adopts."""
    return ProjectStore(resolve_project_path(path)).transcript_vocabulary_state()


def rewrite_workspace_dir(
    project_file: Path,
    *,
    name: str | None = None,
    reset_excluded_history: bool = False,
    source: Path | None = None,
    source_setup_from: Path | None = None,
) -> Path:
    """Repoint the entry path; optionally reset a scratch copy whose history was excluded.

    Reset only the copied project's embedded cursor when the history directory
    is absent. Never discard snapshots from a source or reused workspace.

    A copy without its history also drops the alignment sign-off (``without_align_sign_off``).

    A copy with its own *name* is another episode, so it drops the feed identity the source was
    given at its first export, and a hosting address, publish date or number set for the source.

    *source_setup_from* names a project file whose transcript check and app-set transcript
    settings, or lack of either, the file takes over.

    *source* is the project that was copied. Commands that wait for approval name a step of its
    History, so they are taken over as suggested now.
    """
    path = Path(project_file)
    with operation(path.parent):
        data = json.loads(read_text_shared(path))
        if not isinstance(data, dict):
            raise ValueError(f"episode project must be a JSON object: {path}")
        if source is not None:
            keep_chosen_review(data, source.parent)  # the copy has no journal
        meta = data.setdefault("meta", {})
        meta["workspace_dir"] = str(path.parent.resolve())
        if name is not None:
            meta["name"] = name
            # Podcast apps tell episodes apart by this id, so the copy gets its own.
            feed = data.get("feed") or {}
            for minted in ("guid", "first_exported_at"):
                feed.pop(minted, None)
            # These are the first episode's own audio, day and number, which the copy doesn't have.
            for pinned in ("item.enclosure.url", "item.pubDate", "item.episode"):
                (feed.get("pins") or {}).pop(pinned, None)
        if reset_excluded_history and not (path.parent / "history").exists():
            history = ProjectHistory.model_validate(data.get("history") or {})
            without_align_sign_off(data)
            if source is not None:
                take_held_over(data, source)
            if not history.is_empty() or history.snapshots:
                data["history"] = ProjectHistory().model_dump(mode="json")
        if source_setup_from is not None:
            take_source_setup(data, json.loads(read_text_shared(source_setup_from)))
        write_json_atomic(path, data, compact=True, ensure_ascii=False)
        return path


def take_held_over(data: dict[str, Any], source: Path) -> None:
    """Make the suggestions waiting in *data*, a copy of *source* without History, fit it."""
    items = (data.get("editorial") or {}).get("edit_decisions") or []
    waiting = [item for item in items if item.get("command_proposal")]
    if not waiting:
        return
    from podcast_mcp.project.history.held_copy import held_for_copy

    placed = held_for_copy(ProjectStore(source))
    for item in waiting:
        item["command_proposal"].update(placed.get(item["id"], {}))


def _copy_plain_file(src_ws: Path, dest_ws: Path, relative: str) -> None:
    """Copy one file of the episode, unless it is missing or reached through a link."""
    source, dest = src_ws / relative, dest_ws / relative
    parents = [src_ws / parent for parent in Path(relative).parents]
    if source.is_symlink() or any(p.is_symlink() for p in parents) or not source.is_file():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    copy_file_atomic(source, dest)


def _played_track_files(project_file: Path) -> list[str]:
    """The files under ``artifacts/`` that tracks play in place of, or under, their recording.

    Only a run of Prepare writes them, so a copy without them sounds different.
    """
    data = json.loads(read_text_shared(project_file))
    timeline = data.get("timeline") if isinstance(data, dict) else None
    tracks = (timeline or {}).get("tracks") or []
    stored = [
        str((track.get(field) or {}).get("path") or "").replace("\\", "/")
        for track in tracks
        for field in WORKSPACE_COPY_TRACK_FILES
    ]
    parts = {path: PurePosixPath(path).parts for path in stored}
    return [
        path for path in stored if parts[path][:1] == ("artifacts",) and ".." not in parts[path]
    ]


def copy_relocated_workspace(
    src_project: Path | str,
    dest_workspace: Path,
    *,
    ignore: tuple[str, ...] = WORKSPACE_COPY_IGNORE,
    name: str | None = None,
    reservation: WorkspaceRef | None = None,
) -> Path:
    """Copy an episode tree and rewrite ``workspace_dir`` (and the episode *name*, when given).

    *dest_workspace* must not exist or must be an empty folder the caller reserved. Symlinks are
    copied as links, so a link out of the episode never pulls outside files into the copy.
    Another project file beside the source, such as a conflicted copy, stays with the source.

    The source is only written to by adopting its retired entry name, which runs first.
    """
    src_ws = resolve_project_path(src_project).parent
    dest_ws = dest_workspace.expanduser().resolve()
    if dest_ws.exists() and dest_ws.samefile(src_ws):
        raise ValueError("output workspace must not be the source project")
    if dest_ws == src_ws or src_ws in dest_ws.parents:
        raise ValueError("output workspace must not be inside the source project")
    dest_file = dest_ws / EPISODE_PROJECT_FILENAME
    with copying(src_ws, dest_ws, reservation=reservation):
        source_file = require_episode_project_file(src_project)
        other_versions = {path.name for path in other_project_files(source_file)}
        ignored = shutil.ignore_patterns(*ignore)

        def left_out(folder: str, names: list[str]) -> set[str]:
            beside_the_project = other_versions if Path(folder) == src_ws else set()
            return ignored(folder, names) | beside_the_project

        dest_ws.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            src_ws,
            dest_ws,
            ignore=left_out,
            symlinks=True,
            dirs_exist_ok=True,
        )
        for kept in (*WORKSPACE_COPY_KEEP, *_played_track_files(dest_file)):
            _copy_plain_file(src_ws, dest_ws, kept)
        # A copy without history/ starts with an empty history, as the index would
        # point at snapshot files that were not copied (#6580).
        return rewrite_workspace_dir(
            dest_file,
            name=name,
            reset_excluded_history="history" in ignore,
            source=src_ws / EPISODE_PROJECT_FILENAME,
        )

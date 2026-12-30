"""Resolve project media paths and keep them inside the workspace."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from podcast_mcp.models import EpisodeProject, SourceRecording, Track
from podcast_mcp.util.batch_scope import frozen, scoped
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError


def resolve_within(root: Path, stored: str, *, base: Path | None = None) -> Path:
    """Resolve *stored* and require the result stays inside *root*.

    Relative *stored* paths join onto *base* (default: *root*). Symlinks are
    followed before the check, so a link that points outside *root* is rejected.
    *root* itself is resolved too, so a symlinked root directory still works.
    Raises ``ValueError`` when the resolved path escapes *root*. Inside a
    :func:`~podcast_mcp.util.batch_scope.batch_scope` a repeat call returns the
    first result. The message includes *stored* (possibly an absolute host
    path); guest-facing callers must catch it and raise a scrubbed message (see
    ``services/collaboration/review_versions._resolve_review_media``).
    """
    return scoped(
        ("resolve_within", root, stored, base), lambda: _resolve_within(root, stored, base)
    )


def _resolve_within(root: Path, stored: str, base: Path | None) -> Path:
    root_resolved = root.expanduser().resolve()
    path = Path(stored).expanduser()
    if not path.is_absolute():
        path = (base.expanduser().resolve() if base is not None else root_resolved) / path
    resolved = path.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"path escapes its allowed root: {stored}")
    return resolved


def resolve_cache_file(directory: Path, name: str, *, kind: str, cache_id: str) -> Path:
    """``resolve_within(directory, name)`` for a derived per-id cache file.

    An escape re-raises as ``ValueError("<kind> cache escaped <directory.name> dir: <cache_id>")``,
    which names the cache id and never the resolved host path.
    """
    try:
        return resolve_within(directory, name)
    except ValueError:
        raise ValueError(f"{kind} cache escaped {directory.name} dir: {cache_id}") from None


def resolve_under_workspace(project: EpisodeProject, stored: str) -> Path:
    """Join *stored* to the workspace and require the result stays inside it.

    Host-only: the ``ValueError`` message echoes *stored*. Scrub it before using
    this from a guest-facing route.
    """
    return frozen(
        ("resolve_under_workspace", id(project), project.meta.workspace_dir, stored),
        lambda: _resolve_under_workspace(project, stored),
        keep=project,
    )


def _resolve_under_workspace(project: EpisodeProject, stored: str) -> Path:
    try:
        return resolve_within(project.workspace_path(), stored)
    except ValueError:
        raise ValueError(f"path must be under workspace: {stored}") from None


def workspace_relpath(project: EpisodeProject, path: Path) -> str:
    ws = project.workspace_path().expanduser().resolve()
    try:
        return str(path.expanduser().resolve().relative_to(ws)).replace("\\", "/")
    except ValueError:
        return str(path)


class SourceReleasedError(CodedFileNotFoundError):
    code = "source_released"

    def __init__(self, message: str, *, why: Mapping[str, str] | None = None) -> None:
        super().__init__(message)
        #: Why each file couldn't be fetched, in words, by stored path.
        self.why = why or {}


class SourceCancelledError(SourceReleasedError):
    """A freed original whose fetch was cancelled through the asking share link itself."""

    code = "source_cancelled"


def raise_if_released(exc: BaseException) -> None:
    if isinstance(exc, SourceReleasedError):
        raise exc


def missing_source_error(source: SourceRecording, owner: str, path: Path) -> FileNotFoundError:
    """The error for a source file that is not on disk: coded when ``release-local`` freed it."""
    remote = None if source.storage is None else source.storage.remote
    if remote is not None and remote.released:
        return SourceReleasedError(
            f"{owner} source {source.id!r} was freed from this computer and lives only in your "
            f"bucket. Render the episode, or run: podcast storage restore-local PROJECT"
        )
    return FileNotFoundError(f"{owner} source {source.id!r} is missing: {path}")


def raise_if_freed(project: EpisodeProject, path: Path, owner: str) -> None:
    if path.is_file():
        return
    for source in project.sources:
        remote = None if source.storage is None else source.storage.remote
        if remote is None or not remote.released:
            continue
        try:
            stored = resolve_under_workspace(project, source.path)
        except ValueError:
            continue
        if stored == path.resolve():
            raise missing_source_error(source, owner, path)


def raise_if_track_freed(project: EpisodeProject, track_id: str) -> None:
    """Refuse when any recording the track plays is freed."""
    track = project.track_by_id(track_id)
    stored = [track.media.path] if track is not None and track.media is not None else []
    for clip in project.clips:
        if clip.track_id != track_id or not clip.source_id:
            continue
        if (source := project.source_by_id(clip.source_id)) is not None:
            stored.append(source.path)
    for path in stored:
        try:
            resolved = resolve_under_workspace(project, path)
        except ValueError:
            continue
        raise_if_freed(project, resolved, f"track {track_id}")


def source_audio_path(
    project: EpisodeProject, track: Track, source_id: str | None, *, owner: str
) -> Path:
    if source_id:
        src = project.source_by_id(source_id)
        if src is None:
            raise CodedValueError(
                f"{owner} source_id {source_id!r} is not in sources[]. Re-ingest the source or fix the clip's source_id.",
                code="clip_source_missing",
            )
        path = resolve_under_workspace(project, src.path)
        if not path.is_file():
            raise missing_source_error(src, owner, path)
        return path
    if not track.media:
        raise CodedValueError(
            f"track {track.id} has no media. Add media to that track first.",
            code="track_has_no_media",
        )
    path = resolve_under_workspace(project, track.media.path)
    raise_if_freed(project, path, owner)
    return path

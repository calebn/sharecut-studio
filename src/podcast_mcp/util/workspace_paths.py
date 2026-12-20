"""Resolve project media paths and keep them inside the workspace."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.models import EpisodeProject, SourceRecording
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.coded_error import CodedFileNotFoundError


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


def missing_source_error(source: SourceRecording, owner: str, path: Path) -> FileNotFoundError:
    """The error for a source file that is not on disk: coded when ``release-local`` freed it."""
    remote = None if source.storage is None else source.storage.remote
    if remote is not None and remote.released:
        return CodedFileNotFoundError(
            f"{owner} source {source.id!r} was freed from this computer and lives only in your "
            "bucket. Restore the original with: podcast storage restore-local PROJECT",
            code="source_released",
        )
    return FileNotFoundError(f"{owner} source {source.id!r} is missing: {path}")

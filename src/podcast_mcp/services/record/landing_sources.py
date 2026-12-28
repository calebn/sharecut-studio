"""Raw copies, verified file revisions and the rows a land still has to copy."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.engines.media_names import fill_claimed
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.media import record_raw_path
from podcast_mcp.services.record.landing_room_tone import (
    room_tone_missing,
)
from podcast_mcp.services.record.state import TakeState
from podcast_mcp.services.record.undone_takes import (
    landed_source_missing,
    undone_segments,
)
from podcast_mcp.services.record.upload import (
    ROOM_TONE_KEPT_REASON,
    RecordUploadService,
)
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.project_state import (
    FileRevision,
    file_revision,
)


def _verified_file_revision(path: Path, expected_sha256: str | None) -> FileRevision | None:
    """Hash ``path`` outside any project lock; its revision when the bytes match (#365).

    The revision is read before and after hashing, so a file replaced or rewritten
    meanwhile returns None. Under the lock ``_same_revision`` then costs one stat.
    """
    if not expected_sha256:
        return None
    try:
        before = file_revision(path)
        if sha256_file(path) != expected_sha256:
            return None
        return before if file_revision(path) == before else None
    except OSError:
        return None


def _same_revision(path: Path, revision: FileRevision | None) -> bool:
    if revision is None:
        return False
    try:
        return file_revision(path) == revision
    except OSError:
        return False


def _registered_source_file(project: EpisodeProject, source_id: str) -> tuple[Path, str] | None:
    """``(absolute path, rel)`` of ``sources[source_id]`` when that file exists on disk."""
    existing = project.source_by_id(source_id)
    if existing is None:
        return None
    dest = (Path(project.workspace_dir) / existing.path).resolve()
    return (dest, existing.path) if dest.is_file() else None


def pending_rows(
    project: EpisodeProject,
    upload: RecordUploadService,
    session_id: str,
    roles: Mapping[str, str],
    *,
    staged: bool,
    undone: Sequence[TakeState] | None = None,
    track_id_for: Callable[[str], str],
    segments: Sequence[dict[str, Any]],
    tombstoned: Collection[int],
    removed: Collection[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The acknowledged takes and room-tone beds a land would still copy, takes in landing order.

    ``segments`` is one read of ``upload.status`` shared with the caller, so a late ack cannot
    change the answer between the two uses. A removed person's bed counts only when they also
    have a kept take. A landed row counts again when its source is gone, in a staged session or
    with ``undone``, the session's takes, when the host asks for what they undid; a landed bed when its track has none. Called from ``assign`` without the room land lock, a source
    already in the project with its row not yet marked landed still counts as pending: that
    errs toward holding the track, never toward a double claim.
    """
    back = (
        undone_segments(project, session_id, segments, roles, undone)
        if undone is not None and not staged
        else ()
    )
    pending = [
        row
        for row in segments
        if row.get("file_ack")
        and int(row["take_index"]) not in tombstoned
        and (
            not row.get("landed")
            or (staged and landed_source_missing(project, session_id, row, roles))
            or (str(row["participant_id"]), int(row["take_index"]), int(row["segment_index"]))
            in back
        )
    ]
    pending.sort(
        key=lambda row: (
            int(row["take_index"]),
            str(row["participant_id"]),
            int(row["segment_index"]),
        )
    )
    kept = {
        str(row["participant_id"])
        for row in segments
        if row.get("file_ack") and int(row["take_index"]) not in tombstoned
    }
    beds = [
        row
        for row in upload.room_tone_status(session_id=session_id)
        if row.get("file_ack")
        and row.get("land_conflict_reason") != ROOM_TONE_KEPT_REASON
        and (str(row["participant_id"]) not in removed or str(row["participant_id"]) in kept)
        and (
            not row.get("landed")
            or room_tone_missing(
                project, session_id, track_id_for(str(row["participant_id"])), staged
            )
        )
    ]
    return pending, beds


def _copy_into_raw(
    project: EpisodeProject,
    acked: Path,
    source_id: str,
    *,
    expected_sha256: str | None = None,
) -> tuple[Path, str]:
    """Copy *acked* into ``raw/`` and return ``(dest, workspace-relative path)``.

    *source_id* is used to reuse an already registered source file and to
    claim a fresh ``record_raw_path``. Landed-state checks use
    ``_registered_source_file`` with the row's SHA-256 in
    ``_mark_missing_acked``, not this helper.
    """
    ws = Path(project.workspace_dir)
    registered = _registered_source_file(project, source_id)
    if registered is not None and expected_sha256:
        try:
            if sha256_file(registered[0]) == expected_sha256:
                return registered
        except OSError:
            pass
    dest = fill_claimed(
        record_raw_path(project, source_id, expected_sha256),
        lambda claimed: copy_file_atomic(acked, claimed),
    )
    rel = str(dest.relative_to(ws)).replace("\\", "/")
    return dest, rel

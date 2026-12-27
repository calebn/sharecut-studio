"""Point a camera file of the show at the place it was moved to (VID-06)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.engines.video_identity import (
    RelinkTarget,
    compute_quick_fp,
    is_video_media_path,
    relink_by_quick_fp,
)
from podcast_mcp.models import EpisodeProject, MediaStorage, SourceRecording
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_file_check import is_another_file
from podcast_mcp.services.media._whole_read import whole_read
from podcast_mcp.services.media.camera_sync import (
    locate_camera_media,
    locate_same_media,
    submit_camera_mutation,
)
from podcast_mcp.services.media.video_ingest import require_path_seq
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.workspace_paths import workspace_relpath


def _refuse(message: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(message, code=code)


@dataclass(frozen=True)
class RelinkVideoMediaResult:
    camera_id: str
    media_id: str
    source_id: str
    previous_path: str
    path: str
    verified_by: str

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


def _search_roots(roots: Sequence[Path]) -> list[Path]:
    checked: list[Path] = []
    for raw in require_path_seq(roots, "search_roots"):
        root = Path(raw).expanduser()
        if ".." in root.parts or root.is_symlink() or not root.is_dir():
            raise _refuse(
                f"ShareCut can't search {root.name or root}. Choose the folder itself, not a link "
                "to it, on a drive that is connected."
            )
        checked.append(root.resolve())
    if not checked:
        raise _refuse("Give at least one folder to search.")
    return checked


def check_relink(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str, search_roots: Sequence[Path]
) -> tuple[SourceRecording, MediaStorage, RelinkTarget, list[Path]]:
    """Refuse at once what ``relink_camera_media`` can't search for. Reads no file."""
    _, _, source = locate_camera_media(ws.project, camera_id, media_id)
    stored = source.storage
    if stored is None or stored.quick_fp is None or stored.size_bytes is None:
        raise _refuse(
            "ShareCut has no record of this file to know it again by. Remove it and import it again."
        )
    roots = _search_roots(search_roots)
    target = RelinkTarget(
        media_id=media_id,
        quick_fp=stored.quick_fp,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        original_name=Path(source.path).name,
    )
    return source, stored, target, roots


def relink_camera_media(
    ws: ProjectWorkspace,
    *,
    camera_id: str,
    media_id: str,
    search_roots: Sequence[Path],
    cancel_check: Callable[[], bool] | None = None,
) -> RelinkVideoMediaResult:
    """Point a camera file at the moved copy found under ``search_roots`` (undoable).

    A candidate must match the recorded size and quick fingerprint (and SHA-256 when one
    was recorded, which reads all of the file), be a regular file and not a symbolic link, and
    sit inside a search folder. A cancel changes nothing.
    """
    source, stored, target, roots = check_relink(
        ws, camera_id=camera_id, media_id=media_id, search_roots=search_roots
    )
    with whole_read(f"Looking for {target.original_name}", cancel_check) as read:
        (match,) = relink_by_quick_fp(
            [target], roots, should_cancel=read.stopped, on_read=read.on_read
        )
        if match.status != "matched" or match.matched_path is None:
            raise _refuse(match.reason, f"relink_{match.status}")
        found = _verified_match(match.matched_path, roots, stored, match.read_at)
        read.stopped()
    previous = source.path
    replaced = _was_replaced(ws.path.parent / Path(previous).expanduser(), found, target.quick_fp)

    def apply(project: EpisodeProject) -> str:
        _, current = locate_same_media(project, camera_id, media_id, source)
        current.path = workspace_relpath(project, found)
        return current.path

    new_path = submit_camera_mutation(
        ws,
        f"relink {media_id}",
        f"relinked {media_id}",
        apply,
        operation="relink_camera_media",
    )
    if replaced:
        VideoProxyService(ws.path.parent).drop_previews(target.quick_fp)
    return RelinkVideoMediaResult(
        camera_id, media_id, source.id, previous, new_path, match.verified_by
    )


def _was_replaced(previous: Path, found: Path, quick_fp: str) -> bool:
    """Whether a relink tells that previews may show another film, made before that was checked.

    That is when another file is where the camera's was, or the camera's own is back there. A
    file that only moved keeps its previews: they can take hours to make.
    """
    try:
        return previous.is_file() and (
            previous.samefile(found) or is_another_file(previous, quick_fp)
        )
    except OSError:
        return False


def _inside_without_symlinks(path: Path, roots: Sequence[Path]) -> Path | None:
    resolved = path.resolve()
    for root in roots:
        if not resolved.is_relative_to(root):
            continue
        cur = root
        for part in resolved.relative_to(root).parts:
            cur = cur / part
            if cur.is_symlink():
                break
        else:
            return resolved
    return None


def _verified_match(
    found: Path, roots: Sequence[Path], stored: MediaStorage, read_at: FileStamp | None
) -> Path:
    """*found*, if it is a plain file inside *roots* that did not change since it was compared."""
    if found.is_symlink() or not found.is_file() or not is_video_media_path(found):
        raise _refuse(
            "The matching file is not a regular video file or sits outside search folders."
        )
    resolved = _inside_without_symlinks(found, roots)
    if resolved is None:
        raise _refuse("The matching file is a link or sits outside the search folders.")
    now = compute_quick_fp(resolved)
    same = (now.digest, now.size_bytes) == (stored.quick_fp, stored.size_bytes)
    # The samples miss a change between them. Its bytes took minutes to read, so not twice.
    if not same or (read_at is not None and file_stamp(resolved).content != read_at.content):
        raise _refuse("The matching file changed while it was being checked.", "relink_missing")
    return resolved

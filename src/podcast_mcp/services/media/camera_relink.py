"""Point a camera file of the show at the place it was moved to, or every missing one (VID-06)."""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.engines.video_identity import (
    RelinkMatch,
    RelinkTarget,
    RelinkVerification,
    compute_quick_fp,
    is_video_media_path,
    relink_by_quick_fp,
    short_name,
    unread_reason,
)
from podcast_mcp.models import EpisodeProject, MediaStorage, SourceRecording
from podcast_mcp.models.video import camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_file_check import is_another_file
from podcast_mcp.services.media._video_shown_camera import listed
from podcast_mcp.services.media._whole_read import whole_read
from podcast_mcp.services.media.camera_overview import camera_file_state
from podcast_mcp.services.media.camera_sync import (
    camera_file_name,
    locate_camera_media,
    locate_same_media,
    submit_camera_mutation,
)
from podcast_mcp.services.media.video_ingest import require_path_seq
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.text import count_noun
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


_NO_RECORD = (
    "ShareCut has no record of this file to know it again by. Remove it and import it again."
)


def _target(source: SourceRecording, media_id: str) -> tuple[MediaStorage, RelinkTarget]:
    stored = source.storage
    if stored is None or stored.quick_fp is None or stored.size_bytes is None:
        raise _refuse(_NO_RECORD)
    return stored, RelinkTarget(
        media_id=media_id,
        quick_fp=stored.quick_fp,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        original_name=Path(source.path).name,
    )


def check_relink(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str, search_roots: Sequence[Path]
) -> tuple[SourceRecording, MediaStorage, RelinkTarget, list[Path]]:
    """Refuse at once what ``relink_camera_media`` can't search for. Reads no file."""
    _, _, source = locate_camera_media(ws.project, camera_id, media_id)
    stored, target = _target(source, media_id)
    return source, stored, target, _search_roots(search_roots)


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
    unread: list[Path] = []
    with whole_read(f"Looking for {target.original_name}", cancel_check) as read:
        (match,) = relink_by_quick_fp(
            [target],
            roots,
            should_cancel=read.stopped,
            on_read=read.on_read,
            on_unread=unread.append,
        )
        try:
            found = _found(match, roots, stored)
        except CodedValueError as exc:
            gone = _gone(roots)
            if gone or (unread and match.nothing_fits):
                where = f"{short_name(target.original_name or 'it', _NAME_MOST)} could be"
                told = _not_read(_still_unread(gone, unread), where)
                raise _refuse(told, "relink_missing") from exc
            raise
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


def _gone(roots: Sequence[Path]) -> list[Path]:
    """The folders to search that aren't there any more, as after a drive was pulled out."""
    return [root for root in roots if not os.path.isdir(root)]


def _still_unread(gone: Sequence[Path], unread: Sequence[Path]) -> list[Path]:
    """*unread* without the folders that went with one of *gone*, which says enough."""
    return [*gone, *(folder for folder in unread if os.path.isdir(folder))]


#: As long as a name can be for a refusal to stay under the length a job cuts it at.
_NAME_MOST = 30


def _not_read(folders: Sequence[Path], where: str) -> str:
    """That *folders* can't be read, where *where*, such as "they could be"."""
    names = [short_name(folder.name or str(folder), _NAME_MOST) for folder in folders]
    if len(names) > 2:
        names = [names[0], f"{len(names) - 1} more folders"]
    return (
        f"ShareCut couldn't read {listed(names)}, where {where}. "
        "Check the drive or the permissions, then try again."
    )


@dataclass(frozen=True)
class StillMissingFile:
    camera_id: str
    media_id: str
    #: What to call it, with whose it is where another camera has a file of that name.
    name: str
    #: Why a file that could be it was not taken. None where nothing there fits.
    reason: str | None


#: More names than these make a line nobody reads; the list of cameras marks each file.
_NAMES_MOST = 10
_REASONS_MOST = 3


@dataclass(frozen=True)
class FindMissingResult:
    found: tuple[RelinkVideoMediaResult, ...]
    still_missing: tuple[StillMissingFile, ...]
    #: Folders that couldn't be read, where the missing files could be.
    unread: tuple[Path, ...] = ()

    @property
    def lines(self) -> list[str]:
        """What came of it: how many were found, which weren't, and what helps with those."""
        found, left = len(self.found), self.still_missing
        asked = count_noun(found + len(left), "camera file")
        if not left and not found:
            return ["No camera file is missing any more."]
        if not left:
            return [f"Found {asked}. The show uses {'it' if found == 1 else 'them'}."]
        unexplained = [file for file in left if file.reason is None]
        if not found and len(unexplained) == len(left):
            if self.unread:
                whose = short_name(left[0].name, _NAME_MOST) if len(left) == 1 else f"the {asked}"
                return [_not_read(self.unread, f"{whose} could be")]
            return [
                f"None of the {asked} is there. Only the same files count, not new exports of them."
                if len(left) > 1
                else f"{left[0].name} isn't there. Only the same file counts, not a new export "
                "of it."
            ]
        names = [file.name for file in left]
        if len(names) > _NAMES_MOST:
            names = [*names[: _NAMES_MOST - 1], f"{len(names) - _NAMES_MOST + 1} more"]
        lines = [f"Found {found} of {asked}. Still missing: {listed(names)}."]
        told = [f"{file.name}: {file.reason}" for file in left if file.reason is not None]
        if len(told) > _REASONS_MOST:
            more = count_noun(len(told) - _REASONS_MOST, "more file")
            told = [*told[:_REASONS_MOST], f"To see why for {more}, press Find beside each."]
        if self.unread and unexplained:
            they = "it" if len(unexplained) == 1 else "they"
            told.append(_not_read(self.unread, f"{they} could be"))
        return lines + told

    def to_dict(self) -> Mapping[str, Any]:
        return {
            "found": [file.to_dict() for file in self.found],
            "still_missing": [asdict(file) for file in self.still_missing],
            "unread_folders": [str(folder) for folder in self.unread],
        }


@dataclass(frozen=True)
class _MissingFile:
    camera_id: str
    media_id: str
    name: str
    source: SourceRecording


def _key(file: _MissingFile) -> tuple[str | None, ...]:
    stored = file.source.storage
    return file.camera_id, file.media_id, stored.quick_fp if stored is not None else None


def _missing_files(project: EpisodeProject, workspace: Path) -> list[_MissingFile]:
    cameras = project.timeline.cameras
    every = [(cam, media, camera_file_name(cam, media)) for cam in cameras for media in cam.media]
    times = Counter(name for _, _, name in every)
    files = []
    for camera, media, name in every:
        source = project.source_by_id(media.source_id)
        if source is None or camera_file_state(source, workspace) != "missing":
            continue
        if times[name] > 1 or media.kind == "segment":
            name = f"{name} of {camera_name(camera, cameras)}"
        files.append(_MissingFile(camera.id, media.id, name, source))
    return files


def check_find_missing(
    ws: ProjectWorkspace, *, search_roots: Sequence[Path]
) -> tuple[list[_MissingFile], list[Path]]:
    """Refuse at once what ``find_missing_media`` can't search for. Reads no file."""
    missing = _missing_files(ws.project, ws.path.parent)
    if not missing:
        raise _refuse("No camera file is missing.")
    return missing, _search_roots(search_roots)


def find_missing_media(
    ws: ProjectWorkspace,
    *,
    search_roots: Sequence[Path],
    cancel_check: Callable[[], bool] | None = None,
) -> FindMissingResult:
    """Point every missing camera file at its moved copy under ``search_roots``, by the rules of
    ``relink_camera_media``.

    What is found is kept in one undo step, also when the rest isn't there or can't be read. A
    cancel changes nothing.
    """
    missing, roots = check_find_missing(ws, search_roots=search_roots)
    why: dict[int, str | None] = {}  # those not found, by their place in *missing*
    known: list[tuple[int, MediaStorage, RelinkTarget]] = []
    for at, file in enumerate(missing):
        try:
            known.append((at, *_target(file.source, file.media_id)))
        except CodedValueError as exc:
            why[at] = str(exc)
    sizes = [target.size_bytes for _, _, target in known]
    folder = ws.path.parent
    found: dict[int, tuple[Path, RelinkVerification]] = {}
    keys = [_key(file) for file in missing]
    before = [file.source.path for file in missing]  # the save changes the sources
    replaced: list[str] = []
    unread: list[Path] = []
    with whole_read(f"Looking for {count_noun(len(missing), 'camera file')}", cancel_check) as read:

        def turn(place: int) -> None:
            read.file_of_many(f"{place + 1} of {len(known)}", sum(sizes[:place]), sum(sizes))

        matches = relink_by_quick_fp(
            [target for _, _, target in known],
            roots,
            should_cancel=read.stopped,
            on_read=read.on_read,
            on_target=turn,
            on_unread=unread.append,
        )
        for (at, stored, target), match in zip(known, matches, strict=True):
            try:
                path = _found(match, roots, stored)
            except CodedValueError as exc:
                why[at] = None if match.nothing_fits else str(exc)
                continue
            found[at] = path, match.verified_by
            previous = folder / Path(before[at]).expanduser()
            if _was_replaced(previous, path, target.quick_fp):
                replaced.append(target.quick_fp)
        if gone := _gone(roots):  # says more than a line for each file on that drive
            unread = _still_unread(gone, unread)
            why.update({at: None for at, _, _ in known if at in why})
        read.stopped()

    def apply(project: EpisodeProject) -> Mapping[int, str | CodedValueError]:
        now: dict[int, str | CodedValueError] = {}
        for at, (path, _) in found.items():
            file = missing[at]
            try:
                _, current = locate_same_media(project, file.camera_id, file.media_id, file.source)
            except CodedValueError as exc:
                now[at] = exc
                continue
            now[at] = current.path = workspace_relpath(project, path)
        return now

    said = count_noun(len(found), "camera file")
    saved = (
        submit_camera_mutation(
            ws, f"find {said}", f"found {said}", apply, operation="find_missing_media"
        )
        if found
        else {}
    )
    for quick_fp in replaced:
        VideoProxyService(folder).drop_previews(quick_fp)
    done = []
    for at, new_path in saved.items():
        if isinstance(new_path, CodedValueError):
            why[at] = str(new_path)
            continue
        file = missing[at]
        ids = (file.camera_id, file.media_id, file.source.id)
        done.append(RelinkVideoMediaResult(*ids, before[at], new_path, found[at][1]))
    # A camera can have been removed meanwhile, and its id taken by the next one.
    now = _missing_files(ProjectWorkspace.open(ws.path, adopt=False).project, folder) if why else []
    still = {_key(file) for file in now}
    left = [
        StillMissingFile(missing[at].camera_id, missing[at].media_id, missing[at].name, why[at])
        for at in sorted(why)
        if keys[at] in still
    ]
    return FindMissingResult(tuple(done), tuple(left), tuple(unread))


def _found(match: RelinkMatch, roots: Sequence[Path], stored: MediaStorage) -> Path:
    if match.status != "matched" or match.matched_path is None:
        raise _refuse(match.reason, f"relink_{match.status}")
    try:
        return _verified_match(match.matched_path, roots, stored, match.read_at)
    except OSError as exc:
        raise _refuse(unread_reason([match.matched_path]), "relink_missing") from exc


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

"""Vendor export folder discovery and speaker-to-dialogue-track matching (VID-06, #6033)."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from podcast_mcp.engines.video_identity import is_video_media_path
from podcast_mcp.engines.video_ingest_plan import (
    AUDIO_MEDIA_EXTENSIONS,
    CameraFamily,
    VendorKind,
    VendorPersonMedia,
    group_camera_chapters,
    is_card_folder,
    pair_vendor_folder_media,
)
from podcast_mcp.models.timeline import Track, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_within

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_SCAN_DEPTH = 2
#: Audio and video files.
_MAX_SCANNED_FILES = 500

_SHOW_HAS_NAME = "The show has this name already. Pick whose camera it is."
_MAYBE_SOMEONE_HERE = (
    "It may film someone who has an audio file here. To add a new person, import this file alone."
)

__all__ = [
    "VendorChapterGroupView",
    "VendorFolderDiscoveryResult",
    "VendorPersonCandidate",
    "plan_vendor_video_folder",
]


def _err(message: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(message, code=code)


@dataclass(frozen=True)
class VendorChapterGroupView:
    """Multi-chapter or standalone camera clip group. Paths are as an import takes them."""

    group_key: str
    camera_family: CameraFamily
    file_paths: tuple[str, ...]
    #: Bytes of each file, which with its name tells whether a camera of the show has it.
    file_sizes: tuple[int, ...]

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VendorPersonCandidate:
    """Discovered speaker candidate with grouped video clips and optional dialogue track match."""

    speaker_label: str
    audio_paths: tuple[str, ...]
    video_paths: tuple[str, ...]
    chapter_groups: tuple[VendorChapterGroupView, ...]
    suggested_track_id: str | None = None
    #: Why someone without a track can't become a new person with this folder, if they can't.
    new_person_refusal: str | None = None

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **asdict(self),
            "chapter_groups": [dict(g.to_dict()) for g in self.chapter_groups],
        }


@dataclass(frozen=True)
class VendorFolderDiscoveryResult:
    """What a folder of a recorder's files holds. Paths are as an import takes them."""

    vendor: VendorKind
    folder: str
    people: tuple[VendorPersonCandidate, ...]
    unmatched_paths: tuple[str, ...]
    scanned_files: int
    truncated: bool = False

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **asdict(self),
            "people": [dict(p.to_dict()) for p in self.people],
        }


def _resolve_folder(ws_root: Path, folder_path: Path | str, *, anywhere: bool) -> Path:
    if not isinstance(folder_path, (Path, str)) or isinstance(folder_path, bool):
        raise _err("folder_path must be a Path or non-empty string.")
    raw = str(folder_path).strip()
    if not raw:
        raise _err("Choose a folder.")
    if _CONTROL_RE.search(raw):
        raise _err("This folder's name can't be read.")
    raw_path = Path(raw).expanduser()
    posix_parts = PurePosixPath(raw.replace("\\", "/")).parts
    if ".." in raw_path.parts or ".." in posix_parts:
        raise _err("Give the folder's whole path, without '..'.")

    # Reject explicit or workspace-relative symlink paths before resolving.
    if not raw_path.is_absolute():
        probe = ws_root
        for part in raw_path.parts:
            if part in ("", "."):
                continue
            probe = probe / part
            if probe.is_symlink():
                raise _err("This folder is a link. Choose the folder that it points to.")
    elif raw_path.is_symlink():
        raise _err("This folder is a link. Choose the folder that it points to.")

    if anywhere and raw_path.is_absolute():
        resolved = raw_path.resolve()
    else:
        try:
            resolved = resolve_within(ws_root, str(raw_path))
        except ValueError as exc:
            raise _err(
                "A folder outside the project can only be scanned on the computer that runs "
                "ShareCut Studio."
            ) from exc

    if not resolved.is_dir():
        raise _err("There is no such folder.")
    return resolved


def _is_media(path: Path) -> bool:
    return path.suffix.lower() in AUDIO_MEDIA_EXTENSIONS or is_video_media_path(path)


def _holds_copies(folder: Path) -> bool:
    """Whether a Sony card keeps small copies of its clips, or their thumbnails, in *folder*."""
    return folder.parent.name.upper() in ("M4ROOT", "XDROOT") and folder.name.upper() in (
        "SUB",
        "THMBNL",
    )


def _is_small_copy(path: Path, files: Sequence[Path]) -> bool:
    """Whether a camera made *path* next to a clip, to play it on a phone or edit it lightly."""
    if path.stem.upper().startswith("LRV_"):  # Insta360
        return True
    if path.parent.name.lower() != "proxy":
        return False
    clips = path.parent.parent
    return any(file.parent == clips and file.stem == path.stem for file in files)


def _depth_in(folder: Path, depth: int) -> int:
    """The depth inside *folder*. The folders that a camera makes on a card don't count."""
    return depth if is_card_folder(folder.name) else depth + 1


def _scan_regular_files(
    root_dir: Path,
    *,
    max_depth: int | None = None,
    max_files: int | None = None,
) -> tuple[list[Path], bool]:
    depth_limit = _MAX_SCAN_DEPTH if max_depth is None else max_depth
    file_cap = _MAX_SCANNED_FILES if max_files is None else max_files
    files: list[Path] = []
    others: list[Path] = []
    truncated = False

    def _walk(directory: Path, depth: int) -> None:
        nonlocal truncated
        if truncated:
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            # A card or a drive has folders that nobody may list, as System Volume Information.
            if depth:
                return
            raise _err("ShareCut can't read this folder.") from exc

        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                inside = not entry.is_symlink() and entry.resolve().is_relative_to(root_dir)
                is_file = entry.is_file()
                is_dir = entry.is_dir()
            except OSError:  # in a folder that may be listed and not entered
                continue
            if not inside:
                continue
            if is_file:
                # A card can hold thousands of photos before its first video.
                if not _is_media(entry):
                    others.append(entry)
                elif len(files) >= file_cap:
                    truncated = True
                    return
                else:
                    files.append(entry)
            elif (
                is_dir
                and not _holds_copies(entry)
                and (deep := _depth_in(entry, depth)) <= depth_limit
            ):
                _walk(entry, deep)
                if truncated:
                    return

    _walk(root_dir, 0)
    return [*(file for file in files if not _is_small_copy(file, files)), *others], truncated


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:  # gone since it was listed
        return 0


def _import_path(path: Path, ws_root: Path) -> str:
    """*path* as an import takes it: from the project folder, or whole for a file elsewhere."""
    resolved = path.resolve()
    if resolved.is_relative_to(ws_root):
        return resolved.relative_to(ws_root).as_posix()
    return str(resolved)


def _match_dialogue_track(tracks: list[Track], speaker_label: str) -> str | None:
    target = speaker_label.strip().casefold()
    if not target:
        return None
    dialogue = [t for t in tracks if t.role == TrackRole.DIALOGUE]
    speaker_hits = [
        t for t in dialogue if isinstance(t.speaker, str) and t.speaker.strip().casefold() == target
    ]
    if len(speaker_hits) == 1:
        return speaker_hits[0].id
    if len(speaker_hits) > 1:
        return None
    label_hits = [t for t in dialogue if t.label.strip().casefold() == target]
    if len(label_hits) == 1:
        return label_hits[0].id
    return None


def _new_person_refusal(
    person: VendorPersonMedia, names: Collection[str], *, has_audio: bool
) -> str | None:
    """Why *person*, who has no track, is not to get one from the sound of their video.

    In a folder with audio files nobody does: a video there is a second camera of someone more
    often than not, and a track of it would have everyone twice.
    """
    if person.audio_paths:
        return f"Add {person.audio_paths[0].name} to the show first. It has their sound."
    if person.speaker_label.casefold() in names:
        return _SHOW_HAS_NAME
    return _MAYBE_SOMEONE_HERE if has_audio else None


def plan_vendor_video_folder(
    ws: ProjectWorkspace,
    folder_path: Path | str,
    *,
    anywhere: bool = False,
) -> VendorFolderDiscoveryResult:
    """Scan a folder and pair Riverside/Zoom/etc. media with dialogue tracks.

    A folder outside the project is refused unless *anywhere*, which is for a host at this
    computer.
    """
    if not isinstance(ws, ProjectWorkspace):
        raise _err("ws must be a ProjectWorkspace.")
    ws_root = ws.path.parent.expanduser().resolve()
    resolved_dir = _resolve_folder(ws_root, folder_path, anywhere=anywhere)
    scanned_paths, truncated = _scan_regular_files(resolved_dir)

    plan = pair_vendor_folder_media(scanned_paths, folder_name=resolved_dir.name, root=resolved_dir)
    tracks = ws.project.tracks
    names = {(name or "").casefold() for t in tracks for name in (t.label, t.speaker)}
    has_audio = any(path.suffix.lower() in AUDIO_MEDIA_EXTENSIONS for path in scanned_paths)
    on_track = [_match_dialogue_track(tracks, person.speaker_label) for person in plan.people]
    people = tuple(
        VendorPersonCandidate(
            speaker_label=person.speaker_label,
            audio_paths=tuple(_import_path(p, ws_root) for p in person.audio_paths),
            video_paths=tuple(_import_path(p, ws_root) for p in person.video_paths),
            chapter_groups=tuple(
                VendorChapterGroupView(
                    group_key=group.group_key,
                    camera_family=group.camera_family,
                    file_paths=tuple(_import_path(f, ws_root) for f in group.files),
                    file_sizes=tuple(_size(f) for f in group.files),
                )
                for group in group_camera_chapters(person.video_paths)
            ),
            suggested_track_id=track,
            new_person_refusal=(
                _new_person_refusal(person, names, has_audio=has_audio) if track is None else None
            ),
        )
        for person, track in zip(plan.people, on_track, strict=True)
    )
    unmatched = tuple(_import_path(p, ws_root) for p in plan.unmatched_paths)
    return VendorFolderDiscoveryResult(
        vendor=plan.vendor,
        folder=_import_path(resolved_dir, ws_root),
        people=people,
        unmatched_paths=unmatched,
        scanned_files=len(scanned_paths),
        truncated=truncated,
    )

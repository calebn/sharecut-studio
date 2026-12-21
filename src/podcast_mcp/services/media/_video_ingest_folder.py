"""Vendor export folder discovery and speaker-to-dialogue-track matching (VID-06, #6033)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from podcast_mcp.engines.video_ingest_plan import (
    CameraFamily,
    VendorKind,
    group_camera_chapters,
    pair_vendor_folder_media,
)
from podcast_mcp.models.timeline import Track, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_within

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_SCAN_DEPTH = 2
_MAX_SCANNED_FILES = 500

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
    """Multi-chapter or standalone camera clip group using workspace-relative paths."""

    group_key: str
    camera_family: CameraFamily
    file_relpaths: tuple[str, ...]

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VendorPersonCandidate:
    """Discovered speaker candidate with grouped video clips and optional dialogue track match."""

    speaker_label: str
    audio_relpaths: tuple[str, ...]
    video_relpaths: tuple[str, ...]
    chapter_groups: tuple[VendorChapterGroupView, ...]
    suggested_track_id: str | None = None

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **asdict(self),
            "chapter_groups": [dict(g.to_dict()) for g in self.chapter_groups],
        }


@dataclass(frozen=True)
class VendorFolderDiscoveryResult:
    """Vendor export folder discovery summary scoped to a workspace directory."""

    vendor: VendorKind
    folder_relpath: str
    people: tuple[VendorPersonCandidate, ...]
    unmatched_relpaths: tuple[str, ...]
    scanned_files: int
    truncated: bool = False

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **asdict(self),
            "people": [dict(p.to_dict()) for p in self.people],
        }


def _resolve_folder_within_workspace(ws_root: Path, folder_path: Path | str) -> Path:
    if not isinstance(folder_path, (Path, str)) or isinstance(folder_path, bool):
        raise _err("folder_path must be a Path or non-empty string.")
    raw = str(folder_path).strip()
    if not raw:
        raise _err("folder_path must be a non-empty directory path.")
    if _CONTROL_RE.search(raw):
        raise _err("folder_path must not contain control characters.")
    raw_path = Path(raw)
    posix_parts = PurePosixPath(raw.replace("\\", "/")).parts
    if ".." in raw_path.parts or ".." in posix_parts:
        raise _err("folder_path must not contain '..' segments.")

    # Reject explicit or workspace-relative symlink paths before resolving.
    if not raw_path.is_absolute():
        probe = ws_root
        for part in raw_path.parts:
            if part in ("", "."):
                continue
            probe = probe / part
            if probe.is_symlink():
                raise _err("folder_path must not traverse symbolic links.")
    elif raw_path.is_symlink():
        raise _err("folder_path must not be a symbolic link.")

    try:
        resolved = resolve_within(ws_root, raw)
    except ValueError as exc:
        raise _err("folder_path must stay inside the project workspace.") from exc

    if not resolved.exists() or not resolved.is_dir():
        raise _err("folder_path must point to an existing directory inside the workspace.")
    return resolved


def _scan_regular_files(
    root_dir: Path,
    *,
    ws_root: Path,
    max_depth: int | None = None,
    max_files: int | None = None,
) -> tuple[list[Path], bool]:
    depth_limit = _MAX_SCAN_DEPTH if max_depth is None else max_depth
    file_cap = _MAX_SCANNED_FILES if max_files is None else max_files
    files: list[Path] = []
    truncated = False

    def _walk(directory: Path, depth: int) -> None:
        nonlocal truncated
        if truncated:
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            raise _err("Unable to read entries inside folder_path.") from exc

        for entry in entries:
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            try:
                resolved = entry.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(ws_root):
                continue
            if entry.is_file():
                if len(files) >= file_cap:
                    truncated = True
                    return
                files.append(entry)
            elif entry.is_dir() and depth < depth_limit:
                _walk(entry, depth + 1)
                if truncated:
                    return

    _walk(root_dir, 0)
    return files, truncated


def _workspace_relpath(path: Path, ws_root: Path) -> str:
    resolved = path.expanduser().resolve()
    if resolved == ws_root:
        return "."
    return resolved.relative_to(ws_root).as_posix()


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


def plan_vendor_video_folder(
    ws: ProjectWorkspace,
    folder_path: Path | str,
) -> VendorFolderDiscoveryResult:
    """Scan a workspace folder and pair Riverside/Zoom/etc. media with dialogue tracks."""
    if not isinstance(ws, ProjectWorkspace):
        raise _err("ws must be a ProjectWorkspace.")
    ws_root = ws.path.parent.expanduser().resolve()
    resolved_dir = _resolve_folder_within_workspace(ws_root, folder_path)
    scanned_paths, truncated = _scan_regular_files(resolved_dir, ws_root=ws_root)

    plan = pair_vendor_folder_media(scanned_paths, folder_name=resolved_dir.name)
    people = tuple(
        VendorPersonCandidate(
            speaker_label=person.speaker_label,
            audio_relpaths=tuple(_workspace_relpath(p, ws_root) for p in person.audio_paths),
            video_relpaths=tuple(_workspace_relpath(p, ws_root) for p in person.video_paths),
            chapter_groups=tuple(
                VendorChapterGroupView(
                    group_key=group.group_key,
                    camera_family=group.camera_family,
                    file_relpaths=tuple(_workspace_relpath(f, ws_root) for f in group.files),
                )
                for group in group_camera_chapters(person.video_paths)
            ),
            suggested_track_id=_match_dialogue_track(ws.project.tracks, person.speaker_label),
        )
        for person in plan.people
    )
    unmatched = tuple(_workspace_relpath(p, ws_root) for p in plan.unmatched_paths)
    return VendorFolderDiscoveryResult(
        vendor=plan.vendor,
        folder_relpath=_workspace_relpath(resolved_dir, ws_root),
        people=people,
        unmatched_relpaths=unmatched,
        scanned_files=len(scanned_paths),
        truncated=truncated,
    )

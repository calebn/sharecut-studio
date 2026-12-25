"""The picture or video someone chooses for an overlay: read it, then keep it with the show (#6045).

Choosing only reads the file. It is copied when the overlay is added, so changing one's mind
leaves nothing in the project folder.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Collection
from dataclasses import dataclass
from functools import partial
from itertools import takewhile
from pathlib import Path
from typing import Literal

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_names import (
    claim_path,
    fill_claimed,
    numbered_names,
    reserved_raw_paths,
)
from podcast_mcp.engines.video_identity import VIDEO_MEDIA_EXTENSIONS, compute_quick_fp
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.engines.video_ingest_plan import check_video_codec_policy
from podcast_mcp.engines.video_probe_parser import parse_video_probe_payload
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._camera_files import FileToRead, ready_files
from podcast_mcp.services.media.video_ingest import stream_descriptor
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError

OverlayMediaKind = Literal["broll", "still"]

_PICTURE_TYPES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_PICTURE_CODECS = frozenset({"png", "jpeg", "webp"})
_FOLDER = Path("raw") / "overlays"
_ID_RE = re.compile(r"[^a-z0-9]+")
_NAME_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
_ID_MAX = 40


@dataclass(frozen=True)
class OverlayFile:
    """A file that an overlay can show. A picture has no length."""

    path: Path
    kind: OverlayMediaKind
    duration_sec: float | None


@dataclass(frozen=True)
class KeptOverlayFile:
    """Where the show keeps the file: ``ref`` and ``media_path`` as ``AddOverlay`` takes them."""

    ref: str
    media_path: str
    kind: OverlayMediaKind


def overlay_file_types(kind: OverlayMediaKind | None) -> frozenset[str]:
    """The endings of the files to offer, for one kind of overlay or for both."""
    if kind == "still":
        return _PICTURE_TYPES
    return VIDEO_MEDIA_EXTENSIONS if kind == "broll" else _PICTURE_TYPES | VIDEO_MEDIA_EXTENSIONS


def _refuse(message: str, code: str = "unsupported_media") -> CodedValueError:
    return CodedValueError(message, code=code)


def read_overlay_file(path: Path, kind: OverlayMediaKind | None = None) -> OverlayFile:
    """What the file is, by its content. Refuses one that an overlay, or this *kind*, can't show."""
    if not path.is_file():
        raise _refuse(f"{path.name} isn't a file on this computer.", "missing_media")
    picture = probe_image_file(path)
    if picture is not None and picture.codec in _PICTURE_CODECS:
        found = OverlayFile(path.resolve(), "still", None)
    elif path.suffix.lower() in VIDEO_MEDIA_EXTENSIONS:
        found = OverlayFile(path.resolve(), "broll", _video_length(path))
    else:
        raise _refuse(
            f"{path.name} isn't a picture or video that ShareCut can show. Use a PNG, JPEG or "
            "WebP picture, or an MP4, MOV, MKV or WebM video."
        )
    if kind is not None and found.kind != kind:
        raise _refuse(
            f"{path.name} is a video. Choose a picture."
            if kind == "still"
            else f"{path.name} is a picture. Choose a video."
        )
    return found


def _video_length(path: Path) -> float:
    try:
        meta = parse_video_probe_payload(FFmpegEngine().probe_video_json(path))
    except (OSError, RuntimeError, ValueError) as exc:
        raise _refuse(f"{path.name} has no video that ShareCut can read.") from exc
    policy = check_video_codec_policy(stream_descriptor(path, meta))
    if policy.status == "refused":
        raise _refuse(policy.reason)
    if not meta.duration_sec:
        raise _refuse(f"{path.name} reports no duration. Export it again and choose it then.")
    return meta.duration_sec


def keep_overlay_file(
    ws: ProjectWorkspace, path: Path, kind: OverlayMediaKind, *, anywhere: bool
) -> KeptOverlayFile:
    """Give the show the file: as it is when the project folder has it, else as a copy.

    A file the show already has keeps its source. Without *anywhere*, only a file in the
    project folder is taken.
    """
    root = ws.path.parent.expanduser().resolve()
    inside = path.resolve().is_relative_to(root)
    if not inside and not anywhere:
        raise _refuse(
            "Choose a file inside the project folder, or add it on the computer that runs "
            "ShareCut Studio.",
            "invalid_path",
        )
    file = read_overlay_file(path, kind)
    kept = file.path if inside else _copy(ws.project, file.path, root)
    return KeptOverlayFile(
        _source_id(ws.project, root, kept), kept.relative_to(root).as_posix(), kind
    )


def _copy(project: EpisodeProject, path: Path, root: Path) -> Path:
    folder = root / _FOLDER
    fingerprint = compute_quick_fp(path)
    names = partial(numbered_names, folder, _NAME_RE.sub("_", path.name))
    for held in takewhile(Path.exists, names()):
        if held.is_file() and compute_quick_fp(held) == fingerprint:
            return held
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < fingerprint.size_bytes:
        raise _refuse(
            f"The disk of the project has no room for {path.name}. Free some space and add it again.",
            "insufficient_disk_space",
        )
    wanted = [FileToRead(path, "clone", fingerprint.size_bytes)]
    with ready_files(wanted, folder, lambda _read: None) as [ready]:
        assert ready.staged is not None  # only a reference stays where it is
        dest = claim_path(root, names(), reserved_raw_paths(project))
        return fill_claimed(dest, partial(publish_completed_file, ready.staged))


def _source_id(project: EpisodeProject, root: Path, kept: Path) -> str:
    for source in project.sources:
        if (root / source.path).resolve() == kept:
            return source.id
    return _new_id(kept.stem, {source.id for source in project.sources})


def _new_id(stem: str, used: Collection[str]) -> str:
    base = _ID_RE.sub("-", stem.lower()).strip("-")[:_ID_MAX].strip("-") or "clip"
    found, n = base, 2
    while found in used:
        found, n = f"{base}-{n}", n + 1
    return found

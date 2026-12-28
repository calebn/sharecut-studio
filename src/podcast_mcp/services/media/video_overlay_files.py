"""The picture or video someone chooses for an overlay: read it, then keep it with the show (#6045).

Choosing only reads the file. It is copied when the overlay is added, so changing one's mind
leaves nothing in the project folder.
"""

from __future__ import annotations

import re
import shutil
import stat
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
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
from podcast_mcp.engines.video_probe_parser import VideoProbeMetadata, parse_video_probe_payload
from podcast_mcp.engines.video_sound import video_sound
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._camera_files import FileToRead, ready_files
from podcast_mcp.services.media.video_ingest import stream_descriptor
from podcast_mcp.services.media.video_overlay_sound import (
    OVERLAY_FOLDER,
    KeptSound,
    keep_overlay_sound,
)
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.write_failure import project_write_failed

OverlayMediaKind = Literal["broll", "still"]

_PICTURE_TYPES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_PICTURE_CODECS = frozenset({"png", "jpeg", "webp"})
_ID_RE = re.compile(r"[^a-z0-9]+")
# `%` too: an older FFmpeg takes the %20d of a downloaded picture for a frame number.
_NAME_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*%]')
#: Leaves room for a number after it. File systems allow 255 bytes.
_NAME_MAX_BYTES = 200
_ID_MAX = 40
_ENDING_MAX = 12


@dataclass(frozen=True)
class OverlayFile:
    """A file that an overlay can show. A picture has no length."""

    path: Path
    kind: OverlayMediaKind
    duration_sec: float | None
    #: Whether it is a video with sound that b-roll can play too.
    has_sound: bool = False


@dataclass(frozen=True)
class KeptOverlayFile:
    """Where the show keeps the file: ``ref`` and ``media_path`` as ``AddOverlay`` takes them."""

    ref: str
    media_path: str
    kind: OverlayMediaKind
    #: What to tell about its sound, where that was asked for.
    note: str | None = None


def overlay_file_types(kind: OverlayMediaKind | None) -> frozenset[str]:
    """The endings of the files to offer, for one kind of overlay or for both."""
    if kind == "still":
        return _PICTURE_TYPES
    return VIDEO_MEDIA_EXTENSIONS if kind == "broll" else _PICTURE_TYPES | VIDEO_MEDIA_EXTENSIONS


def _refuse(message: str, code: str = "unsupported_media") -> CodedValueError:
    return CodedValueError(message, code=code)


@contextmanager
def _reading(path: Path) -> Iterator[None]:
    """Blame the chosen file, and not the project folder, for what goes wrong in here."""
    try:
        yield
    except (OSError, RuntimeError) as exc:  # a loop of links is a RuntimeError before 3.13
        raise _refuse(
            f"{path.name} can't be read. Check that ShareCut may open it, and the disk it is on.",
            "source_unreadable",
        ) from exc


def read_overlay_file(path: Path, kind: OverlayMediaKind | None = None) -> OverlayFile:
    """What the file is, by its content. Refuses one that an overlay, or this *kind*, can't show."""
    with _reading(path):
        # Not is_file: from Python 3.14 on it says no to a path it can't read.
        try:
            is_file = stat.S_ISREG(path.stat().st_mode)
        except (FileNotFoundError, NotADirectoryError):
            is_file = False
        if not is_file:
            raise _refuse(f"{path.name} isn't a file on this computer.", "missing_media")
        with path.open("rb"):
            pass
    picture = probe_image_file(path)
    if picture is not None and picture.codec in _PICTURE_CODECS:
        found = OverlayFile(path.resolve(), "still", None)
    elif path.suffix.lower() in VIDEO_MEDIA_EXTENSIONS:
        meta = _video_facts(path)
        has_sound = video_sound(meta.audio_streams) is not None
        found = OverlayFile(path.resolve(), "broll", meta.duration_sec, has_sound)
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


def _video_facts(path: Path) -> VideoProbeMetadata:
    try:
        meta = parse_video_probe_payload(FFmpegEngine().probe_video_json(path))
    except (OSError, RuntimeError, ValueError) as exc:
        raise _refuse(f"{path.name} has no video that ShareCut can read.") from exc
    policy = check_video_codec_policy(stream_descriptor(path, meta))
    if policy.status == "refused":
        raise _refuse(policy.reason)
    if not meta.duration_sec:
        raise _refuse(f"{path.name} reports no duration. Export it again and choose it then.")
    return meta


def keep_overlay_file(
    ws: ProjectWorkspace,
    path: Path,
    kind: OverlayMediaKind,
    *,
    anywhere: bool,
    sound: bool = False,
    on_bytes: Callable[[int, int], None] = lambda _read, _of: None,
) -> KeptOverlayFile:
    """Give the show the file: as it is when the project folder has it, else as a copy.

    A file the show already has keeps its source. Without *anywhere*, only a file in the
    project folder is taken. With *sound* the sound of a video is made ready too, before the
    project is held for the edit. *on_bytes* is told how much is done and of how much, and may
    raise to stop it, which leaves nothing in the project folder.
    """
    root = ws.path.parent.expanduser().resolve()
    with _reading(path):
        inside = path.resolve().is_relative_to(root)
    if not inside and not anywhere:
        raise _refuse(
            "Choose a file inside the project folder, or add it on the computer that runs "
            "ShareCut Studio.",
            "invalid_path",
        )
    file = read_overlay_file(path, kind)
    heard: KeptSound | None = None
    before = 0

    def hearing(written: int, of: int) -> None:
        nonlocal before
        before = of
        on_bytes(written, of + to_copy)

    try:
        to_copy = 0 if inside else file.path.stat().st_size
        if sound and kind == "broll":
            heard = keep_overlay_sound(root, file.path, _kept_stem(path), hearing)
        kept = (
            file.path
            if inside
            else _copy(
                ws.project, file.path, root, lambda read, of: on_bytes(before + read, before + of)
            )
        )
    except BaseException as exc:
        if heard is not None and heard.made:
            heard.path.unlink(missing_ok=True)
        if not isinstance(exc, OSError):
            raise
        raise project_write_failed(exc, root) or _refuse(
            f"{path.name} could not be copied into the project folder.", "source_unreadable"
        ) from exc
    return KeptOverlayFile(
        _source_id(ws.project, root, kept),
        kept.relative_to(root).as_posix(),
        kind,
        heard.note if heard is not None else None,
    )


def _copy(
    project: EpisodeProject, path: Path, root: Path, on_bytes: Callable[[int, int], None]
) -> Path:
    folder = root / OVERLAY_FOLDER
    with _reading(path):
        fingerprint = compute_quick_fp(path)
    names = partial(numbered_names, folder, _kept_name(path))
    for held in takewhile(Path.exists, names()):
        if held.is_file() and compute_quick_fp(held) == fingerprint:
            return held
    if shutil.disk_usage(root).free < fingerprint.size_bytes:
        raise _refuse(
            f"The disk of the project has no room for {path.name}. Free some space and add it again.",
            "insufficient_disk_space",
        )
    size = fingerprint.size_bytes
    on_bytes(0, size)
    wanted = [FileToRead(path, "clone", size)]
    with ready_files(wanted, folder, lambda now: on_bytes(now.done_bytes, size)) as [ready]:
        assert ready.staged is not None  # only a reference stays where it is
        on_bytes(size, size)
        dest = claim_path(root, names(), reserved_raw_paths(project))
        return fill_claimed(dest, partial(publish_completed_file, ready.staged))


def _kept_stem(path: Path) -> str:
    return _NAME_RE.sub("_", path.stem).encode()[:_NAME_MAX_BYTES].decode(errors="ignore")


def _kept_name(path: Path) -> str:
    return _kept_stem(path) + _NAME_RE.sub("_", path.suffix)[:_ENDING_MAX]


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

"""The sound of a video file as an audio file of the project (#6033).

It is written beside the project's audio before the project is held, as an imported file is, and
gets its name only when it is whole. A cancel or a full disk leaves nothing behind.
"""

from __future__ import annotations

import errno
import shutil
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg import runtime as ffmpeg_runtime
from podcast_mcp.engines.room_tone import schedule_room_tone_pool
from podcast_mcp.engines.track_media import media_asset_from_path
from podcast_mcp.engines.video_probe_parser import parse_audio_streams
from podcast_mcp.engines.video_sound import VideoSound, video_sound
from podcast_mcp.models import MediaAsset, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._camera_files import staging_folder
from podcast_mcp.services.media.media_store import claim_raw_path
from podcast_mcp.services.media.waveform import schedule_track_waveforms
from podcast_mcp.util import process
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.text import sizes_apart
from podcast_mcp.util.write_failure import DiskSpaceShortError, is_disk_full

__all__ = [
    "AddedSound",
    "MadeSound",
    "SoundToMake",
    "add_video_sound",
    "made_sounds",
    "prepare_new_track",
    "publish_sound",
    "refuse_silent",
    "which_sound",
]


@dataclass(frozen=True)
class SoundToMake:
    #: What messages call the file, and its WAV is named after.
    name: str
    path: Path
    sound: VideoSound
    #: As its header tells. Only for the progress and the disk space.
    duration_sec: float

    @property
    def bytes(self) -> int:
        return self.sound.wav_bytes(self.duration_sec)


@dataclass(frozen=True)
class MadeSound:
    """A finished WAV that is not in the show yet. The path in *media* is not set."""

    name: str
    staged: Path
    media: MediaAsset


def refuse_silent(name: str) -> CodedValueError:
    return CodedValueError(f"{name} has no sound.", code="invalid_audio")


def which_sound(name: str, sound: VideoSound) -> str | None:
    """Which sound track of several is used, or None for a file with one."""
    if sound.count < 2:
        return None
    return f"{name} has {sound.count} sound tracks, and ShareCut uses number {sound.index + 1}."


def free_bytes(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _write(item: SoundToMake, staged: Path, on_progress: Callable[[float, str], None]) -> MadeSound:
    whole = item.bytes or 1
    unreadable = CodedValueError(
        f"The sound of {item.name} can't be read. The file may be damaged.", code="invalid_audio"
    )

    def look() -> bool:
        """Asked while FFmpeg runs. *on_progress* raises to stop it."""
        done = staged.stat().st_size if staged.exists() else 0
        on_progress(min(1.0, done / whole), f"Taking the sound out of {item.name}")
        return False

    look()
    try:
        ffmpeg_runtime._run_cancellable(
            item.sound.wav_args(FFmpegEngine().ffmpeg, item.path, staged), look
        )
    except process.CalledProcessError as exc:
        if is_disk_full(exc):
            raise OSError(errno.ENOSPC, "No space left on device") from exc
        raise unreadable from exc
    try:
        return MadeSound(item.name, staged, media_asset_from_path(staged, store_path=""))
    except ValueError as exc:  # a sound track without a single sample
        raise unreadable from exc


@contextmanager
def made_sounds(
    items: Sequence[SoundToMake], raw_dir: Path, on_progress: Callable[[float, str], None]
) -> Iterator[list[MadeSound]]:
    """Write the sound of each file into a folder in *raw_dir* that is gone at the end.

    *on_progress* gets the share of all of them that is written. What it raises stops it.
    """
    if not items:
        yield []
        return
    raw_dir.mkdir(parents=True, exist_ok=True)
    need = sum(item.bytes for item in items)
    if need > (free := free_bytes(raw_dir)):
        more, less = sizes_apart(need, free)
        raise DiskSpaceShortError(
            f"There isn't enough disk space for the sound. It needs {more}, and {less} is free."
        )
    made: list[MadeSound] = []

    def tell(share: float, text: str) -> None:
        on_progress((len(made) + share) / len(items), text)

    with staging_folder(raw_dir) as folder:
        for item in items:
            made.append(_write(item, folder / f"{len(made)}.wav", tell))
        yield made


def publish_sound(workspace: Path, made: MadeSound, reserved: Collection[str]) -> Path:
    """Give a finished WAV a free name in ``raw/``, after the file that it is from."""
    dest = claim_raw_path(workspace, f"{Path(made.name).stem}.wav", reserved)
    try:
        return publish_completed_file(made.staged, dest)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class AddedSound:
    path: Path
    #: With its path in the project.
    media: MediaAsset
    #: Which sound track of the file it is, where the file has several.
    note: str | None


def add_video_sound(workspace: Path, source: Path, reserved: Collection[str]) -> AddedSound:
    """The WAV in ``raw/`` with the sound of *source*, for a track of its own."""
    payload = FFmpegEngine().probe_video_json(source)
    sound = video_sound(parse_audio_streams(payload))
    if sound is None:
        raise refuse_silent(source.name)
    duration = float(payload.get("format", {}).get("duration") or 0.0)
    item = SoundToMake(source.name, source, sound, duration)
    with (
        resolve_progress_task("video_sound", "Import sound", total=100) as task,
        made_sounds(
            [item],
            workspace / "raw",
            lambda share, text: task.advance_to(round(100 * share), message=text),
        ) as (made,),
    ):
        path = publish_sound(workspace, made, reserved)
    media = made.media.model_copy(update={"path": path.relative_to(workspace).as_posix()})
    return AddedSound(path, media, which_sound(source.name, sound))


def prepare_new_track(ws: ProjectWorkspace, track_id: str) -> None:
    """Make in the background what a track that was just added is about to need."""
    track = ws.project.track_by_id(track_id)
    if track is None:
        return
    schedule_track_waveforms(ws.project, track, defaults=ws.effective_config())
    if track.role == TrackRole.DIALOGUE:
        schedule_room_tone_pool(ws.project, track_id)

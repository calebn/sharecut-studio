"""The sound of a video file as an audio file of the project (#6033).

It is written beside the project's audio before the project is held, as an imported file is, and
gets its name only when it is whole. A cancel or a full disk leaves nothing behind.
"""

from __future__ import annotations

import errno
import logging
import shutil
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg import runtime as ffmpeg_runtime
from podcast_mcp.engines.room_tone_pool import schedule_room_tone_pool
from podcast_mcp.engines.track_media import media_asset_from_path
from podcast_mcp.engines.video_identity import is_video_media_path
from podcast_mcp.engines.video_sound import SoundOfFile, SoundWav, VideoSound, sound_of_file
from podcast_mcp.models import MediaAsset, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._camera_files import staging_folder
from podcast_mcp.services.media.media_store import claim_raw_path
from podcast_mcp.services.media.waveform import schedule_track_waveforms
from podcast_mcp.util import process
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.chapter_clock import chapter_clock
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.text import sizes_apart
from podcast_mcp.util.write_failure import (
    DiskSpaceShortError,
    is_disk_full,
    project_write_failed,
)

__all__ = [
    "AddedSound",
    "MadeSound",
    "SoundToMake",
    "add_video_sound",
    "full_disk_told",
    "made_sounds",
    "prepare_new_track",
    "publish_sound",
    "sound_to_make",
    "video_wavs",
    "wavs_to_hear",
]

log = logging.getLogger(__name__)

#: Sound that stops this much before it should was cut off. Less is a codec's rounding.
_CUT_OFF_SEC = 1.0


@dataclass(frozen=True)
class SoundToMake:
    #: What messages call the file, and its WAV is named after.
    name: str
    path: Path
    sound: VideoSound
    #: How long the file is, as its header tells.
    duration_sec: float
    #: How far into the file its sound goes, where the header tells.
    sound_sec: float | None = None
    #: Only to listen to, up to this second: small and in mono. None for the sound as it is.
    heard_sec: float | None = None

    @property
    def bytes(self) -> int:
        if self.heard_sec is None:
            return self.sound.wav_bytes(self.duration_sec)
        return self.sound.heard_bytes(min(self.duration_sec, self.heard_sec))

    def argv(self, staged: Path) -> list[str]:
        engine = FFmpegEngine()
        if self.heard_sec is None:
            return self.sound.wav_args(engine, self.path, staged)
        return self.sound.heard_args(engine, self.path, staged, self.heard_sec)


@dataclass(frozen=True)
class MadeSound:
    """A finished WAV that is not in the show yet. The path in *media* is not set."""

    name: str
    staged: Path
    media: MediaAsset
    #: How its samples are written.
    codec: str
    #: What to tell about it, a sentence or two each: which sound track it is, what is missing.
    notes: tuple[str, ...]


def sound_to_make(
    path: Path, found: SoundOfFile, *, heard_sec: float | None = None, if_silent: str = ""
) -> SoundToMake:
    """What to take out of the video *path*, where *found* is.

    Refused without sound. *if_silent* ends that sentence with what to do instead.
    """
    sound = found.sound
    if sound is None:
        raise CodedValueError(f"{path.name} has no sound{if_silent}.", code="invalid_audio")
    end = None if sound.end_sec is None else sound.end_sec - found.start_sec
    return SoundToMake(path.name, path, sound, found.duration_sec, end, heard_sec)


def free_bytes(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _where(item: SoundToMake, folder: Path) -> str:
    """Which disk has no room, where it can be another than the one with the show."""
    return "" if item.heard_sec is None else f" in the folder for temporary files, {folder}"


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
        log_text = ffmpeg_runtime._run_cancellable(item.argv(staged), look)
    except process.CalledProcessError as exc:
        if is_disk_full(exc):
            raise DiskSpaceShortError(
                f"The disk is full, so the sound of {item.name} can't be taken out. Free some "
                f"space{_where(item, staged.parent.parent)}, then try again."
            ) from exc
        raise unreadable from exc
    try:
        media = media_asset_from_path(staged, store_path="")
    except ValueError as exc:  # a sound track without a single sample
        raise unreadable from exc
    damaged = item.sound.damage_in(log_text)
    notes = item.sound.which(item.name), _damage(item, media.duration_sec or 0.0, damaged)
    return MadeSound(item.name, staged, media, item.sound.wav_codec, tuple(filter(None, notes)))


def _damage(item: SoundToMake, made_sec: float, damaged: bool) -> str | None:
    """What is missing of a file that was cut off or damaged. FFmpeg goes on past both."""
    if item.heard_sec is not None:
        return None  # nobody gets this sound
    # In a file without damage a sound that stops before the picture can be meant so.
    whole = item.sound_sec or (item.duration_sec if damaged else 0.0)
    if made_sec < whole - _CUT_OFF_SEC:
        sure = item.sound_sec is not None and item.sound.end_is_sure
        return (
            f"The sound of {item.name} stops at {chapter_clock(made_sec)}"
            f"{f' instead of {chapter_clock(whole)}' if sure else ''}. The file may be cut off or "
            "still copying. If you have a whole one, import that instead."
        )
    if damaged:
        return (
            f"Parts of the sound of {item.name} can't be read and may be missing. The file may "
            "be damaged. If you have a good copy, import that instead."
        )
    return None


@contextmanager
def made_sounds(
    items: Sequence[SoundToMake],
    raw_dir: Path,
    on_progress: Callable[[float, str], None],
    more_bytes: int = 0,
) -> Iterator[list[MadeSound]]:
    """Write the sound of each file into a folder in *raw_dir* that is gone at the end.

    *on_progress* gets the share of all of them that is written. What it raises stops it.
    *more_bytes* is what the caller writes there while the folder exists.
    """
    if not items:
        yield []
        return
    raw_dir.mkdir(parents=True, exist_ok=True)
    need = sum(item.bytes for item in items) + more_bytes
    if need > (free := free_bytes(raw_dir)):
        more, less = sizes_apart(need, free)
        raise DiskSpaceShortError(
            f"There isn't enough disk space for the sound. It needs {more}, and {less} is free"
            f"{_where(items[0], raw_dir)}."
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
    #: Which sound track of several it is, and what is missing of a damaged file.
    note: str | None


@contextmanager
def full_disk_told(folder: Path) -> Iterator[None]:
    """Say a full disk in a plain sentence with a code, also where FFmpeg met it."""
    try:
        yield
    except (OSError, process.CalledProcessError) as exc:
        if not is_disk_full(exc):
            raise
        met = exc if isinstance(exc, OSError) else OSError(errno.ENOSPC, "No space left on device")
        raise project_write_failed(met, folder) or met from exc


@contextmanager
def _with_a_bar(
    items: Sequence[SoundToMake], folder: Path, more_bytes: int = 0
) -> Iterator[list[MadeSound]]:
    """:func:`made_sounds` with a progress bar of its own."""
    with (
        full_disk_told(folder),
        resolve_progress_task("video_sound", "Import sound", total=100) as task,
        made_sounds(
            items,
            folder,
            lambda share, text: task.advance_to(round(100 * share), message=text),
            more_bytes,
        ) as made,
    ):
        yield made


def add_video_sound(workspace: Path, source: Path, reserved: Collection[str]) -> AddedSound:
    """The WAV in ``raw/`` with the sound of *source*, for a track of its own."""
    with _with_a_bar([sound_to_make(source, sound_of_file(source))], workspace / "raw") as (made,):
        path = publish_sound(workspace, made, reserved)
    media = made.media.model_copy(update={"path": path.relative_to(workspace).as_posix()})
    return AddedSound(path, media, " ".join(made.notes) or None)


@dataclass(frozen=True)
class VideoWavs:
    """WAVs of videos, by the path of each video."""

    wavs: Mapping[Path, SoundWav] = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def to_read(self, path: Path) -> Path:
        """The WAV of the video *path*. Any other file is read as it is."""
        return self.wavs[path].path if path in self.wavs else path


@contextmanager
def _wavs(items: Sequence[SoundToMake], folder: Path, more_bytes: int = 0) -> Iterator[VideoWavs]:
    if not items:
        yield VideoWavs()
        return
    with _with_a_bar(items, folder, more_bytes) as sounds:
        yield VideoWavs(
            {
                item.path: SoundWav(made.staged, made.codec)
                for item, made in zip(items, sounds, strict=True)
            },
            tuple(note for made in sounds for note in made.notes),
        )


def _videos(paths: Iterable[Path]) -> list[Path]:
    return [path for path in dict.fromkeys(paths) if is_video_media_path(path)]


@contextmanager
def video_wavs(
    groups: Sequence[tuple[str, Sequence[Path]]],
    raw_dir: Path,
    copied: Iterable[tuple[Path, float]],
) -> Iterator[VideoWavs]:
    """Give each video of the speakers a WAV in *raw_dir* to read in its place, gone at the end.

    An ingest looks for the offsets between the files, so it has to listen to what the tracks
    get: the main sound track, in step with the picture. *copied* tells which files it cuts a
    part out of, and of how many seconds. The others it can move into place.
    """
    videos = _videos(path for _name, paths in groups for path in paths)
    items = [sound_to_make(path, sound_of_file(path)) for path in videos]
    by_path = {item.path: item for item in items}
    more = sum(
        by_path[path].sound.wav_bytes(min(seconds, by_path[path].duration_sec))
        for path, seconds in copied
        if path in by_path
    )
    with _wavs(items, raw_dir, more) as wavs:
        yield wavs


@contextmanager
def wavs_to_hear(paths: Iterable[Path], up_to_sec: float) -> Iterator[VideoWavs]:
    """:func:`video_wavs` for a search for offsets alone, which needs no more than *up_to_sec*.

    They are small, and on the disk for temporary files. The next one removes what a run that was
    killed left there. A disk that is full while the search runs is told as :func:`full_disk_told`.
    """
    items = [
        sound_to_make(path, sound_of_file(path), heard_sec=up_to_sec) for path in _videos(paths)
    ]
    folder = Path(tempfile.gettempdir())
    with full_disk_told(folder), _wavs(items, folder) as wavs:
        yield wavs


def prepare_new_track(ws: ProjectWorkspace, track_id: str) -> None:
    """Make in the background what a track that was just added is about to need.

    The track is saved, and all of this is made again when it is asked for. So what fails here
    is no reason to call the import failed.
    """
    track = ws.project.track_by_id(track_id)
    if track is None:
        return
    try:
        schedule_track_waveforms(ws.project, track, defaults=ws.effective_config())
        if track.role == TrackRole.DIALOGUE:
            schedule_room_tone_pool(ws.project, track_id)
    except OSError as exc:
        log.warning("a new track can't be prepared: %s", type(exc).__name__)

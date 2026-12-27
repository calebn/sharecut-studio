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
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg import runtime as ffmpeg_runtime
from podcast_mcp.engines.room_tone import schedule_room_tone_pool
from podcast_mcp.engines.track_media import media_asset_from_path
from podcast_mcp.engines.video_identity import is_video_media_path
from podcast_mcp.engines.video_probe_parser import AudioStreamInfo, parse_audio_streams
from podcast_mcp.engines.video_sound import SoundWav, VideoSound, video_sound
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
from podcast_mcp.util.write_failure import DiskSpaceShortError, is_disk_full

__all__ = [
    "AddedSound",
    "MadeSound",
    "SoundToMake",
    "add_video_sound",
    "made_sounds",
    "prepare_new_track",
    "publish_sound",
    "sound_to_make",
    "video_wavs",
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

    @property
    def bytes(self) -> int:
        return self.sound.wav_bytes(self.duration_sec)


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
    path: Path,
    streams: Sequence[AudioStreamInfo],
    *,
    start_sec: float,
    duration_sec: float,
    if_silent: str = "",
) -> SoundToMake:
    """What to take out of the video *path*, whose clock begins at *start_sec*.

    Refused without sound. *if_silent* ends that sentence with what to do instead.
    """
    sound = video_sound(streams)
    if sound is None:
        raise CodedValueError(f"{path.name} has no sound{if_silent}.", code="invalid_audio")
    end = None if sound.end_sec is None else sound.end_sec - start_sec
    return SoundToMake(path.name, path, sound, duration_sec, end)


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
        errors = ffmpeg_runtime._run_cancellable(
            item.sound.wav_args(FFmpegEngine().ffmpeg, item.path, staged), look
        )
    except process.CalledProcessError as exc:
        if is_disk_full(exc):
            raise OSError(errno.ENOSPC, "No space left on device") from exc
        raise unreadable from exc
    try:
        media = media_asset_from_path(staged, store_path="")
    except ValueError as exc:  # a sound track without a single sample
        raise unreadable from exc
    notes = item.sound.which(item.name), _damage(item, media.duration_sec or 0.0, bool(errors))
    return MadeSound(item.name, staged, media, item.sound.wav_codec, tuple(filter(None, notes)))


def _damage(item: SoundToMake, made_sec: float, errors: bool) -> str | None:
    """What is missing of a file that was cut off or damaged. FFmpeg goes on past both."""
    # Without errors a sound that stops before the picture can be meant so.
    whole = item.sound_sec or (item.duration_sec if errors else 0.0)
    if made_sec < whole - _CUT_OFF_SEC:
        return (
            f"The sound of {item.name} stops at {chapter_clock(made_sec)} instead of "
            f"{chapter_clock(whole)}. The file may be cut off or still copying. "
            "If you have a whole one, import that instead."
        )
    if errors:
        return (
            f"Parts of the sound of {item.name} can't be read and may be missing. The file may "
            "be damaged. If you have a good copy, import that instead."
        )
    return None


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
    #: Which sound track of several it is, and what is missing of a damaged file.
    note: str | None


@contextmanager
def _sounds_of(sources: Sequence[Path], raw_dir: Path) -> Iterator[list[MadeSound]]:
    """The sound of each of *sources*, with a progress bar of its own. See :func:`made_sounds`."""
    items: list[SoundToMake] = []
    for source in sources:
        try:
            payload = FFmpegEngine().probe_video_json(source)
        except CodedValueError as exc:
            raise CodedValueError(
                f"{source.name} can't be read. It may be damaged or still copying.",
                code="probe_failed",
            ) from exc
        header = payload.get("format", {})
        items.append(
            sound_to_make(
                source,
                parse_audio_streams(payload),
                start_sec=float(header.get("start_time") or 0.0),
                duration_sec=float(header.get("duration") or 0.0),
            )
        )
    with (
        resolve_progress_task("video_sound", "Import sound", total=100) as task,
        made_sounds(
            items,
            raw_dir,
            lambda share, text: task.advance_to(round(100 * share), message=text),
        ) as made,
    ):
        yield made


def add_video_sound(workspace: Path, source: Path, reserved: Collection[str]) -> AddedSound:
    """The WAV in ``raw/`` with the sound of *source*, for a track of its own."""
    with _sounds_of([source], workspace / "raw") as (made,):
        path = publish_sound(workspace, made, reserved)
    media = made.media.model_copy(update={"path": path.relative_to(workspace).as_posix()})
    return AddedSound(path, media, " ".join(made.notes) or None)


@dataclass(frozen=True)
class VideoWavs:
    """WAVs of videos, by the path of each video."""

    wavs: Mapping[Path, SoundWav]
    notes: tuple[str, ...]

    def to_read(self, path: Path) -> Path:
        """The WAV of the video *path*. Any other file is read as it is."""
        return self.wavs[path].path if path in self.wavs else path


@contextmanager
def video_wavs(paths: Iterable[Path], folder: Path | None = None) -> Iterator[VideoWavs]:
    """Give each video among *paths* a WAV to read in its place, gone at the end.

    An ingest looks for the offsets between the files, so it has to listen to what the tracks
    get: the main sound track, in step with the picture. Without a *folder* they are on the
    disk for temporary files.
    """
    videos = [path for path in dict.fromkeys(paths) if is_video_media_path(path)]
    if not videos:
        yield VideoWavs({}, ())
        return
    with (
        tempfile.TemporaryDirectory() if folder is None else nullcontext(folder) as at,
        _sounds_of(videos, Path(at)) as sounds,
    ):
        yield VideoWavs(
            {
                video: SoundWav(made.staged, made.codec)
                for video, made in zip(videos, sounds, strict=True)
            },
            tuple(note for made in sounds for note in made.notes),
        )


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

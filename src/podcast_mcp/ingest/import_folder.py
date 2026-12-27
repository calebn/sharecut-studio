from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from unicodedata import normalize

from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine
from podcast_mcp.engines.ffmpeg.probe import ProbeIncomplete
from podcast_mcp.engines.video_identity import is_video_media_path
from podcast_mcp.engines.video_ingest_plan import short_name, video_person
from podcast_mcp.engines.video_sound import sound_of_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.text import name_key
from podcast_mcp.util.workspace_paths import resolve_within

AUDIO_EXTENSIONS = frozenset({".wav", ".aif", ".aiff", ".flac", ".m4a", ".mp3", ".aac", ".ogg"})
DEFAULT_MAX_FILES = 32
DEFAULT_MAX_TOTAL_DURATION_SEC = 12 * 3600
MANY_FILES_WARN = 8
SHORT_FILE_RATIO = 0.5
VendorHint = Literal["zoom", "riverside", "zencastr", "squadcast", "unknown"]

_VENDOR_TOKENS: tuple[VendorHint, ...] = ("zoom", "riverside", "zencastr", "squadcast")
_NOISE_TOKENS = frozenset(
    {
        "audio",
        "track",
        "recording",
        "raw",
        "wav",
        "mp3",
        "m4a",
        "flac",
        "aac",
        "ogg",
        "zoom",
        "riverside",
        "zencastr",
        "squadcast",
    }
)
_MIX_TOKENS = ("mix", "combined")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LONG_DIGITS_RE = re.compile(r"\d{8,}")
_GUID_RE = re.compile(
    r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
    re.IGNORECASE,
)
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


@dataclass
class ScannedFile:
    path: Path
    filename: str
    speaker_label: str
    duration_sec: float
    sample_rate: int
    channels: int


@dataclass
class FolderScan:
    audio_dir: Path
    files: list[ScannedFile]
    skipped: list[ScannedFile]
    vendor_hint: VendorHint
    warnings: list[str] = field(default_factory=list)


def filename_stem_parts(filename: str) -> list[str]:
    """Tokenize a recorder filename the same way ``derive_speaker_label`` does."""
    stem = normalize("NFC", Path(filename).stem)
    stem = _GUID_RE.sub(" ", stem)
    stem = _DATE_RE.sub(" ", stem)
    stem = _LONG_DIGITS_RE.sub(" ", stem)
    stem = _CAMEL_RE.sub(" ", stem)
    return [p for p in re.split(r"[\s_\-.]+", stem) if p]


def derive_speaker_label(filename: str, fallback_index: int = 1) -> str:
    """Conservative speaker label from a recorder filename.

    Strips the extension, vendor/noise tokens (``audio``, ``track``, ``recording``,
    ``raw``, ``wav``, dates, long digit runs, GUID-like ids, Zoom/Riverside/
    Zencastr/SquadCast), splits on ``_`` ``-`` ``.`` and camelCase, then
    title-cases the remainder. Role words such as ``host`` / ``guest`` are kept
    (``host-caleb.wav`` → ``Host Caleb``). Empty remainder → ``speaker_{n}``.
    """
    words = [
        p
        for p in filename_stem_parts(filename)
        if p.lower() not in _NOISE_TOKENS and not p.isdigit()
    ]
    if not words:
        return f"speaker_{fallback_index}"
    return " ".join(_title_word(w) for w in words)


def detect_vendor_hint(*texts: str) -> VendorHint:
    blob = " ".join(texts).lower()
    for token in _VENDOR_TOKENS:
        if token in blob:
            return token
    return "unknown"


def scan_recorder_folder(
    audio_dir: Path,
    *,
    engine: FFmpegEngine | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_duration_sec: float = DEFAULT_MAX_TOTAL_DURATION_SEC,
    named: Collection[str] = (),
    on_probe: Callable[[int, int, str], None] | None = None,
) -> FolderScan:
    """List audio in *audio_dir*, probe via FFmpeg, and derive speaker labels.

    A folder with only videos has their sound. Beside audio files a video is somebody's camera,
    so it is left out unless *named* has its file name, or its stem where no audio file has that:
    whoever is in it has a file.

    Does not copy files or write a manifest. Refuses to use child symlinks that resolve
    outside *audio_dir*. Mix-named files (``*mix*``, ``*combined*``, ``*stereo*``)
    are skipped unless they are the only audio files.
    """
    root = _require_readable_dir(audio_dir)
    candidates = _list_candidates(audio_dir, root)
    videos = [path for path in candidates if is_video_media_path(path)]
    audio = [path for path in candidates if path not in videos]
    kept, skipped = _partition_mix_files(audio or videos)
    cameras: list[Path] = []
    if audio:
        wanted = _named_videos(videos, audio, named)
        kept = sorted([*kept, *wanted], key=_by_name)
        cameras = [path for path in videos if path not in wanted]
    for path in kept:
        _refuse_symlink_escape(path, root)
    if len(kept) > max_files:
        raise CodedValueError(
            f"recorder folder has {len(kept)} files; bound is {max_files}",
            code="ingest_too_many_files",
        )
    if not kept:
        raise CodedValueError(
            f"no audio or video files found in {audio_dir}", code="ingest_no_audio_files"
        )

    probe_engine = engine or FFmpegEngine()
    files: list[ScannedFile] = []
    silent: list[Path] = []
    unreadable: list[Path] = []
    unchecked: list[Path] = []
    several: list[str] = []
    total_duration = 0.0
    for index, path in enumerate(kept, start=1):
        try:
            heard = _sound_in(path, probe_engine)
            if heard is None:
                silent.append(path)
                continue
        except ProbeIncomplete:
            unchecked.append(path)
            continue
        except (CalledProcessError, CodedValueError):
            unreadable.append(path)
            continue
        finally:
            if on_probe is not None:
                on_probe(index, len(kept), path.name)
        several += [heard.note] if heard.note else []
        total_duration += heard.duration_sec
        if total_duration > max_total_duration_sec:
            raise CodedValueError(
                f"probed duration {total_duration:.1f}s exceeds bound {max_total_duration_sec:.1f}s",
                code="ingest_duration_limit_exceeded",
            )
        files.append(
            ScannedFile(
                path=path,
                filename=path.name,
                speaker_label=_speaker_label(path, index),
                duration_sec=heard.duration_sec,
                sample_rate=heard.sample_rate,
                channels=heard.channels,
            )
        )

    if not files:
        said = [
            f"no file in {audio_dir} could be read as audio: {_names(unreadable)}"
            if unreadable
            else f"no file with sound found in {audio_dir}"
        ]
        said += [_unchecked_text(unchecked)] if unchecked else []
        raise CodedValueError("; ".join(said), code="ingest_no_audio_files")
    skipped_rows = [
        ScannedFile(
            path=path,
            filename=path.name,
            speaker_label=_speaker_label(path, i),
            duration_sec=0.0,
            sample_rate=0,
            channels=0,
        )
        for i, path in enumerate([*skipped, *cameras, *silent, *unreadable, *unchecked], start=1)
    ]
    vendor_hint = detect_vendor_hint(root.name, *(p.name for p in kept), *(p.name for p in skipped))
    warnings = [
        *_scan_warnings(files),
        *_left_out_warnings(skipped, cameras, silent, unreadable, unchecked),
        *several,
    ]
    return FolderScan(
        audio_dir=root,
        files=files,
        skipped=skipped_rows,
        vendor_hint=vendor_hint,
        warnings=warnings,
    )


def _by_name(path: Path) -> tuple[str, str]:
    return path.name.lower(), path.name


def _names(paths: Sequence[Path]) -> str:
    return ", ".join(path.name for path in paths)


def _unchecked_text(paths: Sequence[Path]) -> str:
    return f"couldn't be checked: {_names(paths)}. Try again"


def _named_videos(
    videos: Sequence[Path], audio: Sequence[Path], named: Collection[str]
) -> list[Path]:
    """The videos that *named* means. A stem means the audio file, where one has it."""
    stems = {path.stem for path in audio}
    return [
        path
        for path in videos
        if path.name in named or (path.stem in named and path.stem not in stems)
    ]


def _left_out_warnings(
    skipped: Sequence[Path],
    cameras: Sequence[Path],
    silent: Sequence[Path],
    unreadable: Sequence[Path],
    unchecked: Sequence[Path],
) -> list[str]:
    warnings: list[str] = []
    if skipped:
        warnings.append("skipped mix/combined/stereo filename(s): " + _names(skipped))
    if cameras:
        warnings.append(
            f"left out as cameras, because the folder has audio files: {_names(cameras)}. For "
            "someone who has no audio file here, name the person of the video: "
            f'--speaker "{cameras[0].name}=Name"'
        )
    if silent:
        warnings.append("no sound in: " + _names(silent))
    if unreadable:
        warnings.append("could not be opened or read as audio: " + _names(unreadable))
    if unchecked:
        warnings.append(f"left out: {_unchecked_text(unchecked)}")
    return warnings


def _require_readable_dir(audio_dir: Path) -> Path:
    if not audio_dir.is_dir():
        raise CodedValueError(
            f"not a readable directory: {audio_dir}", code="ingest_dir_unreadable"
        )
    try:
        root = audio_dir.resolve()
        next(audio_dir.iterdir(), None)
    except OSError as exc:
        raise CodedValueError(
            f"not a readable directory: {audio_dir}", code="ingest_dir_unreadable"
        ) from exc
    return root


def _speaker_label(path: Path, index: int) -> str:
    if is_video_media_path(path):
        return short_name(video_person(path))
    return derive_speaker_label(path.name, fallback_index=index)


def _list_candidates(audio_dir: Path, root: Path) -> list[Path]:
    try:
        entries = list(audio_dir.iterdir())
    except OSError as exc:
        raise CodedValueError(
            f"cannot read directory: {audio_dir}", code="ingest_dir_unreadable"
        ) from exc
    out: list[Path] = []
    for entry in sorted(entries, key=_by_name):
        if entry.name.startswith("."):
            continue
        if entry.suffix.lower() not in AUDIO_EXTENSIONS and not is_video_media_path(entry):
            continue
        if entry.is_file() or _escapes(entry, root):
            out.append(entry)
    return out


def _escapes(entry: Path, root: Path) -> bool:
    """Whether *entry* leads out of the folder. It counts as a file, so that using it is refused."""
    try:
        _refuse_symlink_escape(entry, root)
    except CodedValueError:
        return True
    return False


def _refuse_symlink_escape(entry: Path, root: Path) -> None:
    try:
        resolve_within(root, str(entry.absolute()))
    except OSError as exc:
        raise CodedValueError(
            f"cannot resolve path: {entry.name}", code="ingest_symlink_escape"
        ) from exc
    except ValueError:
        raise CodedValueError(
            f"symlink escapes recorder folder: {entry.name}", code="ingest_symlink_escape"
        ) from None


def _is_mix_name(name: str) -> bool:
    stem = Path(name).stem.lower()
    parts = re.split(r"[\s_\-.]+", stem)
    return any(part in _MIX_TOKENS for part in parts if part)


def _partition_mix_files(candidates: list[Path]) -> tuple[list[Path], list[Path]]:
    mix = [p for p in candidates if _is_mix_name(p.name)]
    keep = [p for p in candidates if not _is_mix_name(p.name)]
    if keep:
        return keep, mix
    return candidates, []


@dataclass(frozen=True)
class _Heard:
    duration_sec: float
    sample_rate: int
    channels: int
    note: str | None = None


def _sound_in(path: Path, engine: FFmpegEngine) -> _Heard | None:
    """The sound of a recording, or None for a video without sound."""
    if not is_video_media_path(path):
        probe = _probe_audio(engine, path)
        return _Heard(probe.require_duration_sec(), probe.sample_rate, probe.channels)
    found = sound_of_file(path)
    sound = found.sound
    if sound is None:
        return None
    return _Heard(
        found.duration_sec, sound.sample_rate, sound.source_channels, sound.which(path.name)
    )


def _probe_audio(engine: FFmpegEngine, path: Path) -> AudioProbe:
    return engine.probe(path, untrusted=True)


def _title_word(word: str) -> str:
    if any(ch.isupper() for ch in word[1:]):
        return word
    return word[:1].upper() + word[1:].lower()


def _scan_warnings(files: list[ScannedFile]) -> list[str]:
    warnings: list[str] = []
    labels = [row.speaker_label for row in files]
    seen: set[str] = set()
    dupes: list[str] = []
    for label in labels:
        if name_key(label) in seen and label not in dupes:
            dupes.append(label)
        seen.add(name_key(label))
    if dupes:
        warnings.append("duplicate speaker labels: " + ", ".join(dupes))
    if len(files) > MANY_FILES_WARN:
        warnings.append(f"{len(files)} files found (typical recorder export is ≤ 8)")
    rates = {row.sample_rate for row in files}
    if len(rates) > 1:
        warnings.append("sample-rate mismatch: " + ", ".join(str(r) for r in sorted(rates)))
    channels = {row.channels for row in files}
    if 1 in channels and any(ch > 1 for ch in channels):
        warnings.append("mono and stereo files mixed in the same folder")
    if len(files) >= 2:
        durations = sorted(row.duration_sec for row in files)
        mid = len(durations) // 2
        median = durations[mid] if len(durations) % 2 else (durations[mid - 1] + durations[mid]) / 2
        if median > 0:
            short = [row.filename for row in files if row.duration_sec < SHORT_FILE_RATIO * median]
            if short:
                warnings.append(
                    "much shorter than the rest (late joiner / partial): " + ", ".join(short)
                )
    return warnings

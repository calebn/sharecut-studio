"""The sound of b-roll's own file, ready to play on a track (#6045).

It is a WAV in the project folder that starts where the file starts. Its name ends in the
fingerprint of the file, so the sound of a file is taken out once, and never taken for another's.
``edits/overlay_sound.py`` puts it on the timeline and keeps it with the picture.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.track_media import media_asset_from_path
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_sound import sound_of_file
from podcast_mcp.models import (
    CLIP_GAIN_MIN_DB,
    EpisodeProject,
    Overlay,
    OverlaySound,
    SourceRecording,
)
from podcast_mcp.services.media.video_sound_file import full_disk_told, made_sounds, sound_to_make
from podcast_mcp.util.atomic_file import publish_completed_file

OVERLAY_FOLDER = Path("raw") / "overlays"
#: The level that Prepare gives the talk, where the settings name none (``balance.dialogue_lufs``).
TALK_LUFS = -20.0
#: Enough of a long clip to tell how loud it is.
_LISTEN_SEC = 600.0


@dataclass(frozen=True)
class KeptSound:
    path: Path
    #: Which sound track of several it is, and what is missing of a damaged file.
    note: str | None = None
    #: Whether this call made it. Else the show had it.
    made: bool = False


def keep_overlay_sound(
    root: Path,
    video: Path,
    stem: str,
    on_bytes: Callable[[int, int], None] = lambda _written, _of: None,
) -> KeptSound:
    """The WAV with the sound of *video* in the project folder *root*, named after *stem*.

    Refused for a video without sound. *on_bytes* is told how much of it is written and of how
    much, and may raise to stop it, which leaves nothing behind.
    """
    folder = root / OVERLAY_FOLDER
    ending = f"-sound-{compute_quick_fp(video).digest[:12]}.wav"
    if held := sorted(folder.glob(f"*{ending}")):
        return KeptSound(held[0])
    item = sound_to_make(video, sound_of_file(video), if_silent=", so there is none to play")

    def tell(share: float, _text: str) -> None:
        on_bytes(round(share * item.bytes), item.bytes)

    with full_disk_told(folder), made_sounds([item], folder, tell) as (made,):
        path = publish_completed_file(made.staged, folder / f"{stem}{ending}")
    return KeptSound(path, " ".join(made.notes) or None, True)


def _louder_than_talk_db(wav: Path, overlay: Overlay, talk_lufs: float) -> float:
    """How far the part that plays is above the level of the talk, or 0 where it isn't."""
    length = min(overlay.end - overlay.start, _LISTEN_SEC)
    heard = FFmpegEngine().measure_loudness_screen(wav, (overlay.source_start, length))
    return max(0.0, heard["integrated_lufs"] - talk_lufs) if heard else 0.0


@dataclass(frozen=True)
class SoundToPlay:
    sound: OverlaySound
    #: The source to add to the show, unless it has it.
    source: SourceRecording | None
    note: str | None


def sound_to_play(
    project: EpisodeProject, root: Path, overlay: Overlay, video: SourceRecording, talk_lufs: float
) -> SoundToPlay:
    """The sound of *video* for the b-roll *overlay*, no louder than the talk."""
    root = root.expanduser().resolve()
    file = root / video.path
    kept = keep_overlay_sound(root, file, file.stem)
    path = kept.path.relative_to(root).as_posix()
    source = next((s for s in project.sources if s.path == path), None)
    added = None
    if source is None:
        media = media_asset_from_path(kept.path, store_path=path)
        taken, name, n = {s.id for s in project.sources}, f"{video.id}-sound", 2
        while name in taken:
            name, n = f"{video.id}-sound-{n}", n + 1
        source = added = SourceRecording(
            id=name,
            path=path,
            label=video.label or file.name,
            duration_sec=media.duration_sec,
            sample_rate=media.sample_rate,
            channels=media.channels,
        )
    down = _louder_than_talk_db(kept.path, overlay, talk_lufs)
    gain = max(CLIP_GAIN_MIN_DB, round(-down, 1)) if down else 0.0
    return SoundToPlay(OverlaySound(ref=source.id, gain_db=gain), added, kept.note)


__all__ = [
    "OVERLAY_FOLDER",
    "TALK_LUFS",
    "KeptSound",
    "SoundToPlay",
    "keep_overlay_sound",
    "sound_to_play",
]

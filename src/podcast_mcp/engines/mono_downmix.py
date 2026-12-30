"""How the channels of a recording come together: in a mono read, and on a track.

Integer WAV windows use :func:`read_open_wav_mono_window`, which averages channels.
ffmpeg's ``-ac 1`` uses its default stereo matrix (each input at about -3 dB), so
identical dual-mono stereo reads about +3.01 dB hotter than the wave path. Level
profiles and bounded windows on stereo lanes share the per-channel mean.

A field recorder's file has a microphone on each channel and names no speakers. FFmpeg takes
six of them for surround sound and drops the fourth as the subwoofer, so such a file is
averaged everywhere. A file that is surround sound keeps ffmpeg's matrix.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from podcast_mcp.util.batch_scope import scoped_by_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.wav import wav_speakers

_BOTH_SIDES = "pan=stereo|c0=c0|c1=c0"


def channel_mean_pan_filter(channels: int) -> str:
    if channels < 1:
        raise CodedValueError("channels must be >= 1", code="invalid_arguments")
    if channels == 1:
        return "pan=mono|c0=c0"
    weight = 1.0 / channels
    terms = "+".join(f"{weight:.12g}*c{i}" for i in range(channels))
    return f"pan=mono|c0={terms}"


def _speakers(path: Path) -> tuple[int, bool]:
    """The file's channels, and whether it says which speaker each one is for."""
    from podcast_mcp.engines.media_probe import probe_media

    def compute() -> tuple[int, bool]:
        found = wav_speakers(path)
        if found is not None:
            return max(1, found[0]), found[1]
        probe = probe_media(path)
        return (1, True) if probe is None else (max(1, probe.channels), probe.names_speakers)

    try:
        return scoped_by_file("mono_downmix.speakers", path, None, compute)
    except OSError:
        return compute()


def holds_microphones(path: Path) -> bool:
    """Whether each channel is a microphone of its own, which only a mean brings together."""
    channels, named = _speakers(path)
    return channels > 2 and not named


def ffmpeg_mono_mean_layout(path: Path) -> list[str]:
    channels, named = _speakers(path)
    if channels == 1 or (channels > 2 and named):
        return ["-ac", "1"]
    return ["-af", channel_mean_pan_filter(channels)]


def track_channels(path: Path) -> tuple[int, str]:
    """The channels *path* plays with on a track, and the filter that makes them.

    Surround sound keeps its own: the mix is made in stereo later, from samples that can't clip.
    """
    channels, named = _speakers(path)
    if channels <= 2 or named:
        return channels, ""
    return 1, channel_mean_pan_filter(channels)


def fill_channels(fill: Path, media: Path, media_filter: str) -> str:
    """The filter for the room tone under *media*, which has the channels of the recording.

    Without its bleed that recording is mono, and each channel of its room tone is the same.
    """
    alone = _speakers(media)[0] == 1 < _speakers(fill)[0]
    return ",".join(filter(None, ("pan=mono|c0=c0" if alone else "", media_filter)))


def lane_channels(paths: Iterable[Path]) -> tuple[int, dict[Path, str]]:
    """What the recordings of one track play with together, and each one's filter for it.

    FFmpeg would take the first one's channels, which makes a mono recording after a stereo one
    3 dB quieter, and a stereo one after a mono one mono.
    """
    own = {path: track_channels(path) for path in paths}
    widest = max((channels for channels, _ in own.values()), default=2)
    return widest, {
        path: ",".join(filter(None, (made, _BOTH_SIDES if channels < widest == 2 else "")))
        for path, (channels, made) in own.items()
    }

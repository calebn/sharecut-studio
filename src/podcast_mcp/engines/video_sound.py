"""The sound of a video file as a WAV that starts where the file starts (#6033).

Picture and sound of a file can begin at different moments, and a recorder can leave a hole in
its sound. Both are only in the timestamps, which a WAV has none of. So silence is written where
the file has no sound: second *t* of the WAV is then second *t* of the file, all the way.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg.runtime import _UNTRUSTED_PROTOCOLS
from podcast_mcp.engines.video_probe_parser import UNKNOWN_CODEC, AudioStreamInfo

#: A hole or an overlap up to this long, about one frame of picture, is left as it is. Some
#: recorders write timestamps that wobble by a few milliseconds.
_HOLE_SEC = 0.035
#: Below a sample at any rate, so that the sound starts on its own sample.
_SAME_SEC = 1e-6
_FALLBACK_RATE = 48_000


@dataclass(frozen=True)
class VideoSound:
    """The sound track of a video file that becomes a person's track."""

    #: Its place among the sound tracks of the file, and how many there are.
    index: int
    count: int
    codec_name: str
    sample_rate: int
    source_channels: int
    #: When it ends on the clock of the file, where the file says so.
    end_sec: float | None = None

    @property
    def channels(self) -> int:
        """Mono and stereo stay as they are. FFmpeg mixes more channels to stereo."""
        return min(2, self.source_channels)

    @property
    def wav_codec(self) -> str:
        """What loses nothing: 16 and 32 bit float sound as it is, everything else in 24 bit."""
        if self.codec_name.startswith(("pcm_f32", "pcm_f64")):
            return "pcm_f32le"
        return "pcm_s16le" if self.codec_name.startswith("pcm_s16") else "pcm_s24le"

    def which(self, name: str) -> str | None:
        """Which of several sound tracks of the file called *name* it is. None for its only one."""
        if self.count < 2:
            return None
        return f"{name} has {self.count} sound tracks, and ShareCut uses number {self.index + 1}."

    def wav_bytes(self, duration_sec: float) -> int:
        width = {"pcm_s16le": 2, "pcm_s24le": 3, "pcm_f32le": 4}[self.wav_codec]
        return round(duration_sec * self.sample_rate) * self.channels * width

    def wav_args(self, ffmpeg: str, source: Path, dest: Path) -> list[str]:
        """The FFmpeg run that writes the WAV. Its clock starts with the file's."""
        in_step = f"aresample=async=1:first_pts=0:min_comp={_SAME_SEC:f}:min_hard_comp={_HOLE_SEC}"
        layout = ",aformat=channel_layouts=stereo" if self.source_channels > 2 else ""
        return [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-protocol_whitelist",
            _UNTRUSTED_PROTOCOLS,
            "-i",
            str(source),
            "-map",
            f"0:a:{self.index}",
            "-map_metadata",
            "-1",
            "-af",
            f"{in_step}{layout}",
            "-c:a",
            self.wav_codec,
            "-f",
            "wav",
            "-rf64",
            "auto",
            str(dest),
        ]


def video_sound(streams: Sequence[AudioStreamInfo]) -> VideoSound | None:
    """The track that the file marks as its main one, else the first. None without one to hear."""
    playable = [
        (n, stream)
        for n, stream in enumerate(streams)
        if stream.channels != 0 and stream.codec_name != UNKNOWN_CODEC
    ]
    if not playable:
        return None
    index, stream = next((one for one in playable if one[1].is_default), playable[0])
    return VideoSound(
        index=index,
        count=len(playable),
        codec_name=stream.codec_name,
        sample_rate=stream.sample_rate or _FALLBACK_RATE,
        source_channels=stream.channels or 1,
        end_sec=stream.end_sec,
    )


@dataclass(frozen=True)
class SoundWav:
    """The WAV that was made of a video's sound."""

    path: Path
    #: How its samples are written, for whoever cuts a part out of it.
    codec: str


__all__ = ["SoundWav", "VideoSound", "video_sound"]

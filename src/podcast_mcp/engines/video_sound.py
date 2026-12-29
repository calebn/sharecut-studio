"""The sound of a video file as a WAV that starts where the file starts (#6033).

Picture and sound of a file can begin at different moments, and a recorder can leave a hole in
its sound. Both are only in the timestamps, which a WAV has none of. So silence is written where
the file has no sound: second *t* of the WAV is then second *t* of the file, all the way.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.probe import ProbeIncomplete, ProbeInvalidData
from podcast_mcp.engines.mono_downmix import channel_mean_pan_filter
from podcast_mcp.engines.video_probe_parser import (
    UNKNOWN_CODEC,
    AudioStreamInfo,
    parse_audio_streams,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import SubprocessError

#: A hole or an overlap up to this long, about one frame of picture, is left as it is. Some
#: recorders write timestamps that wobble by a few milliseconds.
_HOLE_SEC = 0.035
#: Below a sample at any rate, so that the sound starts on its own sample.
_SAME_SEC = 1e-6
_FALLBACK_RATE = 48_000
#: What the search for the offsets between recordings listens to: this rate, mono, 24 bit. In 16 bit
#: a very quiet pause would be zeros, which count as sound that was never recorded.
_HEARD_RATE = 8_000
#: Who writes a line of FFmpeg's log: ``[aac @ 0x55d0]``.
_LOG_NAME_RE = re.compile(r"\[([^\]@]+?) @ [^\]]*\]")
#: Trouble with reading the file. Other complaints are about what is in it, as a missing chapter
#: list, or about the picture, which FFmpeg looks at to open the file.
_READ_TROUBLE_RE = re.compile(
    r"partial file|ended prematurely|during demuxing|read error|input/output error"
    r"|ebml number|master element|error while decoding stream",
    re.IGNORECASE,
)
#: Decoders that are not called after their codec.
_DECODER_NAMES = {"dts": "dca"}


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
    end_is_sure: bool = False
    names_speakers: bool = True

    @property
    def channels(self) -> int:
        """Mono and stereo stay as they are. More make stereo, or mono as separate microphones."""
        return min(2, self.source_channels) if self.names_speakers else 1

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

    def heard_bytes(self, duration_sec: float) -> int:
        """What :meth:`heard_args` writes of that much sound."""
        return round(duration_sec * _HEARD_RATE) * 3

    def wav_args(self, engine: FFmpegEngine, source: Path, dest: Path) -> list[str]:
        """The FFmpeg run that writes the WAV. Its clock starts with the file's."""
        out = ["-c:a", self.wav_codec]
        return engine.sound_args(source, dest, self.index, self._in_step(), out)

    def heard_args(
        self, engine: FFmpegEngine, source: Path, dest: Path, up_to_sec: float
    ) -> list[str]:
        """The run that writes only what a search for offsets listens to, on the same clock."""
        out = ["-ar", str(_HEARD_RATE), "-c:a", "pcm_s24le"]
        if math.isfinite(up_to_sec):
            out += ["-t", f"{up_to_sec:.3f}"]
        mono = f"{self._in_step()},{channel_mean_pan_filter(self.channels)}"
        return engine.sound_args(source, dest, self.index, mono, out)

    def damage_in(self, log: bytes) -> bool:
        """Whether the *log* of a run tells of trouble with this sound or with reading the file."""
        decoder = _DECODER_NAMES.get(self.codec_name, self.codec_name)
        for line in log.decode("utf-8", "replace").splitlines():
            names = _LOG_NAME_RE.findall(line)
            if _READ_TROUBLE_RE.search(line) or any(decoder in name for name in names):
                return True
        return False

    def _in_step(self) -> str:
        in_step = f"aresample=async=1:first_pts=0:min_comp={_SAME_SEC:f}:min_hard_comp={_HOLE_SEC}"
        if self.source_channels <= 2:
            return in_step
        if self.names_speakers:
            return f"{in_step},aformat=channel_layouts=stereo"
        return f"{in_step},{channel_mean_pan_filter(self.source_channels)}"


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
        names_speakers=(stream.channels or 1) <= 2
        or stream.channel_layout not in (None, "unknown"),
        end_sec=stream.end_sec,
        end_is_sure=stream.end_is_sure,
    )


@dataclass(frozen=True)
class SoundOfFile:
    """The sound that a video gives, or None, and the clock and the length of the file."""

    sound: VideoSound | None
    start_sec: float
    duration_sec: float


def sound_of_file(path: Path) -> SoundOfFile:
    """Look into the video *path*. What it raises says in plain words what is wrong with it.

    ``ProbeIncomplete`` is for a file that couldn't be looked at now, as on a slow disk.
    """
    engine = FFmpegEngine()
    try:
        payload = engine.probe_video_json(path)
        header = payload.get("format", {})
        sound = video_sound(parse_audio_streams(payload))
        start = float(header.get("start_time") or 0.0)
        length = float(header.get("duration") or 0.0)
        if sound is not None and not length:
            # A browser, or a recorder that crashed, leaves it out. Then the sound tells it.
            length = _heard_length_sec(engine, path)
        return SoundOfFile(sound, start, length)
    except ProbeInvalidData as exc:
        raise CodedValueError(
            f"{path.name} can't be read. It may be damaged or still copying.", code="probe_failed"
        ) from exc
    except (ValueError, SubprocessError, OSError) as exc:
        raise ProbeIncomplete(f"{path.name} couldn't be checked. Try again.") from exc


def _heard_length_sec(engine: FFmpegEngine, path: Path) -> float:
    """How long the file is by the packets of its sound, which takes reading all of it."""
    found = engine.probe(path, untrusted=True)
    if found.scan_timed_out:
        raise ProbeIncomplete("reading the packets took too long")
    try:
        return found.audio_start_sec + found.require_duration_sec()
    except CodedValueError as exc:
        raise ProbeInvalidData(str(exc)) from exc


@dataclass(frozen=True)
class SoundWav:
    """The WAV that was made of a video's sound."""

    path: Path
    #: How its samples are written, for whoever cuts a part out of it.
    codec: str


__all__ = ["SoundOfFile", "SoundWav", "VideoSound", "sound_of_file", "video_sound"]

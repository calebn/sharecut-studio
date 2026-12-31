"""A track's own levels, measured once: every detection level is an offset from them (#1443).

A recording's gain moves every dBFS level in it, so no detector compares a level with a
fixed dBFS value. Each reads the track's :class:`LevelProfile` instead: its room (the
10th percentile of its 10 ms frames), its speech level (the 90th percentile of the live
frames) and its loud level (the 99th), plus digital silence, which reads the same at any
gain. Thresholds are offsets from those, so the same recording at any level gets the same
answers. ``scripts/check_level_literals.py`` keeps absolute levels out of the detectors.
See docs/audio-engineering.md § Detection levels.

A track's profile is measured once per audio file revision and sample rate
(:func:`file_level_profile`) and passed to every stage that reads the file at that rate.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import math
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.debleed_samples import Samples
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.mono_downmix import holds_microphones
from podcast_mcp.engines.snr_adaptive import (
    estimate_room_and_dynamic_range,
    voice_floor_depth_db,
)
from podcast_mcp.engines.ungated_audio import (
    ffmpeg_build_id,
    load_mono_full,
    mono_chunks,
    resampler_grid,
    resampler_locality,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    SPEECH_BAND,
    db_to_amplitude,
    frame_band_filtered_db,
    frame_rms_db,
    frame_rms_db_stream,
    percentile_linear,
)
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.tracks import track_audio_path
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.wav_pcm import decode_integer_pcm_mono

log = logging.getLogger(__name__)

LEVEL_FRAME_SEC = 0.01
PROFILE_SAMPLE_RATE = 16000
_MIN_LIVE_SEC = 0.5
_ROOM_PERCENTILE = 10.0
_SPEECH_PERCENTILE = 90.0
_LOUD_PERCENTILE = 99.0
# A whole track is framed a minute at a time, never as one hour-long float64 copy.
_PROFILE_CHUNK_SEC = 60.0

# The voice floor, relative to the track's own room and speech levels, so a voice ends
# at the same sound at any recording level. Why 27 dB: docs/filler-cut-quality.md
# § Policy, Voice floor.
VOICE_FLOOR_UNDER_SPEECH_DB = 27.0
# Never closer than this to the room: on a noisy track the speech term alone sits in
# the room tone and finds no quiet at all. 6 dB clears the frame-to-frame flicker of
# steady room tone and stays under the 9.5 dB over the room where a breath begins
# (``breath_detect._BREATH_ABOVE_FLOOR_DB``), so a kept word's own breath never
# reads as quiet.
VOICE_FLOOR_OVER_ROOM_DB = 6.0
# A speaker's loudest frames (the 99th percentile) sit about this far over their speech
# level (the 90th): 5.3 to 6.3 dB on the lab tape's three tracks. Further apart, the
# speech level is room tone, as on a track whose speaker talks under a tenth of the time.
LOUD_OVER_SPEECH_DB = 6.0


def room_floor_db(
    levels: np.ndarray, *, among: np.ndarray | None = None, percentile: float = _ROOM_PERCENTILE
) -> float:
    """A low percentile of ``levels`` (the 10th by default) over the frames ``among`` selects.

    Every frame by default. Digital silence counts as a level, so a track a noise gate
    holds at zero between its words has digital silence for a room, and an ungated
    track has its room tone. ``among`` lets a caller read the room where the track is
    not sounding (between its own words) instead of over everything it did.
    """
    return float(percentile_linear(levels if among is None else levels[among], percentile))


def speech_level_db(levels: np.ndarray, *, min_live_sec: float = _MIN_LIVE_SEC) -> float | None:
    """The speech level of ``levels``: the 90th percentile of the live frames.

    ``None`` when fewer than ``min_live_sec`` of them are live (any live frame counts for
    zero). Digital silence is the gate's, not the voice's, so it is left out.
    """
    live = levels[levels > DIGITAL_SILENCE_DB]
    if live.size == 0 or live.size < min_live_sec / LEVEL_FRAME_SEC:
        return None
    return float(percentile_linear(live, _SPEECH_PERCENTILE))


def frame_levels_db(samples: Samples, sample_rate: int) -> np.ndarray:
    """The 10 ms frame levels (dBFS) of ``samples``, digital silence held at ``DIGITAL_SILENCE_DB``.

    The levels every :class:`LevelProfile` is read from, so a caller asking where a frame
    sits against a track's floor measures it as the floor was measured.
    """
    frame = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    chunk = frame * round(_PROFILE_CHUNK_SEC / LEVEL_FRAME_SEC)
    if samples.size and (
        not isinstance(samples, np.ndarray)
        or (
            samples.ndim == 1
            and samples.flags.c_contiguous
            and samples.dtype in (np.dtype(np.float32), np.dtype(np.float64))
        )
    ):
        # Every chunk ends on a frame boundary, so no carry or dtype conversion is needed.
        return np.concatenate(
            [
                frame_rms_db(samples[i : i + chunk], frame, frame, floor_db=DIGITAL_SILENCE_DB)
                for i in range(0, samples.size, chunk)
            ]
        )
    return frame_rms_db_stream(
        (samples[i : i + chunk] for i in range(0, samples.size, chunk)),
        frame,
        frame,
        floor_db=DIGITAL_SILENCE_DB,
    )


def file_frame_levels_db(path: Path, sample_rate: int) -> np.ndarray:
    """:func:`frame_levels_db` of ``load_mono_full(path)``, without holding the samples."""
    frame = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    with contextlib.closing(mono_chunks(path, sample_rate=sample_rate)) as chunks:
        return frame_rms_db_stream(chunks, frame, frame, floor_db=DIGITAL_SILENCE_DB)


@dataclass(frozen=True)
class LevelProfile:
    """A track's room, speech and loud levels (dBFS), and the floors read from them.

    ``loud_db`` (the 99th percentile of the live frames) is where a speaker who talks
    under a tenth of the time still shows their voice, when ``speech_db`` (the 90th) is
    room tone. :data:`SILENT` describes a track with no live audio at all.
    """

    room_db: float
    speech_db: float
    loud_db: float
    dynamic_range_db: float | None = None

    @property
    def live(self) -> bool:
        """Whether the track holds any audio over digital silence."""
        return math.isfinite(self.speech_db)

    @property
    def room_rms(self) -> float:
        return db_to_amplitude(self.room_db)

    @property
    def speech_rms(self) -> float:
        return db_to_amplitude(self.speech_db)

    @property
    def has_contrast(self) -> bool:
        """Whether the loudest frames stand out of the room by more than its flicker."""
        return self.live and self.loud_db > self.room_db + VOICE_FLOOR_OVER_ROOM_DB

    @property
    def _floor_depth_db(self) -> float:
        return voice_floor_depth_db(self.dynamic_range_db)

    @property
    def voice_floor_db(self) -> float:
        """The level under which a frame of this track holds no voice.

        Defaults to ``max(S - 27, R + 6)`` when ``dynamic_range_db`` is absent, and scales
        smoothly with speaker dynamic range (LRA) when measured (#5587). Every rule that
        asks whether a frame is quiet or audible reads this one floor, never a fixed dBFS
        level. ``inf`` on a track with no live audio: every frame is digital silence, so
        every frame is quiet.
        """
        if not self.live:
            return math.inf
        return max(self.speech_db - self._floor_depth_db, self.room_db + VOICE_FLOOR_OVER_ROOM_DB)

    @property
    def audibility_floor_db(self) -> float:
        """The level a word's own recording must reach to count as audible.

        The :attr:`voice_floor_db`, except where it cannot tell voice from room: a track
        whose loudest frames sit within 6 dB of its room has no quiet to find, and its
        floor would sit over its own speech and call every word of it inaudible. Such a
        track judges nothing inaudible (``-inf``). Contrast is read from the loudest
        frames, not the speech level, so a speaker who talks under a tenth of the time
        keeps a floor. A track with no live audio at all holds no word (``inf``).
        """
        if not self.live:
            return math.inf
        return self.voice_floor_db if self.has_contrast else -math.inf

    @property
    def voice_reach_db(self) -> float:
        """The level the mean of a stretch of this track must reach to hold its voice.

        The :attr:`audibility_floor_db`, raised to no lower than the track's floor depth
        under its loudest frames: a speaker who talks under a tenth of the time has room
        tone for a speech level, and a floor under that would call the room a voice.
        """
        floor = self.audibility_floor_db
        if not math.isfinite(floor):
            return floor
        return max(floor, self.loud_db - self._floor_depth_db)

    @property
    def voice_db(self) -> float:
        """How loud this track's speaker talks: the speech level, or for a speaker who talks
        under a tenth of the time, whose speech level is room tone, ``LOUD_OVER_SPEECH_DB``
        under the loud level."""
        return max(self.speech_db, self.loud_db - LOUD_OVER_SPEECH_DB)

    @property
    def path_reference_db(self) -> float:
        """The level the bleed path reads as 0 dB: the voice level, or 0 dBFS (as recorded)
        for a track whose loudest frames show no voice over its room (or no live audio at
        all), such as a lane that talks for a second in four minutes."""
        return self.voice_db if self.has_contrast else 0.0

    @property
    def voice_gain(self) -> float:
        """The linear gain that puts :attr:`path_reference_db` at 0 dB.

        The bleed path reads every track through it, so its thresholds are offsets under
        the track's own voice; comparisons between two tracks add back the difference of
        their references, so they compare the tracks as recorded.
        """
        return db_to_amplitude(-self.path_reference_db)

    @property
    def live_reference_db(self) -> float:
        """Gain-invariant reference level (dBFS) for any live track, or 0.0 for silence.

        Matches :attr:`path_reference_db` on contrast tracks; on live low-contrast tracks
        (noisy rooms or dense bleed) keeps :attr:`voice_db` instead of collapsing to 0 dBFS
        so cross-track comparison stays invariant to per-track recording gain (#5629).
        """
        return self.voice_db if self.live else 0.0

    @property
    def live_gain(self) -> float:
        """The linear gain that puts :attr:`live_reference_db` at 0 dB."""
        return db_to_amplitude(-self.live_reference_db)


SILENT = LevelProfile(room_db=-math.inf, speech_db=-math.inf, loud_db=-math.inf)


def profile_from_levels(levels: np.ndarray, *, whole_track: bool = False) -> LevelProfile | None:
    """The :class:`LevelProfile` of 10 ms ``levels``, or ``None`` when too few are live.

    A ``whole_track`` profile reads the room over every frame, digital silence
    included: on a track a noise gate holds at digital zero between words (Zoom), the
    quietest live frames are the words' own soft edges, not a room. Any live audio is
    enough for it: its percentiles cover the whole recording, not a few seconds.
    """
    live = levels[levels > DIGITAL_SILENCE_DB]
    min_live_sec = 0.0 if whole_track else _MIN_LIVE_SEC
    if live.size == 0 or live.size < min_live_sec / LEVEL_FRAME_SEC:
        return None
    # Boolean selection owns its storage. Partition that copy, never the caller's levels.
    speech_db = float(percentile_linear(live, _SPEECH_PERCENTILE, overwrite_input=True))
    loud_db = float(percentile_linear(live, _LOUD_PERCENTILE, overwrite_input=True))
    room_db, dynamic_range_db = estimate_room_and_dynamic_range(
        levels, whole_track=whole_track, frame_sec=LEVEL_FRAME_SEC
    )
    return LevelProfile(
        room_db=room_db,
        speech_db=speech_db,
        loud_db=loud_db,
        dynamic_range_db=dynamic_range_db,
    )


def level_profile(
    samples: Samples, sample_rate: int, *, whole_track: bool = False
) -> LevelProfile | None:
    """:func:`profile_from_levels` over the 10 ms frames of ``samples``."""
    return profile_from_levels(frame_levels_db(samples, sample_rate), whole_track=whole_track)


def speech_level_profile(samples: np.ndarray, sample_rate: int) -> LevelProfile:
    """Whole-track :class:`LevelProfile` from speech-band 10 ms frames (#1377).

    Reconcile audibility reads word levels and floors in the speech band so low-band HVAC
    and rumble do not raise the room and call band-limited speech inaudible.
    """
    frame = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    levels = frame_band_filtered_db(
        samples, sample_rate, frame, SPEECH_BAND, floor_db=DIGITAL_SILENCE_DB
    )
    return profile_from_levels(levels, whole_track=True) or SILENT


def track_profile(samples: Samples, sample_rate: int) -> LevelProfile:
    """The whole-track profile of ``samples``; :data:`SILENT` when none of it is live."""
    return level_profile(samples, sample_rate, whole_track=True) or SILENT


_RESAMPLE_CHUNK_SEC = 30.0
# Not ``resampler_locality``'s source rates: the chunks here mix stereo as a float mean, unlike the
# whole decode, and the profile is kept on disk.
_CHUNKED_RESAMPLE_RATES = (44100, 48000)
_MAX_RESAMPLED_NONZERO_CHUNKS = 6


def _is_all_zero_pcm(raw: bytes) -> bool:
    """True when every byte of signed integer PCM ``raw`` is zero (exact digital silence)."""
    n = len(raw)
    q = n - (n & 7)
    if q and np.frombuffer(raw, dtype=np.uint64, count=q // 8).any():
        return False
    return not (q < n and np.frombuffer(raw, dtype=np.uint8, offset=q).any())


def _wav_native_frame_levels_db(
    wf: wave.Wave_read, *, sample_rate: int, channels: int, width: int, nframes: int
) -> np.ndarray | None:
    frame = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    chunk = frame * max(1, round(_PROFILE_CHUNK_SEC / LEVEL_FRAME_SEC))
    frame_bytes = channels * width
    parts: list[np.ndarray] = []
    read_frames = 0
    while read_frames < nframes:
        to_read = min(chunk, nframes - read_frames)
        raw = wf.readframes(to_read)
        got_frames = len(raw) // frame_bytes
        if got_frames == 0:
            break
        read_frames += got_frames
        if _is_all_zero_pcm(raw):
            n_full = got_frames // frame
            if n_full:
                parts.append(np.full(n_full, DIGITAL_SILENCE_DB, dtype=np.float64))
            continue
        samples = decode_integer_pcm_mono(raw, width=width, channels=channels).astype(np.float32)
        if samples.size >= frame:
            parts.append(frame_rms_db(samples, frame, frame, floor_db=DIGITAL_SILENCE_DB))
    if read_frames != nframes:
        return None
    if not parts:
        return np.empty(0, dtype=np.float64)
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _resample_pcm_chunk(
    raw: bytes,
    *,
    width: int,
    channels: int,
    in_rate: int,
    out_rate: int,
    drop: int,
    chunk_out: int,
    out_frame: int,
    is_last: bool,
) -> np.ndarray | None:
    samples = decode_integer_pcm_mono(raw, width=width, channels=channels).astype(np.float32)
    resampled = FFmpegEngine.resample_streams(iter([samples]), in_rate, [out_rate])[out_rate]
    core = resampled[drop:] if is_last else resampled[drop : drop + chunk_out]
    if core.size < out_frame:
        return None
    return frame_rms_db(core, out_frame, out_frame, floor_db=DIGITAL_SILENCE_DB)


def _wav_resampled_frame_levels_db(
    wf: wave.Wave_read, *, in_rate: int, out_rate: int, channels: int, width: int, nframes: int
) -> np.ndarray | None:
    if in_rate not in _CHUNKED_RESAMPLE_RATES:
        return None
    loc = resampler_locality(in_rate, out_rate)
    if loc is None:
        return None
    warm_up, guard = loc
    inputs, outputs = resampler_grid(in_rate, out_rate)
    out_frame = max(1, round(out_rate * LEVEL_FRAME_SEC))
    unit_out = math.lcm(outputs, out_frame)
    unit_in = (unit_out // outputs) * inputs
    chunk_sec = min(_RESAMPLE_CHUNK_SEC, _PROFILE_CHUNK_SEC)
    chunk_units = max(1, round((chunk_sec * out_rate) / unit_out))
    chunk_in = chunk_units * unit_in
    chunk_out = chunk_units * unit_out
    frame_bytes = channels * width
    long_continuous = nframes > _MAX_RESAMPLED_NONZERO_CHUNKS * chunk_in
    parts: list[np.ndarray] = []
    nonzero_chunks = 0
    saw_zero = False
    pending: tuple[bytes, int] | None = None
    pos = 0
    while pos < nframes:
        end = min(nframes, pos + chunk_in)
        is_last = end == nframes
        read_lo = max(0, pos - warm_up)
        read_hi = nframes if is_last else min(nframes, end + guard)
        wf.setpos(read_lo)
        raw = wf.readframes(read_hi - read_lo)
        if len(raw) // frame_bytes != read_hi - read_lo:
            return None
        if _is_all_zero_pcm(raw):
            saw_zero = True
            if pending is not None:
                p_raw, p_drop = pending
                pending = None
                nonzero_chunks += 1
                if (
                    levels := _resample_pcm_chunk(
                        p_raw,
                        width=width,
                        channels=channels,
                        in_rate=in_rate,
                        out_rate=out_rate,
                        drop=p_drop,
                        chunk_out=chunk_out,
                        out_frame=out_frame,
                        is_last=False,
                    )
                ) is not None:
                    parts.append(levels)
            if not is_last:
                parts.append(np.full(chunk_out // out_frame, DIGITAL_SILENCE_DB, dtype=np.float64))
                pos = end
                continue
            if (end - pos) % inputs == 0 and (end - pos) >= 4 * (warm_up + guard):
                n_frames = ((end - pos) // inputs * outputs) // out_frame
                if n_frames:
                    parts.append(np.full(n_frames, DIGITAL_SILENCE_DB, dtype=np.float64))
                pos = end
                continue
        drop = ((pos - read_lo) // inputs) * outputs
        if long_continuous and pending is None and not saw_zero and not is_last:
            # Hold chunk 0 once: two consecutive leading non-zero chunks on a file exceeding
            # _MAX_RESAMPLED_NONZERO_CHUNKS mean continuous audio, where one persistent ffmpeg
            # decode beats chunk spawns.
            pending = (raw, drop)
            pos = end
            continue
        if pending is not None:
            if not saw_zero and not is_last:
                return None
            p_raw, p_drop = pending
            pending = None
            nonzero_chunks += 1
            if (
                levels := _resample_pcm_chunk(
                    p_raw,
                    width=width,
                    channels=channels,
                    in_rate=in_rate,
                    out_rate=out_rate,
                    drop=p_drop,
                    chunk_out=chunk_out,
                    out_frame=out_frame,
                    is_last=False,
                )
            ) is not None:
                parts.append(levels)
        nonzero_chunks += 1
        if nonzero_chunks >= _MAX_RESAMPLED_NONZERO_CHUNKS and not is_last:
            return None
        if (
            levels := _resample_pcm_chunk(
                raw,
                width=width,
                channels=channels,
                in_rate=in_rate,
                out_rate=out_rate,
                drop=drop,
                chunk_out=chunk_out,
                out_frame=out_frame,
                is_last=is_last,
            )
        ) is not None:
            parts.append(levels)
        pos = end
    if not parts:
        return np.empty(0, dtype=np.float64)
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _wav_frame_levels_db(path: Path, sample_rate: int) -> np.ndarray | None:
    """10 ms frame levels of an uncompressed PCM WAV, streamed in chunks.

    Reads native-rate WAVs directly in numpy and locally-resampleable WAVs (44.1/48 kHz to
    8/16 kHz) with exact ``resampler_locality`` margins, skipping all-zero digital-silence
    chunks without invoking ffmpeg. Returns ``None`` for non-WAVs, compressed/float encodings,
    layouts above stereo, continuous un-gated resampled files, or truncated payloads so the
    caller falls back seamlessly to :func:`file_frame_levels_db`.
    """
    if path.suffix.lower() != ".wav" or sample_rate <= 0:
        return None
    try:
        with open_wav(path) as wf:
            in_rate = int(wf.getframerate() or 0)
            channels = int(wf.getnchannels() or 0)
            width = int(wf.getsampwidth() or 0)
            nframes = int(wf.getnframes() or 0)
            comptype = str(wf.getcomptype() or "NONE")
            if (
                in_rate <= 0
                or channels not in (1, 2)
                or width not in (2, 3, 4)
                or nframes <= 0
                or comptype != "NONE"
            ):
                return None
            if in_rate == sample_rate:
                return _wav_native_frame_levels_db(
                    wf, sample_rate=sample_rate, channels=channels, width=width, nframes=nframes
                )
            return _wav_resampled_frame_levels_db(
                wf,
                in_rate=in_rate,
                out_rate=sample_rate,
                channels=channels,
                width=width,
                nframes=nframes,
            )
    except (OSError, EOFError, wave.Error, SubprocessError):
        return None


# Bounded: a long-lived server measures every revision of every file it ever opens.
_FILE_PROFILES: BoundedCache[tuple[str, FileRevision, int], LevelProfile] = BoundedCache(256)


def _profile_key(path: Path, sample_rate: int) -> tuple[str, FileRevision, int]:
    resolved = scoped(("resolve", str(path)), path.resolve)
    return str(resolved), file_revision(resolved), int(sample_rate)


def held_file_profile(path: Path, sample_rate: int) -> LevelProfile | None:
    """:func:`file_level_profile` of this file revision if it is already held; measures nothing."""
    return _FILE_PROFILES.get(_profile_key(path, sample_rate))


def recorded_file_profile(
    path: Path,
    sample_rate: int,
    *,
    record_dir: Path | None = None,
    hold: bool = False,
) -> LevelProfile | None:
    """Held or recorded profile of ``path`` at ``sample_rate``; decodes and writes nothing.

    When ``hold=True`` and an intact on-disk record is found in ``record_dir``, stores it in
    the in-process file profile cache so later whole-recording builds skip re-framing.
    """
    try:
        key = _profile_key(path, sample_rate)
    except OSError:
        return None
    known = _FILE_PROFILES.get(key)
    if known is not None:
        return known
    if record_dir is None:
        return None
    profile = _read_record(_record_path(Path(key[0]), key, record_dir))
    if profile is not None and hold:
        _FILE_PROFILES.put(key, profile)
    return profile


def file_level_profile(
    path: Path,
    samples: np.ndarray | None = None,
    *,
    sample_rate: int = PROFILE_SAMPLE_RATE,
    levels: np.ndarray | None = None,
    decode: Callable[[], np.ndarray] | None = None,
    record_dir: Path | None = None,
    write_record: bool = False,
) -> LevelProfile:
    """The whole-track profile of the audio file at ``path``, measured once per file revision and rate.

    With ``record_dir``, a measurement recorded there by an earlier process is read back, and
    ``write_record`` records this one: planning and preview paths read but leave the
    project's files as they found them.

    Read from its mono audio at ``sample_rate``: a floor is measured at the rate of the
    frames it is compared with, since band-limiting a track lowers its room tone (white
    room tone reads about 3.5 dB lower at 8 kHz than at 16 kHz) more than its voice.
    ``samples`` are that audio, or ``levels`` its :func:`frame_levels_db`, when the caller
    has already decoded it. ``decode`` supplies the samples when none are given, so a caller
    that keeps its decode (``TrackRmsCache.from_recording``) does not have it done twice.
    """
    key = _profile_key(path, sample_rate)
    resolved = Path(key[0])
    known = _FILE_PROFILES.get(key)
    if known is not None:
        if write_record and record_dir:
            _write_record(_record_path(resolved, key, record_dir), known)
        return known
    record = _record_path(resolved, key, record_dir) if record_dir else None
    profile = _read_record(record) if record else None
    if profile is None and decode is not None and samples is None and levels is None:
        samples = decode()
        profile = _FILE_PROFILES.get(key)
    if profile is None:
        if levels is None:
            if samples is None:
                levels = _wav_frame_levels_db(resolved, sample_rate)
                if levels is None:
                    levels = file_frame_levels_db(resolved, sample_rate)
            else:
                levels = frame_levels_db(samples, sample_rate)
        profile = profile_from_levels(levels, whole_track=True) or SILENT
    if record and write_record:
        _write_record(record, profile)
    _FILE_PROFILES.put(key, profile)
    return profile


def _record_path(resolved: Path, key: tuple[str, FileRevision, int], record_dir: Path) -> Path:
    name_parts = [_RECORD_REV, *map(str, key)]
    if has_several_audio_streams(resolved):
        name_parts.append("a0")
    if holds_microphones(resolved):
        name_parts.append("mean")
    return record_dir / f"{short_digest(json.dumps(name_parts))}.json"


# Bump when ``profile_from_levels`` or its whole-track framing changes what it returns.
_RECORD_REV = 3
# A record is a few bytes, but every edit to a recording leaves one behind. Eviction goes by
# write time, so the cap sits well over tracks x sample rates: a long-lived record stays.
_RECORDS_KEPT = 256


def _record_values_finite(profile: LevelProfile) -> bool:
    return profile.live and all(v is None or math.isfinite(v) for v in vars(profile).values())


def _profile_from_values(values: object) -> LevelProfile:
    """The profile a record holds; raises on anything that is not one."""
    if not isinstance(values, dict):
        raise TypeError("a level profile record is an object")
    dr = values.get("dynamic_range_db")
    return LevelProfile(
        room_db=float(values["room_db"]),
        speech_db=float(values["speech_db"]),
        loud_db=float(values["loud_db"]),
        dynamic_range_db=None if dr is None else float(dr),
    )


def _read_record(path: Path) -> LevelProfile | None:
    """A recorded measurement survives a restart: it costs a pass over the whole file."""
    try:
        profile = _profile_from_values(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None
    return profile if _record_values_finite(profile) else None


def _write_record(path: Path, profile: LevelProfile) -> None:
    if not _record_values_finite(profile):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(vars(profile)))
    except OSError:
        log.debug("level profile record not written to %s", path, exc_info=True)
        return
    try:
        stale = sorted(path.parent.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for old in stale[:-_RECORDS_KEPT]:
            old.unlink(missing_ok=True)
    except OSError:
        log.debug("level profile records not pruned in %s", path.parent, exc_info=True)


# Bump when the decode, the framing or ``profile_from_levels`` changes a stem's recorded result.
STEM_RECORD_REV = 1


def stem_profile_key(stem: Path, sample_rate: int) -> str | None:
    """What a stem's recorded profile is bound to, or ``None`` when that cannot be read.

    The FFmpeg binary's path is left out (an AppImage mounts at a new one each launch), and so
    is the device number, which can change at a reboot.
    """
    try:
        resolved = stem.resolve(strict=True)
        parts = (
            STEM_RECORD_REV,
            str(resolved),
            file_stamp(resolved)[1:],
            sample_rate,
            ffmpeg_build_id()[1:],
        )
    except (OSError, ValueError, RuntimeError, SubprocessError):
        return None
    return short_digest(repr(parts), 64)


def _stem_record_path(record_dir: Path, stem: Path) -> Path:
    return record_dir / "stems" / f"{stem.stem}.json"


def _stem_record_sum(key: str, values: object) -> str:
    return short_digest(json.dumps([key, values], sort_keys=True), 32)


def read_stem_profile(record_dir: Path, stem: Path, key: str | None) -> LevelProfile | None:
    """The recorded profile of ``stem``, only under ``key`` and with an intact checksum.

    The value is returned to the caller and never held for :func:`held_file_profile`.
    """
    if key is None:
        return None
    try:
        found = json.loads(_stem_record_path(record_dir, stem).read_text(encoding="utf-8"))
        values = found["profile"]
        if found["key"] != key or found["sum"] != _stem_record_sum(key, values):
            return None
        return _profile_from_values(values)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None


def record_stem_profile(
    record_dir: Path, stem: Path, key: str | None, samples: Samples, sample_rate: int
) -> None:
    """Record the profile of ``samples``, the whole decode of ``stem`` begun under ``key``.

    Measured from the samples, never from a held profile: a chunked measurement of a stereo
    file can differ from the whole decode's. A silent stem is recorded too. Nothing is written
    when the stem changed during the decode.
    """
    if key is None or read_stem_profile(record_dir, stem, key) is not None:
        return
    values = dataclasses.asdict(track_profile(samples, sample_rate))
    if stem_profile_key(stem, sample_rate) != key:
        return
    path = _stem_record_path(record_dir, stem)
    record = {"key": key, "profile": values, "sum": _stem_record_sum(key, values)}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(record))
    except OSError:
        log.debug("stem level profile not written to %s", path, exc_info=True)


def recording_profile(project: EpisodeProject, track_id: str) -> LevelProfile:
    """The profile of the track's own recording (its primary media), measured once."""
    return file_level_profile(track_audio_path(project, track_id))


def file_speech_level_profile(
    path: Path,
    samples: np.ndarray | None = None,
    *,
    sample_rate: int = PROFILE_SAMPLE_RATE,
) -> LevelProfile:
    """Speech-band whole-track profile of the audio file at ``path``."""
    if samples is None:
        samples = load_mono_full(path, sample_rate=sample_rate)
    return speech_level_profile(samples, sample_rate)

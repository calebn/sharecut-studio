"""Recordings with a microphone on each channel, and mono beside stereo on one track (#1449)."""

from __future__ import annotations

import struct
import subprocess
from pathlib import Path

import numpy as np
import pytest

from ffmpeg_in_process_support import desktop_ffmpeg
from podcast_mcp.engines import level_profile
from podcast_mcp.engines.asr_input import asr_input
from podcast_mcp.engines.audio import At, Audio, MixAudio, SequenceAudio, SilenceAudio, SourceAudio
from podcast_mcp.engines.audio_eval import single_layout
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.mono_downmix import holds_microphones, track_channels
from podcast_mcp.engines.timeline_render import SourceChainProcessing, render_source_with_chain
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.engines.video_sound import VideoSound, sound_of_file
from podcast_mcp.models import EpisodeProject, ProjectMeta, Track
from podcast_mcp.services.media.proxy_original import _decode
from podcast_mcp.util.wav import PCM_SUBFORMAT_GUID, wav_speakers

RATE = 48_000
VOICE = 0.2 * np.sin(2 * np.pi * 440 * np.arange(RATE) / RATE)
SURROUND = 0x3F  # 5.1: left, right, center, subwoofer, two at the back


def _wav(path: Path, sides: list[np.ndarray], speakers: int | None = None) -> Path:
    count = len(sides)
    pcm = (np.stack(sides, 1) * 32767).astype("<i2").tobytes()
    fmt = struct.pack("<HHIIHH", 1, count, RATE, RATE * 2 * count, 2 * count, 16)
    if speakers is not None:
        fmt = struct.pack("<H", 0xFFFE) + fmt[2:] + struct.pack("<HHI", 22, 16, speakers)
        fmt += PCM_SUBFORMAT_GUID
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(pcm))
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body) + len(pcm)) + body + pcm)
    return path


def _only(channel: int, count: int) -> list[np.ndarray]:
    return [VOICE if at == channel else np.zeros(RATE) for at in range(count)]


def _render(audio: Audio, out: Path) -> np.ndarray:
    """The track's sound: its frames by its channels."""
    FFmpegEngine().render_timeline(out, audio, "anull")
    return _sound(out)


def _levels(sound: np.ndarray, start: float = 0.1, end: float = 0.9) -> list[float]:
    """The peak of each side in a part."""
    part = np.abs(sound[round(start * RATE) : round(end * RATE)])
    return [round(float(side), 2) for side in part.max(axis=0)]


def _sound(path: Path) -> np.ndarray:
    channels = FFmpegEngine().probe(path).channels
    return FFmpegEngine().decode_full_f32(path, sample_rate=RATE, layout=[]).reshape(-1, channels)


def _flac(wav: Path) -> Path:
    made = wav.with_suffix(".flac")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), str(made)], check=True)
    return made


def _proxy_sound(folder: Path, source: Path, fill: Path | None, out: Path) -> None:
    project = EpisodeProject(meta=ProjectMeta(name="E", workspace_dir=str(folder)))
    render_source_with_chain(
        project,
        Track(id="host", label="Host", role="dialogue"),
        out,
        selected_source_path=source,
        processing=SourceChainProcessing("", fill),
        defaults={},
    )


def _whole(path: Path) -> SourceAudio:
    return SourceAudio(path, 0.0, 1.0)


@desktop_ffmpeg("renders files with several channels")
@pytest.mark.parametrize(("channel", "count"), [(2, 3), (0, 4), (3, 4), (3, 6), (7, 8)])
@pytest.mark.parametrize("speakers", [None, 0])
def test_every_microphone_of_a_field_recorder_is_heard(tmp_path, channel, count, speakers):
    file = _wav(tmp_path / "field.wav", _only(channel, count), speakers)
    assert holds_microphones(file)
    [heard] = _levels(_render(_whole(file), tmp_path / "out.wav"))
    assert heard == pytest.approx(0.2 / count, abs=0.006)
    assert float(np.abs(load_mono_full(file, sample_rate=RATE)).max()) == pytest.approx(
        0.2 / count, abs=0.005
    )
    _decode(FFmpegEngine(), file, tmp_path / "original.wav")
    assert FFmpegEngine().probe(tmp_path / "original.wav").channels == 1


@desktop_ffmpeg("renders files with several channels")
def test_surround_sound_keeps_its_channels_and_its_level(tmp_path):
    center = _wav(tmp_path / "center.wav", _only(2, 6), SURROUND)
    fill = _flac(_wav(tmp_path / "silent.wav", [np.zeros(RATE)] * 6, SURROUND))
    assert not holds_microphones(center)
    for clip, level in (
        (_whole(center), 0.2),
        (SourceAudio(center, 0.0, 1.0, gain_db=-6.0206), 0.1),
        (SourceAudio(center, 0.0, 1.0, fill_path=fill), 0.2),
    ):
        assert _levels(_render(clip, tmp_path / "a.wav")) == [0.0, 0.0, level, 0.0, 0.0, 0.0]


def test_a_wav_whose_speakers_do_not_fit_its_channels_names_none(tmp_path):
    for speakers in (0x1, 0x3, 0x80000000, 0xFFFFFFFF):
        assert holds_microphones(_wav(tmp_path / "a.wav", [VOICE] * 6, speakers))


@desktop_ffmpeg("renders room tone of a recording without its bleed")
def test_room_tone_of_a_stereo_recording_keeps_its_level_under_its_mono_copy(tmp_path):
    clean = _wav(tmp_path / "clean.wav", [np.zeros(RATE)])
    fill = _flac(_wav(tmp_path / "tone.wav", [VOICE] * 2))
    clip = SourceAudio(clean, 0.0, 1.0, fill_path=fill)
    assert _levels(_render(clip, tmp_path / "a.wav")) == [0.2]
    _proxy_sound(tmp_path, clean, fill, tmp_path / "b.wav")
    assert _levels(_sound(tmp_path / "b.wav")) == [0.2]


@desktop_ffmpeg("renders mono beside stereo")
def test_mono_and_stereo_on_one_track_keep_their_own_levels(tmp_path):
    mono = _whole(_wav(tmp_path / "mono.wav", [VOICE]))
    stereo = _whole(_wav(tmp_path / "stereo.wav", [VOICE, VOICE / 2]))
    gap = SilenceAudio(1.0)
    for number, (audio, expected) in enumerate(
        [
            (SequenceAudio(stereo, (mono,)), [[0.2, 0.1], [0.2, 0.2]]),
            (SequenceAudio(mono, (stereo,)), [[0.2, 0.2], [0.2, 0.1]]),
            (SequenceAudio(mono, (gap, stereo)), [[0.2, 0.2], [0.0, 0.0], [0.2, 0.1]]),
            (MixAudio(At(0.0, mono), (At(1.0, stereo),)), [[0.2, 0.2], [0.2, 0.1]]),
            (MixAudio(At(0.0, stereo), (At(1.0, mono),)), [[0.2, 0.1], [0.2, 0.2]]),
        ]
    ):
        sound = _render(audio, tmp_path / f"{number}.wav")
        assert [_levels(sound, at + 0.1, at + 0.9) for at in range(len(expected))] == expected
    assert _levels(_render(SequenceAudio(mono, (gap,)), tmp_path / "m.wav")) == [0.2]


@desktop_ffmpeg("renders room tone under recordings")
def test_room_tone_keeps_its_level_under_microphones_and_beside_stereo(tmp_path):
    quiet = [np.zeros(RATE)]
    for count in (4, 6):
        # A FLAC always names speakers, though the recording it was made from does not.
        silent = _wav(tmp_path / f"silent{count}.wav", quiet * count)
        fill = _flac(_wav(tmp_path / f"tone{count}.wav", [VOICE] * count))
        clip = SourceAudio(silent, 0.0, 1.0, fill_path=fill)
        assert _levels(_render(clip, tmp_path / "f.wav")) == [0.2]
        # Read on its own, the room tone would come out as surround sound, and louder.
        assert single_layout(_whole(silent))
        assert not single_layout(clip)
        shaped = tmp_path / "graph.wav"
        _proxy_sound(tmp_path, silent, fill, shaped)
        assert _levels(_sound(shaped)) == [0.2]
    mono = SourceAudio(
        _wav(tmp_path / "mono.wav", quiet),
        *(0.0, 1.0),
        fill_path=_flac(_wav(tmp_path / "tone.wav", [VOICE])),
    )
    stereo = _whole(_wav(tmp_path / "stereo.wav", [VOICE, VOICE / 2]))
    sound = _render(SequenceAudio(mono, (stereo,)), tmp_path / "m.wav")
    assert _levels(sound) == [0.2, 0.2]


@desktop_ffmpeg("renders the sound a browser gets")
def test_the_browser_hears_every_microphone(tmp_path):
    file = _wav(tmp_path / "field.wav", _only(3, 6))
    _proxy_sound(tmp_path, file, None, tmp_path / "proxy.wav")
    [heard] = _levels(_sound(tmp_path / "proxy.wav"))
    assert heard == pytest.approx(0.2 / 6, abs=0.006)


@desktop_ffmpeg("reads the sound of a video")
def test_a_camera_with_separate_microphones_gives_all_of_them(tmp_path):
    film = tmp_path / "camera.mkv"
    source = _wav(tmp_path / "field.wav", _only(3, 6))
    subprocess.run(
        [*("ffmpeg", "-v", "error", "-i", str(source), "-c", "copy", str(film))], check=True
    )
    sound = sound_of_file(film).sound
    assert sound is not None and sound.channels == 1
    assert "pan=mono" in sound._in_step()
    assert VideoSound(0, 1, "aac", RATE, 6).channels == 2


def test_levels_of_microphones_are_measured_again_after_an_older_version(tmp_path):
    ours, theirs = (
        _wav(tmp_path / "a.wav", [VOICE] * 4),
        _wav(tmp_path / "b.wav", [VOICE] * 4, 0x33),
    )
    key = ("same", ("same",), 8000)
    names = [level_profile._record_path(file, key, tmp_path) for file in (ours, theirs)]
    assert names[0] != names[1]


def test_a_wav_says_whom_its_channels_are_for(tmp_path):
    file = tmp_path / "a.wav"
    for sides, speakers, found in (
        (2, None, (2, False)),
        (6, SURROUND, (6, True)),
        (6, 0, (6, False)),
    ):
        _wav(file, [VOICE] * sides, speakers)
        assert wav_speakers(file) == found
        probe = probe_media(file)
        assert probe is not None and probe.channels == sides
        if sides > 2:
            assert probe.names_speakers is found[1]
    assert track_channels(_wav(file, [VOICE] * 2)) == (2, "")
    for broken in (
        b"",
        b"RIFF\0\0\0\0WAVE",
        b"RIFF\0\0\0\0WAVEfmt \x10\0\0\0\1",
        b"not a wave file",
    ):
        file.write_bytes(broken)
        assert wav_speakers(file) is None


def test_the_speech_model_gets_the_sound_where_its_own_reader_would_lose_some(tmp_path):
    plain = _wav(tmp_path / "plain.wav", [VOICE] * 2)
    assert asr_input(plain) == str(plain)
    heard = asr_input(_wav(tmp_path / "field.wav", _only(3, 6)))
    assert isinstance(heard, np.ndarray)
    assert float(np.abs(heard).max()) > 0.02

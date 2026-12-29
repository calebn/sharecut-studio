"""A stereo file whose two sides cancel each other out comes in as one side."""

from __future__ import annotations

import struct
import wave
from pathlib import Path

import numpy as np
import pytest

from ffmpeg_in_process_support import desktop_ffmpeg
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.opposite_sides import side_to_keep
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.episode import EpisodeService
from podcast_mcp.services.media.import_staging import load_staged_item, stage_complete_upload
from podcast_mcp.services.media.media_store_results import UploadChunkStaged

RATE = 16000
SEC = 20


def _voice(seed: int, talking: float = 0.5) -> np.ndarray:
    """Noise with the range of a voice, in words of a quarter second and pauses."""
    random = np.random.default_rng(seed)
    count = RATE * SEC
    hz = np.fft.rfftfreq(count, 1 / RATE)
    tone = np.fft.rfft(random.normal(size=count)) / (1 + (hz / 500) ** 2) * (hz > 90)
    sound = np.fft.irfft(tone, count)
    words = np.repeat(random.random(SEC * 4) < talking, RATE // 4)
    return 0.1 * sound / sound.std() * words


def _noise(level: float, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).normal(0, level, RATE * SEC)


def _later(sound: np.ndarray, samples: int) -> np.ndarray:
    return np.concatenate([np.zeros(samples), sound[:-samples]])


def _wav(path: Path, *sides: np.ndarray) -> Path:
    samples = (np.clip(np.stack(sides, axis=1), -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(len(sides))
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples.tobytes())
    return path


def _samples(path: Path) -> np.ndarray:
    return np.concatenate(list(FFmpegEngine().stream_pcm_f32(path)[2]))


def _stage(folder: Path, source: Path) -> UploadChunkStaged:
    data = source.read_bytes()
    return stage_complete_upload(folder, batch_id="deadbeef0001", filename=source.name, data=data)


AVA, BEN = _voice(1), _voice(2)
HUM = 0.02 * np.sin(2 * np.pi * 60 * np.arange(RATE * SEC) / RATE)
TURNS = np.arange(RATE * SEC) // (5 * RATE) % 2 == 0
REST = ~TURNS
OPPOSITE = {
    "plain": (AVA, -AVA),
    "quieter": (AVA / 2, -AVA),
    "hum and an offset on both": (AVA + HUM + 0.02, -AVA + HUM + 0.02),
    "noise of its own": (AVA + _noise(0.02, 3), -AVA + _noise(0.02, 4)),
    "a sample late": (AVA, -_later(AVA, 1)),
    "a little apart in level": (AVA, -0.8 * AVA),
    "mostly pauses": (_voice(5, 0.1) + _noise(1e-3, 6), -_voice(5, 0.1) + _noise(1e-3, 7)),
}
ORDINARY = {
    "one voice in the middle": (AVA, AVA),
    "one microphone": (AVA, _noise(1e-3, 8)),
    "a microphone each": (AVA + 0.2 * BEN, BEN + 0.2 * AVA),
    "two in a room": (AVA + _later(BEN, 6), BEN + _later(AVA, 6)),
    "wide": (0.4 * AVA + BEN, 0.4 * AVA - BEN),
    "turns on a widened recording": (
        TURNS * AVA - 0.4 * REST * BEN,
        REST * BEN - 0.4 * TURNS * AVA,
    ),
    "faintly upside down on the other side": (AVA, -0.2 * AVA),
    "opposite for a part": (AVA, np.where(np.arange(RATE * SEC) < RATE * 7, -AVA, AVA)),
    "silent": (0 * AVA, 0 * AVA),
}


@desktop_ffmpeg("reads the two sides")
@pytest.mark.parametrize("sides", OPPOSITE.values(), ids=OPPOSITE)
def test_the_louder_side_is_kept_when_the_two_cancel(tmp_path, sides):
    found = side_to_keep(_wav(tmp_path / "a.wav", *sides))
    assert found is not None
    if sides is OPPOSITE["quieter"]:
        assert found.channel == 1


@desktop_ffmpeg("reads the two sides")
@pytest.mark.parametrize("sides", ORDINARY.values(), ids=ORDINARY)
def test_an_ordinary_recording_stays_as_it_is(tmp_path, sides):
    assert side_to_keep(_wav(tmp_path / "a.wav", *sides)) is None
    assert side_to_keep(_wav(tmp_path / "mono.wav", sides[0])) is None


@desktop_ffmpeg("reads and writes the sound")
def test_an_upload_comes_in_as_one_side_with_every_sample_of_it(tmp_path):
    source = _wav(tmp_path / "Ava mic.wav", AVA / 2, -AVA)
    staged = _stage(tmp_path, source)
    assert staged["one_side"]
    assert (staged["filename"], staged["channels"]) == ("Ava_mic.flac", 1)
    item = load_staged_item(tmp_path, "deadbeef0001", staged["stage_id"])
    assert item.duration_sec == pytest.approx(SEC)
    assert [path.name for path in item.audio_path.parent.glob("*.wav")] == []
    np.testing.assert_array_equal(_samples(item.audio_path)[:, 0], _samples(source)[:, 1])

    plain = _stage(tmp_path, _wav(tmp_path / "Ben mic.wav", BEN, BEN))
    assert not plain["one_side"]
    assert (plain["filename"], plain["channels"]) == ("Ben_mic.wav", 2)


@desktop_ffmpeg("reads and writes the sound")
def test_what_follows_a_damaged_part_stays_in_its_place(tmp_path):
    whole = tmp_path / "whole.flac"
    FFmpegEngine().export_audio(_wav(tmp_path / "a.wav", AVA, -AVA), whole, codec="flac")
    data = bytearray(whole.read_bytes())
    middle = len(data) // 2
    data[middle : middle + 400] = bytes(400)
    damaged = tmp_path / "damaged.flac"
    damaged.write_bytes(data)
    assert len(_samples(damaged)) < RATE * SEC

    found = side_to_keep(damaged)
    assert found is not None
    kept = tmp_path / "kept.flac"
    found.write(kept)
    sound = _samples(kept)[:, 0]
    assert len(sound) == RATE * SEC
    end = slice(RATE * 15, None)
    np.testing.assert_array_equal(np.abs(sound[end]), np.abs(_samples(whole)[end, 0]))


@desktop_ffmpeg("reads and writes the sound")
def test_a_clock_that_is_off_for_one_frame_makes_no_holes(tmp_path):
    source = _wav(tmp_path / "a.wav", 0.6 * AVA, -AVA)
    uneven = tmp_path / "uneven.mka"
    # Ogg Vorbis does this at 32 kHz: 14 ms, wherever a long block meets a short one.
    late = ["-bsf:a", "setts=ts='TS+0.014/TB*eq(mod(N,5),3)'"]
    FFmpegEngine().export_audio(source, uneven, codec="flac", extra_args=late)
    found = side_to_keep(uneven)
    assert found is not None
    kept = tmp_path / found.name
    found.write(kept)
    np.testing.assert_array_equal(_samples(kept)[:, 0], _samples(source)[:, 1])


@desktop_ffmpeg("reads the two sides")
@pytest.mark.parametrize("bad", [np.nan, np.inf, 3e38])
def test_a_sample_that_is_no_sound_does_not_stop_an_import(tmp_path, bad):
    path = tmp_path / "a.wav"
    for sides, kept in (((AVA, BEN), False), ((AVA, -AVA), True)):
        sound = np.stack(sides, axis=1).astype("<f4")
        sound[RATE * 3, 0] = bad
        data = sound.tobytes()
        kind = struct.pack("<HHIIHH", 3, 2, RATE, RATE * 8, 8, 32)
        body = b"WAVEfmt " + struct.pack("<I", 16) + kind + b"data" + struct.pack("<I", len(data))
        path.write_bytes(b"RIFF" + struct.pack("<I", len(body) + len(data)) + body + data)
        assert (side_to_keep(path) is not None) is kept


@desktop_ffmpeg("reads and writes the sound")
def test_a_float_recording_keeps_what_goes_past_full_scale(tmp_path):
    source, loud = _wav(tmp_path / "a.wav", AVA, -AVA), tmp_path / "loud.wav"
    FFmpegEngine().export_audio(source, loud, codec="pcm_f32le", extra_args=["-af", "volume=6"])
    found = side_to_keep(loud)
    assert found is not None
    assert found.name == "loud.wav"
    kept = tmp_path / "kept.wav"
    found.write(kept)
    assert np.abs(_samples(kept)).max() > 1.5


@desktop_ffmpeg("reads and writes the sound")
def test_a_new_track_says_that_its_file_is_one_side(tmp_path, minimal_project):
    source = _wav(tmp_path / "Ava mic.wav", AVA, -AVA)
    before = source.read_bytes()
    workspace = ProjectWorkspace.open(minimal_project)
    service = EpisodeService(workspace)

    said = service.add_track("ava", str(source))
    assert said == (
        "Added track ava. The two sides of Ava mic.wav canceled each other out, which loses the "
        "voice on one speaker and in the transcript. ShareCut kept one side, so it is mono now."
    )
    track = workspace.project.track_by_id("ava")
    assert (track.media.path, track.media.channels) == ("raw/Ava_mic.flac", 1)
    assert service.set_track_media("ava", str(source)).note.startswith("The two sides of Ava")
    assert workspace.project.track_by_id("ava").media.path == "raw/Ava_mic_2.flac"
    assert source.read_bytes() == before

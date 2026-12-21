"""``mono_chunks`` and the levels built on it match ``load_mono_full`` without holding it (#6502)."""

from __future__ import annotations

import copy
import pickle
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from ffmpeg_spawn_spy import spawned_ffmpeg
from podcast_mcp.engines import level_profile
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import file_frame_levels_db, frame_levels_db
from podcast_mcp.engines.ungated_audio import keep_mono_full, load_mono_full, mono_chunks
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.pcm_stream import NoAudioDecodedError, PcmDecodeError
from podcast_mcp.util.process import CalledProcessError, run


def _signal(rate: int, channels: int, seconds: float = 2.37) -> np.ndarray:
    n = round(rate * seconds)
    rng = np.random.default_rng(6502 + rate + channels)
    t = np.arange(n) / rate
    out = rng.standard_normal((n, channels)) * 0.002
    out[n // 3 :] += 0.2 * np.sin(2 * np.pi * 180.0 * t[n // 3 :, None]) * [[1.0, 0.4][:channels]]
    out[: n // 5] = 0.0
    return out


def _write_wav(path: Path, samples: np.ndarray, rate: int) -> Path:
    pcm = np.clip(np.round(samples * 32767), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(samples.shape[1])
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return path


def _flac(wav: Path) -> Path:
    from podcast_mcp.util.binaries import resolve_ffmpeg

    out = wav.with_suffix(".flac")
    run([resolve_ffmpeg(), "-y", "-v", "error", "-i", str(wav), str(out)], check=True)
    return out


def _file(tmp_path: Path, kind: str, rate: int, channels: int) -> Path:
    wav = _write_wav(tmp_path / f"a_{rate}_{channels}.wav", _signal(rate, channels), rate)
    return _flac(wav) if kind == "flac" else wav


@pytest.mark.parametrize("kind", ["wav", "flac"])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("rate", [44100, 48000])
def test_chunks_and_levels_equal_the_whole_decode(
    tmp_path: Path, kind: str, channels: int, rate: int
) -> None:
    path = _file(tmp_path, kind, rate, channels)
    whole = load_mono_full(path, sample_rate=16000)

    chunks = list(mono_chunks(path, sample_rate=16000))

    np.testing.assert_array_equal(np.concatenate(chunks), whole)
    np.testing.assert_array_equal(file_frame_levels_db(path, 16000), frame_levels_db(whole, 16000))


def test_a_held_decode_is_sliced_without_starting_ffmpeg(tmp_path: Path) -> None:
    path = _file(tmp_path, "wav", 48000, 1)
    with batch_scope():
        whole = load_mono_full(path, sample_rate=8000)
        with patch.object(
            FFmpegEngine, "stream_mono_f32", side_effect=AssertionError("started ffmpeg")
        ):
            np.testing.assert_array_equal(
                np.concatenate(list(mono_chunks(path, sample_rate=8000))), whole
            )
            np.testing.assert_array_equal(
                file_frame_levels_db(path, 8000), frame_levels_db(whole, 8000)
            )


def test_a_miss_in_a_batch_does_not_keep_the_decode(tmp_path: Path) -> None:
    path = _file(tmp_path, "wav", 48000, 1)
    with (
        batch_scope(),
        patch("podcast_mcp.engines.ungated_audio.keep_mono_full", wraps=keep_mono_full) as keep,
    ):
        list(mono_chunks(path, sample_rate=8000))
        keep.assert_not_called()
        with patch.object(FFmpegEngine, "decode_full_f32", side_effect=AssertionError("decoded")):
            list(mono_chunks(path, sample_rate=8000))


def test_a_missing_file_raises_a_called_process_error_with_a_message(tmp_path: Path) -> None:
    with pytest.raises(CalledProcessError) as raised:
        list(mono_chunks(tmp_path / "missing.wav"))

    assert raised.value.returncode != 0
    assert str(raised.value)


def test_a_corrupt_file_raises_a_called_process_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.flac"
    bad.write_bytes(b"not audio at all" * 100)

    with pytest.raises(CalledProcessError):
        list(mono_chunks(bad, sample_rate=8000))


def test_an_empty_wav_raises_no_audio_decoded(tmp_path: Path) -> None:
    empty = tmp_path / "empty.wav"
    with wave.open(str(empty), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"")

    with pytest.raises(NoAudioDecodedError):
        list(mono_chunks(empty, sample_rate=8000))


def test_closing_early_ends_the_decode(tmp_path: Path) -> None:
    path = _file(tmp_path, "wav", 48000, 1)
    closed: list[bool] = []
    real = FFmpegEngine.stream_mono_f32

    def spy(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            yield from real(self, *args, **kwargs)
        finally:
            closed.append(True)

    with patch.object(FFmpegEngine, "stream_mono_f32", spy):
        chunks = mono_chunks(path, sample_rate=8000)
        next(chunks)
        chunks.close()

    assert closed


def test_a_file_profile_fallback_decodes_nothing_whole(tmp_path: Path) -> None:
    path = _file(tmp_path, "flac", 48000, 2)
    level_profile._FILE_PROFILES.clear()
    expected = level_profile.profile_from_levels(
        frame_levels_db(load_mono_full(path, sample_rate=16000), 16000), whole_track=True
    )
    level_profile._FILE_PROFILES.clear()

    with patch.object(FFmpegEngine, "decode_full_f32", side_effect=AssertionError("decoded")):
        got = level_profile.file_level_profile(path)

    assert got == expected


def test_an_exception_mid_pass_leaves_no_live_ffmpeg(tmp_path: Path) -> None:
    path = _write_wav(tmp_path / "long.wav", _signal(44100, 2, 60.0), 44100)
    real = FFmpegEngine.stream_mono_f32

    def small(self, p, *, sample_rate):  # type: ignore[no-untyped-def]
        return real(self, p, sample_rate=sample_rate, chunk_frames=1000)

    def boom(chunks: object, *args: object, **kwargs: object) -> np.ndarray:
        next(chunks)  # type: ignore[call-overload]
        raise RuntimeError("boom")

    with (
        spawned_ffmpeg() as procs,
        patch.object(FFmpegEngine, "stream_mono_f32", small),
        patch.object(level_profile, "frame_rms_db_stream", boom),
        pytest.raises(RuntimeError, match="boom") as held,
    ):
        file_frame_levels_db(path, 8000)
    assert held.value is not None
    assert procs
    assert all(proc.poll() is not None for proc in procs)


def test_a_failed_decode_error_keeps_the_ffmpeg_stderr_tail_as_bytes(tmp_path: Path) -> None:
    bad = tmp_path / "bad.flac"
    bad.write_bytes(b"not audio at all" * 100)

    with pytest.raises(CalledProcessError) as raised:
        list(mono_chunks(bad, sample_rate=8000))

    assert isinstance(raised.value.stderr, bytes)
    assert raised.value.stderr.strip()


def test_a_pcm_decode_error_survives_pickle_and_copy() -> None:
    err = PcmDecodeError("failed (exit 1): tail", returncode=1, cmd=["ffmpeg"], stderr=b"tail")

    for clone in (pickle.loads(pickle.dumps(err)), copy.copy(err), copy.deepcopy(err)):
        assert isinstance(clone, PcmDecodeError)
        assert (str(clone), clone.returncode, clone.cmd, clone.stderr) == (
            "failed (exit 1): tail",
            1,
            ["ffmpeg"],
            b"tail",
        )


@pytest.mark.parametrize("chunk_frames", [1, 1000, 4096, 10**7])
def test_a_native_mono_wav_streams_without_ffmpeg_and_equals_the_whole_decode(
    tmp_path: Path, chunk_frames: int
) -> None:
    path = _file(tmp_path, "wav", 16000, 1)
    whole = load_mono_full(path, sample_rate=16000)
    real = FFmpegEngine.stream_mono_f32

    with (
        patch.object(FFmpegEngine, "_read_pcm_f32", side_effect=AssertionError("started ffmpeg")),
    ):
        chunks = list(real(FFmpegEngine(), path, sample_rate=16000, chunk_frames=chunk_frames))

    assert max(c.size for c in chunks) <= chunk_frames
    np.testing.assert_array_equal(np.concatenate(chunks), whole)


def test_a_truncated_native_wav_falls_back_to_ffmpeg(tmp_path: Path) -> None:
    path = _file(tmp_path, "wav", 16000, 1)
    path.write_bytes(path.read_bytes()[:-5001])
    with spawned_ffmpeg() as procs:
        got = np.concatenate(list(mono_chunks(path, sample_rate=16000)))

    assert procs
    assert got.size > 0

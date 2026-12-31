"""Parity, caching, fallback, and single-pass multi-rate tests for ``engines.level_profile_multi`` (#7595)."""

from __future__ import annotations

import dataclasses
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.edits.audio_cache import (
    JUMP_SAMPLE_RATE,
    WAVEFORM_SAMPLE_RATE,
    record_track_level_profiles,
    track_level_profile,
)
from podcast_mcp.edits.cut_effects import CutAudioEffect
from podcast_mcp.edits.cut_policy import CutJoin
from podcast_mcp.edits.windowed_source_cache import prefetch_effect_windows
from podcast_mcp.engines import level_profile as lp
from podcast_mcp.engines import level_profile_multi
from podcast_mcp.engines.ffmpeg import FFmpegEngine, runtime
from podcast_mcp.engines.level_profile_multi import file_level_profiles
from podcast_mcp.engines.pcm_cache import RMS_SAMPLE_RATE
from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.util import host_platform
from podcast_mcp.util import process as process_util
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.pcm_stream import PcmDecodeError

RATES = (WAVEFORM_SAMPLE_RATE, JUMP_SAMPLE_RATE)


def _write_stereo_wav(path: Path, *, sample_rate: int = 48_000, duration_sec: float = 2.0) -> Path:
    n = round(sample_rate * duration_sec)
    t = np.arange(n, dtype=np.float64) / sample_rate
    rng = np.random.default_rng(42 + n)
    sig = rng.standard_normal((n, 2)) * 0.002
    burst = 0.12 * np.sin(2.0 * np.pi * 220.0 * t[n // 4 : n // 2, None])
    sig[n // 4 : n // 2] += burst * np.array([[1.0, 0.65]], dtype=np.float64)
    pcm = np.clip(np.rint(sig * 32767.0), -32768, 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return path


def _force_ffmpeg_wav_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force multi-chunk non-native WAVs past the chunked resampler so FFmpeg runs on short files."""
    for rate in RATES:
        lp.resampler_locality(48_000, rate)
    monkeypatch.setattr(lp, "_PROFILE_CHUNK_SEC", 0.5)
    monkeypatch.setattr(lp, "_MAX_RESAMPLED_NONZERO_CHUNKS", 1)


def _spy_popen(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []
    real_popen = runtime.popen
    real_multi = level_profile_multi.decode_levels_multi_pass

    def observe(argv: Any, **kwargs: Any) -> Any:
        text = [str(a) for a in argv]
        if "f32le" in text:
            calls.append(text)
        return real_popen(argv, **kwargs)

    def observe_multi(resolved: Path, rates: tuple[int, ...], **kwargs: Any) -> Any:
        calls.append([f"multi:{resolved.name}", *map(str, rates)])
        return real_multi(resolved, rates, **kwargs)

    monkeypatch.setattr(runtime, "popen", observe)
    monkeypatch.setattr(level_profile_multi, "decode_levels_multi_pass", observe_multi)
    return calls


def test_multi_rate_matches_single_rate_with_one_ffmpeg_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _force_ffmpeg_wav_fallback(monkeypatch)
    wav = _write_stereo_wav(tmp_path / "stereo_48k.wav")

    lp._FILE_PROFILES.clear()
    ref16 = lp.file_level_profile(wav, sample_rate=16_000)
    ref8 = lp.file_level_profile(wav, sample_rate=8_000)

    lp._FILE_PROFILES.clear()
    spawns = _spy_popen(monkeypatch)
    got = file_level_profiles(wav, (16_000, 8_000))

    assert len(spawns) == 1
    assert got == {16_000: ref16, 8_000: ref8}


def test_multi_rate_compressed_mp3_and_silent_wav_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = _write_stereo_wav(tmp_path / "src.wav")
    mp3 = tmp_path / "src.mp3"
    runtime.run(
        [FFmpegEngine().ffmpeg, "-y", "-i", str(wav), str(mp3)],
        check=True,
        capture_output=True,
    )

    lp._FILE_PROFILES.clear()
    ref16 = lp.file_level_profile(mp3, sample_rate=16_000)
    ref8 = lp.file_level_profile(mp3, sample_rate=8_000)

    lp._FILE_PROFILES.clear()
    spawns = _spy_popen(monkeypatch)
    got = file_level_profiles(mp3, (16_000, 8_000, 16_000))
    assert len(spawns) == 1
    assert got == {16_000: ref16, 8_000: ref8}

    silent = tmp_path / "silent.wav"
    with wave.open(str(silent), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(48_000)
        wf.writeframes(bytes(48_000 * 4))

    lp._FILE_PROFILES.clear()
    records = tmp_path / "records"
    got_silent = file_level_profiles(silent, RATES, record_dir=records, write_record=True)
    assert got_silent == {WAVEFORM_SAMPLE_RATE: lp.SILENT, JUMP_SAMPLE_RATE: lp.SILENT}
    assert not list(records.glob("*.json"))


def test_cache_reuse_partial_and_disk_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _force_ffmpeg_wav_fallback(monkeypatch)
    wav = _write_stereo_wav(tmp_path / "cached.wav")
    records = tmp_path / "records"

    lp._FILE_PROFILES.clear()
    spawns = _spy_popen(monkeypatch)
    first = file_level_profiles(wav, RATES, record_dir=records, write_record=True)
    assert len(spawns) == 1
    assert len(list(records.glob("*.json"))) == 2

    lp._FILE_PROFILES.clear()
    spawns.clear()
    reloaded = file_level_profiles(wav, RATES, record_dir=records)
    assert not spawns
    assert reloaded == first

    lp._FILE_PROFILES.clear()
    spawns.clear()
    _ = lp.file_level_profile(wav, sample_rate=WAVEFORM_SAMPLE_RATE)
    assert len(spawns) == 1
    spawns.clear()
    mixed = file_level_profiles(wav, RATES)
    assert len(spawns) == 1
    assert mixed == first


def test_non_posix_and_decode_override_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _force_ffmpeg_wav_fallback(monkeypatch)
    wav = _write_stereo_wav(tmp_path / "fallback.wav")

    lp._FILE_PROFILES.clear()
    expected = {r: lp.file_level_profile(wav, sample_rate=r) for r in RATES}

    lp._FILE_PROFILES.clear()
    nt_row = dataclasses.replace(host_platform.current(), kernel="nt")
    spawns = _spy_popen(monkeypatch)
    with host_platform.using(nt_row, real_syscalls=False):
        assert not process_util.supports_pass_fds()
        got_nt = file_level_profiles(wav, RATES)
    assert len(spawns) == 2
    assert got_nt == expected

    lp._FILE_PROFILES.clear()
    seen_rates: list[int] = []
    real_chunks = lp.mono_chunks

    def spy_chunks(path: Path, *, sample_rate: int, **_kwargs: Any) -> Any:
        seen_rates.append(sample_rate)
        return real_chunks(path, sample_rate=sample_rate)

    monkeypatch.setattr(lp, "mono_chunks", spy_chunks)
    got_patched = file_level_profiles(wav, RATES)
    assert sorted(seen_rates) == sorted(RATES)
    assert got_patched == expected


def test_validation_and_corrupt_file_errors(tmp_path: Path) -> None:
    wav = _write_stereo_wav(tmp_path / "ok.wav")
    assert file_level_profiles(wav, ()) == {}

    with pytest.raises(CodedValueError):
        file_level_profiles(wav, (0,))

    with pytest.raises(FileNotFoundError):
        file_level_profiles(tmp_path / "missing.wav", RATES)

    corrupt = tmp_path / "corrupt.mp3"
    corrupt.write_bytes(b"not valid audio data" * 16)
    with pytest.raises(PcmDecodeError):
        file_level_profiles(corrupt, RATES)


def test_record_track_level_profiles_decodes_once_per_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _force_ffmpeg_wav_fallback(monkeypatch)
    project = EpisodeProject.create("multi", str(tmp_path))
    for tid in ("host", "guest"):
        _write_stereo_wav(tmp_path / "raw" / f"{tid}.wav")
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=2.0),
            )
        )

    lp._FILE_PROFILES.clear()
    spawns = _spy_popen(monkeypatch)
    record_track_level_profiles(project)

    assert len(spawns) == 2
    assert len(list((project.artifacts_dir() / "level_profiles").glob("*.json"))) == 4

    lp._FILE_PROFILES.clear()
    spawns.clear()
    for tid in ("host", "guest"):
        for rate in RATES:
            assert track_level_profile(project, tid, sample_rate=rate).live
    assert not spawns


def test_prefetch_effect_windows_warms_both_rates_on_cold_single_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _force_ffmpeg_wav_fallback(monkeypatch)
    project = EpisodeProject.create("cold", str(tmp_path))
    rec = _write_stereo_wav(tmp_path / "raw" / "host.wav", duration_sec=65.0)
    project.timeline.tracks.append(
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=65.0),
        )
    )
    effect = CutAudioEffect(
        track_id="host",
        source_id=None,
        recording=rec,
        start=30.0,
        end=31.0,
        join=CutJoin.SPLICE,
        contributors=frozenset({"cut-1"}),
    )

    lp._FILE_PROFILES.clear()
    spawns = _spy_popen(monkeypatch)
    prefetch_effect_windows(
        project,
        [effect],
        excluded_ids=frozenset(),
        window_bounds={rec: (30.0, 31.0)},
        source_caches={},
    )

    assert len(spawns) == 1
    assert lp.held_file_profile(rec, WAVEFORM_SAMPLE_RATE) is not None
    assert lp.held_file_profile(rec, RMS_SAMPLE_RATE) is not None
    record_dir = project.artifacts_dir() / "level_profiles"
    assert lp.recorded_file_profile(rec, RMS_SAMPLE_RATE, record_dir=record_dir) is not None
    assert not list(record_dir.glob("*.json"))


def test_stall_watchdog_and_prefetch_pcm_decode_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _force_ffmpeg_wav_fallback(monkeypatch)
    corrupt = tmp_path / "raw" / "host.wav"
    corrupt.parent.mkdir(parents=True, exist_ok=True)
    corrupt.write_bytes(b"RIFFbadwavdata" * 16)
    project = EpisodeProject.create("corrupt_prefetch", str(tmp_path))
    project.timeline.tracks.append(
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=65.0),
        )
    )
    effect = CutAudioEffect(
        track_id="host",
        source_id=None,
        recording=corrupt,
        start=30.0,
        end=31.0,
        join=CutJoin.SPLICE,
        contributors=frozenset({"cut-1"}),
    )

    monkeypatch.setattr(
        "podcast_mcp.edits.windowed_source_cache._wav_window_eligible",
        lambda *_a, **_k: True,
    )
    assert (
        prefetch_effect_windows(
            project,
            [effect],
            excluded_ids=frozenset(),
            window_bounds={corrupt: (30.0, 31.0)},
            source_caches={},
        )
        == {}
    )

    wav = _write_stereo_wav(tmp_path / "stall.wav")
    lp._FILE_PROFILES.clear()

    def stall_child(_argv: Any, **_kwargs: Any) -> Any:
        from threading import Event as ThreadEvent

        gate = ThreadEvent()

        class StalledProc:
            stdin = None
            stdout = None
            stderr = None
            returncode = -9
            pid = 999999

            def poll(self) -> int | None:
                return None if not gate.is_set() else -9

            def wait(self, timeout: float | None = None) -> int:
                gate.wait(timeout)
                return -9

            def communicate(self, *_a: Any, **_k: Any) -> tuple[bytes, bytes]:
                return b"", b""

            def kill(self) -> None:
                gate.set()

            def __enter__(self) -> StalledProc:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

        return StalledProc()

    with pytest.raises(PcmDecodeError, match="watchdog"):
        level_profile_multi.decode_levels_multi_pass(
            wav,
            RATES,
            frame_sec=lp.LEVEL_FRAME_SEC,
            floor_db=lp.DIGITAL_SILENCE_DB,
            timeout_sec=0.05,
            popen_fn=stall_child,
        )

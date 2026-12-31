from __future__ import annotations

import os
from pathlib import Path

import pytest

from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine
from podcast_mcp.engines.media_probe import (
    audio_start_sec,
    has_several_audio_streams,
    probe_first_audio_duration_sec,
    probe_media,
    unplayable_told,
)
from podcast_mcp.engines.play_audit import probe_wav_duration_sec
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.process import TimeoutExpired


def test_a_file_that_a_slow_drive_holds_back_is_not_called_unplayable(tmp_path: Path) -> None:
    with pytest.raises(CodedError) as told, unplayable_told(tmp_path / "Ann.wav"):
        raise TimeoutExpired(["ffprobe"], 10)
    assert told.value.code == "audio_read_timeout"
    assert str(told.value).startswith("Ann.wav took too long to read. Check that its drive")


@pytest.mark.parametrize("audio_duration", [None, 0, -1, float("nan"), float("inf")])
def test_first_audio_duration_has_no_container_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audio_duration: float | None
) -> None:
    path = tmp_path / "media.wav"
    path.write_bytes(b"probe fixture")
    monkeypatch.setattr(
        FFmpegEngine,
        "probe",
        lambda *_: AudioProbe(
            duration_sec=3,
            sample_rate=48000,
            channels=1,
            audio_duration_sec=audio_duration,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        ),
    )
    assert probe_wav_duration_sec(path) == 3
    assert probe_first_audio_duration_sec(path) is None


def test_duration_policies_share_successful_revision_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "media.wav"
    path.write_bytes(b"probe fixture")
    calls: list[Path] = []

    def probe(_engine: FFmpegEngine, selected: Path) -> AudioProbe:
        calls.append(selected)
        return AudioProbe(
            duration_sec=3,
            sample_rate=48000,
            channels=1,
            audio_duration_sec=0.7,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        )

    monkeypatch.setattr(FFmpegEngine, "probe", probe)
    assert probe_wav_duration_sec(path) == 3
    assert probe_first_audio_duration_sec(path) == 0.7
    assert probe_first_audio_duration_sec(tmp_path / "." / "media.wav") == 0.7
    assert len(calls) == 1
    info = probe_media(path)
    assert info is not None
    info.audio_duration_sec = 9
    assert probe_first_audio_duration_sec(path) == 0.7
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert probe_first_audio_duration_sec(path) == 0.7
    assert len(calls) == 2


def test_estimated_audio_extent_refuses_after_cached_container_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "media.wav"
    path.write_bytes(b"probe fixture")
    monkeypatch.setattr(
        FFmpegEngine,
        "probe",
        lambda *_: AudioProbe(
            duration_sec=3,
            sample_rate=48000,
            channels=1,
            audio_duration_sec=3,
            duration_estimated=True,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        ),
    )
    assert probe_wav_duration_sec(path) == 3
    assert probe_first_audio_duration_sec(path) is None


def test_multistream_declared_extent_remains_conservative(tmp_path, monkeypatch):
    path = tmp_path / "multi.m4a"
    path.write_bytes(b"mock media")
    monkeypatch.setattr(
        FFmpegEngine,
        "probe",
        lambda *_: AudioProbe(
            3,
            48000,
            1,
            audio_duration_sec=3,
            audio_stream_count=2,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        ),
    )
    assert probe_media(path).require_duration_sec() == 3
    assert probe_first_audio_duration_sec(path) is None


def test_failed_shared_probe_retries_on_later_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "media.wav"
    path.write_bytes(b"probe fixture")
    calls = 0

    def probe(*_args) -> AudioProbe:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("unavailable media")
        return AudioProbe(
            duration_sec=3,
            sample_rate=48000,
            channels=1,
            audio_duration_sec=3,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        )

    monkeypatch.setattr(FFmpegEngine, "probe", probe)
    assert probe_first_audio_duration_sec(path) is None
    assert probe_wav_duration_sec(path) == 3
    assert probe_first_audio_duration_sec(path) == 3
    assert calls == 2


def test_missing_media_does_not_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def probe(*_args):
        pytest.fail("Missing media must not run ffprobe")

    monkeypatch.setattr(FFmpegEngine, "probe", probe)
    assert probe_first_audio_duration_sec(tmp_path / "missing.wav") is None


def test_first_audio_duration_refuses_ffprobe_na_extent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from types import SimpleNamespace

    path = tmp_path / "media.wav"
    path.write_bytes(b"probe fixture")
    result = SimpleNamespace(
        stdout=json.dumps(
            {
                "format": {"duration": "3"},
                "streams": [
                    {
                        "codec_type": "audio",
                        "duration": "N/A",
                        "sample_rate": "48000",
                        "channels": 1,
                    }
                ],
            }
        ),
        stderr="",
    )
    monkeypatch.setattr("podcast_mcp.engines.ffmpeg.runtime.run", lambda *_args, **_kwargs: result)
    assert probe_wav_duration_sec(path) == 3
    assert probe_first_audio_duration_sec(path) is None


@pytest.mark.parametrize(
    "magic", [b"RIFF\x24\x00\x00\x00WAVEfmt ", b"RF64\xff\xff\xff\xffWAVEds64"]
)
def test_has_several_audio_streams_skips_probe_for_riff_and_rf64_wave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, magic: bytes
) -> None:
    wav = tmp_path / "single.wav"
    wav.write_bytes(magic)

    def fail_probe(*_args: object) -> AudioProbe:
        pytest.fail("RIFF/RF64 WAVE must not spawn FFmpegEngine.probe")

    monkeypatch.setattr(FFmpegEngine, "probe", fail_probe)
    assert has_several_audio_streams(wav) is False


def test_has_several_audio_streams_probes_non_wave_media(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    multi = tmp_path / "multi.m4a"
    multi.write_bytes(b"\x00\x00\x00\x18ftypM4A ")
    riff_avi = tmp_path / "clip.avi"
    riff_avi.write_bytes(b"RIFF\x24\x00\x00\x00AVI LIST")
    probed: list[Path] = []

    def fake_probe(_engine: FFmpegEngine, selected: Path) -> AudioProbe:
        probed.append(selected)
        streams = 2 if selected.name == "multi.m4a" else 1
        return AudioProbe(
            duration_sec=2.0,
            sample_rate=48000,
            channels=1,
            audio_duration_sec=2.0,
            audio_stream_count=streams,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        )

    monkeypatch.setattr(FFmpegEngine, "probe", fake_probe)
    assert has_several_audio_streams(multi) is True
    assert has_several_audio_streams(riff_avi) is False
    assert [p.name for p in probed] == ["multi.m4a", "clip.avi"]


@pytest.mark.parametrize(
    ("there", "code", "says"),
    [(False, "missing_media", "is missing"), (True, "invalid_audio", "cannot probe")],
)
def test_a_missing_recording_is_not_called_unplayable(
    tmp_path: Path, there: bool, code: str, says: str
) -> None:
    path = tmp_path / "guest.m4a"
    if there:
        path.write_bytes(b"not audio")
    with pytest.raises(CodedError, match=says) as refused:
        audio_start_sec(path)
    assert refused.value.code == code
    assert str(tmp_path) not in str(refused.value)


def test_probe_media_fast_paths_canonical_pcm_wav_and_skips_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wave

    from podcast_mcp.engines import media_probe
    from podcast_mcp.util.wav import pcm_wav_probe_info

    wav = tmp_path / "pcm.wav"
    with wave.open(str(wav), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(b"\x00\x00\x00\x00" * 4800)

    expected = FFmpegEngine().probe(wav)
    assert pcm_wav_probe_info(wav) == (0.1, 48000, 2, "s16")

    def fail_run(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("canonical PCM WAV probe must not spawn ffprobe")

    monkeypatch.setattr("podcast_mcp.engines.ffmpeg.probe.runtime.run", fail_run)
    got = probe_media(wav)
    assert got == expected
    assert media_probe.MEDIA_PROBE_CACHE_SIZE > 0


def test_probe_media_single_flight_deduplicates_concurrent_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "clip.m4a"
    target.write_bytes(b"not-a-wav")
    calls = 0
    calls_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def slow_probe(_engine: FFmpegEngine, _selected: Path) -> AudioProbe:
        nonlocal calls
        with calls_lock:
            calls += 1
        entered.set()
        release.wait(timeout=2.0)
        return AudioProbe(
            duration_sec=4.0,
            sample_rate=48000,
            channels=1,
            audio_duration_sec=4.0,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        )

    monkeypatch.setattr(FFmpegEngine, "probe", slow_probe)
    with ThreadPoolExecutor(max_workers=4) as pool:
        first = pool.submit(probe_media, target)
        assert entered.wait(timeout=2.0)
        others = [pool.submit(probe_media, target) for _ in range(3)]
        release.set()
        results = [first.result(), *(fut.result() for fut in others)]

    assert calls == 1
    assert all(r is not None and r.duration_sec == 4.0 for r in results)

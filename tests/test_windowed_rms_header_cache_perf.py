"""Parity, invalidation, call-count, and performance tests for #7479."""

from __future__ import annotations

import os
import time
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.transcript_cuts import AppendDecisionOptions, append_remove_decision
from podcast_mcp.engines import mono_downmix, ungated_audio, windowed_raw_rms, windowed_rms
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.windowed_raw_rms import wav_non_native_info, windowed_raw_track_cache
from podcast_mcp.engines.windowed_rms import TimelineWindow, windowed_recording_rms_cache
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.batch_scope import batch_scope, unscoped
from podcast_mcp.util.coded_error import CodedValueError
from test_audio_eval import _ffmpeg_or_skip

SR = 48_000
RMS_SR = 8_000
BASE = LevelProfile(-60.0, -20.0, -12.0)


def _bits(array: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(array, dtype=np.float32).view(np.uint32)


def _write_wav(path: Path, samples: np.ndarray, *, rate: int = SR, channels: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())


def _bump_mtime(path: Path, *, delta_ns: int = 1_000_000_000) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + delta_ns))


def _tone(seed: int, seconds: float, freq: float, *, rate: int = SR) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(round(seconds * rate)) / rate
    return (0.15 * np.sin(2.0 * np.pi * freq * t) + rng.normal(0.0, 0.002, t.size)).astype(
        np.float32
    )


def test_speakers_cache_hit_missing_and_mtime_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "spk.wav"
    mono = _tone(1, 1.0, 220.0)
    _write_wav(wav, mono, channels=1)
    missing = tmp_path / "missing.wav"

    calls = 0
    real_wav_speakers = mono_downmix.wav_speakers

    def spy_wav_speakers(path: Path) -> tuple[int, bool] | None:
        nonlocal calls
        calls += 1
        return real_wav_speakers(path)

    monkeypatch.setattr(mono_downmix, "wav_speakers", spy_wav_speakers)

    with batch_scope():
        assert mono_downmix._speakers(wav) == (1, False)
        assert mono_downmix._speakers(wav) == (1, False)
        assert mono_downmix._speakers(wav) == (1, False)
        assert calls == 1

        # Missing file falls back cleanly to (1, True) without raising OSError.
        assert mono_downmix._speakers(missing) == (1, True)
        assert calls == 2

        # Rewrite as stereo and bump mtime: cache must invalidate inside same batch_scope.
        stereo = np.column_stack([mono, mono])
        _write_wav(wav, stereo, channels=2)
        _bump_mtime(wav)
        assert mono_downmix._speakers(wav) == (2, False)
        assert mono_downmix._speakers(wav) == (2, False)
        assert calls == 3


def test_wav_non_native_info_cache_hit_errors_and_mtime_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "info.wav"
    _write_wav(wav, _tone(2, 2.0, 220.0), rate=48_000)
    native = tmp_path / "native.wav"
    _write_wav(native, _tone(3, 1.0, 220.0, rate=RMS_SR), rate=RMS_SR)
    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"RIFF\x00\x00\x00\x00BAD")
    missing = tmp_path / "missing.wav"

    opens = 0
    real_open = windowed_raw_rms.open_wav

    def spy_open(*args, **kwargs):
        nonlocal opens
        opens += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(windowed_raw_rms, "open_wav", spy_open)

    with batch_scope():
        assert wav_non_native_info(wav, RMS_SR) == (48_000, 96_000)
        assert wav_non_native_info(wav, RMS_SR) == (48_000, 96_000)
        assert opens == 1

        assert wav_non_native_info(missing, RMS_SR) is None
        assert wav_non_native_info(native, RMS_SR) is None
        assert wav_non_native_info(corrupt, RMS_SR) is None

        # Rewrite file with different frame count + mtime: cache must invalidate.
        _write_wav(wav, _tone(4, 3.0, 330.0), rate=48_000)
        _bump_mtime(wav)
        assert wav_non_native_info(wav, RMS_SR) == (48_000, 144_000)
        assert wav_non_native_info(wav, RMS_SR) == (48_000, 144_000)


def test_windowed_recording_rms_cache_zero_open_on_hit_and_mtime_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ffmpeg_or_skip()
    wav = tmp_path / "meta.wav"
    _write_wav(wav, _tone(5, 6.0, 220.0), rate=SR)

    opens = 0
    real_open = windowed_rms.open_wav

    def spy_open(*args, **kwargs):
        nonlocal opens
        opens += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(windowed_rms, "open_wav", spy_open)

    with batch_scope():
        wide = windowed_recording_rms_cache(wav, 1.0, 4.0, sample_rate=RMS_SR, profile=lambda: BASE)
        assert wide is not None
        assert opens == 2  # 1 for _wav_window_meta + 1 for cold miss read

        opens = 0
        hit = windowed_recording_rms_cache(wav, 1.5, 3.5, sample_rate=RMS_SR, profile=lambda: BASE)
        assert hit is not None
        assert opens == 0
        assert np.array_equal(_bits(hit.window(1.5, 3.5)), _bits(wide.window(1.5, 3.5)))

        # Rewrite WAV with new audio + bumped mtime inside same batch_scope: must invalidate.
        _write_wav(wav, _tone(6, 5.0, 440.0), rate=SR)
        _bump_mtime(wav)
        updated = windowed_recording_rms_cache(
            wav, 1.5, 3.5, sample_rate=RMS_SR, profile=lambda: BASE
        )
        assert updated is not None
        assert opens == 2
        expected = TrackRmsCache.from_recording(wav).window(1.5, 3.5)
        assert np.array_equal(_bits(updated.window(1.5, 3.5)), _bits(expected))

        # Truncated WAV is still rejected even when meta cache is active.
        raw_bytes = wav.read_bytes()
        truncated = tmp_path / "truncated.wav"
        truncated.write_bytes(raw_bytes[: len(raw_bytes) // 2])
        assert (
            windowed_recording_rms_cache(
                truncated, 0.2, 0.8, sample_rate=RMS_SR, profile=lambda: BASE
            )
            is None
        )


def test_raw_samples_on_timeline_validates_before_allocating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "short.wav"
    _write_wav(wav, _tone(7, 1.0, 200.0), rate=RMS_SR)

    proj = EpisodeProject.create("oob", str(tmp_path))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="short.wav", duration_sec=1.0, sample_rate=RMS_SR),
        )
    ]
    # Huge timeline_start paired with out-of-bounds source_end must fail before np.zeros.
    proj.timeline.clips = [
        Clip(
            id="bad_oob",
            track_id="host",
            source_start=0.0,
            source_end=5.0,
            timeline_start=10_000_000.0,
        )
    ]
    spans = SessionTimeline(proj).lane_clip_spans("host")

    zeros_calls = 0
    real_zeros = ungated_audio.np.zeros

    def spy_zeros(*args, **kwargs):
        nonlocal zeros_calls
        zeros_calls += 1
        return real_zeros(*args, **kwargs)

    source_arr = np.zeros(RMS_SR, dtype=np.float32)
    monkeypatch.setattr(ungated_audio.np, "zeros", spy_zeros)
    with pytest.raises(CodedValueError) as exc_info:
        ungated_audio.raw_samples_on_timeline(
            spans,
            [wav],
            sources={wav: source_arr},
            sample_rate=RMS_SR,
        )
    assert exc_info.value.code == "source_samples_unavailable"
    assert zeros_calls == 0

    proj.timeline.clips = [
        Clip(
            id="bad_neg",
            track_id="host",
            source_start=0.0,
            source_end=0.5,
            timeline_start=-1.0,
        )
    ]
    neg_spans = SessionTimeline(proj).lane_clip_spans("host")
    with pytest.raises(CodedValueError) as neg_exc:
        ungated_audio.raw_samples_on_timeline(
            neg_spans,
            [wav],
            sources={wav: source_arr},
            sample_rate=RMS_SR,
        )
    assert neg_exc.value.code == "source_samples_unavailable"
    assert zeros_calls == 0


def _make_900_clip_track(tmp_path: Path, *, seconds: float = 20.0) -> tuple[EpisodeProject, Path]:
    wav = tmp_path / "raw" / "host.wav"
    _write_wav(wav, _tone(11, seconds, 240.0), rate=SR)
    proj = EpisodeProject.create("n900", str(tmp_path))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=seconds, sample_rate=SR),
        )
    ]
    step = seconds / 900.0
    proj.timeline.clips = [
        Clip(
            id=f"c{i}",
            track_id="host",
            source_start=i * step,
            source_end=(i + 1) * step,
            timeline_start=i * step,
        )
        for i in range(900)
    ]
    proj.timeline.duration_sec = seconds
    return proj, wav


def test_900_clips_single_wav_call_counts_and_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ffmpeg_or_skip()
    proj, wav = _make_900_clip_track(tmp_path)
    spans = SessionTimeline(proj).lane_clip_spans("host")
    paths = [wav] * len(spans)

    whole = ungated_audio.raw_samples_on_timeline(
        spans, paths, sources={}, sample_rate=RMS_SR, preserve_channels=False
    )

    spk_calls = 0
    raw_opens = 0
    win_opens = 0
    real_spk = mono_downmix.wav_speakers
    real_raw_open = windowed_raw_rms.open_wav
    real_win_open = windowed_rms.open_wav

    def count_spk(path: Path) -> tuple[int, bool] | None:
        nonlocal spk_calls
        spk_calls += 1
        return real_spk(path)

    def count_raw_open(*args, **kwargs):
        nonlocal raw_opens
        raw_opens += 1
        return real_raw_open(*args, **kwargs)

    def count_win_open(*args, **kwargs):
        nonlocal win_opens
        win_opens += 1
        return real_win_open(*args, **kwargs)

    monkeypatch.setattr(mono_downmix, "wav_speakers", count_spk)
    monkeypatch.setattr(windowed_raw_rms, "open_wav", count_raw_open)
    monkeypatch.setattr(windowed_rms, "open_wav", count_win_open)

    # Cold windowed_raw_track_cache inside batch_scope (no held_mono_full): <= 2 calls each.
    with batch_scope():
        cold = windowed_raw_track_cache(spans, paths, TimelineWindow(4.0, 8.0, {}), BASE)
        assert cold is not None
        assert spk_calls <= 2
        assert raw_opens <= 2
        assert win_opens <= 2
        assert np.array_equal(
            _bits(cold.window(4.1, 7.9)), _bits(whole[int(4.1 * RMS_SR) : int(7.9 * RMS_SR)])
        )

        # Unsorted spans hit the sort path and produce identical bits with zero extra opens.
        rev_spans = list(reversed(spans))
        rev_paths = list(reversed(paths))
        cold_rev = windowed_raw_track_cache(
            rev_spans, rev_paths, TimelineWindow(4.5, 7.5, {}), BASE
        )
        assert cold_rev is not None
        assert spk_calls <= 2
        assert raw_opens <= 2
        assert win_opens <= 2
        assert np.array_equal(
            _bits(cold_rev.window(4.5, 7.5)), _bits(whole[int(4.5 * RMS_SR) : int(7.5 * RMS_SR)])
        )

    # Held-source path inside batch_scope: <= 2 wav_speakers calls and 0 open_wav calls.
    spk_calls = raw_opens = win_opens = 0
    with batch_scope():
        ungated_audio.load_mono_full(wav, sample_rate=RMS_SR)
        held_win = windowed_raw_track_cache(spans, paths, TimelineWindow(4.0, 8.0, {}), BASE)
        assert held_win is not None
        assert spk_calls <= 2
        assert raw_opens == 0
        assert win_opens == 0
        assert np.array_equal(
            _bits(held_win.window(4.1, 7.9)), _bits(whole[int(4.1 * RMS_SR) : int(7.9 * RMS_SR)])
        )


def test_900_clip_windowed_cache_and_3h_4track_approve_15_perf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ffmpeg_or_skip()
    proj_900, wav_900 = _make_900_clip_track(tmp_path / "c900", seconds=180.0)
    spans = SessionTimeline(proj_900).lane_clip_spans("host")
    paths = [wav_900] * len(spans)

    with unscoped():
        t0 = time.perf_counter()
        for idx in range(15):
            lo = 2.0 + idx * 0.2
            got = windowed_raw_track_cache(spans, paths, TimelineWindow(lo, lo + 0.3, {}), BASE)
            assert got is not None
        unscoped_sec = time.perf_counter() - t0

    with batch_scope():
        ungated_audio.load_mono_full(wav_900, sample_rate=RMS_SR)
        t0 = time.perf_counter()
        for idx in range(15):
            lo = 2.0 + idx * 0.2
            got = windowed_raw_track_cache(spans, paths, TimelineWindow(lo, lo + 0.3, {}), BASE)
            assert got is not None
        scoped_sec = time.perf_counter() - t0

    assert scoped_sec < unscoped_sec

    # 3h 4-track approve_edits(15) call-count and runtime guard.
    defaults = load_defaults()
    approve_root = tmp_path / "approve15"
    project = EpisodeProject.create("approve15", str(approve_root))
    dur = 10_800.0
    silence = np.zeros(round(190.0 * 16_000), dtype=np.float32)
    for t_idx in range(4):
        tid = f"t{t_idx}"
        _write_wav(approve_root / "raw" / f"{tid}.wav", silence, rate=16_000)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=16_000),
            )
        )
        project.sources.append(SourceRecording(id=tid, path=f"raw/{tid}.wav", duration_sec=dur))
        for j in range(900):
            project.timeline.clips.append(
                Clip(
                    id=f"{tid}_c{j}",
                    track_id=tid,
                    source_start=j * 12.0,
                    source_end=j * 12.0 + 11.5,
                    timeline_start=j * 11.5,
                )
            )
        project.transcript_data.per_track.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"w{k}", start=k * 1.5, end=k * 1.5 + 0.4)
                    for k in range(7000)
                ],
            )
        )
    project.timeline.duration_sec = 900 * 11.5

    ids: list[str] = []
    for k in range(15):
        did = f"d{k}"
        ids.append(did)
        s = k * 12.0 + 2.0
        append_remove_decision(
            project,
            "t0",
            s,
            s + 0.8,
            review_required=False,
            defaults=defaults,
            options=AppendDecisionOptions(decision_id=did),
        )

    spk_calls = 0
    raw_opens = 0
    win_opens = 0
    real_spk = mono_downmix.wav_speakers
    real_raw_open = windowed_raw_rms.open_wav
    real_win_open = windowed_rms.open_wav

    def spy_spk(path: Path) -> tuple[int, bool] | None:
        nonlocal spk_calls
        spk_calls += 1
        return real_spk(path)

    def spy_raw_open(*args, **kwargs):
        nonlocal raw_opens
        raw_opens += 1
        return real_raw_open(*args, **kwargs)

    def spy_win_open(*args, **kwargs):
        nonlocal win_opens
        win_opens += 1
        return real_win_open(*args, **kwargs)

    with (
        patch.object(mono_downmix, "wav_speakers", spy_spk),
        patch.object(windowed_raw_rms, "open_wav", spy_raw_open),
        patch.object(windowed_rms, "open_wav", spy_win_open),
    ):
        applied = approve_edits(project, ids, defaults=defaults)

    assert applied == 15
    assert spk_calls <= 4
    assert raw_opens <= 4
    assert win_opens <= 64

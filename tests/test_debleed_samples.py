"""Chunked sample storage and streaming overlap-add for de-bleed (#6501)."""

from __future__ import annotations

import wave
from functools import partial
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import debleed_audio_io
from podcast_mcp.engines.debleed_audio_io import (
    extract_attenuated_spans,
    max_abs_change,
    write_pcm16_mono_wav,
)
from podcast_mcp.engines.debleed_envelope import apply_windowed_blocks
from podcast_mcp.engines.debleed_samples import SampleView, copy_float32, in_memory, iter_spans

_BLOCK_LEN = 100
_NUM_GUARD = 1e-12


def _reference_windowed_blocks(tracks, block_len, block_fn):
    """Full-length accumulation, as ``apply_windowed_blocks`` did before it streamed."""
    ids = list(tracks)
    total = min(arr.size for arr in tracks.values())
    hop = max(1, block_len // 2)
    starts = list(range(0, max(1, total - block_len + 1), hop))
    if starts[-1] + block_len < total:
        starts.append(max(0, total - block_len))
    accum = {tid: np.zeros(total, dtype=np.float64) for tid in ids}
    weight_sum = np.zeros(total, dtype=np.float64)
    for idx, start in enumerate(starts):
        end = min(total, start + block_len)
        seg = end - start
        proc = block_fn({tid: np.asarray(tracks[tid][start:end], dtype=np.float32) for tid in ids})
        win = np.hanning(seg + 2)[1:-1].astype(np.float64)
        if idx == 0:
            win[: seg // 2] = 1.0
        if idx == len(starts) - 1:
            win[seg // 2 :] = 1.0
        weight_sum[start:end] += win
        for tid in ids:
            accum[tid][start:end] += np.asarray(proc[tid][:seg], dtype=np.float64) * win
    valid = weight_sum > _NUM_GUARD
    out = {}
    for tid in ids:
        arr = accum[tid]
        arr[valid] /= weight_sum[valid]
        out[tid] = arr.astype(np.float32)
    return out


def _block_fn(blocks):
    def run(sub):
        blocks.append(next(iter(sub.values())).size)
        return {
            tid: np.tanh(3.0 * arr) * np.float32(0.7) + np.float32(0.01) for tid, arr in sub.items()
        }

    return run


def _last_overlap(total: int) -> int:
    hop = _BLOCK_LEN // 2
    starts = list(range(0, max(1, total - _BLOCK_LEN + 1), hop))
    if starts[-1] + _BLOCK_LEN < total:
        starts.append(total - _BLOCK_LEN)
    return starts[-2] + _BLOCK_LEN - starts[-1]


def test_windowed_blocks_match_full_accumulation_for_every_final_block_overlap() -> None:
    rng = np.random.default_rng(3)
    overlaps = set()
    for total in range(126, 420):
        tracks = {
            "a": rng.standard_normal(total).astype(np.float32),
            "b": rng.standard_normal(total).astype(np.float32),
        }
        got = apply_windowed_blocks(tracks, 100, partial(map, _block_fn([])), block_sec=1.0)
        want = _reference_windowed_blocks(tracks, _BLOCK_LEN, _block_fn([]))
        for tid in tracks:
            np.testing.assert_array_equal(got[tid], want[tid])
        overlaps.add(_last_overlap(total))
    assert {_BLOCK_LEN // 2, _BLOCK_LEN - 1} <= overlaps


def test_windowed_blocks_write_through_allocate_and_keep_block_order() -> None:
    total = 333
    tracks = {"a": np.linspace(-1, 1, total, dtype=np.float32)}
    allocated: list[tuple[int, object]] = []

    def allocate(size, dtype):
        allocated.append((size, dtype))
        return in_memory(size, dtype)

    blocks: list[int] = []
    got = apply_windowed_blocks(
        tracks, 100, partial(map, _block_fn(blocks)), block_sec=1.0, allocate=allocate
    )
    assert allocated == [(total, np.float32)]
    assert got["a"].shape == (total,)
    assert blocks and all(size <= _BLOCK_LEN for size in blocks)


def test_windowed_blocks_short_tracks_run_one_block() -> None:
    tracks = {"a": np.ones(120, np.float32), "b": np.ones(150, np.float32)}
    blocks: list[int] = []
    got = apply_windowed_blocks(tracks, 100, partial(map, _block_fn(blocks)), block_sec=1.0)
    assert blocks == [120]
    assert got["a"].dtype == np.float32 and got["a"].size == 120


def test_sample_view_zero_pads_outside_base_and_refuses_array_conversion() -> None:
    base = np.arange(1, 11, dtype=np.float32)
    lead = SampleView(base, -3, 16)
    np.testing.assert_array_equal(lead[:], [0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 0, 0, 0])
    np.testing.assert_array_equal(lead[2:6], [0, 1, 2, 3])
    np.testing.assert_array_equal(SampleView(base, 4, 4)[:], [5, 6, 7, 8])
    assert lead[20:30].size == 0
    with pytest.raises(TypeError):
        np.asarray(lead)


def test_iter_spans_tiles_the_range() -> None:
    assert list(iter_spans(10, 4)) == [(0, 4), (4, 8), (8, 10)]
    assert list(iter_spans(0, 4)) == []


def test_copy_float32_goes_through_allocate_in_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("podcast_mcp.engines.debleed_samples.COPY_CHUNK", 7)
    src = np.arange(30, dtype=np.float64)
    out = copy_float32(src, in_memory)
    assert out.dtype == np.float32
    np.testing.assert_array_equal(out, src.astype(np.float32))


@pytest.mark.parametrize("size", [1, 959, 960, 4801, 10_001])
def test_pcm16_writer_bytes_do_not_depend_on_chunk_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    samples = np.random.default_rng(size).uniform(-1.3, 1.3, size).astype(np.float32)
    expected = np.round(np.clip(samples.astype(np.float64), -1, 1) * 32767.0).astype("<i2")
    monkeypatch.setattr(debleed_audio_io, "_CHUNK_SAMPLES", 977)
    write_pcm16_mono_wav(tmp_path / "chunked.wav", samples, 48000)
    monkeypatch.setattr(debleed_audio_io, "_CHUNK_SAMPLES", 1 << 20)
    write_pcm16_mono_wav(tmp_path / "whole.wav", samples, 48000)
    assert (tmp_path / "chunked.wav").read_bytes() == (tmp_path / "whole.wav").read_bytes()
    with wave.open(str(tmp_path / "chunked.wav")) as wf:
        assert wf.getframerate() == 48000 and wf.getnframes() == size
        np.testing.assert_array_equal(np.frombuffer(wf.readframes(size), "<i2"), expected)


def test_max_abs_change_counts_nan_and_ignores_identical_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(debleed_audio_io, "_CHUNK_SAMPLES", 5)
    raw = np.linspace(-1, 1, 23, dtype=np.float32)
    assert max_abs_change(raw, raw.copy()) == 0.0
    shifted = raw.copy()
    shifted[17] += 0.25
    assert max_abs_change(raw, shifted) == pytest.approx(0.25)
    shifted[3] = np.nan
    assert np.isnan(max_abs_change(raw, shifted))
    assert max_abs_change(raw[:0], raw[:0]) == 0.0


def test_attenuated_spans_do_not_depend_on_chunk_size(monkeypatch: pytest.MonkeyPatch) -> None:
    sr = 8000
    rng = np.random.default_rng(11)
    raw = (rng.standard_normal(sr * 20) * 0.1).astype(np.float32)
    processed = raw.copy()
    for a, b in ((2.0, 4.1), (4.2, 5.0), (9.0, 9.5), (12.0, 15.0)):
        processed[round(a * sr) : round(b * sr)] *= 0.05
    processed = processed[: raw.size - 37]
    monkeypatch.setattr(debleed_audio_io, "_CHUNK_SAMPLES", 1 << 20)
    whole = extract_attenuated_spans(raw, processed, sr)
    monkeypatch.setattr(debleed_audio_io, "_CHUNK_SAMPLES", 1000)
    assert extract_attenuated_spans(raw, processed, sr) == whole
    assert len(whole[0]) == 3


def test_unchanged_track_leaves_no_wav_and_changed_track_writes_through_a_view(
    tmp_path: Path,
) -> None:
    from podcast_mcp.engines.debleed_pipeline import _write_debleed_outputs
    from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole

    project = EpisodeProject.create("ep", str(tmp_path))
    tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"{tid}.wav", duration_sec=2.0, sample_rate=8000, channels=1),
        )
        for tid in ("same", "cut")
    ]
    raw = (np.random.default_rng(5).standard_normal(16000) * 0.1).astype(np.float32)
    lead = 400
    aligned_same = np.concatenate([np.zeros(lead, np.float32), raw])
    aligned_cut = aligned_same.copy()
    aligned_cut[lead + 4000 : lead + 9000] *= 0.05
    written = _write_debleed_outputs(
        project,
        [(t, tmp_path / f"{t.id}.wav") for t in tracks],
        {"same": raw, "cut": raw},
        {"same": aligned_same, "cut": aligned_cut},
        {"same": lead, "cut": lead},
        {"same": "a" * 64, "cut": "b" * 64},
        "c" * 64,
        "spectral_only",
        8000,
    )
    assert written["same"] is None
    assert sorted(p.name for p in (project.artifacts_dir() / "debleed").glob("*.wav")) == [
        f"cut_{'c' * 16}.wav"
    ]
    assert written["cut"] is not None and written["cut"].spans

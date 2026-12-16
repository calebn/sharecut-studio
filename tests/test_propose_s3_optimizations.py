"""Unit tests for #2364 Slice 3 exact-parity DSP, spectral, edge, and WAV decode optimizations."""

from __future__ import annotations

import math
import struct
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import transcript_cuts
from podcast_mcp.edits.inaudible_cuts import (
    InaudibleCutConfig,
    _rms_db_hops,
    _score_all_samples,
    _score_samples,
)
from podcast_mcp.edits.join_continuity import (
    JoinContinuityConfig,
    _worst_placement,
    score_splice_samples,
)
from podcast_mcp.edits.join_cost_spectral import (
    lpc_burg,
    lpc_to_lsf,
    measure_splice_side_features,
    side_floor_db,
)
from podcast_mcp.edits.peer_copy_lag import PeerCopyLags
from podcast_mcp.edits.tighten.propose import propose_tighten_edits
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg import runtime as ffmpeg_runtime
from podcast_mcp.engines.ffmpeg.decode import _decode_native_mono_pcm16_wav
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.dsp import linear_rms, rms_db
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import project_state_lock
from podcast_mcp.util.wav import pcm_wav_header


def _ref_lpc_burg(x: np.ndarray, order: int) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    if n <= order + 2:
        return np.zeros(order, dtype=np.float64)
    f = x.copy()
    b = x.copy()
    a = np.zeros(order, dtype=np.float64)
    for m in range(order):
        num = -2.0 * float(np.dot(f[m + 1 :], b[m : n - 1]))
        den = float(np.dot(f[m + 1 :], f[m + 1 :]) + np.dot(b[m : n - 1], b[m : n - 1]))
        if den <= 1e-20:
            break
        k = num / den
        a_prev = a[:m].copy()
        a[m] = k
        if m > 0:
            a[:m] = a_prev + k * a_prev[::-1]
        f_new = f[m + 1 :] + k * b[m : n - 1]
        b_new = b[m : n - 1] + k * f[m + 1 :]
        f = np.concatenate([f[: m + 1], f_new])
        b = np.concatenate([b[:m], b_new, b[n - 1 :]])
    return a


def _ref_lpc_to_lsf(a: np.ndarray) -> np.ndarray:
    p = a.size
    aa = np.concatenate([[1.0], a])
    p_poly = np.zeros(p + 2, dtype=np.float64)
    q_poly = np.zeros(p + 2, dtype=np.float64)
    for i in range(p + 1):
        p_poly[i] += aa[i]
        p_poly[p + 1 - i] += aa[i]
        q_poly[i] += aa[i]
        q_poly[p + 1 - i] -= aa[i]
    w = np.linspace(0, np.pi, 512, endpoint=False)
    z = np.exp(1j * w)
    rot = np.exp(-0.5j * (p + 1) * w)
    pz = np.real(np.polyval(p_poly[::-1], z) * rot)
    qz = np.imag(np.polyval(q_poly[::-1], z) * rot)
    qz[0] = 0.0  # Q's trivial root at w = 0 is never an LSF (#1449)
    lsfs: list[float] = []
    for arr in (pz, qz):
        for i in range(len(arr) - 1):
            if arr[i] == 0:
                lsfs.append(float(w[i]))
            elif arr[i] * arr[i + 1] < 0:
                t = arr[i] / (arr[i] - arr[i + 1])
                lsfs.append(float(w[i] + t * (w[i + 1] - w[i])))
    lsfs = sorted({round(x, 8) for x in lsfs if 0 < x < np.pi})
    out = np.zeros(p, dtype=np.float64)
    take = lsfs[:p]
    out[: len(take)] = take
    if len(take) < p:
        fill = np.linspace(0.1, np.pi - 0.1, p)
        out[len(take) :] = fill[len(take) :]
    return out


def _ref_floor_db(x: np.ndarray, sample_rate: int) -> float:
    hop = max(1, int(0.01 * sample_rate))
    vals = [linear_rms(x[i : i + hop], epsilon=1e-20) for i in range(0, max(0, x.size - hop), hop)]
    if not vals:
        return rms_db(x)
    return 20.0 * float(np.log10(float(np.percentile(vals, 10)) + 1e-20))


def test_lpc_burg_and_lpc_to_lsf_match_reference_bit_for_bit() -> None:
    rng = np.random.default_rng(101)
    t = np.arange(400) / 16_000
    signals = [
        np.zeros(400),
        np.zeros(18),
        rng.standard_normal(400) * 0.1,
        0.2 * np.sin(2 * np.pi * 180 * t) + 0.05 * np.sin(2 * np.pi * 540 * t),
        np.concatenate([np.zeros(200), np.array([1.0]), np.zeros(199)]),
    ]
    for sig in signals:
        got_a = lpc_burg(sig, 16)
        ref_a = _ref_lpc_burg(sig, 16)
        np.testing.assert_array_equal(got_a, ref_a)
        np.testing.assert_array_equal(lpc_to_lsf(got_a), _ref_lpc_to_lsf(ref_a))


@pytest.mark.parametrize("size", [10, 160, 161, 320, 640, 720, 900])
def test_side_floor_db_matches_reference(size: int) -> None:
    rng = np.random.default_rng(size)
    x = (rng.standard_normal(size) * 0.05).astype(np.float32)
    assert side_floor_db(x, 16_000) == _ref_floor_db(x, 16_000)


def test_score_splice_samples_precomputed_sides_match_direct_call() -> None:
    rng = np.random.default_rng(202)
    sr = 16_000
    t = np.arange(900) / sr
    cfg = JoinContinuityConfig(calibrate=False, sample_rate=sr, side_sec=0.045)
    pairs = [
        (np.zeros(720, dtype=np.float32), np.zeros(720, dtype=np.float32)),
        (
            (0.2 * np.sin(2 * np.pi * 220 * t[:720])).astype(np.float32),
            (0.2 * np.sin(2 * np.pi * 220 * t[:720]) + 0.01 * rng.standard_normal(720)).astype(
                np.float32
            ),
        ),
        (
            (rng.standard_normal(300) * 0.1).astype(np.float32),
            (rng.standard_normal(720) * 0.25).astype(np.float32),
        ),
        (
            np.concatenate([np.zeros(400), np.array([0.8]), np.zeros(319)]).astype(np.float32),
            (rng.standard_normal(500) * 0.02).astype(np.float32),
        ),
    ]
    for left, right in pairs:
        direct_risk, direct_hits = score_splice_samples(left, right, sample_rate=sr, config=cfg)
        sides = (
            measure_splice_side_features(left, sample_rate=sr, from_end=True),
            measure_splice_side_features(right, sample_rate=sr, from_end=False),
        )
        cached_risk, cached_hits = score_splice_samples(
            left, right, sample_rate=sr, config=cfg, _splice_sides=sides
        )
        assert cached_risk == direct_risk
        assert cached_hits == direct_hits


def test_worst_placement_matches_unshared_scoring() -> None:
    rng = np.random.default_rng(303)
    sr = 16_000
    t = np.arange(sr) / sr
    samples = (0.15 * np.sin(2 * np.pi * 210 * t) + 0.03 * rng.standard_normal(sr)).astype(
        np.float32
    )
    cfg = JoinContinuityConfig(calibrate=False, sample_rate=sr, edge_tolerance_ms=3.0)
    worst = _worst_placement(samples, sr, 4000, 9000, cfg, inaudible=False)
    tol = round(cfg.edge_tolerance_ms * sr / 1000.0)
    side = max(8, int(cfg.side_sec * sr))
    best_risk = -1.0
    best_shift = (0, 0)
    for dl in (0, -tol, tol):
        for dr in (0, -tol, tol):
            left = samples[max(0, 4000 + dl - side) : 4000 + dl]
            right = samples[9000 + dr : 9000 + dr + side]
            risk, _ = score_splice_samples(left, right, sample_rate=sr, config=cfg)
            if risk > best_risk:
                best_risk = risk
                best_shift = (dl, dr)
    assert worst.risk == best_risk
    assert (worst.left_shift, worst.right_shift) == best_shift


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("size", [0, 1, 2, 8, 16, 31, 32, 33, 64, 1280])
def test_score_all_samples_matches_scalar_loop_bit_for_bit(
    dtype: type[np.floating], size: int
) -> None:
    rng = np.random.default_rng(404 + size)
    cfg = InaudibleCutConfig()
    samples = (rng.standard_normal(size) * 0.2).astype(dtype)
    if size >= 10:
        samples[0] = 0.0
        samples[size // 2] = 0.0
        samples[-1] = 0.0
    expected = [_score_samples(samples, i, cfg) for i in range(size)]
    assert _score_all_samples(samples, cfg).tolist() == expected


def test_rms_db_hops_matches_scalar_loop() -> None:
    rng = np.random.default_rng(505)
    sr = 16_000
    samples = (rng.standard_normal(500) * 0.1).astype(np.float32)
    hop = int(sr * 10 / 1000.0)
    expected = [
        (
            i / sr,
            20.0
            * math.log10(
                float(np.sqrt(np.mean(samples[i : i + hop].astype(np.float64) ** 2)) + 1e-12)
            ),
        )
        for i in range(0, max(0, samples.size - hop + 1), hop)
    ]
    assert _rms_db_hops(samples, sr, hop_ms=10) == expected
    assert _rms_db_hops(samples[:10], sr, hop_ms=10) == []


def test_decode_full_f32_native_pcm16_wav_is_zero_ulp_vs_ffmpeg(tmp_path: Path) -> None:
    engine = FFmpegEngine()
    all_i16 = np.arange(-32768, 32768, dtype="<i2")
    wav_all = tmp_path / "all_i16.wav"
    wav_all.write_bytes(pcm_wav_header(all_i16.nbytes, 16_000) + all_i16.tobytes())

    odd = np.array([-32768, -1, 0, 1, 32767], dtype="<i2")
    junk = b"JUNK" + struct.pack("<I", 4) + b"\x00\x00\x00\x00"
    fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16_000, 32_000, 2, 16)
    data = b"data" + struct.pack("<I", odd.nbytes) + odd.tobytes()
    body = b"WAVE" + junk + fmt + data
    wav_junk = tmp_path / "extra_chunk.wav"
    wav_junk.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)

    for wav_path in (wav_all, wav_junk):
        with patch.object(ffmpeg_runtime, "run", side_effect=AssertionError("must use native WAV")):
            native = engine.decode_full_f32(wav_path, sample_rate=16_000, layout=["-ac", "1"])
        assert not native.flags.writeable
        # Compare against pinned ffmpeg f32le using a non-fast-path filter no-op (anull)
        via_ffmpeg = engine.decode_full_f32(wav_path, sample_rate=16_000, layout=["-af", "anull"])
        np.testing.assert_array_equal(native, via_ffmpeg)


def test_decode_full_f32_falls_back_to_ffmpeg_for_non_native_or_corrupt_wav(
    tmp_path: Path,
) -> None:
    engine = FFmpegEngine()
    mono = np.arange(-100, 100, dtype="<i2")
    # 1. Resampled WAV (48k requested as 16k) must use ffmpeg
    wav_48k = tmp_path / "mono_48k.wav"
    wav_48k.write_bytes(pcm_wav_header(mono.nbytes, 48_000) + mono.tobytes())
    real_run = ffmpeg_runtime.run
    with patch.object(ffmpeg_runtime, "run", wraps=real_run) as run_mock:
        resampled = engine.decode_full_f32(wav_48k, sample_rate=16_000, layout=["-ac", "1"])
    assert run_mock.call_count == 1
    assert resampled.size > 0

    # 2. Stereo WAV must use ffmpeg
    stereo = np.repeat(mono, 2)
    wav_stereo = tmp_path / "stereo_16k.wav"
    wav_stereo.write_bytes(pcm_wav_header(stereo.nbytes, 16_000, channels=2) + stereo.tobytes())
    with patch.object(ffmpeg_runtime, "run", wraps=real_run) as run_mock:
        downmixed = engine.decode_full_f32(wav_stereo, sample_rate=16_000, layout=["-ac", "1"])
    assert run_mock.call_count == 1
    assert downmixed.size == mono.size

    # 3. Corrupt WAV falls back to ffmpeg (which fails with CalledProcessError)
    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"RIFF\x10\x00\x00\x00WAVEnot_valid")
    with (
        patch.object(ffmpeg_runtime, "run", wraps=real_run) as run_mock,
        pytest.raises(CalledProcessError),
    ):
        engine.decode_full_f32(corrupt, sample_rate=16_000, layout=["-ac", "1"])
    assert run_mock.call_count == 1

    # 4. cancel_check routes native-rate mono PCM16 WAV through cancellable ffmpeg popen
    wav_16k = tmp_path / "mono_16k.wav"
    wav_16k.write_bytes(pcm_wav_header(mono.nbytes, 16_000) + mono.tobytes())
    real_popen = ffmpeg_runtime.popen
    with (
        patch.object(ffmpeg_runtime, "popen", wraps=real_popen) as popen_mock,
        pytest.raises(CancelledProgress),
    ):
        engine.decode_full_f32(
            wav_16k, sample_rate=16_000, layout=["-ac", "1"], cancel_check=lambda: True
        )
    assert popen_mock.call_count == 0
    with patch.object(ffmpeg_runtime, "popen", wraps=real_popen) as popen_mock:
        decoded_cancellable = engine.decode_full_f32(
            wav_16k, sample_rate=16_000, layout=["-ac", "1"], cancel_check=lambda: False
        )
    assert popen_mock.call_count == 1
    np.testing.assert_array_equal(
        decoded_cancellable, mono.astype(np.float32) * np.float32(1.0 / 32768.0)
    )


def test_decode_full_f32_streaming_wav_header_falls_back_without_large_allocation(
    tmp_path: Path,
) -> None:
    engine = FFmpegEngine()
    mono = np.arange(-400, 400, dtype="<i2")
    streaming_header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        0xFFFFFFFF,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16_000,
        32_000,
        2,
        16,
        b"data",
        0xFFFFFFFF,
    )
    streamed = tmp_path / "streamed_pipe.wav"
    streamed.write_bytes(streaming_header + mono.tobytes())

    tracemalloc.start()
    try:
        direct = _decode_native_mono_pcm16_wav(streamed, 16_000)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert direct is None
    assert peak_bytes < 1_000_000

    real_run = ffmpeg_runtime.run
    with patch.object(ffmpeg_runtime, "run", wraps=real_run) as run_mock:
        decoded = engine.decode_full_f32(streamed, sample_rate=16_000, layout=["-ac", "1"])
    assert run_mock.call_count == 1
    np.testing.assert_array_equal(decoded, mono.astype(np.float32) * np.float32(1.0 / 32768.0))


def _mini_project(tmp_path: Path) -> EpisodeProject:
    ws = tmp_path / "ws"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    rng = np.random.default_rng(77)
    pcm = (rng.standard_normal(16_000 * 10) * 40.0).astype("<i2")
    wav_bytes = pcm_wav_header(pcm.nbytes, 16_000) + pcm.tobytes()
    (raw / "host.wav").write_bytes(wav_bytes)
    proj = EpisodeProject.create("s3-test", str(ws))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    proj.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.5, end=0.9),
                TranscriptWord(text="um", start=1.2, end=1.45),
                TranscriptWord(text="world", start=1.7, end=2.1),
            ],
        )
    ]
    proj.timeline.duration_sec = 10.0
    return proj


def test_propose_tighten_edits_preserves_project_decisions_on_coalesce_exception(
    tmp_path: Path,
) -> None:
    proj = _mini_project(tmp_path)
    existing = EditDecision(
        id="manual-1",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=5.0,
        end=5.4,
        reason="nl:manual",
        applied=False,
        review_required=True,
    )
    proj.edit_decisions = [existing]
    snapshot_before = [e.model_dump() for e in proj.edit_decisions]

    with (
        patch.object(transcript_cuts, "coalesce_edits", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError, match="boom"),
    ):
        propose_tighten_edits(proj, load_defaults(), replace_existing=True)

    assert [e.model_dump() for e in proj.edit_decisions] == snapshot_before
    assert proj.edit_decisions[0] is existing


def test_peer_copy_lags_is_lazy_and_safe_under_project_lock(tmp_path: Path) -> None:
    proj = _mini_project(tmp_path)
    with patch("podcast_mcp.edits.peer_copy_lag.build_reconciliation_caches") as build:
        lags = PeerCopyLags(proj)
        build.assert_not_called()

        fake_caches = TrackRmsCacheSet({})
        build.return_value = fake_caches
        with ThreadPoolExecutor(max_workers=2) as pool, project_state_lock(proj):
            f1 = pool.submit(lags.sec, "host", "guest", defaults=load_defaults())
            f2 = pool.submit(lags.sec, "host", "guest", defaults=load_defaults())
            assert f1.result(timeout=10) == 0.0
            assert f2.result(timeout=10) == 0.0
        build.assert_called_once()
        assert build.call_args.kwargs["private_copy"] is True

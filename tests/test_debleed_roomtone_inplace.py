"""Room tone reads spans patched, windowed, and chunked frame curves are chunk-invariant (#6501)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from tests.test_debleed_candidates import _delayed, _phase_scramble_codec_copy, _room_noise
from tests.test_debleed_refinements import SR, _load_speech_pair

from podcast_mcp.engines.debleed_roomtone import (
    OffSpeakerRoomToneConfig,
    RoomToneTrack,
    WordTiming,
    _bed_window,
    apply_off_speaker_room_tone_replacement,
)
from podcast_mcp.engines.debleed_samples import SampleView
from podcast_mcp.engines.debleed_similarity import (
    _agc_uncorrelated_ratio,
    _fit_band_sums,
    _own_speech_prob,
    _wideband_envelope_corr,
)


def _old_tile_bed_segment(bed: np.ndarray, total_samples: int, fade_samples: int) -> np.ndarray:
    src = np.asarray(bed, dtype=np.float64).reshape(-1)
    if src.size == 0 or total_samples <= 0:
        return np.zeros(total_samples, dtype=np.float64)
    if src.size >= total_samples:
        return src[:total_samples].copy()
    if src.size <= max(2 * fade_samples, 32):
        return np.tile(src, math.ceil(total_samples / src.size))[:total_samples]

    step = src.size - fade_samples
    out = np.zeros(total_samples, dtype=np.float64)
    pos = 0
    tile_idx = 0
    while pos < total_samples:
        take = min(src.size, total_samples - pos)
        chunk = src[:take].copy()
        if tile_idx > 0 and fade_samples > 0:
            ov = min(fade_samples, take)
            fade_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, ov)))
            out[pos : pos + ov] = out[pos : pos + ov] * (1.0 - fade_in) + chunk[:ov] * fade_in
            if take > ov:
                out[pos + ov : pos + take] = chunk[ov:]
        else:
            out[pos : pos + take] = chunk
        pos += step
        tile_idx += 1
    return out


def _old_crossfade_replace(
    audio: np.ndarray, fill_buf: np.ndarray, start_idx: int, end_idx: int, fade_samples: int
) -> None:
    span_len = end_idx - start_idx
    if span_len <= 0:
        return
    fade = min(fade_samples, span_len // 3)
    if fade <= 0:
        audio[start_idx:end_idx] = fill_buf[:span_len]
        return
    ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fade)))
    audio[start_idx : start_idx + fade] = (
        audio[start_idx : start_idx + fade] * (1.0 - ramp) + fill_buf[:fade] * ramp
    )
    if span_len > 2 * fade:
        audio[start_idx + fade : end_idx - fade] = fill_buf[fade : span_len - fade]
    audio[end_idx - fade : end_idx] = (
        fill_buf[span_len - fade : span_len] * (1.0 - ramp) + audio[end_idx - fade : end_idx] * ramp
    )


def test_bed_window_equals_the_old_tiler_on_random_sizes_and_cuts() -> None:
    rng = np.random.default_rng(11)
    for _ in range(600):
        fade = int(rng.choice([0, 1, 2, 5, 17, 40]))
        size = int(rng.integers(1, 400))
        total = int(rng.integers(1, 1500))
        bed = rng.standard_normal(size).astype(np.float32)
        whole = _old_tile_bed_segment(bed, total, fade)
        assert np.array_equal(_bed_window(bed, total, fade, 0, total), whole)
        lo = int(rng.integers(0, total))
        hi = int(rng.integers(lo, total + 1))
        assert np.array_equal(_bed_window(bed, total, fade, lo, hi), whole[lo:hi])


def test_bed_window_covers_a_last_tile_shorter_than_the_fade() -> None:
    fade, size = 40, 100
    step = size - fade
    for short in (1, 7, 39, 40, 41):
        total = 3 * step + short
        bed = np.random.default_rng(short).standard_normal(size).astype(np.float32)
        whole = _old_tile_bed_segment(bed, total, fade)
        for cut in (1, 13, 64):
            pieces = [
                _bed_window(bed, total, fade, lo, min(total, lo + cut))
                for lo in range(0, total, cut)
            ]
            assert np.array_equal(np.concatenate(pieces), whole)


def test_bed_window_never_writes_to_its_bed() -> None:
    bed = np.random.default_rng(1).standard_normal(200)
    before = bed.copy()
    for total in (100, 150, 900):
        _bed_window(bed, total, 30, 0, total)
    assert np.array_equal(bed, before)


@pytest.mark.parametrize("fill_from", ["bed", "silence", "self"])
def test_room_tone_track_equals_the_old_in_place_fill_under_any_slicing(fill_from: str) -> None:
    rng = np.random.default_rng(len(fill_from))
    for _ in range(150):
        n = int(rng.integers(200, 1500))
        audio = rng.standard_normal(n).astype(np.float32)
        before = audio.copy()
        fade = int(rng.choice([1, 8, 40]))
        cuts = sorted(int(x) for x in rng.integers(0, n, size=3))
        short = min(n, cuts[2] + int(rng.integers(1, 3 * fade + 1)))
        ranges = [(cuts[0], cuts[1]), (cuts[1], cuts[2]), (cuts[2], short)]
        ranges = tuple((lo, hi) for lo, hi in ranges if hi > lo)
        if fill_from == "silence":
            bed = None
        elif fill_from == "self":
            start = int(rng.integers(0, n - 50))
            bed = SampleView(audio, start, int(rng.integers(1, 50)))
        else:
            bed = rng.standard_normal(int(rng.integers(1, 200))).astype(np.float32)
        expected = before.copy()
        for lo, hi in ranges:
            fill = (
                np.zeros(hi - lo)
                if bed is None
                else _old_tile_bed_segment(bed[0 : bed.size], hi - lo, fade)
            )
            _old_crossfade_replace(expected, fill, lo, hi, fade)

        track = RoomToneTrack(audio, ranges, bed, fade)
        assert track.size == n
        assert np.array_equal(track[0:n], expected)
        for _ in range(8):
            lo, hi = sorted(int(x) for x in rng.integers(0, n + 1, size=2))
            assert np.array_equal(track[lo:hi], expected[lo:hi])
        step = int(rng.integers(1, 97))
        pieces = [track[i : i + step] for i in range(0, n, step)]
        assert np.array_equal(np.concatenate(pieces), expected)
        assert track[0:n].dtype == np.float32
        assert np.array_equal(audio, before)
    with pytest.raises(TypeError, match="read by slice"):
        np.asarray(track)


def _own_bands(n: int, seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    p_band = np.abs(rng.standard_normal((n, 24))) * (rng.random((n, 1)) > 0.3)
    v_band = 0.4 * p_band + np.abs(rng.standard_normal((n, 24))) * 0.05
    band_corr = np.clip(rng.random(n) * 1.1, 0.0, 1.0)
    peer_active = rng.random(n) > 0.2
    return v_band, p_band, band_corr, peer_active


CHUNKS = (1, 7, 50, 333, 1000, 10**9)


def test_fit_band_sums_equal_one_masked_sum() -> None:
    v_band, p_band, band_corr, peer_active = _own_bands(5000, 3)
    fit = peer_active & (band_corr >= 0.65)
    expected = (
        np.sum(v_band[fit] * p_band[fit], axis=0),
        np.sum(p_band[fit] * p_band[fit], axis=0),
    )
    for chunk in CHUNKS:
        got = _fit_band_sums(v_band, p_band, fit, chunk)
        assert np.array_equal(got[0], expected[0])
        assert np.array_equal(got[1], expected[1])


def test_agc_uncorrelated_ratio_is_chunk_invariant() -> None:
    v_band, p_band, band_corr, peer_active = _own_bands(5003, 4)
    ref = _agc_uncorrelated_ratio(v_band, p_band, band_corr, peer_active, chunk_frames=10**9)
    assert 0.0 < float(np.mean(ref)) < 1.0
    for chunk in CHUNKS:
        got = _agc_uncorrelated_ratio(v_band, p_band, band_corr, peer_active, chunk_frames=chunk)
        assert np.array_equal(got, ref)


def test_wideband_envelope_corr_is_chunk_invariant() -> None:
    rng = np.random.default_rng(5)
    v_db = np.cumsum(rng.standard_normal(5009)) * 0.3
    p_db = 0.5 * v_db + rng.standard_normal(5009)
    ref = _wideband_envelope_corr(v_db, p_db, window_frames=27, chunk_frames=10**9)
    for chunk in CHUNKS:
        assert np.array_equal(
            _wideband_envelope_corr(v_db, p_db, window_frames=27, chunk_frames=chunk), ref
        )


@pytest.mark.parametrize("with_uncorr", [False, True])
def test_own_speech_prob_is_chunk_invariant(with_uncorr: bool) -> None:
    v_band, p_band, band_corr, peer_active = _own_bands(5011, 6)
    uncorr = (
        _agc_uncorrelated_ratio(v_band, p_band, band_corr, peer_active) if with_uncorr else None
    )
    ref = _own_speech_prob(
        v_band, p_band, band_corr, peer_active, 0.005, uncorr_ratio=uncorr, chunk_frames=10**9
    )
    assert float(np.max(ref)) > 0.0
    for chunk in CHUNKS:
        got = _own_speech_prob(
            v_band, p_band, band_corr, peer_active, 0.005, uncorr_ratio=uncorr, chunk_frames=chunk
        )
        assert np.array_equal(got, ref)


def _bleed_scene() -> tuple[dict[str, np.ndarray], dict[str, list[WordTiming]], np.ndarray]:
    ref_utt, gst_utt = _load_speech_pair()
    n = round(16.0 * SR)
    peer = np.zeros(n, dtype=np.float32)
    peer[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    peer[round(6.0 * SR) : round(6.0 * SR) + round(3.0 * SR)] += ref_utt[: round(3.0 * SR)]
    own = np.zeros(n, dtype=np.float32)
    own[round(10.0 * SR) : round(10.0 * SR) + round(4.5 * SR)] += gst_utt[: round(4.5 * SR)]
    bleed = _delayed(
        _phase_scramble_codec_copy(peer, SR, rolloff_hz=4500.0, seed=306), 4.0, -10.0, SR
    )
    tracks = {
        "peer": (peer + _room_noise(n, rms=0.0015, seed=307)).astype(np.float32),
        "victim": (own + _room_noise(n, rms=0.0018, seed=305) + bleed).astype(np.float32),
    }
    words = {
        "peer": [WordTiming(0.6 + 0.4 * k, 0.95 + 0.4 * k) for k in range(20)],
        "victim": [WordTiming(10.1, 14.3)],
    }
    return tracks, words, _room_noise(round(1.0 * SR), rms=0.0018, seed=304)


def _read(tracks: dict) -> dict[str, np.ndarray]:
    return {tid: t[0 : t.size] for tid, t in tracks.items()}


def test_replacement_leaves_its_input_and_plans_from_the_unedited_audio() -> None:
    tracks, words, bed = _bleed_scene()
    before = {tid: arr.copy() for tid, arr in tracks.items()}
    cfg = OffSpeakerRoomToneConfig(min_span_sec=1.5)
    replaced, spans = apply_off_speaker_room_tone_replacement(
        tracks, words, SR, raw_tracks=before, room_tone_beds={"victim": bed}, config=cfg
    )
    out = _read(replaced)
    assert spans
    assert not np.array_equal(out["victim"], before["victim"])
    assert np.array_equal(out["peer"], before["peer"])
    for tid in tracks:
        assert np.array_equal(tracks[tid], before[tid])

    aliased, aliased_spans = apply_off_speaker_room_tone_replacement(
        tracks, words, SR, room_tone_beds={"victim": bed}, config=cfg
    )
    assert aliased_spans == spans
    for tid in tracks:
        assert np.array_equal(_read(aliased)[tid], out[tid])


def test_replacement_reads_its_own_bed_from_the_track_without_corrupting_it() -> None:
    tracks, words, _ = _bleed_scene()
    cfg = OffSpeakerRoomToneConfig(min_span_sec=1.5)
    replaced, spans = apply_off_speaker_room_tone_replacement(tracks, words, SR, config=cfg)
    out = _read(replaced)
    assert spans
    assert {s.mode for s in spans} == {"room_tone"}
    for s in spans:
        sl = slice(round((s.start_sec + 0.1) * SR), round((s.end_sec - 0.1) * SR))
        assert np.all(np.isfinite(out["victim"][sl]))
        assert float(np.sqrt(np.mean(out["victim"][sl] ** 2))) < 0.006

"""Parity and edge-case tests for #7444 sound_window, session_air, voicing, dsp, peer_copy_lag, and acoustic_gap speedups."""

from __future__ import annotations

import threading
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.edits import acoustic_gap, peer_copy_lag, sound_window
from podcast_mcp.edits.room_model import (
    least_spread,
    local_spread,
    read_unwatched_room,
    smoothed,
)
from podcast_mcp.edits.session_air import (
    GeometricPause,
    MeasuredPause,
    PauseActivity,
    PauseAirSkip,
    SessionAir,
    SessionSound,
)
from podcast_mcp.edits.sound_window import (
    BLOCKS,
    FLOOR_HOP_FRAMES,
    LEVEL_UNITS_PER_DB,
    BandStats,
    DenseLevels,
    WindowLines,
    _dense_smoothed,
    _running_floor,
    read_window,
    sounds_near,
    window_sounds,
)
from podcast_mcp.engines.lane_window import primary_media
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, speech_level_db
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    LOW_BAND,
    SPEECH_BAND,
    BandShape,
    band_filters,
    bool_runs,
    bridge_short_dips,
    frame_db_stream,
    frame_peak_db,
    frame_rms_db,
    linear_rms,
    next_fast_len,
)
from podcast_mcp.util.voicing import (
    _is_low_tonal_hum,
    yin_batch_frames,
    yin_frame,
    yin_pitch_probes,
    yin_voiced_enough,
    yin_voicing_probes,
)

RATE = 16_000


def _ref_read(dense: DenseLevels, band: BandShape, start: int, points: int) -> np.ndarray:
    positions = start + np.arange(points) * dense.step
    positions = positions[(positions >= 0) & (positions < dense.count)]
    out = np.empty(positions.size, dtype=np.float64)
    indices = positions // dense._block
    phase = start % dense.step
    for index in np.unique(indices):
        key = (dense._id, band, int(index) * dense.step + phase)
        block = BLOCKS.get(key)
        if block is None:
            block = dense._make(band, int(index), phase)
        chosen = indices == index
        base = int(index) * dense._block
        rank = (positions[chosen] - base - (phase - base) % dense.step) // dense.step
        out[chosen] = block[rank] / LEVEL_UNITS_PER_DB
    return out


def _ref_read_window(
    source: DenseLevels, origin: int, count: int, stats: BandStats, anchor: int = 0
) -> WindowLines | None:
    frame, step = source.frame, source.step
    per_frame = frame // step
    points = -(-count // step)
    context = 2 * per_frame
    margin = round(sound_window.LOCAL_ROOM_SEC / LEVEL_FRAME_SEC) * per_frame
    lead = min(context + margin, origin // step)
    levels = source.read(stats.band, origin - lead * step, lead + points + context + margin)
    if frame < 1 or levels.size < lead + points:
        return None
    every = _dense_smoothed(levels, per_frame)
    levels = levels[lead : lead + points]
    smooth = every[lead : lead + points]
    room = stats.room
    if stats.spread is None:
        return WindowLines(
            origin,
            frame,
            step,
            levels,
            smooth,
            np.full(points, room.line_db),
            np.full(points, room.reach_db),
            np.full(points, room.level_db),
            np.full(points, room.spread_db),
        )
    first = context if lead == context + margin else 0
    last = every.size - context if every.size == lead + points + context + margin else every.size
    floor = _running_floor(every[first:last], per_frame, (origin - anchor) // step - lead + first)[
        lead - first : lead - first + points
    ]
    flat = sound_window.lines_over(floor, stats.spread, room)
    return WindowLines(
        origin, frame, step, levels, smooth, flat.line, flat.reach, flat.level, flat.spread
    )


def _speech_signal(duration_sec: float, *, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    samples = rng.normal(0.0, 10 ** (-68 / 20), round(RATE * duration_sec)).astype(np.float32)
    t_arr = np.arange(round(0.45 * RATE)) / RATE
    tone = (0.12 * np.sin(2.0 * np.pi * 220.0 * t_arr)).astype(np.float32)
    quiet_tone = (10 ** (-60 / 20) * np.sin(2.0 * np.pi * 440.0 * t_arr[: RATE // 4])).astype(
        np.float32
    )
    for sec in range(2, int(duration_sec) - 2, 4):
        idx = sec * RATE
        samples[idx : idx + tone.size] += tone
        if sec % 8 == 2:
            samples[idx + RATE : idx + RATE + quiet_tone.size] += quiet_tone
    return samples


def _make_stats(samples: np.ndarray, *, spread_none: bool = False) -> BandStats:
    frame = round(RATE * LEVEL_FRAME_SEC)
    levels = (
        sound_window.frame_band_filtered_db(
            samples, RATE, frame, SPEECH_BAND, floor_db=DIGITAL_SILENCE_DB
        )
        if hasattr(sound_window, "frame_band_filtered_db")
        else None
    )
    assert levels is None
    from podcast_mcp.util.dsp import frame_band_filtered_db

    lv = frame_band_filtered_db(samples, RATE, frame, SPEECH_BAND, floor_db=DIGITAL_SILENCE_DB)
    sm = smoothed(lv)
    least = least_spread(RATE, SPEECH_BAND)
    sp = speech_level_db(lv)
    assert sp is not None
    read = read_unwatched_room(sm, least, sp)
    assert read is not None
    room = read[0]
    spread = None if spread_none else local_spread(sm, room, least)
    return BandStats(SPEECH_BAND, room, None, sp, least, lv, spread, False)


def test_dense_levels_read_matches_reference_across_edges() -> None:
    rng = np.random.default_rng(11)
    samples = _speech_signal(14.0, seed=11)
    dense = DenseLevels(samples, RATE, (SPEECH_BAND,))
    try:
        edge_cases = [
            (-500, 0),
            (-500, 100),
            (0, 1),
            (dense.count - 30, 50),
            (dense.count + 100, 40),
            (dense._block - dense.step * 3, 200),
            (dense._block * 2 + 7, dense._block // dense.step + 50),
        ]
        for start, points in edge_cases:
            np.testing.assert_array_equal(
                dense.read(SPEECH_BAND, start, points),
                _ref_read(dense, SPEECH_BAND, start, points),
            )
        for _ in range(150):
            start = int(rng.integers(-dense.step * 20, dense.count + dense.step * 20))
            points = int(rng.integers(0, dense._block // dense.step * 2))
            np.testing.assert_array_equal(
                dense.read(SPEECH_BAND, start, points),
                _ref_read(dense, SPEECH_BAND, start, points),
            )
    finally:
        dense.release()


def test_dense_levels_read_handles_non_divisible_block() -> None:
    samples = _speech_signal(2.0, seed=12)
    dense = DenseLevels(samples, RATE, (SPEECH_BAND,))
    dense._block = dense.step * 17 + 3
    try:
        for start in (0, 5, dense._block - 30, dense._block + 11):
            np.testing.assert_array_equal(
                dense.read(SPEECH_BAND, start, 60),
                _ref_read(dense, SPEECH_BAND, start, 60),
            )
    finally:
        dense.release()


def test_read_window_interior_cache_matches_uncached_reference_and_evicts() -> None:
    samples = _speech_signal(24.0, seed=13)
    stats = _make_stats(samples)
    stats_none = _make_stats(samples, spread_none=True)
    dense = DenseLevels(samples, RATE, (SPEECH_BAND,))
    dense._LINE_BLOCK_CACHE_LIMIT = 3
    rng = np.random.default_rng(14)
    try:
        # Check boundary, single-block interior, multi-block interior, spread=None, and custom anchors.
        queries = [
            (0, RATE, 0),
            (dense.step * 10, RATE, dense.anchor),
            (4 * RATE + 3, 2 * RATE, dense.anchor),
            (dense._block - 320, 900, dense.anchor),
            (dense._block - 320, 900, dense.anchor + FLOOR_HOP_FRAMES * 10 + 7),
            (int(dense.count - RATE * 2), RATE * 3, dense.anchor),
        ]
        for _ in range(60):
            origin = int(rng.integers(0, dense.count - RATE))
            count = int(rng.integers(dense.frame * 3, RATE * 6))
            anchor = int(rng.integers(0, RATE))
            queries.append((origin, count, anchor))

        for origin, count, anchor in queries:
            for st in (stats, stats_none):
                got = read_window(dense, origin, count, st, anchor)
                ref = _ref_read_window(dense, origin, count, st, anchor)
                if ref is None:
                    assert got is None
                else:
                    assert got is not None
                    np.testing.assert_array_equal(got.levels, ref.levels)
                    np.testing.assert_array_equal(got.smooth, ref.smooth)
                    hop = FLOOR_HOP_FRAMES * (dense.frame // dense.step)
                    if got.line.size > 2 * hop:
                        np.testing.assert_array_equal(got.line[hop:-hop], ref.line[hop:-hop])
                        np.testing.assert_array_equal(got.reach[hop:-hop], ref.reach[hop:-hop])
                        np.testing.assert_array_equal(got.level[hop:-hop], ref.level[hop:-hop])
                        np.testing.assert_array_equal(got.spread[hop:-hop], ref.spread[hop:-hop])
                    np.testing.assert_allclose(got.line, ref.line, atol=0.05)
                    np.testing.assert_allclose(got.reach, ref.reach, atol=0.05)
        for lo in (3.0, 5.8, 9.9, 14.2, 18.5):
            cached_sounds = sounds_near(dense, [stats], lo, lo + 0.8, dense.anchor)
            with patch.object(sound_window, "read_window", side_effect=_ref_read_window):
                ref_sounds = sounds_near(dense, [stats], lo, lo + 0.8, dense.anchor)
            assert cached_sounds == ref_sounds
        assert len(dense._line_blocks) <= 3
        dense.release()
        assert len(dense._line_blocks) == 0
    finally:
        dense.release()


def test_window_sounds_handles_below_line_and_sustained_only() -> None:
    n = 800
    step, frame = 16, 160
    levels = np.full(n, -56.0)
    line = np.full(n, -45.0)
    reach = np.full(n, -48.0)
    level = np.full(n, -55.0)
    spread = np.full(n, 1.0)

    quiet_win = WindowLines(1000, frame, step, levels, levels, line, reach, level, spread)
    assert window_sounds(quiet_win, RATE, -40.0) == []

    # Below reach/line (-48/-45) yet sustained well above level + 6 * spread (-49) for >1.5 s? Use 4000 pts (4s)
    n4 = 4000
    s_lv = np.full(n4, -48.5)
    s_win = WindowLines(
        1000,
        frame,
        step,
        s_lv,
        s_lv,
        np.full(n4, -45.0),
        np.full(n4, -48.0),
        np.full(n4, -55.0),
        np.full(n4, 0.5),
    )
    sustained = window_sounds(s_win, RATE, -40.0)
    assert len(sustained) == 1 and sustained[0].removable


def test_session_air_lane_overlapping_matches_bruteforce_and_exports() -> None:
    assert PauseAirSkip.NO_AIR.value == "no_air"
    assert SessionSound(0.0, 1.0, True).removable is True
    assert PauseActivity("host", None, None, 0.0, 1.0).track_id == "host"
    assert GeometricPause(()).activity == ()
    assert MeasuredPause(()).activity == ()

    project = EpisodeProject.create("lanes", "/tmp/ws")
    project.tracks.append(
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=200.0),
        )
    )
    # Non-contiguous clips producing non-monotonic tl_end gaps plus an extra clip.
    project.clips.extend(
        [
            Clip(id="c0", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
            Clip(id="c1", track_id="host", source_start=30.0, source_end=35.0, timeline_start=25.0),
            Clip(id="c2", track_id="host", source_start=50.0, source_end=60.0, timeline_start=40.0),
        ]
    )
    air = SessionAir(project)
    rng = np.random.default_rng(15)
    lane = air._lane("host")
    for _ in range(100):
        lo = float(rng.uniform(-5.0, 70.0))
        hi = lo + float(rng.uniform(0.01, 25.0))
        got = [pair[0] for pair in air._lane_overlapping("host", lo, hi)]
        ref = [pair[0] for pair in lane if pair[0].tl_start < hi and pair[0].tl_end > lo]
        assert got == ref
    assert air._origin_track(None) is None
    media = primary_media(project, project.track_by_id("host"))
    assert media is not None
    assert air._origin_track(media) == "host"
    assert air._origin_track(media) == "host"


def test_peer_copy_lags_caches_per_pair_under_concurrency() -> None:
    project = EpisodeProject.create("lags", "/tmp/ws")
    calls: list[str] = []

    class _FakeCaches:
        def path_lag_sec(self, source_track_id: str, bleed_track_id: str) -> float:
            calls.append(f"{source_track_id}->{bleed_track_id}")
            return 0.015 if source_track_id == "host" else 0.0

    build_count = 0

    def fake_build(*args: object, **kwargs: object) -> _FakeCaches:
        nonlocal build_count
        build_count += 1
        return _FakeCaches()

    lags = peer_copy_lag.PeerCopyLags(project)
    with patch.object(peer_copy_lag, "build_reconciliation_caches", side_effect=fake_build):
        barrier = threading.Barrier(4)
        results: list[float] = []
        lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            vals = [lags.sec("host", "guest", defaults={}) for _ in range(25)]
            vals += [lags.sec("guest", "host", defaults={}) for _ in range(25)]
            with lock:
                results.extend(vals)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    assert build_count == 1
    assert len(calls) == 2
    assert results.count(0.015) == 100
    assert results.count(0.0) == 100


def test_voicing_batch_and_acoustic_gap_match_per_frame_reference() -> None:
    t_arr = np.arange(round(0.4 * RATE)) / RATE
    speech_lo = (0.2 * np.sin(2.0 * np.pi * 110.0 * t_arr)).astype(np.float32)
    speech_hi = (0.2 * np.sin(2.0 * np.pi * 240.0 * t_arr)).astype(np.float32)
    hum_60 = (0.2 * np.sin(2.0 * np.pi * 60.0 * t_arr)).astype(np.float32)
    silence = np.zeros(round(0.4 * RATE), dtype=np.float32)
    # Rising onset to exercise louder-half reversal in yin_batch_frames.
    ramp = (speech_hi * np.linspace(0.01, 1.0, speech_hi.size, dtype=np.float32)).astype(np.float32)
    signal = np.concatenate([silence, speech_lo, hum_60, speech_hi, ramp, silence])

    for interior in (False, True):
        for reject_hum in (False, True):
            got = yin_pitch_probes(
                signal, RATE, interior=interior, reject_hum=reject_hum, min_rms=1e-4
            )
            frame_len = round(RATE * 0.06)
            hop_len = round(RATE * 0.01)
            for idx, (conf, f0) in enumerate(got):
                chunk = signal[idx * hop_len : idx * hop_len + frame_len]
                if linear_rms(chunk) < 1e-4:
                    assert (conf, f0) == (0.0, 0.0)
                    continue
                ref = yin_frame(chunk, RATE, interior=interior, reject_hum=reject_hum)
                if ref.voiced and ref.f0_hz is not None:
                    assert conf == pytest.approx(ref.confidence, abs=1e-12)
                    assert f0 == pytest.approx(ref.f0_hz, abs=1e-9)
                else:
                    assert (conf, f0) == (0.0, 0.0)

    # _is_low_tonal_hum early exit for >=145 Hz vs <145 Hz mains hum.
    hum_frame = hum_60[:960].astype(np.float64)
    hum_frame -= hum_frame.mean()
    assert _is_low_tonal_hum(hum_frame, RATE, 60.0) is True
    assert _is_low_tonal_hum(hum_frame, RATE, 145.0) is False
    assert _is_low_tonal_hum(hum_frame, RATE, 220.0) is False

    # yin_voiced_enough parity vs counting yin_voicing_probes across short & long spans.
    assert yin_voiced_enough(signal[:100], RATE, need=3, peak=0.55) is None
    assert yin_voiced_enough(silence, RATE, need=3, peak=0.55) is False
    for need in (1, 3, 12):
        probes = yin_voicing_probes(signal, RATE)
        expected = sum(p >= 0.55 for p in probes) >= need
        assert yin_voiced_enough(signal, RATE, need=need, peak=0.55) is expected

    # acoustic_gap._run_is_voiced parity vs per-frame reference loop.
    hop = round(RATE * 0.01)
    assert acoustic_gap._run_is_voiced(silence, RATE, 0, 35, hop) is False
    assert acoustic_gap._run_is_voiced(speech_hi, RATE, 0, 35, hop) is True
    mixed = np.concatenate([silence, speech_hi])
    assert acoustic_gap._run_is_voiced(mixed, RATE, 0, 70, hop) is (
        acoustic_gap._voiced(speech_hi[:960], RATE)
    )
    assert list(yin_batch_frames(np.empty((0, 960), dtype=np.float64), RATE)) == []


def test_dsp_bool_runs_stream_linear_rms_and_band_filters() -> None:
    patterns = [
        np.array([], dtype=bool),
        np.array([False, False, False]),
        np.array([True, True, True]),
        np.array([True]),
        np.array([False]),
        np.array([True, False, True, True]),
        np.array([False, True, False, True]),
        np.array([True, False, True, False]),
    ]
    for mask in patterns:
        expected = [
            (int(s), int(e))
            for s, e in zip(
                np.flatnonzero(
                    np.diff(np.concatenate(([False], mask, [False])).astype(np.int8)) == 1
                ),
                np.flatnonzero(
                    np.diff(np.concatenate(([False], mask, [False])).astype(np.int8)) == -1
                ),
                strict=True,
            )
        ]
        assert bool_runs(mask) == expected
    assert np.array_equal(bridge_short_dips(np.array([False, False]), 2), np.array([False, False]))
    assert np.array_equal(bridge_short_dips(np.array([True, True]), 2), np.array([True, True]))

    rng = np.random.default_rng(19)
    audio = rng.normal(0.0, 0.1, 70_000).astype(np.float32)
    for chunk_size in (1, 17, 400, 16_000, 70_000):
        chunks = [audio[i : i + chunk_size] for i in range(0, audio.size, chunk_size)]
        rms_got, peak_got = frame_db_stream(chunks, 400, 160, (frame_rms_db, frame_peak_db))
        np.testing.assert_array_equal(rms_got, frame_rms_db(audio, 400, 160))
        np.testing.assert_array_equal(peak_got, frame_peak_db(audio, 400, 160))

    assert linear_rms(np.empty(0, dtype=np.float32)) == 0.0
    assert linear_rms(audio) == pytest.approx(linear_rms(audio.reshape(10, -1)), rel=1e-12)
    gated = audio.copy()
    gated[100:500] = 0.0
    for f_out in band_filters(gated, RATE, (SPEECH_BAND, LOW_BAND)):
        assert np.all(f_out[100:500] == 0.0)
    assert next_fast_len(73_600) == next_fast_len(73_600)

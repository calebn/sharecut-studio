"""Tests for #7656: DenseLevels batch pin, BandLevels spread/mask/sounds caches,
interval-painted session_silent_frames, and room_tone_pick batch reuse."""

from __future__ import annotations

import gc
import os
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import (
    apply_tighten_decisions,
    band_levels,
    propose_tighten_edits,
    room_model,
    session_speaking,
    sound_window,
)
from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.room_model import Room, find_sounds, local_spread
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.session_speaking import Speaking, silent_frames_for_placements
from podcast_mcp.edits.sound_window import DenseLevels, _BlockStore
from podcast_mcp.engines import room_tone_pick
from podcast_mcp.engines.lane_window import Placement
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, speech_level_db
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.room_tone_floor import TrackFloor
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.batch_scope import batch_scope, unscoped
from podcast_mcp.util.dsp import LOW_BAND, SPEECH_BAND

SR = 16_000


def _signal(duration_sec: float, *, seed: int = 11, amp: float = 0.002) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(duration_sec * SR)
    samples = (rng.standard_normal(n) * amp).astype(np.float32)
    t = np.arange(n, dtype=np.float32) / SR
    for lo, hi in ((2.0, 4.0), (14.0, 16.0)):
        mask = (t >= lo) & (t < hi)
        samples[mask] += 0.08 * np.sin(2.0 * np.pi * 220.0 * t[mask])
    return samples


def _write_wav(path: Path, samples: np.ndarray, *, sample_rate: int = SR) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())
    return path


def test_dense_levels_shared_pins_in_batch_scope_and_drops_on_release_or_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _BlockStore(10**9)
    monkeypatch.setattr(sound_window, "BLOCKS", store)
    samples = _signal(12.0)

    make_calls = 0
    orig_make = DenseLevels._make

    def counting_make(self: DenseLevels, band, index: int, phase: int) -> np.ndarray:
        nonlocal make_calls
        make_calls += 1
        return orig_make(self, band, index, phase)

    monkeypatch.setattr(DenseLevels, "_make", counting_make)

    with batch_scope():
        d1 = DenseLevels.shared(samples, SR, (SPEECH_BAND, LOW_BAND))
        first = d1.read(SPEECH_BAND, 0, 200)
        assert store.bytes > 0
        assert make_calls == 1

        del d1
        gc.collect()
        assert store.bytes > 0

        d2 = DenseLevels.shared(samples, SR, (SPEECH_BAND, LOW_BAND))
        second = d2.read(SPEECH_BAND, 0, 200)
        assert np.array_equal(second, first)
        assert make_calls == 1

        d2.release()
        assert store.bytes == 0

        d3 = DenseLevels.shared(samples, SR, (SPEECH_BAND, LOW_BAND))
        d3.read(SPEECH_BAND, 0, 200)
        assert store.bytes > 0
        del d2, d3

    gc.collect()
    assert store.bytes == 0


def test_band_levels_local_spread_word_masks_and_find_sounds_cache_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    samples = _signal(35.0)
    waveform = TrackRmsCache(samples=samples, sample_rate=SR)
    base_cache = TrackAudioCache(
        jump=TrackRmsCache(samples=samples[::2], sample_rate=8_000), waveform=waveform
    )
    speech_bl = base_cache.band_levels
    low_bl = base_cache.low_band_levels

    levels = speech_bl.all_levels()
    low_levels = low_bl.all_levels()
    assert levels is not None and low_levels is not None
    smooth, floor = speech_bl.smoothed_and_floor(levels)
    low_bl.smoothed_and_floor(low_levels)

    spread_calls = 0
    real_local_spread = local_spread

    def counting_spread(*args, **kwargs):
        nonlocal spread_calls
        spread_calls += 1
        return real_local_spread(*args, **kwargs)

    monkeypatch.setattr(band_levels, "local_spread", counting_spread)
    least = room_model.least_spread(SR, SPEECH_BAND)
    room = Room(-52.0, 2.5)
    assert speech_bl.local_spread(smooth, floor, least, active=False) is None
    assert spread_calls == 0

    s1 = speech_bl.local_spread(smooth, floor, least, active=True)
    s2 = speech_bl.local_spread(smooth, floor, least, active=True)
    assert s1 == s2 == real_local_spread(smooth, room, least, floor=floor)
    assert spread_calls == 1

    # Word masks are shared across bands and recomputed on span change.
    frames_calls = 0
    real_frames_in = session_speaking.frames_in

    def counting_frames_in(spans, frames: int) -> np.ndarray:
        nonlocal frames_calls
        frames_calls += 1
        return real_frames_in(spans, frames)

    monkeypatch.setattr(band_levels, "frames_in", counting_frames_in)
    spans = [(2.0, 4.0), (14.0, 16.0)]
    in_w1, not_pad1, ls1, ss1 = speech_bl.word_masks_and_speech(levels, spans, 0.05)
    in_w2, not_pad2, ls2, ss2 = low_bl.word_masks_and_speech(low_levels, spans, 0.05)
    assert in_w1 is in_w2
    assert not_pad1 is not_pad2
    assert not in_w1.flags.writeable and not not_pad1.flags.writeable
    assert frames_calls == 2
    assert ls1 == ss1 == speech_level_db(levels[in_w1])
    assert ls2 == ss2 == speech_level_db(low_levels[in_w2])

    in_empty, not_empty, ls_empty, ss_empty = speech_bl.word_masks_and_speech(levels, [], 0.05)
    assert not in_empty.any() and not_empty.all()
    assert ls_empty is None
    assert ss_empty == speech_level_db(levels)

    # find_sounds_cached matches uncached find_sounds and isolates returned lists.
    find_calls = 0
    real_find_sounds = find_sounds

    def counting_find_sounds(*args, **kwargs):
        nonlocal find_calls
        find_calls += 1
        return real_find_sounds(*args, **kwargs)

    monkeypatch.setattr(band_levels, "find_sounds", counting_find_sounds)
    stats = sound_window.BandStats(SPEECH_BAND, room, ls1, ss1, least, levels, s1, False)
    expected = real_find_sounds(
        levels, room, ss1, least, gate_on_speech=True, smooth=smooth, floor=floor
    )
    out1 = speech_bl.find_sounds_cached(stats, True)
    assert out1 == expected
    out1.clear()
    out2 = speech_bl.find_sounds_cached(stats, True)
    assert out2 == expected
    assert find_calls == 1

    # Also check short signal returns None spread cleanly.
    short_bl = TrackAudioCache(
        jump=TrackRmsCache(samples=samples[:800], sample_rate=8_000),
        waveform=TrackRmsCache(samples=samples[:1600], sample_rate=SR),
    ).band_levels
    short_lv = short_bl.all_levels()
    assert short_lv is not None
    short_sm, short_fl = short_bl.smoothed_and_floor(short_lv)
    assert short_fl is None
    assert short_bl.local_spread(short_sm, short_fl, least, active=True) is None


def test_silent_frames_for_placements_matches_speaking_covers_at_boundaries() -> None:
    frames = 400
    # Include exact frame-center boundaries (0.505 -> frame 50, 0.905 -> frame 90).
    exact_start = 50.5 * LEVEL_FRAME_SEC
    exact_end = 90.5 * LEVEL_FRAME_SEC
    spans = [(exact_start, exact_end), (1.423, 1.879), (2.5, 3.1)]
    speaking = Speaking(spans)
    placements = [
        Placement(
            track_id="host",
            source_id=None,
            media=Path("host.wav"),
            tl_start=0.0,
            tl_end=1.2,
            src_start=0.0,
        ),
        Placement(
            track_id="host",
            source_id=None,
            media=Path("host.wav"),
            tl_start=1.55,
            tl_end=3.6,
            src_start=1.35,
        ),
        Placement(
            track_id="host",
            source_id=None,
            media=Path("host.wav"),
            tl_start=2.2,
            tl_end=3.4,
            src_start=0.4,
        ),
    ]

    def brute_force(spk: Speaking) -> np.ndarray:
        images = np.zeros(frames, dtype=np.int32)
        quiet = np.zeros(frames, dtype=np.int32)
        for p in placements:
            hi_src = min(p.src_end, frames * LEVEL_FRAME_SEC)
            first = max(0, int(np.ceil(p.src_start / LEVEL_FRAME_SEC - 0.5)))
            last = min(frames, int(np.ceil(hi_src / LEVEL_FRAME_SEC - 0.5)))
            if last <= first:
                continue
            centres = p.tl_start + ((np.arange(first, last) + 0.5) * LEVEL_FRAME_SEC - p.src_start)
            images[first:last] += 1
            quiet[first:last] += ~spk.covers(centres)
        return (images > 0) & (quiet == images)

    got = silent_frames_for_placements(placements, speaking, frames)
    expected = brute_force(speaking)
    assert not got.flags.writeable
    assert np.array_equal(got, expected)

    empty_spk = Speaking([])
    empty_got = silent_frames_for_placements(placements, empty_spk, frames)
    assert np.array_equal(empty_got, brute_force(empty_spk))
    assert not silent_frames_for_placements([], speaking, frames).any()

    # Exact ULP boundary cases and randomized placement/span parity against Speaking.covers.
    ulp_cases = [
        (
            [
                Placement(
                    track_id="host",
                    source_id=None,
                    media=Path("host.wav"),
                    tl_start=0.01,
                    tl_end=0.51,
                    src_start=0.5,
                )
            ],
            Speaking([(0.505, 1.0)]),
            100,
        ),
        (
            [
                Placement(
                    track_id="host",
                    source_id=None,
                    media=Path("host.wav"),
                    tl_start=0.1,
                    tl_end=0.5,
                    src_start=0.33,
                )
            ],
            Speaking([(0.0, 0.10500000000000002)]),
            100,
        ),
    ]
    rng = np.random.default_rng(123)
    for _ in range(250):
        tl_s = float(rng.uniform(0.0, 5.0))
        dur_p = float(rng.uniform(0.05, 2.0))
        src_s = float(rng.uniform(0.0, 3.0))
        p_rand = Placement(
            track_id="host",
            source_id=None,
            media=Path("host.wav"),
            tl_start=tl_s,
            tl_end=tl_s + dur_p,
            src_start=src_s,
        )
        n_sp = int(rng.integers(1, 6))
        sp_lo = np.sort(rng.uniform(0.0, 7.0, size=n_sp))
        spk_rand = Speaking([(float(a), float(a + rng.uniform(0.01, 0.8))) for a in sp_lo])
        ulp_cases.append(([p_rand], spk_rand, 600))
    for case_placements, case_spk, case_frames in ulp_cases:
        images = np.zeros(case_frames, dtype=np.int32)
        quiet = np.zeros(case_frames, dtype=np.int32)
        for cp in case_placements:
            hi_src = min(cp.src_end, case_frames * LEVEL_FRAME_SEC)
            c_first = max(0, int(np.ceil(cp.src_start / LEVEL_FRAME_SEC - 0.5)))
            c_last = min(case_frames, int(np.ceil(hi_src / LEVEL_FRAME_SEC - 0.5)))
            if c_last <= c_first:
                continue
            centres = cp.tl_start + (
                (np.arange(c_first, c_last) + 0.5) * LEVEL_FRAME_SEC - cp.src_start
            )
            images[c_first:c_last] += 1
            quiet[c_first:c_last] += ~case_spk.covers(centres)
        ref = (images > 0) & (quiet == images)
        assert np.array_equal(
            silent_frames_for_placements(case_placements, case_spk, case_frames), ref
        )


def test_session_air_caches_silent_frames_once_per_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dur = 25.0
    p = EpisodeProject.create("air_cache", str(tmp_path))
    for seed, tid in enumerate(("host", "guest")):
        _write_wav(tmp_path / "raw" / f"{tid}.wav", _signal(dur, seed=seed + 1))
        p.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=SR, channels=1
                ),
            )
        )
        p.timeline.clips.append(
            Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=dur, timeline_start=0.0)
        )
        p.transcripts.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text="hello", start=2.0 + seed * 12.0, end=4.0 + seed * 12.0)
                ],
            )
        )
    p.timeline.duration_sec = dur

    calls = 0
    real_fn = silent_frames_for_placements

    def counting_silent(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_fn(*args, **kwargs)

    monkeypatch.setattr(
        "podcast_mcp.edits.session_air.silent_frames_for_placements", counting_silent
    )
    air = SessionAir(p)
    assert air.sounds_in(5.0, 10.0) is not None
    # Two recordings, two bands each -> silent_frames_for_placements runs once per recording.
    assert calls == 2


def test_room_tone_pick_batch_cache_reuses_measure_and_own_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dur = 25.0
    host_wav = _write_wav(tmp_path / "raw" / "host.wav", _signal(dur, seed=3))
    _write_wav(tmp_path / "raw" / "guest.wav", _signal(dur, seed=4))
    p = EpisodeProject.create("rt_pick", str(tmp_path))
    for tid in ("host", "guest"):
        p.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=SR, channels=1
                ),
            )
        )
        p.timeline.clips.append(
            Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=dur, timeline_start=0.0)
        )
        p.transcripts.append(
            Transcript(track_id=tid, words=[TranscriptWord(text="hi", start=2.0, end=4.0)])
        )
    p.timeline.duration_sec = dur

    floor = TrackFloor(host_wav, -54.0, -18.0, ((5.0, 13.0), (17.0, 24.0)))
    clear = room_tone_pick._no_foreign_voice(p, "host")

    with unscoped():
        expected = room_tone_pick._pick_sample(floor, near_sec=8.0, duration_sec=2.0, clear=clear)

    load_calls: list[Path] = []
    vad_calls = 0
    orig_load = room_tone_pick.load_mono_window
    orig_vad = room_tone_pick._speech_prob

    def counting_load(path: Path, **kwargs):
        load_calls.append(path)
        return orig_load(path, **kwargs)

    def counting_vad(audio: np.ndarray) -> float:
        nonlocal vad_calls
        vad_calls += 1
        return orig_vad(audio)

    monkeypatch.setattr(room_tone_pick, "load_mono_window", counting_load)
    monkeypatch.setattr(room_tone_pick, "_speech_prob", counting_vad)

    with batch_scope():
        first = room_tone_pick._pick_sample(floor, near_sec=8.0, duration_sec=2.0, clear=clear)
        assert first == expected
        # 1 read for host (_measure warms own envelope) + 1 read for guest peer = 2 reads total.
        assert len(load_calls) == 2
        assert vad_calls == 1

        second = room_tone_pick._pick_sample(floor, near_sec=8.0, duration_sec=2.0, clear=clear)
        assert second == expected
        assert len(load_calls) == 2
        assert vad_calls == 1

        # Mutating host.wav on disk invalidates scoped_by_file cache.
        _write_wav(host_wav, _signal(dur, seed=5, amp=0.0018))
        os.utime(
            host_wav, ns=(host_wav.stat().st_atime_ns, host_wav.stat().st_mtime_ns + 1_000_000)
        )
        updated = room_tone_pick._pick_sample(floor, near_sec=8.0, duration_sec=2.0, clear=clear)
        assert isinstance(updated, room_tone_pick.OwnQuietSample)
        assert isinstance(first, room_tone_pick.OwnQuietSample)
        assert updated.sample.rms_db != first.sample.rms_db
        assert vad_calls == 2

        # Missing file falls back cleanly without crashing on file_stamp.
        missing_floor = TrackFloor(tmp_path / "raw" / "missing.wav", -54.0, -18.0, ((5.0, 13.0),))
        assert room_tone_pick._measure(missing_floor, (5.0, 7.0)) is None


def test_propose_and_apply_tighten_end_to_end_with_air_and_room_tone_caches(
    tmp_path: Path,
) -> None:
    defaults = load_defaults()
    p = EpisodeProject.create("e2e_air_rt", str(tmp_path))
    n_words = 120
    turn = sum(0.25 + (1.5 if i % 23 == 0 else 0.15) for i in range(n_words)) + 2.0
    dur = 2 * turn
    rng = np.random.default_rng(77)
    for seed, tid in enumerate(("host", "guest")):
        samples = (rng.standard_normal(round(dur * SR)) * 0.0015).astype(np.float32)
        words: list[TranscriptWord] = []
        t = seed * turn
        for i in range(n_words):
            tok = "um" if i % 17 == 0 else "word"
            words.append(TranscriptWord(text=tok, start=t, end=t + 0.25))
            t += 0.25 + (1.5 if i % 23 == 0 else 0.15)
        _write_wav(tmp_path / "raw" / f"{tid}.wav", samples)
        p.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=SR, channels=1
                ),
            )
        )
        step = dur / 20
        for c in range(20):
            p.timeline.clips.append(
                Clip(
                    id=f"c_{tid}_{c}",
                    track_id=tid,
                    source_start=c * step,
                    source_end=(c + 1) * step,
                    timeline_start=c * step,
                )
            )
        p.transcripts.append(Transcript(track_id=tid, words=words))
    p.timeline.duration_sec = dur

    proposed = propose_tighten_edits(p, defaults, replace_existing=True)
    assert len(proposed.decisions) > 0
    for ed in p.edit_decisions:
        ed.review_required = False
    applied = apply_tighten_decisions(p, defaults)
    assert applied > 0
    assert len(p.editorial.edit_log) == applied

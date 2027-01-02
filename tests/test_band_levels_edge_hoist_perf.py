"""Tests for #7644: BandLevels/store sharing, local_floor reuse, and pause_edge_clips hoist."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import (
    apply_tighten_decisions,
    band_levels,
    cut_effects,
    propose_tighten_edits,
    room_model,
)
from podcast_mcp.edits.audio_cache import (
    BandLevels,
    TrackAudioCache,
    build_track_audio_caches,
)
from podcast_mcp.edits.cut_effects import pause_edge_clips
from podcast_mcp.edits.room_model import (
    Room,
    find_sounds,
    least_spread,
    local_floor,
    local_spread,
    smoothed,
)
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.timeline_room_tone import PauseEdgeFade
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, LOW_BAND, SPEECH_BAND, BandShape

SR = 16_000


def _signal(duration_sec: float, *, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(duration_sec * SR)
    samples = (rng.standard_normal(n) * 0.002).astype(np.float32)
    t = np.arange(n, dtype=np.float32) / SR
    # Add two clear speech-like bursts above the room noise floor.
    for lo, hi in ((2.0, 5.0), (15.0, 18.0)):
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


def test_with_sibilant_words_shares_band_store_and_caches_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    samples = _signal(35.0)
    waveform = TrackRmsCache(samples=samples, sample_rate=SR)
    jump = TrackRmsCache(samples=samples[::2], sample_rate=8_000)
    base_cache = TrackAudioCache(jump=jump, waveform=waveform)

    assert base_cache.with_sibilant_words(()) is base_cache

    window_calls: list[tuple[float, float]] = []
    real_window = TrackAudioCache.window

    def counting_window(self: TrackAudioCache, t_start: float, t_end: float) -> np.ndarray:
        window_calls.append((t_start, t_end))
        return real_window(self, t_start, t_end)

    monkeypatch.setattr(TrackAudioCache, "window", counting_window)

    words_a = (("seven", 2.0, 2.5),)
    words_b = (("six", 15.0, 15.6),)
    cache_a = base_cache.with_sibilant_words(words_a)
    cache_b = base_cache.with_sibilant_words(words_b)

    speech_a = cache_a.band_levels.all_levels()
    low_a = cache_a.low_band_levels.all_levels()
    assert speech_a is not None and low_a is not None
    assert not speech_a.flags.writeable
    assert not low_a.flags.writeable
    reads_after_first = len(window_calls)
    assert reads_after_first == 2

    speech_b = cache_b.band_levels.all_levels()
    low_b = cache_b.low_band_levels.all_levels()
    assert speech_b is speech_a
    assert low_b is low_a
    assert len(window_calls) == reads_after_first

    smooth_a, floor_a = cache_a.band_levels.smoothed_and_floor(speech_a)
    smooth_b, floor_b = cache_b.band_levels.smoothed_and_floor(speech_b)
    assert smooth_b is smooth_a
    assert floor_b is floor_a
    assert not smooth_a.flags.writeable
    assert floor_a is not None and not floor_a.flags.writeable

    expected_smooth = smoothed(speech_a)
    expected_floor = local_floor(expected_smooth)
    assert np.array_equal(smooth_a, expected_smooth)
    assert np.array_equal(floor_a, expected_floor)


def test_build_track_audio_caches_reuses_band_fft_and_floor_across_project_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = _signal(35.0)
    _write_wav(tmp_path / "raw" / "host.wav", samples)
    proj_a = EpisodeProject.create("band_reuse", str(tmp_path))
    proj_a.timeline.tracks.append(
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=35.0, sample_rate=SR, channels=1),
        )
    )
    proj_a.timeline.clips.append(
        Clip(id="c0", track_id="host", source_start=0.0, source_end=35.0, timeline_start=0.0)
    )
    proj_a.transcripts.append(
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=2.0, end=2.4),
                TranscriptWord(text="world", start=15.0, end=15.5),
            ],
        )
    )
    proj_b = proj_a.model_copy(deep=True)
    proj_b.transcripts[0].words.append(TranscriptWord(text="seven", start=16.0, end=16.4))

    fft_calls = 0
    smooth_calls = 0
    floor_calls = 0
    real_fft = band_levels.frame_bands_filtered_db
    real_smooth = band_levels.smoothed
    real_floor = band_levels.local_floor

    def count_fft(
        samples: np.ndarray,
        sample_rate: int,
        frame: int,
        bands: tuple[BandShape, ...],
        *,
        floor_db: float = DIGITAL_SILENCE_DB,
    ) -> tuple[np.ndarray, ...]:
        nonlocal fft_calls
        fft_calls += 1
        return real_fft(samples, sample_rate, frame, bands, floor_db=floor_db)

    def count_smooth(arr: np.ndarray) -> np.ndarray:
        nonlocal smooth_calls
        smooth_calls += 1
        return real_smooth(arr)

    def count_floor(arr: np.ndarray) -> np.ndarray:
        nonlocal floor_calls
        floor_calls += 1
        return real_floor(arr)

    monkeypatch.setattr(band_levels, "frame_bands_filtered_db", count_fft)
    monkeypatch.setattr(band_levels, "smoothed", count_smooth)
    monkeypatch.setattr(band_levels, "local_floor", count_floor)

    with batch_scope():
        caches_a = build_track_audio_caches(proj_a, ["host"])
        reading_a = SessionAir(proj_a, audio_caches=caches_a).pause_observation(
            6.0, 14.0, acoustic=True
        )
        caches_b = build_track_audio_caches(proj_b, ["host"])
        reading_b = SessionAir(proj_b, audio_caches=caches_b).pause_observation(
            6.0, 14.0, acoustic=True
        )

    assert reading_a == reading_b
    # 35s = 2 blocks; each block evaluates both SPEECH_BAND and LOW_BAND together once.
    assert fft_calls == 2
    assert smooth_calls == 2
    assert floor_calls == 2


def test_band_levels_smoothed_and_floor_guards_external_array_short_and_failures() -> None:
    short = _signal(0.4)
    bands = BandLevels(
        lambda start, dur: short[round(start * SR) : round((start + dur) * SR)],
        SR,
        SPEECH_BAND,
    )
    lv = bands.all_levels()
    assert lv is not None
    smooth, floor = bands.smoothed_and_floor(lv)
    assert floor is None
    assert np.array_equal(smooth, smoothed(lv))

    # Passing a distinct array object must never reuse the cached (smooth, floor).
    other = lv - 6.0
    other_sm, other_fl = bands.smoothed_and_floor(other)
    assert other_fl is None
    assert np.array_equal(other_sm, smoothed(other))

    # A failing read must return None without caching failure across subsequent calls.
    calls = 0

    def flaky(start: float, duration: float) -> np.ndarray:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("transient")
        return short[round(start * SR) : round((start + duration) * SR)]

    flaky_bands = BandLevels(flaky, SR, LOW_BAND)
    assert flaky_bands.all_levels() is None
    assert flaky_bands._store.cached_all_levels(0) is None


@pytest.mark.parametrize("kind", ["normal", "short", "gated"])
def test_room_model_local_lines_and_find_sounds_parity_and_single_floor(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if kind == "short":
        levels = np.full(40, -60.0, dtype=np.float64)
        levels[10:20] = -10.0
        room = Room(-60.0, 1.5)
        speech_db: float | None = -10.0
    elif kind == "gated":
        levels = np.full(2500, DIGITAL_SILENCE_DB, dtype=np.float64)
        levels[400:700] = -18.0
        room = Room(DIGITAL_SILENCE_DB, 2.0)
        speech_db = -18.0
    else:
        rng = np.random.default_rng(11)
        levels = -62.0 + rng.normal(0.0, 1.5, size=2500)
        levels[500:800] = -12.0
        levels[1400:1650] = -40.0
        room = Room(-60.0, 1.5)
        speech_db = -12.0

    least = least_spread(SR, SPEECH_BAND)
    expected_spread = local_spread(smoothed(levels), room, least)
    expected_sounds = find_sounds(levels, room, speech_db, least)

    floor_calls = 0
    real_floor = room_model.local_floor

    def count_floor(arr: np.ndarray) -> np.ndarray:
        nonlocal floor_calls
        floor_calls += 1
        return real_floor(arr)

    monkeypatch.setattr(room_model, "local_floor", count_floor)

    actual_sounds = find_sounds(levels, room, speech_db, least)
    assert actual_sounds == expected_sounds
    assert floor_calls == (1 if kind == "normal" else 0)

    # Precomputed smooth + floor runs zero extra local_floor calls and gives identical output.
    smooth = smoothed(levels)
    floor = real_floor(smooth) if kind == "normal" else None
    pre_spread = local_spread(smooth, room, least, floor=floor)
    pre_sounds = find_sounds(levels, room, speech_db, least, smooth=smooth, floor=floor)
    assert pre_spread == expected_spread
    assert pre_sounds == expected_sounds
    assert floor_calls == (1 if kind == "normal" else 0)


def test_pause_edge_clips_hoists_resolve_and_handles_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = _write_wav(tmp_path / "raw" / "host.wav", _signal(20.0))
    link = tmp_path / "raw" / "host_link.wav"
    link.symlink_to(wav)

    proj = EpisodeProject.create("edge_hoist", str(tmp_path))
    proj.timeline.tracks.append(
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0, sample_rate=SR, channels=1),
        )
    )
    clips = [
        Clip(
            id=f"c_{i}",
            track_id="host",
            source_id=None if i < 100 else "other_src",
            source_start=float(i) * 0.1,
            source_end=float(i + 1) * 0.1,
            timeline_start=float(i) * 0.1,
        )
        for i in range(120)
    ]
    proj.timeline.clips = clips

    resolve_calls = 0
    real_resolve = Path.resolve

    def counting_resolve(self: Path, strict: bool = False) -> Path:
        nonlocal resolve_calls
        resolve_calls += 1
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", counting_resolve)

    # 1. Matching left edge via symlinked _media: resolves only once despite 100 matching clips.
    left_edge = PauseEdgeFade(
        track_id="host",
        source_id=None,
        source_sec=5.0,
        side="left",
        milliseconds=20,
        _media=link,
        timeline_sec=5.0,
        source_start=4.98,
        source_end=5.0,
        inherited_ms=0,
    )
    with batch_scope():
        resolve_calls = 0
        matched = pause_edge_clips(proj, left_edge)
    assert [c.id for c in matched] == ["c_49"]
    calls_100 = resolve_calls
    # Resolve count must be O(1) independent of the number of clips on the track (6 vs 600+).
    proj_one = proj.model_copy(deep=True)
    proj_one.timeline.clips = [proj.timeline.clips[49]]
    with batch_scope():
        resolve_calls = 0
        matched_one = pause_edge_clips(proj_one, left_edge)
    assert [c.id for c in matched_one] == ["c_49"]
    assert calls_100 == resolve_calls <= 6

    # 2. Matching right edge.
    right_edge = PauseEdgeFade(
        track_id="host",
        source_id=None,
        source_sec=5.0,
        side="right",
        milliseconds=20,
        _media=wav,
        timeline_sec=5.0,
        source_start=5.0,
        source_end=5.02,
        inherited_ms=0,
    )
    assert [c.id for c in pause_edge_clips(proj, right_edge)] == ["c_50"]

    # 3. Missing source_id on track short-circuits before any recording_audio_path/resolve.
    absent_edge = PauseEdgeFade(
        track_id="host",
        source_id="nonexistent_src",
        source_sec=1.0,
        side="left",
        milliseconds=10,
        _media=wav,
        timeline_sec=1.0,
        source_start=0.99,
        source_end=1.0,
        inherited_ms=0,
    )
    resolve_calls = 0
    assert pause_edge_clips(proj, absent_edge) == []
    assert resolve_calls == 0

    # 4. Different recording file -> returns [].
    other_wav = _write_wav(tmp_path / "raw" / "other.wav", _signal(2.0, seed=99))
    wrong_media_edge = PauseEdgeFade(
        track_id="host",
        source_id=None,
        source_sec=5.0,
        side="left",
        milliseconds=20,
        _media=other_wav,
        timeline_sec=5.0,
        source_start=4.98,
        source_end=5.0,
        inherited_ms=0,
    )
    assert pause_edge_clips(proj, wrong_media_edge) == []

    # 5. Missing media on disk -> resolve(strict=True) raises OSError -> returns [].
    wav.unlink()
    assert pause_edge_clips(proj, right_edge) == []

    # 6. _make_cut_audio_effect caches source.path resolution inside batch_scope.
    from podcast_mcp.edits.cut_policy import CutJoin
    from podcast_mcp.engines.audio import PlacedSource, SourceAudio

    recreated_wav = _write_wav(tmp_path / "raw" / "host.wav", _signal(2.0))
    leaf = PlacedSource(
        source=SourceAudio(
            source_id=None,
            path=recreated_wav,
            src_start=0.0,
            src_end=2.0,
            clip_id="c_0",
        ),
        timeline_start=0.0,
        ramps=(),
    )
    ctx = cut_effects._EffectEmissionContext(
        track_id="host",
        contributors=frozenset({"ed_1"}),
        contributors_by_clip=None,
        before_plain=None,
    )
    expected_recording = recreated_wav.resolve()
    with batch_scope():
        resolve_calls = 0
        eff1 = cut_effects._make_cut_audio_effect(ctx, leaf, 0.5, 0.5, CutJoin.SPLICE)
        eff2 = cut_effects._make_cut_audio_effect(ctx, leaf, 1.0, 1.0, CutJoin.SPLICE)
    assert eff1.recording == expected_recording
    assert eff2.recording == eff1.recording
    assert resolve_calls == 1


def test_propose_and_apply_tighten_end_to_end_with_band_cache_and_edge_hoist(
    tmp_path: Path,
) -> None:
    defaults = load_defaults()
    p = EpisodeProject.create("e2e_tighten", str(tmp_path))
    n_words = 120
    turn = sum(0.25 + (1.5 if i % 23 == 0 else 0.15) for i in range(n_words)) + 2.0
    dur = 2 * turn
    rng = np.random.default_rng(42)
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

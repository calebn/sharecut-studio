"""Acceptance and human-speech fixture tests for #5588.

Covers all three pillars:
1. Pure-numpy YIN voicing (50-500 Hz) with mains-hum rejection and speaker F0 bounds.
2. Track-calibrated sibilant vs breath detector across narrowband and bright mics.
3. Tempo- and boundary-adaptive pause floors (retained pause floor + trailing-silence retain).
4. Committed real human-speech fixtures (LibriSpeech MFA + Zoom lab_tighten).
"""

from __future__ import annotations

import json
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audio_cache import TrackAudioCache, build_track_audio_caches
from podcast_mcp.edits.breath_detect import LevelBand, _find_breath_in_window
from podcast_mcp.edits.inaudible_cuts import InaudibleCutConfig, _absorb_trailing_silence
from podcast_mcp.edits.join_cost_spectral import estimate_f0
from podcast_mcp.edits.pause_floor import (
    adaptive_pause_floor_sec,
    adaptive_trailing_silence_retain_sec,
    load_pause_prosody_context,
    retained_pause_floor_sec,
)
from podcast_mcp.edits.prosody_profile import (
    ALGORITHM_VERSION,
    ProsodyProfile,
    profile_path,
    track_words_fingerprint,
)
from podcast_mcp.edits.sibilant import (
    calibrate_sibilant_profile,
    is_sibilant_audio,
    sibilant_features,
    use_sibilant_profile,
)
from podcast_mcp.edits.voiced_runs import carries_speech_pitch
from podcast_mcp.engines.dynamics_calibration import estimate_f0_p10_hz
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.engines.prosody import parselmouth_version
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.voicing import (
    F0_MAX_HZ,
    F0_MIN_HZ,
    speaker_f0_bounds,
    yin_frame,
    yin_pitch_probes,
    yin_voicing_probes,
)

SR = 16_000
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _harmonic_voice(
    dur_sec: float,
    f0_hz: float,
    *,
    sr: int = SR,
    harmonics: int = 16,
    rolloff: float = 0.85,
    amp: float = 0.25,
) -> np.ndarray:
    t = np.arange(round(dur_sec * sr), dtype=np.float64) / sr
    nyq = sr / 2.0
    sig = np.zeros_like(t)
    for k in range(1, harmonics + 1):
        if f0_hz * k >= nyq * 0.95:
            break
        sig += np.sin(2.0 * np.pi * f0_hz * k * t) / (k**rolloff)
    rms = float(np.sqrt(np.mean(sig**2))) or 1.0
    return (sig * (amp / rms)).astype(np.float32)


def _bandpass_noise(
    dur_sec: float,
    lo_hz: float,
    hi_hz: float,
    *,
    sr: int = SR,
    rms: float = 0.03,
    seed: int = 5588,
    lowpass_hz: float | None = None,
) -> np.ndarray:
    n = round(dur_sec * sr)
    raw = np.random.default_rng(seed).normal(0.0, 1.0, n)
    spec = np.fft.rfft(raw)
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    hi_eff = min(hi_hz, lowpass_hz) if lowpass_hz is not None else hi_hz
    spec[(freqs < lo_hz) | (freqs > hi_eff)] = 0.0
    out = np.fft.irfft(spec, n)
    cur = float(np.sqrt(np.mean(out**2))) or 1.0
    return (out * (rms / cur)).astype(np.float32)


def _write_wav(path: Path, samples: np.ndarray, sr: int = SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _write_fresh_prosody(
    project: EpisodeProject,
    track_id: str,
    wav_path: Path,
    segments: list[dict[str, object]],
) -> None:
    stamp = file_stamp(wav_path)
    words_fp = track_words_fingerprint(project, track_id)
    profile = ProsodyProfile(
        track_id=track_id,
        audio_sha256="0" * 64,
        audio_size=stamp.size,
        audio_mtime_ns=stamp.mtime_ns,
        words_fingerprint=words_fp,
        algorithm_version=ALGORITHM_VERSION,
        params={},
        engine={"backend": "parselmouth", "version": parselmouth_version()},
        segments=segments,
        computed_at=1.0,
    )
    out = profile_path(project, track_id, "0" * 16, "0" * 16)
    write_json_atomic(out, profile.to_json())


def _project_with_words(
    tmp_path: Path,
    samples: np.ndarray,
    words: list[TranscriptWord],
) -> tuple[EpisodeProject, Path]:
    project = EpisodeProject.create("adaptive-pause", str(tmp_path))
    project.ensure_dirs()
    wav_path = tmp_path / "raw" / "host.wav"
    _write_wav(wav_path, samples, SR)
    dur = samples.size / SR
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=dur),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=dur, timeline_start=0.0)
    ]
    project.transcripts = [Transcript(track_id="host", words=words)]
    return project, wav_path


# ---------------------------------------------------------------------------
# Pillar 1: Pure-numpy YIN voicing (50-500 Hz) + hum guard + speaker bounds
# ---------------------------------------------------------------------------


def test_yin_voicing_detects_baritone_high_female_breathy_and_rejects_mains_hum() -> None:
    # (a) 75 Hz baritone glottal pulse train (rich harmonics across 75..3500 Hz)
    baritone = _harmonic_voice(0.20, 75.0, harmonics=35, rolloff=0.75)
    bar_res = yin_frame(baritone[: round(0.06 * SR)], SR)
    assert bar_res.voiced is True
    assert bar_res.f0_hz is not None and abs(bar_res.f0_hz - 75.0) <= 2.0
    assert bar_res.confidence >= 0.80
    assert carries_speech_pitch(baritone, SR) is True
    assert estimate_f0(baritone, SR) == pytest.approx(75.0, abs=2.0)

    # (b) 440 Hz high female / laugh harmonic burst
    high_voice = _harmonic_voice(0.20, 440.0, harmonics=8, rolloff=0.9)
    hi_res = yin_frame(high_voice[: round(0.06 * SR)], SR)
    assert hi_res.voiced is True
    assert hi_res.f0_hz is not None and abs(hi_res.f0_hz - 440.0) <= 5.0
    assert hi_res.confidence >= 0.80
    assert carries_speech_pitch(high_voice, SR) is True

    # (c) Breathy voice: 200 Hz glottal source + 10 dB SNR aspiration noise
    clean = _harmonic_voice(0.20, 200.0, harmonics=12, amp=0.20)
    rng = np.random.default_rng(19)
    aspiration = rng.normal(0.0, 1.0, clean.size).astype(np.float32)
    aspiration *= float(0.20 * (10.0 ** (-10.0 / 20.0)) / np.sqrt(np.mean(aspiration**2)))
    breathy = clean + aspiration
    br_res = yin_frame(breathy[: round(0.06 * SR)], SR)
    assert br_res.voiced is True
    assert br_res.f0_hz is not None and abs(br_res.f0_hz - 200.0) <= 4.0
    assert carries_speech_pitch(breathy, SR) is True

    # (d) Pure 60 Hz + 120 Hz (and 50 + 100 Hz) mains hum MUST be rejected
    t = np.arange(round(0.20 * SR), dtype=np.float64) / SR
    hum_60 = (
        0.15 * np.sin(2.0 * np.pi * 60.0 * t) + 0.08 * np.sin(2.0 * np.pi * 120.0 * t)
    ).astype(np.float32)
    hum_50 = (
        0.15 * np.sin(2.0 * np.pi * 50.0 * t) + 0.08 * np.sin(2.0 * np.pi * 100.0 * t)
    ).astype(np.float32)
    for hum in (hum_60, hum_50):
        h_res = yin_frame(hum[: round(0.06 * SR)], SR)
        assert h_res.voiced is False
        assert h_res.f0_hz is None
        assert h_res.confidence == 0.0
        assert all(score == 0.0 for score in yin_voicing_probes(hum, SR))
        assert carries_speech_pitch(hum, SR) is False
        assert estimate_f0(hum, SR) is None


def test_speaker_f0_bounds_and_dynamics_calibration_reuse() -> None:
    assert speaker_f0_bounds(None) == (F0_MIN_HZ, F0_MAX_HZ)
    baritone_profile = {"segments": [{"f0": {"p10_hz": 90.0, "p90_hz": 160.0, "median_hz": 115.0}}]}
    lo, hi = speaker_f0_bounds(baritone_profile)
    assert lo == pytest.approx(54.0, abs=0.5)
    assert hi == pytest.approx(256.0, abs=0.5)

    soprano_profile = {"segments": [{"f0": {"p10_hz": 210.0, "p90_hz": 360.0, "median_hz": 260.0}}]}
    s_lo, s_hi = speaker_f0_bounds(soprano_profile)
    assert s_lo == pytest.approx(126.0, abs=0.5)
    assert s_hi == pytest.approx(F0_MAX_HZ, abs=0.5)

    # dynamics_calibration delegates to util.voicing
    baritone_long = _harmonic_voice(1.0, 82.0, harmonics=20)
    f0_p10 = estimate_f0_p10_hz(baritone_long, SR)
    assert f0_p10 is not None and abs(f0_p10 - 82.0) <= 2.5


# ---------------------------------------------------------------------------
# Pillar 2: Track-calibrated sibilant vs breath detector
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mic_label", "sr", "lowpass_hz"),
    [
        ("narrowband_7khz", 16_000, 7_000.0),
        ("bright_condenser", 48_000, None),
    ],
)
def test_sibilant_vs_breath_calibrated_and_fallback_across_mic_profiles(
    mic_label: str, sr: int, lowpass_hz: float | None
) -> None:
    sh_3k = _bandpass_noise(
        0.16, 2_600.0, 3_600.0, sr=sr, rms=0.03, seed=101, lowpass_hz=lowpass_hz
    )
    s_55k = _bandpass_noise(
        0.16, 4_500.0, 6_500.0, sr=sr, rms=0.03, seed=202, lowpass_hz=lowpass_hz
    )
    inhale = _bandpass_noise(0.16, 500.0, 6_000.0, sr=sr, rms=0.03, seed=303, lowpass_hz=lowpass_hz)

    # Fallback (uncalibrated) profile
    assert is_sibilant_audio(sh_3k, sr) is True, f"{mic_label}: fallback missed /ʃ/"
    assert is_sibilant_audio(s_55k, sr) is True, f"{mic_label}: fallback missed /s/"
    assert is_sibilant_audio(inhale, sr) is False, f"{mic_label}: fallback misclassified inhale"

    # Build a synthetic track with aligned sibilant words ("ship", "cats", "session")
    vowel = _harmonic_voice(0.16, 175.0, sr=sr, amp=0.18)
    gap = np.full(round(0.10 * sr), 0.0005, dtype=np.float32)
    track = np.concatenate(
        [
            gap,
            sh_3k,
            vowel,  # "ship" [0.10, 0.42]
            gap,
            vowel,
            s_55k,  # "cats" [0.52, 0.84]
            gap,
            s_55k,
            vowel,
            sh_3k,  # "session" [0.94, 1.42]
            gap,
            inhale,  # unaligned breath [1.52, 1.68]
            gap,
        ]
    )
    words = [
        TranscriptWord(text="ship", start=0.10, end=0.42),
        TranscriptWord(text="cats", start=0.52, end=0.84),
        TranscriptWord(text="session", start=0.94, end=1.42),
    ]
    profile = calibrate_sibilant_profile(track, sr, words)
    assert profile.calibrated is True
    assert profile.sample_count >= 3
    assert is_sibilant_audio(sh_3k, sr, profile=profile) is True
    assert is_sibilant_audio(s_55k, sr, profile=profile) is True
    assert is_sibilant_audio(inhale, sr, profile=profile) is False

    # Breath detector preserves both /ʃ/ and /s/ (0 misclassified) while detecting the inhale.
    band = LevelBand(lo=0.006, hi=0.09)
    with use_sibilant_profile(profile):
        sh_buf = np.concatenate([gap, sh_3k, gap])
        s_buf = np.concatenate([gap, s_55k, gap])
        inh_buf = np.concatenate([gap, inhale, gap])
        assert (
            _find_breath_in_window(
                sh_buf, 0.0, sample_rate=sr, band=band, min_duration_sec=0.08, max_duration_sec=0.45
            )
            is None
        )
        assert (
            _find_breath_in_window(
                s_buf, 0.0, sample_rate=sr, band=band, min_duration_sec=0.08, max_duration_sec=0.45
            )
            is None
        )
        hit = _find_breath_in_window(
            inh_buf, 0.0, sample_rate=sr, band=band, min_duration_sec=0.08, max_duration_sec=0.45
        )
        assert hit is not None


def test_sibilant_features_distinguishes_ratio_and_centroid() -> None:
    sh = _bandpass_noise(0.16, 2_600.0, 3_600.0, sr=SR, seed=1)
    s_hi = _bandpass_noise(0.16, 4_500.0, 6_500.0, sr=SR, seed=2)
    inhale = _bandpass_noise(0.16, 500.0, 6_000.0, sr=SR, seed=3)
    sh_r, sh_c, _ = sibilant_features(sh, SR)
    s_r, s_c, _ = sibilant_features(s_hi, SR)
    in_r, _in_c, in_f = sibilant_features(inhale, SR)
    assert sh_r > 5.0 and 2_700.0 <= sh_c <= 3_500.0
    assert s_r > 10.0 and s_c >= 4_800.0
    assert in_r < 2.5 and in_f > 0.25


# ---------------------------------------------------------------------------
# Pillar 3: Tempo- & boundary-adaptive pause floors
# ---------------------------------------------------------------------------


def test_adaptive_pause_floor_scales_with_tempo_and_boundary_strength() -> None:
    # No prosody -> exact unscaled fallbacks (0.18 / 0.55 / 0.40)
    assert adaptive_pause_floor_sec(0.18) == 0.18
    assert adaptive_pause_floor_sec(0.55) == 0.55
    assert adaptive_pause_floor_sec(0.40) == 0.40

    # Fast speaker (5.0 syll/s) gets strictly tighter floor than slow speaker (2.5 syll/s)
    fast_solo = adaptive_pause_floor_sec(0.55, articulation_rate=5.0)
    slow_solo = adaptive_pause_floor_sec(0.55, articulation_rate=2.5)
    assert fast_solo < 0.55 < slow_solo

    fast_turn = adaptive_pause_floor_sec(0.18, articulation_rate=5.0)
    slow_turn = adaptive_pause_floor_sec(0.18, articulation_rate=2.5)
    assert fast_turn < 0.18 < slow_turn

    # Sentence-ending strong boundary retains strictly longer than intra-clause comma
    sentence_end = adaptive_pause_floor_sec(
        0.55, articulation_rate=3.8, boundary_strength=0.85, trailing_punctuation="."
    )
    comma_clause = adaptive_pause_floor_sec(
        0.55, articulation_rate=3.8, boundary_strength=0.25, trailing_punctuation=","
    )
    assert comma_clause < 0.55 < sentence_end


def test_retained_pause_floor_and_absorb_trailing_silence_adapt_to_prosody(tmp_path: Path) -> None:
    defaults = load_defaults()
    # 3.5 s audio: speech at [0.2, 0.7] and [2.2, 2.7], quiet room between
    samples = np.random.default_rng(44).normal(0.0, 0.0005, round(3.5 * SR)).astype(np.float32)
    samples[round(0.2 * SR) : round(0.7 * SR)] = _harmonic_voice(0.5, 160.0, amp=0.2)
    samples[round(2.2 * SR) : round(2.7 * SR)] = _harmonic_voice(0.5, 160.0, amp=0.2)
    words = [
        TranscriptWord(text="Okay.", start=0.2, end=0.7),
        TranscriptWord(text="Next", start=2.2, end=2.7),
    ]
    project, wav_path = _project_with_words(tmp_path, samples, words)

    # Without prosody: exact defaults (0.55 solo floor, 0.40 trailing retain)
    assert load_pause_prosody_context(project, "host", 0.7) == (None, None)
    base_floor, is_solo = retained_pause_floor_sec(project, "host", 0.7, 2.2, defaults)
    assert is_solo is True and base_floor == pytest.approx(0.55)
    assert adaptive_trailing_silence_retain_sec(project, "host", 0.7, 0.40) == pytest.approx(0.40)

    # Fast speaker prosody (5.0 syll/s) -> tighter floor & tighter absorb retain
    _write_fresh_prosody(
        project,
        "host",
        wav_path,
        [
            {
                "start": 0.2,
                "end": 2.7,
                "rate": {"articulation_rate": 5.0},
                "boundaries": [{"time": 0.7, "strength": 0.25, "kind": "word_gap"}],
            }
        ],
    )
    fast_floor, _ = retained_pause_floor_sec(project, "host", 0.7, 2.2, defaults)
    fast_retain = adaptive_trailing_silence_retain_sec(project, "host", 0.7, 0.40)
    cfg = InaudibleCutConfig.from_defaults(defaults=defaults)
    prof = track_profile(samples, SR)
    fast_end, fast_absorbed = _absorb_trailing_silence(
        project, "host", wav_path, 0.7, level_profile=prof, config=cfg
    )
    assert fast_absorbed is True

    # Slow speaker prosody (2.5 syll/s) with strong sentence boundary -> longer floor & retain
    _write_fresh_prosody(
        project,
        "host",
        wav_path,
        [
            {
                "start": 0.2,
                "end": 2.7,
                "rate": {"articulation_rate": 2.5},
                "boundaries": [{"time": 0.7, "strength": 0.90, "kind": "segment_end"}],
            }
        ],
    )
    slow_floor, _ = retained_pause_floor_sec(project, "host", 0.7, 2.2, defaults)
    slow_retain = adaptive_trailing_silence_retain_sec(project, "host", 0.7, 0.40)
    slow_end, slow_absorbed = _absorb_trailing_silence(
        project, "host", wav_path, 0.7, level_profile=prof, config=cfg
    )
    assert slow_absorbed is True

    assert fast_floor < base_floor < slow_floor
    assert fast_retain < 0.40 < slow_retain
    # Tighter retain absorbs further into the gap (larger cut_end) than longer retain
    assert fast_end > slow_end


# ---------------------------------------------------------------------------
# Pillar 4: Committed real human-speech fixtures (#2564)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stem",
    [
        "1988-147956-0023",
        "5338-24640-0003",
        "6241-61943-0003",
    ],
)
def test_real_human_speech_word_boundary_fixtures_yin_and_sibilant_calibration(stem: str) -> None:
    wb_dir = FIXTURES / "word_boundary"
    wav_path = wb_dir / f"{stem}.wav"
    gold_path = wb_dir / f"{stem}.gold.json"
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        pcm = (
            np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        )
    raw = json.loads(gold_path.read_text(encoding="utf-8"))
    words = raw if isinstance(raw, list) else raw["words"]

    pairs = yin_pitch_probes(pcm, sr)
    voiced_f0 = [f0 for conf, f0 in pairs if conf >= 0.80 and f0 > 0.0]
    assert len(voiced_f0) >= 50
    med_f0 = float(np.median(voiced_f0))
    assert 80.0 <= med_f0 <= 320.0

    profile = calibrate_sibilant_profile(pcm, sr, words)
    assert profile.calibrated is True
    assert profile.sample_count >= 3
    assert 2_800.0 <= profile.centroid_hz <= 7_500.0


def test_real_zoom_lab_tighten_fixtures_audio_cache_sibilant_and_yin() -> None:
    lab_dir = FIXTURES / "lab_tighten"
    calibrated_tracks = 0
    voiced_tracks = 0
    for case_name in ("caleb_um_pause", "lana_uh_cluster"):
        project = load_project(lab_dir / case_name / "episode.sharecut")
        track_ids = [t.id for t in project.tracks if t.media is not None]
        caches = build_track_audio_caches(project, track_ids)
        assert caches
        for cache in caches.values():
            assert isinstance(cache, TrackAudioCache)
            profile = cache.sibilant_profile
            if profile.calibrated:
                calibrated_tracks += 1
                assert profile.sample_count >= 3
                assert 2_500.0 <= profile.centroid_hz <= 7_500.0
            pairs = yin_pitch_probes(
                cache.waveform.samples, int(cache.waveform.sample_rate), hop_sec=0.05
            )
            if any(conf >= 0.80 for conf, _ in pairs):
                voiced_tracks += 1
    assert calibrated_tracks >= 3
    assert voiced_tracks >= 4

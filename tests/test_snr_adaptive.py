"""Acceptance and committed human-speech fixture tests for SNR-adaptive DSP (#5587)."""

from __future__ import annotations

import shutil
import wave
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import gate_fill, level_profile, room_tone, room_tone_pick, snr_adaptive
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    GateFillSource,
    MediaAsset,
    Track,
    TrackRole,
)
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, rms_db
from podcast_mcp.util.process import run

SR = 16000
DURATION_SEC = 15.4
PHRASES = (
    (0.6, 1.2),
    (2.0, 2.6),
    (3.4, 4.2),
    (5.2, 5.8),
    (6.6, 7.2),
    (8.0, 8.7),
    (9.6, 10.2),
    (11.0, 11.8),
    (12.6, 13.2),
    (14.0, 14.6),
)
OPEN_BEFORE = 0.03
HOLD = 0.15
HOLES = tuple(
    (round(end + HOLD, 3), round(nxt - OPEN_BEFORE, 3)) for (_, end), (nxt, _) in pairwise(PHRASES)
)
LAB_TIGHTEN = Path(__file__).parent / "fixtures" / "lab_tighten"
LAB_BLEED = Path(__file__).parent / "fixtures" / "lab_bleed"


def _write_pcm_wav(path: Path, samples: np.ndarray, *, sr: int = SR, width: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if width == 2:
        raw = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2").tobytes()
    elif width == 3:
        ints = np.clip(np.rint(samples * 8388607.0), -8388608, 8388607).astype("<i4")
        packed = np.empty((ints.size, 3), dtype=np.uint8)
        packed[:, 0] = ints & 0xFF
        packed[:, 1] = (ints >> 8) & 0xFF
        packed[:, 2] = (ints >> 16) & 0xFF
        raw = packed.tobytes()
    else:
        raise ValueError(f"unsupported width {width}")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(width)
        wf.setframerate(sr)
        wf.writeframes(raw)
    return path


def _pink_noise(n: int, level_db: float, seed: int) -> np.ndarray:
    noise = np.random.default_rng(seed).normal(0.0, 1.0, n)
    freqs = np.fft.rfftfreq(n, 1.0 / SR)
    shape = np.where(freqs > 40.0, 1.0 / np.sqrt(np.maximum(freqs, 1.0)), 0.0)
    pink = np.fft.irfft(np.fft.rfft(noise) * shape, n)
    return pink * (10.0 ** (level_db / 20.0)) / np.sqrt(np.mean(pink**2))


def _voice(n: int, level_db: float, f0: float = 140.0) -> np.ndarray:
    t = np.arange(n) / SR
    voice = sum(np.sin(2.0 * np.pi * f0 * k * t) / k for k in range(1, 9))
    voice *= (10.0 ** (level_db / 20.0)) / np.sqrt(np.mean(voice**2))
    ramp = min(n // 4, round(0.01 * SR))
    if ramp > 0:
        voice[:ramp] *= np.linspace(0.0, 1.0, ramp)
        voice[-ramp:] *= np.linspace(1.0, 0.0, ramp)
    return voice


def _tpdf_dither(n: int, level_db: float = -84.0, seed: int = 5587) -> np.ndarray:
    rng = np.random.default_rng(seed)
    dither = rng.uniform(-1.0, 1.0, n) + rng.uniform(-1.0, 1.0, n)
    # Ensure no sample lands on exact zero after quantization to 24-bit PCM.
    dither = np.where(np.abs(dither) < 0.02, np.where(dither >= 0.0, 0.02, -0.02), dither)
    return dither * (10.0 ** (level_db / 20.0)) / np.sqrt(np.mean(dither**2))


def _gated_track(
    *, room_db: float = -66.0, voice_db: float = -20.0, seed: int = 5587
) -> np.ndarray:
    n = round(DURATION_SEC * SR)
    room = _pink_noise(n, room_db, seed)
    out = np.zeros(n, dtype=np.float64)
    for start, end in PHRASES:
        i0, i1 = round((start - OPEN_BEFORE) * SR), round((end + HOLD) * SR)
        out[i0:i1] = room[i0:i1]
        v0, v1 = round(start * SR), round(end * SR)
        out[v0:v1] += _voice(v1 - v0, voice_db)
    return out


def _single_track_project(
    tmp_path: Path, media_path: Path, *, duration_sec: float = DURATION_SEC
) -> EpisodeProject:
    project = EpisodeProject.create("snr_adaptive", str(tmp_path))
    rel = str(media_path.relative_to(tmp_path))
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=rel, duration_sec=duration_sec, sample_rate=SR, channels=1),
        )
    )
    project.clips.append(
        Clip(
            id="c_guest",
            track_id="guest",
            source_start=0.0,
            source_end=duration_sec,
            timeline_start=0.0,
        )
    )
    return project


def _transcode(src: Path, dst: Path, *codec_args: str) -> Path:
    run(
        [FFmpegEngine().ffmpeg, "-v", "error", "-i", str(src), *codec_args, "-y", str(dst)],
        check=True,
        timeout=30,
    )
    return dst


def _coverage_ratio(
    detected: tuple[tuple[float, float], ...], expected: tuple[tuple[float, float], ...]
) -> float:
    total = sum(b - a for a, b in expected)
    covered = sum(max(0.0, min(b, db) - max(a, da)) for a, b in expected for da, db in detected)
    return covered / total if total > 0 else 0.0


# --- 1. Lossy / dithered gate-hole detection & fill --------------------------------


def test_tpdf_dithered_24bit_gated_track_detects_and_fills_all_holes(tmp_path: Path) -> None:
    """#5587 AC1: -84 dBFS TPDF dither (zero exact 0.0 samples) detects & fills >=95% of holes."""
    raw = _gated_track(room_db=-66.0, voice_db=-20.0)
    dithered = raw + _tpdf_dither(raw.size, level_db=-84.0)
    dithered = np.where(np.abs(dithered) < 1e-6, 1e-6, dithered)
    wav = _write_pcm_wav(tmp_path / "raw" / "guest.wav", dithered, width=3)

    decoded = load_mono_full(wav, sample_rate=SR)
    assert int(np.count_nonzero(decoded == 0.0)) == 0

    holes = gate_fill.detect_gate_holes(wav)
    assert len(holes.bounds) == len(HOLES)
    assert _coverage_ratio(holes.spans, HOLES) >= 0.95

    project = _single_track_project(tmp_path, wav)
    summary = gate_fill.fill_gate_holes(project, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
    fill = project.track_by_id("guest").gate_fill
    assert fill is not None
    assert fill.source is GateFillSource.COMFORT_NOISE
    assert fill.holes == len(HOLES)
    assert fill.level_db == pytest.approx(-66.0, abs=3.0)
    assert "comfort noise" in summary


@pytest.mark.parametrize(
    ("ext", "codec_args"),
    [
        ("opus", ("-c:a", "libopus", "-b:a", "48k")),
        ("m4a", ("-c:a", "aac", "-b:a", "96k")),
    ],
    ids=["opus-dithered", "aac-dithered"],
)
def test_lossy_transcoded_dithered_gated_track_fills_at_least_95_percent(
    tmp_path: Path, ext: str, codec_args: tuple[str, ...]
) -> None:
    """#5587 AC1: real FFmpeg Opus/AAC transcode with zero exact 0.0 samples fills >=95%."""
    raw = _gated_track(room_db=-56.0, voice_db=-20.0)
    dithered = raw + _tpdf_dither(raw.size, level_db=-84.0)
    wav = _write_pcm_wav(tmp_path / "raw" / "guest_src.wav", dithered, width=3)
    encoded = _transcode(wav, tmp_path / "raw" / f"guest.{ext}", *codec_args)

    decoded = load_mono_full(encoded, sample_rate=SR)
    assert int(np.count_nonzero(decoded == 0.0)) == 0

    holes = gate_fill.detect_gate_holes(encoded)
    assert _coverage_ratio(holes.spans, HOLES) >= 0.95

    project = _single_track_project(tmp_path, encoded)
    gate_fill.fill_gate_holes(project, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
    fill = project.track_by_id("guest").gate_fill
    assert fill is not None
    assert fill.source is GateFillSource.COMFORT_NOISE
    assert fill.level_db == pytest.approx(-56.0, abs=3.0)


def test_ungated_continuous_room_has_zero_false_positive_gate_holes(tmp_path: Path) -> None:
    n = round(DURATION_SEC * SR)
    ungated = _pink_noise(n, -70.0, seed=99)
    for start, end in PHRASES:
        v0, v1 = round(start * SR), round(end * SR)
        ungated[v0:v1] += _voice(v1 - v0, -20.0)
    wav = _write_pcm_wav(tmp_path / "raw" / "ungated.wav", ungated, width=3)
    assert gate_fill.detect_gate_holes(wav).bounds == ()


@pytest.mark.parametrize("own_in_bleed", [False, True], ids=["speech-free-bleed", "overlap-bleed"])
def test_ungated_room_with_peer_bleed_islands_has_zero_false_positive_gate_holes(
    tmp_path: Path, own_in_bleed: bool
) -> None:
    """Ungated -82 dBFS room noise + -50 dBFS host bleed islands + -8 dBFS speech -> 0 holes."""
    dur = 12.0
    n = round(dur * SR)
    rng = np.random.default_rng(77)
    track = rng.standard_normal(n) * (10.0 ** (-82.0 / 20.0))
    for a, b in ((1.0, 4.0), (8.0, 10.0)):
        i0, i1 = round(a * SR), round(b * SR)
        track[i0:i1] += _voice(i1 - i0, -50.0, f0=170.0)
    s0, s1 = round(6.0 * SR), round(7.0 * SR)
    track[s0:s1] += _voice(s1 - s0, -8.0, f0=135.0)
    if own_in_bleed:
        o0, o1 = round(2.4 * SR), round(2.8 * SR)
        track[o0:o1] += _voice(o1 - o0, -8.0, f0=135.0)
    wav = _write_pcm_wav(tmp_path / "raw" / "guest_bleed.wav", track, width=2)
    assert gate_fill.detect_gate_holes(wav).bounds == ()
    levels = snr_adaptive.FrameLevelAccumulator(SR)
    levels.push(load_mono_full(wav, sample_rate=SR)[:, None])
    assert not snr_adaptive.gate_plateau_mask(levels.finish(), include_edges=True).any()


# --- 2. 24 dB SNR bedroom fill + bleed/speech separation ---------------------------


def test_24db_snr_bedroom_fills_with_matching_room_tone_and_not_dead_air(tmp_path: Path) -> None:
    """#5587 AC2: -20 dBFS speech + -44 dBFS steady room (24 dB SNR) fills at -44 +- 2 dBFS."""
    wav = _write_pcm_wav(
        tmp_path / "raw" / "guest.wav", _gated_track(room_db=-44.0, voice_db=-20.0)
    )
    project = _single_track_project(tmp_path, wav)

    gate_fill.fill_gate_holes(project, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
    fill = project.track_by_id("guest").gate_fill
    assert fill is not None
    assert fill.source is GateFillSource.COMFORT_NOISE
    assert fill.holes == len(HOLES)
    assert fill.level_db == pytest.approx(-44.0, abs=2.0)

    # measure_track_fill (used by mute_bleed) also yields -44 +- 2 dBFS comfort noise.
    loop = gate_fill.measure_track_fill(project, project.track_by_id("guest"))
    assert isinstance(loop, gate_fill.FillLoop)
    assert loop.level_db == pytest.approx(-44.0, abs=2.0)


def test_24db_snr_bleed_and_voiced_candidates_are_still_strictly_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5587 AC2: -40 dBFS correlated peer bleed or unlabelled voice is rejected at 24 dB SNR."""
    monkeypatch.setattr("podcast_mcp.engines.vad_silero.get_shared_vad", lambda: None)
    dur = 12.0
    n = round(dur * SR)

    # Host: -20 dBFS speech, -44 dBFS steady room tone (24 dB SNR).
    # In pause [4.0, 8.0), guest speaks loudly (-18 dBFS) and leaks -40 dBFS onto host.
    # Pause [9.0, 11.5) is clean uncontaminated -44 dBFS room tone.
    host = _pink_noise(n, -44.0, seed=101)
    guest = _pink_noise(n, -66.0, seed=202)
    for a, b in ((0.5, 3.0), (8.2, 8.8)):
        i0, i1 = round(a * SR), round(b * SR)
        host[i0:i1] += _voice(i1 - i0, -20.0, f0=140.0)
    # Modulated peer speech + correlated -40 dBFS bleed in [4.5, 7.5).
    b0, b1 = round(4.5 * SR), round(7.5 * SR)
    t = np.arange(b1 - b0) / SR
    mod = 0.5 + 0.5 * np.sin(2.0 * np.pi * 2.5 * t)
    peer_sig = _voice(b1 - b0, -18.0, f0=210.0) * mod
    guest[b0:b1] += peer_sig
    host[b0:b1] += peer_sig * (10.0 ** (-22.0 / 20.0))  # -40 dBFS correlated bleed

    # Direct periodicity check on steady room vs -40 dBFS voiced speech over -44 dBFS room.
    assert not snr_adaptive.has_voiced_speech_periodicity(
        host[round(9.2 * SR) : round(10.5 * SR)], SR
    )
    assert snr_adaptive.has_voiced_speech_periodicity(host[round(5.0 * SR) : round(6.5 * SR)], SR)

    # Full room_tone_span selection near the bleed pause (6.0 s) must reject [4.5, 7.5) and pick clean air.
    h_wav = _write_pcm_wav(tmp_path / "raw" / "host.wav", host)
    g_wav = _write_pcm_wav(tmp_path / "raw" / "guest.wav", guest)
    project = EpisodeProject.create("bleed24", str(tmp_path))
    for tid, p in (("host", h_wav), ("guest", g_wav)):
        project.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=str(p.relative_to(tmp_path)), duration_sec=dur, sample_rate=SR, channels=1
                ),
            )
        )
        project.clips.append(
            Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=dur, timeline_start=0.0)
        )

    picked = room_tone.room_tone_span(
        project, "host", near_sec=6.0, near_source_id=None, duration_sec=0.5
    )
    assert isinstance(picked, room_tone_pick.OwnQuietSample)
    assert picked.sample.end <= 4.5 or picked.sample.start >= 7.5
    assert picked.sample.rms_db == pytest.approx(-44.0, abs=2.0)

    # If the ONLY quiet region has -40 dBFS correlated bleed (no clean pause), selection must fail.
    bleed_only = host[round(0.5 * SR) : round(8.8 * SR)].copy()
    h2 = _write_pcm_wav(tmp_path / "raw" / "host2.wav", bleed_only)
    project.track_by_id("host").media.path = str(h2.relative_to(tmp_path))
    absent = room_tone.room_tone_span(
        project, "host", near_sec=6.0, near_source_id=None, duration_sec=0.5
    )
    assert isinstance(absent, room_tone_pick.SampleAbsent)


# --- 3. Wide-LRA vs AGC LevelProfile & gated/dominant-speech room_db ---------------


def _lra_track(
    *, block_levels_db: list[float], room_db: float = -75.0, seed: int = 77
) -> np.ndarray:
    """Synthesize speech with 0.6 s phrases at ``block_levels_db`` separated by 0.25 s pauses."""
    phrase_n = round(0.6 * SR)
    pause_n = round(0.25 * SR)
    total_n = len(block_levels_db) * (phrase_n + pause_n) + SR
    out = _pink_noise(total_n, room_db, seed)
    pos = SR // 2
    for lvl in block_levels_db:
        out[pos : pos + phrase_n] += _voice(phrase_n, lvl, f0=150.0)
        pos += phrase_n + pause_n
    return out


def test_wide_lra_keeps_whispered_word_audible_and_agc_tightens_floor() -> None:
    """#5587 AC3: 20 LU speaker keeps -49 dBFS whisper audible; 5 LU AGC tightens floor."""
    # Wide-LRA (~20 LU): phrases span -38 dBFS to -17 dBFS, speech_db ~ -20 dBFS.
    wide_levels = list(np.linspace(-38.5, -17.5, 24))
    wide_audio = _lra_track(block_levels_db=wide_levels, room_db=-75.0, seed=11)
    # Append a -49 dBFS whispered word (29 dB below -20 dBFS speech_db).
    whisper_start = wide_audio.size - round(0.45 * SR)
    whisper_end = wide_audio.size - round(0.15 * SR)
    wide_audio[whisper_start:whisper_end] += _voice(whisper_end - whisper_start, -49.0, f0=160.0)

    wide_profile = level_profile.track_profile(wide_audio.astype(np.float32), SR)
    assert wide_profile.dynamic_range_db is not None
    assert 16.0 <= wide_profile.dynamic_range_db <= 24.0
    assert wide_profile.speech_db == pytest.approx(-20.0, abs=2.0)
    whisper_db = rms_db(wide_audio[whisper_start:whisper_end])
    assert whisper_db == pytest.approx(-49.0, abs=1.0)
    assert wide_profile.audibility_floor_db < whisper_db

    # Heavily compressed AGC (~5 LU): phrases tightly compressed around -20 dBFS.
    agc_levels = list(np.linspace(-25.0, -19.5, 24))
    agc_audio = _lra_track(block_levels_db=agc_levels, room_db=-75.0, seed=12)
    agc_profile = level_profile.track_profile(agc_audio.astype(np.float32), SR)
    assert agc_profile.dynamic_range_db is not None
    assert 3.5 <= agc_profile.dynamic_range_db <= 7.5
    assert agc_profile.audibility_floor_db > wide_profile.audibility_floor_db + 8.0

    # Gain invariance: scaling wide_audio by -18 dB shifts all levels by -18 dB and preserves LRA.
    scaled = (wide_audio * (10.0 ** (-18.0 / 20.0))).astype(np.float32)
    scaled_profile = level_profile.track_profile(scaled, SR)
    assert scaled_profile.dynamic_range_db == pytest.approx(wide_profile.dynamic_range_db, abs=0.2)
    assert scaled_profile.audibility_floor_db == pytest.approx(
        wide_profile.audibility_floor_db - 18.0, abs=0.2
    )


def test_gated_60pct_silence_and_dominant_speech_estimate_real_room_db(tmp_path: Path) -> None:
    """#5587 AC3: 60% silence + live -46 dBFS room estimates -46 +- 3 dBFS; >90% speech stays at room."""
    # Gated track: 60% digital silence, 25% live -46 dBFS room air, 15% -20 dBFS speech.
    n = 20 * SR
    gated = np.zeros(n, dtype=np.float64)
    room = _pink_noise(n, -46.0, seed=31)
    for block_start in (0.5, 5.5, 10.5, 15.5):
        i0, i1 = round(block_start * SR), round((block_start + 2.0) * SR)
        gated[i0:i1] = room[i0:i1]
        v0, v1 = round((block_start + 0.5) * SR), round((block_start + 1.25) * SR)
        gated[v0:v1] += _voice(v1 - v0, -20.0)

    prof = level_profile.track_profile(gated.astype(np.float32), SR)
    assert prof.room_db == pytest.approx(-46.0, abs=3.0)
    assert prof.room_db > DIGITAL_SILENCE_DB + 100.0

    # Same track with -84 dBFS TPDF dither instead of digital zeros still recovers -46 +- 3 dBFS.
    dithered = gated + _tpdf_dither(n, level_db=-84.0, seed=32)
    dith_prof = level_profile.track_profile(dithered.astype(np.float32), SR)
    assert dith_prof.room_db == pytest.approx(-46.0, abs=3.0)

    # Host talks >90% of the time (93% speech at -20 dBFS, 7% room at -56 dBFS).
    talk = _pink_noise(n, -56.0, seed=33)
    for a, b in ((0.0, 9.3), (10.7, 20.0)):
        i0, i1 = round(a * SR), round(b * SR)
        talk[i0:i1] += _voice(i1 - i0, -20.0)
    talk_prof = level_profile.track_profile(talk.astype(np.float32), SR)
    assert talk_prof.room_db == pytest.approx(-56.0, abs=3.0)

    # Record persistence rev 3 preserves dynamic_range_db across cache clears.
    wide_audio = _lra_track(block_levels_db=list(np.linspace(-38.0, -18.0, 24)), room_db=-75.0)
    wav = _write_pcm_wav(tmp_path / "wide.wav", wide_audio)
    records = tmp_path / "records"
    level_profile._FILE_PROFILES.clear()
    first = level_profile.file_level_profile(wav, record_dir=records, write_record=True)
    assert first.dynamic_range_db is not None
    level_profile._FILE_PROFILES.clear()
    reloaded = level_profile.file_level_profile(wav, record_dir=records, write_record=False)
    assert reloaded == first


# --- 4. Committed human-speech fixture validation (#2564) --------------------------


def test_committed_lab_tighten_fixtures_lana_and_caleb(tmp_path: Path) -> None:
    """Real Zoom human speech: Lana gated room_db + Opus holes; Caleb clean room tone."""
    lana = LAB_TIGHTEN / "lana_uh_cluster" / "raw" / "lana.flac"
    caleb = LAB_TIGHTEN / "lana_uh_cluster" / "raw" / "caleb.flac"

    # Lana's hard-gated Zoom track is 84.3% digital silence with only 30-50 ms ±1-LSB fade
    # tails and zero sustained (>=100 ms) open-gate room air -> room_db stays DIGITAL_SILENCE_DB.
    lana_prof = level_profile.file_level_profile(lana)
    assert lana_prof.room_db == DIGITAL_SILENCE_DB
    assert lana_prof.speech_db == pytest.approx(-28.5, abs=2.0)

    # Lana raw FLAC and Opus-transcoded both detect real gate holes cleanly.
    raw_holes = gate_fill.detect_gate_holes(lana)
    assert len(raw_holes.bounds) >= 15
    assert raw_holes.seconds >= 15.0

    lana_opus = _transcode(lana, tmp_path / "lana.opus", "-c:a", "libopus", "-b:a", "48k")
    opus_holes = gate_fill.detect_gate_holes(lana_opus)
    assert len(opus_holes.bounds) >= 15
    assert opus_holes.seconds >= 15.0

    # Caleb's ungated track keeps its real room air (~ -75 dBFS) and has no excessive false holes.
    caleb_prof = level_profile.file_level_profile(caleb)
    assert -82.0 <= caleb_prof.room_db <= -68.0
    caleb_opus = _transcode(caleb, tmp_path / "caleb.opus", "-c:a", "libopus", "-b:a", "48k")
    assert gate_fill.detect_gate_holes(caleb_opus).seconds < 1.0

    # Caleb's workspace picks clean room tone with no voiced speech periodicity.
    ws_dir = tmp_path / "ws"
    shutil.copytree(LAB_TIGHTEN / "lana_uh_cluster", ws_dir)
    from podcast_mcp.models import load_project

    proj = load_project(ws_dir / "episode.sharecut")
    picked = room_tone.room_tone_span(
        proj, "caleb", near_sec=14.2, near_source_id=None, duration_sec=0.25
    )
    assert isinstance(picked, room_tone_pick.OwnQuietSample)
    seg = load_mono_full(ws_dir / "raw" / "caleb.flac", sample_rate=SR)[
        round(picked.sample.start * SR) : round(picked.sample.end * SR)
    ]
    assert not snr_adaptive.has_voiced_speech_periodicity(seg, SR)


def test_committed_lab_bleed_fixture_rejects_real_peer_bleed(tmp_path: Path) -> None:
    """Real Zoom mic pair in lab_bleed: Audra's voice leaking onto Caleb's mic is rejected."""
    audra = LAB_BLEED / "audra_only_intro-audra.flac"
    caleb = LAB_BLEED / "audra_only_intro-caleb.flac"

    # Audra's real voice bleeding onto Caleb's mic triggers speech-band voiced periodicity.
    caleb_audio = load_mono_full(caleb, sample_rate=SR)
    assert snr_adaptive.has_voiced_speech_periodicity(
        caleb_audio[round(0.5 * SR) : round(2.0 * SR)], SR
    )

    # Peer-envelope correlation (_no_foreign_voice) rejects the bleed window on the pair.
    (tmp_path / "raw").mkdir(parents=True)
    shutil.copyfile(audra, tmp_path / "raw" / "audra.flac")
    shutil.copyfile(caleb, tmp_path / "raw" / "caleb.flac")
    dur = caleb_audio.size / SR
    proj = EpisodeProject.create("lab_bleed_check", str(tmp_path))
    for tid in ("audra", "caleb"):
        proj.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{tid}.flac", duration_sec=dur, sample_rate=SR, channels=1
                ),
            )
        )
        proj.clips.append(
            Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=dur, timeline_start=0.0)
        )

    clear = room_tone_pick._no_foreign_voice(proj, "caleb")
    assert clear((0.5, 2.0)) is None

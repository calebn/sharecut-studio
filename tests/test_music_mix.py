"""Unit and real-FFmpeg acceptance tests for #5581 music mix loudness staging, ducking, and short-clip fades."""

from __future__ import annotations

import json
import math
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.ducking import plan_ducking
from podcast_mcp.engines import music_mix as music_mix_engine
from podcast_mcp.engines.ducking import GENERATED_PREFIX, EnvPoint, dialogue_activity
from podcast_mcp.engines.envelope_fades import fade_targets
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.music_mix import (
    MIX_DUCK_GENERATED_PREFIX,
    detect_dialogue_speech_spans,
    detect_wav_speech_spans,
    extract_integrated_lufs,
    prepare_music_tracks,
)
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import SEGMENT_SOURCE_PREFIX

SAMPLE_RATE = 48_000


def _write_mono_wav(path: Path, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = np.round(clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())
    return path


def _read_wav_float(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        width = wav.getsampwidth()
        channels = wav.getnchannels()
        assert width == 2
        raw = wav.readframes(wav.getnframes())
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


def _window_rms(samples: np.ndarray, rate: int, start_sec: float, end_sec: float) -> float:
    lo = max(0, round(start_sec * rate))
    hi = min(samples.size, round(end_sec * rate))
    seg = samples[lo:hi]
    assert seg.size > 0
    return float(np.sqrt(np.mean(seg**2)))


def _window_lufs(
    eng: FFmpegEngine, path: Path, start_sec: float, end_sec: float, tmp_dir: Path
) -> float:
    samples, rate = _read_wav_float(path)
    lo = max(0, round(start_sec * rate))
    hi = min(samples.size, round(end_sec * rate))
    snippet = tmp_dir / f"win_{start_sec:.2f}_{end_sec:.2f}.wav"
    _write_mono_wav(snippet, samples[lo:hi], rate)
    rep = eng.measure_loudness_full(snippet)
    assert rep is not None and rep["integrated_lufs"] is not None
    return float(rep["integrated_lufs"])


def _calibrated_signal(
    eng: FFmpegEngine,
    raw_samples: np.ndarray,
    target_lufs: float,
    tmp_dir: Path,
    name: str,
) -> np.ndarray:
    """Scale ``raw_samples`` so EBU R128 integrated loudness matches ``target_lufs``."""
    probe_wav = _write_mono_wav(tmp_dir / f"{name}_probe.wav", raw_samples)
    rep = eng.measure_loudness_full(probe_wav)
    assert rep is not None and rep["integrated_lufs"] is not None
    gain = 10.0 ** ((target_lufs - float(rep["integrated_lufs"])) / 20.0)
    return np.clip(raw_samples * gain, -0.99, 0.99)


def _create_project(
    tmp_path: Path,
    *,
    dialogue_wav: Path | None,
    music_wav: Path,
    music_role: TrackRole = TrackRole.MUSIC,
    transcript_words: list[TranscriptWord] | None = None,
) -> EpisodeProject:
    root = tmp_path / "ep"
    project = EpisodeProject.create("music_mix_test", str(root))
    project.ensure_dirs()
    tracks: list[Track] = []
    clips: list[Clip] = []
    max_dur = 0.0

    if dialogue_wav is not None:
        dst = root / "raw" / "host.wav"
        dst.write_bytes(dialogue_wav.read_bytes())
        d_samples, d_rate = _read_wav_float(dst)
        d_dur = d_samples.size / d_rate
        max_dur = max(max_dur, d_dur)
        tracks.append(
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                speaker="Host",
                media=MediaAsset(
                    path="raw/host.wav", duration_sec=d_dur, sample_rate=d_rate, channels=1
                ),
            )
        )
        clips.append(
            Clip(
                id="c-host", track_id="host", source_start=0.0, source_end=d_dur, timeline_start=0.0
            )
        )

    m_dst = root / "raw" / "music.wav"
    m_dst.write_bytes(music_wav.read_bytes())
    m_samples, m_rate = _read_wav_float(m_dst)
    m_dur = m_samples.size / m_rate
    max_dur = max(max_dur, m_dur)
    tracks.append(
        Track(
            id="music",
            label="Music",
            role=music_role,
            media=MediaAsset(
                path="raw/music.wav", duration_sec=m_dur, sample_rate=m_rate, channels=1
            ),
        )
    )
    clips.append(
        Clip(id="c-music", track_id="music", source_start=0.0, source_end=m_dur, timeline_start=0.0)
    )

    project.timeline.tracks = tracks
    project.timeline.clips = clips
    project.timeline.duration_sec = max_dur
    if transcript_words is not None and dialogue_wav is not None:
        project.transcripts = [Transcript(track_id="host", words=transcript_words)]
    path = save_project(project)
    return load_project(path)


@pytest.fixture
def engine_ready() -> FFmpegEngine:
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    return eng


# --- Acceptance Test 1: Short stinger real FFmpeg render -----------------------------------


def test_short_stinger_renders_clean_proportional_triangle_without_muting(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    """1.0 s stinger with fade_in=2.0, fade_out=2.0 renders a symmetric triangle, never muted."""
    t = np.arange(SAMPLE_RATE) / float(SAMPLE_RATE)
    peak_amp = 10.0 ** (-12.0 / 20.0)  # -12 dBFS sine peak
    stinger = peak_amp * np.sin(2.0 * math.pi * 440.0 * t)
    stinger_wav = _write_mono_wav(tmp_path / "stinger.wav", stinger)

    project = _create_project(
        tmp_path, dialogue_wav=None, music_wav=stinger_wav, music_role=TrackRole.INTRO
    )
    defaults = load_defaults()
    defaults["mix"]["fade_in_sec"] = 2.0
    defaults["mix"]["fade_out_sec"] = 2.0

    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)

    env = project.volume_envelope_for("music")
    assert env is not None
    assert [(p.time, p.value) for p in env.points] == [
        (0.0, 0.0),
        (0.5, 1.0),
        (0.5, 1.0),
        (1.0, 0.0),
    ]

    rendered = json.loads((project.artifacts_dir() / "track_outputs.json").read_text())
    samples, rate = _read_wav_float(Path(rendered["music"]))
    assert float(np.max(np.abs(samples))) <= 1.0

    # Linear triangle 0 -> 1 -> 0 applied to sine of peak A has overall RMS = (A / sqrt(2)) / sqrt(3).
    expected_rms = (peak_amp / math.sqrt(2.0)) / math.sqrt(3.0)
    total_rms = float(np.sqrt(np.mean(samples**2)))
    assert total_rms > 0.0
    assert abs(20.0 * math.log10(total_rms / expected_rms)) <= 1.5

    q1 = _window_rms(samples, rate, 0.0, 0.25)
    q2 = _window_rms(samples, rate, 0.25, 0.50)
    q3 = _window_rms(samples, rate, 0.50, 0.75)
    q4 = _window_rms(samples, rate, 0.75, 1.00)
    assert 0.0 < q1 < q2
    assert q3 > q4 > 0.0
    assert abs(20.0 * math.log10(q2 / q3)) <= 1.0

    premix_samples, _ = _read_wav_float(premix_path(project))
    assert float(np.max(np.abs(premix_samples))) <= 1.0
    assert float(np.sqrt(np.mean(premix_samples**2))) > 0.0


# --- Acceptance Test 2: Loudness-staged music + dialogue ducking real FFmpeg render --------


@pytest.mark.parametrize(
    ("fade_in", "fade_out", "intro_win", "speech_win", "outro_win"),
    [
        (0.5, 0.5, (1.0, 2.5), (3.5, 7.5), (9.3, 10.3)),
        (2.0, 3.0, (2.0, 2.6), (3.5, 7.5), (9.2, 9.8)),
    ],
    ids=["short_fades", "default_fades"],
)
def test_loudness_staged_music_ducks_under_dialogue_and_rises_in_intro_outro(
    tmp_path: Path,
    engine_ready: FFmpegEngine,
    fade_in: float,
    fade_out: float,
    intro_win: tuple[float, float],
    speech_win: tuple[float, float],
    outro_win: tuple[float, float],
) -> None:
    """-9 LUFS music bed under -20 LUFS dialogue lands at -38 LUFS under VO and -28 LUFS unducked."""
    dur = 11.0
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n) / float(SAMPLE_RATE)

    # Rich music bed (harmonic chord) calibrated to -9 LUFS.
    raw_music = (
        0.5 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.3 * np.sin(2.0 * math.pi * 330.0 * t)
        + 0.2 * np.sin(2.0 * math.pi * 440.0 * t)
    )
    music_sig = _calibrated_signal(engine_ready, raw_music, -9.0, tmp_path, "music")
    music_wav = _write_mono_wav(tmp_path / "music_bed.wav", music_sig)

    # Dialogue: 0-3 s silence, 3-8 s speech-band signal at -20 LUFS, 8-11 s silence.
    speech_len = int(5.0 * SAMPLE_RATE)
    ts = np.arange(speech_len) / float(SAMPLE_RATE)
    raw_speech = (
        0.6 * np.sin(2.0 * math.pi * 180.0 * ts)
        + 0.3 * np.sin(2.0 * math.pi * 520.0 * ts)
        + 0.1 * np.sin(2.0 * math.pi * 1200.0 * ts)
    )
    speech_sig = _calibrated_signal(engine_ready, raw_speech, -20.0, tmp_path, "speech")
    dialogue_sig = np.zeros(n, dtype=np.float64)
    dialogue_sig[int(3.0 * SAMPLE_RATE) : int(8.0 * SAMPLE_RATE)] = speech_sig
    dialogue_wav = _write_mono_wav(tmp_path / "dialogue.wav", dialogue_sig)

    project = _create_project(tmp_path, dialogue_wav=dialogue_wav, music_wav=music_wav)
    defaults = load_defaults()
    defaults["mix"]["music_under_vo_db"] = -18.0
    defaults["mix"]["duck_db"] = -10.0
    defaults["mix"]["fade_in_sec"] = fade_in
    defaults["mix"]["fade_out_sec"] = fade_out

    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)

    music_track = project.track_by_id("music")
    assert music_track is not None
    # -9 LUFS staged to -28 LUFS unducked -> gain_db ~ -19.0 dB.
    assert abs(music_track.gain_db - (-19.0)) <= 1.5
    assert music_track.fader_db == 0.0

    env = project.volume_envelope_for("music")
    assert env is not None
    assert any(p.id.startswith(MIX_DUCK_GENERATED_PREFIX) for p in env.points)

    rendered = json.loads((project.artifacts_dir() / "track_outputs.json").read_text())
    stem_path = Path(rendered["music"])
    stem_samples, rate = _read_wav_float(stem_path)
    assert float(np.max(np.abs(stem_samples))) <= 1.0

    # Measure effective music level in each window (stem LUFS + track.output_gain_db).
    gain_db = music_track.output_gain_db
    intro_lufs = _window_lufs(engine_ready, stem_path, *intro_win, tmp_path) + gain_db
    speech_lufs = _window_lufs(engine_ready, stem_path, *speech_win, tmp_path) + gain_db
    outro_lufs = _window_lufs(engine_ready, stem_path, *outro_win, tmp_path) + gain_db

    # Under speech: dialogue (-20 LUFS) + music_under_vo_db (-18 dB) = -38 LUFS (±2 dB).
    assert abs(speech_lufs - (-38.0)) <= 2.0
    if fade_in <= 1.0:
        # Short edge fades leave full unducked intro/outro plateau at -28 LUFS (±2 dB).
        assert abs(intro_lufs - (-28.0)) <= 2.0
        assert abs((intro_lufs - speech_lufs) - 10.0) <= 2.0
        assert abs(outro_lufs - (-28.0)) <= 2.0
        assert abs((outro_lufs - speech_lufs) - 10.0) <= 2.0
    else:
        # With default 2.0 s / 3.0 s fades, intro is still noticeably louder than speech window.
        assert intro_lufs - speech_lufs >= 6.0

    # Premix: zero clipping, smooth ramp across attack (2.75-3.0s) and release (8.35-9.15s).
    premix_samples, premix_rate = _read_wav_float(premix_path(project))
    assert float(np.max(np.abs(premix_samples))) <= 1.0
    attack_slice = stem_samples[int(2.6 * rate) : int(3.2 * rate)]
    release_slice = stem_samples[int(8.2 * rate) : int(9.3 * rate)]
    # Max sample-to-sample jump on a 440 Hz tone at 48 kHz is ~2*pi*440/48000*peak (~0.06), no click.
    assert float(np.max(np.abs(np.diff(attack_slice)))) < 0.2
    assert float(np.max(np.abs(np.diff(release_slice)))) < 0.2
    # Premix during intro music-only window reflects music at ~-28 LUFS (short fades).
    if fade_in <= 1.0:
        premix_intro = _window_lufs(engine_ready, premix_path(project), *intro_win, tmp_path)
        assert abs(premix_intro - (-28.0)) <= 2.0
        assert premix_rate == SAMPLE_RATE


# --- Edge cases & contracts ----------------------------------------------------------------


def test_duck_db_zero_stages_music_flat_without_dips(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    dur = 8.0
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n) / float(SAMPLE_RATE)
    music_sig = _calibrated_signal(
        engine_ready, np.sin(2.0 * math.pi * 330.0 * t), -10.0, tmp_path, "m"
    )
    speech_sig = _calibrated_signal(
        engine_ready,
        np.sin(2.0 * math.pi * 220.0 * np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE),
        -20.0,
        tmp_path,
        "s",
    )
    dialogue_sig = np.zeros(n, dtype=np.float64)
    dialogue_sig[2 * SAMPLE_RATE : 5 * SAMPLE_RATE] = speech_sig

    project = _create_project(
        tmp_path,
        dialogue_wav=_write_mono_wav(tmp_path / "d.wav", dialogue_sig),
        music_wav=_write_mono_wav(tmp_path / "m.wav", music_sig),
    )
    defaults = load_defaults()
    defaults["mix"]["music_under_vo_db"] = -18.0
    defaults["mix"]["duck_db"] = 0.0
    defaults["mix"]["fade_in_sec"] = 0.5
    defaults["mix"]["fade_out_sec"] = 0.5

    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)

    music_track = project.track_by_id("music")
    assert music_track is not None
    # -10 LUFS staged directly to -38 LUFS -> gain_db ~ -28.0 dB.
    assert abs(music_track.gain_db - (-28.0)) <= 1.5
    env = project.volume_envelope_for("music")
    assert env is not None
    assert not any(p.id.startswith(MIX_DUCK_GENERATED_PREFIX) for p in env.points)
    assert len(env.points) == 4


def test_mix_with_music_is_idempotent_and_invalidates_on_config_change(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    dur = 8.0
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n) / float(SAMPLE_RATE)
    music_sig = _calibrated_signal(
        engine_ready, np.sin(2.0 * math.pi * 330.0 * t), -10.0, tmp_path, "m"
    )
    speech_sig = _calibrated_signal(
        engine_ready,
        np.sin(2.0 * math.pi * 220.0 * np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE),
        -20.0,
        tmp_path,
        "s",
    )
    dialogue_sig = np.zeros(n, dtype=np.float64)
    dialogue_sig[2 * SAMPLE_RATE : 5 * SAMPLE_RATE] = speech_sig

    project = _create_project(
        tmp_path,
        dialogue_wav=_write_mono_wav(tmp_path / "d.wav", dialogue_sig),
        music_wav=_write_mono_wav(tmp_path / "m.wav", music_sig),
    )
    defaults = load_defaults()
    defaults["mix"]["fade_in_sec"] = 0.5
    defaults["mix"]["fade_out_sec"] = 0.5

    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    first = steps.mix_with_music(project, defaults)
    assert "tracks mixed" in first

    gain_1 = project.track_by_id("music").gain_db
    pts_1 = [(p.id, p.time, p.value) for p in project.volume_envelope_for("music").points]
    mtime_1 = premix_path(project).stat().st_mtime_ns

    second = steps.mix_with_music(project, defaults)
    assert second == "reused premix.wav"
    assert project.track_by_id("music").gain_db == gain_1
    assert [(p.id, p.time, p.value) for p in project.volume_envelope_for("music").points] == pts_1
    assert premix_path(project).stat().st_mtime_ns == mtime_1

    # Changing mix.music_under_vo_db updates gain_db and remixes.
    louder = {**defaults, "mix": {**defaults["mix"], "music_under_vo_db": -12.0}}
    third = steps.mix_with_music(project, louder)
    assert third != "reused premix.wav"
    assert project.track_by_id("music").gain_db == pytest.approx(gain_1 + 6.0, abs=0.1)

    # Changing mix.duck_db updates duck envelope and gain staging.
    deeper = {**louder, "mix": {**louder["mix"], "duck_db": -16.0}}
    fourth = steps.mix_with_music(project, deeper)
    assert fourth != "reused premix.wav"
    pts_4 = [(p.id, p.time, p.value) for p in project.volume_envelope_for("music").points]
    assert pts_4 != pts_1
    assert project.track_by_id("music").gain_db == pytest.approx(gain_1 + 12.0, abs=0.1)


def test_preserves_user_authored_points_and_fader_db(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    dur = 8.0
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n) / float(SAMPLE_RATE)
    music_sig = _calibrated_signal(
        engine_ready, np.sin(2.0 * math.pi * 330.0 * t), -10.0, tmp_path, "m"
    )
    speech_sig = _calibrated_signal(
        engine_ready,
        np.sin(2.0 * math.pi * 220.0 * np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE),
        -20.0,
        tmp_path,
        "s",
    )
    dialogue_sig = np.zeros(n, dtype=np.float64)
    dialogue_sig[2 * SAMPLE_RATE : 5 * SAMPLE_RATE] = speech_sig

    project = _create_project(
        tmp_path,
        dialogue_wav=_write_mono_wav(tmp_path / "d.wav", dialogue_sig),
        music_wav=_write_mono_wav(tmp_path / "m.wav", music_sig),
    )
    music_track = project.track_by_id("music")
    assert music_track is not None
    music_track.fader_db = -3.5
    user_point = AutomationPoint(id="user-dip", time=6.5, value=0.6)
    project.automation_envelopes.append(AutomationEnvelope(track_id="music", points=[user_point]))

    defaults = load_defaults()
    defaults["mix"]["fade_in_sec"] = 0.5
    defaults["mix"]["fade_out_sec"] = 0.5
    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)

    assert music_track.fader_db == -3.5
    env = project.volume_envelope_for("music")
    assert env is not None
    assert user_point in env.points


@pytest.mark.parametrize("kind", ["silent", "sub_400ms"])
def test_unmeasurable_music_clip_skips_staging_without_crashing_or_muting(
    tmp_path: Path, engine_ready: FFmpegEngine, kind: str
) -> None:
    if kind == "silent":
        music_sig = np.zeros(SAMPLE_RATE, dtype=np.float64)
    else:
        t = np.arange(int(0.2 * SAMPLE_RATE)) / float(SAMPLE_RATE)
        music_sig = 0.25 * np.sin(2.0 * math.pi * 440.0 * t)
    dialogue_sig = 0.1 * np.sin(2.0 * math.pi * 220.0 * np.arange(2 * SAMPLE_RATE) / SAMPLE_RATE)

    project = _create_project(
        tmp_path,
        dialogue_wav=_write_mono_wav(tmp_path / "d.wav", dialogue_sig),
        music_wav=_write_mono_wav(tmp_path / "m.wav", music_sig),
    )
    defaults = load_defaults()
    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)

    music_track = project.track_by_id("music")
    assert music_track is not None
    assert music_track.gain_db == 0.0
    if kind == "sub_400ms":
        rendered = json.loads((project.artifacts_dir() / "track_outputs.json").read_text())
        samples, _ = _read_wav_float(Path(rendered["music"]))
        assert float(np.sqrt(np.mean(samples**2))) > 0.0


def test_transcript_spans_take_priority_over_acoustic_fallback(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    dur = 8.0
    n = int(dur * SAMPLE_RATE)
    # Acoustic energy is at 5-7 s, while transcript word is at 1-2 s.
    dialogue_sig = np.zeros(n, dtype=np.float64)
    ts = np.arange(2 * SAMPLE_RATE) / float(SAMPLE_RATE)
    dialogue_sig[5 * SAMPLE_RATE : 7 * SAMPLE_RATE] = 0.2 * np.sin(2.0 * math.pi * 220.0 * ts)
    music_sig = 0.2 * np.sin(2.0 * math.pi * 330.0 * np.arange(n) / SAMPLE_RATE)

    project = _create_project(
        tmp_path,
        dialogue_wav=_write_mono_wav(tmp_path / "d.wav", dialogue_sig),
        music_wav=_write_mono_wav(tmp_path / "m.wav", music_sig),
        transcript_words=[TranscriptWord(text="hello", start=1.0, end=2.0)],
    )
    defaults = load_defaults()
    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    rendered = json.loads((project.artifacts_dir() / "track_outputs.json").read_text())

    with_transcript = detect_dialogue_speech_spans(project, rendered)
    assert with_transcript.spans == [(1.0, 2.0)]

    project.transcripts = []
    acoustic_only = detect_dialogue_speech_spans(project, rendered)
    assert len(acoustic_only.spans) == 1
    assert acoustic_only.spans[0][0] == pytest.approx(5.0, abs=0.1)
    assert acoustic_only.spans[0][1] == pytest.approx(7.0, abs=0.1)


def _tone(dur: float, *at: tuple[float, float]) -> np.ndarray:
    signal = np.zeros(int(dur * SAMPLE_RATE), dtype=np.float64)
    for start, end in at:
        n = int((end - start) * SAMPLE_RATE)
        lo = int(start * SAMPLE_RATE)
        signal[lo : lo + n] = 0.2 * np.sin(2.0 * math.pi * 220.0 * np.arange(n) / SAMPLE_RATE)
    return signal


def _with_a_guest(tmp_path: Path) -> tuple[EpisodeProject, dict[str, str]]:
    """The host has a transcript, with a word at 1 to 2 s; the guest has none and talks at 5 to 7 s."""
    project = _create_project(
        tmp_path,
        dialogue_wav=_write_mono_wav(tmp_path / "d.wav", _tone(8.0, (1, 2), (3, 4))),
        music_wav=_write_mono_wav(tmp_path / "m.wav", _tone(8.0, (0, 8))),
        transcript_words=[TranscriptWord(text="hello", start=1.0, end=2.0)],
    )
    raw = _write_mono_wav(tmp_path / "ep" / "raw" / "guest.wav", _tone(8.0, (5, 7)))
    media = MediaAsset(path="raw/guest.wav", duration_sec=8.0, sample_rate=SAMPLE_RATE, channels=1)
    project.tracks.append(
        Track(id="guest", label="Guest", role=TrackRole.DIALOGUE, speaker="Guest", media=media)
    )
    clip = project.clips[0].model_copy(update={"id": "c-guest", "track_id": "guest"})
    project.clips.append(clip)
    return project, {"host": str(tmp_path / "d.wav"), "guest": str(raw)}


def test_a_speaker_without_a_transcript_is_heard_beside_one_who_has_words(tmp_path: Path) -> None:
    project, rendered = _with_a_guest(tmp_path)
    spans = detect_dialogue_speech_spans(project, rendered).spans
    # The host's sound at 3 to 4 s is no word, so it counts as none.
    assert spans == [(1.0, 2.0), (pytest.approx(5.0, abs=0.1), pytest.approx(7.0, abs=0.1))]

    project.transcripts.append(Transcript(track_id="guest", words=[]))
    assert detect_dialogue_speech_spans(project, rendered).spans == [(1.0, 2.0)]


def test_steady_noise_of_a_speaker_without_a_transcript_is_no_speech(tmp_path: Path) -> None:
    project, rendered = _with_a_guest(tmp_path)
    noise = np.random.default_rng(1449).normal(0.0, 10 ** (-65 / 20), 8 * SAMPLE_RATE)
    _write_mono_wav(Path(rendered["guest"]), noise)
    assert detect_dialogue_speech_spans(project, rendered).spans == [(1.0, 2.0)]


def test_only_the_part_that_has_no_transcript_is_heard(tmp_path: Path) -> None:
    """A saved read that was put into the host's lane, as from another recording."""
    project, rendered = _with_a_guest(tmp_path)
    [host] = [c for c in project.clips if c.track_id == "host"]
    [read] = [c for c in project.clips if c.track_id == "guest"]
    project.sources.append(SourceRecording(id="read", path="raw/guest.wav", duration_sec=8.0))
    host.source_end = 4.5
    read.track_id, read.source_id, read.source_start, read.timeline_start = "host", "read", 5.0, 5.0
    host_stem = _write_mono_wav(tmp_path / "stem.wav", _tone(8.0, (1, 2), (3, 4), (5, 7)))
    project.tracks = [t for t in project.tracks if t.id != "guest"]
    spans = detect_dialogue_speech_spans(project, {**rendered, "host": str(host_stem)}).spans
    assert spans == [(1.0, 2.0), (pytest.approx(5.0, abs=0.1), pytest.approx(7.0, abs=0.1))]


def test_words_go_with_a_clip_that_was_dragged_to_another_lane(tmp_path: Path) -> None:
    project, _rendered = _with_a_guest(tmp_path)
    project.transcripts.append(
        Transcript(track_id="guest", words=[TranscriptWord(text="hi", start=6.0, end=6.5)])
    )
    [host] = [c for c in project.clips if c.track_id == "host"]
    project.sources.append(SourceRecording(id="host-file", path="raw/host.wav", duration_sec=8.0))
    host.track_id, host.source_id, host.timeline_start = "guest", "host-file", 10.0
    assert dialogue_activity(project, ["host", "guest"]) == [(6.0, 6.5), (11.0, 12.0)]
    assert plan_ducking(project, {}, load_defaults())


def test_a_dragged_clip_of_a_file_with_two_speakers_has_the_words_of_both(tmp_path: Path) -> None:
    project, _rendered = _with_a_guest(tmp_path)
    host, guest, music = (
        next(t for t in project.tracks if t.id == name) for name in ("host", "guest", "music")
    )
    guest.media = host.media
    project.transcripts.append(
        Transcript(track_id="guest", words=[TranscriptWord(text="hi", start=6.0, end=6.5)])
    )
    project.tracks = [host, guest, music, host.model_copy(update={"id": "third", "media": None})]
    project.sources.append(SourceRecording(id="room", path="raw/host.wav", duration_sec=8.0))
    [clip] = [c for c in project.clips if c.track_id == "guest"]
    project.clips = [clip]
    clip.track_id, clip.source_id, clip.timeline_start = "third", "room", 10.0
    assert dialogue_activity(project, ["third"]) == [(11.0, 12.0), (16.0, 16.5)]


def test_a_saved_segment_does_not_set_the_level_of_the_music(tmp_path: Path) -> None:
    project, rendered = _with_a_guest(tmp_path)

    class Meter:
        def measure_loudness_full(self, stem: Path) -> dict[str, float]:
            return {"integrated_lufs": -38.0 if stem.stem == "guest" else -20.0}

    def level() -> float | None:
        return music_mix_engine.measure_dialogue_lufs(project, rendered, Meter(), {}).lufs

    both = level()
    assert both is not None and both < -21.0
    # A voice on a lane that was added by hand, which has no recording of its own.
    guest = project.track_by_id("guest")
    assert guest is not None
    guest.media = None
    assert level() == both

    [clip] = [clip for clip in project.clips if clip.track_id == "guest"]
    clip.source_id = f"{SEGMENT_SOURCE_PREFIX}abc"
    assert level() == pytest.approx(-20.0)


def test_extract_integrated_lufs_guards_bool_mock_and_sentinel() -> None:
    assert extract_integrated_lufs(None) == (None, False)
    assert extract_integrated_lufs({"integrated_lufs": True}) == (None, False)
    assert extract_integrated_lufs({"integrated_lufs": math.nan}) == (None, False)
    assert extract_integrated_lufs(
        {"integrated_lufs": -70.0, "integrated_threshold_lufs": 0.0}
    ) == (None, True)
    assert extract_integrated_lufs(
        {"integrated_lufs": -20.5, "integrated_threshold_lufs": -30.5}
    ) == (-20.5, False)


def test_fade_targets_edge_cases_and_volume_expression_zero_fades() -> None:
    assert fade_targets(0.0, 2.0, 3.0) == []
    assert fade_targets(-1.0, 2.0, 3.0) == []
    assert fade_targets(1.0, 2.0, 2.0) == [
        ("in0", 0.0, 0.0),
        ("in1", 0.5, 1.0),
        ("out0", 0.5, 1.0),
        ("out1", 1.0, 0.0),
    ]
    assert fade_targets(10.0, 0.0, 0.0) == [
        ("in0", 0.0, 0.0),
        ("in1", 0.0, 1.0),
        ("out0", 10.0, 1.0),
        ("out1", 10.0, 0.0),
    ]
    eng = FFmpegEngine()
    pts = [
        AutomationPoint(id=f"p{i}", time=t, value=v)
        for i, (_, t, v) in enumerate(fade_targets(10.0, 0.0, 0.0))
    ]
    expr = eng._volume_expression(AutomationEnvelope(track_id="m", points=pts))
    # Segment between (0.0, 1.0) and (10.0, 1.0) has slope 0 and evaluates to 1.0 across [0, 10).
    assert "1.0+(t-0.0)*0.0" in expr
    assert detect_wav_speech_spans(Path("/nonexistent/file.wav")) == ([], False)
    assert EnvPoint("a", 0.0, 1.0).value == 1.0


# --- B1: Studio inspector dry-run & explicit ApplyDucking loudness staging -----------------


def _make_calibrated_dialogue_and_music(
    tmp_path: Path, eng: FFmpegEngine, *, dur: float = 11.0
) -> tuple[Path, Path, list[TranscriptWord]]:
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n) / float(SAMPLE_RATE)
    raw_music = (
        0.5 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.3 * np.sin(2.0 * math.pi * 330.0 * t)
        + 0.2 * np.sin(2.0 * math.pi * 440.0 * t)
    )
    music_sig = _calibrated_signal(eng, raw_music, -9.0, tmp_path, "b1_music")
    music_wav = _write_mono_wav(tmp_path / "b1_music.wav", music_sig)

    speech_len = int(5.0 * SAMPLE_RATE)
    ts = np.arange(speech_len) / float(SAMPLE_RATE)
    raw_speech = (
        0.6 * np.sin(2.0 * math.pi * 180.0 * ts)
        + 0.3 * np.sin(2.0 * math.pi * 520.0 * ts)
        + 0.1 * np.sin(2.0 * math.pi * 1200.0 * ts)
    )
    speech_sig = _calibrated_signal(eng, raw_speech, -20.0, tmp_path, "b1_speech")
    dialogue_sig = np.zeros(n, dtype=np.float64)
    dialogue_sig[int(3.0 * SAMPLE_RATE) : int(8.0 * SAMPLE_RATE)] = speech_sig
    dialogue_wav = _write_mono_wav(tmp_path / "b1_dialogue.wav", dialogue_sig)

    words = [
        TranscriptWord(text="hello", start=3.0, end=5.5),
        TranscriptWord(text="world", start=5.5, end=8.0),
    ]
    return dialogue_wav, music_wav, words


def test_plan_ducking_after_mix_with_music_reports_zero_replaced_generated(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    """Fresh mix_with_music auto-ducking must not trigger Studio's stale-ducking warning."""
    dialogue_wav, music_wav, words = _make_calibrated_dialogue_and_music(tmp_path, engine_ready)
    project = _create_project(
        tmp_path,
        dialogue_wav=dialogue_wav,
        music_wav=music_wav,
        transcript_words=words,
    )
    defaults = load_defaults()
    defaults["mix"]["fade_in_sec"] = 0.5
    defaults["mix"]["fade_out_sec"] = 0.5

    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)

    env = project.volume_envelope_for("music")
    assert env is not None
    assert any(p.id.startswith(MIX_DUCK_GENERATED_PREFIX) for p in env.points)

    plans = plan_ducking(project, {}, defaults)
    assert len(plans.tracks) == 1
    track_plan = plans.tracks[0]
    assert track_plan.plan.replaced_generated == 0
    assert not any(p.id.startswith(MIX_DUCK_GENERATED_PREFIX) for p in track_plan.plan.points)
    assert any(p.id.startswith(GENERATED_PREFIX) for p in track_plan.plan.points)


@pytest.mark.parametrize("order", ["before", "after"])
@pytest.mark.parametrize("duck_db", [-10.0, 0.0])
def test_explicit_apply_ducking_with_mix_lands_at_music_under_vo_without_double_attenuation(
    tmp_path: Path,
    engine_ready: FFmpegEngine,
    order: str,
    duck_db: float,
) -> None:
    """ApplyDucking before or after mix_with_music lands at -38 LUFS (~18 dB under -20 LUFS VO)."""
    dialogue_wav, music_wav, words = _make_calibrated_dialogue_and_music(tmp_path, engine_ready)
    project = _create_project(
        tmp_path,
        dialogue_wav=dialogue_wav,
        music_wav=music_wav,
        transcript_words=words,
    )
    project_file = save_project(project)
    defaults = load_defaults()
    defaults["mix"]["music_under_vo_db"] = -18.0
    defaults["mix"]["duck_db"] = duck_db
    defaults["mix"]["fade_in_sec"] = 0.5
    defaults["mix"]["fade_out_sec"] = 0.5

    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)

    if order == "before":
        save_project(project, project_file)
        res = submit_host_command_result(str(project_file), "ApplyDucking", {})
        assert res["applied"] is True
        project = load_project(project_file)
        steps.mix_with_music(project, defaults)
    else:
        steps.mix_with_music(project, defaults)
        save_project(project, project_file)
        res = submit_host_command_result(str(project_file), "ApplyDucking", {})
        assert res["applied"] is True
        project = load_project(project_file)
        steps.mix_with_music(project, defaults)

    music_track = project.track_by_id("music")
    assert music_track is not None
    # Unducked unity staged to dialogue_lufs (-20 LUFS) from -9 LUFS music -> gain_db ~ -11 dB.
    assert abs(music_track.gain_db - (-11.0)) <= 1.5
    env = project.volume_envelope_for("music")
    assert env is not None
    assert any(p.id.startswith(GENERATED_PREFIX) for p in env.points)
    assert not any(p.id.startswith(MIX_DUCK_GENERATED_PREFIX) for p in env.points)

    rendered = json.loads((project.artifacts_dir() / "track_outputs.json").read_text())
    stem_file = Path(rendered["music"])
    speech_lufs = (
        _window_lufs(engine_ready, stem_file, 3.5, 7.5, tmp_path) + music_track.output_gain_db
    )
    # Dialogue (-20 LUFS) + music_under_vo_db (-18 dB) = -38.0 LUFS (±2.0 dB), never -46/-56 LUFS.
    assert abs(speech_lufs - (-38.0)) <= 2.0


def test_explicit_apply_ducking_custom_depth_lands_at_dialogue_plus_depth(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    dialogue_wav, music_wav, words = _make_calibrated_dialogue_and_music(tmp_path, engine_ready)
    project = _create_project(
        tmp_path,
        dialogue_wav=dialogue_wav,
        music_wav=music_wav,
        transcript_words=words,
    )
    project_file = save_project(project)
    defaults = load_defaults()
    defaults["mix"]["fade_in_sec"] = 0.5
    defaults["mix"]["fade_out_sec"] = 0.5

    steps.ingest_tracks(project, defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)
    save_project(project, project_file)
    res = submit_host_command_result(str(project_file), "ApplyDucking", {"depth_db": -12.0})
    assert res["applied"] is True
    project = load_project(project_file)
    steps.mix_with_music(project, defaults)

    music_track = project.track_by_id("music")
    assert music_track is not None
    rendered = json.loads((project.artifacts_dir() / "track_outputs.json").read_text())
    speech_lufs = (
        _window_lufs(engine_ready, Path(rendered["music"]), 3.5, 7.5, tmp_path)
        + music_track.output_gain_db
    )
    # Dialogue (-20 LUFS) + custom depth (-12 dB) = -32.0 LUFS (±2.0 dB).
    assert abs(speech_lufs - (-32.0)) <= 2.0


# --- B3: Envelope point-cap overflow must not add +|duck_db| headroom over speech ----------


def test_plan_envelope_overflow_stages_flat_at_music_under_vo_without_unducked_headroom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When plan_envelope raises ducking_too_many_points over active speech, never boost +|duck_db|."""
    n = int(10.0 * SAMPLE_RATE)
    wav = _write_mono_wav(tmp_path / "tone.wav", np.zeros(n, dtype=np.float64))
    project = _create_project(
        tmp_path,
        dialogue_wav=wav,
        music_wav=wav,
        transcript_words=[TranscriptWord(text="speaking", start=2.0, end=8.0)],
    )
    defaults = load_defaults()
    defaults["mix"]["music_under_vo_db"] = -18.0
    defaults["mix"]["duck_db"] = -10.0
    defaults["mix"]["fade_in_sec"] = 0.5
    defaults["mix"]["fade_out_sec"] = 0.5

    host_stem = project.artifacts_dir() / "stems" / "host.wav"
    music_stem = project.artifacts_dir() / "stems" / "music.wav"
    host_stem.parent.mkdir(parents=True, exist_ok=True)
    host_stem.write_bytes(wav.read_bytes())
    music_stem.write_bytes(wav.read_bytes())
    rendered = {"host": str(host_stem), "music": str(music_stem)}

    class _FakeProbe:
        duration_sec = 10.0

    class _FakeEngine:
        def probe(self, _path: Path) -> _FakeProbe:
            return _FakeProbe()

        def measure_loudness_full(self, path: Path) -> dict[str, float]:
            if path.name == "host.wav":
                return {"integrated_lufs": -20.0, "integrated_threshold_lufs": -30.0}
            return {"integrated_lufs": -10.0, "integrated_threshold_lufs": -20.0}

    def _raise_overflow(*_args: object, **_kwargs: object) -> object:
        raise CodedValueError("too many points", code="ducking_too_many_points")

    monkeypatch.setattr(music_mix_engine, "plan_envelope", _raise_overflow)

    music_track = project.track_by_id("music")
    assert music_track is not None
    prepare_music_tracks(
        project,
        defaults,
        rendered,
        _FakeEngine(),
        music_tracks=[music_track],
        render_stem=lambda _t: music_stem,
    )

    # Dialogue (-20) + music_under_vo_db (-18) = -38 LUFS; music is -10 LUFS -> gain_db == -28.0.
    # Must NOT add -duck_db (+10 dB -> gain_db == -18.0) over active speech.
    assert music_track.gain_db == -28.0
    env = project.volume_envelope_for("music")
    assert env is not None
    assert not any(p.id.startswith(MIX_DUCK_GENERATED_PREFIX) for p in env.points)


def test_music_that_starts_later_fades_in_at_its_first_clip(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    dialogue_wav, music_wav, words = _make_calibrated_dialogue_and_music(tmp_path, engine_ready)
    project = _create_project(
        tmp_path, dialogue_wav=dialogue_wav, music_wav=music_wav, transcript_words=words
    )
    project.timeline.clips[1].timeline_start = 9.0
    defaults = load_defaults()
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)
    env = project.volume_envelope_for("music")
    assert env is not None
    fades = [(p.time, p.value) for p in env.points if p.id.startswith("mix:fade:")]
    assert fades == [(9.0, 0.0), (11.0, 1.0), (17.0, 1.0), (20.0, 0.0)]
    stem = Path(json.loads((project.artifacts_dir() / "track_outputs.json").read_text())["music"])
    samples, rate = _read_wav_float(stem)
    onset = _window_rms(samples, rate, 9.0, 9.1)
    assert onset < 0.1 * _window_rms(samples, rate, 12.0, 16.0)


def test_music_ducked_before_a_cut_is_low_under_the_speech_after_the_next_mix(
    tmp_path: Path, engine_ready: FFmpegEngine
) -> None:
    from podcast_mcp.edits.envelopes import apply_envelopes
    from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
    from podcast_mcp.edits.timeline_ops import ripple_delete_range

    dialogue_wav, music_wav, words = _make_calibrated_dialogue_and_music(tmp_path, engine_ready)
    project = _create_project(
        tmp_path, dialogue_wav=dialogue_wav, music_wav=music_wav, transcript_words=words
    )
    defaults = load_defaults()
    defaults["mix"]["fade_in_sec"] = 0.0
    defaults["mix"]["fade_out_sec"] = 0.5
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)
    apply_envelopes(project, plan_ducking(project, {}, defaults).envelopes())
    removal = RippleRemoval.of([TrackExtent("host", 0.0, 2.5)])
    ripple_delete_range(project, removal, record_log=False, defaults=defaults)
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)

    music = project.track_by_id("music")
    assert music is not None
    stem = Path(json.loads((project.artifacts_dir() / "track_outputs.json").read_text())["music"])

    def lufs(start: float, end: float) -> float:
        return _window_lufs(engine_ready, stem, start, end, tmp_path) + music.output_gain_db

    # The speech is at 0.5 to 5.5 s now.
    assert lufs(0.8, 5.2) == pytest.approx(-38.0, abs=2.0)
    assert lufs(6.9, 8.4) == pytest.approx(-20.0, abs=2.0)
    env = project.volume_envelope_for("music")
    assert env is not None
    assert plan_ducking(project, {}, defaults).changed is False
    steps.mix_with_music(project, defaults)
    assert project.volume_envelope_for("music") == env

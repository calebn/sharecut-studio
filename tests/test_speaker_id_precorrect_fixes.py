"""Acceptance tests for #5582: speaker_id source-clock audio, chunked enrollment, and precorrect trigger."""

from __future__ import annotations

import json
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import precorrect_reuse, transcript_precorrect
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.play_audit import write_stem_hash
from podcast_mcp.engines.speaker_id import (
    SpeakerProfile,
    _profile_stem_status,
    classify_track_role,
    enroll_track,
    load_all_profiles,
    run_speaker_attribution,
    score_window,
)
from podcast_mcp.engines.speaker_id_audio import ENROLL_CHUNK_MIN_SEC
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.project.transcript_context import (
    CrossTrackConfig,
    SpeakerIdConfig,
    TranscriptContext,
)
from test_transcript_reconcile import _echo_stem_project


def _write_pcm16_wav(path: Path, samples: np.ndarray, sample_rate: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples, -1.0, 1.0)
    int16 = (pcm * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(int16.tobytes())


def _harmonic_voice(
    duration_sec: float,
    f0_hz: float,
    *,
    sample_rate: int = 16000,
    amp: float = 0.25,
    mod_hz: float = 0.0,
) -> np.ndarray:
    t = np.arange(int(duration_sec * sample_rate), dtype=np.float32) / float(sample_rate)
    sig = (
        0.6 * np.sin(2.0 * np.pi * f0_hz * t)
        + 0.3 * np.sin(2.0 * np.pi * 2.0 * f0_hz * t)
        + 0.1 * np.sin(2.0 * np.pi * 3.0 * f0_hz * t)
    )
    if mod_hz > 0.0:
        # Modulate spectral tilt across syllables so tiny fragments have high variance.
        tilt = 0.5 + 0.5 * np.sin(2.0 * np.pi * mod_hz * t)
        sig = sig * (1.0 - 0.5 * tilt) + 0.4 * tilt * np.sin(2.0 * np.pi * 4.0 * f0_hz * t)
    return (amp * sig).astype(np.float32)


class _RecordingSpectralBackend:
    """Deterministic spectral-band embedder that also records exact PCM buffers."""

    def __init__(self) -> None:
        self.calls: list[np.ndarray] = []

    def name(self) -> str:
        return "recording-spectral"

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray:
        arr = np.asarray(samples, dtype=np.float32)
        self.calls.append(arr.copy())
        if arr.size == 0:
            return np.zeros(8, dtype=np.float32)
        freqs = np.fft.rfftfreq(arr.size, d=1.0 / float(sample_rate))
        mag = np.abs(np.fft.rfft(arr))
        edges = [0.0, 150.0, 260.0, 400.0, 600.0, 850.0, 1200.0, 2000.0, 8000.0]
        bands = [
            float(np.mean(mag[(freqs >= edges[i]) & (freqs < edges[i + 1])]))
            if np.any((freqs >= edges[i]) & (freqs < edges[i + 1]))
            else 0.0
            for i in range(8)
        ]
        vec = np.array(bands, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-9 else vec


def test_speaker_id_reads_raw_source_clock_not_shifted_cut_gated_stem(tmp_path: Path) -> None:
    """Acceptance 1: enroll_track & score_window read raw source clock, ignoring shifted/cut/gated stems."""
    sr = 16000
    raw = tmp_path / "raw"
    host_raw = raw / "host.wav"
    guest_raw = raw / "guest.wav"
    _write_pcm16_wav(host_raw, _harmonic_voice(8.0, 130.0, sample_rate=sr), sr)
    _write_pcm16_wav(guest_raw, _harmonic_voice(8.0, 240.0, sample_rate=sr), sr)

    proj = EpisodeProject.create("clock_fix", str(tmp_path))
    proj.ensure_dirs()
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=8.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=8.0),
            transcript_gate=True,
        ),
    ]
    # Guest has a +3.0s alignment shift AND a prior cut removing source [1.0, 2.0].
    proj.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=8.0, timeline_start=0.0),
        Clip(id="g1", track_id="guest", source_start=0.0, source_end=1.0, timeline_start=3.0),
        Clip(id="g2", track_id="guest", source_start=2.0, source_end=7.0, timeline_start=4.0),
    ]
    proj.edit_decisions = [
        EditDecision(id="cut1", track_id="guest", start=1.0, end=2.0, reason="cut", applied=True)
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text=f"h{i}", start=0.2 + i * 0.4, end=0.55 + i * 0.4, confidence=0.95
                )
                for i in range(6)
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="g0", start=0.1, end=0.9, confidence=0.95),
                TranscriptWord(text="g1", start=2.2, end=3.1, confidence=0.95),
                TranscriptWord(text="g2", start=3.2, end=4.1, confidence=0.95),
            ],
        ),
    ]
    project_path = save_project(proj, tmp_path / "episode.sharecut")
    proj = load_project(project_path)

    # Write a timeline stem poisoned with silence for [0, 3s) and a wrong-speaker 900 Hz tone after.
    poisoned_stem = np.concatenate(
        [
            np.zeros(int(3.0 * sr), dtype=np.float32),
            _harmonic_voice(6.0, 900.0, sample_rate=sr),
        ]
    )
    _write_pcm16_wav(proj.artifacts_dir() / "tracks" / "guest.wav", poisoned_stem, sr)
    _write_pcm16_wav(
        proj.artifacts_dir() / "tracks" / "host.wav",
        np.zeros(int(8.0 * sr), dtype=np.float32),
        sr,
    )

    cfg = SpeakerIdConfig(min_enrollment_sec=2.5, min_enrollment_confidence=0.5, sample_rate=sr)
    backend = _RecordingSpectralBackend()
    host_prof = enroll_track(proj, "host", cfg, backend)
    guest_prof = enroll_track(proj, "guest", cfg, backend)
    assert host_prof is not None and guest_prof is not None
    assert host_prof.audio_source == "raw"
    assert guest_prof.audio_source == "raw"

    # Verify the exact enrolled samples for guest match raw source-clock slices (NOT silent/900Hz stem).
    expected_guest_chunk = np.concatenate(
        [
            load_mono_window(
                guest_raw, start_sec=0.1, duration_sec=0.8, sample_rate=sr, antialias=True
            ),
            load_mono_window(
                guest_raw, start_sec=2.2, duration_sec=0.9, sample_rate=sr, antialias=True
            ),
            load_mono_window(
                guest_raw, start_sec=3.2, duration_sec=0.8, sample_rate=sr, antialias=True
            ),
        ]
    )
    guest_enrolled_audio = backend.calls[-1]
    assert guest_enrolled_audio.size == expected_guest_chunk.size
    np.testing.assert_allclose(guest_enrolled_audio, expected_guest_chunk, atol=1e-4)

    # Verify score_window slices exact source-clock samples from raw/guest.wav.
    score_backend = _RecordingSpectralBackend()
    ws = score_window(proj, "guest", 2.4, 3.6, cfg, score_backend)
    assert ws is not None
    assert ws.best_track_id == "guest"
    expected_score_audio = load_mono_window(
        guest_raw, start_sec=2.4, duration_sec=1.2, sample_rate=sr, antialias=True
    )
    np.testing.assert_allclose(score_backend.calls[0], expected_score_audio, atol=1e-4)

    # Legacy cached "processed" profiles invalidate automatically.
    legacy = SpeakerProfile(
        speaker_id="guest",
        track_id="guest",
        embedding=guest_prof.embedding,
        enrollment_sec=guest_prof.enrollment_sec,
        stem_hash=guest_prof.stem_hash,
        home_track_id="guest",
        audio_source="processed",
        stem_content=guest_prof.stem_content,
    )
    assert _profile_stem_status(proj, legacy) == "stem_changed"


def test_speaker_id_resolves_multi_recording_source_id(tmp_path: Path) -> None:
    """Acceptance 1b: multi-recording SourceRecording transcripts read their exact source file."""
    sr = 16000
    raw = tmp_path / "raw"
    host_wav = raw / "host.wav"
    guest_primary = raw / "guest_primary.wav"
    guest_take2 = raw / "guest_take2.wav"
    _write_pcm16_wav(host_wav, _harmonic_voice(4.0, 130.0, sample_rate=sr), sr)
    _write_pcm16_wav(guest_primary, np.zeros(int(4.0 * sr), dtype=np.float32), sr)
    _write_pcm16_wav(guest_take2, _harmonic_voice(4.0, 310.0, sample_rate=sr), sr)

    proj = EpisodeProject.create("multi_source", str(tmp_path))
    proj.ensure_dirs()
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=4.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest_primary.wav", duration_sec=4.0),
        ),
    ]
    proj.sources = [SourceRecording(id="take2", path="raw/guest_take2.wav", duration_sec=4.0)]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hello", start=0.2, end=2.0, confidence=0.95)],
        ),
        Transcript(
            track_id="guest",
            source_id="take2",
            words=[
                TranscriptWord(text="reply", start=0.2, end=2.0, confidence=0.95),
                TranscriptWord(
                    text="bleedword",
                    start=2.1,
                    end=3.0,
                    confidence=0.9,
                    audibility_status="bleed",
                ),
            ],
        ),
    ]
    save_project(proj, tmp_path / "episode.sharecut")
    proj = load_project(tmp_path / "episode.sharecut")

    cfg = SpeakerIdConfig(min_enrollment_sec=1.6, min_enrollment_confidence=0.5, sample_rate=sr)
    backend = _RecordingSpectralBackend()
    prof = enroll_track(proj, "guest", cfg, backend, source_id="take2")
    assert prof is not None
    assert prof.audio_source == "raw"
    assert prof.source_id == "take2"

    expected_take2 = load_mono_window(
        guest_take2, start_sec=0.2, duration_sec=1.6, sample_rate=sr, antialias=True
    )
    np.testing.assert_allclose(backend.calls[-1], expected_take2, atol=1e-4)

    # Profile reloads cleanly via load_all_profiles using its recorded source_id.
    loaded = load_all_profiles(proj)
    assert "guest" in loaded
    assert loaded["guest"].source_id == "take2"

    # run_speaker_attribution scores the take2 bleed word against raw/guest_take2.wav (not silent primary).
    attr_backend = _RecordingSpectralBackend()
    ctx = TranscriptContext(speaker_id=cfg)
    report = run_speaker_attribution(proj, ctx, dry_run=True, backend=attr_backend)
    assert report["windows_scored"] == 1
    expected_bleed = load_mono_window(
        guest_take2, start_sec=2.1, duration_sec=0.9, sample_rate=sr, antialias=True
    )
    np.testing.assert_allclose(attr_backend.calls[-1], expected_bleed, atol=1e-4)


def test_enroll_track_chunks_short_words_to_at_least_1_5s_and_separates_speakers(
    tmp_path: Path,
) -> None:
    """Acceptance 2: short words concatenate into >= 1.5s chunks and improve speaker separation."""
    sr = 16000
    raw = tmp_path / "raw"
    host_wav = raw / "host.wav"
    guest_wav = raw / "guest.wav"
    _write_pcm16_wav(host_wav, _harmonic_voice(10.0, 125.0, sample_rate=sr, mod_hz=1.8), sr)
    _write_pcm16_wav(guest_wav, _harmonic_voice(10.0, 260.0, sample_rate=sr, mod_hz=1.8), sr)

    proj = EpisodeProject.create("chunking", str(tmp_path))
    proj.ensure_dirs()
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=10.0),
        ),
    ]
    # 16 clean short words (0.3s each = 4.8s total) + ineligible words that must be skipped.
    host_words = [
        TranscriptWord(text="suppressed", start=0.0, end=0.3, suppressed=True),
        TranscriptWord(text="ignored", start=0.3, end=0.6, ignored=True),
        TranscriptWord(text="bleed", start=0.6, end=0.9, audibility_status="bleed"),
        TranscriptWord(text="lowconf", start=0.9, end=1.2, confidence=0.1),
    ]
    for i in range(16):
        s = 1.5 + i * 0.4
        host_words.append(TranscriptWord(text=f"hw{i}", start=s, end=s + 0.3, confidence=0.95))

    guest_words = [
        TranscriptWord(text=f"gw{i}", start=1.5 + i * 0.4, end=1.8 + i * 0.4, confidence=0.95)
        for i in range(16)
    ]
    proj.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=guest_words),
    ]
    save_project(proj, tmp_path / "episode.sharecut")
    proj = load_project(tmp_path / "episode.sharecut")

    cfg = SpeakerIdConfig(min_enrollment_sec=4.8, min_enrollment_confidence=0.6, sample_rate=sr)
    backend = _RecordingSpectralBackend()
    host_prof = enroll_track(proj, "host", cfg, backend)
    host_calls = list(backend.calls)
    backend.calls.clear()
    guest_prof = enroll_track(proj, "guest", cfg, backend)
    assert host_prof is not None and guest_prof is not None

    # Every embedded chunk must be >= 1.5s (no noisy 0.3s isolated-word calls).
    assert len(host_calls) == 3
    min_samples = int(ENROLL_CHUNK_MIN_SEC * sr)
    assert all(chunk.size >= min_samples for chunk in host_calls)
    assert sum(chunk.size for chunk in host_calls) == pytest.approx(int(4.8 * sr), abs=16)

    # Chunked profiles cleanly discriminate host vs guest on a 1.5s probe window.
    ws_host = score_window(proj, "host", 2.0, 3.5, cfg, backend)
    ws_guest = score_window(proj, "guest", 2.0, 3.5, cfg, backend)
    assert ws_host is not None and ws_guest is not None
    assert classify_track_role(ws_host, "host", cfg)[0] == "own"
    assert classify_track_role(ws_guest, "guest", cfg)[0] == "own"
    assert ws_host.margin > 0.5
    assert ws_guest.margin > 0.5

    # Graceful fallback when total clean speech on a track is < 1.5s.
    short_proj = EpisodeProject.create("short_fallback", str(tmp_path / "short"))
    short_proj.ensure_dirs()
    short_wav = tmp_path / "short" / "raw" / "host.wav"
    _write_pcm16_wav(short_wav, _harmonic_voice(2.0, 125.0, sample_rate=sr), sr)
    short_proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    short_proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=0.1, end=0.4, confidence=0.95),
                TranscriptWord(text="b", start=0.5, end=0.8, confidence=0.95),
                TranscriptWord(text="c", start=0.9, end=1.2, confidence=0.95),
            ],
        )
    ]
    short_backend = _RecordingSpectralBackend()
    short_prof = enroll_track(
        short_proj,
        "host",
        SpeakerIdConfig(min_enrollment_sec=10.0, sample_rate=sr),
        short_backend,
    )
    assert short_prof is not None
    assert len(short_backend.calls) == 1
    assert short_backend.calls[0].size == pytest.approx(int(0.9 * sr), abs=8)


def test_precorrect_uses_reconciliation_caches_and_triggers_speaker_on_low_similarity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance 3: cross-track uses pre-gate caches and low_similarity triggers auto speaker_id."""
    defaults = load_defaults()
    proj = _echo_stem_project(tmp_path)

    # Add FX chain + transcript_gate on host and silence its rendered stem to simulate a gated stem.
    host_track = proj.track_by_id("host")
    assert host_track is not None
    host_track.transcript_gate = True
    proj.processing_chains.append(
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"frequency_hz": 120})],
        )
    )
    _write_pcm16_wav(
        proj.artifacts_dir() / "tracks" / "host.wav",
        np.zeros(int(20.0 * 16000), dtype=np.float32),
        16000,
    )
    for tid in ("host", "guest"):
        write_stem_hash(proj, tid, defaults=defaults)

    # Put a low-similarity mismatch at 5.0..5.4s (where raw host carries -18 dB bleed of guest);
    # keep stored audibility_status=None so bleed_count == 0 (below bleed thresholds).
    guest_tr = proj.transcript_for_track("guest")
    host_tr = proj.transcript_for_track("host")
    assert guest_tr is not None and host_tr is not None
    for tr in (guest_tr, host_tr):
        for i, w in enumerate(tr.words):
            tr.words[i] = w.model_copy(update={"audibility_status": None, "suppressed": False})
    guest_tr.words.insert(
        0, TranscriptWord(text="alpha", start=5.0, end=5.4, confidence=0.99, audibility_status=None)
    )
    host_tr.words.insert(
        0, TranscriptWord(text="omega", start=5.0, end=5.4, confidence=0.40, audibility_status=None)
    )

    # Verify build_reconciliation_caches (unprocessed + before_transcript_gate) is called.
    cache_calls: list[dict[str, object]] = []
    real_build = transcript_precorrect.build_reconciliation_caches

    def spy_build(project: EpisodeProject, **kwargs: object):
        cache_calls.append(
            {"track_gated": any(t.transcript_gate for t in project.tracks), **kwargs}
        )
        return real_build(project, **kwargs)

    monkeypatch.setattr(transcript_precorrect, "build_reconciliation_caches", spy_build)

    # Verify speaker_id.mode="auto" triggers run_speaker_attribution purely from low_similarity!
    ctx = TranscriptContext(
        cross_track=CrossTrackConfig(min_overlap_sec=0.2, min_similarity=0.55),
        speaker_id=SpeakerIdConfig(
            mode="auto",
            bleed_word_threshold=50,
            bleed_ratio_threshold=0.5,
        ),
    )
    speaker_invoked: list[bool] = []

    def fake_speaker_attr(project, ctx_arg, **kwargs):
        speaker_invoked.append(True)
        return {
            "ran": True,
            "skipped_reason": None,
            "backend": "mock",
            "profiles": ["host", "guest"],
            "windows_scored": 1,
            "attributions_would_change": 0,
            "attributions_changed": 0,
            "scores": [],
        }

    with patch(
        "podcast_mcp.engines.speaker_id.run_speaker_attribution",
        side_effect=fake_speaker_attr,
    ):
        result = transcript_precorrect.run_precorrect_transcript(
            proj, dry_run=True, context=ctx, defaults=defaults
        )

    assert len(cache_calls) == 1
    assert cache_calls[0]["track_gated"] is True
    low_sim_items = [
        item
        for item in result.report["cross_track"]["deferred_low_similarity"]
        if item.get("reason") == "low_similarity"
    ]
    assert low_sim_items, "expected raw pre-gate caches to surface low_similarity bleed deferral"
    assert speaker_invoked == [True]
    assert result.speaker_ran is True
    assert result.report["speaker_attribution"]["ran"] is True


def test_precorrect_reuse_bumps_algo_version_and_stamps_auto_mode_speaker_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance 3b: ALGO_VERSION >= 2 and mode='auto' invalidates reuse when profiles change."""
    assert precorrect_reuse.ALGO_VERSION >= 2
    defaults = load_defaults()
    proj = _echo_stem_project(tmp_path)
    (tmp_path / "transcript_context.yaml").write_text(
        "analysis:\n  speaker_id:\n    mode: auto\n",
        encoding="utf-8",
    )

    # First run arms reuse.json in mode="auto".
    summary1 = steps.precorrect_transcript(proj, defaults)
    assert not summary1.startswith(precorrect_reuse.REUSE_PREFIX)
    sidecar = precorrect_reuse.reuse_sidecar_path(proj)
    assert (
        json.loads(sidecar.read_text(encoding="utf-8"))["version"] == precorrect_reuse.ALGO_VERSION
    )

    pol = AnalysisPolicy.from_defaults(defaults)
    key_before = precorrect_reuse.precorrect_input_key(proj, policy=pol, defaults=defaults)
    assert key_before is not None

    # Adding a speaker profile while mode="auto" must change the reuse key and recompute!
    profiles_dir = proj.artifacts_dir() / "speaker_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "host_abc.json").write_text(
        json.dumps({"track_id": "host", "embedding": [1.0], "stem_hash": "abc"}),
        encoding="utf-8",
    )
    key_after = precorrect_reuse.precorrect_input_key(proj, policy=pol, defaults=defaults)
    assert key_after is not None
    assert key_after[0] != key_before[0]

    calls: list[int] = []
    real_run = transcript_precorrect.run_precorrect_transcript

    def spy_run(*args, **kwargs):
        calls.append(1)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(transcript_precorrect, "run_precorrect_transcript", spy_run)
    summary2 = steps.precorrect_transcript(proj, defaults)
    assert calls == [1]
    assert not summary2.startswith(precorrect_reuse.REUSE_PREFIX)


def test_reconcile_to_precorrect_auto_speaker_id_unsuppresses_false_positive_bleed(
    tmp_path: Path,
) -> None:
    """End-to-end #5629: reconcile -> precorrect honors defaults speaker_id and restores own speech."""
    from podcast_mcp.edits.transcript_reconcile import run_reconciliation
    from podcast_mcp.engines.bleed_echo import EchoPairProfile

    sr = 16000
    raw = tmp_path / "raw"
    # Host raw: 0..4s own (125Hz), 4..6s guest bleed (280Hz quiet), 6..8s own (125Hz).
    host_raw = np.concatenate(
        [
            _harmonic_voice(4.0, 125.0, sample_rate=sr, amp=0.35),
            _harmonic_voice(2.0, 280.0, sample_rate=sr, amp=0.04),
            _harmonic_voice(2.0, 125.0, sample_rate=sr, amp=0.35),
        ]
    )
    # Guest raw: 0..4s silent, 4..8s guest voice (280Hz) so stems induce bleed on 4..8s.
    guest_raw = np.concatenate(
        [
            np.zeros(int(4.0 * sr), dtype=np.float32),
            _harmonic_voice(4.0, 280.0, sample_rate=sr, amp=0.35),
        ]
    )
    _write_pcm16_wav(raw / "host.wav", host_raw, sr)
    _write_pcm16_wav(raw / "guest.wav", guest_raw, sr)

    proj = EpisodeProject.create("e2e_5629", str(tmp_path))
    proj.ensure_dirs()
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=8.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=8.0),
        ),
    ]
    proj.clips = [
        Clip(id="ch", track_id="host", source_start=0.0, source_end=8.0, timeline_start=0.0),
        Clip(id="cg", track_id="guest", source_start=0.0, source_end=8.0, timeline_start=0.0),
    ]
    # Rendered host stem is quiet over 4..8s so reconcile flags both true_bleed (4.2..5.5) and
    # false_positive_own (6.2..7.5) as bleed, while speaker_id reads raw/host.wav.
    host_stem = np.concatenate(
        [
            _harmonic_voice(4.0, 125.0, sample_rate=sr, amp=0.35),
            _harmonic_voice(4.0, 280.0, sample_rate=sr, amp=0.02),
        ]
    )
    _write_pcm16_wav(proj.artifacts_dir() / "tracks" / "host.wav", host_stem, sr)
    _write_pcm16_wav(proj.artifacts_dir() / "tracks" / "guest.wav", guest_raw, sr)

    defaults = load_defaults()
    defaults["analysis"]["speaker_id"] = {
        "mode": "auto",
        "bleed_word_threshold": 2,
        "bleed_ratio_threshold": 0.99,
        "min_enrollment_sec": 2.0,
        "min_margin": 0.1,
        "sample_rate": sr,
    }
    for tid in ("host", "guest"):
        write_stem_hash(proj, tid, defaults=defaults)

    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="intro_one", start=0.2, end=1.8, confidence=0.95),
                TranscriptWord(text="intro_two", start=2.0, end=3.6, confidence=0.95),
                TranscriptWord(text="true_bleed", start=4.2, end=5.5, confidence=0.90),
                TranscriptWord(text="false_pos", start=6.2, end=7.5, confidence=0.90),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="guest_talk", start=4.2, end=5.8, confidence=0.95),
                TranscriptWord(text="guest_late", start=6.0, end=7.8, confidence=0.95),
            ],
        ),
    ]
    save_project(proj, tmp_path / "episode.sharecut")
    proj = load_project(tmp_path / "episode.sharecut")

    with patch(
        "podcast_mcp.engines.pcm_cache.TrackRmsCacheSet.echo_pairs",
        new=lambda _self: [
            EchoPairProfile(
                source_track_id="guest",
                bleed_track_id="host",
                span_start=0.0,
                span_end=8.0,
                dominated_frames=100,
                copy_frames=50,
                consistent_frames=40,
                lag_ms=0.0,
                level_db=-18.0,
                examples=(4.5,),
                null_runs=8,
                null_copy_rate=0.05,
                null_consistent_rate=0.02,
            )
        ],
    ):
        reconcile_out = run_reconciliation(proj, dry_run=False, defaults=defaults)
        assert reconcile_out["suppress_count"] == 2
        host_words = proj.transcript_for_track("host").words
        assert host_words[2].suppressed is True
        assert host_words[2].audibility_status == "bleed"
        assert host_words[3].suppressed is True
        assert host_words[3].audibility_status == "bleed"

        with patch(
            "podcast_mcp.engines.speaker_id.resolve_speaker_backend",
            return_value=_RecordingSpectralBackend(),
        ):
            pre_res = transcript_precorrect.run_precorrect_transcript(
                proj,
                dry_run=False,
                policy=AnalysisPolicy.from_defaults(defaults),
                defaults=defaults,
            )

    assert pre_res.speaker_ran is True
    assert pre_res.report["speaker_attribution"]["attributions_changed"] == 2
    host_words = proj.transcript_for_track("host").words
    # True bleed stays suppressed and is attributed to guest.
    assert host_words[2].suppressed is True
    assert host_words[2].audibility_status == "bleed"
    assert host_words[2].speaker_match_track == "guest"
    # False-positive bleed confirmed as host's own voice is restored.
    assert host_words[3].suppressed is False
    assert host_words[3].audibility_status == "audible"
    assert host_words[3].dominant_track is None
    assert host_words[3].speaker_match_track == "host"

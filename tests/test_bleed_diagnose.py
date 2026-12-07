"""Acceptance tests for acoustic before-vs-after bleed diagnostic (#5630)."""

from __future__ import annotations

import base64
import io
import json
import shutil
import wave
from pathlib import Path

import numpy as np
import pytest
from mcp.types import AudioContent, TextContent
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.audio_audit import build_track_rms_caches
from podcast_mcp.engines.bleed_diagnose import (
    ALL_BLEED_CAUSES,
    CAUSE_ATTENUATE_20DB_RESIDUAL,
    CAUSE_CLOBBERED_BLEED_RESTORE,
    CAUSE_ECHO_LAG_GT_40MS,
    CAUSE_LAG_GT_300MS,
    CAUSE_MISSING_TRANSCRIPT,
    CAUSE_NOT_ENABLED_IN_PIPELINE,
    CAUSE_OFF_SPEAKER_ZERO_LAG_MISMATCH,
    CAUSE_PEER_ONLY_LT_20S_ABSTAIN,
    CAUSE_SHIELDED_BY_UNSUPPRESSED_WORD,
    CAUSE_SHIELDED_BY_UNTRANSCRIBED_SPAN,
    DIAGNOSE_SAMPLE_RATE,
    BleedAttributionContext,
    diagnose_bleed_pair,
)
from podcast_mcp.engines.bleed_echo import measure_local_bleed_echo
from podcast_mcp.mcp.server import diagnose_bleed_tool
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    ClipOffSpeakerMuteRegion,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.episode import SourceSpan, save_project
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.project.io import open_project
from podcast_mcp.services.document.audio_clip import (
    DEFAULT_AUDIO_CLIP_SR,
    MAX_AUDIO_CLIP_BYTES,
    MAX_AUDIO_CLIP_SEC,
)
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.wav import pcm_wav_header

ROOT = Path(__file__).resolve().parents[1]
LAB_BLEED_DIR = ROOT / "tests" / "fixtures" / "lab_bleed"
AMI_BLEED_DIR = ROOT / "tests" / "fixtures" / "ami_bleed_60s"
SR = DIAGNOSE_SAMPLE_RATE


def _speech_burst(
    duration_sec: float, *, seed: int, sample_rate: int = SR, peak: float = 0.25
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(duration_sec * sample_rate)
    t = np.arange(n, dtype=np.float64) / sample_rate
    # Wideband speech-like texture modulated at syllable rate.
    raw = rng.standard_normal(n)
    raw = np.convolve(raw, np.array([0.25, 0.5, 0.25]), mode="same")
    env = 0.55 + 0.45 * np.sin(2.0 * np.pi * 4.2 * t + rng.uniform(0.0, 2.0 * np.pi))
    out = raw * env
    scale = peak / max(float(np.max(np.abs(out))), 1e-6)
    return (out * scale).astype(np.float32)


def _room_noise(
    duration_sec: float, *, seed: int, rms: float = 0.0018, sample_rate: int = SR
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(duration_sec * sample_rate)
    noise = rng.standard_normal(n)
    cur = max(float(np.sqrt(np.mean(noise * noise))), 1e-9)
    return (noise * (rms / cur)).astype(np.float32)


def _delayed(
    signal: np.ndarray, delay_ms: float, gain_db: float, sample_rate: int = SR
) -> np.ndarray:
    gain = float(10.0 ** (gain_db / 20.0))
    shift = round(delay_ms / 1000.0 * sample_rate)
    out = np.zeros_like(signal, dtype=np.float32)
    if shift >= 0:
        if shift < signal.size:
            out[shift:] = signal[: signal.size - shift] * gain
    else:
        k = -shift
        if k < signal.size:
            out[: signal.size - k] = signal[k:] * gain
    return out


def _write_pcm16_wav(path: Path, samples: np.ndarray, sample_rate: int = SR) -> None:
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    pcm = np.rint(np.clip(arr, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pcm_wav_header(len(pcm), sample_rate=sample_rate, channels=1) + pcm)


def _build_turn_taking_pair(
    *,
    lag_ms: float = 12.0,
    bleed_gain_db: float = -16.0,
    room_rms: float = 0.0018,
    sample_rate: int = SR,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """10 s turn-taking scene: victim [0..3, 7..10], peer [3.5..6.5], steady room bed."""
    dur = 10.0
    n = round(dur * sample_rate)
    victim_voice = np.zeros(n, dtype=np.float32)
    peer_voice = np.zeros(n, dtype=np.float32)
    victim_voice[: round(3.0 * sample_rate)] = _speech_burst(3.0, seed=101, sample_rate=sample_rate)
    victim_voice[round(7.0 * sample_rate) :] = _speech_burst(3.0, seed=102, sample_rate=sample_rate)
    p_lo, p_hi = round(3.5 * sample_rate), round(6.5 * sample_rate)
    peer_voice[p_lo:p_hi] = _speech_burst(3.0, seed=201, sample_rate=sample_rate)

    v_room = _room_noise(dur, seed=301, rms=room_rms, sample_rate=sample_rate)
    p_room = _room_noise(dur, seed=302, rms=room_rms, sample_rate=sample_rate)
    bleed = _delayed(peer_voice, lag_ms, bleed_gain_db, sample_rate=sample_rate)
    victim_raw = (victim_voice + bleed + v_room).astype(np.float32)
    peer_raw = (peer_voice + p_room).astype(np.float32)
    return victim_raw, peer_raw, v_room


def _make_two_track_project(
    tmp_path: Path,
    victim_samples: np.ndarray,
    peer_samples: np.ndarray,
    *,
    sample_rate: int = SR,
    transcript_gate: bool = False,
    off_speaker_regions: list[ClipOffSpeakerMuteRegion] | None = None,
    bleed_restore: ClipBleedRestore | None = None,
    victim_words: list[TranscriptWord] | None = None,
    peer_words: list[TranscriptWord] | None = None,
) -> Path:
    proj_dir = tmp_path / "ep"
    raw_dir = proj_dir / "raw"
    v_wav = raw_dir / "victim.wav"
    p_wav = raw_dir / "peer.wav"
    _write_pcm16_wav(v_wav, victim_samples, sample_rate=sample_rate)
    _write_pcm16_wav(p_wav, peer_samples, sample_rate=sample_rate)
    dur = victim_samples.size / sample_rate

    v_clip = Clip(
        id="clip_v",
        track_id="victim",
        source_start=0.0,
        source_end=dur,
        timeline_start=0.0,
        off_speaker_mute_regions=off_speaker_regions or [],
        bleed_restore=bleed_restore,
    )
    p_clip = Clip(
        id="clip_p",
        track_id="peer",
        source_start=0.0,
        source_end=dur,
        timeline_start=0.0,
    )
    transcripts: list[Transcript] = []
    if victim_words is not None:
        transcripts.append(Transcript(track_id="victim", words=victim_words))
    if peer_words is not None:
        transcripts.append(Transcript(track_id="peer", words=peer_words))

    project = EpisodeProject.create("Bleed Diagnose Test", str(proj_dir))
    project.timeline.tracks = [
        Track(
            id="victim",
            label="Victim",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/victim.wav", duration_sec=dur, sample_rate=sample_rate),
            transcript_gate=transcript_gate,
        ),
        Track(
            id="peer",
            label="Peer",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/peer.wav", duration_sec=dur, sample_rate=sample_rate),
        ),
    ]
    project.timeline.clips = [v_clip, p_clip]
    for tr in transcripts:
        project.transcript_data.per_track.append(tr)
    proj_path = proj_dir / "episode.sharecut"
    save_project(project, proj_path)
    return proj_path


# ---------------------------------------------------------------------------
# AC1: Committed fixtures (lab_bleed, ami_bleed_60s), synthetic room/remote,
#      gate pumping / dropouts, own-speech preservation, J1 gain invariance
# ---------------------------------------------------------------------------


def test_lab_bleed_audra_only_intro_detects_bleed_and_quantifies_removal() -> None:
    audra_path = LAB_BLEED_DIR / "audra_only_intro-audra.flac"
    caleb_path = LAB_BLEED_DIR / "audra_only_intro-caleb.flac"
    assert audra_path.is_file() and caleb_path.is_file()

    audra = load_mono_window(audra_path, start_sec=0.0, duration_sec=2.7, sample_rate=SR)
    caleb_raw = load_mono_window(caleb_path, start_sec=0.0, duration_sec=2.7, sample_rate=SR)

    before = diagnose_bleed_pair(
        caleb_raw,
        caleb_raw,
        audra,
        sample_rate=SR,
        victim_track_id="caleb",
        peer_track_id="audra",
    )
    assert before.peer_only_sec > 1.0
    assert before.lag_ms is not None
    assert abs(before.lag_ms) <= 500.0
    assert before.ncc_before >= 0.18
    assert before.residual_above_floor_db is not None and before.residual_above_floor_db > 4.0
    assert before.regime in ("comb_filter_risk", "echo_risk")
    assert before.residual_windows
    assert CAUSE_NOT_ENABLED_IN_PIPELINE in before.causes

    # Simulate clean removal replaced with steady low room bed matching Caleb's floor.
    quiet_rms = float(10.0 ** ((before.room_floor_db or -60.0) / 20.0))
    caleb_clean = _room_noise(caleb_raw.size / SR, seed=77, rms=quiet_rms, sample_rate=SR)[
        : caleb_raw.size
    ]
    after = diagnose_bleed_pair(
        caleb_raw,
        caleb_clean,
        audra,
        sample_rate=SR,
        victim_track_id="caleb",
        peer_track_id="audra",
    )
    assert after.reduction_db is not None and after.reduction_db > 10.0
    assert after.ncc_after < before.ncc_before
    assert after.regime == "clean"
    assert after.residual_windows == ()


def test_ami_bleed_60s_fixture_end_to_end_without_stems(tmp_path: Path) -> None:
    dst = tmp_path / "ami_bleed_60s"
    shutil.copytree(AMI_BLEED_DIR, dst)
    # Guarantee zero pre-existing stems on disk.
    stems_dir = dst / "artifacts" / "tracks"
    if stems_dir.exists():
        shutil.rmtree(stems_dir)

    raw_json = diagnose_bleed_tool(str(dst / "episode.sharecut"), start=0.0, end=60.0)
    assert isinstance(raw_json, str)
    payload = json.loads(raw_json)
    assert payload["schema"] == "bleed_diagnose.v1"
    assert payload["window"] == {"clock": "timeline", "start": 0.0, "end": 60.0}
    assert payload["summary"]["pair_count"] == 2
    host_pair = next(p for p in payload["pairs"] if p["victim_track_id"] == "host")
    assert host_pair["peer_only_sec"] > 1.0
    assert host_pair["ncc_before"] >= 0.9
    assert host_pair["residual_above_floor_db"] is not None
    assert host_pair["residual_above_floor_db"] > 10.0
    assert host_pair["regime"] == "comb_filter_risk"
    assert host_pair["residual_windows"]
    assert CAUSE_NOT_ENABLED_IN_PIPELINE in host_pair["causes"]
    assert not stems_dir.exists() or not any(stems_dir.glob("*.wav"))


def test_synthetic_room_bleed_before_after_continuity_and_preservation() -> None:
    victim_raw, peer_raw, v_room = _build_turn_taking_pair(lag_ms=12.0, bleed_gain_db=-16.0)
    p_lo, p_hi = round(3.45 * SR), round(6.60 * SR)

    # 1. Pre-processing (raw vs raw): coherent comb-filter bleed detected, owner intact.
    raw_diag = diagnose_bleed_pair(victim_raw, victim_raw, peer_raw, sample_rate=SR)
    assert raw_diag.lag_ms is not None and abs(raw_diag.lag_ms - 12.0) <= 1.5
    assert raw_diag.ncc_before >= 0.6
    assert raw_diag.residual_above_floor_db is not None and raw_diag.residual_above_floor_db > 10.0
    assert raw_diag.regime == "comb_filter_risk"
    assert raw_diag.own_speech_preservation_score >= 0.95

    # 2. Clean room-tone-filled mute during peer turn: bleed gone, continuity & owner high.
    clean_proc = victim_raw.copy()
    clean_proc[p_lo:p_hi] = v_room[p_lo:p_hi]
    clean_diag = diagnose_bleed_pair(victim_raw, clean_proc, peer_raw, sample_rate=SR)
    assert clean_diag.reduction_db is not None and clean_diag.reduction_db > 10.0
    assert clean_diag.ncc_after < 0.15
    assert clean_diag.regime == "clean"
    assert clean_diag.room_floor_continuity_score >= 0.90
    assert not clean_diag.pumping_detected
    assert not clean_diag.dropout_detected
    assert clean_diag.own_speech_preservation_score >= 0.95

    # 3. -20 dB gate pumping on peer turn (pulls room bed down 20 dB).
    pumped_proc = victim_raw.copy()
    pumped_proc[p_lo:p_hi] = v_room[p_lo:p_hi] * float(10.0 ** (-20.0 / 20.0))
    pumped_diag = diagnose_bleed_pair(victim_raw, pumped_proc, peer_raw, sample_rate=SR)
    assert pumped_diag.pumping_detected is True
    assert pumped_diag.floor_step_max_db >= 15.0
    assert pumped_diag.room_floor_continuity_score < 0.35

    # 4. Digital-silence hard mute (zeroed samples without room-tone fill).
    dropout_proc = victim_raw.copy()
    dropout_proc[p_lo:p_hi] = 0.0
    dropout_diag = diagnose_bleed_pair(victim_raw, dropout_proc, peer_raw, sample_rate=SR)
    assert dropout_diag.dropout_detected is True
    assert dropout_diag.dropout_fraction > 0.8
    assert dropout_diag.room_floor_continuity_score < 0.1

    # 5. Chopped owner speech (silences first 1.5 s of owner turns).
    chopped_proc = clean_proc.copy()
    chopped_proc[: round(1.5 * SR)] = 0.0
    chopped_proc[round(7.0 * SR) : round(8.5 * SR)] = 0.0
    chopped_diag = diagnose_bleed_pair(victim_raw, chopped_proc, peer_raw, sample_rate=SR)
    assert chopped_diag.own_speech_preservation_score < 0.65
    assert (
        chopped_diag.own_speech_rms_delta_db is not None
        and chopped_diag.own_speech_rms_delta_db < -2.0
    )


def test_clean_remote_pair_has_no_false_positives() -> None:
    dur = 10.0
    victim = _room_noise(dur, seed=401, rms=0.0018)
    peer = _room_noise(dur, seed=402, rms=0.0018)
    victim[: round(3.0 * SR)] += _speech_burst(3.0, seed=403)
    victim[round(7.0 * SR) :] += _speech_burst(3.0, seed=404)
    peer[round(3.5 * SR) : round(6.5 * SR)] += _speech_burst(3.0, seed=405)

    diag = diagnose_bleed_pair(victim, victim, peer, sample_rate=SR)
    assert diag.regime == "clean"
    assert diag.residual_windows == ()
    assert diag.causes == ()
    assert diag.ncc_before < 0.18
    assert diag.room_floor_continuity_score >= 0.95
    assert diag.own_speech_preservation_score >= 0.95


def test_j1_gain_invariance_minus_12db_and_minus_24db() -> None:
    victim_raw, peer_raw, v_room = _build_turn_taking_pair(lag_ms=14.0, bleed_gain_db=-14.0)
    p_lo, p_hi = round(3.45 * SR), round(6.60 * SR)
    # Partial -10 dB bleed attenuation (leaving coherent residual) so all metrics are live.
    victim_proc = victim_raw.copy()
    victim_proc[p_lo:p_hi] = v_room[p_lo:p_hi] + (
        victim_raw[p_lo:p_hi] - v_room[p_lo:p_hi]
    ) * float(10.0 ** (-10.0 / 20.0))

    results = []
    for gain_db in (0.0, -12.0, -24.0):
        scale = float(10.0 ** (gain_db / 20.0))
        results.append(
            diagnose_bleed_pair(
                (victim_raw * scale).astype(np.float32),
                (victim_proc * scale).astype(np.float32),
                (peer_raw * scale).astype(np.float32),
                sample_rate=SR,
            )
        )

    base = results[0]
    for scaled in results[1:]:
        assert scaled.regime == base.regime
        assert scaled.lag_ms == pytest.approx(base.lag_ms, abs=0.5)
        assert scaled.ncc_before == pytest.approx(base.ncc_before, abs=0.01)
        assert scaled.ncc_after == pytest.approx(base.ncc_after, abs=0.01)
        assert scaled.reduction_db == pytest.approx(base.reduction_db, abs=0.2)
        assert scaled.residual_above_floor_db == pytest.approx(
            base.residual_above_floor_db, abs=0.2
        )
        assert scaled.room_floor_continuity_score == pytest.approx(
            base.room_floor_continuity_score, abs=0.02
        )
        assert scaled.own_speech_preservation_score == pytest.approx(
            base.own_speech_preservation_score, abs=0.02
        )


# ---------------------------------------------------------------------------
# AC2: All 10 structured failure-cause attribution tokens
# ---------------------------------------------------------------------------


def test_all_ten_failure_cause_tokens_attributed() -> None:
    seen: set[str] = set()

    # 1. not_enabled_in_pipeline + 4. shielded_by_unsuppressed_word + 5. shielded_by_untranscribed_span + 10. clobbered_bleed_restore
    v_raw, p_raw, _ = _build_turn_taking_pair(lag_ms=10.0, bleed_gain_db=-14.0)
    d1 = diagnose_bleed_pair(
        v_raw,
        v_raw,
        p_raw,
        sample_rate=SR,
        attribution=BleedAttributionContext(
            transcript_gate_enabled=False,
            victim_has_transcript=True,
            peer_has_transcript=True,
            victim_unsuppressed_word_spans=((4.0, 5.5),),
            victim_untranscribed_spans=((3.5, 6.5),),
            bleed_restore_spans=((4.5, 6.0),),
        ),
    )
    assert CAUSE_NOT_ENABLED_IN_PIPELINE in d1.causes
    assert CAUSE_SHIELDED_BY_UNSUPPRESSED_WORD in d1.causes
    assert CAUSE_SHIELDED_BY_UNTRANSCRIBED_SPAN in d1.causes
    assert CAUSE_CLOBBERED_BLEED_RESTORE in d1.causes
    seen.update(d1.causes)

    # 2. echo_lag_gt_40ms + 9. off_speaker_zero_lag_mismatch + 6. missing_transcript
    v_180, p_180, _ = _build_turn_taking_pair(lag_ms=180.0, bleed_gain_db=-14.0)
    d2 = diagnose_bleed_pair(
        v_180,
        v_180,
        p_180,
        sample_rate=SR,
        attribution=BleedAttributionContext(
            transcript_gate_enabled=True,
            victim_has_transcript=False,
            peer_has_transcript=True,
            off_speaker_mute_spans=((3.5, 4.0),),
        ),
    )
    assert CAUSE_ECHO_LAG_GT_40MS in d2.causes
    assert CAUSE_OFF_SPEAKER_ZERO_LAG_MISMATCH in d2.causes
    assert CAUSE_MISSING_TRANSCRIPT in d2.causes
    seen.update(d2.causes)

    # 3. lag_gt_300ms + 7. peer_only_lt_20s_abstain
    v_420, p_420, _ = _build_turn_taking_pair(lag_ms=420.0, bleed_gain_db=-14.0)
    d3 = diagnose_bleed_pair(
        v_420,
        v_420,
        p_420,
        sample_rate=SR,
        attribution=BleedAttributionContext(
            transcript_gate_enabled=True,
            victim_has_transcript=True,
            peer_has_transcript=True,
            total_peer_only_sec=3.0,
        ),
    )
    assert CAUSE_LAG_GT_300MS in d3.causes
    assert CAUSE_PEER_ONLY_LT_20S_ABSTAIN in d3.causes
    seen.update(d3.causes)

    # 8. attenuate_20db_residual (strong bleed attenuated by 12 dB still well above room floor)
    v_loud, p_loud, v_room_loud = _build_turn_taking_pair(
        lag_ms=10.0, bleed_gain_db=-6.0, room_rms=0.0005
    )
    p_lo, p_hi = round(3.45 * SR), round(6.60 * SR)
    v_att = v_loud.copy()
    v_att[p_lo:p_hi] = v_room_loud[p_lo:p_hi] + (
        v_loud[p_lo:p_hi] - v_room_loud[p_lo:p_hi]
    ) * float(10.0 ** (-12.0 / 20.0))
    d4 = diagnose_bleed_pair(
        v_loud,
        v_att,
        p_loud,
        sample_rate=SR,
        attribution=BleedAttributionContext(
            transcript_gate_enabled=True,
            bleed_handling="attenuate",
            bleed_attenuation_db=20.0,
        ),
    )
    assert CAUSE_ATTENUATE_20DB_RESIDUAL in d4.causes
    seen.update(d4.causes)

    assert seen >= ALL_BLEED_CAUSES


# ---------------------------------------------------------------------------
# AC3: Local window & ±500 ms lag with ZERO pre-existing stems + audio_audit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lag_ms", "expected_regime", "expected_cause"),
    [
        (12.0, "comb_filter_risk", None),
        (180.0, "echo_risk", CAUSE_ECHO_LAG_GT_40MS),
        (420.0, "echo_risk", CAUSE_LAG_GT_300MS),
    ],
)
def test_local_window_zero_stems_and_500ms_lags(
    tmp_path: Path, lag_ms: float, expected_regime: str, expected_cause: str | None
) -> None:
    victim_raw, peer_raw, _ = _build_turn_taking_pair(lag_ms=lag_ms, bleed_gain_db=-14.0)
    proj_path = _make_two_track_project(tmp_path, victim_raw, peer_raw)
    stems_dir = proj_path.parent / "artifacts" / "tracks"
    assert not stems_dir.exists()

    raw_json = diagnose_bleed_tool(
        str(proj_path),
        start=2.5,
        end=8.0,
        victim_track_id="victim",
        peer_track_id="peer",
    )
    assert isinstance(raw_json, str)
    report = json.loads(raw_json)
    assert len(report["pairs"]) == 1
    pair = report["pairs"][0]
    assert pair["lag_ms"] == pytest.approx(lag_ms, abs=2.0)
    assert pair["regime"] == expected_regime
    assert pair["ncc_before"] >= 0.4
    if expected_cause is not None:
        assert expected_cause in pair["causes"]
    assert not stems_dir.exists()


def test_measure_local_bleed_echo_handles_negative_and_positive_lags() -> None:
    peer = _speech_burst(4.0, seed=501)
    for lag_ms in (-350.0, -15.0, 12.0, 180.0, 420.0):
        victim = _delayed(peer, lag_ms, -14.0) + _room_noise(4.0, seed=502, rms=0.001)
        res = measure_local_bleed_echo(victim, peer, SR, max_lag_sec=0.50)
        assert res.lag_ms == pytest.approx(lag_ms, abs=1.0)
        assert res.peak_ncc > 0.7
        assert res.z_score > 10.0


def test_audio_audit_before_bleed_gates_strips_off_speaker_mutes(tmp_path: Path) -> None:
    victim_raw, peer_raw, _ = _build_turn_taking_pair(lag_ms=10.0, bleed_gain_db=-12.0)
    proj_path = _make_two_track_project(
        tmp_path,
        victim_raw,
        peer_raw,
        transcript_gate=False,
        off_speaker_regions=[ClipOffSpeakerMuteRegion(start_s=3.5, end_s=6.5)],
    )
    _, project = open_project(proj_path)
    defaults = load_defaults()
    pipeline_steps.render_dialogue_stems(project, defaults)

    post_caches = build_track_rms_caches(project, track_ids=["victim"], defaults=defaults)
    legacy_caches = build_track_rms_caches(
        project, before_transcript_gate=True, track_ids=["victim"], defaults=defaults
    )
    pre_caches = build_track_rms_caches(
        project, before_bleed_gates=True, track_ids=["victim"], defaults=defaults
    )
    post_db = post_caches.caches["victim"].rms_db(4.0, 6.0)
    legacy_db = legacy_caches.caches["victim"].rms_db(4.0, 6.0)
    pre_db = pre_caches.caches["victim"].rms_db(4.0, 6.0)
    assert post_db is not None and legacy_db is not None and pre_db is not None
    assert legacy_db == pytest.approx(post_db, abs=0.5)
    assert pre_db - post_db > 10.0


def test_clobbered_bleed_restore_attributed_from_project_model(tmp_path: Path) -> None:
    victim_raw, peer_raw, _ = _build_turn_taking_pair(lag_ms=10.0, bleed_gain_db=-12.0)
    proj_path = _make_two_track_project(tmp_path, victim_raw, peer_raw)
    source_hash = sha256_file(proj_path.parent / "raw" / "victim.wav")
    proj_path2 = _make_two_track_project(
        tmp_path / "with_restore",
        victim_raw,
        peer_raw,
        bleed_restore=ClipBleedRestore(
            source_sha256=source_hash, regions=[SourceSpan(start_s=3.5, end_s=6.5)]
        ),
        victim_words=[TranscriptWord(text="hi", start=0.5, end=1.0)],
        peer_words=[TranscriptWord(text="hello", start=4.0, end=5.5)],
    )
    report = json.loads(
        str(
            diagnose_bleed_tool(
                str(proj_path2),
                victim_track_id="victim",
                peer_track_id="peer",
            )
        )
    )
    assert CAUSE_CLOBBERED_BLEED_RESTORE in report["pairs"][0]["causes"]


# ---------------------------------------------------------------------------
# AC4: Opt-in A/B AudioContent clip via shared audio_clip.py & CLI
# ---------------------------------------------------------------------------


def _decode_wav_bytes(data: bytes) -> tuple[int, int, np.ndarray]:
    with wave.open(io.BytesIO(data), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        pcm = (
            np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32)
            / 32768.0
        )
    return rate, channels, pcm


def test_diagnose_bleed_tool_include_audio_ab_clips_and_boost(tmp_path: Path) -> None:
    # Quiet bleed (-26 dB below peer) so +12 dB boost increases RMS cleanly without peak limiting.
    victim_raw, peer_raw, _ = _build_turn_taking_pair(
        lag_ms=12.0, bleed_gain_db=-26.0, room_rms=0.0005
    )
    proj_path = _make_two_track_project(
        tmp_path,
        victim_raw,
        peer_raw,
        off_speaker_regions=[ClipOffSpeakerMuteRegion(start_s=3.5, end_s=6.5)],
    )

    # Default include_audio=False returns JSON string.
    plain = diagnose_bleed_tool(
        str(proj_path), start=3.5, end=6.5, victim_track_id="victim", peer_track_id="peer"
    )
    assert isinstance(plain, str)
    assert "audio_clips" not in json.loads(plain)

    # include_audio=True with boost_db=0.0 vs boost_db=12.0 returns [TextContent, AudioContent(raw), AudioContent(processed)].
    res_0 = diagnose_bleed_tool(
        str(proj_path),
        start=3.5,
        end=6.5,
        victim_track_id="victim",
        peer_track_id="peer",
        include_audio=True,
        boost_db=0.0,
    )
    res_12 = diagnose_bleed_tool(
        str(proj_path),
        start=3.5,
        end=6.5,
        victim_track_id="victim",
        peer_track_id="peer",
        include_audio=True,
        boost_db=12.0,
    )
    assert isinstance(res_0, list) and len(res_0) == 3
    assert isinstance(res_12, list) and len(res_12) == 3
    assert isinstance(res_12[0], TextContent)
    assert isinstance(res_12[1], AudioContent)
    assert isinstance(res_12[2], AudioContent)

    meta = json.loads(res_12[0].text)
    assert len(meta["audio_clips"]) == 2
    assert meta["audio_clips"][0]["source_label"] == "raw:victim"
    assert meta["audio_clips"][1]["source_label"] == "processed:victim"

    raw_bytes_0 = base64.b64decode(res_0[1].data)
    raw_bytes_12 = base64.b64decode(res_12[1].data)
    proc_bytes_12 = base64.b64decode(res_12[2].data)
    for blob in (raw_bytes_12, proc_bytes_12):
        assert len(blob) <= MAX_AUDIO_CLIP_BYTES
        sr, ch, pcm = _decode_wav_bytes(blob)
        assert sr == DEFAULT_AUDIO_CLIP_SR
        assert ch == 1
        assert pcm.size / sr <= MAX_AUDIO_CLIP_SEC + 1e-3
        assert float(np.max(np.abs(pcm))) <= 0.96

    _, _, pcm_0 = _decode_wav_bytes(raw_bytes_0)
    _, _, pcm_12 = _decode_wav_bytes(raw_bytes_12)
    rms_0 = float(np.sqrt(np.mean(pcm_0.astype(np.float64) ** 2)))
    rms_12 = float(np.sqrt(np.mean(pcm_12.astype(np.float64) ** 2)))
    gain_delta_db = 20.0 * np.log10(rms_12 / rms_0)
    assert gain_delta_db == pytest.approx(12.0, abs=0.5)


def test_cli_bleed_diagnose_json_and_text(tmp_path: Path) -> None:
    victim_raw, peer_raw, _ = _build_turn_taking_pair(lag_ms=15.0, bleed_gain_db=-14.0)
    proj_path = _make_two_track_project(tmp_path, victim_raw, peer_raw)
    runner = CliRunner()

    res_json = runner.invoke(
        cli_app,
        ["bleed", "diagnose", str(proj_path), "--victim", "victim", "--peer", "peer", "--json"],
    )
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.output)
    assert data["schema"] == "bleed_diagnose.v1"
    assert data["pairs"][0]["regime"] == "comb_filter_risk"

    res_text = runner.invoke(
        cli_app,
        ["bleed", "diagnose", str(proj_path), "--start", "3.0", "--end", "7.0"],
    )
    assert res_text.exit_code == 0, res_text.output
    assert "Bleed diagnosis" in res_text.output
    assert "victim <- peer" in res_text.output


def test_diagnose_bleed_tool_is_host_only() -> None:
    from podcast_mcp.mcp.tools import guest as guest_pkg

    guest_names = [p.stem for p in Path(guest_pkg.__file__).parent.glob("*.py")]
    assert "bleed" not in guest_names
    for py in Path(guest_pkg.__file__).parent.glob("*.py"):
        assert "diagnose_bleed_tool" not in py.read_text(encoding="utf-8")

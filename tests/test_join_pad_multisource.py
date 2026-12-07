"""Acceptance tests for #5625: multi-source_id join scoring and #978 faded pad transitions."""

from __future__ import annotations

import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.join_continuity import (
    JoinContinuityConfig,
    assess_existing_join,
    assess_project_joins,
)
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    ClipJoinMode,
    EpisodeProject,
    GateFill,
    GateFillSource,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.services.document.join_quality_results import JoinQualitySweep
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.process import run

SR_48K = 48_000
LIBRISPEECH_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures/word_boundary/1988-147956-0023.wav"
)


def _write_wav_24bit(path: Path, samples: np.ndarray, sr: int = SR_48K) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -0.9999, 0.9999)
    ints = np.rint(clipped * 8_388_607.0).astype("<i4")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(3)
        handle.setframerate(sr)
        handle.writeframes(ints.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())


def _pink_room_tone(duration_sec: float, *, level_db: float = -58.0, seed: int = 1) -> np.ndarray:
    """Stationary 1/f pink studio room tone (constant local RMS, realistic HF rolloff)."""
    rng = np.random.default_rng(seed)
    n = round(duration_sec * SR_48K)
    white = rng.normal(0.0, 1.0, n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / SR_48K)
    shaping = np.where(freqs >= 40.0, 1.0 / np.maximum(freqs / 100.0, 1.0), 0.0)
    sig = np.fft.irfft(spec * shaping, n=n)
    t = np.arange(n, dtype=np.float64) / SR_48K
    sig = sig / (np.std(sig) + 1e-12) + 0.15 * np.sin(2.0 * np.pi * 60.0 * t)
    rms = float(np.sqrt(np.mean(sig * sig)) + 1e-12)
    return (sig / rms) * (10.0 ** (level_db / 20.0))


def _harmonic_voice(
    duration_sec: float, *, f0: float = 140.0, level_db: float = -18.0
) -> np.ndarray:
    n = round(duration_sec * SR_48K)
    t = np.arange(n, dtype=np.float64) / SR_48K
    sig = sum(np.sin(2.0 * np.pi * f0 * k * t) / k for k in range(1, 8))
    rms = float(np.sqrt(np.mean(sig * sig)) + 1e-12)
    return (sig / rms) * (10.0 ** (level_db / 20.0))


def _make_multisource_project(
    tmp_path: Path,
    *,
    primary_audio: np.ndarray,
    extra_sources: dict[str, tuple[str, np.ndarray]],
    clips: list[Clip],
    edit_log: list[AppliedEditRecord] | None = None,
) -> EpisodeProject:
    project = EpisodeProject.create("fix-5625", str(tmp_path))
    project.ensure_dirs()
    _write_wav_24bit(tmp_path / "raw" / "host.wav", primary_audio)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=primary_audio.size / SR_48K),
        )
    ]
    sources: list[SourceRecording] = []
    for sid, (rel_path, audio) in extra_sources.items():
        _write_wav_24bit(tmp_path / rel_path, audio)
        sources.append(SourceRecording(id=sid, path=rel_path, duration_sec=audio.size / SR_48K))
    project.sources = sources
    project.clips = clips
    if edit_log:
        project.editorial.edit_log = edit_log
    return load_project(save_project(project))


@pytest.mark.parametrize("edge_tolerance_ms", [3.0, 25.0])
def test_multisource_tiled_room_tone_pads_avoid_insufficient_audio_and_bogus_gaps(
    tmp_path: Path, edge_tolerance_ms: float
) -> None:
    """AC1: Primary dialogue + tiled room-tone bed (source_start=0.0 & short <25 ms final tile)
    + synthesized room-tone bed + longer secondary SourceRecording must produce zero
    insufficient_audio / false risk=1.0 fails and emit source_gap_sec=None on cross-source joins."""
    # Primary recording: 3.0 s with spoken words at [0.20, 0.90] and [1.55, 2.35], quiet air around edges.
    src0 = _pink_room_tone(3.0, level_db=-58.0, seed=11)
    for s, e in ((0.20, 0.90), (1.55, 2.35)):
        lo, hi = int(s * SR_48K), int(e * SR_48K)
        src0[lo:hi] += _harmonic_voice((hi - lo) / SR_48K, f0=145.0, level_db=-18.0)

    bed = _pink_room_tone(4.0, level_db=-58.0, seed=12)
    synth_bed = _pink_room_tone(6.0, level_db=-58.0, seed=13)
    # Secondary dialogue take (8.0 s > src0's 3.0 s): quiet lead-in then speech at [5.60, 7.20].
    src1 = _pink_room_tone(8.0, level_db=-58.0, seed=14)
    lo, hi = int(5.60 * SR_48K), int(7.20 * SR_48K)
    src1[lo:hi] += _harmonic_voice((hi - lo) / SR_48K, f0=135.0, level_db=-18.0)

    clips = [
        Clip(
            id="d0",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
        # Tiled recorded room-tone bed starting at source_start=0.0
        Clip(
            id="pad0",
            track_id="host",
            source_id="room-tone-host",
            source_start=0.0,
            source_end=0.40,
            timeline_start=1.0,
            fade_in_ms=10,
            fade_out_ms=40,
            join_in_mode=ClipJoinMode.FADE,
        ),
        # Short final tile (< 25 ms) starting at 0.0: stresses edge_tolerance_ms=25.0 jitter guard
        Clip(
            id="pad1",
            track_id="host",
            source_id="room-tone-host",
            source_start=0.0,
            source_end=0.015,
            timeline_start=1.40,
            fade_in_ms=40,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.CROSSFADE,
        ),
        Clip(
            id="d1",
            track_id="host",
            source_start=1.50,
            source_end=2.50,
            timeline_start=1.415,
            fade_in_ms=15,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
        # Synth room-tone pad reading at 4.2-4.7 s (beyond src0's 3.0 s duration)
        Clip(
            id="synth0",
            track_id="host",
            source_id="synth-room-tone-host-deadbeef",
            source_start=4.2,
            source_end=4.7,
            timeline_start=2.415,
            fade_in_ms=10,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
        # Secondary SourceRecording clip reading at 5.5-7.5 s (beyond src0's 3.0 s duration)
        Clip(
            id="d2",
            track_id="host",
            source_id="src1",
            source_start=5.5,
            source_end=7.5,
            timeline_start=2.915,
            fade_in_ms=15,
            join_in_mode=ClipJoinMode.FADE,
        ),
    ]
    project = _make_multisource_project(
        tmp_path,
        primary_audio=src0,
        extra_sources={
            "room-tone-host": ("raw/room-tone-host.wav", bed),
            "synth-room-tone-host-deadbeef": (
                "raw/room-tone-synth/synth-room-tone-host-deadbeef.wav",
                synth_bed,
            ),
            "src1": ("raw/host-take2.wav", src1),
        },
        clips=clips,
    )
    cfg = JoinContinuityConfig(edge_tolerance_ms=edge_tolerance_ms)
    sweep = assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())

    # Wire model must accept nullable source_gap_sec cleanly.
    validated = JoinQualitySweep.model_validate(sweep)
    assert validated.join_count == 5
    assert validated.fail_count == 0
    assert validated.pass_count == 5
    assert validated.speech_cross_count == 0

    for row in sweep["joins"]:
        assert all(d["name"] != "insufficient_audio" for d in row["detectors"])
        assert row["risk"] < 0.28
        assert row["verdict"] == "pass"

    # Cross-source joins (0, 2, 3, 4) emit source_gap_sec=None; same-source tile join (1) keeps float.
    gaps = [r["source_gap_sec"] for r in sweep["joins"]]
    assert gaps[0] is None
    assert gaps[1] == pytest.approx(0.4, abs=1e-4)
    assert gaps[2] is None
    assert gaps[3] is None
    assert gaps[4] is None

    # Direct assess_existing_join on a cross-source join reading past src0 duration also passes cleanly.
    direct = assess_existing_join(
        project, "host", 2.915, timebase="timeline", config=cfg, defaults=load_defaults()
    )
    assert direct.verdict == "pass"
    assert all(h.name != "insufficient_audio" for h in direct.detectors)


@pytest.mark.parametrize("container", ["wav", "flac"])
def test_cross_source_reads_each_sides_own_file_and_skips_non_abutting_gaps(
    tmp_path: Path, container: str
) -> None:
    """Prove left/right samples and 48 kHz click checks read from each clip's actual source_id file
    (both WAV in-process and FLAC batched ffmpeg), and non-abutting timeline gaps are excluded."""
    src0 = _pink_room_tone(2.5, level_db=-58.0, seed=21)
    lo0, hi0 = int(0.3 * SR_48K), int(1.2 * SR_48K)
    src0[lo0:hi0] += _harmonic_voice((hi0 - lo0) / SR_48K, f0=150.0, level_db=-18.0)
    # src0 ends cleanly on a steady cosine at 1.80 s with +0.25 DC offset
    s0_lo, s0_hi = int(1.4 * SR_48K), int(1.8 * SR_48K)
    t0 = np.arange(s0_hi - s0_lo, dtype=np.float64) / SR_48K
    src0[s0_lo:s0_hi] = 0.18 * np.cos(2.0 * np.pi * 150.0 * (t0 - t0[-1])) + 0.25

    # src1 (6.0 s > src0's 2.5 s) starts with opposite -0.25 DC step at 4.50 s -> loud 48 kHz click!
    src1 = _pink_room_tone(6.0, level_db=-58.0, seed=22)
    s1_lo, s1_hi = int(4.5 * SR_48K), int(5.2 * SR_48K)
    t1 = np.arange(s1_hi - s1_lo, dtype=np.float64) / SR_48K
    src1[s1_lo:s1_hi] = -0.18 * np.cos(2.0 * np.pi * 150.0 * t1) - 0.25

    clips = [
        Clip(
            id="c0",
            track_id="host",
            source_start=0.2,
            source_end=1.8,
            timeline_start=0.0,
            fade_out_ms=0,
            join_in_mode=ClipJoinMode.CUT,
        ),
        # Abutting cross-source hard splice reading 4.5 s of src1 (beyond src0 length)
        Clip(
            id="c1",
            track_id="host",
            source_id="src1",
            source_start=4.5,
            source_end=5.2,
            timeline_start=1.6,
            fade_in_ms=0,
            join_in_mode=ClipJoinMode.CUT,
        ),
        # Non-abutting clip after a 0.6 s silence gap: must NOT be scored as a butt splice.
        Clip(
            id="c2",
            track_id="host",
            source_start=0.2,
            source_end=0.8,
            timeline_start=2.9,
            join_in_mode=ClipJoinMode.CUT,
        ),
    ]
    project = _make_multisource_project(
        tmp_path,
        primary_audio=src0,
        extra_sources={"src1": ("raw/take2.wav", src1)},
        clips=clips,
    )
    if container == "flac":
        for wav_rel, flac_rel in (
            ("raw/host.wav", "raw/host.flac"),
            ("raw/take2.wav", "raw/take2.flac"),
        ):
            run(
                [
                    resolve_ffmpeg(),
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(tmp_path / wav_rel),
                    str(tmp_path / flac_rel),
                ],
                check=True,
            )
        project.tracks[0].media.path = "raw/host.flac"
        project.sources[0].path = "raw/take2.flac"
        project = load_project(save_project(project))

    cfg = JoinContinuityConfig(calibrate=False, edge_tolerance_ms=0.0)
    sweep = assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())
    # Only the abutting join at 1.6 s is scored (the 0.6 s silence gap before c2 is skipped).
    assert sweep["join_count"] == 1
    (row,) = sweep["joins"]
    assert row["join_sec"] == pytest.approx(1.6)
    assert row["source_gap_sec"] is None
    assert all(d["name"] != "insufficient_audio" for d in row["detectors"])
    hires = [d for d in row["detectors"] if d["name"] == "click_hires"]
    assert hires and hires[0]["score"] >= 0.8
    assert row["verdict"] != "pass"

    direct = assess_existing_join(
        project, "host", 1.6, timebase="timeline", config=cfg, defaults=load_defaults()
    )
    assert direct.verdict != "pass"
    assert any(h.name == "click_hires" and h.score >= 0.8 for h in direct.detectors)


def test_own_quiet_sample_logged_pad_uses_pad_transition_scoring(tmp_path: Path) -> None:
    """OwnQuietSample pad tiles (source_id=None, recorded in edit_log pad_samples) get #978
    faded pad-transition scoring while keeping their valid same-source source_gap_sec."""
    src0 = _pink_room_tone(4.0, level_db=-58.0, seed=31)
    for s, e in ((0.20, 0.95), (1.51, 2.50)):
        lo, hi = int(s * SR_48K), int(e * SR_48K)
        src0[lo:hi] += _harmonic_voice((hi - lo) / SR_48K, f0=140.0, level_db=-18.0)

    clips = [
        Clip(
            id="d0",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
        # Borrowed quiet stretch [3.0, 3.4] from primary recording (source_id=None)
        Clip(
            id="ownpad",
            track_id="host",
            source_id=None,
            source_start=3.0,
            source_end=3.4,
            timeline_start=1.0,
            fade_in_ms=10,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
        Clip(
            id="d1",
            track_id="host",
            source_start=1.50,
            source_end=2.60,
            timeline_start=1.4,
            fade_in_ms=20,
            join_in_mode=ClipJoinMode.FADE,
        ),
    ]
    pad_record = AppliedEditRecord(
        id="edit-pad-1",
        applied_at="2026-12-06T00:00:00Z",
        operation="insert_room_tone_pad",
        params={
            "pad_samples": [
                {
                    "track_id": "host",
                    "source_id": None,
                    "source_start": 3.0,
                    "source_end": 3.4,
                }
            ]
        },
    )
    project = _make_multisource_project(
        tmp_path,
        primary_audio=src0,
        extra_sources={},
        clips=clips,
        edit_log=[pad_record],
    )
    sweep = assess_project_joins(project, track_id="host", defaults=load_defaults())
    assert sweep["join_count"] == 2
    assert sweep["pass_count"] == 2
    assert sweep["fail_count"] == 0
    for row in sweep["joins"]:
        names = {d["name"] for d in row["detectors"]}
        assert "f0_jump" not in names and "mfcc_join_cost" not in names
        assert row["source_gap_sec"] is not None


def test_recall_preserved_unfaded_ripple_splice_click_and_mic_bump_still_fail(
    tmp_path: Path,
) -> None:
    """AC2: Direct un-faded dialogue splice (ripple/splice) with a mic-bump/DC click
    (modeling 2265-42) still fails with full splice detectors intact."""
    audio = _pink_room_tone(3.0, level_db=-58.0, seed=41)
    s0_lo, s0_hi = int(0.2 * SR_48K), int(1.0 * SR_48K)
    t0 = np.arange(s0_hi - s0_lo, dtype=np.float64) / SR_48K
    audio[s0_lo:s0_hi] += 0.18 * np.cos(2.0 * np.pi * 150.0 * (t0 - t0[-1])) + 0.22
    s1_lo, s1_hi = int(2.0 * SR_48K), int(2.8 * SR_48K)
    t1 = np.arange(s1_hi - s1_lo, dtype=np.float64) / SR_48K
    audio[s1_lo:s1_hi] += -0.18 * np.cos(2.0 * np.pi * 150.0 * t1) - 0.22

    project = _make_multisource_project(
        tmp_path,
        primary_audio=audio,
        extra_sources={},
        clips=[
            Clip(
                id="c0",
                track_id="host",
                source_start=0.2,
                source_end=1.0,
                timeline_start=0.0,
                fade_out_ms=0,
                join_in_mode=ClipJoinMode.CUT,
            ),
            Clip(
                id="c1",
                track_id="host",
                source_start=2.0,
                source_end=2.8,
                timeline_start=0.8,
                fade_in_ms=0,
                join_in_mode=ClipJoinMode.CUT,
            ),
        ],
    )
    sweep = assess_project_joins(project, track_id="host", defaults=load_defaults())
    assert sweep["join_count"] == 1
    assert sweep["fail_count"] == 1
    (row,) = sweep["joins"]
    assert row["verdict"] == "fail"
    assert row["source_gap_sec"] == pytest.approx(1.0)
    det_names = {d["name"] for d in row["detectors"]}
    assert {"click", "click_hires", "mfcc_join_cost", "f0_jump"} <= det_names


def test_recall_preserved_padded_cut_slicing_real_human_speech_is_caught(tmp_path: Path) -> None:
    """AC2: A faded room-tone pad whose dialogue edge slices through real human speech
    (committed LibriSpeech fixture) must still be caught by find_speech_crossings (verdict != pass),
    with zero false crossings attributed to the room-tone pad clip itself."""
    assert LIBRISPEECH_FIXTURE.is_file()
    project = EpisodeProject.create("fix-5625-speech", str(tmp_path))
    project.ensure_dirs()
    raw_host = tmp_path / "raw" / "host.wav"
    shutil.copyfile(LIBRISPEECH_FIXTURE, raw_host)
    with wave.open(str(raw_host), "rb") as wf:
        host_dur = wf.getnframes() / float(wf.getframerate())

    bed = _pink_room_tone(2.0, level_db=-58.0, seed=51)
    _write_wav_24bit(tmp_path / "raw" / "room-tone-host.wav", bed)

    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=host_dur),
        )
    ]
    project.sources = [
        SourceRecording(id="room-tone-host", path="raw/room-tone-host.wav", duration_sec=2.0)
    ]
    # Words in 1988-147956-0023.gold.json:
    #   "sky": 1.81-2.27 s (cut d0 mid-vowel at 2.00 s -> clipped_tail)
    #   "questioned": 2.53-3.00 s (cut d1 mid-vowel at 2.70 s -> clipped_onset)
    project.clips = [
        Clip(
            id="d0",
            track_id="host",
            source_start=0.0,
            source_end=2.00,
            timeline_start=0.0,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
        Clip(
            id="pad0",
            track_id="host",
            source_id="room-tone-host",
            source_start=0.0,
            source_end=0.40,
            timeline_start=2.00,
            fade_in_ms=10,
            fade_out_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
        Clip(
            id="d1",
            track_id="host",
            source_start=2.70,
            source_end=host_dur,
            timeline_start=2.40,
            fade_in_ms=15,
            join_in_mode=ClipJoinMode.FADE,
        ),
    ]
    project = load_project(save_project(project))

    sweep = assess_project_joins(project, track_id="host", defaults=load_defaults())
    assert sweep["join_count"] == 2
    assert sweep["pass_count"] == 0
    assert sweep["speech_cross_count"] >= 2
    for row in sweep["joins"]:
        assert row["verdict"] != "pass"
        assert row["speech"], f"expected speech crossing at join {row['join_sec']}"
        assert all(c["clip_id"] != "pad0" for c in row["speech"])
    directions = {c["direction"] for row in sweep["joins"] for c in row["speech"]}
    assert {"clipped_tail", "clipped_onset"} <= directions


def test_recall_preserved_hot_mismatched_pad_and_peer_noise_clip_still_fail(
    tmp_path: Path,
) -> None:
    """AC2: A faded transition into a hot/mismatched bed OR a dialogue edge cutting abruptly into
    loud unvoiced peer/room noise (modeling 2265-39) must still fail."""
    # Case A: Clean dialogue air (-58 dBFS) fading into a hot/mismatched bed (-26 dBFS).
    src0 = _pink_room_tone(3.0, level_db=-58.0, seed=61)
    lo, hi = int(0.2 * SR_48K), int(0.8 * SR_48K)
    src0[lo:hi] += _harmonic_voice((hi - lo) / SR_48K, f0=140.0, level_db=-18.0)
    hot_bed = _pink_room_tone(2.0, level_db=-26.0, seed=62)

    proj_hot = _make_multisource_project(
        tmp_path / "hot_bed",
        primary_audio=src0,
        extra_sources={"room-tone-host": ("raw/room-tone-host.wav", hot_bed)},
        clips=[
            Clip(
                id="d0",
                track_id="host",
                source_start=0.0,
                source_end=1.2,
                timeline_start=0.0,
                fade_out_ms=10,
                join_in_mode=ClipJoinMode.FADE,
            ),
            Clip(
                id="pad_hot",
                track_id="host",
                source_id="room-tone-host",
                source_start=0.0,
                source_end=0.5,
                timeline_start=1.2,
                fade_in_ms=10,
                fade_out_ms=10,
                join_in_mode=ClipJoinMode.FADE,
            ),
        ],
    )
    sweep_hot = assess_project_joins(proj_hot, track_id="host", defaults=load_defaults())
    assert sweep_hot["fail_count"] == 1
    assert sweep_hot["joins"][0]["verdict"] == "fail"

    # Case B: Dialogue edge cuts right inside loud unvoiced peer/room noise (-22 dBFS) into -58 dBFS pad.
    rng = np.random.default_rng(63)
    src_noisy = _pink_room_tone(3.0, level_db=-58.0, seed=64)
    src_noisy[lo:hi] += _harmonic_voice((hi - lo) / SR_48K, f0=140.0, level_db=-18.0)
    # Unvoiced loud noise burst across [1.10, 1.30] cut right at 1.20 s
    n_lo, n_hi = int(1.10 * SR_48K), int(1.30 * SR_48K)
    burst = rng.normal(0.0, 1.0, n_hi - n_lo)
    burst = burst / (np.sqrt(np.mean(burst * burst)) + 1e-12) * (10.0 ** (-22.0 / 20.0))
    src_noisy[n_lo:n_hi] += burst
    clean_bed = _pink_room_tone(2.0, level_db=-58.0, seed=65)

    proj_noise = _make_multisource_project(
        tmp_path / "peer_noise",
        primary_audio=src_noisy,
        extra_sources={"room-tone-host": ("raw/room-tone-host.wav", clean_bed)},
        clips=[
            Clip(
                id="d0",
                track_id="host",
                source_start=0.0,
                source_end=1.2,
                timeline_start=0.0,
                fade_out_ms=5,
                join_in_mode=ClipJoinMode.FADE,
            ),
            Clip(
                id="pad_clean",
                track_id="host",
                source_id="room-tone-host",
                source_start=0.0,
                source_end=0.5,
                timeline_start=1.2,
                fade_in_ms=10,
                fade_out_ms=10,
                join_in_mode=ClipJoinMode.FADE,
            ),
        ],
    )
    sweep_noise = assess_project_joins(proj_noise, track_id="host", defaults=load_defaults())
    assert sweep_noise["fail_count"] == 1
    assert sweep_noise["joins"][0]["verdict"] == "fail"


def test_missing_secondary_source_or_deleted_file_degrades_single_join_without_aborting_sweep(
    tmp_path: Path,
) -> None:
    """A missing source_id or deleted secondary file must degrade that join to insufficient_audio
    without crashing assess_project_joins for the remaining healthy joins on the track."""
    primary = _pink_room_tone(6.0, level_db=-58.0, seed=71)
    lo, hi = int(0.3 * SR_48K), int(0.9 * SR_48K)
    primary[lo:hi] += _harmonic_voice((hi - lo) / SR_48K, f0=150.0, level_db=-18.0)
    ghost_bed = _pink_room_tone(1.0, level_db=-58.0, seed=72)

    project = _make_multisource_project(
        tmp_path / "missing_src",
        primary_audio=primary,
        extra_sources={"room-tone-host": ("raw/room-tone-host.wav", ghost_bed)},
        clips=[
            Clip(id="c0", track_id="host", source_start=0.0, source_end=1.5, timeline_start=0.0),
            Clip(id="c1", track_id="host", source_start=2.0, source_end=3.0, timeline_start=1.5),
            Clip(
                id="c_missing_id",
                track_id="host",
                source_id="deleted-take-99",
                source_start=0.0,
                source_end=0.5,
                timeline_start=2.5,
            ),
            Clip(
                id="c_deleted_file",
                track_id="host",
                source_id="room-tone-host",
                source_start=0.0,
                source_end=0.5,
                timeline_start=3.0,
                fade_in_ms=10,
                fade_out_ms=10,
                join_in_mode=ClipJoinMode.FADE,
            ),
        ],
    )
    # Remove the secondary file from disk after project creation to test missing-file degradation.
    (tmp_path / "missing_src" / "raw" / "room-tone-host.wav").unlink()

    sweep = assess_project_joins(project, track_id="host", defaults=load_defaults())
    assert len(sweep["joins"]) == 3
    # First join (healthy primary-to-primary room-tone splice at 1.5s) still scores cleanly!
    healthy = sweep["joins"][0]
    assert healthy["join_sec"] == pytest.approx(1.5)
    assert healthy["verdict"] == "pass"
    assert healthy["source_gap_sec"] == pytest.approx(0.5)
    # Broken joins (missing source_id at 2.5s and deleted file at 3.0s) degrade without crashing.
    for broken in sweep["joins"][1:]:
        assert broken["verdict"] == "fail"
        assert broken["source_gap_sec"] is None
        assert any(d["name"] == "insufficient_audio" for d in broken["detectors"])


def test_active_primary_gate_fill_composites_only_primary_side_on_multisource_pad_join(
    tmp_path: Path,
) -> None:
    """With active primary gate fill (#5591), primary->pad joins composite gate fill on the
    primary side only and never leak primary gate fill onto secondary source_id audio."""
    primary = _pink_room_tone(3.0, level_db=-58.0, seed=81)
    for lo_s, hi_s in ((0.2, 0.8), (2.0, 2.6)):
        lo, hi = int(lo_s * SR_48K), int(hi_s * SR_48K)
        primary[lo:hi] += _harmonic_voice((hi - lo) / SR_48K, f0=150.0, level_db=-18.0)
    # Digital-silence gate hole across [1.0, 1.5] on the primary recording.
    primary[int(1.0 * SR_48K) : int(1.5 * SR_48K)] = 0.0

    # Gate fill fills [1.0, 1.5] with matching -58 dBFS room tone, AND carries a loud
    # sentinel spike at [0.0, 0.4] (the exact source range of pad0 on room-tone-host).
    # If the primary gate fill were wrongly summed onto room-tone-host, pad0 would fail.
    gate_fill_audio = np.zeros_like(primary)
    gate_fill_audio[int(1.0 * SR_48K) : int(1.5 * SR_48K)] = _pink_room_tone(
        0.5, level_db=-58.0, seed=82
    )
    gate_fill_audio[: int(0.4 * SR_48K)] = _harmonic_voice(0.4, f0=440.0, level_db=-10.0)

    bed = _pink_room_tone(1.0, level_db=-58.0, seed=83)
    project = _make_multisource_project(
        tmp_path / "gate_fill_pad",
        primary_audio=primary,
        extra_sources={"room-tone-host": ("raw/room-tone-host.wav", bed)},
        clips=[
            Clip(
                id="d0",
                track_id="host",
                source_start=0.0,
                source_end=1.25,
                timeline_start=0.0,
                fade_out_ms=10,
                join_in_mode=ClipJoinMode.FADE,
            ),
            Clip(
                id="pad0",
                track_id="host",
                source_id="room-tone-host",
                source_start=0.0,
                source_end=0.40,
                timeline_start=1.25,
                fade_in_ms=10,
                fade_out_ms=10,
                join_in_mode=ClipJoinMode.FADE,
            ),
            Clip(
                id="d1",
                track_id="host",
                source_start=1.35,
                source_end=2.80,
                timeline_start=1.65,
                fade_in_ms=15,
                join_in_mode=ClipJoinMode.FADE,
            ),
        ],
    )
    fill_path = tmp_path / "gate_fill_pad" / "artifacts" / "gate_fill_host.wav"
    _write_wav_24bit(fill_path, gate_fill_audio)
    primary_stat = (tmp_path / "gate_fill_pad" / "raw" / "host.wav").stat()
    host = project.track_by_id("host")
    assert host is not None
    host.gate_fill = GateFill(
        source=GateFillSource.ROOM_TONE_BED,
        path="artifacts/gate_fill_host.wav",
        media_size=primary_stat.st_size,
        media_mtime_ns=primary_stat.st_mtime_ns,
        holes=1,
        filled_sec=0.5,
        level_db=-58.0,
        fade_ms=10.0,
    )
    project = load_project(save_project(project))

    sweep = assess_project_joins(project, track_id="host", defaults=load_defaults())
    assert sweep["join_count"] == 2
    assert sweep["pass_count"] == 2
    assert sweep["fail_count"] == 0
    for row in sweep["joins"]:
        assert row["verdict"] == "pass"
        assert all(d["name"] != "click_hires" for d in row["detectors"])
        direct = assess_existing_join(project, "host", row["join_sec"], defaults=load_defaults())
        assert direct.verdict == "pass"
        assert all(d.name != "click_hires" for d in direct.detectors)

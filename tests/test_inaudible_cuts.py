from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.inaudible_cuts import (
    CutWordIndex,
    InaudibleCutConfig,
    _distance_to_nearest_boundary,
    _nearest_word_boundary,
    _next_word_start_at_or_after,
    _retained_word_boundaries,
    _score_all_samples,
    _score_samples,
    detect_track_cut_mode,
    optimize_source_cut_range,
    optimize_timeline_cut_range,
)
from podcast_mcp.edits.strip_silence import strip_silence
from podcast_mcp.edits.transcript_cuts import cut_time_range
from podcast_mcp.engines.ffmpeg import AudioProbe
from podcast_mcp.engines.level_profile import SILENT, file_level_profile
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from ripple_helpers import ripple_cut


def test_nearest_retained_boundary_matches_linear_scan() -> None:
    boundaries = [0.0, 0.15, 2.5, 4.0, 4.0, 9.3]
    for position in (-1.0, 0.0, 0.12, 3.3, 4.0, 12.0):
        assert _distance_to_nearest_boundary(position, boundaries) == min(
            abs(position - boundary) for boundary in boundaries
        )


def _project(tmp_path: Path) -> EpisodeProject:
    ws = tmp_path / "ws"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    (raw / "host.wav").write_bytes(b"fake")
    (raw / "bed.wav").write_bytes(b"fake")
    p = EpisodeProject.create("t", str(ws))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        ),
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/bed.wav", duration_sec=20.0),
        ),
    ]
    p.timeline.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="b1", track_id="bed", source_start=0.0, source_end=20.0, timeline_start=0.0),
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=1.0, end=1.4),
                TranscriptWord(text="b", start=2.0, end=2.4),
                TranscriptWord(text="c", start=4.0, end=4.5),
            ],
        )
    ]
    return p


def test_cut_word_index_matches_unsorted_direct_scans(tmp_path: Path) -> None:
    p = _project(tmp_path)
    p.transcripts[0].words = [
        TranscriptWord(text="late", start=3.0, end=3.2, audibility_status="bleed"),
        TranscriptWord(text="early", start=1.0, end=1.2),
        TranscriptWord(text="mid", start=2.0, end=2.2),
        TranscriptWord(text="hidden", start=2.5, end=2.7, suppressed=True),
    ]
    index = CutWordIndex.build(p, "host")
    for t in (0.0, 1.1, 1.6, 2.1, 3.1, 4.0):
        assert _nearest_word_boundary(p, "host", t, 0.5, index) == _nearest_word_boundary(
            p, "host", t, 0.5
        )
        assert _next_word_start_at_or_after(p, "host", t, index) == (
            _next_word_start_at_or_after(p, "host", t)
        )
    for start, end in ((1.0, 1.2), (2.0, 2.3), (3.1, 3.2)):
        expected = _retained_word_boundaries(p, "host", exclude_start=start, exclude_end=end)
        assert (
            _retained_word_boundaries(
                p, "host", exclude_start=start, exclude_end=end, word_index=index
            )
            == expected
        )
        for t in (0.0, 1.0, 1.6, 2.3, 3.1, 4.0):
            assert index.retained_view(start, end).distance(t) == _distance_to_nearest_boundary(
                t, expected
            )
    assert index.has_bleed_overlap(3.1, 3.15)
    assert not index.has_bleed_overlap(1.0, 1.2)


def test_detect_track_cut_mode(tmp_path):
    p = _project(tmp_path)
    assert detect_track_cut_mode(p.track_by_id("host")) == "vocal_transcript_guided"
    assert detect_track_cut_mode(p.track_by_id("bed")) == "waveform_only"


def test_optimize_source_prefers_word_boundary_for_dialogue(tmp_path):
    p = _project(tmp_path)
    # Synthetic window with minimum around mid-samples.
    fake = np.array([0.5, 0.4, 0.3, 0.1, 0.02, 0.1, 0.3, 0.5], dtype=np.float32)
    with patch("podcast_mcp.edits.inaudible_cuts.load_mono_window", return_value=fake):
        opt = optimize_source_cut_range(p, "host", 2.15, 4.1, defaults=load_defaults())
    # Should stay close to transcript boundaries (2.0/4.0-4.5 neighborhood) with shifts bounded.
    assert abs(opt.shifted_start_ms) <= 80
    assert abs(opt.shifted_end_ms) <= 80
    assert opt.mode == "vocal_transcript_guided"


def test_optimize_source_waveform_only_for_music(tmp_path):
    p = _project(tmp_path)
    fake = np.array([0.8, 0.5, 0.3, 0.1, 0.0, 0.1, 0.3, 0.8], dtype=np.float32)
    with patch("podcast_mcp.edits.inaudible_cuts.load_mono_window", return_value=fake):
        opt = optimize_source_cut_range(p, "bed", 5.0, 6.0, defaults=load_defaults())
    assert opt.mode == "waveform_only"
    assert abs(opt.shifted_start_ms) <= 80
    assert abs(opt.shifted_end_ms) <= 80


def test_trailing_energy_extends_short_cut_end(tmp_path: Path) -> None:
    """Naive end mid-filler burst should move forward to a quiet trough."""
    import wave

    from podcast_mcp.edits.inaudible_cuts import _extend_end_past_trailing_energy

    ws = tmp_path / "trail"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    # 1s @ 16kHz: quiet, loud 400-550ms, quiet
    sr = 16000
    t = np.arange(sr, dtype=np.float32) / sr
    sig = np.zeros_like(t)
    burst = (t >= 0.40) & (t < 0.55)
    sig[burst] = 0.4 * np.sin(2 * np.pi * 200 * t[burst])
    pcm = (np.clip(sig, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())

    p = EpisodeProject.create("trail", str(ws))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=1.0),
        )
    ]
    p.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="um", start=0.30, end=0.45),
                # Next word after the burst so quietest-to-next-word can land
                # in true silence; overlapping onset still uses hot chew.
                TranscriptWord(text="you", start=0.70, end=0.90),
            ],
        )
    ]
    cfg = InaudibleCutConfig(
        enabled=True,
        search_window_ms=20,
        max_shift_ms=40,
        min_word_margin_ms=0,
        short_cut_max_sec=1.2,
        trailing_energy_extend_ms=200,
        trailing_energy_hot_over_floor_db=8.0,
        trailing_energy_quiet_over_floor_db=-2.0,
        trailing_energy_hop_ms=10,
    )
    # Mid-burst naive end; search capped at next word
    new_end, extended = _extend_end_past_trailing_energy(
        wav, 0.30, 0.45, config=cfg, floor_db=-38.0, sample_rate=sr, search_until=0.70
    )
    assert extended
    assert new_end > 0.50  # past the burst into quiet
    assert new_end <= 0.70

    opt = optimize_source_cut_range(p, "host", 0.30, 0.45, config=cfg, defaults=load_defaults())
    assert opt.details.get("trailing_energy_extended") is True
    assert opt.end > 0.50


def test_trailing_energy_picks_quietest_not_first_trough(tmp_path: Path) -> None:
    """Skip a shallow local trough when a quieter spot exists before next word."""
    import wave

    from podcast_mcp.edits.inaudible_cuts import _extend_end_past_trailing_energy

    ws = tmp_path / "trough"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    sr = 16000
    n = int(sr * 0.8)
    t = np.arange(n, dtype=np.float32) / sr
    sig = np.zeros(n, dtype=np.float32)
    # Hot filler through ~0.45, shallow dip ~0.48, deeper quiet ~0.58
    hot = (t >= 0.30) & (t < 0.46)
    shallow = (t >= 0.46) & (t < 0.52)
    deep = (t >= 0.52) & (t < 0.62)
    sig[hot] = 0.35 * np.sin(2 * np.pi * 180 * t[hot])
    sig[shallow] = 0.04 * np.sin(2 * np.pi * 180 * t[shallow])
    sig[deep] = 0.002 * np.sin(2 * np.pi * 180 * t[deep])
    pcm = (np.clip(sig, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())

    cfg = InaudibleCutConfig(
        trailing_energy_extend_ms=250,
        trailing_energy_hot_over_floor_db=8.0,
        trailing_energy_quiet_over_floor_db=-2.0,
        trailing_energy_hop_ms=10,
        short_cut_max_sec=1.2,
    )
    new_end, extended = _extend_end_past_trailing_energy(
        wav, 0.30, 0.45, config=cfg, floor_db=-38.0, sample_rate=sr, search_until=0.70
    )
    assert extended
    # Must pass the shallow trough and land near the deep quiet plateau.
    assert new_end >= 0.52
    assert new_end <= 0.70


def test_trailing_energy_respects_next_word_ceiling_when_still_hot(tmp_path: Path) -> None:
    """When next-word ceiling sits mid-burst, trailing extend must never chew past it."""
    import wave

    from podcast_mcp.edits.inaudible_cuts import _extend_end_past_trailing_energy

    ws = tmp_path / "chew"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    sr = 16000
    t = np.arange(sr, dtype=np.float32) / sr
    sig = np.zeros_like(t)
    burst = (t >= 0.40) & (t < 0.58)
    sig[burst] = 0.4 * np.sin(2 * np.pi * 200 * t[burst])
    pcm = (np.clip(sig, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())

    cfg = InaudibleCutConfig(
        trailing_energy_extend_ms=200,
        trailing_energy_hot_over_floor_db=8.0,
        trailing_energy_quiet_over_floor_db=-2.0,
        trailing_energy_hop_ms=10,
        short_cut_max_sec=1.2,
    )
    # Next word starts mid-burst; hard search_until ceiling must never be bypassed.
    new_end, extended = _extend_end_past_trailing_energy(
        wav, 0.30, 0.45, config=cfg, floor_db=-38.0, sample_rate=sr, search_until=0.50
    )
    assert not extended
    assert new_end <= 0.50


def test_trailing_energy_skips_when_end_already_quiet(tmp_path: Path) -> None:
    import wave

    from podcast_mcp.edits.inaudible_cuts import _extend_end_past_trailing_energy

    ws = tmp_path / "quiet"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    sr = 16000
    pcm = np.zeros(sr, dtype=np.int16)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    cfg = InaudibleCutConfig(trailing_energy_extend_ms=200, short_cut_max_sec=1.2)
    new_end, extended = _extend_end_past_trailing_energy(
        wav, 0.1, 0.2, config=cfg, floor_db=-38.0, sample_rate=sr, search_until=0.4
    )
    assert extended is False
    assert new_end == 0.2


def test_quietest_hop_end_rejects_tiny_or_missing_audio(tmp_path: Path) -> None:
    from podcast_mcp.edits.inaudible_cuts import _quietest_hop_end

    cfg = InaudibleCutConfig()
    fake = tmp_path / "missing-inaudible-hop.wav"
    assert (
        _quietest_hop_end(fake, 1.0, 1.002, config=cfg, sample_rate=16000, audio_cache=None) is None
    )
    assert (
        _quietest_hop_end(fake, 1.0, 1.015, config=cfg, sample_rate=16000, audio_cache=None) is None
    )


def test_trailing_energy_disabled_or_long_cut_is_noop(tmp_path: Path) -> None:
    from podcast_mcp.edits.inaudible_cuts import _extend_end_past_trailing_energy

    wav = tmp_path / "unused.wav"
    disabled = InaudibleCutConfig(trailing_energy_extend_ms=0, short_cut_max_sec=1.2)
    end, extended = _extend_end_past_trailing_energy(
        wav, 0.0, 0.2, config=disabled, floor_db=-38.0, sample_rate=16000
    )
    assert end == 0.2 and extended is False

    long_cut = InaudibleCutConfig(trailing_energy_extend_ms=200, short_cut_max_sec=0.1)
    end, extended = _extend_end_past_trailing_energy(
        wav, 0.0, 0.5, config=long_cut, floor_db=-38.0, sample_rate=16000
    )
    assert end == 0.5 and extended is False


def test_optimize_timeline_cut_range(tmp_path):
    p = _project(tmp_path)
    fake = np.array([0.6, 0.4, 0.2, 0.05, 0.01, 0.1, 0.4], dtype=np.float32)
    with patch("podcast_mcp.edits.inaudible_cuts.load_mono_window", return_value=fake):
        opt = optimize_timeline_cut_range(p, "host", 2.0, 4.0, defaults=load_defaults())
    assert opt.end > opt.start


def test_cut_time_range_calls_optimizer(tmp_path):
    p = _project(tmp_path)
    with patch("podcast_mcp.edits.transcript_cuts.optimize_source_cut_range") as opt:
        opt.return_value = type(
            "R",
            (),
            {
                "start": 1.1,
                "end": 2.2,
                "mode": "vocal_transcript_guided",
                "confidence": 0.9,
            },
        )()
        cut_time_range(p, "host", 1.0, 2.0, defaults=load_defaults())
    assert opt.called


def test_ripple_delete_calls_timeline_optimizer(tmp_path):
    p = _project(tmp_path)
    with patch("podcast_mcp.edits.timeline_ops.optimize_timeline_cut_range") as opt:
        opt.return_value = type(
            "R", (), {"start": 2.0, "end": 3.0, "mode": "vocal_transcript_guided"}
        )()
        ripple_cut(p, 2.0, 3.0)
    assert opt.called


def test_ripple_delete_override_forwards_flag(tmp_path):
    p = _project(tmp_path)
    with patch("podcast_mcp.edits.timeline_ops.optimize_timeline_cut_range") as opt:
        opt.return_value = type(
            "R", (), {"start": 2.0, "end": 3.0, "mode": "vocal_transcript_guided"}
        )()
        ripple_cut(p, 2.0, 3.0, use_inaudible_opt=False)
    assert opt.call_args.kwargs.get("force_enabled") is False


def test_strip_silence_does_not_call_optimizer(tmp_path):
    p = _project(tmp_path)
    with (
        patch("podcast_mcp.edits.strip_silence.quiet_intervals", return_value=[]),
        patch("podcast_mcp.edits.strip_silence.file_frame_levels_db", return_value=np.zeros(10)),
        patch("podcast_mcp.edits.strip_silence.file_level_profile", return_value=SILENT),
        patch("podcast_mcp.engines.ffmpeg.FFmpegEngine") as eng_cls,
        patch("podcast_mcp.edits.inaudible_cuts.optimize_source_cut_range") as optimize,
    ):
        eng_cls.return_value.probe.return_value = AudioProbe(
            2.0, 16000, 1, audio_start_sec=0.0, rebases_audio_reads=False
        )
        out_default = strip_silence(p, "host", defaults=load_defaults())
    assert out_default["clips_created"] == 1
    optimize.assert_not_called()


def test_word_only_boundaries_within_tolerance(tmp_path):
    p = _project(tmp_path)
    cfg = InaudibleCutConfig(max_shift_ms=80)
    with patch(
        "podcast_mcp.edits.inaudible_cuts._snap_boundary_to_waveform",
        side_effect=lambda _path, center, **kwargs: center,
    ):
        word_only = optimize_source_cut_range(
            p, "host", 2.15, 4.1, config=cfg, force_enabled=True, defaults=load_defaults()
        )
        passthrough = optimize_source_cut_range(
            p, "host", 2.15, 4.1, config=cfg, force_enabled=False, defaults=load_defaults()
        )
    assert abs(word_only.shifted_start_ms) <= cfg.max_shift_ms
    assert abs(word_only.shifted_end_ms) <= cfg.max_shift_ms
    assert passthrough.shifted_start_ms == 0.0
    assert passthrough.shifted_end_ms == 0.0


def test_full_mode_matches_subprocess_snap(sample_wav, tmp_path):
    p = _project(tmp_path)
    raw = tmp_path / "ws" / "raw" / "host.wav"
    raw.write_bytes(sample_wav.read_bytes())
    cfg = InaudibleCutConfig(max_shift_ms=80, search_window_ms=40)

    with patch("podcast_mcp.edits.inaudible_cuts.load_mono_window") as mocked:
        fake = np.array([0.6, 0.4, 0.2, 0.05, 0.01, 0.1, 0.4], dtype=np.float32)
        mocked.return_value = fake
        optimized = optimize_source_cut_range(
            p, "host", 1.0, 1.5, config=cfg, force_enabled=True, defaults=load_defaults()
        )

    assert optimized.end > optimized.start
    assert abs(optimized.shifted_start_ms) <= cfg.max_shift_ms
    assert abs(optimized.shifted_end_ms) <= cfg.max_shift_ms
    assert mocked.call_count >= 2


def test_track_audio_path_raises(tmp_path):
    p = _project(tmp_path)
    with pytest.raises(ValueError, match="unknown track_id"):
        from podcast_mcp.util.tracks import track_audio_path

        track_audio_path(p, "missing")


def test_optimize_source_end_before_start_raises(tmp_path):
    p = _project(tmp_path)
    with pytest.raises(ValueError, match="end must be after start"):
        optimize_source_cut_range(p, "host", 2.0, 2.0, defaults=load_defaults())


def test_optimize_source_clamps_when_end_too_close(tmp_path):
    p = _project(tmp_path)
    cfg = InaudibleCutConfig(max_shift_ms=80, enabled=False)
    opt = optimize_source_cut_range(p, "host", 2.0, 2.00001, config=cfg, defaults=load_defaults())
    assert opt.end > opt.start


def test_optimize_source_no_track_passthrough(tmp_path):
    p = _project(tmp_path)
    opt = optimize_source_cut_range(p, "missing", 1.0, 2.0, defaults=load_defaults())
    assert opt.start == 1.0
    assert opt.details["strategy"] == "passthrough:no-track"


def test_optimize_timeline_invalid_range_raises(tmp_path):
    p = _project(tmp_path)
    with pytest.raises(ValueError, match="timeline_end must be after"):
        optimize_timeline_cut_range(p, "host", 3.0, 3.0, defaults=load_defaults())


def test_optimize_timeline_passthrough_without_clip_match(tmp_path):
    p = _project(tmp_path)
    opt = optimize_timeline_cut_range(p, "host", 50.0, 55.0, defaults=load_defaults())
    assert opt.start == 50.0
    assert opt.details["strategy"] == "passthrough"


def test_source_to_timeline_after_last_clip(tmp_path):
    p = _project(tmp_path)
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.util.timebase import SourceSec

    tl = SessionTimeline(p).source_to_timeline_clamped("host", SourceSec(25.0))
    assert tl == pytest.approx(20.0)


def test_source_to_timeline_gap_clamps_to_join(tmp_path):
    p = _project(tmp_path)
    p.timeline.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(
            id="h2",
            track_id="host",
            source_start=10.0,
            source_end=20.0,
            timeline_start=5.0,
        ),
    ]
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.util.timebase import SourceSec

    # Source 7.5 was cut away; it clamps to the timeline join at 5.0.
    assert SessionTimeline(p).source_to_timeline_clamped("host", SourceSec(7.5)) == pytest.approx(
        5.0
    )


def test_zero_crossing_score_at_sign_change(tmp_path):
    from podcast_mcp.edits.inaudible_cuts import (
        InaudibleCutConfig,
        _score_samples,
        _zero_crossing_score,
    )

    samples = np.array([0.2, -0.2, 0.15, -0.1], dtype=np.float32)
    assert _zero_crossing_score(samples, 1) == 0.0
    cfg = InaudibleCutConfig()
    assert _score_samples(samples, 1, cfg) < _score_samples(samples, 0, cfg)


def test_enforce_word_margin_clamps_near_neighbor(tmp_path):
    p = _project(tmp_path)
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=1.0, end=1.4),
                TranscriptWord(text="um", start=1.42, end=1.5),
                TranscriptWord(text="b", start=1.52, end=2.0),
            ],
        )
    ]
    cfg = InaudibleCutConfig(max_shift_ms=80, min_word_margin_ms=20)
    fake = np.linspace(0.5, 0.0, 80, dtype=np.float32)
    with patch("podcast_mcp.edits.inaudible_cuts.load_mono_window", return_value=fake):
        opt = optimize_source_cut_range(
            p, "host", 1.42, 1.5, config=cfg, force_enabled=True, defaults=load_defaults()
        )
    assert opt.end - opt.start >= 0.01
    assert opt.end <= 1.52 - (cfg.min_word_margin_ms / 1000.0) + 0.05


def test_absorb_trailing_silence_extends_to_breath_floor(tmp_path: Path) -> None:
    import wave

    from podcast_mcp.edits.inaudible_cuts import _absorb_trailing_silence

    ws = tmp_path / "absorb"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    sr = 16000
    # 5s of near-silence
    pcm = np.zeros(sr * 5, dtype=np.int16)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())

    p = EpisodeProject.create("absorb", str(ws))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=5.0),
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.5, end=1.0),
                TranscriptWord(text="restart", start=1.0, end=1.5),
                TranscriptWord(text="kept", start=2.8, end=3.2),
            ],
        )
    ]
    cfg = InaudibleCutConfig(
        absorb_trailing_silence=True,
        absorb_trailing_silence_retain_sec=0.4,
        absorb_trailing_silence_max_sec=2.0,
        absorb_trailing_silence_quiet_over_floor_db=-2.0,
    )
    new_end, absorbed = _absorb_trailing_silence(
        p, "host", wav, 1.5, level_profile=file_level_profile(wav), config=cfg, sample_rate=sr
    )
    assert absorbed is True
    assert new_end == pytest.approx(2.4, abs=0.02)

    opt = optimize_source_cut_range(
        p, "host", 1.0, 1.5, config=cfg, force_enabled=True, defaults=load_defaults()
    )
    assert opt.details.get("absorb_trailing_silence") is True
    assert opt.end == pytest.approx(2.4, abs=0.05)


def test_absorb_trailing_silence_skips_distant_next_word(tmp_path: Path) -> None:
    import wave

    from podcast_mcp.edits.inaudible_cuts import _absorb_trailing_silence

    ws = tmp_path / "far"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    sr = 16000
    pcm = np.zeros(sr * 8, dtype=np.int16)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())

    p = EpisodeProject.create("far", str(ws))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=8.0),
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=0.5, end=1.0),
                TranscriptWord(text="b", start=5.0, end=5.5),
            ],
        )
    ]
    cfg = InaudibleCutConfig(
        absorb_trailing_silence_max_sec=2.0,
        absorb_trailing_silence_retain_sec=0.4,
    )
    new_end, absorbed = _absorb_trailing_silence(
        p, "host", wav, 1.0, level_profile=file_level_profile(wav), config=cfg, sample_rate=sr
    )
    assert absorbed is False
    assert new_end == 1.0


def test_absorb_trailing_silence_skips_when_gap_not_quiet(tmp_path: Path) -> None:
    import wave

    from podcast_mcp.edits.inaudible_cuts import _absorb_trailing_silence

    ws = tmp_path / "noisy"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    sr = 16000
    t = np.arange(sr * 4, dtype=np.float32) / sr
    sig = 1e-4 * np.random.default_rng(3).standard_normal(t.size).astype(np.float32)
    voice = (t < 1.0) | (t >= 2.2)
    sig[voice] += 0.3 * np.sin(2 * np.pi * 220 * t[voice])
    breath = (t >= 1.4) & (t < 1.8)
    sig[breath] += 0.05 * np.sin(2 * np.pi * 220 * t[breath])
    pcm = (np.clip(sig, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())

    p = EpisodeProject.create("noisy", str(ws))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=4.0),
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=0.5, end=1.0),
                TranscriptWord(text="b", start=2.2, end=2.6),
            ],
        )
    ]
    cfg = InaudibleCutConfig(
        absorb_trailing_silence_max_sec=2.0,
        absorb_trailing_silence_retain_sec=0.4,
        absorb_trailing_silence_quiet_over_floor_db=-3.0,
    )
    new_end, absorbed = _absorb_trailing_silence(
        p, "host", wav, 1.0, level_profile=file_level_profile(wav), config=cfg, sample_rate=sr
    )
    assert absorbed is False
    assert new_end == 1.0


def test_absorb_trailing_silence_disabled_and_no_next_word(tmp_path: Path) -> None:
    import wave
    from unittest.mock import patch

    from podcast_mcp.edits.inaudible_cuts import (
        _absorb_trailing_silence,
        _region_is_quiet,
        optimize_source_cut_range,
    )

    ws = tmp_path / "edge"
    raw = ws / "raw"
    raw.mkdir(parents=True)
    wav = raw / "host.wav"
    sr = 16000
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.zeros(sr * 3, dtype=np.int16).tobytes())
    p = EpisodeProject.create("edge", str(ws))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=3.0),
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="only", start=0.2, end=0.5),
                TranscriptWord(text="next", start=1.5, end=1.8),
            ],
        )
    ]
    disabled = InaudibleCutConfig(absorb_trailing_silence=False)
    end, ok = _absorb_trailing_silence(
        p, "host", wav, 0.5, level_profile=file_level_profile(wav), config=disabled
    )
    assert ok is False and end == 0.5
    enabled = InaudibleCutConfig(absorb_trailing_silence=True)
    end2, ok2 = _absorb_trailing_silence(
        p, "host", wav, 1.8, level_profile=file_level_profile(wav), config=enabled
    )
    assert ok2 is False and end2 == 1.8
    assert _region_is_quiet(
        wav, 0.5, 0.505, quiet_db=-40, hop_ms=10, sample_rate=sr, audio_cache=None
    )
    missing = tmp_path / "nope.wav"
    assert (
        _region_is_quiet(
            missing, 0.0, 0.5, quiet_db=-40, hop_ms=10, sample_rate=sr, audio_cache=None
        )
        is False
    )
    with (
        patch(
            "podcast_mcp.edits.inaudible_cuts.load_mono_window",
            return_value=np.zeros(80, dtype=np.float32),
        ),
        patch(
            "podcast_mcp.edits.inaudible_cuts._rms_db_hops",
            return_value=[],
        ),
    ):
        assert (
            _region_is_quiet(
                wav, 0.0, 0.5, quiet_db=-40, hop_ms=10, sample_rate=sr, audio_cache=None
            )
            is False
        )
    # Exception path inside optimize_source_cut_range absorb call
    with (
        patch(
            "podcast_mcp.edits.inaudible_cuts._absorb_trailing_silence",
            side_effect=RuntimeError("boom"),
        ),
        patch(
            "podcast_mcp.edits.inaudible_cuts.load_mono_window",
            return_value=np.zeros(80, dtype=np.float32),
        ),
    ):
        opt = optimize_source_cut_range(
            p, "host", 0.2, 0.5, config=enabled, force_enabled=True, defaults=load_defaults()
        )
    assert opt.end >= opt.start


def test_cut_word_index_is_kept_until_a_word_changes(tmp_path: Path) -> None:
    p = _project(tmp_path)
    transcript = p.transcripts[0]
    transcript.words = [
        TranscriptWord(text="a", start=1.0, end=1.2),
        TranscriptWord(text="b", start=2.0, end=2.2),
    ]
    first = CutWordIndex.from_transcript(transcript, "host")
    assert CutWordIndex.from_transcript(transcript, "host") is first
    # The index reads each word against its track, so another track gets its own.
    assert CutWordIndex.from_transcript(transcript, "guest") is not first

    transcript.words[1].suppressed = True
    changed = CutWordIndex.from_transcript(transcript, "host")
    assert changed is not first
    assert changed.live_word_spans(0.0, 5.0) == [(1.0, 1.2)]
    assert first.live_word_spans(0.0, 5.0) == [(1.0, 1.2), (2.0, 2.2)]

    transcript.words.append(TranscriptWord(text="c", start=3.0, end=3.2))
    assert CutWordIndex.from_transcript(transcript, "host").live_word_spans(0.0, 5.0) == [
        (1.0, 1.2),
        (3.0, 3.2),
    ]


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_score_all_samples_matches_scoring_each_sample(dtype):
    cfg = InaudibleCutConfig()
    rng = np.random.default_rng(3)
    tone = np.sin(np.arange(300) * 0.21) * 0.3
    for samples in (
        rng.normal(0.0, 0.1, 200),
        rng.normal(0.0, 0.1, 1500),
        np.round(rng.normal(0.0, 0.1, 120) * 10) / 10,
        tone + rng.normal(0.0, 0.01, 300),
        rng.normal(0.0, 0.1, 20),
        rng.normal(0.0, 0.1, 8),
    ):
        x = samples.astype(dtype)
        expected = [_score_samples(x, i, cfg) for i in range(x.size)]
        assert _score_all_samples(x, cfg).tolist() == expected


def test_cut_word_index_sorted_and_unsorted_paths_match() -> None:
    sorted_words = [
        TranscriptWord(text="a", start=1.0, end=1.3),
        TranscriptWord(text="b", start=1.5, end=1.8, suppressed=True),
        TranscriptWord(text="c", start=2.0, end=2.4, audibility_status="bleed"),
        TranscriptWord(text="d", start=3.0, end=3.3),
        TranscriptWord(text="e", start=3.3, end=3.6),
    ]
    unsorted_words = [
        sorted_words[0],
        sorted_words[1],
        sorted_words[4],
        sorted_words[2],
        sorted_words[3],
    ]
    idx_sorted = CutWordIndex._index_words(sorted_words, "host")
    idx_unsorted = CutWordIndex._index_words(unsorted_words, "host")

    assert idx_sorted.boundaries == tuple(
        sorted(
            (float(b), o)
            for i, w in enumerate(sorted_words)
            if not w.suppressed
            for o, b in ((2 * i, w.start), (2 * i + 1, w.end))
        )
    )
    assert idx_sorted.retained == tuple(
        sorted(
            (float(b), float(w.start), float(w.end))
            for w in sorted_words
            if not w.suppressed
            for b in (w.start, w.end)
        )
    )
    assert idx_sorted.live_ends == tuple(sorted(e for _s, e in idx_sorted.live_spans))
    assert idx_sorted.has_bleed_overlap(2.1, 2.2)
    assert not idx_sorted.has_bleed_overlap(1.0, 1.4)
    assert idx_sorted.live_word_spans(0.9, 3.7) == [
        (1.0, 1.3),
        (2.0, 2.4),
        (3.0, 3.3),
        (3.3, 3.6),
    ]
    assert idx_unsorted.starts == idx_sorted.starts
    assert idx_unsorted.retained == idx_sorted.retained
    assert idx_unsorted.nearest_boundary(2.35, 0.2) == 2.4
    assert idx_sorted.nearest_boundary(2.35, 0.2) == 2.4
    assert idx_sorted.prev_end(2.9) == 2.4
    assert idx_unsorted.prev_end(2.9) == 2.4


def test_cut_word_index_for_window_matches_full_index_on_large_and_edge_transcripts(
    tmp_path: Path,
) -> None:
    words: list[TranscriptWord] = []
    for i in range(320):
        t = i * 1.0
        if i == 50:
            words.append(TranscriptWord(text=f"sup{i}", start=t, end=t + 0.4, suppressed=True))
        elif i == 120:
            words.append(TranscriptWord(text=f"zero{i}", start=t, end=t))
        elif 145 <= i <= 148:
            words.append(
                TranscriptWord(text=f"bleed{i}", start=t, end=t + 0.3, audibility_status="bleed")
            )
        elif 155 <= i <= 165:
            # 10s silent gap with a suppressed word at 160 so after_live != after_audible.
            if i == 160:
                words.append(TranscriptWord(text="sup_gap", start=t, end=t + 0.2, suppressed=True))
        else:
            words.append(TranscriptWord(text=f"w{i}", start=t, end=t + 0.5))

    tr = Transcript(track_id="host", words=words)
    full = CutWordIndex._index_words(words, "host")
    lo, hi = 140.0, 152.0
    win = CutWordIndex.for_window(tr, "host", lo, hi)
    assert not tr.peek_memoized_words("cut_word_index:host")[0]

    p = _project(tmp_path)
    p.transcripts = [tr]

    for t in (143.0, 145.1, 149.2, 151.0):
        assert win.nearest_boundary(t, 0.2) == full.nearest_boundary(t, 0.2)
    assert win.prev_end(143.0) == full.prev_end(143.0)
    assert win.prev_end(140.1) == full.prev_end(140.1)
    assert win.next_start(p, "host", 149.0) == full.next_start(p, "host", 149.0)
    assert win.next_start(p, "host", 151.5) == full.next_start(p, "host", 151.5)
    assert win.next_start(p, "host", 151.5, audible=True) == full.next_start(
        p, "host", 151.5, audible=True
    )
    for es, ee in ((144.0, 146.0), (149.0, 150.0)):
        rv_w = win.retained_view(es, ee)
        rv_f = full.retained_view(es, ee)
        for q in (143.9, 144.0, 146.0, 149.0, 150.0):
            assert rv_w.distance(q) == rv_f.distance(q)

    # Unsorted transcript falls back cleanly to full memoized index.
    unsorted = list(words)
    unsorted[10], unsorted[11] = unsorted[11], unsorted[10]
    tr_unsorted = Transcript(track_id="host", words=unsorted)
    win_unsorted = CutWordIndex.for_window(tr_unsorted, "host", lo, hi)
    assert tr_unsorted.peek_memoized_words("cut_word_index:host")[0]
    assert win_unsorted == CutWordIndex.from_transcript(tr_unsorted, "host")

    # Warm memo is returned directly by for_window.
    CutWordIndex.from_transcript(tr, "host")
    assert CutWordIndex.for_window(tr, "host", lo, hi) is CutWordIndex.from_transcript(tr, "host")


def test_optimize_timeline_cut_range_skips_index_when_disabled_and_matches_full_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _project(tmp_path)
    p.timeline.clips[0] = Clip(
        id="h1", track_id="host", source_start=0.0, source_end=400.0, timeline_start=0.0
    )
    p.timeline.duration_sec = 400.0
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=f"w{i}", start=i * 1.0, end=i * 1.0 + 0.5) for i in range(350)
            ],
        )
    ]

    called = 0
    real_for_window = CutWordIndex.for_window

    def spy_for_window(tr: Transcript | None, track_id: str, lo: float, hi: float) -> CutWordIndex:
        nonlocal called
        called += 1
        return real_for_window(tr, track_id, lo, hi)

    monkeypatch.setattr(CutWordIndex, "for_window", spy_for_window)
    disabled = optimize_timeline_cut_range(
        p, "host", 150.1, 151.4, force_enabled=False, defaults=load_defaults()
    )
    assert called == 0
    assert disabled.start == 150.1 and disabled.end == 151.4

    fake = np.array([0.5, 0.3, 0.05, 0.01, 0.05, 0.3, 0.5], dtype=np.float32)
    with patch("podcast_mcp.edits.inaudible_cuts.load_mono_window", return_value=fake):
        windowed_opt = optimize_timeline_cut_range(
            p, "host", 150.12, 151.42, force_enabled=True, defaults=load_defaults()
        )
        assert called == 1
        CutWordIndex.from_transcript(p.transcripts[0], "host")
        full_opt = optimize_timeline_cut_range(
            p, "host", 150.12, 151.42, force_enabled=True, defaults=load_defaults()
        )
    assert windowed_opt == full_opt

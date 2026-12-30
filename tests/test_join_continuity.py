"""Synthetic tests for Layer-1 join continuity scoring."""

from __future__ import annotations

import wave
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import multistream_media as media
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audio_cache import track_level_profile
from podcast_mcp.edits.cut_safety import assess_proposed_cut
from podcast_mcp.edits.join_continuity import (
    JoinContinuityConfig,
    assess_existing_join,
    assess_project_joins,
    score_splice_samples,
)
from podcast_mcp.edits.join_speech import find_speech_crossings
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.timeline import SegmentRef
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import linear_rms

# The lab tape's levels: a -42 dBFS voice floor and a -15 dBFS voice level.
LAB_LEVELS = LevelProfile(room_db=-60.0, speech_db=-15.0, loud_db=-9.0)


def _cfg(**kwargs) -> JoinContinuityConfig:
    base = dict(
        calibrate=False,
        force_review_multi_hot=False,
        side_sec=0.045,
        sample_rate=16000,
    )
    base.update(kwargs)
    return JoinContinuityConfig(**base)


def test_click_splice_fails() -> None:
    sr = 16000
    n = int(0.05 * sr)
    left = np.zeros(n)
    right = np.zeros(n)
    right[0] = 1.0
    risk, hits = score_splice_samples(left, right, sample_rate=sr, config=_cfg())
    click = next(h for h in hits if h.name == "click")
    assert click.score > 0.5
    assert risk > 0.28


def test_smooth_tone_passes() -> None:
    sr = 16000
    n = int(0.08 * sr)
    t = np.arange(n) / sr
    tone = 0.2 * np.sin(2 * np.pi * 220 * t)
    risk, hits = score_splice_samples(tone, tone.copy(), sample_rate=sr, config=_cfg())
    assert risk < 0.48
    assert all(h.name != "insufficient_audio" for h in hits)


def test_level_jump_elevates() -> None:
    sr = 16000
    n = int(0.05 * sr)
    left = 0.01 * np.sin(2 * np.pi * 200 * np.arange(n) / sr)
    right = 0.5 * np.sin(2 * np.pi * 200 * np.arange(n) / sr)
    risk, _ = score_splice_samples(left, right, sample_rate=sr, config=_cfg())
    quiet = 0.2 * np.sin(2 * np.pi * 200 * np.arange(n) / sr)
    risk_ok, _ = score_splice_samples(quiet, quiet.copy(), sample_rate=sr, config=_cfg())
    assert risk > risk_ok


def test_spectral_jump_elevates() -> None:
    sr = 16000
    n = int(0.06 * sr)
    left = 0.3 * np.sin(2 * np.pi * 180 * np.arange(n) / sr)
    right = np.random.default_rng(0).normal(0, 0.25, n)
    risk, hits = score_splice_samples(left, right, sample_rate=sr, config=_cfg())
    flux = next(h for h in hits if h.name == "spectral_flux")
    assert flux.score > 0.2
    assert risk > 0.2


def test_hot_onset_scores() -> None:
    sr = 16000
    n = int(0.05 * sr)
    left = 0.05 * np.sin(2 * np.pi * 200 * np.arange(n) / sr)
    right = np.zeros(n)
    right[: n // 4] = 0.8
    _, hits = score_splice_samples(left, right, sample_rate=sr, config=_cfg().at_levels(LAB_LEVELS))
    onset = next(h for h in hits if h.name == "onset_collision")
    assert onset.score > 0.3


def test_short_audio_fail_closed() -> None:
    risk, hits = score_splice_samples(np.zeros(4), np.zeros(4), sample_rate=16000, config=_cfg())
    assert risk == 1.0
    assert hits[0].name == "insufficient_audio"


def test_verdict_thresholds() -> None:
    from podcast_mcp.edits.join_continuity import JoinTarget, _finalize

    cfg = _cfg(pass_below=0.28, review_below=0.48)
    samples = np.random.default_rng(0).normal(0, 0.1, 16000)
    for risk, expected in ((0.1, "pass"), (0.35, "review"), (0.7, "fail")):
        rep = _finalize(
            JoinTarget(track_id="t", mode="test", join_sec=1.0, timebase="source"),
            risk=risk,
            hits=[],
            samples=samples,
            cfg=cfg,
        )
        assert rep.verdict == expected
        assert "disclaimer" in rep.to_dict()
        assert rep.disclaimer


def test_short_window_detector_fallbacks() -> None:
    from dataclasses import replace

    from podcast_mcp.edits.join_continuity_scoring import _onset_hit, _spectral_flux_hit
    from podcast_mcp.edits.join_cost_spectral import measure_splice_side_features

    base = measure_splice_side_features(
        np.zeros(16, dtype=np.float32), sample_rate=16000, from_end=False
    )
    empty_side = replace(base, flux_mag=None, onset_early_db=None)
    cfg = _cfg()
    onset = _onset_hit(empty_side, cfg)
    assert onset.score == 0.5
    assert onset.detail == {"error": "short"}
    flux = _spectral_flux_hit(empty_side, empty_side, cfg)
    assert flux.score == 0.5
    assert flux.detail == {"error": "short"}


def test_short_audio_skips_calibration() -> None:
    from podcast_mcp.edits.join_continuity import _apply_calibration

    cfg = _cfg(calibrate=True)
    risk, cal, nat = _apply_calibration(0.4, [], np.zeros(100), cfg)
    assert cal is False
    assert nat is None
    assert risk == 0.4


def test_multi_hot_forces_review() -> None:
    from podcast_mcp.edits.join_continuity import DetectorHit, _verdict

    cfg = _cfg(force_review_multi_hot=True, pass_below=0.28, review_below=0.48)
    hits = [
        DetectorHit("a", 0.7, 1.0),
        DetectorHit("b", 0.7, 1.0),
    ]
    verdict, reasons, adj = _verdict(0.1, cfg, hits)
    assert verdict == "review"
    assert any("multi_hot" in r for r in reasons)
    assert adj >= cfg.pass_below


def test_forensic_detectors_present() -> None:
    sr = 16000
    n = int(0.1 * sr)
    left = 0.2 * np.sin(2 * np.pi * 250 * np.arange(n) / sr)
    right = np.random.default_rng(4).normal(0, 0.2, n)
    _, hits = score_splice_samples(left, right, sample_rate=sr, config=_cfg())
    names = {h.name for h in hits}
    assert "bicoherence_proxy" in names
    assert "late_energy_ratio" in names
    assert "lsf_mahalanobis" in names
    assert "mca_join_cost" in names
    assert "weighted_spectral_join" in names


def test_weighted_fusion_in_hits() -> None:
    sr = 16000
    n = int(0.06 * sr)
    left = np.sin(2 * np.pi * 200 * np.arange(n) / sr)
    right = np.random.default_rng(5).normal(0, 0.3, n)
    risk, hits = score_splice_samples(left, right, sample_rate=sr, config=_cfg())
    w = next(h for h in hits if h.name == "weighted_spectral_join")
    assert 0.0 <= w.score <= 1.0
    assert 0.0 <= risk <= 1.0


def _tiny_project(minimal_project: Path, sample_wav: Path, *, gated_tail_sec: float = 0.0):
    """A host track of a steady tone; ``gated_tail_sec`` of digital silence ends it, as a
    noise gate leaves a track, so the track has a room to tell its tone from."""
    project = load_project(minimal_project)
    raw = project.workspace_path() / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    if gated_tail_sec:
        with wave.open(str(dest), "rb") as source:
            params = source.getparams()
            frames = bytearray(source.readframes(source.getnframes()))
        width = params.sampwidth * params.nchannels
        tail = round(gated_tail_sec * params.framerate) * width
        frames[len(frames) - tail :] = bytes(tail)
        with wave.open(str(dest), "wb") as out:
            out.setparams(params)
            out.writeframes(bytes(frames))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    project.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=0.5,
            timeline_start=0.0,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=1.0,
            source_end=1.5,
            timeline_start=0.5,
        ),
    ]
    save_project(project, minimal_project)
    return load_project(minimal_project)


def test_assess_proposed_cut_and_project_joins(minimal_project: Path, sample_wav: Path) -> None:
    project = _tiny_project(minimal_project, sample_wav)
    cfg = _cfg(calibrate=False)
    rep = assess_proposed_cut(
        project, "host", 0.2, 0.4, timebase="source", config=cfg, defaults=load_defaults()
    )
    assert rep.mode == "proposed_cut"
    assert rep.verdict in ("pass", "review", "fail")
    assert "cut " in " ".join(rep.reasons)

    sweep = assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())
    assert sweep["join_count"] == 1
    assert sweep["worst"] is not None
    assert "disclaimer" in sweep


def test_existing_join_scores_the_splice_sides(minimal_project: Path) -> None:
    """A timeline join on a clip splice abuts the left clip's end and the right clip's
    start; the raw audio around the resume point alone is not the join (#775)."""
    project = load_project(minimal_project)
    raw = project.workspace_path() / "raw" / "host.wav"
    sr = 16000
    t = np.arange(2 * sr) / sr
    samples = np.where(t < 1.0, 0.5 * np.sin(2 * np.pi * 220.0 * t), 0.0).astype(np.float32)
    pcm = (samples * 32767).astype("<i2")
    with wave.open(str(raw), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(pcm.tobytes())
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    # Left clip ends inside the tone; right clip resumes in the silent half.
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=0.5, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=1.5, source_end=2.0, timeline_start=0.5),
    ]
    save_project(project, minimal_project)
    project = load_project(minimal_project)

    from podcast_mcp.edits.join_continuity import assess_existing_join

    rep = assess_existing_join(
        project, "host", 0.5, timebase="timeline", config=_cfg(), defaults=load_defaults()
    )
    level = next(h for h in rep.detectors if h.name == "level_jump")
    assert level.detail["pre_db"] > -12.0
    assert level.detail["post_db"] < -100.0
    assert level.score == 1.0

    sweep = assess_project_joins(project, track_id="host", config=_cfg(), defaults=load_defaults())
    assert sweep["join_count"] == 1
    assert sweep["joins"][0]["source_gap_sec"] == 1.0
    (join,) = sweep["joins"]
    skipped = ("source_gap_sec", "speech", "verdict", "reasons")
    assert {k: v for k, v in join.items() if k not in skipped} == {
        k: v for k, v in rep.to_dict().items() if k not in ("verdict", "reasons")
    }
    # The left clip ends 500 ms before the tone stops: a clipped tail on the sweep too,
    # and a row with a crossing never reads pass.
    assert sweep["speech_cross_count"] == 1
    assert join["speech"][0]["direction"] == "clipped_tail"
    assert join["speech"][0]["removed_ms"] == pytest.approx(500.0, abs=20.0)
    assert rep.verdict == "fail"
    assert join["verdict"] == "fail"
    assert join["reasons"] == rep.reasons


def test_inaudible_splice_passes_with_its_levels(minimal_project: Path) -> None:
    """Room tone against gated digital silence is 18 dB or more under the track's voice floor
    on both sides: no level-jump fail, one ``inaudible_splice`` hit, verdict pass."""
    project = load_project(minimal_project)
    raw = project.workspace_path() / "raw" / "host.wav"
    sr = 16000
    rng = np.random.default_rng(3)
    voice = (0.1 * np.sqrt(2) * np.sin(2 * np.pi * 220 * np.arange(sr) / sr)).astype(np.float32)
    samples = np.concatenate(
        [
            rng.normal(0, 10 ** (-75 / 20), sr).astype(np.float32),
            np.zeros(sr, dtype=np.float32),
            voice,
        ]
    )
    pcm = (samples * 32767).astype("<i2")
    with wave.open(str(raw), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(pcm.tobytes())
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=3.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=0.5, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=1.5, source_end=2.0, timeline_start=0.5),
    ]
    save_project(project, minimal_project)
    project = load_project(minimal_project)

    from podcast_mcp.edits.join_continuity import assess_existing_join

    rep = assess_existing_join(
        project, "host", 0.5, timebase="timeline", config=_cfg(), defaults=load_defaults()
    )
    assert rep.verdict == "pass"
    assert rep.risk == 0.0
    assert [h.name for h in rep.detectors] == ["inaudible_splice"]
    assert rep.detectors[0].detail["floor_db"] == pytest.approx(-65.0, abs=0.5)
    assert rep.detectors[0].detail["left_db"] < -65.0
    assert rep.detectors[0].detail["right_db"] == -200.0
    assert "inaudible splice: both sides below -65 dBFS" in rep.reasons
    proposed = assess_proposed_cut(
        project, "host", 0.5, 1.5, timebase="source", config=_cfg(), defaults=load_defaults()
    )
    assert proposed.verdict == "pass"
    assert [h.name for h in proposed.detectors] == ["inaudible_splice"]
    sweep = assess_project_joins(project, track_id="host", config=_cfg(), defaults=load_defaults())
    assert sweep["pass_count"] == 1 and sweep["fail_count"] == 0


def test_sweep_row_with_a_speech_crossing_is_never_a_pass(
    minimal_project: Path, sample_wav: Path
) -> None:
    """The continuity detectors score the splice's texture; a cut through the track's own
    voice at that join is a defect whatever they score, so the row reads review. The
    tiny fixture cuts 0.5 s out of a steady tone, which the crossing detector reads as a
    clipped onset and tail, while the splice itself scores pass."""
    from podcast_mcp.edits.join_continuity import assess_existing_join

    project = _tiny_project(minimal_project, sample_wav, gated_tail_sec=0.5)
    cfg = _cfg()
    rep = assess_existing_join(
        project, "host", 0.5, timebase="timeline", config=cfg, defaults=load_defaults()
    )
    assert rep.verdict == "pass"

    sweep = assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())
    (row,) = sweep["joins"]
    assert [c["direction"] for c in row["speech"]] == ["clipped_tail", "clipped_onset"]
    assert row["verdict"] == "review"
    assert row["risk"] == rep.to_dict()["risk"]
    assert row["reasons"] == [
        *rep.reasons,
        "voiced speech cut through this join (see speech); never a pass",
    ]
    assert sweep["pass_count"] == 0 and sweep["review_count"] == 1
    assert sweep["speech_cross_count"] == 2


def test_project_join_sweep_shares_decode_and_baseline(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import join_continuity as jc

    project = _tiny_project(minimal_project, sample_wav)
    project.clips.append(
        Clip(id="c3", track_id="host", source_start=1.6, source_end=1.9, timeline_start=1.0)
    )
    cfg = _cfg(calibrate=True)
    individual = [
        jc.assess_existing_join(project, "host", t, config=cfg, defaults=load_defaults()).to_dict()
        for t in (0.5, 1.0)
    ]
    counts = {"decode": 0, "baseline": 0}
    decode = jc._resolve_source_samples
    baseline = jc._natural_baseline_p95

    def counted_decode(*args, **kwargs):
        counts["decode"] += 1
        return decode(*args, **kwargs)

    def counted_baseline(*args, **kwargs):
        counts["baseline"] += 1
        return baseline(*args, **kwargs)

    monkeypatch.setattr(jc, "_resolve_source_samples", counted_decode)
    monkeypatch.setattr(jc, "_natural_baseline_p95", counted_baseline)
    sweep = jc.assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())
    assert counts == {"decode": 1, "baseline": 1}
    for actual, expected in zip(sweep["joins"], individual, strict=True):
        skipped = ("source_gap_sec", "speech", "verdict", "reasons")
        assert {k: v for k, v in actual.items() if k not in skipped} == {
            k: v for k, v in expected.items() if k not in ("verdict", "reasons")
        }
        if actual["speech"] and expected["verdict"] == "pass":
            assert actual["verdict"] == "review"
            assert actual["reasons"][:-1] == expected["reasons"]
        else:
            assert actual["verdict"] == expected["verdict"]
            assert actual["reasons"] == expected["reasons"]


def test_project_join_sweep_keeps_one_bounded_wav_reader(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import join_continuity as jc

    project = _tiny_project(minimal_project, sample_wav)
    project.clips.append(
        Clip(id="c3", track_id="host", source_start=1.6, source_end=1.9, timeline_start=1.0)
    )
    opened: list[str] = []
    real_open = jc.open_wav

    def counted_open(path):
        opened.append(str(path))
        return real_open(path)

    monkeypatch.setattr(jc, "open_wav", counted_open)
    monkeypatch.setattr(
        jc,
        "_click_check_hires",
        lambda *_args: pytest.fail("the sweep must reuse its high-rate reader"),
    )
    sweep = jc.assess_project_joins(
        project, track_id="host", config=_cfg(), defaults=load_defaults()
    )
    assert sweep["join_count"] == 2
    assert len(opened) == 1


def test_project_join_sweep_batches_unsupported_container_windows(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import join_continuity as jc
    from podcast_mcp.util.binaries import resolve_ffmpeg
    from podcast_mcp.util.process import run

    project = _tiny_project(minimal_project, sample_wav)
    project.clips.append(
        Clip(id="c3", track_id="host", source_start=1.6, source_end=1.9, timeline_start=1.0)
    )
    flac = project.workspace_path() / "raw" / "host.flac"
    run([resolve_ffmpeg(), "-y", "-v", "error", "-i", str(sample_wav), str(flac)], check=True)
    project.tracks[0].media.path = "raw/host.flac"
    cfg = _cfg()
    individual = [
        jc.assess_existing_join(
            project, "host", join_t, config=cfg, defaults=load_defaults()
        ).to_dict()
        for join_t in (0.5, 1.0)
    ]
    commands = []
    temporary_dirs = []
    temporary_directory = jc.tempfile.TemporaryDirectory

    @contextmanager
    def tracked_temporary_directory(*args, **kwargs):
        with temporary_directory(*args, **kwargs) as directory:
            temporary_dirs.append(Path(directory))
            yield directory

    def counted_run(*args, **kwargs):
        commands.append(args[0])
        return run(*args, **kwargs)

    monkeypatch.setattr(jc, "run", counted_run)
    monkeypatch.setattr(jc.tempfile, "TemporaryDirectory", tracked_temporary_directory)
    sweep = jc.assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())
    assert len([cmd for cmd in commands if Path(cmd[0]).name == "ffmpeg"]) == 1
    assert len(temporary_dirs) == 1 and not temporary_dirs[0].exists()
    for actual, expected in zip(sweep["joins"], individual, strict=True):
        if actual["speech"] and expected["verdict"] == "pass":
            assert actual["verdict"] == "review"
        else:
            assert actual["verdict"] == expected["verdict"]
        assert actual["risk"] == pytest.approx(expected["risk"], abs=0.01)


def test_unsupported_click_windows_match_individual_flac(tmp_path: Path, sample_wav: Path) -> None:
    from podcast_mcp.edits import join_continuity as jc
    from podcast_mcp.util.binaries import resolve_ffmpeg
    from podcast_mcp.util.process import run

    flac = tmp_path / "source.flac"
    run([resolve_ffmpeg(), "-y", "-v", "error", "-i", str(sample_wav), str(flac)], check=True)
    joins = [(1.2, 1.2), (0.01, 0.01), (0.3, 0.8), (1.2, 1.2), (100.0, 100.0)]
    with jc._highrate_click_scorer(flac, source_joins=joins) as score:
        actual = [score(join) for join in joins]
    expected = [jc._score_single_highrate_window(flac, join, side_sec=0.02) for join in joins]
    for got, want in zip(actual, expected, strict=True):
        if want is None:
            assert got is None
        else:
            assert got == pytest.approx(want, rel=1e-5)


@pytest.mark.parametrize("name", ["st.mkv", "kid.ogg", "two_b.mkv"])
def test_click_batch_scores_the_first_audio_stream(tmp_path: Path, name: str) -> None:
    from podcast_mcp.edits import join_continuity as jc

    source = media.multistream(tmp_path, name)
    oracle_dir = tmp_path / "oracle"
    oracle_dir.mkdir()
    oracle = media.first_stream_only(source, oracle_dir)
    joins = [(0.5, 0.5), (0.8, 0.9)]
    batch = jc._score_highrate_batches(source, joins, side_sec=0.02)
    expected = jc._score_highrate_batches(oracle, joins, side_sec=0.02)
    assert all(score is not None for score in expected.values())
    for join in joins:
        single = jc._score_single_highrate_window(source, join, side_sec=0.02)
        assert batch[join] == pytest.approx(expected[join], rel=1e-5)
        assert batch[join] == pytest.approx(single, rel=1e-5)


def test_click_batch_bounds_temporary_bytes_for_long_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import join_continuity as jc

    path = tmp_path / "long.flac"
    path.write_bytes(b"fixture")
    joins = [(float(7200 + i), float(9000 + i)) for i in range(18)]
    sizes: list[int] = []
    commands: list[list[str]] = []
    directories: list[Path] = []
    temporary_directory = jc.tempfile.TemporaryDirectory

    @contextmanager
    def tracked_temporary_directory(*args, **kwargs):
        with temporary_directory(*args, **kwargs) as directory:
            directories.append(Path(directory))
            yield directory

    def fake_run(command, **_kwargs):
        commands.append(command)
        outputs = [Path(word) for word in command if str(word).endswith(".f32le")]
        for output in outputs:
            np.zeros(4800, dtype=np.float32).tofile(output)
        sizes.append(sum(output.stat().st_size for output in outputs))

    monkeypatch.setattr(jc, "run", fake_run)
    monkeypatch.setattr(jc.tempfile, "TemporaryDirectory", tracked_temporary_directory)
    scores = jc._score_highrate_batches(path, joins, side_sec=0.02)
    assert list(scores) == joins
    assert len(commands) == 2
    # Two seeked side windows per join, so a batch of 16 joins holds 32 short outputs.
    assert sizes == [16 * 2 * 4800 * 4, 2 * 2 * 4800 * 4]
    assert all("-ss" in command and "-t" in command for command in commands)
    assert all(not directory.exists() for directory in directories)


def test_click_batch_failure_falls_back_per_join_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import join_continuity as jc

    path = tmp_path / "source.flac"
    path.write_bytes(b"fixture")
    calls: list[float] = []
    directories: list[Path] = []
    temporary_directory = jc.tempfile.TemporaryDirectory

    @contextmanager
    def tracked_temporary_directory(*args, **kwargs):
        with temporary_directory(*args, **kwargs) as directory:
            directories.append(Path(directory))
            yield directory

    def fail_batch(*_args, **_kwargs):
        raise RuntimeError("one output failed")

    def fallback(_path, join, *, side_sec):
        calls.append(join)
        return join[1] if join != (2.0, 2.5) else None

    monkeypatch.setattr(jc, "run", fail_batch)
    monkeypatch.setattr(jc, "_score_single_highrate_window", fallback)
    monkeypatch.setattr(jc.tempfile, "TemporaryDirectory", tracked_temporary_directory)
    joins = [(1.0, 1.0), (2.0, 2.5), (3.0, 3.0)]
    scores = jc._score_highrate_batches(path, joins, side_sec=0.02)
    assert scores == {(1.0, 1.0): 1.0, (2.0, 2.5): None, (3.0, 3.0): 3.0}
    assert calls == joins
    assert len(directories) == 1 and not directories[0].exists()


def test_assess_proposed_cut_rejects_inverted(minimal_project: Path) -> None:
    project = load_project(minimal_project)
    with pytest.raises(ValueError, match="cut_end"):
        assess_proposed_cut(project, "host", 1.0, 0.5, config=_cfg(), defaults=load_defaults())


def _write_tone_with_click(raw: Path, *, click_at_sec: float) -> None:
    """2 s of a 220 Hz tone at 16 kHz with one 0.9 FS impulse at ``click_at_sec``."""
    sr = 16000
    t = np.arange(2 * sr) / sr
    samples = (0.1 * np.sin(2 * np.pi * 220.0 * t)).astype(np.float32)
    samples[int(click_at_sec * sr)] += 0.9
    with wave.open(str(raw), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes((samples * 32767).astype("<i2").tobytes())


def test_verdict_holds_when_an_edge_moves_within_the_tolerance(minimal_project: Path) -> None:
    project = load_project(minimal_project)
    _write_tone_with_click(project.workspace_path() / "raw" / "host.wav", click_at_sec=1.004)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    project = load_project(save_project(project, minimal_project))
    point = _cfg(edge_tolerance_ms=0.0, force_review_multi_hot=True)
    tolerant = _cfg(edge_tolerance_ms=3.0, force_review_multi_hot=True)

    at_edge = assess_proposed_cut(
        project, "host", 0.5, 1.0, timebase="source", config=point, defaults=load_defaults()
    )
    moved = assess_proposed_cut(
        project, "host", 0.5, 1.003, timebase="source", config=point, defaults=load_defaults()
    )
    assert (at_edge.verdict, moved.verdict) == ("review", "fail")
    assert at_edge.risk < 0.48 < moved.risk

    stable = assess_proposed_cut(
        project, "host", 0.5, 1.0, timebase="source", config=tolerant, defaults=load_defaults()
    )
    stable_moved = assess_proposed_cut(
        project, "host", 0.5, 1.003, timebase="source", config=tolerant, defaults=load_defaults()
    )
    assert (stable.verdict, stable_moved.verdict) == ("fail", "fail")
    assert "worst edge placement +0/+3 ms within +-3 ms" in stable.reasons
    assert stable.risk > 0.48
    assert next(h for h in stable.detectors if h.name == "click").score == 1.0


def test_proposed_cut_reports_the_highest_tolerated_placement_risk(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import join_continuity
    from podcast_mcp.edits.join_detectors import DetectorHit

    scores = iter((0.2, 0.51, 0.55, 0.6, 0.7, 0.75, 0.73, 0.85, 0.9))

    def score(*args, **kwargs):
        risk = next(scores)
        return risk, [DetectorHit("probe", risk, 1.0, {"score": risk})]

    monkeypatch.setattr(
        join_continuity, "_resolve_source_samples", lambda *args, **kwargs: np.ones(32000)
    )
    monkeypatch.setattr(join_continuity, "score_splice_samples", score)
    monkeypatch.setattr(
        join_continuity,
        "track_level_profile",
        lambda *args, **kwargs: LAB_LEVELS,
    )
    project = load_project(minimal_project)

    report = assess_proposed_cut(
        project,
        "host",
        0.5,
        1.0,
        timebase="source",
        config=_cfg(edge_tolerance_ms=3.0),
        defaults=load_defaults(),
    )

    assert report.verdict == "fail"
    assert report.risk == pytest.approx(0.9)
    assert report.detectors[0].detail["score"] == pytest.approx(0.9)


@pytest.mark.parametrize("tolerance_ms", [0.0, 3.0])
@pytest.mark.parametrize("edges", [(4, 485), (8, 485), (234, 485), (234, 1_590)])
def test_placement_search_reuses_spectral_work_and_matches_every_pair(
    monkeypatch: pytest.MonkeyPatch, tolerance_ms: float, edges: tuple[int, int]
) -> None:
    from podcast_mcp.edits import join_continuity as jc
    from podcast_mcp.edits import join_cost_spectral as spectral

    rate = 16_000
    cfg = _cfg(side_sec=0.012, edge_tolerance_ms=tolerance_ms)
    samples = np.random.default_rng(14).standard_normal(1_600).astype(np.float32) / 16
    shifts = jc._edge_shifts(cfg, rate)
    side = max(8, int(cfg.side_sec * rate))
    base_l, base_r = jc._sides(samples, edges[0], edges[1], side)
    valid_base = base_l.size >= 8 and base_r.size >= 8
    expected = []
    valid_sides = [set(), set()]
    for dl in shifts:
        for dr in shifts:
            left, right = jc._sides(samples, edges[0] + dl, edges[1] + dr, side)
            if valid_base and (dl or dr) and (left.size < 8 or right.size < 8):
                continue
            if left.size >= 8 and right.size >= 8:
                valid_sides[0].add(dl)
                valid_sides[1].add(dr)
            risk, hits = score_splice_samples(left, right, sample_rate=rate, config=cfg)
            expected.append(jc._Placement(risk, hits, False, dl, dr))

    real_lpc = spectral.lpc_burg
    lpc_calls = 0

    def count_lpc(samples: np.ndarray, order: int) -> np.ndarray:
        nonlocal lpc_calls
        lpc_calls += 1
        return real_lpc(samples, order)

    measured_pairs = []
    real_score = jc.score_splice_samples

    def record_pair(*args, **kwargs):
        result = real_score(*args, **kwargs)
        measured_pairs.append(result)
        return result

    monkeypatch.setattr(spectral, "lpc_burg", count_lpc)
    monkeypatch.setattr(jc, "score_splice_samples", record_pair)
    observed = jc._worst_placement(samples, rate, *edges, cfg, inaudible=False)
    assert observed == max(expected, key=lambda placement: placement.risk)
    assert measured_pairs == [(placement.risk, placement.hits) for placement in expected]
    assert lpc_calls == sum(map(len, valid_sides))


def test_join_verdicts_and_risks_are_the_same_on_every_run(
    minimal_project: Path, sample_wav: Path
) -> None:
    from podcast_mcp.edits.join_continuity import assess_existing_join

    project = _tiny_project(minimal_project, sample_wav)
    cfg = _cfg(calibrate=True)
    first = assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())
    second = assess_project_joins(project, track_id="host", config=cfg, defaults=load_defaults())
    assert first == second
    (row,) = first["joins"]
    assert row["calibrated"] is True
    assert row["natural_p95"] is not None
    single = assess_existing_join(project, "host", 0.5, config=cfg, defaults=load_defaults())
    assert row["natural_p95"] == round(single.natural_p95, 4)
    assert row["risk"] == round(single.risk, 4)


def test_inaudible_splice_is_decided_at_the_proposed_edges(minimal_project: Path) -> None:
    project = load_project(minimal_project)
    sr = 16000
    side = int(0.045 * sr)
    i0 = int(1.0 * sr)
    rng = np.random.default_rng(7)
    samples = np.zeros(2 * sr, dtype=np.float32)
    # The track speaks at -15 dBFS early on, so its voice floor is -42 dBFS and 18 dB under
    # that is the -60 dBFS an edge must stay under.
    t = np.arange(sr // 2) / sr
    samples[: sr // 2] = 10 ** (-15 / 20) * np.sqrt(2) * np.sin(2 * np.pi * 220 * t)
    # Room tone at -62 dBFS before the cut, with 3 ms of -50 dBFS air just outside the
    # 45 ms left window, so the window at L-3 ms reads about -59 dBFS.
    samples[i0 - side : i0] = rng.normal(0, 10 ** (-62 / 20), side)
    samples[i0 - side - 48 : i0 - side] = rng.normal(0, 10 ** (-50 / 20), 48)
    with wave.open(str(project.workspace_path() / "raw" / "host.wav"), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes((samples * 32767).astype("<i2").tobytes())
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    project = load_project(save_project(project, minimal_project))
    cfg = _cfg(edge_tolerance_ms=3.0)

    rep = assess_proposed_cut(
        project, "host", 1.0, 1.5, timebase="source", config=cfg, defaults=load_defaults()
    )
    assert rep.verdict == "pass"
    assert rep.risk == 0.0
    assert [h.name for h in rep.detectors] == ["inaudible_splice"]
    assert -63.0 < rep.detectors[0].detail["left_db"] < -60.0
    assert rep.reasons == [
        "cut 1.000->1.500 (source)",
        "inaudible splice: both sides below -60 dBFS",
    ]

    moved = assess_proposed_cut(
        project, "host", 0.997, 1.5, timebase="source", config=cfg, defaults=load_defaults()
    )
    assert moved.verdict == "fail"
    level = next(h for h in moved.detectors if h.name == "level_jump")
    assert -60.0 < level.detail["pre_db"] < -58.0
    assert level.detail["post_db"] < -100.0


@pytest.mark.parametrize("gain_db", [-24.0, -12.0, 0.0, 6.0])
def test_a_proposed_cuts_verdict_is_the_same_at_every_recording_level(
    minimal_project: Path, gain_db: float
) -> None:
    project = load_project(minimal_project)
    sr = 16000
    side = int(0.045 * sr)
    i0 = int(1.0 * sr)
    rng = np.random.default_rng(7)
    samples = np.zeros(2 * sr, dtype=np.float64)
    t = np.arange(sr // 2) / sr
    samples[: sr // 2] = 10 ** (-15 / 20) * np.sqrt(2) * np.sin(2 * np.pi * 220 * t)
    samples[i0 - side : i0] = rng.normal(0, 10 ** (-62 / 20), side)
    samples[i0 - side - 48 : i0 - side] = rng.normal(0, 10 ** (-50 / 20), 48)
    ints = np.rint(samples * 10 ** (gain_db / 20) * 8388607).astype("<i4")
    with wave.open(str(project.workspace_path() / "raw" / "host.wav"), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(3)
        handle.setframerate(sr)
        handle.writeframes(ints.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    project = load_project(save_project(project, minimal_project))
    cfg = _cfg(edge_tolerance_ms=3.0)

    at_edges = assess_proposed_cut(
        project, "host", 1.0, 1.5, timebase="source", config=cfg, defaults=load_defaults()
    )
    moved = assess_proposed_cut(
        project, "host", 0.997, 1.5, timebase="source", config=cfg, defaults=load_defaults()
    )

    assert (at_edges.verdict, [h.name for h in at_edges.detectors]) == (
        "pass",
        ["inaudible_splice"],
    )
    assert moved.verdict == "fail"


def by_name(hits: list, name: str):
    return next(h for h in hits if h.name == name)


def test_spectral_shape_detectors_lose_weight_on_quiet_air() -> None:
    sr = 16000
    n = int(0.045 * sr)
    rng = np.random.default_rng(11)
    white = rng.normal(0, 1.0, n)
    dark = np.convolve(rng.normal(0, 1.0, n + 8), np.ones(9) / 9.0, mode="valid")

    def sides(level_db: float) -> tuple[np.ndarray, np.ndarray]:
        gain = 10 ** (level_db / 20)
        return dark / linear_rms(dark) * gain, white / linear_rms(white) * gain

    full = _cfg(spectral_audibility_db=0.0).at_levels(LAB_LEVELS)
    ramped = _cfg(spectral_audibility_db=30.0).at_levels(LAB_LEVELS)

    quiet_full, hits_full = score_splice_samples(*sides(-50.0), sample_rate=sr, config=full)
    quiet_ramped, hits_ramped = score_splice_samples(*sides(-50.0), sample_rate=sr, config=ramped)
    assert by_name(hits_full, "spectral_flux").score > 0.9
    assert by_name(hits_full, "spectral_flux").weight == 1.1
    assert by_name(hits_full, "mfcc_join_cost").weight == 1.25
    # -50 dBFS is a third of the way up the 30 dB ramp above the -60 dBFS floor.
    assert by_name(hits_ramped, "spectral_flux").weight == pytest.approx(1.1 / 3, abs=0.01)
    assert by_name(hits_ramped, "mfcc_join_cost").weight == pytest.approx(1.25 / 3, abs=0.01)
    assert by_name(hits_ramped, "level_jump").weight == 0.85
    assert by_name(hits_full, "level_jump").weight == 0.85
    assert 0.28 <= quiet_full < 0.48
    assert quiet_ramped < 0.28

    loud_full, _ = score_splice_samples(*sides(-25.0), sample_rate=sr, config=full)
    loud_ramped, hits_loud = score_splice_samples(*sides(-25.0), sample_rate=sr, config=ramped)
    assert loud_ramped == loud_full
    assert by_name(hits_loud, "mfcc_join_cost").weight == 1.25


def test_dialogue_segment_lane_joins_and_profile_work_without_track_media(
    minimal_project: Path,
) -> None:
    sr = 16000
    t = np.arange(sr, dtype=np.float64) / sr
    first_half = 0.02 * np.sin(2.0 * np.pi * 220.0 * t)
    second_half = 0.5 * np.sin(2.0 * np.pi * 440.0 * t)
    audio = np.concatenate([first_half, second_half])
    project = load_project(minimal_project)
    seg_wav = project.workspace_path() / "raw" / "segments" / "sponsor.wav"
    seg_wav2 = project.workspace_path() / "raw" / "segments" / "sponsor2.wav"
    seg_wav.parent.mkdir(parents=True, exist_ok=True)
    quiet_tail = 0.01 * np.sin(2.0 * np.pi * 220.0 * t)
    for path, samples in ((seg_wav, audio), (seg_wav2, quiet_tail)):
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sr)
            wav.writeframes((samples * 32767.0).astype("<i2").tobytes())

    project.timeline.tracks = [
        Track(id="sponsor", label="Sponsor", role=TrackRole.DIALOGUE, speaker="Sponsor"),
        Track(id="empty", label="Empty", role=TrackRole.DIALOGUE, speaker="Empty"),
    ]
    project.sources = [
        SourceRecording(id="seg_s1", path="raw/segments/sponsor.wav"),
        SourceRecording(id="seg_s2", path="raw/segments/sponsor2.wav"),
    ]
    ref = SegmentRef(segment_id="sponsor", version=1, content_sha256="b" * 64)
    project.timeline.clips = [
        Clip(
            id="s1",
            track_id="sponsor",
            source_id="seg_s1",
            source_start=0.0,
            source_end=0.8,
            timeline_start=0.0,
            segment_ref=ref,
        ),
        Clip(
            id="s2",
            track_id="sponsor",
            source_id="seg_s1",
            source_start=1.2,
            source_end=2.0,
            timeline_start=0.8,
            segment_ref=ref,
        ),
        Clip(
            id="s3",
            track_id="sponsor",
            source_id="seg_s2",
            source_start=0.0,
            source_end=1.0,
            timeline_start=1.6,
            segment_ref=ref,
        ),
    ]
    project = load_project(save_project(project, minimal_project))

    profile = track_level_profile(project, "sponsor")
    assert np.isfinite(profile.speech_db)

    cfg = _cfg()
    sweep = assess_project_joins(project, config=cfg, defaults=load_defaults())
    assert len(sweep["joins"]) == 2
    assert [j["track_id"] for j in sweep["joins"]] == ["sponsor", "sponsor"]
    assert sweep["joins"][0]["source_gap_sec"] == pytest.approx(0.4)
    assert sweep["joins"][1]["source_gap_sec"] is None
    assert sweep["joins"][0]["verdict"] in ("review", "fail")
    assert sweep["joins"][1]["verdict"] in ("review", "fail")

    single = assess_existing_join(
        project, "sponsor", 0.8, timebase="timeline", config=cfg, defaults=load_defaults()
    )
    assert single.verdict == sweep["joins"][0]["verdict"]
    crossings = find_speech_crossings(project, "sponsor", [(project.clips[0], project.clips[1])])
    assert len(crossings) == 1
    assert crossings[0].track_id == "sponsor"
    assert crossings[0].clip_id == "s2"
    assert crossings[0].direction == "clipped_onset"

    with pytest.raises(CodedValueError) as raised:
        track_level_profile(project, "empty")
    assert raised.value.code == "track_has_no_media"


@pytest.mark.parametrize("filled", [False, True])
def test_a_join_decodes_both_rates_only_for_a_gate_filled_recording(
    minimal_project, tmp_path, monkeypatch, filled
):
    from podcast_mcp.edits import join_continuity as jc

    recording = tmp_path / "raw.wav"
    built: list[list[str]] = []
    monkeypatch.setattr(
        jc, "primary_track_recording", lambda *_a: (recording, recording if filled else None)
    )
    monkeypatch.setattr(
        jc, "build_track_audio_caches", lambda _p, tracks: built.append(tracks) or {}
    )
    monkeypatch.setattr(
        jc, "composite_rms_cache", lambda *_a, **_k: SimpleNamespace(samples=np.ones(4))
    )
    samples = jc._resolve_source_samples(load_project(minimal_project), "host", 16_000)
    assert samples.tolist() == [1, 1, 1, 1]
    assert built == ([["host"]] if filled else [])

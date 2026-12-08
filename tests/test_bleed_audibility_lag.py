"""Stepped recorder latency and per-word copy lag (#1333)."""

from __future__ import annotations

import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import audio_audit as aa
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.audio_audit import build_track_rms_caches, compute_word_audibility_map
from podcast_mcp.engines.bleed_audibility_lag import copy_lag_at_timeline, effective_copy_lag_sec
from podcast_mcp.engines.bleed_lag_segments import LagSegment, LagSteps
from podcast_mcp.engines.pcm_cache import CopyPath
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

_RATE = 48_000
_DURATION = 4.0
_FOREIGN = (1.0, 3.0)


def _write_pcm(path: Path, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
        output.writeframes(np.round(samples * 32767).astype("<i2").tobytes())


def _speech(start: float, end: float, seed: int) -> np.ndarray:
    clock = np.arange(int(_DURATION * _RATE)) / _RATE
    inside = (clock >= start) & (clock < end)
    envelope = 0.5 * (1 - np.cos(2 * np.pi * 4 * (clock - start)))
    noise = np.random.default_rng(seed).normal(0, 0.25, clock.size)
    return np.where(inside, noise * envelope, 0.0)


def _episode(tmp_path: Path, *, direct_lag_sec: float = 0.0) -> EpisodeProject:
    project = EpisodeProject.create("bleed audibility lag", str(tmp_path))
    project.ensure_dirs()
    clock = np.arange(int(_DURATION * _RATE)) / _RATE
    voice = _speech(*_FOREIGN, seed=7)
    direct = np.roll(voice, round(direct_lag_sec * _RATE))
    host = 0.12 * voice
    owner = (clock >= 0.2) & (clock < 0.7)
    host[owner] += 0.2 * np.sin(2 * np.pi * 173 * clock[owner])
    for track_id, samples in (("host", host), ("guest", direct)):
        _write_pcm(tmp_path / "raw" / f"{track_id}.wav", samples)
        project.timeline.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=_DURATION),
                role=TrackRole.DIALOGUE,
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"clip-{track_id}",
                track_id=track_id,
                source_start=0.0,
                source_end=_DURATION,
                timeline_start=0.0,
            )
        )
    bleed = {
        "suppressed": True,
        "audibility_status": "bleed",
        "dominant_track": "guest",
    }
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="mine", start=0.25, end=0.65),
                TranscriptWord(text="and", start=1.0, end=2.0, **bleed),
                TranscriptWord(text="then", start=2.0, end=3.0, **bleed),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="and", start=1.0 + direct_lag_sec, end=2.0 + direct_lag_sec),
                TranscriptWord(text="then", start=2.0 + direct_lag_sec, end=3.0 + direct_lag_sec),
            ],
        ),
    ]
    return project


@pytest.mark.usefixtures("one_phrase_copy_evidence")
def test_segment_lag_flips_bleed_verdict_when_peer_track_opens_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Per-word copy lag drives dominance: a longer segment lag marks bleed, steady lag does not."""
    project = _episode(tmp_path, direct_lag_sec=0.14)
    caches = build_track_rms_caches(project, defaults=load_defaults())
    steady_lag = caches.copy_path("guest", "host").lag_sec
    assert steady_lag > 0.05

    steps = LagSteps(
        (
            LagSegment(start_sec=0.0, shift_sec=-0.12, frames=100, correlation=0.9),
            LagSegment(
                start_sec=0.85,
                shift_sec=-0.28,
                frames=100,
                correlation=0.9,
                gap_sec=(0.8, 0.9),
            ),
        ),
        step_cost=1.0,
    )
    segment_lag = effective_copy_lag_sec(steady_lag, steps, 1.2)
    assert segment_lag > steady_lag + 0.1

    def _levels(project, track_ids, t_start, t_end, lags, caches, offsets, *, word_dur=None, **_kw):
        guest_lag = lags.get("guest", 0.0)
        if guest_lag >= segment_lag - 0.01:
            return {"host": -30.0, "guest": 0.0}
        return {"host": -30.0, "guest": -30.0}

    monkeypatch.setattr(aa, "_track_levels", _levels)
    guest_path = CopyPath(lag_sec=steady_lag, likeness=0.4)
    caches.leak_paths = lambda track_id: {"guest": guest_path} if track_id == "host" else {}
    caches.copy_match = lambda *args, **kwargs: 1.0

    with patch.object(
        caches, "lane_lag_steps", lambda _project, lane_id: steps if lane_id == "guest" else None
    ):
        stepped = compute_word_audibility_map(
            project,
            track_id="host",
            policy=AnalysisPolicy(),
            caches=caches,
            defaults=load_defaults(),
        )
    assert next(r for r in stepped if r["text"] == "and")["audibility_status"] == "bleed"

    caches.leak_paths = lambda track_id: {"guest": guest_path} if track_id == "host" else {}
    with patch(
        "podcast_mcp.engines.bleed_audibility_lag.lag_steps_for_lane",
        return_value=None,
    ):
        steady = compute_word_audibility_map(
            project,
            track_id="host",
            policy=AnalysisPolicy(),
            caches=caches,
            defaults=load_defaults(),
        )
    assert next(r for r in steady if r["text"] == "and")["audibility_status"] != "bleed"


@pytest.mark.usefixtures("one_phrase_copy_evidence")
def test_copy_lag_at_timeline_uses_lane_lag_steps(tmp_path: Path) -> None:
    """``copy_lag_at_timeline`` reads segment shifts from cached lane steps."""
    project = _episode(tmp_path, direct_lag_sec=0.14)
    caches = build_track_rms_caches(project, defaults=load_defaults())
    steady = caches.copy_path("guest", "host").lag_sec
    steps = LagSteps(
        (
            LagSegment(start_sec=0.0, shift_sec=-0.12, frames=1, correlation=0.9),
            LagSegment(start_sec=1.0, shift_sec=-0.24, frames=1, correlation=0.9),
        ),
        step_cost=1.0,
    )
    with patch.object(caches, "lane_lag_steps", lambda _p, _lid: steps):
        adjusted = copy_lag_at_timeline(
            project, caches, "guest", "host", 1.5, lag_steps={"guest": steps}
        )
    assert adjusted == pytest.approx(steady + 0.12)


@pytest.mark.usefixtures("one_phrase_copy_evidence")
@pytest.mark.parametrize("timeline_sec", [10_000.0, -50.0])
def test_copy_lag_outside_the_source_lane_keeps_the_steady_lag(
    tmp_path: Path, timeline_sec: float
) -> None:
    """A word judged past the source lane's end has no step to read: steady lag, no raise."""
    project = _episode(tmp_path, direct_lag_sec=0.14)
    caches = build_track_rms_caches(project, defaults=load_defaults())
    steady = caches.copy_path("guest", "host").lag_sec
    steps = LagSteps(
        (
            LagSegment(start_sec=0.0, shift_sec=-0.12, frames=1, correlation=0.9),
            LagSegment(start_sec=1.0, shift_sec=-0.24, frames=1, correlation=0.9),
        ),
        step_cost=1.0,
    )
    adjusted = copy_lag_at_timeline(
        project, caches, "guest", "host", timeline_sec, lag_steps={"guest": steps}
    )
    assert adjusted == pytest.approx(steady)


@pytest.mark.usefixtures("one_phrase_copy_evidence")
def test_a_lane_with_no_lag_steps_is_measured_once_per_reconcile(tmp_path: Path) -> None:
    """Steady copy lag, no steps: ``None`` means measured, so no word re-measures the lane (#1685)."""
    project = _episode(tmp_path, direct_lag_sec=0.14)
    caches = build_track_rms_caches(project, defaults=load_defaults())
    guest_path = CopyPath(lag_sec=caches.copy_path("guest", "host").lag_sec, likeness=0.4)
    caches.leak_paths = lambda track_id: {"guest": guest_path} if track_id == "host" else {}
    caches.copy_match = lambda *args, **kwargs: 1.0

    with patch(
        "podcast_mcp.engines.bleed_audibility_lag.measure_lane_lag_steps", return_value=None
    ) as measure:
        rows = compute_word_audibility_map(
            project,
            track_id="host",
            policy=AnalysisPolicy(),
            caches=caches,
            defaults=load_defaults(),
        )
        copy_lag_at_timeline(project, caches, "guest", "host", 1.0)
    assert len(rows) > 1
    assert measure.call_count == 1


@pytest.mark.usefixtures("one_phrase_copy_evidence")
def test_copy_lag_at_timeline_trimmed_head_uses_timeline_clock(tmp_path: Path) -> None:
    """(a) Trimmed head (source_start > 0, timeline_start == 0) bisects in timeline time."""
    project = _episode(tmp_path, direct_lag_sec=0.14)
    caches = build_track_rms_caches(project, defaults=load_defaults())
    steady = caches.copy_path("guest", "host").lag_sec
    project.timeline.clips = [c for c in project.timeline.clips if c.track_id != "guest"] + [
        Clip(
            id="clip-guest-trimmed",
            track_id="guest",
            source_start=10.0,
            source_end=15.0,
            timeline_start=0.0,
        )
    ]
    steps = LagSteps(
        (
            LagSegment(start_sec=0.0, shift_sec=-0.12, frames=1, correlation=0.9),
            LagSegment(start_sec=2.0, shift_sec=-0.24, frames=1, correlation=0.9),
        ),
        step_cost=1.0,
    )
    # At timeline_sec=0.5, read_tl = 0.5 + steady < 2.0 (segment 0), even though source_sec > 10.5.
    lag_early = copy_lag_at_timeline(
        project, caches, "guest", "host", 0.5, lag_steps={"guest": steps}
    )
    assert lag_early == pytest.approx(steady)
    # At timeline_sec=2.5, read_tl = 2.5 + steady >= 2.0 (segment 1).
    lag_late = copy_lag_at_timeline(
        project, caches, "guest", "host", 2.5, lag_steps={"guest": steps}
    )
    assert lag_late == pytest.approx(steady + 0.12)


@pytest.mark.usefixtures("one_phrase_copy_evidence")
def test_copy_lag_at_timeline_late_join_offset_uses_timeline_clock(tmp_path: Path) -> None:
    """(b) Late-join offset (timeline_start > 0, source_start == 0) bisects in timeline time."""
    project = _episode(tmp_path, direct_lag_sec=0.14)
    caches = build_track_rms_caches(project, defaults=load_defaults())
    steady = caches.copy_path("guest", "host").lag_sec
    project.timeline.clips = [c for c in project.timeline.clips if c.track_id != "guest"] + [
        Clip(
            id="clip-guest-late",
            track_id="guest",
            source_start=0.0,
            source_end=10.0,
            timeline_start=10.0,
        )
    ]
    steps = LagSteps(
        (
            LagSegment(start_sec=0.0, shift_sec=-0.12, frames=1, correlation=0.9),
            LagSegment(start_sec=12.0, shift_sec=-0.24, frames=1, correlation=0.9),
        ),
        step_cost=1.0,
    )
    # At timeline_sec=10.5, read_tl = 10.5 + steady < 12.0 -> segment 0.
    lag_before_step = copy_lag_at_timeline(
        project, caches, "guest", "host", 10.5, lag_steps={"guest": steps}
    )
    assert lag_before_step == pytest.approx(steady)
    # At timeline_sec=12.5, read_tl = 12.5 + steady >= 12.0 -> segment 1 (source_sec=2.5 < 12.0!).
    lag_after_step = copy_lag_at_timeline(
        project, caches, "guest", "host", 12.5, lag_steps={"guest": steps}
    )
    assert lag_after_step == pytest.approx(steady + 0.12)


@pytest.mark.usefixtures("one_phrase_copy_evidence")
def test_copy_lag_at_timeline_post_cut_clips_uses_timeline_clock(tmp_path: Path) -> None:
    """(c) Ripple cut removing middle source audio still bisects LagSegments in timeline time."""
    project = _episode(tmp_path, direct_lag_sec=0.14)
    caches = build_track_rms_caches(project, defaults=load_defaults())
    steady = caches.copy_path("guest", "host").lag_sec
    project.timeline.clips = [c for c in project.timeline.clips if c.track_id != "guest"] + [
        Clip(
            id="clip-guest-1",
            track_id="guest",
            source_start=0.0,
            source_end=3.0,
            timeline_start=0.0,
        ),
        Clip(
            id="clip-guest-2",
            track_id="guest",
            source_start=20.0,
            source_end=30.0,
            timeline_start=3.0,
        ),
    ]
    steps = LagSteps(
        (
            LagSegment(start_sec=0.0, shift_sec=-0.12, frames=1, correlation=0.9),
            LagSegment(start_sec=8.0, shift_sec=-0.24, frames=1, correlation=0.9),
        ),
        step_cost=1.0,
    )
    # At timeline_sec=4.0 (inside clip 2), read_tl = 4.0 + steady < 8.0 -> segment 0,
    # even though source_sec = 21.0 + steady > 8.0!
    lag_clip2_early = copy_lag_at_timeline(
        project, caches, "guest", "host", 4.0, lag_steps={"guest": steps}
    )
    assert lag_clip2_early == pytest.approx(steady)
    # At timeline_sec=9.0 (inside clip 2), read_tl = 9.0 + steady >= 8.0 -> segment 1.
    lag_clip2_late = copy_lag_at_timeline(
        project, caches, "guest", "host", 9.0, lag_steps={"guest": steps}
    )
    assert lag_clip2_late == pytest.approx(steady + 0.12)


def test_measure_lane_lag_steps_uses_5ms_hop_grid_without_halving(tmp_path: Path) -> None:
    """``measure_lane_lag_steps`` must feed 5 ms HOP_SEC envelopes into ``lag_segments`` so
    ``start_sec`` and ``shift_sec`` reflect real timeline seconds instead of half values (#5629)."""
    import bleed_helpers as bh
    from podcast_mcp.engines.bleed_audibility_lag import measure_lane_lag_steps
    from podcast_mcp.engines.pcm_cache import TrackRmsCache, TrackRmsCacheSet
    from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole

    resumes_sec = 212.9
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    audio["audra"] = bh.relatency(audio["audra"], lambda t: 0.12 if t < resumes_sec else 0.20)
    project = EpisodeProject.create("steps", str(tmp_path))
    for name in bh.SPEAKERS:
        project.timeline.tracks.append(
            Track(
                id=name,
                label=name.title(),
                role=TrackRole.DIALOGUE,
                speaker=name.title(),
                media=MediaAsset(path=f"raw/{name}.wav", duration_sec=bh.DURATION_SEC),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"clip_{name}",
                track_id=name,
                source_start=0.0,
                source_end=bh.DURATION_SEC,
                timeline_start=0.0,
            )
        )
    caches = TrackRmsCacheSet(
        caches={
            tid: TrackRmsCache(samples=samples.astype("float32"), sample_rate=bh.RATE)
            for tid, samples in audio.items()
        }
    )
    steps = measure_lane_lag_steps(project, caches, "audra")
    assert steps is not None
    assert len(steps.segments) == 2
    first, second = steps.segments
    assert first.start_sec == 0.0
    assert first.shift_sec == pytest.approx(-0.12, abs=0.015)
    # Silence between 152.5 s and 212.9 s -> step lands near ~182.8 s (NOT halved to ~91 s!).
    assert 150.0 <= second.start_sec <= 215.0
    assert second.shift_sec == pytest.approx(-0.20, abs=0.015)


def test_pure_bleed_step_lagged_copy_path_and_steps_are_gain_invariant(tmp_path: Path) -> None:
    """Pure-bleed / sparse-owner 30 s track stepping +0.14 -> +0.22 s at 9.45 s must confirm
    ``CopyPath`` via gain-invariant ``open_pair`` fallback and recover the exact un-halved step
    across 0 dB, -12 dB, and -24 dB (#5629)."""
    import numpy as np

    import bleed_helpers as bh
    from podcast_mcp.engines.bleed_audibility_lag import measure_lane_lag_steps
    from podcast_mcp.engines.pcm_cache import TrackRmsCache, TrackRmsCacheSet
    from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole

    dur = 30.0
    n = round(dur * bh.RATE)
    rng = np.random.default_rng(19)
    audra_dry = np.zeros(n, dtype=np.float64)
    t = 0.4
    while t < 29.0:
        if 9.0 <= t <= 9.9:
            t = 10.0
            continue
        size = round(rng.uniform(0.10, 0.25) * bh.RATE)
        first = round(t * bh.RATE)
        if first + size < n - round(0.3 * bh.RATE):
            audra_dry[first : first + size] += (
                rng.standard_normal(size) * np.hanning(size) * rng.uniform(0.12, 0.28)
            )
        t += size / bh.RATE + rng.uniform(0.03, 0.12)

    audra_stepped = bh.relatency(audra_dry, lambda ts: 0.14 if ts < 9.45 else 0.22)
    caleb_pure = (10 ** (-14.9 / 20.0)) * audra_dry + 1e-4 * rng.standard_normal(n)

    project = EpisodeProject.create("pure-bleed-step", str(tmp_path))
    for name in ("audra", "caleb"):
        project.timeline.tracks.append(
            Track(
                id=name,
                label=name.title(),
                role=TrackRole.DIALOGUE,
                speaker=name.title(),
                media=MediaAsset(path=f"raw/{name}.wav", duration_sec=dur),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"clip_{name}",
                track_id=name,
                source_start=0.0,
                source_end=dur,
                timeline_start=0.0,
            )
        )

    baseline_path = None
    baseline_steps = None
    for audra_db, caleb_db in ((0.0, 0.0), (-12.0, 0.0), (-24.0, 0.0), (0.0, -12.0), (0.0, -24.0)):
        ga = np.float32(10 ** (audra_db / 20.0))
        gc = np.float32(10 ** (caleb_db / 20.0))
        caches = TrackRmsCacheSet(
            caches={
                "audra": TrackRmsCache(
                    samples=audra_stepped.astype(np.float32) * ga, sample_rate=bh.RATE
                ),
                "caleb": TrackRmsCache(
                    samples=caleb_pure.astype(np.float32) * gc, sample_rate=bh.RATE
                ),
            }
        )
        path = caches.copy_path("audra", "caleb")
        assert path.lag_sec > 0.0
        assert path.likeness is not None
        steps = measure_lane_lag_steps(project, caches, "audra")
        assert steps is not None
        assert len(steps.segments) == 2
        first_seg, second_seg = steps.segments
        assert first_seg.start_sec == 0.0
        assert first_seg.shift_sec == pytest.approx(-0.14, abs=0.015)
        assert 8.8 <= second_seg.start_sec <= 10.2
        assert second_seg.shift_sec == pytest.approx(-0.22, abs=0.015)

        if baseline_path is None:
            baseline_path = path
            baseline_steps = steps
        else:
            assert baseline_steps is not None
            assert path.lag_sec == pytest.approx(baseline_path.lag_sec, abs=1e-9)
            assert path.likeness == pytest.approx(baseline_path.likeness, abs=1e-6)
            assert [s.start_sec for s in steps.segments] == [
                s.start_sec for s in baseline_steps.segments
            ]
            assert [s.shift_sec for s in steps.segments] == [
                s.shift_sec for s in baseline_steps.segments
            ]

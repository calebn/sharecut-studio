"""Parity and performance regression tests for #7487 (cut_effects, placement, intervals)."""

from __future__ import annotations

import random
import wave
from pathlib import Path
from unittest.mock import patch

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_effects
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_policy import CutJoin
from podcast_mcp.edits.project_copy import cut_copy
from podcast_mcp.edits.ripple import ripple_remove_clips
from podcast_mcp.edits.transcript_cuts import AppendDecisionOptions, append_remove_decision
from podcast_mcp.engines import track_placement
from podcast_mcp.engines.track_grid import track_grid
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.intervals import HalfOpenIntervalIndex


def _reference_interval_index(spans: list[tuple[float, float]]) -> HalfOpenIntervalIndex:
    ordered = sorted(
        (float(start), ordinal, float(end))
        for ordinal, (start, end) in enumerate(spans)
        if end > start
    )
    if not ordered:
        return HalfOpenIntervalIndex((), (), (), (), True)
    maximum = float("-inf")
    ends_nondecreasing = True
    prev_end = float("-inf")
    starts: list[float] = []
    ends: list[float] = []
    max_ends: list[float] = []
    ordinals: list[int] = []
    for start, ordinal, end in ordered:
        starts.append(start)
        ends.append(end)
        if end < prev_end:
            ends_nondecreasing = False
        prev_end = end
        if end > maximum:
            maximum = end
        max_ends.append(maximum)
        ordinals.append(ordinal)
    return HalfOpenIntervalIndex(
        tuple(starts), tuple(ends), tuple(max_ends), tuple(ordinals), ends_nondecreasing
    )


def test_half_open_interval_index_build_fast_path_parity() -> None:
    cases: list[list[tuple[float, float]]] = [
        [],
        [(1.0, 1.0), (3.0, 2.0), (0.0, -1.0)],
        [(0.0, 1.0), (1.0, 1.0), (2.0, 3.5), (3.5, 2.0), (4.0, 5.0)],
        [(10.0, 12.0), (8.0, 9.0), (5.0, 6.0), (1.0, 2.0)],
        [(1.0, 3.0), (1.0, 2.0), (1.0, 4.0), (2.0, 2.0), (2.0, 5.0)],
        [(1.0, 2.0), (2.0, 3.0), (5.0, 6.0), (3.0, 4.0)],
        [(5.0, 6.0), (2.0, 2.0), (2.0, 4.0), (2.0, 3.0), (0.5, 1.5)],
    ]
    rng = random.Random(7487)
    for _ in range(500):
        n = rng.randint(0, 40)
        spans: list[tuple[float, float]] = []
        cursor = 0.0
        sorted_case = rng.random() < 0.5
        for _ in range(n):
            if sorted_case:
                cursor += rng.choice([0.0, 0.0, 0.5, 1.25])
                start = cursor
            else:
                start = rng.choice([0.0, 1.0, 2.0, round(rng.uniform(-5.0, 20.0), 2)])
            length = rng.choice([-1.0, 0.0, 0.25, 1.5, 4.0])
            spans.append((start, start + length))
        cases.append(spans)

    for spans in cases:
        # Test both sequence and single-pass generator inputs.
        for candidate in (
            HalfOpenIntervalIndex.build(spans),
            HalfOpenIntervalIndex.build(item for item in spans),
        ):
            expected = _reference_interval_index(spans)
            assert candidate == expected
            for lo, hi in ((0.0, 1.5), (1.0, 3.0), (-2.0, 25.0), (2.0, 2.0)):
                assert candidate.overlapping_ordinals(lo, hi) == expected.overlapping_ordinals(
                    lo, hi
                )
                assert candidate.overlaps(lo, hi) is expected.overlaps(lo, hi)


def _write_silence_wav(path: Path, seconds: float = 30.0, rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * round(seconds * rate))


def _make_effects_parity_project(tmp_path: Path) -> EpisodeProject:
    project = EpisodeProject.create("effects-parity", str(tmp_path))
    for tid in ("host", "guest", "peer"):
        _write_silence_wav(tmp_path / "raw" / f"{tid}.wav", 30.0, rate=16_000)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=30.0, sample_rate=16_000),
            )
        )
        project.sources.append(SourceRecording(id=tid, path=f"raw/{tid}.wav", duration_sec=30.0))
    project.timeline.clips = [
        Clip(
            id="h0",
            track_id="host",
            source_id="host",
            source_start=0.0,
            source_end=8.0,
            timeline_start=0.0,
            fade_out_ms=100,
        ),
        Clip(
            id="h1",
            track_id="host",
            source_id="host",
            source_start=8.0,
            source_end=16.0,
            timeline_start=8.0,
            fade_in_ms=150,
            fade_out_ms=150,
            join_in_mode=ClipJoinMode.CROSSFADE,
            mute_regions=[ClipMuteRegion(start_s=10.0, end_s=10.5)],
        ),
        Clip(
            id="h2",
            track_id="host",
            source_id="host",
            source_start=16.0,
            source_end=24.0,
            timeline_start=16.0,
            fade_in_ms=200,
            fade_out_ms=200,
        ),
        Clip(
            id="g0",
            track_id="guest",
            source_id="guest",
            source_start=0.0,
            source_end=24.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=5.0, end_s=5.4)],
        ),
    ]
    # Note: "peer" has zero clips so full_span_clip applies if peer changes, or skips if unchanged.
    project.timeline.duration_sec = 24.0
    return project


def test_completed_audio_effects_parity_mutes_ramps_bounds_and_unedited_peers(
    tmp_path: Path,
) -> None:
    defaults = load_defaults()
    before = _make_effects_parity_project(tmp_path)

    # 1. Ripple cut on host only: shifts h1 (with mute + crossfade) and h2 (with ramps);
    #    guest and unclipped peer are untouched and emit no effects.
    cand_ripple = cut_copy(before)
    ripple_remove_clips(cand_ripple, [(2.0, 3.0)], ["host"], defaults=defaults)
    eff_ripple = cut_effects.completed_audio_effects(
        before, cand_ripple, frozenset({"r1"}), defaults=defaults
    )
    assert all(e.track_id == "host" for e in eff_ripple)
    assert [(e.start, e.end) for e in eff_ripple if not e.retained and e.join == CutJoin.SPLICE]
    # Downstream shifted ramps on h1/h2 are recognized as unchanged.
    assert [e for e in eff_ripple if e.retained and e.start >= 8.0] == []

    # 2. Add mute span on h2 and modify source bounds on first host clip: both must be reported.
    cand_mute_bounds = cut_copy(cand_ripple)
    host_first = next(c for c in cand_mute_bounds.clips if c.track_id == "host")
    h2 = next(c for c in cand_mute_bounds.clips if c.id == "h2")
    host_first.source_start = 0.25
    h2.mute_regions.append(ClipMuteRegion(start_s=18.0, end_s=18.6))
    eff_mb = cut_effects.completed_audio_effects(
        cand_ripple, cand_mute_bounds, frozenset({"mb1"}), defaults=defaults
    )
    assert any(e.join == CutJoin.MUTE and abs(e.start - 18.0) < 0.02 for e in eff_mb)
    assert any(e.join == CutJoin.SPLICE and abs(e.start - 0.0) < 0.02 for e in eff_mb)

    # 3. Unedited peer with no clips vs edited peer where full_span_clip applies.
    cand_peer = cut_copy(before)
    cand_peer.timeline.clips.append(
        Clip(
            id="p_cut",
            track_id="peer",
            source_id=None,
            source_start=2.0,
            source_end=28.0,
            timeline_start=0.0,
        )
    )
    eff_peer = cut_effects.completed_audio_effects(
        before, cand_peer, frozenset({"p1"}), defaults=defaults
    )
    assert all(e.track_id == "peer" for e in eff_peer)
    assert any(e.join == CutJoin.SPLICE and e.start == 0.0 and e.end == 2.0 for e in eff_peer)


def test_placed_track_audio_gate_fill_called_once_per_source_and_ignored_skipped(
    tmp_path: Path,
) -> None:
    project = EpisodeProject.create("gf-guard", str(tmp_path))
    _write_silence_wav(tmp_path / "raw" / "host.wav", 30.0, rate=16_000)
    _write_silence_wav(tmp_path / "raw" / "alt.wav", 30.0, rate=16_000)
    track = Track(
        id="host",
        label="Host",
        role=TrackRole.DIALOGUE,
        speaker="Host",
        media=MediaAsset(path="raw/host.wav", duration_sec=30.0, sample_rate=16_000),
    )
    project.timeline.tracks.append(track)
    project.sources.append(SourceRecording(id="alt", path="raw/alt.wav", duration_sec=30.0))
    clips: list[Clip] = []
    for idx in range(50):
        sid = None if idx < 30 else "alt"
        clips.append(
            Clip(
                id=f"c{idx}",
                track_id="host",
                source_id=sid,
                source_start=idx * 0.5,
                source_end=idx * 0.5 + 0.4,
                timeline_start=idx * 0.4,
            )
        )
    project.timeline.clips = clips
    grid = track_grid(project, track, clips)

    gf_calls = 0
    real_gf = track_placement._cached_gate_fill

    def spy_gf(*args, **kwargs):
        nonlocal gf_calls
        gf_calls += 1
        return real_gf(*args, **kwargs)

    with patch.object(track_placement, "_cached_gate_fill", spy_gf):
        placed = track_placement.placed_track_audio(
            project, track, clips, grid=grid, include_bodies=False
        )

    assert gf_calls == 2  # once for (None, host.wav) and once for ("alt", alt.wav)
    assert placed.audio is not None


def _build_3h_4track_valid_audio(root: Path) -> EpisodeProject:
    project = EpisodeProject.create("approve15-7487", str(root))
    dur = 10_800.0
    for t_idx in range(4):
        tid = f"t{t_idx}"
        _write_silence_wav(root / "raw" / f"{tid}.wav", 30.0, rate=16_000)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=16_000),
            )
        )
        project.sources.append(SourceRecording(id=tid, path=f"raw/{tid}.wav", duration_sec=dur))
        for j in range(900):
            s = j * 12.0
            project.timeline.clips.append(
                Clip(
                    id=f"{tid}_c{j}",
                    track_id=tid,
                    source_id=tid,
                    source_start=s,
                    source_end=s + 11.5,
                    timeline_start=j * 11.5,
                )
            )
        project.transcript_data.per_track.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"w{k}", start=k * 1.5 + 0.1, end=k * 1.5 + 0.5)
                    for k in range(7000)
                ],
            )
        )
    project.timeline.duration_sec = 900 * 11.5
    return project


def test_approve_edits_15_cuts_3h_4track_speed_and_call_count(tmp_path: Path) -> None:
    defaults = load_defaults()
    project = _build_3h_4track_valid_audio(tmp_path)
    ids: list[str] = []
    for k in range(15):
        did = f"d{k}"
        ids.append(did)
        s = k * 1.5 + 0.5
        append_remove_decision(
            project,
            "t0",
            s,
            s + 0.3,
            review_required=False,
            defaults=defaults,
            options=AppendDecisionOptions(decision_id=did),
        )

    calls = 0
    leaf_env_calls = 0
    subtract_calls = 0
    real = cut_effects.placed_track_audio
    real_leaf_env = cut_effects._leaf_effect_envelopes
    real_subtract = cut_effects.subtract_intervals

    def spy(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real(*args, **kwargs)

    def spy_leaf_env(*args, **kwargs):
        nonlocal leaf_env_calls
        leaf_env_calls += 1
        return real_leaf_env(*args, **kwargs)

    def spy_subtract(*args, **kwargs):
        nonlocal subtract_calls
        subtract_calls += 1
        return real_subtract(*args, **kwargs)

    with (
        patch.object(cut_effects, "placed_track_audio", spy),
        patch.object(cut_effects, "_leaf_effect_envelopes", spy_leaf_env),
        patch.object(cut_effects, "subtract_intervals", spy_subtract),
    ):
        applied = approve_edits(project, ids, defaults=defaults)

    assert applied == 15
    assert calls == 64
    # Without the unchanged-leaf & full-span fast-paths, 15 cumulative cuts across 4 tracks x 900 clips
    # trigger ~108k _leaf_effect_envelopes calls and ~54k subtract_intervals calls; only ramped/trimmed
    # cut leaves (~1.1k envelope checks, 60 subtracts) take the slow path.
    assert leaf_env_calls <= 2_500, f"unexpected _leaf_effect_envelopes calls: {leaf_env_calls}"
    assert subtract_calls <= 120, f"unexpected subtract_intervals calls: {subtract_calls}"

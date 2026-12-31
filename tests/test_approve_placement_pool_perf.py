"""Parity, isolation, and performance regression tests for #7467."""

from __future__ import annotations

import time
import wave
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_effects
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.inaudible_cut_words import CutWordIndex
from podcast_mcp.edits.project_copy import cut_copy
from podcast_mcp.edits.ripple import ripple_remove_clips
from podcast_mcp.edits.transcript_cuts import AppendDecisionOptions, append_remove_decision
from podcast_mcp.engines import clip_sources, room_tone_pool, track_placement
from podcast_mcp.engines.audio import (
    AFADE_CURVE_NAMES,
    At,
    Audio,
    BoundaryClock,
    CrossfadeAudio,
    FrameTransform,
    GainRamp,
    MaskAudio,
    MixAudio,
    MuteEnvelope,
    ObservedAudio,
    OffSpeakerAudio,
    PlacedSource,
    SequenceAudio,
    SilenceAudio,
    SourceAudio,
    SourceMuteEnvelope,
    VarispeedAudio,
    duration,
    edge_fades,
    placed_sources,
    tree_nodes,
)
from podcast_mcp.engines.sample_grid import Piece, PieceCells, lay_out
from podcast_mcp.engines.track_grid import track_grid
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    ClipJoinMode,
    ClipMuteRegion,
    EpisodeProject,
    FadeCurve,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.episode import SpeakerIngestAlignment
from podcast_mcp.models.timeline import SourceSpan
from podcast_mcp.util.batch_scope import batch_scope, unscoped


def _write_silence_wav(path: Path, seconds: float = 2.0, rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * round(seconds * rate))


def _build_3h_4track_project(root: Path) -> EpisodeProject:
    project = EpisodeProject.create("perf3h", str(root))
    dur = 10_800.0
    for t_idx in range(4):
        tid = f"t{t_idx}"
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=f"Track {t_idx}",
                role=TrackRole.DIALOGUE,
                speaker=f"Speaker {t_idx}",
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=48_000),
            )
        )
        project.sources.append(SourceRecording(id=tid, path=f"raw/{tid}.wav", duration_sec=dur))
        for c_idx in range(900):
            s = c_idx * 12.0
            project.timeline.clips.append(
                Clip(
                    id=f"{tid}_c{c_idx}",
                    track_id=tid,
                    source_id=tid,
                    source_start=s,
                    source_end=s + 11.5,
                    timeline_start=c_idx * 11.5,
                )
            )
        project.transcript_data.per_track.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"w{w_idx}", start=w_idx * 1.5, end=w_idx * 1.5 + 0.4)
                    for w_idx in range(7000)
                ],
            )
        )
    project.timeline.duration_sec = 900 * 11.5
    project.meta.ingest_alignment = {
        "t0": SpeakerIngestAlignment(content_align_sec=0.25, align_method="manual")
    }
    return project


def test_pool_project_copy_isolation_dump_parity_and_speed(tmp_path: Path) -> None:
    minimal = EpisodeProject.create("min", str(tmp_path / "min"))
    min_deep = minimal.model_copy(deep=True)
    min_pool = room_tone_pool._pool_project_copy(minimal)
    assert min_pool.model_dump(exclude_unset=True) == min_deep.model_dump(exclude_unset=True)

    project = _build_3h_4track_project(tmp_path)
    deep = project.model_copy(deep=True)
    copied = room_tone_pool._pool_project_copy(project)

    assert copied.model_dump(exclude_unset=True) == deep.model_dump(exclude_unset=True)
    assert copied == deep

    # Mutate original in place and verify snapshot isolation.
    project.tracks[0].label = "Mutated Track"
    project.tracks.append(Track(id="extra", label="Extra"))
    project.clips[0].timeline_start = 999.0
    project.clips[0].mute_regions.append(ClipMuteRegion(start_s=0.1, end_s=0.2))
    project.clips.append(
        Clip(id="extra_c", track_id="t0", source_start=0.0, source_end=1.0, timeline_start=0.0)
    )
    project.sources.append(SourceRecording(id="extra_s", path="raw/extra.wav", duration_sec=1.0))
    assert project.meta.ingest_alignment is not None
    project.meta.ingest_alignment["extra"] = SpeakerIngestAlignment(align_method="test")

    assert copied.tracks[0].label == "Track 0"
    assert len(copied.tracks) == 4
    assert copied.clips[0].timeline_start == 0.0
    assert copied.clips[0].mute_regions == []
    assert len(copied.clips) == 3600
    assert len(copied.sources) == 4
    assert copied.meta.ingest_alignment is not None
    assert "extra" not in copied.meta.ingest_alignment

    # A bound in milliseconds fails under CI's coverage tracer, so compare with the deep copy.
    bench_proj = _build_3h_4track_project(tmp_path / "bench")
    _ = room_tone_pool._pool_project_copy(bench_proj)
    pool_ms: list[float] = []
    deep_ms: list[float] = []
    for _ in range(5):
        start = time.perf_counter()
        room_tone_pool._pool_project_copy(bench_proj)
        middle = time.perf_counter()
        bench_proj.model_copy(deep=True)
        deep_ms.append((time.perf_counter() - middle) * 1000)
        pool_ms.append((middle - start) * 1000)
    assert min(pool_ms) < min(deep_ms) / 4, (
        f"_pool_project_copy took {min(pool_ms):.2f} ms, deep copy {min(deep_ms):.2f} ms"
    )


def _reference_placed_sources(audio: Audio, *, crossfade_curve: str) -> list[PlacedSource]:
    """Recursive reference walk with independent subtree duration evaluation."""

    def ref_dur(node: Audio) -> float:
        if isinstance(node, SourceAudio):
            return node.src_end - node.src_start
        if isinstance(node, SilenceAudio):
            return node.duration_sec
        if isinstance(node, SequenceAudio):
            return sum(ref_dur(c) for c in (node.head, *node.tail))
        if isinstance(node, CrossfadeAudio):
            return ref_dur(node.left) + ref_dur(node.right) - node.overlap_sec
        if isinstance(node, MixAudio):
            return max(at.start_sec + ref_dur(at.audio) for at in (node.head, *node.tail))
        if isinstance(node, VarispeedAudio):
            return node.duration_sec
        return ref_dur(node.body)

    out: list[PlacedSource] = []

    def walk(node: Audio, at: float, ramps: tuple[GainRamp, ...], rate: float) -> None:
        if isinstance(node, SourceAudio):
            body_len = ref_dur(node)
            length = body_len * rate
            fi, fo = edge_fades(body_len, node.fade_in_sec, node.fade_out_sec)
            own = []
            if node.fade_in_sec > 0:
                own.append(
                    GainRamp(
                        at,
                        at + fi * rate,
                        True,
                        AFADE_CURVE_NAMES[node.fade_in_curve],
                        clip_fade=True,
                    )
                )
            if node.fade_out_sec > 0:
                own.append(
                    GainRamp(
                        at + length - fo * rate,
                        at + length,
                        False,
                        AFADE_CURVE_NAMES[node.fade_out_curve],
                        clip_fade=True,
                    )
                )
            out.append(
                PlacedSource(
                    node,
                    at,
                    tuple(r for r in (*ramps, *own) if r.start < at + length and r.end > at),
                    rate,
                )
            )
        elif isinstance(node, SequenceAudio):
            cur = at
            for child in (node.head, *node.tail):
                walk(child, cur, ramps, rate)
                cur += ref_dur(child) * rate
        elif isinstance(node, CrossfadeAudio):
            seam = at + ref_dur(node.left) * rate
            overlap = node.overlap_sec * rate
            walk(
                node.left,
                at,
                (*ramps, GainRamp(seam - overlap, seam, False, crossfade_curve)),
                rate,
            )
            walk(
                node.right,
                seam - overlap,
                (*ramps, GainRamp(seam - overlap, seam, True, crossfade_curve)),
                rate,
            )
        elif isinstance(node, MixAudio):
            for placed in (node.head, *node.tail):
                walk(placed.audio, at + placed.start_sec * rate, ramps, rate)
        elif isinstance(node, SilenceAudio):
            return
        elif isinstance(node, VarispeedAudio):
            base, target = node.rates()
            walk(node.body, at, ramps, rate * target / base)
        else:
            walk(node.body, at, ramps, rate)

    walk(audio, 0.0, (), 1.0)
    return out


def test_audio_duration_and_placed_sources_complex_tree_parity() -> None:
    shared = SourceAudio(
        Path("shared.wav"),
        1.0,
        2.5,
        fade_in_sec=0.05,
        fade_out_sec=0.04,
        fade_in_curve=FadeCurve.EQUAL_POWER,
        fade_out_curve=FadeCurve.S,
        mute_spans=(MuteEnvelope(0.2, 0.4, 0.01, 0.01),),
        clip_id="shared",
    )
    leaf_a = SourceAudio(Path("a.wav"), 0.0, 1.8, fade_out_sec=0.03, clip_id="a")
    leaf_b = SourceAudio(Path("b.wav"), 2.0, 4.2, fade_in_sec=0.02, clip_id="b")
    masked = MaskAudio(
        SequenceAudio(leaf_a, (shared,)),
        0.0,
        ((0.3, 0.5),),
    )
    off = OffSpeakerAudio(
        SilenceAudio(0.4),
        leaf_a,
        (SourceMuteEnvelope(0.1, 0.2, 0.01, 0.01),),
    )
    vari = VarispeedAudio(
        CrossfadeAudio(shared, leaf_b, 0.15),
        rate=1.0005,
        duration_sec=3.55,
    )
    root = MixAudio(
        At(0.0, masked),
        (
            At(1.2, vari),
            At(4.0, off),
            At(4.5, shared),
        ),
    )
    assert duration(shared) == pytest.approx(1.5)
    assert duration(SilenceAudio(0.75)) == pytest.approx(0.75)
    assert duration(root) == pytest.approx(6.0)
    assert placed_sources(root, crossfade_curve="qsin") == _reference_placed_sources(
        root, crossfade_curve="qsin"
    )


def test_placed_track_audio_include_bodies_and_features_parity(tmp_path: Path) -> None:
    _write_silence_wav(tmp_path / "raw" / "host.wav", 20.0, rate=16_000)
    _write_silence_wav(tmp_path / "raw" / "bed.wav", 4.0, rate=16_000)
    project = EpisodeProject.create("place", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0, sample_rate=16_000),
        )
    ]
    project.sources = [
        SourceRecording(id="bed", path="raw/bed.wav", duration_sec=4.0),
    ]
    clips = [
        Clip(
            id="c0",
            track_id="host",
            source_start=0.0,
            source_end=4.0,
            timeline_start=0.0,
            fade_in_ms=20,
            fade_out_ms=15,
            mute_regions=[ClipMuteRegion(start_s=1.0, end_s=1.5)],
        ),
        Clip(
            id="c1",
            track_id="host",
            source_start=5.0,
            source_end=9.0,
            timeline_start=4.0,
            join_in_mode=ClipJoinMode.CROSSFADE,
            timing=ClipTiming(steps=[TimingStep(at=6.5, delta_sec=0.25)], drift_ppm=40.0),
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=10.0,
            source_end=13.0,
            timeline_start=8.25,
            join_in_mode=ClipJoinMode.FADE,
        ),
    ]
    project.clips = clips
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="um", start=10.5, end=10.9, ignored=True)],
        )
    ]
    grid = track_grid(project, project.tracks[0], clips)
    assert grid is not None

    obs = ObservedAudio(16_000, 1000, "flt", "mono")
    mask_clocks = {
        ("c0", 0): (BoundaryClock(obs, obs), 0, 16_000, (FrameTransform(16_000, 16_000, 0),))
    }
    with_bodies = track_placement.placed_track_audio(
        project,
        project.tracks[0],
        clips,
        grid=grid,
        removed_regions={"c0": ((0.2, 0.4),)},
        mask_clocks=mask_clocks,
        micro_fade_ms=12,
        include_bodies=True,
    )
    without_bodies = track_placement.placed_track_audio(
        project,
        project.tracks[0],
        clips,
        grid=grid,
        removed_regions={"c0": ((0.2, 0.4),)},
        mask_clocks=mask_clocks,
        micro_fade_ms=12,
        include_bodies=False,
    )
    assert with_bodies.bodies
    assert without_bodies.bodies == ()
    assert tree_nodes(with_bodies.audio) == tree_nodes(without_bodies.audio)
    assert with_bodies.extent == without_bodies.extent
    assert placed_sources(with_bodies.audio, crossfade_curve="tri") == placed_sources(
        without_bodies.audio, crossfade_curve="tri"
    )


def test_track_grid_fast_skip_parity_and_missing_source_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_silence_wav(tmp_path / "raw" / "host.wav", 12.0, rate=16_000)
    _write_silence_wav(tmp_path / "raw" / "alt.wav", 12.0, rate=16_000)
    project = EpisodeProject.create("grid_skip", str(tmp_path))
    track = Track(
        id="host",
        label="Host",
        role=TrackRole.DIALOGUE,
        media=MediaAsset(path="raw/host.wav", duration_sec=12.0, sample_rate=16_000),
    )
    project.tracks = [track]
    project.sources = [
        SourceRecording(id="alt", path="raw/alt.wav", duration_sec=12.0),
        SourceRecording(id="missing", path="raw/missing.wav", duration_sec=12.0),
    ]

    # Outside clean alt -> inside clean alt -> repeated inside clean host/alt -> non-clean clips.
    clips = [
        Clip(
            id="c0",
            track_id="host",
            source_id="alt",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c1",
            track_id="host",
            source_id="alt",
            source_start=1.0,
            source_end=2.0,
            timeline_start=1.0,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_id="host",
            source_start=2.0,
            source_end=3.0,
            timeline_start=2.0,
        ),
        Clip(
            id="c3",
            track_id="host",
            source_id=None,
            source_start=3.0,
            source_end=4.0,
            timeline_start=3.0,
        ),
        Clip(
            id="c4",
            track_id="host",
            source_id=None,
            source_start=4.0,
            source_end=5.0,
            timeline_start=4.0,
            mute_regions=[ClipMuteRegion(start_s=4.2, end_s=4.4)],
        ),
        Clip(
            id="c5",
            track_id="host",
            source_id="alt",
            source_start=5.0,
            source_end=6.0,
            timeline_start=5.0,
            timing=ClipTiming(steps=[TimingStep(at=5.5, delta_sec=0.1)]),
        ),
        Clip(
            id="c6",
            track_id="host",
            source_id="alt",
            source_start=6.0,
            source_end=7.0,
            timeline_start=6.1,
            bleed_restore=ClipBleedRestore(
                source_sha256="0" * 64, regions=[SourceSpan(start_s=6.2, end_s=6.4)]
            ),
        ),
    ]
    calls = 0
    real_place = clip_sources._placement_source_path

    def spy_place(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_place(*args, **kwargs)

    # First add an extra clean clip inside window with same source_id="alt" to verify fast skip.
    clips.insert(
        2,
        Clip(
            id="c1b",
            track_id="host",
            source_id="alt",
            source_start=1.5,
            source_end=2.0,
            timeline_start=1.5,
        ),
    )
    monkeypatch.setattr("podcast_mcp.engines.track_grid._placement_source_path", spy_place)
    project.sources.append(SourceRecording(id="host", path="raw/host.wav", duration_sec=12.0))
    grid = track_grid(project, track, clips, window=(1.0, 7.1))
    assert grid is not None
    assert (tmp_path / "raw" / "alt.wav").resolve() in grid.seeks
    assert (tmp_path / "raw" / "host.wav").resolve() in grid.seeks
    # c1b (clean inside repeat of alt) skipped _placement_source_path.
    assert calls == 7

    # Missing source outside window is skipped; same missing source inside window must raise.
    with_missing = [
        Clip(
            id="m_out",
            track_id="host",
            source_id="missing",
            source_start=0.0,
            source_end=0.5,
            timeline_start=0.0,
        ),
        Clip(
            id="ok_in",
            track_id="host",
            source_id=None,
            source_start=1.0,
            source_end=2.0,
            timeline_start=1.0,
        ),
    ]
    assert track_grid(project, track, with_missing, window=(1.0, 2.0)) is not None

    with_missing.append(
        Clip(
            id="m_in",
            track_id="host",
            source_id="missing",
            source_start=1.2,
            source_end=1.8,
            timeline_start=1.2,
        )
    )
    with pytest.raises(FileNotFoundError):
        track_grid(project, track, with_missing, window=(1.0, 2.0))


def _make_edit_project(tmp_path: Path) -> EpisodeProject:
    project = EpisodeProject.create("effects", str(tmp_path))
    for tid in ("t0", "t1"):
        _write_silence_wav(tmp_path / "raw" / f"{tid}.wav", 40.0, rate=16_000)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=40.0, sample_rate=16_000),
            )
        )
        project.sources.append(SourceRecording(id=tid, path=f"raw/{tid}.wav", duration_sec=40.0))
        for j in range(4):
            s = j * 9.0
            project.timeline.clips.append(
                Clip(
                    id=f"{tid}_c{j}",
                    track_id=tid,
                    source_id=tid,
                    source_start=s,
                    source_end=s + 8.5,
                    timeline_start=j * 8.5,
                )
            )
        project.transcript_data.per_track.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"w{k}", start=k * 2.0 + 0.2, end=k * 2.0 + 0.6)
                    for k in range(16)
                ],
            )
        )
    project.timeline.duration_sec = 34.0
    return project


def test_completed_audio_effects_batch_cache_parity_and_invalidation(tmp_path: Path) -> None:
    defaults = load_defaults()
    base = _make_edit_project(tmp_path / "batch")

    # 1. Sequential ripple cuts inside batch_scope: call count drops 2*T*N -> T*(N+1) = 8,
    #    and CutAudioEffect tuples match uncached unscoped() runs.
    working = cut_copy(base)
    steps: list[tuple[EpisodeProject, EpisodeProject, str]] = []
    for k in range(3):
        did = f"d{k}"
        s = k * 9.0 + 1.0
        cand = cut_copy(working)
        ripple_remove_clips(cand, [(s, s + 0.5)], ["t0", "t1"], defaults=defaults)
        steps.append((working, cand, did))
        working = cand

    uncached_results = []
    with unscoped():
        for bef, cand, did in steps:
            uncached_results.append(
                cut_effects.completed_audio_effects(bef, cand, frozenset({did}), defaults=defaults)
            )

    calls = 0
    real_placed = cut_effects.placed_track_audio

    def spy(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_placed(*args, **kwargs)

    cached_results = []
    with batch_scope(), patch.object(cut_effects, "placed_track_audio", spy):
        for bef, cand, did in steps:
            cached_results.append(
                cut_effects.completed_audio_effects(bef, cand, frozenset({did}), defaults=defaults)
            )

    assert calls == 8  # 3 cuts * 2 tracks: 4 + 2 + 2 = 8 instead of 12
    assert cached_results == uncached_results

    # 2. Mute-region edit, crossfade edit, and isolated ignored_words mutation inside batch_scope.
    cand_mute = cut_copy(working)
    cand_mute.clips[0].mute_regions.append(ClipMuteRegion(start_s=0.3, end_s=0.6))

    cand_xfade = cut_copy(cand_mute)
    t0_clips = [c for c in cand_xfade.clips if c.track_id == "t0"]
    t0_clips[1].join_in_mode = ClipJoinMode.CROSSFADE

    with unscoped():
        exp_mute = cut_effects.completed_audio_effects(
            working, cand_mute, frozenset({"m1"}), defaults=defaults
        )
        exp_xfade = cut_effects.completed_audio_effects(
            cand_mute, cand_xfade, frozenset({"x1"}), defaults=defaults
        )

    with batch_scope():
        got_mute = cut_effects.completed_audio_effects(
            working, cand_mute, frozenset({"m1"}), defaults=defaults
        )
        got_xfade = cut_effects.completed_audio_effects(
            cand_mute, cand_xfade, frozenset({"x1"}), defaults=defaults
        )
        assert got_mute == exp_mute
        assert got_xfade == exp_xfade
        # before_plain_graph comes only from `before`, never leaked from cached `candidate`.
        assert all(eff.before_plain_graph is not None for eff in got_xfade)

        # Simulate a held/rejected cut whose candidate is discarded; next cut still matches uncached.
        cand_rejected = cut_copy(cand_xfade)
        cand_rejected.clips[0].fade_out_ms = 50
        _ = cut_effects.completed_audio_effects(
            cand_xfade, cand_rejected, frozenset({"held1"}), defaults=defaults
        )

        # Mutate a cached project's clip in place (like _write_join_fades does) and verify
        # the cache does not serve a stale pre-mutation graph.
        mutated_before = cut_copy(cand_xfade)
        cand_in_place = cut_copy(cand_xfade)
        cand_in_place.clips[0].fade_in_ms = 250
        _ = cut_effects.completed_audio_effects(
            mutated_before, cand_in_place, frozenset({"ip1"}), defaults=defaults
        )
        mutated_after = cut_copy(cand_in_place)
        cand_in_place.clips[0].fade_in_ms = 600
        got_in_place = cut_effects.completed_audio_effects(
            mutated_after, cand_in_place, frozenset({"ip2"}), defaults=defaults
        )

        # Mutate an ignored word in place between cuts inside the SAME batch_scope.
        working.transcript_data.per_track[0].words[1].ignored = True
        cand_after_ignore = cut_copy(cand_xfade)
        cand_after_ignore.clips[0].fade_in_ms = 35
        got_after_ignore = cut_effects.completed_audio_effects(
            cand_xfade, cand_after_ignore, frozenset({"ig1"}), defaults=defaults
        )

    with unscoped():
        exp_after_ignore = cut_effects.completed_audio_effects(
            cand_xfade, cand_after_ignore, frozenset({"ig1"}), defaults=defaults
        )
        exp_in_place = cut_effects.completed_audio_effects(
            mutated_after, cand_in_place, frozenset({"ip2"}), defaults=defaults
        )
    assert got_in_place == exp_in_place
    assert got_after_ignore == exp_after_ignore
    # Verify ignored mute span appeared on the refreshed before graph.
    assert any(
        eff.before is not None and len(eff.before.source.mute_spans) > 0 for eff in got_after_ignore
    )


def test_approve_edits_15_cuts_drop_placed_track_audio_calls(tmp_path: Path) -> None:
    defaults = load_defaults()
    project = EpisodeProject.create("approve15", str(tmp_path))
    dur = 10_800.0
    for t_idx in range(4):
        tid = f"t{t_idx}"
        _write_silence_wav(tmp_path / "raw" / f"{tid}.wav", 190.0, rate=16_000)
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
            project.timeline.clips.append(
                Clip(
                    id=f"{tid}_c{j}",
                    track_id=tid,
                    source_start=j * 12.0,
                    source_end=j * 12.0 + 11.5,
                    timeline_start=j * 11.5,
                )
            )
        project.transcript_data.per_track.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"w{k}", start=k * 1.5, end=k * 1.5 + 0.4)
                    for k in range(7000)
                ],
            )
        )
    project.timeline.duration_sec = 900 * 11.5

    ids: list[str] = []
    for k in range(15):
        did = f"d{k}"
        ids.append(did)
        s = k * 12.0 + 2.0
        append_remove_decision(
            project,
            "t0",
            s,
            s + 0.8,
            review_required=False,
            defaults=defaults,
            options=AppendDecisionOptions(decision_id=did),
        )

    calls = 0
    real = cut_effects.placed_track_audio

    def spy(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real(*args, **kwargs)

    with patch.object(cut_effects, "placed_track_audio", spy):
        applied = approve_edits(project, ids, defaults=defaults)

    assert applied == 15
    assert calls == 64  # dropped from 120 (15 * 4 * 2) to 64 (4 + 15 * 4)


def test_cut_word_index_and_sample_grid_lay_out_parity() -> None:
    words_sorted = [
        TranscriptWord(text="a", start=0.1, end=0.4),
        TranscriptWord(text="um", start=0.6, end=0.8, suppressed=True, audibility_status="bleed"),
        TranscriptWord(text="b", start=1.0, end=1.4, speaker_match_track="guest"),
        TranscriptWord(text="zero", start=2, end=2),
    ]
    idx_sorted = CutWordIndex._index_words(words_sorted, "host")
    assert idx_sorted.starts == (0.1, 0.6, 1.0, 2.0)
    assert idx_sorted.original_starts == (0.1, 0.6, 1.0, 2.0)
    assert idx_sorted.live_spans == ((0.1, 0.4), (1.0, 1.4))
    assert idx_sorted.boundaries == ((0.1, 0), (0.4, 1), (1.0, 4), (1.4, 5), (2.0, 6), (2.0, 7))
    assert idx_sorted.first_live == (0, 1, 2, 4)
    assert idx_sorted.first_audible == (0, 2, 2, 4)
    assert idx_sorted.has_bleed_overlap(0.65, 0.75)
    assert idx_sorted.has_bleed_overlap(1.1, 1.2)

    words_unsorted = [
        TranscriptWord(text="late", start=2.0, end=2.4),
        TranscriptWord(text="early", start=0.5, end=0.8, suppressed=True),
        TranscriptWord(text="mid", start=1.0, end=1.5),
    ]
    idx_unsorted = CutWordIndex._index_words(words_unsorted, "host")
    assert idx_unsorted.starts == (0.5, 1.0, 2.0)
    assert idx_unsorted.original_starts == (2.0, 0.5, 1.0)
    assert idx_unsorted.first_live == (0, 0, 0)
    assert idx_unsorted.first_audible == (0, 0, 0)

    pieces = [
        Piece(0.0, 1.00001, 0.0, 1.00001, 1.0),
        Piece(2.0, 3.0, 1.00001, 2.00001, 1.0005),
        Piece(4.0, 5.0, 3.0, float("inf"), 1.0),
    ]
    cells = lay_out(pieces, 48_000)
    assert cells[0] == PieceCells(0, 0, 48_000, 1.0)
    assert cells[1].dest == cells[0].stop
    assert cells[1].count == round(48_000 * 1.0005)
    assert cells[2] == PieceCells(144_000, 192_000, 48_000, 1.0)

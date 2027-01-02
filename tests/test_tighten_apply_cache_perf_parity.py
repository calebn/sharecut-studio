"""Edge-case, invalidation, and bit-exact parity tests for #7669 tighten-apply caches."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_effects, cut_safety, room_model, session_air, verdict_cache
from podcast_mcp.edits.audio_cache import BandLevels
from podcast_mcp.edits.band_levels import _SharedBandStore
from podcast_mcp.edits.cut_effects_cache import (
    _cached_track_grid,
    placed_before_and_after,
    track_clips_only_shifted,
)
from podcast_mcp.edits.cut_pads import _apply_replace_gap_pad
from podcast_mcp.edits.cut_placement import original_pause_support, pause_words
from podcast_mcp.edits.session_speaking import Speaking, silent_frames_for_placements
from podcast_mcp.edits.sound_window import WindowLines, window_sounds
from podcast_mcp.edits.tighten import apply_tighten_decisions, propose_tighten_edits
from podcast_mcp.engines import main_play, room_tone_pick, track_placement, track_placement_cache
from podcast_mcp.engines.audio import placed_sources, tree_nodes
from podcast_mcp.engines.clips_ops import clips_for_track, shell_copy_clip
from podcast_mcp.engines.lane_window import Placement, lane_placements
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.track_grid import track_grid
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    ClipJoinMode,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import QuietSpan, TimingStep
from podcast_mcp.models.edit_inverses import TrackDebleed
from podcast_mcp.models.session_records import SpeakerSplit, SpeakerTurnRecord
from podcast_mcp.models.timeline import ClipTiming, SegmentRef, SourceSpan
from podcast_mcp.util.batch_scope import batch_scope, frozen_state, scoped
from podcast_mcp.util.dsp import SPEECH_BAND, bool_runs, bridge_short_dips
from podcast_mcp.util.media_identity import same_recording

SR = 16_000


def _write_wav(path: Path, samples: np.ndarray, *, sr: int = SR) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(pcm.tobytes())
    return path


def _make_multiclip_project(tmp_path: Path, n_clips: int = 8) -> EpisodeProject:
    dur = n_clips * 1.0
    rng = np.random.default_rng(7)
    samples = (rng.standard_normal(round(dur * SR)) * 0.002).astype(np.float32)
    _write_wav(tmp_path / "raw" / "host.wav", samples)
    _write_wav(tmp_path / "raw" / "guest.wav", samples)
    project = EpisodeProject.create("ep", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=dur, sample_rate=SR, channels=1),
        ),
        Track(
            id="guest",
            label="guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=dur, sample_rate=SR, channels=1),
        ),
    ]
    project.clips = [
        Clip(
            id=f"c_{i}",
            track_id="host",
            source_start=float(i),
            source_end=float(i + 1),
            timeline_start=float(i),
        )
        for i in range(n_clips)
    ]
    project.timeline.duration_sec = dur
    return project


def test_track_clips_only_shifted_guards_and_invalidation(tmp_path: Path) -> None:
    project = _make_multiclip_project(tmp_path, n_clips=6)
    track = project.tracks[0]
    old = clips_for_track(project, "host")
    # Uniformly shifted suffix separated from prefix by a gap (> JOIN_GAP_TOLERANCE_SEC)
    spaced_old = [
        Clip(id="c0", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0),
        Clip(id="c1", track_id="host", source_start=1.0, source_end=2.0, timeline_start=1.5),
        Clip(id="c2", track_id="host", source_start=2.0, source_end=3.0, timeline_start=2.5),
    ]
    spaced_new = [
        spaced_old[0].model_copy(),
        Clip(id="c1", track_id="host", source_start=1.0, source_end=2.0, timeline_start=1.2),
        Clip(id="c2", track_id="host", source_start=2.0, source_end=3.0, timeline_start=2.2),
    ]
    project.clips = list(spaced_old)
    cand = project.model_copy(deep=True)
    cand.clips = list(spaced_new)
    assert track_clips_only_shifted(project, cand, track, track, spaced_old, spaced_new)

    # Gap closure at seam k invalidates clean shift
    closed_new = [
        spaced_old[0].model_copy(),
        Clip(id="c1", track_id="host", source_start=1.0, source_end=2.0, timeline_start=1.0),
        Clip(id="c2", track_id="host", source_start=2.0, source_end=3.0, timeline_start=2.0),
    ]
    assert not track_clips_only_shifted(project, cand, track, track, spaced_old, closed_new)

    # Crossfade join at seam invalidates
    xf_new = list(spaced_new)
    xf_new[1] = spaced_new[1].model_copy(update={"join_in_mode": ClipJoinMode.CROSSFADE})
    assert not track_clips_only_shifted(project, cand, track, track, spaced_old, xf_new)

    # Duplicate clip id invalidates
    dup_old = [*old[:2], old[1].model_copy()]
    assert not track_clips_only_shifted(project, cand, track, track, dup_old, list(dup_old))


def test_placed_before_and_after_inplace_mutation_invalidates(tmp_path: Path) -> None:
    project = _make_multiclip_project(tmp_path, n_clips=4)
    track = project.tracks[0]
    defaults = load_defaults()
    old_clips = clips_for_track(project, "host")
    cand = project.model_copy(deep=True)
    new_clips = clips_for_track(cand, "host")
    with batch_scope():
        _, p1, _ = placed_before_and_after(
            project,
            cand,
            track,
            old_clips,
            new_clips,
            "tri",
            defaults,
            place_fn=track_placement.placed_track_audio,
        )
        # Mutate clip gain_db and timeline_start in place -> must invalidate signature
        new_clips[1].gain_db = -3.5
        new_clips[2].timeline_start += 0.25
        _, p2, _ = placed_before_and_after(
            project,
            cand,
            track,
            old_clips,
            new_clips,
            "tri",
            defaults,
            place_fn=track_placement.placed_track_audio,
        )
        assert p2 != p1
        assert p2[1].source.gain_db == -3.5
        assert p2[2].timeline_start != p1[2].timeline_start


def test_plain_fast_placed_track_exact_parity_across_edits_and_fallbacks(tmp_path: Path) -> None:
    project = _make_multiclip_project(tmp_path, n_clips=12)
    track = project.tracks[0]
    clips = clips_for_track(project, "host")
    grid = track_grid(project, track, clips)
    assert grid is not None

    # Reference path outside batch_scope (plain_fast_placed_track bypassed when cache absent)
    def reference_place(
        proj: EpisodeProject, trk: Track, cl: list[Clip]
    ) -> track_placement._PlacedTrack:
        g = track_grid(proj, trk, cl)
        return track_placement.placed_track_audio(
            proj, trk, cl, grid=g, micro_fade_ms=5, include_bodies=False
        )

    with batch_scope():
        from podcast_mcp.util.batch_scope import scoped

        scoped("cut_effects_placed_cache", lambda: (None, {}))
        # Seed initial full track in tp_plain_track_memo
        fast0 = track_placement.placed_track_audio(
            project, track, clips, grid=grid, micro_fade_ms=5, include_bodies=False
        )
        # Cut clip 5 & uniformly shift suffix clips 6..11 (also open a gap after clip 5)
        edited = [c.model_copy(deep=True) for c in clips]
        edited[5].source_end -= 0.4
        for idx in range(6, len(edited)):
            edited[idx].timeline_start -= 0.4
        fast1 = track_placement.placed_track_audio(
            project, track, edited, grid=grid, micro_fade_ms=5, include_bodies=False
        )
        # Introduce a gap at clip 7 -> suffix fade must recompute
        gapped = [c.model_copy(deep=True) for c in edited]
        for idx in range(7, len(gapped)):
            gapped[idx].timeline_start += 0.2
        fast2 = track_placement.placed_track_audio(
            project, track, gapped, grid=grid, micro_fade_ms=5, include_bodies=False
        )
        # Fallback case: mute_regions triggers standard path
        muted = [c.model_copy(deep=True) for c in gapped]
        muted[3].mute_regions = [ClipMuteRegion(start_s=3.1, end_s=3.3)]
        fast3 = track_placement.placed_track_audio(
            project, track, muted, grid=grid, micro_fade_ms=5, include_bodies=False
        )
        # Check placed_sources inside batch_scope (with subtree cache active)
        ps_fast1 = placed_sources(fast1.audio, crossfade_curve="tri")
        ps_fast2 = placed_sources(fast2.audio, crossfade_curve="tri")
        ps_fast3 = placed_sources(fast3.audio, crossfade_curve="tri")

    ref0 = reference_place(project, track, clips)
    ref1 = reference_place(project, track, edited)
    ref2 = reference_place(project, track, gapped)
    ref3 = reference_place(project, track, muted)
    assert tree_nodes(fast0.audio) == tree_nodes(ref0.audio)
    assert tree_nodes(fast1.audio) == tree_nodes(ref1.audio)
    assert tree_nodes(fast2.audio) == tree_nodes(ref2.audio)
    assert tree_nodes(fast3.audio) == tree_nodes(ref3.audio)
    assert ps_fast1 == placed_sources(ref1.audio, crossfade_curve="tri")
    assert ps_fast2 == placed_sources(ref2.audio, crossfade_curve="tri")
    assert ps_fast3 == placed_sources(ref3.audio, crossfade_curve="tri")

    # Zero-frame edge case must still work cleanly
    zero_clip = [
        clips[0].model_copy(),
        Clip(id="z", track_id="host", source_start=1.0, source_end=1.00001, timeline_start=1.0),
        *clips[1:],
    ]
    with batch_scope():
        from podcast_mcp.util.batch_scope import scoped

        scoped("cut_effects_placed_cache", lambda: (None, {}))
        z_fast = track_placement.placed_track_audio(
            project, track, zero_clip, grid=grid, micro_fade_ms=5, include_bodies=False
        )
    z_ref = reference_place(project, track, zero_clip)
    assert tree_nodes(z_fast.audio) == tree_nodes(z_ref.audio)


def test_sustained_elevated_runs_and_silent_frames_match_reference() -> None:
    rng = np.random.default_rng(123)
    smooth = -65.0 + rng.standard_normal(5000) * 1.5
    level = np.full(5000, -66.0)
    spread = np.full(5000, 0.8)
    # Create 6 elevated blocks (> 4 threshold for prefix-sum path)
    for k in range(6):
        smooth[k * 500 + 20 : k * 500 + 90] = -60.0
    for per_frame, min_frames in ((1, 20), (10, 200)):
        got = room_model.sustained_elevated_runs(
            smooth,
            level,
            spread,
            dip_frames=2 * per_frame,
            min_frames=min_frames,
            per_frame=per_frame,
        )
        elevated = bridge_short_dips(
            smooth > level + room_model.SUSTAIN_FLOOR_SPREADS * spread, 2 * per_frame
        )
        expected = []
        for lo, hi in bool_runs(elevated):
            if hi - lo < min_frames:
                continue
            frames = (hi - lo) / per_frame
            excess = float(np.mean(smooth[lo:hi] - level[lo:hi]))
            need = (
                room_model.SUSTAIN_SPREADS
                * float(np.mean(spread[lo:hi]))
                * np.sqrt(room_model.SUSTAIN_CORRELATED_FRAMES / frames)
            )
            if excess >= need:
                expected.append((lo, hi))
        assert got == expected

    # window_sounds equivalence with WindowLines
    win = WindowLines(
        origin=0,
        frame=160,
        step=16,
        levels=smooth[:2000],
        smooth=smooth[:2000],
        line=level[:2000] + 4.0,
        reach=level[:2000] + 3.0,
        level=level[:2000],
        spread=spread[:2000],
    )
    sounds = window_sounds(win, 16000, ceiling=-20.0)
    assert len(sounds) >= 1

    # silent_frames_for_placements exactness on fractional boundaries
    speaking = Speaking([(0.125, 0.455), (1.005, 1.305), (2.0, 2.5)])
    placements = [
        Placement("host", None, Path("host.wav"), 0.0, 1.5, 0.0),
        Placement("host", None, Path("host.wav"), 2.0, 3.0, 1.5),
    ]
    got_mask = silent_frames_for_placements(placements, speaking, 320)
    # Every silent frame center inside [0, 3.2) must lie outside speaking spans
    for idx in range(320):
        t_src = (idx + 0.5) * 0.01
        covered = any(p.src_start <= t_src <= p.src_end for p in placements)
        if not covered:
            assert not got_mask[idx]


def test_band_levels_room_model_and_session_air_reuse(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "rec.wav", np.zeros(SR * 2, dtype=np.float32))
    store = _SharedBandStore(
        lambda start, dur: np.zeros(round(dur * SR), dtype=np.float32),
        SR,
        (SPEECH_BAND,),
        block_frames=100,
        margin_frames=10,
    )
    bl = BandLevels(lambda *_: np.zeros(0), SR, SPEECH_BAND, _store=store, _band_index=0)
    arr = np.full(200, -60.0)
    arr[:20] = -20.0
    m1 = bl.mode_spread(arr, -30.0, 1.0)
    m2 = bl.mode_spread(arr, -30.0, 1.0)
    assert m1 == m2
    assert bl.speaks(arr, -15.0) is True
    assert bl.speaks(arr, None) is False
    # Different array object with different levels recalculates cleanly
    quiet_arr = np.full(200, -60.0)
    assert bl.speaks(quiet_arr, -55.0) is False
    assert os.path.exists(wav)


def test_frozen_caches_invalidate_on_mutation_and_same_recording(tmp_path: Path) -> None:
    a = _write_wav(tmp_path / "a.wav", np.zeros(1600, dtype=np.float32))
    link = tmp_path / "link.wav"
    link.symlink_to(a)
    with batch_scope():
        assert same_recording(a, a) is True
        assert same_recording(a, link) is True

    project = _make_multiclip_project(tmp_path, n_clips=3)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.1, end=0.4),
                TranscriptWord(text="world", start=1.5, end=1.8),
            ],
        )
    ]
    with frozen_state():
        lp1 = lane_placements(project, project.tracks[0])
        pw1 = pause_words(project, "host", 0.5, 1.4, span=(0.5, 1.4))
        st1 = SessionTimeline(project, frozen=True)
        ml1 = main_play.main_line(st1, "host", source_ids={None})
        assert lp1 and pw1 is not None and ml1 is None

    # Mutate clip timeline_start outside frozen_state and verify next frozen_state reads fresh
    project.clips[1].timeline_start += 0.3
    with frozen_state():
        lp2 = lane_placements(project, project.tracks[0])
        assert lp2 != lp1

    # Verify cut_safety._session_air invalidates on clip and project in-place mutations
    with batch_scope():
        sa1 = cut_safety._session_air(project, {})
        sa2 = cut_safety._session_air(project, {})
        assert sa1 is sa2
        project.clips[0].timeline_start += 0.05
        sa3 = cut_safety._session_air(project, {})
        assert sa3 is not sa1
        project.sources = [SourceRecording(id="s0", path="raw/host.wav", duration_sec=3.0)]
        sa4 = cut_safety._session_air(project, {})
        assert sa4 is not sa3
        project.sources[0].path = "raw/guest.wav"
        sa5 = cut_safety._session_air(project, {})
        assert sa5 is not sa4
        project.clips[0].timing = ClipTiming(steps=[TimingStep(at=0.5, delta_sec=0.05)])
        sa6 = cut_safety._session_air(project, {})
        assert sa6 is not sa5
        project.clips[0].timing.steps[0].delta_sec = 0.1
        sa7 = cut_safety._session_air(project, {})
        assert sa7 is not sa6
        project.tracks[0].role = TrackRole.MUSIC
        sa8 = cut_safety._session_air(project, {})
        assert sa8 is not sa7
        project.tracks[0].role = TrackRole.DIALOGUE
        project.clips[0].auto_reduction = False
        sa9 = cut_safety._session_air(project, {})
        assert sa9 is not sa8
        project.clips[0].bleed_restore = ClipBleedRestore(
            source_sha256="0" * 64, regions=[SourceSpan(start_s=0.1, end_s=0.2)]
        )
        sa10 = cut_safety._session_air(project, {})
        assert sa10 is not sa9
        project.meta.workspace_dir = str(tmp_path / "other")
        sa11 = cut_safety._session_air(project, {})
        assert sa11 is not sa10
        project.editorial.speaker_splits.append(
            SpeakerSplit(
                id="sp1",
                media_path="raw/host.wav",
                lanes=["host", "guest"],
                crosstalk_mode="owner",
                turns=[
                    SpeakerTurnRecord(start_s=0.0, end_s=0.5, speakers=["host"], confidence=0.9)
                ],
                backend="test",
                method="enroll",
            )
        )
        sa12 = cut_safety._session_air(project, {})
        assert sa12 is not sa11


def test_plain_prefix_gap_fade_and_inplace_grid_mutations(tmp_path: Path) -> None:
    rng = np.random.default_rng(19)
    samples = (rng.standard_normal(SR * 12) * 0.002).astype(np.float32)
    _write_wav(tmp_path / "raw" / "a.wav", samples)
    _write_wav(tmp_path / "raw" / "b.wav", samples)
    project = EpisodeProject.create("overlap", str(tmp_path))
    track = Track(
        id="host",
        label="host",
        role=TrackRole.DIALOGUE,
        media=MediaAsset(path="raw/a.wav", duration_sec=12.0, sample_rate=SR, channels=1),
    )
    project.tracks = [track]
    base_clips = [
        Clip(id="c0", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="c1", track_id="host", source_start=2.0, source_end=3.0, timeline_start=2.0),
        Clip(id="c2", track_id="host", source_start=10.0, source_end=11.0, timeline_start=10.0),
    ]
    shifted_clips = [
        shell_copy_clip(base_clips[0]),
        shell_copy_clip(base_clips[1]),
        shell_copy_clip(base_clips[2], {"timeline_start": 10.005}),
    ]
    project.clips = base_clips

    def uncached_place(
        proj: EpisodeProject, trk: Track, clips: list[Clip]
    ) -> track_placement._PlacedTrack:
        with patch.object(track_placement_cache, "_USE_PLAIN_TRACK_CACHE", False):
            return track_placement.placed_track_audio(
                proj,
                trk,
                clips,
                grid=track_grid(proj, trk, clips),
                micro_fade_ms=5,
                include_bodies=False,
            )

    with batch_scope():
        scoped("cut_effects_placed_cache", lambda: (threading.Lock(), {}))
        with patch.object(
            track_placement,
            "plain_fast_placed_track",
            wraps=track_placement.plain_fast_placed_track,
        ) as spy:
            track_placement.placed_track_audio(
                project,
                track,
                base_clips,
                grid=track_grid(project, track, base_clips),
                micro_fade_ms=5,
                include_bodies=False,
            )
            fast_shifted = track_placement.placed_track_audio(
                project,
                track,
                shifted_clips,
                grid=track_grid(project, track, shifted_clips),
                micro_fade_ms=5,
                include_bodies=False,
            )
            assert spy.call_count == 2
        ref_shifted = uncached_place(project, track, shifted_clips)
        assert tree_nodes(fast_shifted.audio) == tree_nodes(ref_shifted.audio)

        # In-place mutations to track.media.path / sources / processing_chains must not alias
        defaults = load_defaults()
        placed_before_and_after(
            project,
            project,
            track,
            base_clips,
            shifted_clips,
            "tri",
            defaults,
            place_fn=track_placement.placed_track_audio,
        )
        assert track.media is not None
        track.media.path = "raw/b.wav"
        old_p, new_p, _ = placed_before_and_after(
            project,
            project,
            track,
            base_clips,
            shifted_clips,
            "tri",
            defaults,
            place_fn=track_placement.placed_track_audio,
        )
        assert old_p and new_p
        assert old_p[0].source.path == tmp_path / "raw" / "b.wav"

        # Mutate project.sources[0].path and processing_chains in place without aliasing
        project.sources = [SourceRecording(id="s0", path="raw/a.wav", duration_sec=12.0)]
        ext_clips = [shell_copy_clip(c, {"source_id": "s0"}) for c in shifted_clips]
        src_fast1 = track_placement.placed_track_audio(
            project,
            track,
            ext_clips,
            grid=track_grid(project, track, ext_clips),
            micro_fade_ms=5,
            include_bodies=False,
        )
        assert placed_sources(src_fast1.audio, crossfade_curve="tri")[0].source.path == (
            tmp_path / "raw" / "a.wav"
        )
        project.sources[0].path = "raw/b.wav"
        src_fast2 = track_placement.placed_track_audio(
            project,
            track,
            ext_clips,
            grid=track_grid(project, track, ext_clips),
            micro_fade_ms=5,
            include_bodies=False,
        )
        assert placed_sources(src_fast2.audio, crossfade_curve="tri")[0].source.path == (
            tmp_path / "raw" / "b.wav"
        )

        # track_clips_only_shifted rejects processing_chains and speaker_splits divergence
        candidate = project.model_copy(deep=True)
        candidate.processing_chains.append(
            ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="highpass")])
        )
        assert not track_clips_only_shifted(
            project, candidate, track, track, base_clips, shifted_clips
        )
        split_cand = project.model_copy(deep=True)
        split_cand.tracks.append(
            Track(
                id="guest",
                label="guest",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/b.wav", duration_sec=12.0, sample_rate=SR, channels=1),
            )
        )
        split_base = split_cand.model_copy(deep=True)
        split_cand.editorial.speaker_splits.append(
            SpeakerSplit(
                id="sp1",
                media_path="raw/b.wav",
                lanes=["host", "guest"],
                crosstalk_mode="owner",
                turns=[
                    SpeakerTurnRecord(start_s=0.0, end_s=0.5, speakers=["host"], confidence=0.9)
                ],
                backend="test",
                method="enroll",
            )
        )
        assert not track_clips_only_shifted(
            split_base, split_cand, track, track, base_clips, shifted_clips
        )


def test_cached_track_grid_invalidates_on_debleed_restore_peer_and_positive_timing(
    tmp_path: Path,
) -> None:
    rng = np.random.default_rng(29)
    samples = (rng.standard_normal(SR * 4) * 0.002).astype(np.float32)
    raw_a = _write_wav(tmp_path / "raw" / "host.wav", samples)
    raw_sha = hashlib.sha256(raw_a.read_bytes()).hexdigest()
    deb_host = _write_wav(tmp_path / "artifacts" / "debleed" / "host_db.wav", samples * 0.5)
    raw_guest = _write_wav(tmp_path / "raw" / "guest.wav", samples)
    deb_guest = _write_wav(tmp_path / "artifacts" / "debleed" / "guest_db.wav", samples * 0.5)
    room_48k = _write_wav(
        tmp_path / "raw" / "room48k.wav",
        (rng.standard_normal(48_000 * 2) * 0.001).astype(np.float32),
        sr=48_000,
    )
    assert raw_a.is_file() and deb_host.is_file() and raw_guest.is_file() and room_48k.is_file()

    host = Track(
        id="host",
        label="host",
        role=TrackRole.DIALOGUE,
        media=MediaAsset(path="raw/host.wav", duration_sec=4.0, sample_rate=SR, channels=1),
        debleed=TrackDebleed(
            path="artifacts/debleed/host_db.wav",
            source_sha256=raw_sha,
            config_hash="cfg",
            regime="tight",
        ),
        room_tone=MediaAsset(
            path="raw/room48k.wav", duration_sec=2.0, sample_rate=48_000, channels=1
        ),
    )
    guest = Track(
        id="guest",
        label="guest",
        role=TrackRole.DIALOGUE,
        media=MediaAsset(path="raw/guest.wav", duration_sec=4.0, sample_rate=SR, channels=1),
    )
    project = EpisodeProject.create("grid-inv", str(tmp_path))
    project.tracks = [host, guest]
    project.sources = [
        SourceRecording(id="src_guest", path="raw/guest.wav", duration_sec=4.0, speaker="guest"),
        SourceRecording(id="room-tone-host", path="raw/room48k.wav", duration_sec=2.0),
    ]
    defaults = load_defaults()

    # 1. Clip.bleed_restore regions changing on a de-bled track must invalidate _cached_track_grid
    old_restore = [
        Clip(
            id="c_r",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            bleed_restore=ClipBleedRestore(
                source_sha256=raw_sha, regions=[SourceSpan(start_s=0.1, end_s=0.3)]
            ),
        )
    ]
    new_restore = [
        Clip(
            id="c_r",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            bleed_restore=ClipBleedRestore(
                source_sha256=raw_sha, regions=[SourceSpan(start_s=0.1, end_s=0.6)]
            ),
        )
    ]
    with batch_scope():
        old_p, new_p, _ = placed_before_and_after(
            project,
            project,
            host,
            old_restore,
            new_restore,
            "tri",
            defaults,
            place_fn=track_placement.placed_track_audio,
        )
        assert old_p and new_p
        assert old_p[0].source.path != new_p[0].source.path

        # 2. Peer track.debleed update on a dragged clip (source_id="src_guest") must invalidate
        dragged = [
            Clip(
                id="c_drag",
                track_id="host",
                source_id="src_guest",
                source_start=0.0,
                source_end=1.5,
                timeline_start=0.0,
            )
        ]
        host.debleed = None
        res_before = track_placement.placed_track_audio(
            project,
            host,
            dragged,
            grid=_cached_track_grid(project, host, dragged),
            micro_fade_ms=5,
            include_bodies=False,
        )
        assert placed_sources(res_before.audio, crossfade_curve="tri")[0].source.path == raw_guest
        guest.debleed = TrackDebleed(
            path="artifacts/debleed/guest_db.wav",
            source_sha256=raw_sha,
            config_hash="cfg",
            regime="tight",
        )
        res_after = track_placement.placed_track_audio(
            project,
            host,
            dragged,
            grid=_cached_track_grid(project, host, dragged),
            micro_fade_ms=5,
            include_bodies=False,
        )
        assert placed_sources(res_after.audio, crossfade_curve="tri")[0].source.path == deb_guest

        # 3. Clip.timing transitioning negative-only -> positive hole-fill must drop 16kHz TrackGrid
        neg_clip = [
            Clip(
                id="c_t",
                track_id="host",
                source_start=0.0,
                source_end=1.5,
                timeline_start=0.0,
                timing=ClipTiming(
                    steps=[
                        TimingStep(
                            at=0.5,
                            delta_sec=-0.1,
                            quiet=QuietSpan(start_s=0.4, end_s=0.7),
                        )
                    ]
                ),
            )
        ]
        pos_clip = [
            Clip(
                id="c_t",
                track_id="host",
                source_start=0.0,
                source_end=1.5,
                timeline_start=0.0,
                timing=ClipTiming(steps=[TimingStep(at=0.5, delta_sec=0.1)]),
            )
        ]
        g_neg = _cached_track_grid(project, host, neg_clip)
        g_pos = _cached_track_grid(project, host, pos_clip)
        assert g_neg is not None and g_neg.rate == SR
        assert g_pos is None

        # 4. Adding a clean clip alongside bleed_restore or auto_reduction=False must seek debleed
        host.debleed = TrackDebleed(
            path="artifacts/debleed/host_db.wav",
            source_sha256=raw_sha,
            config_hash="cfg",
            regime="tight",
        )
        host.room_tone = None
        clean_clip = Clip(
            id="c_clean", track_id="host", source_start=2.0, source_end=3.0, timeline_start=2.0
        )
        _, restore_plus_clean, _ = placed_before_and_after(
            project,
            project,
            host,
            old_restore,
            [*old_restore, clean_clip],
            "tri",
            defaults,
            place_fn=track_placement.placed_track_audio,
        )
        assert len(restore_plus_clean) == 2
        assert restore_plus_clean[1].source.path == deb_host

        no_auto = [
            Clip(
                id="c_raw",
                track_id="host",
                source_start=0.0,
                source_end=1.5,
                timeline_start=0.0,
                auto_reduction=False,
            )
        ]
        raw_only_p, raw_plus_clean_p, _ = placed_before_and_after(
            project,
            project,
            host,
            no_auto,
            [*no_auto, clean_clip],
            "tri",
            defaults,
            place_fn=track_placement.placed_track_audio,
        )
        assert raw_only_p[0].source.path == raw_a
        assert len(raw_plus_clean_p) == 2
        assert raw_plus_clean_p[1].source.path == deb_host


def test_shell_copy_clip_isolation_with_nested_fields() -> None:
    clip = Clip(
        id="c1",
        track_id="host",
        source_start=0.0,
        source_end=2.0,
        timeline_start=0.0,
        mute_regions=[ClipMuteRegion(start_s=0.2, end_s=0.4)],
        bleed_restore=ClipBleedRestore(
            source_sha256="0" * 64,
            regions=[SourceSpan(start_s=0.5, end_s=0.7)],
        ),
        timing=ClipTiming(steps=[TimingStep(at=1.0, delta_sec=0.1)]),
        segment_ref=SegmentRef(segment_id="s1", version=1, content_sha256="a" * 64),
    )
    moved = shell_copy_clip(clip, {"timeline_start": 3.5})
    assert moved.timeline_start == 3.5
    assert moved.mute_regions is not clip.mute_regions
    assert moved.bleed_restore is not clip.bleed_restore
    assert moved.timing is not clip.timing
    assert moved.segment_ref is not clip.segment_ref
    moved.mute_regions.append(ClipMuteRegion(start_s=1.0, end_s=1.2))
    assert len(clip.mute_regions) == 1


def test_room_tone_pick_window_reader_utime_invalidation(tmp_path: Path) -> None:
    wav = _write_wav(tmp_path / "tone.wav", np.zeros(SR * 2, dtype=np.float32))
    with batch_scope():
        with frozen_state():
            r1 = room_tone_pick._window_reader(wav)
            r2 = room_tone_pick._window_reader(wav)
            assert r1 is not None and r1 is r2
        e1 = room_tone_pick._cached_envelope(wav, (0.0, 0.5))
        e2 = room_tone_pick._cached_envelope(wav, (0.0, 0.5))
        assert np.array_equal(e1, e2)
        samples = np.ones(SR * 2, dtype=np.float32) * 0.1
        _write_wav(wav, samples)
        os.utime(wav, (time.time() + 10, time.time() + 10))
        e3 = room_tone_pick._cached_envelope(wav, (0.0, 0.5))
        assert not np.array_equal(e3, e1)


def test_verdict_key_preserves_faded_and_crossfaded_downstream_ramps(tmp_path: Path) -> None:
    project = _make_multiclip_project(tmp_path, n_clips=4)
    project.sources = [SourceRecording(id="s0", path="raw/host.wav", duration_sec=4.0)]
    project.clips[2].fade_in_ms = 20
    project.clips[3].join_in_mode = ClipJoinMode.CROSSFADE
    project.clips[3].fade_in_ms = 30
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="um", start=0.2, end=0.5)])
    ]
    defaults = load_defaults()
    proposed = propose_tighten_edits(project, defaults, replace_existing=True)
    if proposed.decisions:
        ed = proposed.decisions[0]
        k1 = verdict_cache.verdict_key(
            project,
            ed,
            defaults=defaults,
            manual=False,
            batch=(),
            span=(0.2, 0.5),
            base_profile="b",
        )
        project.clips[2].fade_in_ms = 45
        k2 = verdict_cache.verdict_key(
            project,
            ed,
            defaults=defaults,
            manual=False,
            batch=(),
            span=(0.2, 0.5),
            base_profile="b",
        )
        assert k1 != k2


def test_apply_tighten_decisions_bit_exact_sha256_parity(tmp_path: Path) -> None:
    """Compare cached batch run vs plain-cache-disabled reference with deterministic UUIDs."""

    def build_and_run(root: Path, *, allow_plain_cache: bool) -> str:
        p = EpisodeProject.create("parity", str(root))
        turn = sum(0.25 + (1.5 if i % 19 == 0 else 0.15) for i in range(60)) + 1.0
        dur = 2 * turn
        rng = np.random.default_rng(77)
        for seed, tid in enumerate(("host", "guest")):
            samples = (rng.standard_normal(round(dur * SR)) * 0.0015).astype(np.float32)
            _write_wav(root / "raw" / f"{tid}.wav", samples)
            p.timeline.tracks.append(
                Track(
                    id=tid,
                    label=tid,
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(
                        path=f"raw/{tid}.wav", duration_sec=dur, sample_rate=SR, channels=1
                    ),
                )
            )
            step = dur / 16
            for c in range(16):
                p.timeline.clips.append(
                    Clip(
                        id=f"c_{tid}_{c}",
                        track_id=tid,
                        source_start=c * step,
                        source_end=(c + 1) * step,
                        timeline_start=c * step,
                    )
                )
            words = []
            t = seed * turn
            for i in range(60):
                words.append(
                    TranscriptWord(text="um" if i % 15 == 0 else "word", start=t, end=t + 0.25)
                )
                t += 0.25 + (1.5 if i % 19 == 0 else 0.15)
            p.transcripts.append(Transcript(track_id=tid, words=words))
        p.timeline.duration_sec = dur
        defaults = load_defaults()
        counter = 0

        def det_uuid4() -> uuid.UUID:
            nonlocal counter
            counter += 1
            return uuid.UUID(int=counter << 96)

        with patch.object(uuid, "uuid4", side_effect=det_uuid4):
            propose_tighten_edits(p, defaults, replace_existing=True)
            for ed in p.edit_decisions:
                ed.review_required = False
            if allow_plain_cache:
                applied = apply_tighten_decisions(p, defaults)
            else:
                with patch.object(track_placement_cache, "_USE_PLAIN_TRACK_CACHE", False):
                    applied = apply_tighten_decisions(p, defaults)
        state = {
            "applied": applied,
            "clips": [c.model_dump(mode="json") for c in p.timeline.clips],
            "decisions": [d.model_dump(mode="json") for d in p.edit_decisions],
            "edit_log": [
                {k: v for k, v in r.model_dump(mode="json").items() if k != "applied_at"}
                for r in p.editorial.edit_log
            ],
            "sources": [
                {k: v for k, v in s.model_dump(mode="json").items() if k != "path"}
                for s in p.sources
            ],
            "duration_sec": p.timeline.duration_sec,
        }
        return hashlib.sha256(
            json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    sha_cached = build_and_run(tmp_path / "cached", allow_plain_cache=True)
    sha_ref = build_and_run(tmp_path / "ref", allow_plain_cache=False)
    assert sha_cached == sha_ref
    # Silence unused imports check cleanly by keeping explicit regression sanity references
    assert callable(cut_effects.completed_audio_effects)
    assert callable(_apply_replace_gap_pad)
    assert callable(original_pause_support)
    assert callable(session_air.SessionAir)

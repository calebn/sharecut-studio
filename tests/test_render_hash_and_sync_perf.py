"""Parity, correctness, and regression tests for streaming render hash and sync (#7464)."""

from __future__ import annotations

import json
import struct
import wave
from pathlib import Path

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_safety_placement import _check_clip_invariants, _clip_bounds_valid
from podcast_mcp.engines import play_audit, transcript_sync
from podcast_mcp.engines.bleed_restore import RESTORE_RENDER_REV
from podcast_mcp.engines.play_audit_payload import (
    _fast_clip_json,
    track_render_digest,
)
from podcast_mcp.engines.timeline_render import RENDER_SEMANTICS_REV
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    ClipJoinMode,
    ClipMuteRegion,
    DebleedSpan,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    FadeCurve,
    GateFill,
    GateFillSource,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    SpeakerSplit,
    Track,
    TrackDebleed,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.timeline import SourceSpan
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.hashing import sha256_file, short_digest


def _write_silence_wav(path: Path, *, duration_sec: float = 12.0, rate: int = 8000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    nframes = int(duration_sec * rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(struct.pack("<h", 0) * nframes)


def _assert_track_digest_parity(project: EpisodeProject, track_id: str, defaults: dict) -> None:
    for stable in (False, True):
        expected_payload = play_audit.track_audio_payload(
            project, track_id, defaults=defaults, stable=stable
        )
        expected_hash = short_digest(
            json.dumps(expected_payload, sort_keys=True, separators=(",", ":"))
        )
        actual_digest = track_render_digest(
            project,
            track_id,
            defaults=defaults,
            stable=stable,
            render_rev=RENDER_SEMANTICS_REV,
            restore_rev=RESTORE_RENDER_REV,
            hole_room_tone_fn=play_audit._hole_room_tone_identity,
            media_identity_fn=play_audit._media_identity,
            media_revision_fn=play_audit._media_revision,
        )
        assert actual_digest == expected_hash
    expected_default = short_digest(
        json.dumps(
            play_audit.track_audio_payload(project, track_id, defaults=defaults),
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    assert play_audit._track_render_hash(project, track_id, defaults=defaults) == expected_default
    assert play_audit.track_render_hash(project, track_id, defaults=defaults) == expected_default


def test_fast_clip_json_distinguishes_int_float_and_negative_zero() -> None:
    media = {"path": "a.wav", "revision": None}
    media_json = json.dumps(media, sort_keys=True, separators=(",", ":"))
    sid_json = json.dumps("s0")
    join_json = json.dumps("fade")

    variants = [
        (0, 0, 0, 2, 0),
        (0.0, 0.0, 0.0, 2.0, 0.0),
        (-0.0, -0.0, -0.0, 2.0, -0.0),
        (1, 1, 1, 3, 1),
        (1.0, 1.0, 1.0, 3.0, 1.0),
    ]
    for fade_in, fade_out, src_start, src_end, tl_start in variants:
        clip = Clip.model_construct(
            id="c",
            track_id="t",
            source_id="s0",
            source_start=src_start,
            source_end=src_end,
            timeline_start=tl_start,
            fade_in_ms=fade_in,
            fade_out_ms=fade_out,
        )
        got = _fast_clip_json(clip, join_json, media_json, sid_json)
        expected = json.dumps(
            {
                "source_id": "s0",
                "media": media,
                "source_start": src_start,
                "source_end": src_end,
                "timeline_start": tl_start,
                "fade_in_ms": fade_in,
                "fade_out_ms": fade_out,
                "join_in_mode": "fade",
                "mute_regions": [],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        assert got == expected

    # Non-finite values fall back cleanly to json.dumps.
    nan_clip = Clip.model_construct(
        id="c_nan",
        track_id="t",
        source_id="s0",
        source_start=float("nan"),
        source_end=float("inf"),
        timeline_start=0.0,
        fade_in_ms=0,
        fade_out_ms=0,
    )
    nan_str = _fast_clip_json(nan_clip, join_json, media_json, sid_json)
    assert "NaN" in nan_str
    assert "Infinity" in nan_str


def test_track_render_digest_parity_across_all_variants(tmp_path: Path) -> None:
    host_wav = tmp_path / "raw" / "host.wav"
    guest_wav = tmp_path / "raw" / "guest.wav"
    alt_wav = tmp_path / "raw" / "alt.wav"
    bed_wav = tmp_path / "raw" / "room-tone" / "host_bed.wav"
    fill_wav = tmp_path / "artifacts" / "gate_fill_host.wav"
    for wav in (host_wav, guest_wav, alt_wav, bed_wav, fill_wav):
        _write_silence_wav(wav)

    host_sha = sha256_file(host_wav)
    guest_sha = sha256_file(guest_wav)
    host_stat = host_wav.stat()

    project = EpisodeProject.create("full-parity", str(tmp_path))
    project.sources = [
        SourceRecording(id="alt", path="raw/alt.wav", duration_sec=12.0),
        SourceRecording(id="room_tone_host", path="raw/room-tone/host_bed.wav", duration_sec=12.0),
        SourceRecording(id="guest_src", path="raw/guest.wav", duration_sec=12.0),
    ]
    project.tracks = [
        Track(
            id="empty",
            label="Empty",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
            timeline_empty=True,
            debleed_disabled=True,
        ),
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
            room_tone=MediaAsset(path="raw/room-tone/host_bed.wav", duration_sec=12.0),
            gain_db=-1.0,
            gate_fill=GateFill(
                source=GateFillSource.ROOM_TONE_BED,
                path="artifacts/gate_fill_host.wav",
                media_size=host_stat.st_size,
                media_mtime_ns=host_stat.st_mtime_ns,
                holes=1,
                filled_sec=0.5,
                level_db=-58.0,
                fade_ms=10.0,
            ),
            debleed=TrackDebleed(
                path="raw/host.wav",
                source_sha256=host_sha,
                config_hash="cfg",
                regime="spectral_plus_residual_expander",
                reduction_db=16.0,
                spans=[DebleedSpan(start_s=0.1, end_s=0.9, depth_db=16.0)],
            ),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=12.0),
            debleed=TrackDebleed(
                path="raw/guest.wav",
                source_sha256=guest_sha,
                config_hash="cfg",
                regime="spectral_plus_residual_expander",
                reduction_db=18.0,
                spans=[DebleedSpan(start_s=0.2, end_s=1.0, depth_db=18.0)],
            ),
        ),
        Track(
            id="carried",
            label="Carried",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/alt.wav", duration_sec=12.0),
        ),
    ]
    project.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"f": 80}, enabled=True)],
        )
    ]
    project.edit_decisions = [
        EditDecision(
            id="ed1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=1.5,
            applied=True,
        )
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="ignore", start=0.2, end=0.4, ignored=True)],
        )
    ]
    project.clips = [
        # Fast-path clip (including -0.0 edge case)
        Clip(
            id="h0",
            track_id="host",
            source_start=-0.0,
            source_end=2.0,
            timeline_start=0.0,
            fade_in_ms=0,
            fade_out_ms=5,
            join_in_mode=ClipJoinMode.CUT,
        ),
        # Crossfade + overlap borrow + non-linear curves + gain_db + auto_reduction=False + mute_regions
        Clip(
            id="h1",
            track_id="host",
            source_start=2.0,
            source_end=5.0,
            timeline_start=1.9,
            join_in_mode=ClipJoinMode.CROSSFADE,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            fade_out_curve=FadeCurve.S,
            gain_db=1.5,
            auto_reduction=False,
            mute_regions=[ClipMuteRegion(start_s=3.0, end_s=3.5)],
        ),
        # Timing step (hole_room_tone + hole_room_tone_clock) + bleed_restore
        Clip(
            id="h2",
            track_id="host",
            source_start=5.0,
            source_end=9.0,
            timeline_start=5.0,
            timing=ClipTiming(steps=[TimingStep(at=6.5, delta_sec=0.25)]),
            bleed_restore=ClipBleedRestore(
                source_sha256=host_sha,
                regions=[SourceSpan(start_s=5.5, end_s=6.0)],
            ),
        ),
        # Fast-path clip on alt source
        Clip(
            id="h3",
            track_id="host",
            source_id="alt",
            source_start=0.0,
            source_end=2.0,
            timeline_start=9.5,
        ),
        # Guest fast-path clips
        Clip(
            id="g0",
            track_id="guest",
            source_id="guest_src",
            source_start=0.0,
            source_end=4.0,
            timeline_start=0.0,
        ),
        # Carried debleed (clip from guest_src dragged onto "carried" lane)
        Clip(
            id="c0",
            track_id="carried",
            source_id="guest_src",
            source_start=4.0,
            source_end=6.0,
            timeline_start=0.0,
        ),
    ]

    defaults = load_defaults()
    defaults["render"]["crossfade_curve"] = "qsin"

    for tid in ("empty", "host", "guest", "carried"):
        _assert_track_digest_parity(project, tid, defaults)

    with frozen_state():
        for tid in ("empty", "host", "guest", "carried"):
            _assert_track_digest_parity(project, tid, defaults)


def test_transcript_sync_cross_lane_and_sequence_compat(tmp_path: Path) -> None:
    _write_silence_wav(tmp_path / "raw" / "split.wav")
    p = EpisodeProject.create("cross-lane", str(tmp_path))
    p.sources = [SourceRecording(id="split_src", path="raw/split.wav", duration_sec=12.0)]
    p.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/split.wav", duration_sec=12.0),
        ),
        Track(
            id="guest",
            label="Guest",
            speaker="Guest",
            media=MediaAsset(path="raw/split.wav", duration_sec=12.0),
        ),
        Track(
            id="both",
            label="Both",
            speaker="Crosstalk",
            media=MediaAsset(path="raw/split.wav", duration_sec=12.0),
        ),
    ]
    p.editorial.speaker_splits = [
        SpeakerSplit(
            id="split1",
            media_path="raw/split.wav",
            lanes=["host", "guest"],
            crosstalk_mode="lane",
            crosstalk_lane="both",
            backend="test",
            method="cluster",
            turns=[],
        )
    ]
    # Host plays [0, 2]; guest plays [4, 8]; dragged clip on "both" plays [2, 6].
    p.clips = [
        Clip(
            id="h0",
            track_id="host",
            source_id="split_src",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="g0",
            track_id="guest",
            source_id="split_src",
            source_start=4.0,
            source_end=8.0,
            timeline_start=4.0,
        ),
        Clip(
            id="b0",
            track_id="both",
            source_id="split_src",
            source_start=2.0,
            source_end=6.0,
            timeline_start=2.0,
            mute_regions=[ClipMuteRegion(start_s=0.0, end_s=2.0)],
        ),
    ]
    host_tr = Transcript(
        track_id="host",
        source_id="split_src",
        words=[
            TranscriptWord(text="kept_here", start=0.5, end=1.5),
            TranscriptWord(text="heard_on_both", start=2.5, end=3.5),
        ],
    )
    guest_tr = Transcript(
        track_id="guest",
        source_id="split_src",
        words=[TranscriptWord(text="guest_word", start=4.5, end=5.5)],
    )
    p.transcripts = [host_tr, guest_tr]

    by_track, by_source = transcript_sync._partition_recorded_clips(p)
    assert set(by_source) == {"split_src"}
    assert len(by_source["split_src"]) == 3

    # Sequence[Clip] compatibility matches Mapping[str, Sequence[Clip]].
    seq_away = list(transcript_sync._heard_on_other_lanes(p, host_tr, p.clips))
    map_away = list(transcript_sync._heard_on_other_lanes(p, host_tr, by_source))
    assert seq_away == map_away

    seq_spans = transcript_sync._heard_spans_for(p, host_tr, by_track["host"], p.clips)
    map_spans = transcript_sync._heard_spans_for(p, host_tr, by_track["host"], by_source)
    assert seq_spans == map_spans == [(0.0, 6.0)]

    # Removing the dragged clip on "both" archives "heard_on_both" on host via words_follow_clips.
    with transcript_sync.words_follow_clips(p, {"both"}):
        p.clips = [c for c in p.clips if c.id != "b0"]
    assert [w.text for w in host_tr.words] == ["kept_here"]
    assert [e.word.text for e in host_tr.archived_words] == ["heard_on_both"]
    assert [w.text for w in guest_tr.words] == ["guest_word"]
    # With no away clips left on split_src, both Mapping and Sequence return empty away spans.
    _, by_source_after = transcript_sync._partition_recorded_clips(p)
    assert list(transcript_sync._heard_on_other_lanes(p, host_tr, by_source_after)) == []
    assert list(transcript_sync._heard_on_other_lanes(p, host_tr, p.clips)) == []


def test_episode_lookup_frozen_and_unfrozen_mutation_visibility(tmp_path: Path) -> None:
    p = EpisodeProject.create("lookup", str(tmp_path))
    t1 = Track(id="t1", label="T1")
    s1 = SourceRecording(id="s1", path="raw/s1.wav")
    p.tracks = [t1]
    p.sources = [s1]

    # Outside frozen_state(), mutations are immediately visible.
    assert p.track_by_id("t1") is t1
    assert p.source_by_id("s1") is s1
    t2 = Track(id="t2", label="T2")
    s2 = SourceRecording(id="s2", path="raw/s2.wav")
    p.timeline.tracks.append(t2)
    p.sources.append(s2)
    assert p.track_by_id("t2") is t2
    assert p.source_by_id("s2") is s2

    # Inside frozen_state(), lookups use the frozen map and drop on exit.
    with frozen_state():
        assert p.track_by_id("t1") is t1
        assert p.track_by_id("t2") is t2
        assert p.track_by_id("missing") is None
        assert p.source_by_id("s1") is s1
        assert p.source_by_id("s2") is s2
        assert p.source_by_id("missing") is None
        p.timeline.tracks.append(Track(id="t3", label="T3"))
        assert p.track_by_id("t3") is None
    assert p.track_by_id("t3") is not None


def test_clip_bounds_valid_and_invariants(tmp_path: Path) -> None:
    p = EpisodeProject.create("bounds", str(tmp_path))
    p.tracks = [Track(id="t0", label="T0", media=MediaAsset(path="raw/t0.wav", duration_sec=20.0))]
    good = Clip(id="c0", track_id="t0", source_start=0.0, source_end=5.0, timeline_start=0.0)
    bad_nan = Clip.model_construct(
        id="c1",
        track_id="t0",
        source_start=float("nan"),
        source_end=5.0,
        timeline_start=0.0,
        fade_in_ms=0,
        fade_out_ms=0,
    )
    bad_fade = Clip.model_construct(
        id="c2",
        track_id="t0",
        source_start=0.0,
        source_end=5.0,
        timeline_start=0.0,
        fade_in_ms=-1,
        fade_out_ms=0,
    )
    p.clips = [good]
    assert _clip_bounds_valid(good)
    assert not _clip_bounds_valid(bad_nan)
    assert not _clip_bounds_valid(bad_fade)
    assert _check_clip_invariants(p, p, "e1") is None

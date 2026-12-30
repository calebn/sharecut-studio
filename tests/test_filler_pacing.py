"""Tests for filler pacing (min gap + room-tone replace)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_prefix
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_placement import CutRejected
from podcast_mcp.edits.cut_safety import ResolvedCutScope
from podcast_mcp.edits.filler_pacing import (
    FillerPacingResult,
    PacedPad,
    apply_filler_pacing,
    expand_cut_for_room_tone_replace,
    flanking_retained_words,
    shrink_cut_for_min_gap,
)
from podcast_mcp.edits.tighten import analyze_fillers_and_pauses
from podcast_mcp.edits.timeline_ops import insert_room_tone_pad
from podcast_mcp.edits.transcript_cuts import cut_time_range
from podcast_mcp.engines.room_tone_floor import Sample
from podcast_mcp.engines.room_tone_pick import OwnQuietSample
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)


def _project(
    words: list[TranscriptWord],
    *,
    duration: float = 30.0,
) -> EpisodeProject:
    project = EpisodeProject.create("pacing", "/tmp/ws")
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="/tmp/ws/raw/host.wav", duration_sec=duration),
        )
    ]
    project.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=duration,
            timeline_start=0.0,
        )
    ]
    project.transcripts = [Transcript(track_id="host", words=words)]
    return project


def test_shrink_cut_for_min_gap_shrinks_excess():
    # Gap 1.0s (0.5→1.5); cut 0.9s inside gap would leave 0.1 - shrink to leave 0.28
    out = shrink_cut_for_min_gap(0.55, 1.45, 0.5, 1.5, 0.28)
    assert out is not None
    start, end = out
    assert (1.5 - 0.5) - (end - start) == pytest.approx(0.28)
    assert end - start == pytest.approx(0.72)


def test_shrink_cut_clamp_vanishes():
    # After shrink+clamp the window collapses below min_cut_sec
    out = shrink_cut_for_min_gap(0.9, 1.6, 1.0, 1.05, 0.28, min_cut_sec=0.05)
    assert out is None


def test_apply_filler_pacing_shrink_skips_tight_gap():
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.25, end=1.4),
        TranscriptWord(text="really", start=1.45, end=1.6),
    ]
    project = _project(words)
    paced = apply_filler_pacing(
        project,
        "host",
        1.25,
        1.4,
        defaults={
            "tighten": {
                "min_gap_after_filler_sec": 0.28,
                "filler_room_tone_replace": False,
            }
        },
        cut_kind="filler",
    )
    assert paced is None


def test_insert_room_tone_pad_tiles_short_sample():
    p = _project([TranscriptWord(text="hi", start=0.0, end=0.1)], duration=10.0)
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=0.15,  # short left clip → short sample
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=1.0,
            source_end=5.0,
            timeline_start=0.15,
        ),
    ]
    with patch(
        "podcast_mcp.engines.room_tone_synth.room_tone_span",
        return_value=OwnQuietSample(Sample(3.0, 3.1, -70.0, None)),
    ) as span:
        insert_room_tone_pad(p, 0.15, 0.4, sample_duration_sec=0.1, defaults=load_defaults())
    span.assert_called_once_with(
        p,
        "host",
        near_sec=0.15,
        near_source_id=None,
        timeline_sec=0.15,
        duration_sec=0.1,
        avoid=[],
        also_taken=(),
    )
    host = sorted([c for c in p.clips if c.track_id == "host"], key=lambda c: c.timeline_start)
    # Multiple pad tiles between left and shifted right
    assert len(host) >= 4


def test_insert_room_tone_pad_skips_track_without_left_clip():
    p = _project([TranscriptWord(text="hi", start=0.0, end=0.5)], duration=5.0)
    p.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="/tmp/ws/raw/guest.wav", duration_sec=5.0),
        )
    )
    # Only host has clips; guest has none → pad still succeeds for host
    p.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=2.0, source_end=5.0, timeline_start=2.0),
    ]
    summary = insert_room_tone_pad(p, 2.0, 0.2, defaults=load_defaults())
    assert summary["operation"] == "insert_room_tone_pad"


def test_update_pending_edit_rejects_inverted_range():
    from podcast_mcp.edits.decision_updates import update_pending_edit

    project = _project([TranscriptWord(text="um", start=1.0, end=1.2)])
    project.edit_decisions = [
        EditDecision(
            id="cut_1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=1.2,
            review_required=True,
            applied=False,
        )
    ]
    with pytest.raises(ValueError):
        update_pending_edit(project, "cut_1", start=2.0, end=1.0, defaults=load_defaults())


def test_shrink_cut_invalid_inputs():
    assert shrink_cut_for_min_gap(1.5, 1.2, 0.5, 2.0, 0.28) is None
    assert shrink_cut_for_min_gap(1.0, 1.2, 2.0, 1.0, 0.28) is None
    assert shrink_cut_for_min_gap(1.0, 1.05, 1.0, 1.1, 0.28) is None


def test_expand_cut_too_tight():
    assert (
        expand_cut_for_room_tone_replace(1.0, 1.01, start_margin_sec=0.01, end_margin_sec=0.01)
        is None
    )


def test_apply_filler_pacing_pause_noop():
    project = _project([TranscriptWord(text="hi", start=0.0, end=0.5)])
    paced = apply_filler_pacing(
        project, "host", 1.0, 2.0, cut_kind="pause", defaults={"tighten": {}}
    )
    assert paced is not None
    assert paced.start == 1.0 and paced.end == 2.0


def test_apply_filler_pacing_min_gap_disabled():
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.5, end=1.7),
        TranscriptWord(text="really", start=2.5, end=2.8),
    ]
    project = _project(words)
    paced = apply_filler_pacing(
        project,
        "host",
        1.5,
        1.7,
        defaults={"tighten": {"min_gap_after_filler_sec": 0}},
        cut_kind="filler",
    )
    assert paced is not None
    assert paced.start == 1.5 and paced.end == 1.7
    assert paced.pad is None


def test_apply_filler_pacing_no_flanking_words():
    project = _project([TranscriptWord(text="um", start=1.0, end=1.2)])
    paced = apply_filler_pacing(
        project,
        "host",
        1.0,
        1.2,
        defaults={
            "tighten": {
                "min_gap_after_filler_sec": 0.28,
                "filler_room_tone_replace": True,
            }
        },
        cut_kind="filler",
    )
    assert paced is not None
    assert paced.pad is None


def test_apply_filler_pacing_invalid_range():
    project = _project(
        [
            TranscriptWord(text="a", start=0.0, end=0.2),
            TranscriptWord(text="b", start=1.0, end=1.2),
        ]
    )
    assert (
        apply_filler_pacing(project, "host", 1.0, 1.0, defaults={"tighten": {}}, cut_kind="nl")
        is None
    )


def test_flanking_includes_suppressed_as_timing_anchors():
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="noise", start=1.25, end=1.4, suppressed=True),
        TranscriptWord(text="um", start=1.5, end=1.7),
        TranscriptWord(text="really", start=2.5, end=2.8),
    ]
    project = _project(words)
    prev, nxt = flanking_retained_words(project, "host", 1.5, 1.7)
    assert prev is not None and prev.text == "noise"
    assert nxt is not None and nxt.text == "really"


def test_room_tone_expand_falls_back_when_gap_huge():
    words = [
        TranscriptWord(text="now", start=0.0, end=1.0),
        TranscriptWord(text="um", start=10.0, end=10.2),
        TranscriptWord(text="later", start=20.0, end=21.0),
    ]
    project = _project(words)
    paced = apply_filler_pacing(
        project,
        "host",
        10.0,
        10.2,
        defaults={
            "tighten": {
                "min_gap_after_filler_sec": 0.28,
                "filler_room_tone_replace": True,
                "filler_room_tone_max_expand_sec": 2.0,
            },
            "inaudible_cuts": {"min_word_margin_ms": 5},
        },
        cut_kind="filler",
    )
    assert paced is not None
    # Keep local um bounds instead of expanding across the 19s gap
    assert paced.start == pytest.approx(10.0)
    assert paced.end == pytest.approx(10.2)
    assert paced.pad is not None
    assert paced.pad.seconds(paced.start, paced.end) == pytest.approx(0.28)


@pytest.mark.parametrize("pad_mode", ["silence", "room_tone"])
def test_apply_auto_edits_preserves_native_pad_edges(tmp_path, monkeypatch, pad_mode):
    from podcast_mcp.edits import cut_effects
    from podcast_mcp.edits.cut_prefix import apply_auto_edits
    from podcast_mcp.edits.timeline_ops import RoomTonePad
    from podcast_mcp.engines.clips_ops import split_clip_at
    from podcast_mcp.util.batch_scope import batch_scope

    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.5, end=1.7),
        TranscriptWord(text="really", start=2.5, end=2.8),
    ]
    from pause_policy_public_helpers import room, voice, write_wav

    project = _project(words, duration=10.0)
    project.meta.workspace_dir = str(tmp_path)
    project.tracks[0].media.path = "raw/host.wav"
    audio = room(10)
    for start, end in ((1.02, 1.17), (1.52, 1.68), (2.65, 2.78)):
        voice(audio, start, end)
    write_wav(tmp_path / "raw" / "host.wav", audio)
    project.edit_decisions = [
        EditDecision(
            id="f1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.205,
            end=2.495,
            review_required=False,
            applied=False,
            replace_gap_sec=0.28,
            reason="filler:um",
        )
    ]
    with (
        patch("podcast_mcp.edits.cut_pads.recommend_post_pad_fade_in_ms", return_value=72),
        patch("podcast_mcp.edits.cut_mutes.recommend_post_pad_fade_in_ms", return_value=72),
        patch("podcast_mcp.edits.cut_pads.filler_pad_mode", return_value=pad_mode),
        patch("podcast_mcp.edits.cut_mutes.filler_pad_mode", return_value=pad_mode),
        patch(
            "podcast_mcp.engines.room_tone_synth.room_tone_span",
            return_value=OwnQuietSample(Sample(6.0, 6.28, -70.0, None)),
        ),
    ):
        n = apply_auto_edits(
            project,
            defaults={
                "tighten": {
                    "inaudible_opt": False,
                    "filler_pre_pad_fade_out_ms": 5,
                    "filler_post_pad_fade_in_min_ms": 15,
                    "filler_post_pad_fade_in_max_ms": 120,
                },
                "render": {"join_fade_max_ms": 40},
            },
        )
    assert n == 1
    assert project.edit_decisions == []
    host = sorted(
        (c for c in project.clips if c.track_id == "host"),
        key=lambda c: c.timeline_start,
    )
    assert len(host) >= 2
    assert host[0].fade_out_ms == 5
    if pad_mode == "silence":
        assert len(host) == 2
        assert host[1].fade_in_ms >= 72
        return

    assert len(host) >= 3
    pad_tiles = [clip for clip in host if clip.source_start >= 6.0]
    assert pad_tiles
    assert host[0].source_end == pytest.approx(1.205)
    assert host[0].fade_out_ms == 5
    assert pad_tiles[0].source_start == pytest.approx(6.0)
    assert pad_tiles[0].source_end == pytest.approx(6.28)
    assert pad_tiles[0].fade_in_ms == 10
    assert host[-1].source_start == pytest.approx(2.495)
    assert host[-1].fade_in_ms >= 72
    assert project.timeline.duration_sec == pytest.approx(8.99)

    audio_span = audio[round(6.0 * 16000) : round(6.28 * 16000)]
    assert audio_span.any()

    tile = pad_tiles[0]
    with batch_scope():
        for clip in project.clips:
            if clip.timeline_start >= tile.timeline_start:
                clip.timeline_start += 0.1
        effect = cut_effects.PadEffect(
            "f1", RoomTonePad(tile.timeline_start, 0.28, ()), frozenset({tile.id})
        )
        cut_effects.native_pad_origins()[tile.id] = effect
        first, second = split_clip_at(tile, tile.timeline_start + 0.14, defaults=load_defaults())
        project.clips.remove(tile)
        project.clips.extend((first, second))
        result = cut_prefix._write_join_fades(
            project,
            [
                EditDecision(
                    id="f1",
                    track_id="host",
                    type=EditDecisionType.REMOVE,
                    start=1.205,
                    end=2.495,
                    crossfade_ms=50,
                )
            ],
            defaults={"render": {"join_fade_max_ms": 40}},
        )
        assert result["affected_tracks"] == []
        assert host[0].fade_out_ms == 5
        assert first.fade_in_ms == 10
        assert second.fade_in_ms == 10

    with batch_scope():
        assert cut_effects.native_pad_origins() == {}
        ordinary = _project([], duration=3.0)
        ordinary.clips = [
            Clip(id="left", track_id="host", source_start=0, source_end=1, timeline_start=0),
            Clip(id="right", track_id="host", source_start=2, source_end=3, timeline_start=1),
        ]
        ordinary.edit_decisions = []
        cut_effects.native_pad_origins()["discarded-pad"] = effect
        result = cut_prefix._write_join_fades(
            ordinary,
            [
                EditDecision(
                    id="ordinary",
                    track_id="host",
                    type=EditDecisionType.REMOVE,
                    start=1,
                    end=2,
                    crossfade_ms=40,
                )
            ],
            defaults={"render": {"join_fade_max_ms": 40}},
        )
        assert result["affected_tracks"] == ["host"]
        assert (ordinary.clips[0].fade_out_ms, ordinary.clips[1].fade_in_ms) == (40, 40)


def test_insert_room_tone_pad_rejects_nonpositive():
    p = _project([TranscriptWord(text="hi", start=0.0, end=0.5)])
    with pytest.raises(ValueError):
        insert_room_tone_pad(p, 1.0, 0.0, defaults=load_defaults())


def test_cut_time_range_raises_when_gap_too_tight():
    words = [
        TranscriptWord(text="And", start=1.0, end=1.05),
        TranscriptWord(text="um", start=1.052, end=1.055),
        TranscriptWord(text="really", start=1.06, end=1.2),
    ]
    project = _project(words)

    def passthrough(project, track_id, start, end, force_enabled=None):
        from podcast_mcp.edits.inaudible_cuts import OptimizedCutRange

        return OptimizedCutRange(
            start=start,
            end=end,
            mode="vocal_transcript_guided",
            shifted_start_ms=0.0,
            shifted_end_ms=0.0,
            confidence=0.9,
            details={},
        )

    with (
        patch(
            "podcast_mcp.edits.transcript_cuts.optimize_source_cut_range",
            side_effect=passthrough,
        ),
        pytest.raises(ValueError, match="min_gap_after_filler"),
    ):
        cut_time_range(
            project,
            "host",
            1.052,
            1.055,
            defaults={
                "tighten": {
                    "min_gap_after_filler_sec": 0.28,
                    "filler_room_tone_replace": True,
                },
                "inaudible_cuts": {"min_word_margin_ms": 5},
            },
        )


def test_shrink_cut_skips_when_floor_consumes_gap():
    assert shrink_cut_for_min_gap(1.0, 1.2, 1.0, 1.25, 0.28) is None


def test_expand_cut_for_room_tone_replace():
    out = expand_cut_for_room_tone_replace(1.0, 2.0, start_margin_sec=0.01, end_margin_sec=0.01)
    assert out == pytest.approx((1.01, 1.99))


def test_apply_filler_pacing_room_tone_expand():
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.5, end=1.7),
        TranscriptWord(text="really", start=2.5, end=2.8),
    ]
    project = _project(words)
    paced = apply_filler_pacing(
        project,
        "host",
        1.5,
        1.7,
        defaults={
            "tighten": {
                "min_gap_after_filler_sec": 0.35,
                "filler_gap_retain_fraction": 0.85,
                "filler_replace_gap_max_sec": 1.0,
                "filler_next_word_lead_in_ms": 80,
                "filler_prev_word_lead_out_min_ms": 60,
                "filler_prev_word_lead_out_max_ms": 250,
                "filler_room_tone_replace": True,
            },
            "inaudible_cuts": {"min_word_margin_ms": 5},
        },
        cut_kind="filler",
    )
    assert paced is not None
    # Inter-word gap 1.3s x 0.85 retain = 1.105 → capped at 1.0.
    assert paced.pad is not None
    assert paced.pad.seconds(paced.start, paced.end) == pytest.approx(1.0)
    # 60ms lead-out after "And" (air after prev is 0.3s ≥ 40ms).
    assert paced.start == pytest.approx(1.26)
    # 80ms lead-in before "really" (air before next is 0.8s ≥ 40ms).
    assert paced.end == pytest.approx(2.42)
    assert paced.allow_trailing_past_end is False


def test_apply_filler_pacing_overlap_allows_trailing_past():
    """When next ASR token abuts the filler, keep tight end margin + trailing ok."""
    words = [
        TranscriptWord(text="funny", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.2, end=1.5),
        TranscriptWord(text="you", start=1.5, end=1.7),
        TranscriptWord(text="know", start=1.7, end=1.9),
    ]
    project = _project(words)
    paced = apply_filler_pacing(
        project,
        "host",
        1.2,
        1.5,
        defaults={
            "tighten": {
                "min_gap_after_filler_sec": 0.35,
                "filler_room_tone_replace": True,
                "filler_next_word_lead_in_ms": 80,
                "filler_prev_word_lead_out_min_ms": 40,
                "filler_prev_word_lead_out_max_ms": 250,
            },
            "inaudible_cuts": {"min_word_margin_ms": 5},
        },
        cut_kind="nl",
    )
    assert paced is not None
    assert paced.allow_trailing_past_end is True
    # Tight margin only (you starts at cut end; prev also abuts um).
    assert paced.start == pytest.approx(1.2 + 0.005)
    assert paced.end == pytest.approx(1.5 - 0.005)


def test_paced_pad_retains_fraction_of_the_hesitation():
    defaults = {
        "tighten": {
            "min_gap_after_filler_sec": 0.35,
            "filler_gap_retain_fraction": 0.85,
            "filler_replace_gap_max_sec": 1.0,
        }
    }
    # Short um gap floors at min_gap.
    assert PacedPad.from_defaults(0.40, defaults).seconds(1.0, 1.25) == pytest.approx(0.35)
    # Longer "you know" keeps most of the thought-boundary air.
    assert PacedPad.from_defaults(1.14, defaults).seconds(1.0, 1.72) == pytest.approx(0.969)
    # Cap long gaps.
    assert PacedPad.from_defaults(2.0, defaults).seconds(1.0, 1.5) == pytest.approx(1.0)
    # A span wider than the air it was paced for keeps 85% of the span (#1074).
    assert PacedPad.from_defaults(0.40, defaults).seconds(1.0, 1.78) == pytest.approx(0.663)
    # No floor means no pad; no retain fraction leaves the floor alone.
    assert PacedPad(gap_sec=1.0, min_sec=0.0, retain=0.85, max_sec=1.0).seconds(1.0, 2.0) == 0.0
    assert PacedPad(gap_sec=1.0, min_sec=0.35, retain=0.0, max_sec=1.0).seconds(1.0, 2.0) == 0.35


@pytest.mark.parametrize(
    ("words", "cut", "replace", "ripple", "mute"),
    [
        # 0.05 s of air on either side: keeping 0.28 s leaves nothing to remove.
        (
            [("And", 1.0, 1.2), ("um", 1.25, 1.4), ("really", 1.45, 1.6)],
            (1.25, 1.4),
            False,
            None,
            (1.25, 1.4),
        ),
        # Keeping 0.28 s of the 0.9 s gap shrinks the cut to 0.62 s.
        (
            [("And", 1.0, 1.2), ("um", 1.3, 2.0), ("really", 2.1, 2.4)],
            (1.3, 2.0),
            False,
            (1.34, 1.96),
            (1.3, 2.0),
        ),
        # 5 ms word margins leave 5 ms of the 15 ms gap, too little to expand into.
        (
            [("And", 1.0, 1.2), ("um", 1.2, 1.21), ("really", 1.215, 1.5)],
            (1.2, 1.21),
            True,
            None,
            (1.2, 1.21),
        ),
        # The room-tone expansion still sets the span a mute silences: 40 ms of
        # lead-out after "And" (no audio to measure), 80 ms of lead-in before "really".
        (
            [("And", 1.0, 1.2), ("um", 1.5, 1.7), ("really", 2.5, 2.8)],
            (1.5, 1.7),
            True,
            (1.24, 2.42),
            (1.24, 2.42),
        ),
    ],
)
def test_a_mute_is_never_shrunk_or_dropped_to_keep_the_gap(words, cut, replace, ripple, mute):
    project = _project([TranscriptWord(text=t, start=s, end=e) for t, s, e in words])
    defaults = {
        "tighten": {"min_gap_after_filler_sec": 0.28, "filler_room_tone_replace": replace},
        "inaudible_cuts": {"min_word_margin_ms": 5},
    }

    def span(keeps_time: bool) -> tuple[float, float] | None:
        paced = apply_filler_pacing(
            project, "host", *cut, defaults=defaults, cut_kind="filler", keeps_time=keeps_time
        )
        return None if paced is None else (round(paced.start, 3), round(paced.end, 3))

    assert (span(False), span(True)) == (ripple, mute)


def test_apply_filler_pacing_shrink_mode():
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.3, end=2.0),
        TranscriptWord(text="really", start=2.1, end=2.4),
    ]
    project = _project(words)
    paced = apply_filler_pacing(
        project,
        "host",
        1.3,
        2.0,
        defaults={
            "tighten": {
                "min_gap_after_filler_sec": 0.28,
                "filler_room_tone_replace": False,
            }
        },
        cut_kind="filler",
    )
    assert paced is not None
    assert paced.pad is None
    # original gap 0.9; max remove 0.62; cut was 0.7 → shrink
    assert paced.end - paced.start == pytest.approx(0.62)
    prev, nxt = flanking_retained_words(project, "host", paced.start, paced.end)
    assert prev is not None and nxt is not None
    remaining = (paced.start - prev.end) + (nxt.start - paced.end)
    assert remaining == pytest.approx(0.28)


def test_analyze_fillers_sets_replace_gap(monkeypatch):
    words = [
        TranscriptWord(text="hello", start=0.0, end=0.4, confidence=0.9),
        TranscriptWord(text="um", start=0.5, end=0.7, confidence=0.9),
        TranscriptWord(text="uh", start=0.75, end=0.95, confidence=0.85),
        TranscriptWord(text="world", start=2.0, end=2.4, confidence=0.95),
    ]
    project = _project(words)
    from podcast_mcp.edits.cut_quality import CutRisk
    from podcast_mcp.edits.inaudible_cuts import OptimizedCutRange

    def fake_opt(project, track_id, start, end, **kw):
        return (
            OptimizedCutRange(
                start=start,
                end=end,
                mode="vocal_transcript_guided",
                shifted_start_ms=0.0,
                shifted_end_ms=0.0,
                confidence=0.9,
                details={},
            ),
            CutRisk(score=0.1, reasons=[]),
        )

    with (
        patch("podcast_mcp.edits.tighten.prepare.optimize_and_assess", side_effect=fake_opt),
        patch("podcast_mcp.edits.tighten.prepare.detect_adjacent_breath", return_value=[]),
        patch("podcast_mcp.edits.tighten.prepare.recommend_cut_fade_ms", return_value=25),
    ):
        defaults = {
            "tighten": {
                "breath_handling": {"enabled": False},
                "filler_words": ["um", "uh"],
                "max_pause_sec": 99.0,
                "min_filler_cluster": 2,
                "min_gap_after_filler_sec": 0.28,
                "filler_room_tone_replace": True,
            },
            "inaudible_cuts": {"min_word_margin_ms": 5},
        }
        analyze_fillers_and_pauses(project, project.transcripts[0], defaults)
    assert project.edit_decisions
    assert any(
        d.replace_gap_sec is not None and d.replace_gap_sec >= 0.28 for d in project.edit_decisions
    )


def test_insert_room_tone_pad_fills_gap():
    p = _project(
        [TranscriptWord(text="hi", start=0.0, end=0.5)],
        duration=10.0,
    )
    # Split into two clips with a join at 3.0 after we insert pad there
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=3.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=3.0,
            source_end=10.0,
            timeline_start=3.0,
        ),
    ]
    with patch(
        "podcast_mcp.engines.room_tone_synth.room_tone_span",
        return_value=OwnQuietSample(Sample(5.0, 5.28, -70.0, None)),
    ):
        summary = insert_room_tone_pad(p, 3.0, 0.28, defaults=load_defaults())
    assert summary["operation"] == "insert_room_tone_pad"
    host = sorted([c for c in p.clips if c.track_id == "host"], key=lambda c: c.timeline_start)
    assert len(host) >= 3
    # Pad occupies [3.0, 3.28); following clip shifted
    assert host[-1].timeline_start == pytest.approx(3.28)


def test_filler_pad_mode_defaults_to_room_tone():
    from podcast_mcp.edits.filler_pacing import filler_pad_mode

    assert filler_pad_mode({}) == "room_tone"
    assert filler_pad_mode({"tighten": {}}) == "room_tone"
    assert filler_pad_mode({"tighten": {"filler_pad_mode": "silence"}}) == "silence"
    assert filler_pad_mode({"tighten": {"filler_pad_mode": "SILENCE"}}) == "silence"
    assert filler_pad_mode({"tighten": {"filler_pad_mode": "room_tone"}}) == "room_tone"


@pytest.mark.parametrize("bad", ["silense", "none", "", None, 0])
def test_filler_pad_mode_rejects_unknown_values(bad):
    from podcast_mcp.edits.filler_pacing import filler_pad_mode

    with pytest.raises(ValueError, match=r"valid values: silence, room_tone") as exc:
        filler_pad_mode({"tighten": {"filler_pad_mode": bad}})
    assert repr(bad) in str(exc.value)


def test_shipped_defaults_fill_pads_with_room_tone():
    from podcast_mcp.edits.filler_pacing import filler_pad_mode

    assert filler_pad_mode(defaults=load_defaults()) == "room_tone"


def test_approve_edits_applies_silence_pad_when_configured(tmp_path):
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.5, end=1.7),
        TranscriptWord(text="really", start=2.5, end=2.8),
    ]
    from pause_policy_public_helpers import room, voice, write_wav

    project = _project(words, duration=10.0)
    project.meta.workspace_dir = str(tmp_path)
    project.tracks[0].media.path = "raw/host.wav"
    audio = room(10)
    for start, end in ((1.02, 1.17), (1.52, 1.68), (2.65, 2.78)):
        voice(audio, start, end)
    write_wav(tmp_path / "raw" / "host.wav", audio)
    project.edit_decisions = [
        EditDecision(
            id="cut_1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.205,
            end=2.495,
            review_required=True,
            applied=False,
            replace_gap_sec=0.28,
            reason="nl:range",
        )
    ]
    before_dur = project.clips[0].timeline_end
    with (
        patch("podcast_mcp.edits.cut_pads.filler_pad_mode", return_value="silence"),
        patch("podcast_mcp.edits.cut_mutes.filler_pad_mode", return_value="silence"),
    ):
        removed = approve_edits(project, ["cut_1"], defaults=load_defaults())
    assert removed == 1
    assert project.edit_decisions == []
    host = sorted(
        [c for c in project.clips if c.track_id == "host"], key=lambda c: c.timeline_start
    )
    # Ripple removed ~1.29s then silence gap added 0.28s (no fill clips).
    assert abs(host[-1].timeline_end - (before_dur - (2.495 - 1.205) + 0.28)) < 0.05
    assert len(host) == 2
    assert host[1].timeline_start - host[0].timeline_end == pytest.approx(0.28)


def test_approve_edits_applies_room_tone_pad_when_configured(tmp_path):
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.5, end=1.7),
        TranscriptWord(text="really", start=2.5, end=2.8),
    ]
    from pause_policy_public_helpers import room, voice, write_wav

    project = _project(words, duration=10.0)
    project.meta.workspace_dir = str(tmp_path)
    project.tracks[0].media.path = "raw/host.wav"
    audio = room(10)
    for start, end in ((1.02, 1.17), (1.52, 1.68), (2.65, 2.78)):
        voice(audio, start, end)
    write_wav(tmp_path / "raw" / "host.wav", audio)
    project.edit_decisions = [
        EditDecision(
            id="cut_1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.205,
            end=2.495,
            review_required=True,
            applied=False,
            replace_gap_sec=0.28,
            reason="nl:range",
        )
    ]
    with (
        patch("podcast_mcp.edits.cut_pads.filler_pad_mode", return_value="room_tone"),
        patch("podcast_mcp.edits.cut_mutes.filler_pad_mode", return_value="room_tone"),
        patch(
            "podcast_mcp.engines.room_tone_synth.room_tone_span",
            return_value=OwnQuietSample(Sample(6.0, 6.28, -70.0, None)),
        ),
    ):
        removed = approve_edits(project, ["cut_1"], defaults=load_defaults())
    assert removed == 1
    host = sorted(
        [c for c in project.clips if c.track_id == "host"], key=lambda c: c.timeline_start
    )
    assert len(host) >= 3
    assert any(0.05 < (c.timeline_end - c.timeline_start) <= 0.28 + 1e-6 for c in host)


def test_cut_time_range_applies_pacing(monkeypatch):
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2),
        TranscriptWord(text="um", start=1.5, end=1.7),
        TranscriptWord(text="really", start=2.5, end=2.8),
    ]
    project = _project(words)

    def passthrough(project, track_id, start, end, force_enabled=None, **_kw):
        from podcast_mcp.edits.inaudible_cuts import OptimizedCutRange

        return OptimizedCutRange(
            start=start,
            end=end,
            mode="vocal_transcript_guided",
            shifted_start_ms=0.0,
            shifted_end_ms=0.0,
            confidence=0.9,
            details={},
        )

    with patch(
        "podcast_mcp.edits.transcript_cuts.optimize_source_cut_range",
        side_effect=passthrough,
    ):
        d = cut_time_range(
            project,
            "host",
            1.5,
            1.7,
            defaults={
                "tighten": {
                    "min_gap_after_filler_sec": 0.28,
                    "filler_room_tone_replace": True,
                },
                "inaudible_cuts": {"min_word_margin_ms": 5},
            },
        )
    assert d.replace_gap_sec == pytest.approx(1.0)
    assert d.end - d.start > 0.9  # expanded across hesitation


def test_clips_cli_approve_and_export_paths(minimal_project):
    import json
    from pathlib import Path

    from typer.testing import CliRunner

    from podcast_mcp.cli.clips import clips_app
    from podcast_mcp.models import SocialClipCandidate, load_project, save_project
    from podcast_mcp.services.document_sync import DocumentSyncService

    runner = CliRunner()
    project_path = str(minimal_project)
    project = load_project(minimal_project)
    project.social_clip_candidates = [
        SocialClipCandidate(id="a", track_id="host", start=0.1, end=0.6),
        SocialClipCandidate(id="b", track_id="host", start=0.8, end=1.4),
    ]
    save_project(project, minimal_project)
    failed = runner.invoke(clips_app, ["export", "--project", project_path, "--ids", "a"])
    assert failed.exit_code == 1
    assert "no audible track to mix" in failed.stderr
    assert DocumentSyncService.open(minimal_project).store.commands_after(0) == []

    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    project.timeline.duration_sec = 2.0
    save_project(project, minimal_project)

    result = runner.invoke(clips_app, ["approve", "--project", project_path, "--ids", "a,b"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "Approved 2 clip(s).\n"
    saved = load_project(minimal_project)
    assert all(clip.approved and not clip.review_required for clip in saved.social_clip_candidates)
    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert [row["type"] for row in rows] == ["ApproveSocialClips"]
    assert rows[0]["payload"]["ids"] == ["a", "b"]

    exported = runner.invoke(clips_app, ["export", "--project", project_path, "--ids", "a"])
    assert exported.exit_code == 0, exported.output
    outputs = json.loads(exported.stdout)
    assert [output["id"] for output in outputs] == ["a"]
    assert Path(outputs[0]["wav"]).is_file()
    assert Path(outputs[0]["json"]).is_file()
    assert json.loads(Path(outputs[0]["json"]).read_text())["id"] == "a"


def test_session_selection_tool(monkeypatch, tmp_path):
    from podcast_mcp.mcp.tools import session as sess

    class FakeCtrl:
        def __init__(self, ws):
            pass

        def set_selection(self, selection):
            return {"selection": selection}

    monkeypatch.setattr(
        sess, "ProjectWorkspace", type("W", (), {"open": staticmethod(lambda p: object())})
    )
    monkeypatch.setattr(sess, "SessionControlService", FakeCtrl)
    out = sess.set_session_selection_tool(str(tmp_path), {"kind": "region"})
    assert "region" in out


def test_audition_summary_with_comments_and_warnings():
    from podcast_mcp.edits.audition_context import _summary

    s = _summary(
        [{"track_id": "h", "text": "hi", "effects": []}],
        ["w"],
        [{"id": "c"}],
    )
    assert "1 comment" in s and "1 warning" in s
    assert "1 comments" not in s and "1 warnings" not in s


def test_play_cli_requires_project(monkeypatch):
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app

    runner = CliRunner()
    r = runner.invoke(app, ["play", "--start", "0", "--end", "1"])
    assert r.exit_code != 0


def test_play_cli_paths_cover_misses(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from podcast_mcp.cli.play import play_app
    from podcast_mcp.services.document.play import PlayResult

    project = tmp_path / "episode.sharecut"
    project.write_text("{}")

    monkeypatch.setattr("podcast_mcp.cli.play.restore_freed", lambda _ws: None)

    class FakeWS:
        @staticmethod
        def open(path):
            return object()

    class FakePlay:
        def __init__(self, ws):
            pass

        def play(self, req, dry_run=False, player=None):
            return PlayResult(
                wav_path=tmp_path / "x.wav",
                player_cmd=["afplay"],
                source_label="premix",
                start_sec=0.0,
                end_sec=10.0,
                tier="premix",
                compare_segments=[{"track": "host"}],
            )

        def audition_context(self, start, end, *, skew_warn_sec, detail, fresh, compare_edit_id):
            assert fresh is False
            assert compare_edit_id is None
            return {"ok": True, "start": start, "end": end, "detail": detail}

    monkeypatch.setattr("podcast_mcp.cli.play.ProjectWorkspace", FakeWS)
    monkeypatch.setattr("podcast_mcp.cli.play.PlayService", FakePlay)
    runner = CliRunner()
    # query path with missing end → defaults
    r = runner.invoke(
        play_app,
        ["--project", str(project), "--query", "hello", "--dry-run"],
    )
    assert r.exit_code == 0
    assert "compare_segments" in r.stdout
    # missing start/end without query
    r = runner.invoke(play_app, ["--project", str(project)])
    assert r.exit_code != 0
    # context subcommand
    r = runner.invoke(
        play_app,
        ["context", "--project", str(project), "--start", "1", "--end", "2", "--detail", "full"],
    )
    assert r.exit_code == 0
    assert (
        '"ok": true' in r.stdout.lower()
        or '"ok": true' in r.stdout
        or '"ok": True' in r.stdout
        or '"ok"' in r.stdout
    )


def test_filler_analysis_skips_bleed_labeled_span() -> None:
    from podcast_mcp.edits.tighten.candidate import _cut_span_is_bleed_not_owner

    words = [
        TranscriptWord(
            text="um",
            start=1.0,
            end=1.3,
            audibility_status="bleed",
            speaker_match_track="guest",
        )
    ]
    project = _project(words)
    assert _cut_span_is_bleed_not_owner(project, "host", 1.0, 1.3) is True


def test_cut_span_bleed_swallows_profile_errors() -> None:
    from podcast_mcp.edits.tighten.candidate import _cut_span_is_bleed_not_owner

    project = _project([])
    with patch(
        "podcast_mcp.engines.speaker_id.load_all_profiles",
        side_effect=RuntimeError("nope"),
    ):
        assert _cut_span_is_bleed_not_owner(project, "host", 1.0, 1.3) is False


def test_cut_span_uses_speaker_role_when_profiles_exist() -> None:
    from podcast_mcp.edits.tighten.candidate import _cut_span_is_bleed_not_owner

    project = _project([])
    with (
        patch(
            "podcast_mcp.engines.speaker_id.load_all_profiles",
            return_value={"host": object()},
        ),
        patch(
            "podcast_mcp.engines.speaker_id.assess_speaker_cut_role",
            return_value={"role": "bleed"},
        ),
    ):
        assert _cut_span_is_bleed_not_owner(project, "host", 1.0, 1.3) is True


def test_analyze_candidate_rejects_a_bleed_span_as_not_owner() -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.tighten.candidate import _CutCandidate
    from podcast_mcp.edits.tighten.gate import _GatedCut
    from podcast_mcp.edits.tighten.prepare import _analyze_candidate

    words = [
        TranscriptWord(
            text="um",
            start=1.0,
            end=1.3,
            confidence=0.95,
            audibility_status="bleed",
        )
    ]
    project = _project(words)
    candidate = _CutCandidate(
        track_id="host",
        start=1.0,
        end=1.3,
        reason="filler:um",
        cut_kind="filler",
        filler_confidence=0.9,
    )
    defaults = load_defaults()
    defaults.setdefault("inaudible_cuts", {})["enabled"] = False
    opt = type("O", (), {"start": 1.0, "end": 1.3})()
    risk = type("R", (), {"too_risky": False})()
    with (
        patch("podcast_mcp.edits.tighten.prepare.optimize_and_assess", return_value=(opt, risk)),
        patch("podcast_mcp.edits.tighten.prepare.detect_adjacent_breath", return_value=[]),
        # The owner guard runs after the gate, which would otherwise reject this bleed word
        # first with its own label; admit the cut so the guard's verdict is what is asserted.
        patch(
            "podcast_mcp.edits.tighten.prepare._gate_cut_edges",
            side_effect=lambda _project, _candidate, plan, **_kw: _GatedCut(plan, None, ()),
        ),
    ):
        assert _analyze_candidate(project, candidate, defaults) == CutRejected("not_owner")


def test_analyze_candidate_rejects_on_a_guard_value_error() -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.tighten.candidate import _CutCandidate
    from podcast_mcp.edits.tighten.prepare import _analyze_candidate

    words = [
        TranscriptWord(text="um", start=1.0, end=1.3, confidence=0.95),
        TranscriptWord(text="ok", start=2.0, end=2.3, confidence=0.95),
    ]
    project = _project(words)
    candidate = _CutCandidate(
        track_id="host",
        start=1.0,
        end=1.3,
        reason="filler:um",
        cut_kind="filler",
        filler_confidence=0.9,
    )
    defaults = load_defaults()
    defaults.setdefault("inaudible_cuts", {})["enabled"] = False
    opt = type("O", (), {"start": 1.0, "end": 1.3})()
    risk = type("R", (), {"too_risky": False})()
    with (
        patch("podcast_mcp.edits.tighten.prepare.optimize_and_assess", return_value=(opt, risk)),
        patch("podcast_mcp.edits.tighten.prepare.detect_adjacent_breath", return_value=[]),
        patch(
            "podcast_mcp.edits.tighten.prepare.apply_filler_pacing",
            return_value=FillerPacingResult(1.0, 1.3, pad=PacedPad.from_defaults(0.0, defaults)),
        ),
        patch(
            "podcast_mcp.edits.tighten.gate.resolve_cut_scope",
            side_effect=ValueError("blocked"),
        ),
    ):
        assert _analyze_candidate(project, candidate, defaults) == CutRejected("scope")


def test_analyze_candidate_marks_review_when_guard_requests() -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.speech_energy_guard import SpeechEnergyGuardResult
    from podcast_mcp.edits.tighten.candidate import _CutCandidate
    from podcast_mcp.edits.tighten.prepare import _analyze_candidate

    words = [
        TranscriptWord(text="um", start=1.0, end=1.3, confidence=0.95),
        TranscriptWord(text="ok", start=2.0, end=2.3, confidence=0.95),
    ]
    project = _project(words)
    candidate = _CutCandidate(
        track_id="host",
        start=1.0,
        end=1.3,
        reason="filler:um",
        cut_kind="filler",
        filler_confidence=0.9,
    )
    defaults = load_defaults()
    defaults["tighten"]["breath_handling"]["enabled"] = False
    defaults.setdefault("inaudible_cuts", {})["enabled"] = False
    opt = type("O", (), {"start": 1.0, "end": 1.3, "confidence": 0.9, "mode": "exact"})()
    risk = type("R", (), {"too_risky": False})()
    guard = SpeechEnergyGuardResult(
        blocking_track_ids=("guest",),
        action="review",
    )
    with (
        patch("podcast_mcp.edits.tighten.prepare.optimize_and_assess", return_value=(opt, risk)),
        patch("podcast_mcp.edits.tighten.prepare.detect_adjacent_breath", return_value=[]),
        patch(
            "podcast_mcp.edits.tighten.prepare.apply_filler_pacing",
            return_value=FillerPacingResult(1.0, 1.3, pad=PacedPad.from_defaults(0.0, defaults)),
        ),
        patch(
            "podcast_mcp.edits.tighten.gate.resolve_cut_scope",
            return_value=ResolvedCutScope("session_clear", guard),
        ),
        patch("podcast_mcp.edits.tighten.prepare.recommend_cut_fade_ms", return_value=10),
    ):
        analyzed = _analyze_candidate(project, candidate, defaults)
    assert analyzed is not None
    assert analyzed.review_required is True
    assert "other_speaking" in analyzed.reason


def test_analyze_candidate_blocked_peer_waits_for_review_as_a_padded_session_ripple() -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.speech_energy_guard import SpeechEnergyGuardResult
    from podcast_mcp.edits.tighten.candidate import _CutCandidate
    from podcast_mcp.edits.tighten.prepare import _analyze_candidate

    project = _project(
        [
            TranscriptWord(text="um", start=1.0, end=1.3, confidence=0.95),
            TranscriptWord(text="ok", start=2.0, end=2.3, confidence=0.95),
        ]
    )
    candidate = _CutCandidate(
        track_id="host",
        start=1.0,
        end=1.3,
        reason="filler:um",
        cut_kind="filler",
        filler_confidence=0.9,
    )
    defaults = load_defaults()
    defaults["tighten"]["breath_handling"]["enabled"] = False
    defaults.setdefault("inaudible_cuts", {})["enabled"] = False
    opt = type("O", (), {"start": 1.0, "end": 1.3, "confidence": 0.9, "mode": "exact"})()
    risk = type("R", (), {"too_risky": False})()
    guard = SpeechEnergyGuardResult(
        blocking_track_ids=("guest",),
        action="review",
    )
    with (
        patch("podcast_mcp.edits.tighten.prepare.optimize_and_assess", return_value=(opt, risk)),
        patch("podcast_mcp.edits.tighten.prepare.detect_adjacent_breath", return_value=[]),
        patch(
            "podcast_mcp.edits.tighten.prepare.apply_filler_pacing",
            return_value=FillerPacingResult(1.0, 1.3, pad=PacedPad.from_defaults(0.0, defaults)),
        ),
        patch(
            "podcast_mcp.edits.tighten.gate.resolve_cut_scope",
            return_value=ResolvedCutScope("peer_speech", guard),
        ),
        patch("podcast_mcp.edits.tighten.prepare.recommend_cut_fade_ms", return_value=10),
    ):
        analyzed = _analyze_candidate(project, candidate, defaults)
    assert analyzed is not None
    assert analyzed.scope == "session"
    assert analyzed.replace_gap_sec == pytest.approx(0.35)
    assert analyzed.review_required is True
    assert "other_speaking:guest" in analyzed.reason


def _naive_flanking_retained_words(
    words: list[TranscriptWord], cut_start: float, cut_end: float
) -> tuple[TranscriptWord | None, TranscriptWord | None]:
    prev: TranscriptWord | None = None
    nxt: TranscriptWord | None = None
    for w in words:
        if w.end <= w.start:
            continue
        if w.end <= cut_start + 1e-9:
            prev = w
        elif w.start >= cut_end - 1e-9:
            nxt = w
            break
    return prev, nxt


def test_flanking_retained_words_parity_boundaries_and_mutations() -> None:
    monotonic_words = [
        TranscriptWord(text="zero", start=0.5, end=0.5),
        TranscriptWord(text="a", start=0.8, end=1.0),
        TranscriptWord(text="tie_prev", start=1.0, end=1.5 + 1e-9),
        TranscriptWord(text="um", start=1.5, end=2.0),
        TranscriptWord(text="tie_next", start=2.0 - 1e-9, end=2.3),
        TranscriptWord(text="zero2", start=2.4, end=2.4),
        TranscriptWord(text="b", start=2.5, end=3.0),
    ]
    overlapping_words = [
        TranscriptWord(text="outer", start=0.5, end=2.2),
        TranscriptWord(text="inner", start=0.8, end=1.2),
        TranscriptWord(text="um", start=1.5, end=2.0),
        TranscriptWord(text="after", start=2.0, end=2.5),
    ]
    unsorted_words = [
        TranscriptWord(text="late", start=3.0, end=3.5),
        TranscriptWord(text="early", start=0.5, end=1.0),
        TranscriptWord(text="mid", start=1.5, end=2.0),
    ]
    for words in (monotonic_words, overlapping_words, unsorted_words):
        project = _project(words)
        probes = [
            (0.0, 0.2),
            (1.5, 2.0),
            (1.5, 1.5),
            (1.5, 1.5 + 1e-9),
            (1.2, 1.2 + 5e-10),
            (1.0, 1.0 - 0.1),
            (2.2, 2.4),
            (4.0, 4.5),
        ]
        for cut_start, cut_end in probes:
            assert flanking_retained_words(
                project, "host", cut_start, cut_end
            ) == _naive_flanking_retained_words(words, cut_start, cut_end)

    # Mutations to Transcript.words and word timestamps must invalidate the memoized index.
    project = _project(
        [
            TranscriptWord(text="first", start=0.0, end=0.5),
            TranscriptWord(text="um", start=1.0, end=1.3),
            TranscriptWord(text="second", start=2.0, end=2.5),
        ]
    )
    prev, nxt = flanking_retained_words(project, "host", 1.0, 1.3)
    assert prev is not None and prev.text == "first"
    assert nxt is not None and nxt.text == "second"

    tr = project.transcript_for_track("host")
    assert tr is not None
    tr.words.insert(1, TranscriptWord(text="inserted", start=0.6, end=0.9))
    prev2, nxt2 = flanking_retained_words(project, "host", 1.0, 1.3)
    assert prev2 is not None and prev2.text == "inserted"
    assert nxt2 is not None and nxt2.text == "second"

    tr.words[3].retime(1.5, 2.5)
    prev3, nxt3 = flanking_retained_words(project, "host", 1.0, 1.3)
    assert prev3 is not None and prev3.text == "inserted"
    assert nxt3 is not None and nxt3.text == "second"
    tr.words[3].retime(3.0, 3.5)
    tr.words.append(TranscriptWord(text="middle", start=1.4, end=1.8))
    tr.words.sort(key=lambda w: w.start)
    prev4, nxt4 = flanking_retained_words(project, "host", 1.0, 1.3)
    assert prev4 is not None and prev4.text == "inserted"
    assert nxt4 is not None and nxt4.text == "middle"

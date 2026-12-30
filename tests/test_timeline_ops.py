from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comments import CommentContext, add_comment
from podcast_mcp.edits.join_modes import (
    crossfade_joins,
    fade_joins,
    set_clip_join,
    set_clip_join_mode,
)
from podcast_mcp.edits.pause_excess import pause_excess
from podcast_mcp.edits.timeline_ops import (
    _write_ripple_delete,
    duplicate_segment,
    fill_with_room_tone,
    insert_gap,
    list_clips,
    move_by_text,
    move_segment,
    plan_ripple_delete,
    plan_ripple_delete_text,
    set_clip_fade,
    split_clip,
)
from podcast_mcp.engines.render_invalidations import record_after_audio_mutation
from podcast_mcp.engines.room_tone_floor import Sample
from podcast_mcp.engines.room_tone_pick import OwnQuietSample
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    ClipJoinMode,
    CombinedTranscript,
    CombinedUtterance,
    EditDecision,
    EditDecisionType,
    EditMode,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.timebase import SourceSec
from ripple_helpers import ripple_cut, shorten_gaps


def _two_track_project() -> EpisodeProject:
    p = EpisodeProject.create("tl_test", "/tmp/ws")
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=10.0),
        ),
    ]
    for tid in ("host", "guest"):
        p.timeline.clips.append(
            Clip(
                id=f"full_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            )
        )
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=1.0),
                TranscriptWord(text="world", start=8.0, end=9.0),
            ],
        )
    ]
    p.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="hello",
            )
        ]
    )
    return p


def test_ripple_delete_shortens_clips() -> None:
    p = _two_track_project()
    summary = ripple_cut(p, 2.0, 5.0)
    assert summary["operation"] == "ripple_delete"
    host_clips = [c for c in p.clips if c.track_id == "host"]
    assert len(host_clips) >= 1
    assert max(c.timeline_start + (c.source_end - c.source_start) for c in host_clips) == 7.0


def test_insert_gap_shifts_clips() -> None:
    p = _two_track_project()
    insert_gap(p, 3.0, 1.0, defaults=load_defaults())
    host = sorted((c for c in p.clips if c.track_id == "host"), key=lambda c: c.timeline_start)
    assert len(host) == 2
    assert host[0].timeline_start == pytest.approx(0.0)
    assert host[0].source_end == pytest.approx(3.0)
    assert host[1].timeline_start == pytest.approx(4.0)
    assert host[1].source_start == pytest.approx(3.0)
    assert host[1].source_end == pytest.approx(10.0)


def test_insert_gap_shifts_comments_and_chapters_at_or_after_the_point() -> None:
    p = _two_track_project()
    add_comment(
        p, body="early", author="a", timeline_start=1.0, context=CommentContext(comment_id="early")
    )
    add_comment(
        p, body="at", author="a", timeline_start=3.0, context=CommentContext(comment_id="at")
    )
    add_comment(
        p,
        body="late",
        author="a",
        timeline_start=5.0,
        timeline_end=6.0,
        context=CommentContext(
            timeline_spans=[RangeInterval(start=5.0, end=6.0)], comment_id="late"
        ),
    )
    add_comment(
        p,
        body="across",
        author="a",
        timeline_start=2.0,
        timeline_end=4.0,
        context=CommentContext(
            timeline_spans=[RangeInterval(start=2.0, end=3.5), RangeInterval(start=3.75, end=4.0)],
            comment_id="across",
        ),
    )
    p.editorial.chapters = [
        ChapterMarker(time=1.0, title="one"),
        ChapterMarker(time=3.0, title="two"),
        ChapterMarker(time=5.0, title="three"),
    ]
    insert_gap(p, 3.0, 1.0, defaults=load_defaults(), shift_anchors=True)
    spans = {
        c.id: (c.timeline_start, c.timeline_end, [(r.start, r.end) for r in c.timeline_spans])
        for c in p.comments
    }
    assert spans["early"][:2] == (1.0, None)
    assert spans["at"][:2] == (4.0, None)
    assert spans["late"] == (6.0, 7.0, [(6.0, 7.0)])
    assert spans["across"] == (2.0, 5.0, [(2.0, 3.0), (4.0, 4.5), (4.75, 5.0)])
    assert [c.time for c in p.editorial.chapters] == [1.0, 4.0, 6.0]


def test_insert_gap_at_clip_boundary_only_shifts_later() -> None:
    p = _two_track_project()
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
            source_end=6.0,
            timeline_start=3.0,
        ),
        Clip(
            id="g",
            track_id="guest",
            source_start=0.0,
            source_end=6.0,
            timeline_start=0.0,
        ),
    ]
    insert_gap(p, 3.0, 0.5, defaults=load_defaults())
    host = sorted((c for c in p.clips if c.track_id == "host"), key=lambda c: c.timeline_start)
    assert host[0].timeline_start == pytest.approx(0.0)
    assert host[1].timeline_start == pytest.approx(3.5)


def test_fade_joins_sets_mode_and_caps_fades() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            fade_out_ms=0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
            fade_in_ms=0,
        ),
    ]
    summary = fade_joins(p, fade_ms=30, defaults=load_defaults())
    assert summary["operation"] == "fade_joins"
    assert summary["join_count"] == 1
    a, b = sorted((c for c in p.clips if c.track_id == "host"), key=lambda c: c.timeline_start)
    assert b.join_in_mode == ClipJoinMode.FADE
    assert a.fade_out_ms <= 40
    assert b.fade_in_ms <= 40


def test_fade_joins_without_explicit_ms() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
        ),
    ]
    with patch("podcast_mcp.edits.join_modes.recommend_cut_fade_ms", return_value=12):
        summary = fade_joins(p, defaults=load_defaults())
    assert summary["join_count"] == 1
    b = next(c for c in p.clips if c.id == "b")
    assert b.join_in_mode == ClipJoinMode.FADE
    assert b.fade_in_ms == 12


def test_crossfade_joins_sets_mode() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
        ),
    ]
    summary = crossfade_joins(p, fade_ms=40, defaults=load_defaults())
    assert summary["operation"] == "crossfade_joins"
    b = next(c for c in p.clips if c.id == "b")
    assert b.join_in_mode == ClipJoinMode.CROSSFADE
    assert b.fade_in_ms == 40


def test_crossfade_joins_default_fade_ms() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
        ),
    ]
    summary = crossfade_joins(p, defaults={"tighten": {"crossfade_ms": 33}})
    assert summary["fade_ms"] == 33


def _crossfade_run(*spans: tuple[float, dict[str, int]]) -> EpisodeProject:
    p = _two_track_project()
    at = 0.0
    p.clips = []
    for index, (length, fades) in enumerate(spans):
        p.clips.append(
            Clip(
                id="abcdef"[index],
                track_id="host",
                source_start=at,
                source_end=at + length,
                timeline_start=at,
                **fades,
            )
        )
        at += length
    return p


def _fades(p: EpisodeProject) -> dict[str, tuple[int, int]]:
    return {c.id: (c.fade_in_ms, c.fade_out_ms) for c in p.clips}


def test_crossfade_joins_bounds_an_explicit_length_by_the_clips() -> None:
    p = _crossfade_run((2.0, {"fade_in_ms": 1500}), (0.5, {}))
    summary = crossfade_joins(p, fade_ms=5000, defaults=load_defaults())
    assert _fades(p) == {"a": (1500, 500), "b": (500, 0)}
    assert summary["fade_ms"] == 500
    assert summary["requested_fade_ms"] == 5000
    assert summary["clamped_joins"] == 1


def test_crossfade_joins_is_not_held_to_the_longest_automatic_join_fade() -> None:
    p = _crossfade_run((2.0, {}), (2.0, {}))
    p.timeline.join_fade_max_ms = 40
    summary = crossfade_joins(p, fade_ms=400, defaults=load_defaults())
    assert _fades(p) == {"a": (0, 400), "b": (400, 0)}
    assert summary["fade_ms"] == 400
    assert summary["clamped_joins"] == 0


def test_crossfade_joins_reports_a_kept_longer_fade() -> None:
    p = _crossfade_run((2.0, {"fade_out_ms": 300}), (2.0, {}))
    summary = crossfade_joins(p, fade_ms=25, defaults=load_defaults())
    assert _fades(p) == {"a": (0, 300), "b": (25, 0)}
    assert summary["fade_ms"] == 300
    assert summary["clamped_joins"] == 0


def test_crossfade_joins_cuts_a_longer_fade_to_its_clip_and_reports_it() -> None:
    p = _crossfade_run((2.0, {}), (0.5, {"fade_in_ms": 800}))
    summary = crossfade_joins(p, fade_ms=100, defaults=load_defaults())
    assert _fades(p) == {"a": (0, 100), "b": (500, 0)}
    assert summary["fade_ms"] == 500
    assert summary["clamped_joins"] == 0


def test_crossfade_joins_dry_run_matches_apply_across_joins() -> None:
    spans = ((2.0, {}), (0.5, {}), (2.0, {}))
    preview_project = _crossfade_run(*spans)
    preview = crossfade_joins(preview_project, fade_ms=400, defaults=load_defaults(), dry_run=True)
    applied_project = _crossfade_run(*spans)
    applied = crossfade_joins(applied_project, fade_ms=400, defaults=load_defaults())
    assert _fades(preview_project) == {"a": (0, 0), "b": (0, 0), "c": (0, 0)}
    assert all(c.join_in_mode != ClipJoinMode.CROSSFADE for c in preview_project.clips)
    assert _fades(applied_project) == {"a": (0, 400), "b": (400, 100), "c": (400, 0)}
    assert applied["clamped_joins"] == 1
    assert applied["fade_ms"] == 400
    assert {k: v for k, v in preview.items() if k != "dry_run"} == {
        k: v for k, v in applied.items() if k != "dry_run"
    }


@pytest.mark.parametrize("fade_ms", [0, -5])
def test_crossfade_joins_refuses_a_length_that_is_not_positive(fade_ms: int) -> None:
    p = _crossfade_run((2.0, {}), (2.0, {}))
    with pytest.raises(ValueError) as raised:
        crossfade_joins(p, fade_ms=fade_ms, defaults=load_defaults())
    assert raised.value.code == "out_of_range"
    assert _fades(p) == {"a": (0, 0), "b": (0, 0)}


def test_crossfade_joins_leaves_a_join_with_a_zero_length_clip_alone() -> None:
    p = _crossfade_run((0.0, {}), (2.0, {}))
    summary = crossfade_joins(p, fade_ms=25, defaults=load_defaults())
    assert _fades(p) == {"a": (0, 0), "b": (0, 0)}
    assert p.clips[1].join_in_mode != ClipJoinMode.CROSSFADE
    assert summary["join_count"] == 1
    assert summary["clamped_joins"] == 1
    assert summary["fade_ms"] == 0


def test_crossfade_joins_skips_short_gaps_in_preview_and_apply() -> None:
    project = _crossfade_run((2.0, {}), (2.0, {}), (2.0, {}))
    project.clips[1].timeline_start += 0.03
    project.clips[2].timeline_start += 0.03
    before = project.model_copy(deep=True)

    preview = crossfade_joins(project, fade_ms=25, defaults={}, dry_run=True)
    assert project == before
    applied = crossfade_joins(project, fade_ms=25, defaults={})

    assert preview == {**applied, "dry_run": True}
    assert applied["join_count"] == 1
    assert applied["clamped_joins"] == 0
    assert project.clips[0] == before.clips[0]
    assert project.clips[1].fade_in_ms == before.clips[1].fade_in_ms
    assert project.clips[1].join_in_mode == before.clips[1].join_in_mode
    assert project.clips[1].fade_out_ms == 25
    assert project.clips[2].fade_in_ms == 25
    assert project.clips[2].join_in_mode == ClipJoinMode.CROSSFADE
    assert [clip.timeline_start for clip in project.clips] == [
        clip.timeline_start for clip in before.clips
    ]


def test_crossfade_joins_without_joins_reports_the_request() -> None:
    p = _crossfade_run((2.0, {}), (2.0, {}))
    p.clips[1].timeline_start = 5.0
    summary = crossfade_joins(p, defaults={"tighten": {"crossfade_ms": 33}})
    assert summary["join_count"] == 0
    assert summary["fade_ms"] == 33
    assert summary["requested_fade_ms"] is None
    assert summary["clamped_joins"] == 0


def test_fade_joins_dry_run_and_speaker_scope() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
        ),
        Clip(
            id="c",
            track_id="guest",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="d",
            track_id="guest",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
        ),
    ]
    dry = fade_joins(p, speaker="Host", dry_run=True, defaults=load_defaults())
    assert dry["join_count"] == 1
    assert dry["affected_tracks"] == ["host"]
    b = next(c for c in p.clips if c.id == "b")
    assert b.join_in_mode == ClipJoinMode.FADE
    assert b.fade_in_ms == 0


def test_fade_joins_skips_non_abutting_clips() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=3.0,
        ),
    ]
    assert fade_joins(p, fade_ms=10, defaults=load_defaults())["join_count"] == 0


def test_fade_joins_music_track_not_capped() -> None:
    p = EpisodeProject.create("music", "/tmp/ws")
    p.timeline.tracks = [
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/bed.wav", duration_sec=10.0),
        )
    ]
    p.clips = [
        Clip(
            id="a",
            track_id="bed",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="bed",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
        ),
    ]
    fade_joins(p, track_id="bed", fade_ms=40, defaults=load_defaults())
    a, b = p.clips
    assert a.fade_out_ms == 40
    assert b.fade_in_ms == 40


def test_list_clips() -> None:
    p = _two_track_project()
    data = list_clips(p, secret=bytes(32))
    assert data["clip_count"] == 2
    assert "host" in data["tracks"]


def test_ripple_delete_text() -> None:
    p = _two_track_project()
    removal = plan_ripple_delete_text(p, "hello", use_inaudible_opt=False, defaults=load_defaults())
    summary = _write_ripple_delete(p, removal, defaults=load_defaults())
    assert summary["operation"] == "ripple_delete"


def test_move_segment_preserves_transcript_words() -> None:
    p = _two_track_project()
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=1.0),
                TranscriptWord(text="middle", start=2.0, end=3.0),
                TranscriptWord(text="world", start=8.0, end=9.0),
            ],
        )
    ]
    move_segment(p, 2.0, 3.0, 8.0, defaults=load_defaults())
    words = p.transcript_for_track("host").words
    texts = [w.text for w in words]
    assert "middle" in texts
    assert "hello" in texts
    assert "world" in texts


def test_move_by_text_prefers_tightest_match() -> None:
    p = _two_track_project()
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=1.0),
                TranscriptWord(text="there", start=1.0, end=2.0),
                TranscriptWord(text="friend", start=2.0, end=3.0),
                TranscriptWord(text="world", start=8.0, end=9.0),
            ],
        )
    ]
    p.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=3.0,
                text="hello there friend",
            ),
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=8.0,
                end=9.0,
                text="world",
            ),
        ]
    )
    # Utterance match for "there" would be the whole 0-3s line; word match is tighter.
    summary = move_by_text(p, "there", "world", position="before", defaults=load_defaults())
    assert summary["source_end"] - summary["source_start"] == pytest.approx(1.0, abs=0.05)


def test_a_phrase_is_found_on_the_timeline_or_refused() -> None:
    from podcast_mcp.edits.timeline_ops import phrase_on_timeline

    p = _two_track_project()
    match = phrase_on_timeline(p, "Hello,", label="source")
    assert (match.timeline_start, match.timeline_end) == (0.0, 1.0)
    for absent in ("   ", "hello there friend world extra", "ello", "hello world"):
        with pytest.raises(ValueError, match="no source match"):
            phrase_on_timeline(p, absent, label="source")
    host = next(c for c in p.timeline.clips if c.track_id == "host")
    host.source_end = 5.0
    with pytest.raises(ValueError, match="removed timeline"):
        phrase_on_timeline(p, "world", label="source")


def test_move_by_text() -> None:
    p = _two_track_project()
    p.combined_transcript.utterances.append(
        CombinedUtterance(
            track_id="host",
            speaker="Host",
            start=8.0,
            end=9.0,
            text="world",
        )
    )
    summary = move_by_text(p, "hello", "world", position="before", defaults=load_defaults())
    assert summary["operation"] == "move_segment"


def test_move_by_text_uses_timeline_clocks_not_source() -> None:
    """After an early ripple, source word times diverge from timeline - move must use timeline."""
    p = _two_track_project()
    # Cut [1, 3) so later material keeps source times but sits earlier on the timeline.
    ripple_cut(p, 1.0, 3.0)
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="alpha", start=0.0, end=0.8),
                TranscriptWord(text="keep", start=4.0, end=4.5),
                TranscriptWord(text="move", start=5.0, end=5.5),
                TranscriptWord(text="me", start=5.5, end=6.0),
            ],
        )
    ]
    p.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=4.0,
                end=4.5,
                text="keep",
            ),
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=5.0,
                end=6.0,
                text="move me",
            ),
        ]
    )
    # Destination "keep" source ends 4.5; timeline ends ~2.5 after the 2s ripple.
    summary = move_by_text(p, "move me", "keep", position="after", defaults=load_defaults())
    assert summary["operation"] == "move_segment"
    assert summary["insert_at"] == pytest.approx(2.5, abs=0.15)
    assert summary["source_start"] == pytest.approx(3.0, abs=0.15)


def test_move_by_text_rejects_destination_inside_source() -> None:
    p = _two_track_project()
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=1.0),
                TranscriptWord(text="there", start=1.0, end=2.0),
                TranscriptWord(text="world", start=2.0, end=3.0),
            ],
        )
    ]
    with pytest.raises(ValueError, match="inside the source span"):
        move_by_text(p, "hello there world", "there", position="after", defaults=load_defaults())


def test_split_clip_and_set_fade() -> None:
    p = _two_track_project()
    split_clip(p, "host", 5.0, defaults=load_defaults())
    host_clips = [c for c in p.clips if c.track_id == "host"]
    assert len(host_clips) >= 2
    fade = set_clip_fade(p, host_clips[0].id, 5, 10)
    assert fade["operation"] == "set_clip_fade"
    assert host_clips[0].fade_in_ms == 5


def test_set_clip_fade_dialogue_is_bounded_by_the_clip_only() -> None:
    p = _two_track_project()
    clip = next(c for c in p.clips if c.track_id == "host")
    set_clip_fade(p, clip.id, 40, 50)
    assert (clip.fade_in_ms, clip.fade_out_ms) == (40, 50)


def test_set_clip_fade_bounds_fades_to_the_clip_length() -> None:
    p = _two_track_project()
    p.timeline.tracks.append(
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/bed.wav", duration_sec=10.0),
        )
    )
    p.timeline.clips.append(
        Clip(id="bed_1", track_id="bed", source_start=0.0, source_end=2.0, timeline_start=0.0)
    )
    clip = next(c for c in p.clips if c.id == "bed_1")
    set_clip_fade(p, "bed_1", 5000, 5000)
    assert (clip.fade_in_ms, clip.fade_out_ms) == (2000, 0)
    set_clip_fade(p, "bed_1", 1500, 1500)
    assert (clip.fade_in_ms, clip.fade_out_ms) == (1500, 500)


def test_set_clip_fade_dialogue_fades_share_a_short_clip() -> None:
    p = _two_track_project()
    p.timeline.clips = [
        Clip(id="short", track_id="host", source_start=0.0, source_end=0.06, timeline_start=0.0)
    ]
    set_clip_fade(p, "short", 40, 40)
    assert (p.clips[0].fade_in_ms, p.clips[0].fade_out_ms) == (40, 20)


def test_set_clip_join_mode() -> None:
    p = _two_track_project()
    clip = next(c for c in p.clips if c.track_id == "host")
    summary = set_clip_join_mode(p, clip.id, ClipJoinMode.CROSSFADE)
    assert summary["operation"] == "set_clip_join_mode"
    assert clip.join_in_mode == ClipJoinMode.CROSSFADE
    set_clip_join_mode(p, clip.id, "cut")
    assert clip.join_in_mode == ClipJoinMode.CUT


def test_set_clip_join_mode_unknown_id() -> None:
    p = _two_track_project()
    try:
        set_clip_join_mode(p, "missing", ClipJoinMode.FADE)
    except ValueError as exc:
        assert "unknown clip_id" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_duplicate_segment() -> None:
    p = _two_track_project()
    summary = duplicate_segment(p, 1.0, 2.0, 6.0, defaults=load_defaults())
    assert summary["operation"] == "duplicate_segment"


def test_paste_segment_after_extract() -> None:
    from podcast_mcp.edits.timeline_ops import paste_segment

    p = _two_track_project()
    extracts = [
        {
            "track_id": "host",
            "source_start": 1.0,
            "source_end": 2.0,
            "relative_timeline_start": 0.0,
        },
        {
            "track_id": "guest",
            "source_start": 1.0,
            "source_end": 2.0,
            "relative_timeline_start": 0.0,
        },
    ]
    before = max((c.timeline_end for c in p.clips), default=0.0)
    summary = paste_segment(
        p,
        insert_at=6.0,
        duration=1.0,
        extracts=extracts,
        mode=EditMode.RIPPLE,
        defaults=load_defaults(),
    )
    assert summary["operation"] == "paste_segment"
    after = max((c.timeline_end for c in p.clips), default=0.0)
    assert after >= before + 1.0 - 1e-6


def _extract(**overrides: object) -> dict:
    return {
        "track_id": "host",
        "source_start": 1.0,
        "source_end": 2.0,
        "relative_timeline_start": 0.0,
        **overrides,
    }


@pytest.mark.parametrize(
    ("extract", "code"),
    [
        (_extract(track_id="ghost"), "paste_unknown_track"),
        (_extract(track_id=None), "paste_unknown_track"),
        (_extract(source_id="no_such_source"), "paste_unknown_source"),
        (_extract(source_start=2.0, source_end=1.0), "paste_bad_range"),
        (_extract(source_start=-1.0), "paste_bad_range"),
        (_extract(source_end=11.0), "paste_bad_range"),
        (_extract(relative_timeline_start=-0.5), "paste_bad_range"),
        (_extract(source_end=float("nan")), "paste_bad_extract"),
        (_extract(source_end="soon"), "paste_bad_extract"),
        ({"track_id": "host", "source_start": 1.0}, "paste_bad_extract"),
    ],
)
def test_paste_segment_rejects_a_clipboard_the_project_cannot_take(extract, code) -> None:
    from podcast_mcp.edits.timeline_ops import PasteRejectedError, paste_segment

    p = _two_track_project()
    before = p.model_dump()
    good = _extract(track_id="guest")
    with pytest.raises(PasteRejectedError) as raised:
        paste_segment(
            p,
            insert_at=6.0,
            duration=1.0,
            extracts=[good, extract],
            mode=EditMode.RIPPLE,
            defaults=load_defaults(),
        )
    assert raised.value.code == code
    assert str(raised.value).startswith(f"{code}: ")
    assert p.model_dump() == before


def test_paste_segment_accepts_a_known_source_within_its_length() -> None:
    from podcast_mcp.edits.timeline_ops import paste_segment
    from podcast_mcp.models import SourceRecording

    p = _two_track_project()
    p.sources = [SourceRecording(id="take2", path="raw/take2.wav", duration_sec=3.0)]
    paste_segment(
        p,
        6.0,
        1.0,
        [_extract(source_id="take2", source_start=1.0, source_end=2.0)],
        mode=EditMode.RIPPLE,
        defaults=load_defaults(),
    )
    pasted = [c for c in p.clips if c.source_id == "take2"]
    assert [(c.track_id, c.timeline_start) for c in pasted] == [("host", 6.0)]


def test_copy_segment_matches_the_studio_clipboard_shape() -> None:
    from podcast_mcp.edits.timeline_ops import copy_segment

    p = _two_track_project()
    p.timeline.clips[0].fade_in_ms = 20
    assert copy_segment(p, 1.0, 3.0, ["host"]) == {
        "duration": 2.0,
        "extracts": [
            {
                "track_id": "host",
                "source_start": 1.0,
                "source_end": 3.0,
                "relative_timeline_start": 0.0,
                "source_id": None,
                "fade_in_ms": 20,
                "fade_out_ms": 0,
                "join_in_mode": "fade",
                "mute_regions": [],
            }
        ],
    }
    assert [e["track_id"] for e in copy_segment(p, 1.0, 3.0)["extracts"]] == ["host", "guest"]
    with pytest.raises(ValueError, match="end must be after start"):
        copy_segment(p, 3.0, 3.0)


def test_shorten_word_gaps() -> None:
    p = _two_track_project()
    summary = shorten_gaps(p, max_gap_sec=0.2, use_inaudible_opt=False)
    assert summary["operation"] == "shorten_word_gaps"


@pytest.mark.parametrize(
    ("cut", "left"),
    [
        ((1.9, 9.6), 0.6),  # the pause plays 0.8 s after the cut
        ((1.7, 19.8), 0.4),  # a sentence went, and 0.4 s of air stays between its neighbours
    ],
)
def test_shorten_word_gaps_counts_what_an_earlier_cut_left(
    cut: tuple[float, float], left: float
) -> None:
    p = _two_track_project()
    p.timeline.clips = [
        Clip(id="c", track_id="host", source_start=0.0, source_end=60.0, timeline_start=0.0)
    ]
    p.transcripts[0].words = [
        TranscriptWord(text="one", start=1.0, end=1.5),
        TranscriptWord(text="two", start=10.0, end=10.5),
        TranscriptWord(text="three", start=11.0, end=11.5),
        TranscriptWord(text="four", start=20.0, end=20.5),
    ]
    ripple_cut(p, *cut, use_inaudible_opt=False)
    shorten_gaps(p, max_gap_sec=0.6, use_inaudible_opt=False)

    first, second = p.transcripts[0].words[:2]
    st = SessionTimeline(p)
    start = st.source_to_timeline("host", SourceSec(second.start))
    end = st.map_source_span("host", SourceSec(first.start), SourceSec(first.end))[0][1]
    assert start is not None
    assert start - end == pytest.approx(left)


def _pause_excess(clips: list[Clip]) -> list[tuple[float, float]]:
    p = _two_track_project()
    p.timeline.clips = clips
    words = [
        TranscriptWord(text="one", start=1.0, end=2.0),
        TranscriptWord(text="two", start=6.0, end=7.0),
    ]
    p.transcripts[0].words = words
    return [
        (round(start, 3), round(end, 3))
        for start, end in pause_excess(SessionTimeline(p, frozen=True), "host", words, 1.0)
    ]


def _host_clip(source_start: float, source_end: float, at: float, **extra: Any) -> Clip:
    return Clip(
        id=f"c{at}",
        track_id="host",
        source_start=source_start,
        source_end=source_end,
        timeline_start=at,
        **extra,
    )


def test_pause_excess_counts_a_pause_with_a_hole_once() -> None:
    step = ClipTiming(drift_ppm=0.0, steps=[TimingStep(at=3.0, delta_sec=0.1)])
    assert _pause_excess([_host_clip(0.0, 10.0, 0.0)]) == [(2.0, 5.0)]
    assert _pause_excess([_host_clip(0.0, 10.0, 0.0, timing=step)]) == [(2.0, 3.0), (3.1, 5.1)]
    # A step and a cut after it: the clip ends inside the pause, at decimals that do not add up.
    cut = [_host_clip(0.0, 4.1230001, 0.1, timing=step), _host_clip(4.3, 10.0, 4.3230001)]
    spans = _pause_excess(cut)
    assert sum(end - start for start, end in spans) == pytest.approx(2.823, abs=2e-3)
    # Room tone stands in the pause, and counts.
    pad = _host_clip(0.0, 0.4, 4.0, source_id="room-tone-host")
    toned = [_host_clip(0.0, 4.0, 0.0), pad, _host_clip(4.0, 10.0, 4.4)]
    assert _pause_excess(toned) == [(2.0, 4.0), (4.0, 4.4), (4.4, 5.4)]
    # A gap inserted in the pause.
    assert _pause_excess([_host_clip(0.0, 5.5, 0.0), _host_clip(5.5, 10.0, 7.5)]) == [(2.0, 5.0)]


def test_pause_excess_judges_each_place_that_plays_the_pause() -> None:
    # The pause plays whole at 2 to 6, and its last 1.5 s again in a copy.
    copied = [_host_clip(0.0, 10.0, 0.0), _host_clip(4.5, 8.0, 10.0)]
    assert _pause_excess(copied) == [(2.0, 5.0), (10.0, 10.5)]
    # The first word plays again between its two halves of 0.9 s.
    parted = [_host_clip(0.0, 2.9, 0.0), _host_clip(1.0, 2.0, 2.9), _host_clip(5.1, 7.0, 3.9)]
    assert _pause_excess(parted) == []


def test_shorten_word_gaps_batches_mapping_but_deletes_right_to_left() -> None:
    p = _two_track_project()
    p.transcripts[0].words = [
        TranscriptWord(text="one", start=0.0, end=0.5),
        TranscriptWord(text="two", start=2.0, end=2.2),
        TranscriptWord(text="three", start=5.0, end=5.5),
    ]
    with (
        patch.object(
            SessionTimeline,
            "source_span_mapper",
            autospec=True,
            side_effect=SessionTimeline.source_span_mapper,
        ) as mapper,
    ):
        shorten_gaps(p, max_gap_sec=0.2, use_inaudible_opt=False)
    assert mapper.call_count == 1
    assert all(record.params["use_inaudible_opt"] is False for record in p.editorial.edit_log)
    assert [(record.timeline_start, record.timeline_end) for record in p.editorial.edit_log] == [
        (2.2, 4.8),
        (0.5, 1.8),
    ]

    invalidations = record_after_audio_mutation(
        p,
        changed_track_ids=["host", "guest"],
        operation="shorten_word_gaps",
        new_edit_log=p.editorial.edit_log,
    )
    assert [(item.timeline_start, item.timeline_end) for item in invalidations] == [
        (2.2, 4.8),
        (0.5, 1.8),
    ]


def test_shorten_word_gaps_preserves_hole_clip_id_fades_and_regional_edits() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="upstream",
            track_id="host",
            source_start=0.0,
            source_end=0.4,
            timeline_start=0.0,
        ),
        Clip(
            id="middle",
            track_id="host",
            source_start=0.4,
            source_end=2.0,
            timeline_start=0.4,
        ),
        Clip(
            id="late",
            track_id="host",
            source_start=4.0,
            source_end=8.0,
            timeline_start=3.0,
        ),
        Clip(
            id="guest",
            track_id="guest",
            source_start=0.0,
            source_end=8.0,
            timeline_start=0.0,
        ),
    ]
    p.transcripts[0].words = [
        TranscriptWord(text="one", start=0.5, end=0.7),
        TranscriptWord(text="two", start=1.5, end=1.7),
    ]

    shorten_gaps(p, max_gap_sec=0.2, use_inaudible_opt=False)

    host = sorted((c for c in p.clips if c.track_id == "host"), key=lambda c: c.timeline_start)
    assert host[0].id == "upstream"
    assert host[0].timeline_start == 0.0
    assert host[-1].id == "late"
    assert host[-1].timeline_start == pytest.approx(2.4)
    assert host[-1].timeline_start - host[-2].timeline_end == pytest.approx(1.0)
    assert host[1].fade_out_ms > 0
    assert host[2].fade_in_ms > 0
    assert [(r.operation, r.timeline_start, r.timeline_end) for r in p.editorial.edit_log] == [
        ("ripple_delete", pytest.approx(0.7), pytest.approx(1.3))
    ]

    invalidations = record_after_audio_mutation(
        p,
        changed_track_ids=["host", "guest"],
        operation="shorten_word_gaps",
        new_edit_log=p.editorial.edit_log,
    )
    assert len(invalidations) == 1
    assert invalidations[0].track_ids == ["host", "guest"]
    assert invalidations[0].timeline_start == pytest.approx(0.7)
    assert invalidations[0].timeline_end == pytest.approx(1.3)


def test_fill_with_room_tone_two_clips() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=4.0,
            source_end=6.0,
            timeline_start=3.0,
        ),
    ]
    with patch(
        "podcast_mcp.engines.room_tone_synth.room_tone_span",
        return_value=OwnQuietSample(Sample(5.0, 5.25, -70.0, None)),
    ) as span:
        summary = fill_with_room_tone(p, "host", sample_duration_sec=0.25, defaults=load_defaults())
    assert summary["operation"] == "fill_with_room_tone"
    span.assert_called_once_with(
        p,
        "host",
        near_sec=2.0,
        near_source_id=None,
        timeline_sec=2.0,
        duration_sec=0.25,
        avoid=(),
        also_taken=(),
    )
    host = sorted((c for c in p.clips if c.track_id == "host"), key=lambda c: c.timeline_start)
    # 1s gap at 2.0-3.0 tiled with 0.25s samples → 4 fill clips + 2 speech
    assert len(host) == 6
    assert [(c.source_start, c.source_end) for c in host[1:5]] == [(5.0, 5.25)] * 4
    assert [(c.fade_in_ms, c.fade_out_ms) for c in host[1:5]] == [(10, 0), (0, 0), (0, 0), (0, 10)]
    assert host[0].timeline_end == pytest.approx(2.0)
    assert host[-1].timeline_start == pytest.approx(3.0)
    assert host[-2].timeline_end == pytest.approx(3.0)


def test_ripple_delete_invalid_range() -> None:
    p = _two_track_project()
    try:
        ripple_cut(p, 5.0, 5.0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_set_clip_fade_unknown_id() -> None:
    p = _two_track_project()
    try:
        set_clip_fade(p, "missing", 0, 0)
    except ValueError as exc:
        assert "unknown clip_id" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_ripple_delete_text_no_match() -> None:
    p = _two_track_project()
    try:
        plan_ripple_delete_text(p, "missing phrase", defaults=load_defaults())
    except ValueError as exc:
        assert "no transcript match" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_insert_gap_invalid_duration() -> None:
    p = _two_track_project()
    try:
        insert_gap(p, 1.0, 0.0, defaults=load_defaults())
    except ValueError as exc:
        assert "duration_sec must be positive" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_move_segment_invalid_range() -> None:
    p = _two_track_project()
    try:
        move_segment(p, 3.0, 3.0, 5.0, defaults=load_defaults())
    except ValueError as exc:
        assert "source_end must be after source_start" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_move_segment_insert_within_source() -> None:
    p = _two_track_project()
    summary = move_segment(p, 1.0, 3.0, 2.0, defaults=load_defaults())
    assert summary["operation"] == "move_segment"


def test_move_by_text_no_source_match() -> None:
    p = _two_track_project()
    try:
        move_by_text(p, "missing", "hello", defaults=load_defaults())
    except ValueError as exc:
        assert "no source match" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_move_by_text_no_destination_match() -> None:
    p = _two_track_project()
    try:
        move_by_text(p, "hello", "missing", defaults=load_defaults())
    except ValueError as exc:
        assert "no destination match" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_split_clip_no_clip_at_time() -> None:
    p = _two_track_project()
    try:
        split_clip(p, "host", 10.0, defaults=load_defaults())
    except ValueError as exc:
        assert "no clip at timeline" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_split_clip_applies_micro_fades() -> None:
    p = _two_track_project()
    split_clip(p, "host", 5.0, defaults=load_defaults())
    host_clips = sorted(
        (c for c in p.clips if c.track_id == "host"),
        key=lambda c: c.timeline_start,
    )
    assert host_clips[0].fade_out_ms > 0
    assert host_clips[1].fade_in_ms > 0


def test_split_clip_keeps_the_other_joins_of_the_track() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=2.0, source_end=4.0, timeline_start=2.0),
        Clip(id="c", track_id="host", source_start=4.0, source_end=6.0, timeline_start=4.0),
        Clip(id="d", track_id="host", source_start=6.0, source_end=8.0, timeline_start=6.0),
    ]
    defaults = load_defaults()
    set_clip_join(p, "a", "b", ClipJoinMode.CROSSFADE, length_ms=90, defaults=defaults)
    set_clip_join(p, "b", "c", ClipJoinMode.CUT, defaults=defaults)
    before = {c.id: c.model_dump() for c in p.clips if c.id in {"a", "b", "c", "d"}}

    split_clip(p, "host", 7.0, defaults=defaults)

    after = {c.id: c for c in p.clips if c.track_id == "host"}
    for clip_id in ("a", "b", "c"):
        assert after[clip_id].model_dump() == before[clip_id], clip_id
    pieces = sorted(
        (c for c in after.values() if c.id not in before), key=lambda c: c.timeline_start
    )
    assert len(pieces) == 2
    assert pieces[0].join_in_mode == before["d"]["join_in_mode"]
    assert pieces[1].join_in_mode == ClipJoinMode.FADE


def test_list_clips_filtered_by_track() -> None:
    p = _two_track_project()
    data = list_clips(p, track_id="host", secret=bytes(32))
    assert data["clip_count"] == 1
    assert "host" in data["tracks"]
    assert "guest" not in data["tracks"]


def test_shorten_word_gaps_merges_overlapping_ranges() -> None:
    p = _two_track_project()
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="one", start=0.0, end=0.5),
                TranscriptWord(text="two", start=1.5, end=2.0),
                TranscriptWord(text="three", start=3.5, end=4.0),
            ],
        )
    ]
    summary = shorten_gaps(p, max_gap_sec=0.2, use_inaudible_opt=False)
    assert summary["operation"] == "shorten_word_gaps"


def test_fill_with_room_tone_leaves_a_longer_clip_under_a_short_one_alone() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(id=name, track_id="host", source_start=start, source_end=end, timeline_start=start)
        for name, start, end in (("long", 0.0, 5.0), ("over", 1.0, 2.0), ("last", 6.0, 7.0))
    ]
    with patch(
        "podcast_mcp.engines.room_tone_synth.room_tone_span",
        return_value=OwnQuietSample(Sample(5.0, 5.25, -70.0, None)),
    ):
        fill_with_room_tone(p, "host", defaults=load_defaults())
    fills = [c for c in p.clips if c.id not in {"long", "over", "last"}]
    assert min(c.timeline_start for c in fills) == pytest.approx(5.0)
    assert max(c.timeline_end for c in fills) == pytest.approx(6.0)


def test_fill_with_room_tone_single_clip() -> None:
    p = _two_track_project()
    summary = fill_with_room_tone(p, "host", defaults=load_defaults())
    assert summary["operation"] == "fill_with_room_tone"
    assert len([c for c in p.clips if c.track_id == "host"]) == 1


def test_fill_with_room_tone_missing_track() -> None:
    p = _two_track_project()
    p.timeline.tracks = [t for t in p.timeline.tracks if t.id != "host"]
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=4.0,
            source_end=6.0,
            timeline_start=3.0,
        ),
    ]
    with pytest.raises(ValueError, match="unknown track_id"):
        fill_with_room_tone(p, "host", defaults=load_defaults())


def test_fill_with_room_tone_no_media() -> None:
    p = _two_track_project()
    p.timeline.tracks[0].media = None
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=4.0,
            source_end=6.0,
            timeline_start=3.0,
        ),
    ]
    try:
        fill_with_room_tone(p, "host", defaults=load_defaults())
    except ValueError as exc:
        assert "has no media" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_fill_with_room_tone_skips_small_gap() -> None:
    p = _two_track_project()
    p.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=4.0,
            source_end=6.0,
            timeline_start=2.01,
        ),
    ]
    before = len(p.clips)
    fill_with_room_tone(p, "host", min_gap_sec=0.05, defaults=load_defaults())
    assert len([c for c in p.clips if c.track_id == "host"]) == before


def test_ripple_delete_median_fallback_when_inverted() -> None:
    p = _two_track_project()

    def fake_opt(_project, tid, start, end, force_enabled=None, **_kw):
        if tid == "host":
            return type("R", (), {"start": end, "end": start})()
        return type("R", (), {"start": start, "end": end})()

    with patch(
        "podcast_mcp.edits.timeline_ops.optimize_timeline_cut_range",
        side_effect=fake_opt,
    ):
        summary = ripple_cut(p, 2.0, 5.0)
    assert summary["operation"] == "ripple_delete"


def test_move_segment_insert_after_source() -> None:
    p = _two_track_project()
    summary = move_segment(p, 1.0, 2.0, 8.0, defaults=load_defaults())
    assert summary["operation"] == "move_segment"


def test_insert_room_tone_pad_falls_back_without_bed() -> None:
    from podcast_mcp.edits.timeline_ops import insert_room_tone_pad
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id

    p = _two_track_project()
    p.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=1.0, source_end=2.0, timeline_start=1.0),
    ]
    insert_room_tone_pad(p, 1.0, 0.2, defaults=load_defaults())
    pads = [
        c for c in p.clips if c.track_id == "host" and c.source_id == room_tone_source_id("host")
    ]
    assert pads == []


def _pending_decisions() -> list[EditDecision]:
    base = {"track_id": "host", "timebase": "timeline", "applied": False}
    return [
        EditDecision(id="before", type=EditDecisionType.MUTE, start=1.0, end=2.0, **base),
        EditDecision(id="after", type=EditDecisionType.MUTE, start=6.0, end=7.0, **base),
        EditDecision(id="split", type=EditDecisionType.SPLIT, start=8.0, end=8.0, **base),
        EditDecision(
            id="source", track_id="host", type=EditDecisionType.REMOVE, start=6.0, end=7.0
        ),
    ]


def test_insert_gap_leaves_edit_decisions_where_they_are() -> None:
    p = _two_track_project()
    p.editorial.edit_decisions = _pending_decisions()
    before = [e.model_dump() for e in p.editorial.edit_decisions]
    insert_gap(p, 3.0, 1.0, defaults=load_defaults())
    assert [e.model_dump() for e in p.editorial.edit_decisions] == before


def test_move_segment_remaps_comments_and_chapters_and_leaves_edit_decisions() -> None:
    p = _two_track_project()
    for comment_id, start in (("a", 1.0), ("b", 5.0), ("c", 8.0)):
        add_comment(
            p,
            body=comment_id,
            author="a",
            timeline_start=start,
            timeline_end=start + 0.5,
            context=CommentContext(
                timeline_spans=[RangeInterval(start=start, end=start + 0.5)], comment_id=comment_id
            ),
        )
    p.editorial.chapters = [
        ChapterMarker(time=1.0, title="one"),
        ChapterMarker(time=8.0, title="two"),
    ]
    p.editorial.edit_decisions = _pending_decisions()
    before = [e.model_dump() for e in p.editorial.edit_decisions]
    move_segment(p, 2.0, 4.0, 6.0, defaults=load_defaults())
    assert [(c.id, c.timeline_start, c.timeline_end) for c in p.comments] == [
        ("a", 1.0, 1.5),
        ("b", 3.0, 3.5),
        ("c", 8.0, 8.5),
    ]
    assert [(ch.title, ch.time) for ch in p.editorial.chapters] == [("one", 1.0), ("two", 8.0)]
    assert [e.model_dump() for e in p.editorial.edit_decisions] == before


def test_plan_ripple_delete_shares_single_frozen_session_timeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.edits import timeline_ops

    p = _two_track_project()
    created: list[bool] = []
    real_st = timeline_ops.SessionTimeline

    def counted(project: EpisodeProject, *, frozen: bool = False) -> SessionTimeline:
        created.append(frozen)
        return real_st(project, frozen=frozen)

    monkeypatch.setattr(timeline_ops, "SessionTimeline", counted)
    removal = plan_ripple_delete(p, 2.0, 3.0, use_inaudible_opt=False, defaults=load_defaults())
    assert created == [True]
    assert removal.spans == ((2.0, 3.0),)


def test_seam_source_clocks_over_clips_unsorted_and_sorted_parity() -> None:
    from podcast_mcp.engines.session_timeline_clips import seam_source_clocks_over_clips

    clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=4.0, source_end=8.0, timeline_start=4.0),
        Clip(id="c3", track_id="host", source_start=8.0, source_end=12.0, timeline_start=8.0),
    ]
    unsorted = [clips[2], clips[0], clips[1]]
    assert seam_source_clocks_over_clips(clips, 3.5, 5.5) == (3.5, 5.5)
    assert seam_source_clocks_over_clips(unsorted, 3.5, 5.5) == (3.5, 5.5)
    assert seam_source_clocks_over_clips(clips, 12.5, 13.0) is None

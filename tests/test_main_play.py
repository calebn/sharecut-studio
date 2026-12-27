"""Edits, searches and clip ideas on an episode that plays a part twice (a teaser up front)."""

from __future__ import annotations

import pytest

from podcast_mcp.clips.social import propose_social_clips
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import inaudible_cuts
from podcast_mcp.edits.inaudible_cuts import OptimizedCutRange
from podcast_mcp.edits.timeline_ops import (
    duplicate_segment,
    insert_gap,
    move_by_text,
    move_segment,
    plan_ripple_delete,
    plan_ripple_delete_text,
)
from podcast_mcp.edits.transcript_search import combined_transcript_dict, search_transcript
from podcast_mcp.engines.lane_words import lane_transcripts, word_timeline_window
from podcast_mcp.engines.main_play import main_line, main_play, source_span_timeline_bounds
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.editorial import AppliedEditRecord, ReinsertClips, TrackSeam
from transcript_word_helpers import map_seated as map_transcript_utterances_to_timeline

TEASER = "never tell the bank about it"


@pytest.fixture
def project(tmp_path) -> EpisodeProject:
    """600 s of one voice: a sentence at 10 s, the teaser at 400 s and an ending at 500 s."""
    p = EpisodeProject.create("teaser", str(tmp_path))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=600.0),
        )
    ]
    p.timeline.clips = [
        Clip(id="c", track_id="host", source_start=0.0, source_end=600.0, timeline_start=0.0)
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=text, start=at + n / 2, end=at + n / 2 + 0.4)
                for at, line in (
                    (10.0, "welcome to the show"),
                    (400.0, TEASER),
                    (500.0, "thanks for listening"),
                )
                for n, text in enumerate(line.split())
            ],
        )
    ]
    return p


def _play(p: EpisodeProject, start: float, end: float) -> tuple[float, float] | None:
    found = main_play(SessionTimeline(p), "host", start, end)
    return None if found is None else (round(found[0], 6), round(found[1], 6))


def test_a_span_that_plays_twice_is_bounded_by_one_play(project):
    duplicate_segment(project, 399.0, 404.0, 0.0, defaults=load_defaults())
    assert _play(project, 400.0, 402.9) == (1.0, 3.9)


def test_the_play_with_most_of_the_span_wins(project):
    duplicate_segment(project, 400.0, 401.0, 0.0, defaults=load_defaults())
    assert _play(project, 400.0, 402.9) == (401.0, 403.9)


def test_the_pieces_of_a_play_count_together(project):
    """A gap leaves the original in pieces of 1 s and 0.9 s against a copy of 1.5 s."""
    duplicate_segment(project, 401.0, 402.5, 0.0, defaults=load_defaults())
    insert_gap(project, 403.5, 2.0, defaults=load_defaults())
    assert _play(project, 401.0, 402.9) == (402.5, 406.4)


def test_gaps_and_cuts_inside_a_span_stay_in_its_bounds(project):
    insert_gap(project, 401.0, 2.0, defaults=load_defaults())
    assert _play(project, 400.0, 402.9) == (400.0, 404.9)
    assert _play(project, 700.0, 701.0) is None


def test_a_span_split_by_a_move_is_bounded_by_its_larger_part(project):
    move_segment(project, 402.0, 404.0, 0.0, defaults=load_defaults())
    assert _play(project, 400.0, 402.9) == (402.0, 404.0)


@pytest.mark.parametrize(
    ("moved", "to", "kept"),
    [((400.0, 401.0), 0.0, (401.0, 402.9)), ((402.0, 403.0), 500.0, (400.0, 402.0))],
    ids=["its start opens the show", "its end plays later"],
)
def test_a_line_torn_apart_by_a_move_is_bounded_by_its_larger_part(project, moved, to, kept):
    """The source still runs forwards here; what plays in between tells the parts apart."""
    move_segment(project, *moved, to, defaults=load_defaults())
    assert _play(project, 400.0, 402.9) == kept


def test_source_span_bounds_use_the_fallback_for_a_span_cut_away(project):
    timeline = SessionTimeline(project)
    assert source_span_timeline_bounds(timeline, "host", 400.0, 401.0) == (400.0, 401.0)
    assert source_span_timeline_bounds(timeline, "host", 700.0, 701.0) == (None, None)
    fallback = source_span_timeline_bounds(timeline, "host", 700.0, 701.0, default=(700.0, 701.0))
    assert fallback == (700.0, 701.0)


def _pieces(project, *pieces) -> None:
    """Lay these source spans of the recording end to end from 0."""
    at, clips = 0.0, []
    for n, (start, end) in enumerate(pieces):
        clips.append(
            Clip(id=f"c{n}", track_id="host", source_start=start, source_end=end, timeline_start=at)
        )
        at += end - start
    project.timeline.clips = clips


@pytest.mark.parametrize("pad", [(400.9, 401.0), (402.95, 403.35), (30.0, 30.4)])
def test_a_room_tone_pad_belongs_to_the_sentence_around_it(project, pad):
    """The pad's quiet comes from inside the sentence, its end or another part of the take."""
    _pieces(project, (390.0, 401.0), pad, (401.5, 410.0))
    assert _play(project, 400.0, 402.9) == (10.0, round(11.0 + pad[1] - pad[0] + 1.4, 6))


@pytest.mark.parametrize(("suppressed", "bounds"), [(False, (11.4, 12.8)), (True, (10.0, 12.8))])
def test_one_short_foreign_word_tells_two_places_apart(project, suppressed, bounds):
    """The last word of the welcome plays inside the teaser. A word that isn't kept is air."""
    _pieces(project, (390.0, 400.95), (11.45, 11.9), (401.0, 410.0))
    project.transcripts[0].words[3].suppressed = suppressed
    assert _play(project, 400.0, 402.4) == bounds


def test_two_copies_back_to_back_are_two_places(project):
    _pieces(project, (400.0, 403.0), (400.0, 403.0), (403.0, 410.0))
    assert _play(project, 400.0, 402.9) == (0.0, 2.9)


def test_a_rounding_error_at_a_cut_does_not_split_a_sentence(project):
    _pieces(project, (390.0, 401.0), (400.999, 410.0))
    assert _play(project, 400.0, 402.9) == (10.0, 12.901)


def test_a_retake_inside_a_sentence_belongs_to_it(project):
    """Its own recording: a delete of the sentence takes the retake along."""
    _pieces(project, (390.0, 401.0), (2.0, 5.0), (401.5, 410.0))
    project.timeline.clips[1].source_id = "take-b"
    found = main_play(SessionTimeline(project), "host", 400.0, 402.9, source_ids={None})
    assert found == pytest.approx((10.0, 15.4))


def test_a_long_room_tone_bed_belongs_to_the_sentence_around_it(project):
    project.sources = [SourceRecording(id="room-tone-host", path="raw/host.wav", duration_sec=5.0)]
    _pieces(project, (390.0, 401.0), (0.0, 3.0), (401.0, 410.0))
    project.timeline.clips[1].source_id = "room-tone-host"
    assert _play(project, 400.0, 402.9) == (10.0, 15.9)


def test_a_long_logged_room_tone_fill_belongs_to_the_sentence_around_it(project):
    _pieces(project, (390.0, 401.0), (30.0, 33.0), (401.0, 410.0))
    assert _play(project, 400.0, 402.9) == (14.0, 15.9)
    sample = {"track_id": "host", "source_id": None, "source_start": 30.0, "source_end": 33.0}
    project.editorial.edit_log.append(
        AppliedEditRecord(
            id="fill",
            applied_at="2026-12-24T00:00:00Z",
            operation="fill_with_room_tone",
            params={"pad_samples": [sample]},
        )
    )
    assert _play(project, 400.0, 402.9) == (10.0, 15.9)


def test_deleting_a_line_whose_start_opens_the_show_leaves_what_plays_between(project):
    duplicate_segment(project, 400.0, 401.0, 0.0, defaults=load_defaults())
    ((start, end),) = plan_ripple_delete_text(project, TEASER, defaults=load_defaults()).spans
    assert (start, end) == pytest.approx((401.0, 403.9), abs=0.2)


@pytest.mark.parametrize(("start", "end"), [(406.0, 407.0), (1.5, 3.0), (300.0, 320.0)])
def test_a_delete_removes_the_part_it_was_given_not_its_copy(project, start, end):
    """The quiet spot chosen for an edge is looked up near that edge, not in the other play."""
    duplicate_segment(project, 399.0, 404.0, 0.0, defaults=load_defaults())
    removal = plan_ripple_delete(
        project, start, end, use_inaudible_opt=True, defaults=load_defaults()
    )
    assert removal.spans[0] == pytest.approx((start, end), abs=0.2)


def _quiet_spot(monkeypatch, start_shift: float, end_shift: float) -> None:
    """Choose an edge this far from the asked one, as the search for quiet audio would."""

    def choose(_project, _track_id, start, end, **_kwargs) -> OptimizedCutRange:
        return OptimizedCutRange(
            start + start_shift, end + end_shift, "waveform_only", 0.0, 0.0, 1.0, {}
        )

    monkeypatch.setattr(inaudible_cuts, "optimize_source_cut_range", choose)


@pytest.mark.parametrize(("start", "end"), [(406.0, 407.0), (1.5, 3.0)])
def test_an_edge_moves_to_its_quiet_spot_in_the_same_play(project, monkeypatch, start, end):
    duplicate_segment(project, 399.0, 404.0, 0.0, defaults=load_defaults())
    _quiet_spot(monkeypatch, -0.05, 0.3)
    removal = plan_ripple_delete(project, start, end, defaults=load_defaults())
    assert removal.spans[0] == pytest.approx((start - 0.05, end + 0.3))


def test_an_edge_stays_when_its_quiet_spot_plays_only_somewhere_else(project, monkeypatch):
    """The second after 401 opens the show, so the end at 402 has no quiet spot beside it."""
    move_segment(project, 401.0, 402.0, 0.0, defaults=load_defaults())
    _quiet_spot(monkeypatch, -0.05, 0.3)
    removal = plan_ripple_delete(project, 400.0, 401.9, defaults=load_defaults())
    assert removal.spans[0] == pytest.approx((399.95, 401.9))


def test_a_short_range_whose_edges_would_cross_stays_as_asked(project, monkeypatch):
    move_segment(project, 401.0, 402.0, 0.0, defaults=load_defaults())
    _quiet_spot(monkeypatch, 0.04, 0.06)
    removal = plan_ripple_delete(project, 401.95, 401.98, defaults=load_defaults())
    assert removal.spans[0] == pytest.approx((401.95, 401.98))


def test_a_copied_word_is_measured_where_it_plays(project):
    duplicate_segment(project, 399.0, 404.0, 0.0, defaults=load_defaults())
    (lane,) = lane_transcripts(project, "host")
    window = word_timeline_window(SessionTimeline(project), lane, 400.0, 400.4)
    assert window == pytest.approx((1.0, 1.4))


def test_moving_a_repeated_line_moves_one_play(project):
    duplicate_segment(project, 399.0, 404.0, 0.0, defaults=load_defaults())
    result = move_by_text(project, TEASER, "listening", defaults=load_defaults())
    assert result["source_end"] - result["source_start"] == pytest.approx(2.9)


def test_a_search_hit_and_a_clip_idea_never_span_two_plays(project):
    duplicate_segment(project, 399.0, 404.0, 0.0, defaults=load_defaults())
    defaults = load_defaults()
    for match in search_transcript(project, TEASER, defaults=defaults):
        assert match.timeline_end - match.timeline_start == pytest.approx(2.9)
    for clip in propose_social_clips(project, defaults=defaults):
        assert clip.end - clip.start < 5


def test_the_script_reads_a_copied_line_where_the_words_around_it_play(project):
    """A click on a word of the body plays the body, not the teaser at the start."""
    before = _script(project)
    duplicate_segment(project, 399.0, 404.0, 0.0, defaults=load_defaults())
    assert _script(project) == [
        (round(start + 5.0, 3), round(end + 5.0, 3), [round(at + 5.0, 3) for at in words])
        for start, end, words in before
    ]


def test_the_script_reads_a_line_that_plays_only_in_the_teaser_there(project):
    _pieces(project, (400.0, 403.0), (0.0, 390.0), (500.0, 510.0))
    assert _script(project)[1] == (0.0, 2.9, [0.0, 0.5, 1.0, 1.5, 2.0, 2.5])


def test_the_script_row_of_a_line_torn_apart_starts_in_the_main_line(project):
    move_segment(project, 400.0, 401.0, 0.0, defaults=load_defaults())
    assert _script(project)[1] == (401.0, 402.9, [0.0, 0.5, 401.0, 401.5, 402.0, 402.5])


def test_a_second_take_without_a_transcript_leaves_the_script_alone(project):
    """The longer take counts its own seconds: it says nothing about where these words play."""
    before = [(start, words) for start, _, words in _script(project)]
    project.sources = [SourceRecording(id="take-b", path="raw/b.wav", duration_sec=1200.0)]
    project.timeline.clips.append(
        Clip(
            id="b",
            track_id="host",
            source_id="take-b",
            source_start=0.0,
            source_end=1200.0,
            timeline_start=600.0,
        )
    )
    assert [(start, words) for start, _, words in _script(project)] == before


def _script(project) -> list[tuple[float, float, list[float]]]:
    view = map_transcript_utterances_to_timeline(project, combined_transcript_dict(project))
    return [
        (
            round(row["timeline_start"], 3),
            round(row["timeline_end"], 3),
            [round(word["timeline_start"], 3) for word in row["words"]],
        )
        for row in view["utterances"]
    ]


@pytest.mark.parametrize(
    ("pieces", "kept"),
    [
        ([(0.0, 5.0), (5.0, 9.0)], None),
        ([(3.0, 4.0), (0.0, 9.0)], [(0.0, 9.0)]),
        ([(5.0, 9.0), (0.0, 5.0)], [(0.0, 5.0)]),
        ([(0.0, 2.0), (6.0, 9.0), (2.0, 4.0), (4.0, 6.0)], [(0.0, 2.0), (2.0, 4.0), (4.0, 6.0)]),
        ([(0.0, 3.0), (0.0, 3.0), (3.0, 5.0)], [(0.0, 3.0), (3.0, 5.0)]),
    ],
)
def test_the_main_line_is_the_longest_part_that_plays_forwards(project, pieces, kept):
    _pieces(project, *pieces)
    line = main_line(SessionTimeline(project), "host", source_ids={None})
    found = line and [(clip.source_start, clip.source_end) for clip in line.project.clips]
    assert found == kept


def test_a_passage_put_back_after_a_cut_stays_whole_beside_a_short_repeat(project):
    _pieces(project, (0.0, 3.0), (3.0, 5.0), (3.5, 4.5), (5.0, 9.0))
    _log_cut(project, 3.0, 5.0)
    line = main_line(SessionTimeline(project), "host", source_ids={None})
    assert [(clip.source_start, clip.source_end) for clip in line.project.clips] == [
        (0.0, 3.0),
        (3.0, 5.0),
        (5.0, 9.0),
    ]


def _log_cut(project, start: float, end: float) -> None:
    gone = Clip(id="x", track_id="host", source_start=start, source_end=end, timeline_start=0.0)
    seam = TrackSeam(track_id="host", removed=[gone])
    project.editorial.edit_log.append(
        AppliedEditRecord(
            id="cut",
            applied_at="2026-01-01T00:00:00Z",
            operation="ripple_delete",
            inverse=ReinsertClips(duration_sec=end - start, tracks=[seam]),
        )
    )


@pytest.mark.parametrize(
    ("start", "cut_from", "cut_to", "end"),
    [
        (3.0, 3.5, 4.5, 5.0),
        (2.5145, 3.7179375, 4.745625, 5.2328125),
        (164.202, 427.0667, 1940.9693, 2023.9551),
    ],
)
def test_a_cut_does_not_make_a_copy_the_main_line(project, start, cut_from, cut_to, end):
    """The passage loses a second and its copy keeps it: the passage is still the episode's."""
    kept = [(0.0, start), (start, cut_from), (cut_to, end), (end, end + 500.0)]
    _pieces(project, *kept[:3], (start, end), kept[3])
    _log_cut(project, cut_from, cut_to)
    line = main_line(SessionTimeline(project), "host", source_ids={None})
    assert [(clip.source_start, clip.source_end) for clip in line.project.clips] == kept

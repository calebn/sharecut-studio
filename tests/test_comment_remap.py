"""Unit + integration tests for timeline comment/chapter remap on ripple."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.comment_remap import (
    chapter_fates_for_cut,
    remap_chapters_for_cut,
    remap_comments_for_cut,
)
from podcast_mcp.edits.interval_remap import remap_interval_for_cut
from podcast_mcp.edits.timeline_ops import (
    copy_segment,
    duplicate_segment,
    move_segment,
    paste_segment,
)
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EditMode,
    EpisodeProject,
    MediaAsset,
    TimelineComment,
    Track,
    TrackRole,
)
from podcast_mcp.models.comment_anchors import CommentSourceAnchor, CommentTimeMention
from ripple_helpers import ripple_cut, ripple_cut_spans, trim


def test_remap_before_unchanged():
    r = remap_interval_for_cut(1.0, 2.0, 5.0, 7.0)
    assert r is not None
    assert r.start == 1.0 and r.end == 2.0


def test_remap_after_shifts():
    r = remap_interval_for_cut(10.0, 12.0, 5.0, 7.0)
    assert r is not None
    assert r.start == 8.0 and r.end == 10.0


def test_remap_instant_after_shifts():
    r = remap_interval_for_cut(10.0, None, 5.0, 7.0)
    assert r is not None
    assert r.start == 8.0 and r.end is None


def test_remap_fully_inside_dropped():
    assert remap_interval_for_cut(5.5, 6.5, 5.0, 7.0) is None
    assert remap_interval_for_cut(6.0, None, 5.0, 7.0) is None


def test_remap_overlap_prefix_kept():
    r = remap_interval_for_cut(4.0, 6.0, 5.0, 7.0)
    assert r is not None
    assert r.start == 4.0 and r.end == 5.0


def test_remap_overlap_suffix_shifted():
    r = remap_interval_for_cut(6.0, 9.0, 5.0, 7.0)
    assert r is not None
    assert r.start == 5.0 and r.end == 7.0


def test_remap_span_covering_cut():
    r = remap_interval_for_cut(4.0, 10.0, 5.0, 7.0)
    assert r is not None
    assert r.start == 4.0 and r.end == 8.0


def test_remap_comments_and_chapters_lists():
    comments = [
        TimelineComment(
            id="a",
            body="before",
            author="x",
            created_at="t",
            timeline_start=1.0,
            timeline_end=2.0,
        ),
        TimelineComment(
            id="b",
            body="inside",
            author="x",
            created_at="t",
            timeline_start=5.5,
            timeline_end=6.0,
        ),
        TimelineComment(
            id="c",
            body="after",
            author="x",
            created_at="t",
            timeline_start=10.0,
            timeline_end=None,
        ),
    ]
    out = remap_comments_for_cut(comments, 5.0, 7.0)
    assert [c.id for c in out] == ["a", "b", "c"]
    assert (out[1].timeline_start, out[1].timeline_end, out[1].audio_removed) == (5.0, None, True)
    assert out[2].timeline_start == 8.0

    chapters = [
        ChapterMarker(time=1.0, title="Intro"),
        ChapterMarker(time=6.0, title="Gone"),
        ChapterMarker(time=12.0, title="Outro"),
    ]
    ch_out = remap_chapters_for_cut(chapters, 5.0, 7.0)
    assert [c.title for c in ch_out] == ["Intro", "Outro"]
    assert ch_out[1].time == 10.0


def _project_with_anchors() -> EpisodeProject:
    p = EpisodeProject.create("remap_int", "/tmp/remap_ws")
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        ),
    ]
    p.timeline.clips.append(
        Clip(
            id="full_host",
            track_id="host",
            source_start=0.0,
            source_end=20.0,
            timeline_start=0.0,
        )
    )
    p.review.comments = [
        TimelineComment(
            id="before",
            body="b",
            author="a",
            created_at="t",
            timeline_start=1.0,
            timeline_end=2.0,
        ),
        TimelineComment(
            id="after",
            body="a",
            author="a",
            created_at="t",
            timeline_start=12.0,
            timeline_end=14.0,
        ),
        TimelineComment(
            id="inside",
            body="i",
            author="a",
            created_at="t",
            timeline_start=6.0,
            timeline_end=7.0,
        ),
    ]
    p.editorial.chapters = [
        ChapterMarker(time=1.5, title="A"),
        ChapterMarker(time=15.0, title="B"),
    ]
    return p


def test_ripple_delete_remaps_comments_and_chapters():
    p = _project_with_anchors()
    ripple_cut(p, 5.0, 8.0, use_inaudible_opt=False)
    ids = {c.id: c.audio_removed for c in p.review.comments}
    assert ids == {"before": False, "inside": True, "after": False}
    after = next(c for c in p.review.comments if c.id == "after")
    assert after.timeline_start == 9.0
    assert after.timeline_end == 11.0
    assert [c.title for c in p.editorial.chapters] == ["A", "B"]
    assert p.editorial.chapters[1].time == 12.0


def test_multi_span_ripple_cut_remaps_right_to_left():
    p = _project_with_anchors()
    # Two cuts on original timeline: [3,4) and [10,11)
    ripple_cut_spans(p, [(3.0, 4.0), (10.0, 11.0)], use_inaudible_opt=False)
    after = next(c for c in p.review.comments if c.id == "after")
    # after was [12,14); remove 1s at 10 then 1s at 3 → shift by 2
    assert after.timeline_start == 10.0
    assert after.timeline_end == 12.0
    assert p.editorial.chapters[1].time == 13.0


@pytest.mark.parametrize(
    ("before", "after", "dropped"),
    [
        pytest.param([10.2, 10.7], [10.2, 10.5], set(), id="legacy-squeezed"),
        pytest.param([10.0, 30.1], [10.0, 10.7], {0}, id="squeeze-keeps-later"),
        pytest.param([10.9, 11.4], [10.4, 10.9], set(), id="shift-keeps-both"),
        pytest.param([10.9, 11.4], [10.4, 10.9 - 5e-7], set(), id="within-tolerance"),
        pytest.param([10.9, 11.4], [10.4, 10.9 - 2e-6], {0}, id="past-tolerance"),
        pytest.param([5.0, 8.0], [5.0, 5.0], {0}, id="tie-on-after-by-before"),
        pytest.param([5.0, 9.0, 9.0], [5.0, 5.0, 5.0], {0, 1}, id="tie-by-index"),
        pytest.param([10.0, 20.0, 30.1], [10.0, None, 10.7], {0}, id="none-ignored"),
        pytest.param([10.0, 30.0], [10.0, 10.95], set(), id="10.95-prints-11"),
        pytest.param([10.0, 30.0], [10.0, 10.94], {0}, id="10.94-prints-10"),
        pytest.param([5.1, 5.6, 30.2], [5.1, 5.6, 5.9], {0, 1}, id="newcomer-in-legacy"),
        pytest.param([10.0, 30.1, 30.5], [10.0, 10.4, 10.8], {0, 1}, id="three-keep-latest"),
        pytest.param([30.1, 10.0], [10.7, 10.0], {1}, id="unsorted-squeeze-keeps-later"),
        pytest.param([30.5, 10.0, 30.1], [10.8, 10.0, 10.4], {1, 2}, id="unsorted-three"),
    ],
)
def test_collapse_shared_seconds_table(before, after, dropped):
    chapters = [ChapterMarker(time=t, title=f"c{i}") for i, t in enumerate(before)]
    assert collapse_shared_seconds(chapters, after) == dropped


def test_chapter_fates_match_the_remap():
    chapters = [
        ChapterMarker(time=t, title=f"c{t:g}") for t in (0.0, 4.9, 5.0, 6.0, 7.0, 7.4, 12.0)
    ]
    fates = chapter_fates_for_cut(chapters, 5.0, 7.0, collapse=False)
    assert fates == [0.0, 4.9, 5.0, None, 5.0, pytest.approx(5.4), 10.0]
    kept = remap_chapters_for_cut(chapters, 5.0, 7.0, collapse=False)
    assert [(c.time, c.title) for c in kept] == [
        (t, c.title) for c, t in zip(chapters, fates, strict=True) if t is not None
    ]
    collapsed = chapter_fates_for_cut(chapters, 5.0, 7.0)
    assert collapsed == [0.0, 4.9, None, None, None, pytest.approx(5.4), 10.0]


def test_remap_chapters_for_cut_collapses_a_squeezed_pair():
    chapters = [ChapterMarker(time=10.0, title="A"), ChapterMarker(time=30.1, title="B")]
    kept = remap_chapters_for_cut(chapters, 10.6, 30.0)
    assert [(c.time, c.title) for c in kept] == [(pytest.approx(10.7), "B")]
    both = remap_chapters_for_cut(chapters, 10.6, 30.0, collapse=False)
    assert [c.title for c in both] == ["A", "B"]


def _anchored_project(clips: list[tuple[float, float, float]]) -> EpisodeProject:
    """Two 60 s tracks with the same clips, chapters at 0, 10, 20 and 30, and a note at 25."""
    p = EpisodeProject.create("anchors", "/tmp/anchors")
    p.timeline.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=60.0),
        )
        for tid in ("host", "guest")
    ]
    p.timeline.clips = [
        Clip(
            id=f"{tid}-{index}",
            track_id=tid,
            source_start=start,
            source_end=end,
            timeline_start=at,
        )
        for tid in ("host", "guest")
        for index, (start, end, at) in enumerate(clips)
    ]
    p.editorial.chapters = [
        ChapterMarker(time=float(at), title=f"at {at}") for at in (0, 10, 20, 30)
    ]
    p.review.comments = [
        TimelineComment(
            id="note",
            created_at="2026-01-01T00:00:00Z",
            author="a",
            body="n",
            timeline_start=25.0,
            timeline_end=26.0,
        )
    ]
    return p


def _times(p: EpisodeProject) -> tuple[list[tuple[str, float]], tuple[float, float | None]]:
    note = p.review.comments[0]
    chapters = [(ch.title, round(ch.time, 6)) for ch in p.editorial.chapters]
    return chapters, (note.timeline_start, note.timeline_end)


WHOLE = [(0.0, 60.0, 0.0)]


@pytest.mark.parametrize("how", ["duplicate", "paste"])
def test_a_copy_that_opens_time_moves_later_chapters_and_comments(how):
    p = _anchored_project(WHOLE)
    if how == "duplicate":
        duplicate_segment(p, 2.0, 5.0, 20.0, defaults=load_defaults())
    else:
        paste_segment(
            p,
            20.0,
            3.0,
            copy_segment(p, 2.0, 5.0)["extracts"],
            mode=EditMode.RIPPLE,
            defaults=load_defaults(),
        )
    chapters, note = _times(p)
    assert chapters == [("at 0", 0.0), ("at 10", 10.0), ("at 20", 23.0), ("at 30", 33.0)]
    assert note == (28.0, 29.0)


def test_a_paste_over_moves_no_chapter():
    p = _anchored_project(WHOLE)
    before = _times(p)
    extracts = copy_segment(p, 2.0, 5.0)["extracts"]
    paste_segment(p, 20.0, 3.0, extracts, mode=EditMode.GAP, defaults=load_defaults())
    assert _times(p) == before


@pytest.mark.parametrize(
    ("clip", "edge", "source_sec", "shifts"),
    [
        ("host-0", "out", 17.0, (0.0, 10.0, 22.0, 32.0)),
        ("host-1", "in", 18.0, (0.0, 10.0, 22.0, 32.0)),
        ("host-0", "in", 3.0, (0.0, 12.0, 22.0, 32.0)),
    ],
)
def test_a_trim_that_adds_time_moves_what_follows_and_keeps_the_first_chapter(
    clip, edge, source_sec, shifts
):
    p = _anchored_project([(5.0, 15.0, 0.0), (20.0, 60.0, 10.0)])
    p.editorial.chapters[1].time = 9.0
    trim(p, clip, edge, source_sec, EditMode.RIPPLE)
    chapters, note = _times(p)
    expected = [shifts[0], shifts[1] - 1.0, *shifts[2:]]
    assert [at for _, at in chapters] == expected
    assert note == (27.0, 28.0)


@pytest.mark.parametrize(
    ("to", "chapters", "note"),
    [
        (
            35.0,
            [("at 0", 0.0), ("at 30", 10.0), ("at 10", 15.0), ("at 20", 25.0)],
            (30.0, 31.0),
        ),
        (5.0, [("at 0", 0.0), ("at 10", 5.0), ("at 20", 15.0), ("at 30", 30.0)], (20.0, 21.0)),
        (15.0, [("at 0", 0.0), ("at 10", 10.0), ("at 20", 20.0), ("at 30", 30.0)], (25.0, 26.0)),
    ],
)
def test_a_moved_part_takes_its_chapters_and_comments_along(to, chapters, note):
    p = _anchored_project(WHOLE)
    move_segment(p, 10.0, 30.0, to, defaults=load_defaults())
    assert _times(p) == (chapters, note)


def test_a_moved_part_keeps_chapters_that_share_a_second_only_in_between():
    p = _anchored_project(WHOLE)
    p.editorial.chapters = [
        ChapterMarker(time=at, title=title) for at, title in ((20.2, "stays"), (30.1, "next"))
    ]
    move_segment(p, 20.5, 30.0, 5.0, defaults=load_defaults())
    assert _times(p)[0] == [("stays", 29.7), ("next", 30.1)]


def test_a_moved_part_that_squeezes_two_chapters_into_one_second_keeps_the_later():
    p = _anchored_project(WHOLE)
    p.editorial.chapters = [
        ChapterMarker(time=at, title=title) for at, title in ((5.0, "first"), (20.1, "moved"))
    ]
    move_segment(p, 20.0, 30.0, 5.3, defaults=load_defaults())
    assert _times(p)[0] == [("moved", 5.4)]


def test_a_moved_part_takes_a_note_at_a_cut_and_the_times_a_note_mentions():
    p = _anchored_project(WHOLE)
    note = p.review.comments[0]
    anchor = CommentSourceAnchor(
        track_id="host", source_id=None, source_start=200.0, source_end=201.0
    )
    mention = CommentTimeMention(char_start=0, char_end=4, original_text="0:12", timeline_sec=12.0)
    p.review.comments = [
        note.model_copy(update={"body": "0:12", "time_mentions": [mention]}),
        note.model_copy(
            update={
                "id": "pinned",
                "timeline_start": 20.0,
                "timeline_end": None,
                "audio_removed": True,
                "source_anchors": [anchor],
            }
        ),
        note.model_copy(update={"id": "long", "timeline_start": 28.0, "timeline_end": 33.0}),
    ]
    move_segment(p, 10.0, 30.0, 35.0, defaults=load_defaults())
    note, pinned, long = p.review.comments
    assert [m.timeline_sec for m in note.time_mentions] == [17.0]
    assert (pinned.timeline_start, pinned.timeline_end) == (25.0, None)
    assert (long.timeline_start, long.timeline_end) == (10.0, 13.0)


def test_a_gap_trim_that_drags_an_edge_out_moves_no_chapter():
    p = _anchored_project([(5.0, 15.0, 0.0), (20.0, 60.0, 14.0)])
    before = _times(p)
    trim(p, "host-0", "out", 17.0, EditMode.GAP)
    assert _times(p) == before

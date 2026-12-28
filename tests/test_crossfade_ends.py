"""A crossfade's length does not play as a fade to silence once one side of it is gone (#1449)."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.join_modes import fade_joins, set_clip_join
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, ripple_remove_clips
from podcast_mcp.edits.session_gap import close_session_gap, open_session_gap
from podcast_mcp.edits.timeline_ops import (
    _write_ripple_delete,
    copy_segment,
    duplicate_segment,
    insert_gap,
    move_segment,
    paste_segment,
)
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    punch_timeline_range_from_clips,
    set_track_clips,
)
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EditMode,
    EpisodeProject,
    FadeCurve,
    MediaAsset,
    Track,
)

DEFAULTS = load_defaults()
SHORT = 10
FADE = ClipJoinMode.FADE


@pytest.fixture
def show(tmp_path: Path) -> EpisodeProject:
    """The host's 0-10 and 13-30 s, one second blended into the other at 10."""
    project = EpisodeProject.create("blend", str(tmp_path))
    project.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=40.0))
    ]
    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=10, timeline_start=0),
        Clip(id="b", track_id="host", source_start=13, source_end=30, timeline_start=10),
    ]
    set_clip_join(project, "a", "b", "crossfade", length_ms=1000, defaults=DEFAULTS)
    return project


def _lane(project: EpisodeProject) -> list[tuple[float, int, int, str]]:
    clips = sorted(project.clips, key=lambda c: c.timeline_start)
    return [(c.timeline_start, c.fade_in_ms, c.fade_out_ms, c.join_in_mode.value) for c in clips]


def _cut(project: EpisodeProject, start: float, end: float) -> None:
    removal = RippleRemoval.of([TrackExtent("host", start, end)])
    _write_ripple_delete(project, removal, defaults=DEFAULTS)


def _restore(project: EpisodeProject) -> None:
    [record] = project.editorial.edit_log
    plans, conflicts = plan_restores(project, [record.id], defaults=DEFAULTS)
    assert conflicts == []
    apply_restores(project, plans, defaults=DEFAULTS)


def test_a_crossfade_made_a_fade_gets_the_short_fade(show: EpisodeProject) -> None:
    set_clip_join(show, "a", "b", "fade", defaults=DEFAULTS)

    assert _lane(show) == [(0, 0, SHORT, "fade"), (10, SHORT, 0, "fade")]


def test_a_drawn_fade_stays_when_the_join_is_made_a_fade(show: EpisodeProject) -> None:
    a, b = show.clips
    a.fade_out_ms, b.fade_in_ms, b.join_in_mode = 700, 300, ClipJoinMode.CUT

    set_clip_join(show, "a", "b", "fade", defaults=DEFAULTS)

    assert _lane(show) == [(0, 0, 700, "fade"), (10, 300, 0, "fade")]


def test_fade_joins_does_not_keep_the_length_of_a_crossfade(show: EpisodeProject) -> None:
    report = fade_joins(show, fade_ms=20, defaults=DEFAULTS)

    assert report["kept_longer_joins"] == 0
    assert _lane(show) == [(0, 0, 20, "fade"), (10, 20, 0, "fade")]


def test_cutting_the_first_words_after_a_crossfade_leaves_a_short_fade(
    show: EpisodeProject,
) -> None:
    before = _lane(show)
    _cut(show, 10, 11)
    assert _lane(show) == [(0, 0, SHORT, "fade"), (10, SHORT, 0, "fade")]

    _restore(show)

    assert _lane(show)[:2] == [before[0], (10, 1000, SHORT, "crossfade")]


def test_cutting_the_last_words_before_a_crossfade_keeps_the_blend(show: EpisodeProject) -> None:
    _cut(show, 9, 10)

    assert _lane(show) == [(0, 0, SHORT, "fade"), (9, 1000, 0, "crossfade")]


def test_moving_the_words_after_a_crossfade_away_leaves_a_short_fade(show: EpisodeProject) -> None:
    move_segment(show, 10, 12, 2, defaults=DEFAULTS)

    [last] = [c for c in show.clips if c.id == "b" or c.timeline_end == pytest.approx(12)]
    assert last.fade_out_ms == SHORT


def test_a_passage_put_into_a_crossfade_takes_its_place(show: EpisodeProject) -> None:
    duplicate_segment(show, 2, 4, 10, defaults=DEFAULTS)

    assert _lane(show) == [
        (0, 0, SHORT, "fade"),
        (10, SHORT, SHORT, "fade"),
        (12, SHORT, 0, "fade"),
    ]


def test_a_passage_put_into_a_crossfade_and_cut_again_leaves_short_fades(
    show: EpisodeProject,
) -> None:
    clipboard = copy_segment(show, 2, 4)["extracts"]
    paste_segment(show, 10, 2, clipboard, mode=EditMode.RIPPLE, defaults=DEFAULTS)
    _cut(show, 10, 12)

    assert _lane(show) == [(0, 0, SHORT, "fade"), (10, SHORT, 0, "fade")]


def test_a_pause_in_a_crossfade_ends_it(show: EpisodeProject) -> None:
    insert_gap(show, 10, 2, defaults=DEFAULTS)

    assert _lane(show) == [(0, 0, SHORT, "fade"), (12, SHORT, 0, "fade")]


@pytest.mark.parametrize("start", [0, 9], ids=["all of it", "a gap at its end"])
def test_the_clip_after_a_crossfade_does_not_fade_in_once_the_one_before_is_gone(
    show: EpisodeProject, start: float
) -> None:
    before = _lane(show)
    if start:
        lane = clips_for_track(show, "host")
        set_track_clips(
            show, "host", punch_timeline_range_from_clips(lane, 9, 10, defaults=DEFAULTS)
        )
        assert _lane(show)[-1] == (10, SHORT, 0, "fade")
        return
    _cut(show, 0, 10)
    assert _lane(show) == [(0, SHORT, 0, "fade")]
    _restore(show)
    assert _lane(show) == before


def test_several_cuts_at_once_end_a_crossfade_too(show: EpisodeProject) -> None:
    ripple_remove_clips(show, [(3, 4), (10, 11)], ["host"], defaults=DEFAULTS)

    assert _lane(show)[1:] == [(3, SHORT, SHORT, "fade"), (9, SHORT, 0, "fade")]


def test_restore_keeps_the_curve_of_a_fade_before_a_crossfaded_clip(show: EpisodeProject) -> None:
    a, b = show.clips
    a.fade_out_ms, a.fade_out_curve, b.join_in_mode, b.fade_in_ms = 700, FadeCurve.S, FADE, 0
    b.source_end, b.fade_out_ms = 15, 1000
    c = Clip(id="c", track_id="host", source_start=20, source_end=30, timeline_start=12)
    c.join_in_mode, c.fade_in_ms = ClipJoinMode.CROSSFADE, 1000
    show.clips.append(c)
    before = [clip.model_dump(exclude={"id"}) for clip in show.clips]

    _cut(show, 10, 12)
    _restore(show)

    assert [clip.model_dump(exclude={"id"}) for clip in show.clips] == before


def test_a_long_fade_before_a_plain_join_stays_when_the_next_words_are_cut(
    show: EpisodeProject,
) -> None:
    show.clips[1].join_in_mode = FADE
    _cut(show, 10, 11)

    assert _lane(show)[0] == (0, 0, 1000, "fade")


@pytest.mark.parametrize(
    ("start", "end"),
    [(14, 16), (4, 6), (10, 12), (8, 10)],
    ids=["after it", "before it", "from it on", "up to it"],
)
def test_a_copy_of_one_side_leaves_the_crossfade_behind(
    show: EpisodeProject, start: float, end: float
) -> None:
    [copied] = copy_segment(show, start, end)["extracts"]

    assert (copied["fade_in_ms"], copied["fade_out_ms"]) == (0, 0)
    assert copied["join_in_mode"] == "fade"


def test_moving_the_words_up_to_a_crossfade_leaves_it_behind(show: EpisodeProject) -> None:
    move_segment(show, 8, 10, 2, defaults=DEFAULTS)

    assert _lane(show)[1] == (2, SHORT, SHORT, "fade")
    assert _lane(show)[-1] == (10, 1000, 0, "crossfade")


def test_a_copy_of_the_crossfade_keeps_it(show: EpisodeProject) -> None:
    first, second = copy_segment(show, 8, 12)["extracts"]

    assert first["fade_out_ms"] == 1000
    assert (second["fade_in_ms"], second["join_in_mode"]) == (1000, "crossfade")


def test_a_copy_of_a_clip_keeps_its_own_fade_when_words_elsewhere_are_cut(
    show: EpisodeProject,
) -> None:
    paste_segment(
        show, 20, 5, copy_segment(show, 5, 10)["extracts"], mode=EditMode.RIPPLE, defaults=DEFAULTS
    )
    copy = next(clip for clip in show.clips if clip.timeline_start == pytest.approx(20))
    copy.fade_out_ms = 1000

    _cut(show, 2, 3)

    assert next(c for c in show.clips if c.id == copy.id).fade_out_ms == 1000


def test_a_take_that_is_discarded_leaves_the_crossfade_it_opened_in(show: EpisodeProject) -> None:
    before = _lane(show)
    open_session_gap(show, 10, 3, ["host"], defaults=DEFAULTS)
    close_session_gap(show, 10, 13, ["host"], defaults=DEFAULTS)

    assert _lane(show) == before

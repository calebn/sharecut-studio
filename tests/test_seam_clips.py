"""Restoring a cut brings back the saved social clips that it took or shortened."""

from __future__ import annotations

from typing import Any

import pytest

from late_view import Show


@pytest.fixture
def show(minimal_project) -> Show:
    show = Show(minimal_project)
    for title, start, end in (("early", 5, 8), ("in it", 61, 63), ("late", 100, 104)):
        clip = {"track_id": "host", "start": start, "end": end, "title": title}
        show.send("AddSocialClip", clip)
    return show


def _clips(show: Show) -> list[tuple[str | None, float, float]]:
    clips = show.sync.ws.project.social.clip_candidates
    return [(c.title_suggestion, round(c.start, 3), round(c.end, 3)) for c in clips]


def _id(show: Show, title: str) -> str:
    clips = show.sync.ws.project.social.clip_candidates
    return next(c.id for c in clips if c.title_suggestion == title)


def _cut(show: Show, start: float, end: float) -> str:
    show.cut(start, end)
    return show.sync.ws.project.editorial.edit_log[-1].id


def _restore(show: Show, *ids: str) -> None:
    show.send("RestoreAppliedEdit", {"ids": list(ids)})


def _saved(show: Show) -> list[dict[str, Any]]:
    return [c.model_dump() for c in show.sync.ws.project.social.clip_candidates]


def test_a_clip_that_was_cut_away_comes_back_as_it_was(show) -> None:
    before = _saved(show)
    cut = _cut(show, 60.5, 64)
    assert _clips(show) == [("early", 5, 8), ("late", 96.5, 100.5)]
    _restore(show, cut)
    assert _saved(show) == before


@pytest.mark.parametrize("span", [(62, 64), (60.5, 62), (61, 62), (62, 63)])
def test_a_clip_that_was_shortened_gets_its_length_back(show, span) -> None:
    before = _clips(show)
    cut = _cut(show, *span)
    assert len(_clips(show)) == 3
    _restore(show, cut)
    assert _clips(show) == before


def test_it_comes_back_where_its_audio_is_now(show) -> None:
    cut = _cut(show, 60.5, 64)
    show.cut(10, 20)
    _restore(show, cut)
    assert _clips(show) == [("early", 5, 8), ("in it", 51, 53), ("late", 90, 94)]


def test_a_clip_that_was_changed_since_keeps_the_change(show) -> None:
    cut = _cut(show, 62, 64)
    show.send("UpdateSocialClip", {"id": _id(show, "in it"), "start": 60.2, "end": 61.5})
    _restore(show, cut)
    assert _clips(show)[1] == ("in it", 60.2, 61.5)


def test_a_clip_that_two_cuts_took_comes_back_in_steps(show) -> None:
    before = _clips(show)
    first, second = _cut(show, 60.5, 62), _cut(show, 60.2, 61.6)
    assert len(_clips(show)) == 2
    _restore(show, second)
    assert _clips(show)[1] == ("in it", 60.5, 61.5)
    _restore(show, first)
    assert _clips(show) == before


def test_a_cut_of_one_track_leaves_the_clip_alone(show) -> None:
    before = _clips(show)
    gap = {"start": 60.5, "end": 64, "mode": "gap", "track_ids": ["guest"]}
    show.send("CutRange", {**gap, "override_audio_checks": True})
    assert _clips(show) == before


@pytest.mark.parametrize("first", [0, 1], ids=["older-first", "newer-first"])
def test_two_cuts_into_one_clip_can_be_restored_in_either_order(show, first) -> None:
    show.send("UpdateSocialClip", {"id": _id(show, "in it"), "start": 61.0, "end": 64.0})
    before = _clips(show)
    cuts = [_cut(show, 60.5, 61.5), _cut(show, 61.5, 62)]
    assert _clips(show)[1] == ("in it", 60.5, 62.5)
    _restore(show, cuts[first])
    assert _clips(show)[1] == (("in it", 61, 63.5) if first == 0 else ("in it", 60.5, 63))
    _restore(show, cuts[1 - first])
    assert _clips(show) == before

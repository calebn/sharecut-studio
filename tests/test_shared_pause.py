"""A pause trim two tracks both propose is decided once, by the longer one (#1055).

Both tracks judge a stretch of shared air against the same sounds (``edits/session_air.py``),
so the longer trim holds nothing the shorter one left whole. The shorter is dropped only
when the longer lies over all of it; anything else is a different cut and both stay.
"""

from __future__ import annotations

import pytest

from podcast_mcp.edits.shared_pause import PauseClaim, shared_pause_twins
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole


def _project(**placed_at: float) -> EpisodeProject:
    """One 20 s dialogue track per keyword, placed that many seconds into the session."""
    project = EpisodeProject.create("t", "/tmp/ws")
    for track_id, at in placed_at.items():
        project.timeline.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=20.0),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"c_{track_id}",
                track_id=track_id,
                source_start=0.0,
                source_end=20.0,
                timeline_start=at,
            )
        )
    return project


def _claim(track_id: str, start: float, end: float) -> PauseClaim:
    return PauseClaim(track_id, start, end)


def test_a_trim_nested_in_a_longer_one_on_another_track_is_dropped() -> None:
    project = _project(host=0.0, guest=0.0)

    assert shared_pause_twins(project, [_claim("host", 2.0, 2.6), _claim("guest", 1.8, 2.9)]) == {0}
    assert shared_pause_twins(project, [_claim("guest", 1.8, 2.9), _claim("host", 2.0, 2.6)]) == {1}


def test_equal_twins_keep_the_first_proposed() -> None:
    project = _project(host=0.0, guest=0.0)
    claims = [_claim("host", 2.0, 2.6), _claim("guest", 2.0, 2.6)]

    assert shared_pause_twins(project, claims) == {1}


def test_a_ten_millisecond_overlap_does_not_cost_a_trim_its_two_seconds() -> None:
    project = _project(host=0.0, guest=0.0)

    overlapping = [_claim("host", 1.0, 3.0), _claim("guest", 2.99, 4.99)]
    same_stretch = [_claim("host", 1.0, 3.0), _claim("guest", 1.0, 3.0)]

    assert (
        shared_pause_twins(project, overlapping),
        shared_pause_twins(project, same_stretch),
    ) == (
        set(),
        {1},
    )


def test_a_chain_of_partial_overlaps_keeps_every_trim() -> None:
    project = _project(host=0.0, guest=0.0, third=0.0)

    chain = [_claim("host", 1.0, 2.0), _claim("guest", 1.9, 4.0), _claim("third", 3.9, 5.0)]
    nested = [_claim("host", 1.0, 5.0), _claim("guest", 1.9, 4.0), _claim("third", 3.9, 4.5)]

    assert shared_pause_twins(project, chain) == set()
    assert shared_pause_twins(project, nested) == {1, 2}


@pytest.mark.parametrize(
    ("protrusion", "dropped"), [(0.0, {1}), (0.009, {1}), (0.04, {1}), (0.06, set())]
)
def test_a_twin_that_leaves_its_cover_by_more_than_an_edge_can_differ_is_another_cut(
    protrusion, dropped
) -> None:
    project = _project(host=0.0, guest=0.0)
    claims = [_claim("host", 1.0, 3.0), _claim("guest", 1.5, 3.0 + protrusion)]

    assert shared_pause_twins(project, claims) == dropped


def test_a_listeners_trim_goes_when_an_owner_takes_any_of_the_same_air() -> None:
    """The listener's is the longer one and only partly covered, so it would stay as a twin."""
    project = _project(host=0.0, guest=0.0, third=0.0)
    listener = PauseClaim("guest", 1.0, 5.0, yields=True)
    owner = _claim("host", 4.0, 5.5)

    assert shared_pause_twins(project, [listener, owner]) == {0}
    assert shared_pause_twins(project, [owner, listener]) == {1}
    brief = PauseClaim("guest", 4.98, 5.4, yields=True)
    assert shared_pause_twins(project, [brief, _claim("host", 3.0, 5.0)]) == {0}
    # With no owner's trim there it stands, and of two listeners the longer does.
    assert shared_pause_twins(project, [listener, _claim("host", 5.0, 6.0)]) == set()
    shorter = PauseClaim("third", 1.5, 4.5, yields=True)
    assert shared_pause_twins(project, [shorter, listener]) == {0}


def test_trims_on_one_track_and_claims_that_are_not_session_pauses_are_left_alone() -> None:
    project = _project(host=0.0, guest=0.0)
    one_track = [_claim("host", 2.0, 3.0), None, _claim("host", 2.2, 2.6)]
    two_tracks = [_claim("host", 2.0, 3.0), None, _claim("guest", 2.2, 2.6)]

    assert shared_pause_twins(project, one_track) == set()
    assert shared_pause_twins(project, two_tracks) == {2}


def test_twins_are_compared_on_the_session_clock_not_in_source_seconds() -> None:
    # The guest's recording starts 5 s into the session: its source 2.0 to 2.6 is session
    # 7.0 to 7.6, nowhere near the host's 2.0 to 2.6.
    apart = _project(host=0.0, guest=5.0)
    claims = [_claim("host", 2.0, 2.6), _claim("guest", 2.0, 2.6)]

    assert shared_pause_twins(apart, claims) == set()
    # Placed so the two are the same session stretch, they are twins.
    same = _project(host=0.0, guest=0.5)
    twin_claims = [_claim("host", 2.5, 3.1), _claim("guest", 2.0, 2.6)]

    assert shared_pause_twins(same, twin_claims) == {1}

"""Name titles that are up together don't cover each other (#6045)."""

from __future__ import annotations

from podcast_mcp.services.media._lower_third_stack import TitleBox, stacked_lifts


def _box(start: float, end: float, *, left: int = 0, right: int = 100, tall: int = 50) -> TitleBox:
    return TitleBox(start, end, left, right, 1000 - tall, 1000)


def _lifts(*boxes: TitleBox, ceiling: int = 0) -> tuple[int, ...]:
    return stacked_lifts(boxes, gap=10, ceiling=ceiling)


def test_only_titles_that_meet_in_time_and_place_move() -> None:
    assert _lifts() == ()
    assert _lifts(_box(0, 2), _box(2, 4)) == (0, 0)
    # Moving a title can leave its end a rounding step after the next one's start.
    assert _lifts(_box(7.4, 7.4 + (9.0 - 4.8)), _box(11.6, 14)) == (0, 0)
    assert _lifts(_box(0, 2), _box(1, 3, left=100, right=200)) == (0, 0)
    assert _lifts(_box(0, 2), _box(1, 3, left=99, right=200)) == (0, 60)


def test_the_first_on_screen_keeps_its_place_whatever_its_row() -> None:
    assert _lifts(_box(1, 3), _box(0, 2, tall=70)) == (80, 0)
    assert _lifts(_box(0, 3), _box(0, 3), _box(0, 3, tall=20)) == (0, 60, 120)


def test_a_title_takes_the_lowest_place_that_is_free_for_all_of_its_time() -> None:
    # The first is gone when the third comes, and the second still stands above its place.
    assert _lifts(_box(0, 2), _box(1, 6), _box(3, 5)) == (0, 60, 0)
    # Too tall for that place.
    assert _lifts(_box(0, 2), _box(1, 6), _box(3, 5, tall=60)) == (0, 60, 120)


def test_a_title_with_no_room_left_stays_at_its_usual_place() -> None:
    assert _lifts(_box(0, 2), _box(0, 2), _box(0, 2), ceiling=880) == (0, 60, 0)

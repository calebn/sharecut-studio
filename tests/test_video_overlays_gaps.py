"""Gap-closing tests for overlay validation, layout rejection, trim limits, and ripple modes."""

from __future__ import annotations

from typing import Any

import pytest
from tests.test_video_overlays import _broll, _still

from podcast_mcp.engines.video_overlays import (
    LowerThirdContent,
    MediaOverlayContent,
    TimelineCut,
    TimelineInsert,
    VideoOverlay,
    add_overlay,
    resolve_overlay_rect,
    ripple_overlays,
    trim_overlay,
)
from podcast_mcp.util.coded_error import CodedValueError


def _lower_third(oid: str = "lt", start: float = 0.0, end: float = 4.0) -> VideoOverlay:
    return VideoOverlay(oid, "lower_third", 0, start, end, LowerThirdContent("sp", "Speaker"))


def _invalid(match: str, build: Any) -> None:
    with pytest.raises(CodedValueError, match=match) as exc:
        build()
    assert exc.value.code == "invalid_arguments"


def test_content_and_overlay_constructors_reject_bad_fields() -> None:
    _invalid("mute_audio must be a bool", lambda: MediaOverlayContent("a", mute_audio=1))  # type: ignore[arg-type]
    _invalid("start_sec must be a finite number", lambda: TimelineCut("1", 2.0))  # type: ignore[arg-type]
    _invalid("display_name must be non-empty", lambda: LowerThirdContent("sp", "   "))
    _invalid(
        "unsupported lower-third alignment 'top'",
        lambda: LowerThirdContent("sp", "Name", alignment="top"),  # type: ignore[arg-type]
    )
    _invalid(
        "unsupported fit_mode 'stretch'",
        lambda: MediaOverlayContent("a", fit_mode="stretch"),  # type: ignore[arg-type]
    )
    _invalid(
        "unsupported overlay kind 'sticker'",
        lambda: VideoOverlay("o", "sticker", 0, 0.0, 1.0, MediaOverlayContent("a")),  # type: ignore[arg-type]
    )
    _invalid(
        "broll overlay requires MediaOverlayContent",
        lambda: VideoOverlay("o", "broll", 0, 0.0, 1.0, LowerThirdContent("sp", "Name")),
    )


def test_timeline_cut_requires_positive_span() -> None:
    _invalid(
        "TimelineCut.end_sec \\(2.0\\) must be > start_sec \\(2.0\\)", lambda: TimelineCut(2, 2)
    )
    cut = TimelineCut(1, 3)
    assert (cut.start_sec, cut.end_sec) == (1.0, 3.0)


def test_resolve_overlay_rect_rejects_unsupported_layouts() -> None:
    _invalid(
        "unsupported lower-third alignment 'top'",
        lambda: resolve_overlay_rect(
            "lower_third",
            aspect="16:9",
            canvas_width=1920,
            canvas_height=1080,
            alignment="top",  # type: ignore[arg-type]
        ),
    )
    _invalid(
        "unsupported overlay layout kind='banner' fit_mode='cover'",
        lambda: resolve_overlay_rect(
            "banner",  # type: ignore[arg-type]
            aspect="16:9",
            canvas_width=1920,
            canvas_height=1080,
        ),
    )
    _invalid(
        "fit_mode='fill'",
        lambda: resolve_overlay_rect(
            "broll",
            aspect="16:9",
            canvas_width=1920,
            canvas_height=1080,
            fit_mode="fill",  # type: ignore[arg-type]
        ),
    )


def test_add_overlay_rejects_duplicate_ids_across_rows() -> None:
    first = _broll("same", 0.0, 2.0)
    second = _broll("same", 0.0, 2.0, row=1)
    _invalid("duplicate overlay_id 'same'", lambda: add_overlay([first], second))


def test_trim_rejects_too_short_and_leading_extension_of_fresh_broll() -> None:
    clip = _broll("b", 5.0, 8.0)
    _invalid(
        "trimmed overlay duration \\(0.010s\\) < 0.05s",
        lambda: trim_overlay([clip], "b", new_end_sec=5.01),
    )
    _invalid(
        "cannot extend b-roll leading edge before source_start_sec 0.0",
        lambda: trim_overlay([clip], "b", new_start_sec=3.0),
    )


def test_trim_non_broll_overlays_keeps_content_untouched() -> None:
    still = _still("s", 2.0, 6.0)
    trimmed = trim_overlay([still], "s", new_start_sec=1.0, new_end_sec=5.0)[0]
    assert (trimmed.start_sec, trimmed.end_sec) == (1.0, 5.0)
    assert trimmed.content == still.content

    lt = _lower_third(start=1.0, end=5.0)
    trimmed_lt = trim_overlay([lt], "lt", new_start_sec=2.0)[0]
    assert (trimmed_lt.start_sec, trimmed_lt.end_sec) == (2.0, 5.0)
    assert trimmed_lt.content == lt.content


def test_ripple_rejects_bad_coordinate_space_mixed_edits_and_unknown_edits() -> None:
    clip = _broll("b", 1.0, 3.0)
    _invalid(
        "unsupported coordinate_space 'relative'",
        lambda: ripple_overlays([clip], [], coordinate_space="relative"),  # type: ignore[arg-type]
    )
    _invalid(
        "supports batch TimelineCut edits only",
        lambda: ripple_overlays(
            [clip], [TimelineCut(0.0, 0.5), TimelineInsert(1.0, 1.0)], coordinate_space="original"
        ),
    )
    _invalid(
        "unsupported timeline edit",
        lambda: ripple_overlays([clip], [object()]),  # type: ignore[list-item]
    )


def test_ripple_original_space_applies_non_overlapping_cuts_back_to_front() -> None:
    clip = _broll("b", 2.0, 10.0)
    result = ripple_overlays(
        [clip],
        [TimelineCut(6.0, 7.0), TimelineCut(3.0, 4.0)],
        coordinate_space="original",
    )
    assert result.removed_ids == ()
    assert (result.overlays[0].start_sec, result.overlays[0].end_sec) == (2.0, 8.0)
    _invalid(
        "must not overlap",
        lambda: ripple_overlays(
            [clip], [TimelineCut(3.0, 5.0), TimelineCut(4.0, 6.0)], coordinate_space="original"
        ),
    )

"""An export says where its picture is black and when its encoder changed (#6038)."""

from __future__ import annotations

import pytest
from tests.video_fixtures import (
    CAMERA_ID,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    sync_to,
)

from podcast_mcp.engines.video_export_orchestrator import EncoderCandidate
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.media import _video_export_notes
from podcast_mcp.services.media._video_export_notes import (
    black_parts,
    black_warning,
    encoder_change,
)


def _show(*clips: tuple[float, float, float], filmed: float = 100.0) -> EpisodeProject:
    """Clips of ``(timeline start, source start, source end)``; the camera ran *filmed* seconds."""
    lane = [lane_clip(f"c{i}", *clip) for i, clip in enumerate(clips)]
    camera = make_camera(CAMERA_ID, [media_file("cam0-m0", sync_to("cam0-m0"), duration=filmed)])
    return lane_project(lane, cameras=[camera])


def _overlay(kind: str, start: float, end: float) -> Overlay:
    return Overlay.model_validate(
        {"id": f"{kind}-{start}", "kind": kind, "start": start, "end": end, "ref": "pic"}
    )


def test_a_show_with_a_picture_all_the_way_has_nothing_to_say() -> None:
    show = _show((0.0, 0.0, 20.0))
    assert black_parts(show, 0.0, 20.0) == []
    assert black_warning(show, 0.0, 20.0) is None


def test_a_part_without_a_camera_is_named_with_what_to_do() -> None:
    show = _show((5.0, 0.0, 20.0))
    assert black_warning(show, 0.0, 25.0) == (
        "The picture is black from 0:00.0 to 0:05.0 of the episode, because no camera has a "
        "picture there. Cut it, or cover it with b-roll or a still in Overlays."
    )
    # A range of its own, as a social clip has, only names what is in it.
    assert black_parts(show, 3.0, 10.0) == [(3.0, 5.0)]
    assert black_parts(show, 6.0, 10.0) == []


def test_a_camera_that_stopped_early_leaves_the_rest_black() -> None:
    # The camera started 2 s before the sound, so 12 s of film reach 10 s into the show.
    assert black_parts(_show((0.0, 0.0, 20.0), filmed=12.0), 0.0, 20.0) == [(10.0, 20.0)]


def test_many_parts_name_the_first_three() -> None:
    show = _show(*((10.0 * i, 8.0 * i, 8.0 * i + 6.0) for i in range(6)))
    two = black_warning(show, 0.0, 26.0)
    assert two is not None and "from 0:06.0 to 0:10.0 and 0:16.0 to 0:20.0 of the" in two
    assert "Cut them, or cover them" in two
    five = black_warning(show, 0.0, 56.0)
    assert five is not None
    assert "0:06.0 to 0:10.0, 0:16.0 to 0:20.0, 0:26.0 to 0:30.0 and 2 more of the" in five


@pytest.mark.parametrize(
    ("kind", "left"),
    [
        ("broll", [(4.0, 5.0)]),
        ("still", [(4.0, 5.0)]),
        # A name title covers a corner of the picture, not the black behind it.
        ("lower_third", [(0.0, 5.0)]),
    ],
)
def test_a_picture_on_top_covers_the_black(kind: str, left: list[tuple[float, float]]) -> None:
    show = _show((5.0, 0.0, 20.0))
    show.timeline.program.overlays = [_overlay(kind, 0.0, 4.0)]
    assert black_parts(show, 0.0, 25.0) == left


@pytest.mark.parametrize(("covered", "named"), [(4.88, True), (4.92, False), (4.99, False)])
def test_a_few_frames_are_no_black_part(covered: float, named: bool) -> None:
    show = _show((5.0, 0.0, 20.0))
    show.timeline.program.overlays = [_overlay("still", 0.0, covered)]
    warning = black_warning(show, 0.0, 25.0)
    assert (warning is not None) is named
    assert warning is None or "from 0:04.9 to 0:05.0 of" in warning


def test_a_camera_file_without_a_sync_may_have_the_picture() -> None:
    show = _show((5.0, 0.0, 20.0))
    other, _sources = make_camera("cam-b", [media_file("cam-b-m0")])
    show.timeline.cameras.append(other)
    warning = black_warning(show, 0.0, 25.0)
    assert warning is not None
    assert warning.endswith("so also look in Cameras for one that filmed it.")


def test_a_long_show_reads_each_camera_lane_once(monkeypatch: pytest.MonkeyPatch) -> None:
    show = _show(*((10.0 * i, 8.0 * i, 8.0 * i + 6.0) for i in range(8)))
    built: list[bool] = []
    real = _video_export_notes.SessionTimeline

    def timeline(project: EpisodeProject, *, frozen: bool = False) -> object:
        built.append(frozen)
        return real(project, frozen=frozen)

    monkeypatch.setattr(_video_export_notes, "SessionTimeline", timeline)
    assert len(black_parts(show, 0.0, 76.0)) == 7
    # Only a frozen timeline keeps a lane it has worked out.
    assert built == [True]


def test_another_encoder_than_planned_is_named() -> None:
    planned = EncoderCandidate("hw", "h264", "h264_videotoolbox")
    assert encoder_change(planned, "h264_videotoolbox") is None
    assert encoder_change(planned, "libopenh264") == (
        "The video encoder h264_videotoolbox failed during this export, so libopenh264 made the "
        "whole file."
    )

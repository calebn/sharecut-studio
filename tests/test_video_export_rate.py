"""The export's frame rate next to the cameras' own (#6037)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from podcast_mcp.engines.video_export_presets import FrameRate
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.media._video_export_rate import camera_frame_rate, frame_rate_warning


def _project(*files: tuple[int, int, float] | None, vfr: bool = False) -> EpisodeProject:
    sources = {
        f"s{i}": SimpleNamespace(
            video=None
            if file is None
            else SimpleNamespace(fps_num=file[0], fps_den=file[1], duration_sec=file[2], vfr=vfr)
        )
        for i, file in enumerate(files)
    }
    media = [SimpleNamespace(source_id=key) for key in (*sources, "gone")]
    fake: Any = SimpleNamespace(
        timeline=SimpleNamespace(cameras=[SimpleNamespace(media=media)]),
        source_by_id=sources.get,
    )
    return cast(EpisodeProject, fake)


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ([], None),
        ([None], None),
        ([(25, 1, 60.0)], FrameRate(25)),
        # The longer footage wins, and files of one rate count together.
        ([(25, 1, 60.0), (60, 1, 100.0), (25, 1, 50.0)], FrameRate(25)),
        # A phone's average is a little off the rate it records at.
        ([(17986, 600, 60.0)], FrameRate(30000, 1001)),
        ([(48, 1, 60.0)], FrameRate(48)),
        ([(24, 1, 60.0)], FrameRate(24)),
    ],
)
def test_the_cameras_rate(
    files: list[tuple[int, int, float] | None], expected: FrameRate | None
) -> None:
    assert camera_frame_rate(_project(*files)) == expected


@pytest.mark.parametrize(
    ("measured", "meant"),
    [
        ((3330, 119), 30.0),  # a webcam that dropped one frame in 14
        ((57, 2), 30.0),
        ((2703, 100), 30.0),
        ((54, 1), 60.0),
        ((2505, 100), 25.0),
        ((267, 10), None),
        ((5871, 100), 60.0),
        ((10, 1), None),
    ],
)
def test_a_variable_rate_counts_as_the_rate_it_aims_for(
    measured: tuple[int, int], meant: float | None
) -> None:
    rate = camera_frame_rate(_project((*measured, 60.0), vfr=True))
    assert (rate and round(rate.fps)) == meant
    assert (frame_rate_warning(rate, FrameRate(30)) is None) == (meant != 25.0)


@pytest.mark.parametrize(
    ("camera", "export", "says"),
    [
        (FrameRate(30000, 1001), FrameRate(30), None),
        (FrameRate(30), FrameRate(60), None),
        (FrameRate(60), FrameRate(30), None),
        (FrameRate(24), FrameRate(24000, 1001), None),
        (FrameRate(25), FrameRate(30), "at 25 fps and this export at 30, so it repeats"),
        (FrameRate(60), FrameRate(24), "at 60 fps and this export at 24, so it skips"),
        (FrameRate(30000, 1001), FrameRate(25), "at 29.97 fps and this export at 25, so it skips"),
    ],
)
def test_a_warning_only_where_motion_looks_uneven(
    camera: FrameRate, export: FrameRate, says: str | None
) -> None:
    warning = frame_rate_warning(camera, export)
    assert (warning is None) if says is None else (says in (warning or ""))
    assert frame_rate_warning(None, export) is None


def test_mostly_unclear_footage_has_no_rate() -> None:
    project = _project((10, 1, 3000.0), vfr=True)
    clear = _project((25, 1, 60.0))
    project.timeline.cameras.extend(clear.timeline.cameras)
    sources = {"s0": project.source_by_id("s0"), "s1": clear.source_by_id("s0")}
    project.timeline.cameras[1].media = [cast(Any, SimpleNamespace(source_id="s1"))]
    cast(Any, project).source_by_id = sources.get
    assert camera_frame_rate(project) is None

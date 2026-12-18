from __future__ import annotations

import pytest
from tests.video_fixtures import audio_project, snapshot_bytes, strip_video, video_project

from podcast_mcp.models import EpisodeProject, Program

TARGET_BYTES_PER_STEP = 50_000
HOURS = 1.0
CAMERAS = 3


def _bytes(project: EpisodeProject) -> int:
    return len(snapshot_bytes(project))


def _breakdown(tmp_path: str) -> dict[str, int]:
    full = video_project(tmp_path, hours=HOURS, cams=CAMERAS)
    plain = strip_video(full)
    base = _bytes(plain)
    no_sources = full.model_copy(deep=True)
    no_sources.sources = plain.sources
    no_cameras = full.model_copy(deep=True)
    no_cameras.timeline.cameras = []
    no_program = full.model_copy(deep=True)
    no_program.timeline.program = Program()
    return {
        "audio_only": base,
        "with_video": _bytes(full),
        "video_total": _bytes(full) - base,
        "sources_video_storage": _bytes(full) - _bytes(no_sources),
        "cameras": _bytes(full) - _bytes(no_cameras),
        "program": _bytes(full) - _bytes(no_program),
    }


@pytest.fixture(scope="module")
def sizes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, int]:
    measured = _breakdown(str(tmp_path_factory.mktemp("size")))
    print("video snapshot bytes, 1 h, 3 cameras:", measured)
    return measured


def test_an_audio_only_project_snapshot_carries_no_video_bytes(tmp_path) -> None:
    project = audio_project(str(tmp_path))
    assert _bytes(project) == _bytes(strip_video(project))
    text = snapshot_bytes(project).decode()
    for key in ('"cameras"', '"program"', '"video"', '"storage"'):
        assert key not in text


def test_the_video_bytes_of_one_history_step_meet_the_50_kb_target(sizes: dict[str, int]) -> None:
    assert sizes["video_total"] < TARGET_BYTES_PER_STEP, sizes


def test_the_three_video_sections_add_up_to_the_video_bytes_of_one_step(
    sizes: dict[str, int],
) -> None:
    parts = sizes["sources_video_storage"] + sizes["cameras"] + sizes["program"]
    assert parts == pytest.approx(sizes["video_total"], rel=0.02), sizes

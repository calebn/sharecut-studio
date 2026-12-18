from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.video_fixtures import audio_project, snapshot_bytes, video_project

from podcast_mcp.models import EpisodeProject, Program, Shot, load_project, save_project
from podcast_mcp.models.inline_json import extract_inline_sections, restore_inline_sections
from podcast_mcp.models.project_format import apply_editable_snapshot
from podcast_mcp.models.video_wire import program_from_wire, program_to_wire, shots_from_wire
from podcast_mcp.project.store import snapshot_from_project, snapshots_equal


def _program(*spans: tuple[float, float, str]) -> Program:
    return Program(
        shots=[
            Shot(id=f"s{i}", start=start, end=end, cam=cam)
            for i, (start, end, cam) in enumerate(spans)
        ]
    )


def _written(program: Program) -> list[dict[str, Any]]:
    return program.model_dump(mode="json")["shots"]


def test_a_shot_that_ends_where_the_next_begins_drops_its_end() -> None:
    rows = _written(_program((0.0, 4.5, "a"), (4.5, 9.0, "b"), (9.0, 10.0, "a")))
    assert rows == [
        {"id": "s0", "s": 0.0, "c": "a"},
        {"id": "s1", "s": 4.5, "c": "b"},
        {"id": "s2", "s": 9.0, "e": 10.0, "c": "a"},
    ]


def test_a_gap_between_shots_keeps_the_end_of_the_earlier_one() -> None:
    rows = _written(_program((0.0, 4.0, "a"), (5.0, 9.0, "b")))
    assert [row.get("e") for row in rows] == [4.0, 9.0]


@pytest.mark.parametrize(
    "spans",
    [
        [(0.0, 1.0, "a")],
        [(0.0, 1.0, "a"), (1.0, 2.0, "b"), (3.0, 4.0, "a"), (4.0, 4.0005, "b")],
        [(2.0, 3.0, "a"), (0.0, 2.0, "b")],
        [(0.1, 0.30000000000000004, "a"), (0.30000000000000004, 1e-3 + 1, "b")],
    ],
)
def test_the_written_shots_read_back_to_the_same_program(
    spans: list[tuple[float, float, str]],
) -> None:
    program = _program(*spans)
    again = Program.model_validate(program.model_dump(mode="json"))
    assert again == program
    assert Program.model_validate(program.model_dump(mode="python")) == program


def test_flags_framing_and_reasons_survive_the_compact_shot() -> None:
    program = Program(
        shots=[
            Shot(id="a", start=0.0, end=2.0, cam="x", source="pinned", reviewed=True, reason="r"),
            Shot(id="b", start=2.0, end=3.0, cam="y", also=["x"]),
        ]
    )
    rows = _written(program)
    assert rows[0] == {
        "id": "a",
        "s": 0.0,
        "c": "x",
        "source": "pinned",
        "reviewed": True,
        "reason": "r",
    }
    assert rows[1]["also"] == ["x"]
    assert Program.model_validate(program.model_dump(mode="json")) == program


def test_a_last_shot_without_an_end_is_refused() -> None:
    with pytest.raises(ValueError, match="end"):
        Program.model_validate({"shots": [{"id": "a", "s": 0.0, "c": "x"}]})


def test_the_wire_helpers_leave_other_data_alone() -> None:
    assert program_from_wire(None) is None
    assert program_from_wire({"overlays": []}) == {"overlays": []}
    assert program_to_wire({"overlays": []}) == {"overlays": []}


def test_a_shot_without_a_camera_or_an_end_takes_both_from_its_neighbours() -> None:
    rows = program_from_wire({"shots": [{"id": "a", "s": 0.0}, {"id": "b", "s": 2.0, "e": 3.0}]})
    assert rows["shots"][0] == {"id": "a", "start": 0.0, "end": 2.0}


def test_a_following_shot_that_is_a_model_still_gives_its_start() -> None:
    following = Shot(id="b", start=2.0, end=3.0, cam="y")
    rows = shots_from_wire([{"id": "a", "s": 0.0, "c": "x"}, following])
    assert rows[0]["end"] == 2.0
    assert rows[1] is following


def test_a_saved_video_file_keeps_one_line_per_shot_and_camera_source(tmp_path: Path) -> None:
    project = video_project(str(tmp_path), hours=0.25, cams=2)
    project.ensure_dirs()
    path = save_project(project)
    lines = path.read_text(encoding="utf-8").splitlines()
    shot_rows = [line for line in lines if line.lstrip().startswith('{"id":"shot-')]
    assert len(shot_rows) == len(project.timeline.program.shots)
    source_rows = [line for line in lines if line.lstrip().startswith('{"id":"cam')]
    assert len(source_rows) >= len([s for s in project.sources if s.video is not None])
    reloaded = load_project(path)
    assert reloaded.timeline.program == project.timeline.program
    assert reloaded.timeline.cameras == project.timeline.cameras
    assert [s for s in reloaded.sources if s.video] == [s for s in project.sources if s.video]


def test_a_camera_source_drops_every_field_equal_to_its_default(tmp_path: Path) -> None:
    project = video_project(str(tmp_path), hours=0.25, cams=1)
    rows = {s["id"]: s for s in json.loads(snapshot_bytes(project))["sources"]}
    camera_row = next(row for key, row in rows.items() if key.startswith("cam"))
    assert set(camera_row) == {"id", "path", "label", "duration_sec", "video", "storage"}
    lead_row = rows["lead-0"]
    assert {"speaker", "clipping_regions", "clipping_truncated"} <= set(lead_row)


def test_a_snapshot_file_reads_back_equal_and_restores_the_video_model(tmp_path: Path) -> None:
    project = video_project(str(tmp_path), hours=0.5, cams=3)
    snapshot = snapshot_from_project(project)
    data = json.loads(snapshot_bytes(project))
    restored = EpisodeProject.create("again", str(tmp_path))
    apply_editable_snapshot(restored, data)
    assert restored.timeline.program == project.timeline.program
    assert restored.timeline.cameras == project.timeline.cameras
    assert snapshots_equal(snapshot, snapshot_from_project(restored))


def test_an_audio_only_payload_gets_no_placeholders_and_the_same_bytes(tmp_path: Path) -> None:
    project = audio_project(str(tmp_path))
    payload = {"timeline": project.timeline.model_dump(mode="json"), "sources": project.sources}
    tokenized, sections = extract_inline_sections(payload)
    assert sections == []
    assert restore_inline_sections(b"{}", sections) == b"{}"
    assert tokenized["timeline"] == payload["timeline"]


def test_a_missing_placeholder_is_an_error() -> None:
    _, sections = extract_inline_sections(
        {"timeline": {"program": {"shots": [{"id": "a", "s": 0.0, "e": 1.0, "c": "x"}]}}}
    )
    with pytest.raises(ValueError, match="placeholder"):
        restore_inline_sections(b"{}", sections)


def test_a_payload_with_only_a_timeline_is_tokenized_without_sources() -> None:
    payload = {"timeline": {"program": {"shots": [{"id": "a", "s": 0.0, "e": 1.0, "c": "x"}]}}}
    tokenized, sections = extract_inline_sections(payload)
    assert "sources" not in tokenized
    assert sections


def test_a_payload_without_a_timeline_is_left_as_it_was() -> None:
    payload = {"sources": [{"id": "a", "path": "a.wav"}]}
    tokenized, sections = extract_inline_sections(payload)
    assert tokenized == payload
    assert sections == []

from __future__ import annotations

from pathlib import Path

import pytest
from tests.video_fixtures import big_program, dialogue_track, lead_source

from podcast_mcp.models import EpisodeProject, Program, load_project
from podcast_mcp.models.history import ProjectStateSnapshot
from podcast_mcp.project.store import (
    WriteGrantKind,
    read_history_snapshot,
    snapshot_from_project,
    snapshots_equal,
    write_grant,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.services.document_sync import submit_host_history_command
from script_loader import load_script

compat = load_script("project_compat", register=True)
LAYOUT = big_program(hours=0.5, cams=2)
PINNED = sum(1 for s in LAYOUT.program.shots if s.source == "pinned")


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _add_audio(project: EpisodeProject) -> None:
    project.sources = [lead_source(i, 1800.0) for i in range(2)]
    project.timeline.tracks = [dialogue_track(i) for i in range(2)]


def _add_cameras(project: EpisodeProject) -> None:
    project.sources = [*project.sources, *LAYOUT.sources]
    project.timeline.cameras = [c.model_copy(deep=True) for c in LAYOUT.cameras]


def _add_program(project: EpisodeProject) -> None:
    project.timeline.program = LAYOUT.program.model_copy(deep=True)


def _pin_first(project: EpisodeProject) -> None:
    shot = project.timeline.program.shots[1]
    project.timeline.program.shots[1] = shot.model_copy(update={"source": "pinned"})


def _clear_program(project: EpisodeProject) -> None:
    project.timeline.program = Program()


def _state(path: Path) -> tuple[int, int, int, int]:
    project = load_project(path)
    shots = project.timeline.program.shots
    pinned = sum(1 for s in shots if s.source == "pinned")
    video_sources = sum(1 for s in project.sources if s.video is not None)
    return len(project.timeline.cameras), len(shots), pinned, video_sources


def _drive(path: Path) -> None:
    ws = ProjectWorkspace.open(path)
    ws.mutate("before audio", "after audio", _add_audio)
    ws.mutate("before cameras", "after cameras", _add_cameras)
    ws.mutate("before program", "after program", _add_program)
    ws.mutate("before pin", "after pin", _pin_first)


def _placeholder_media(path: Path) -> None:
    project = load_project(path)
    for source in project.sources:
        media = project.workspace_path() / source.path
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"synthetic placeholder, not media")
    for track in project.timeline.tracks:
        assert track.media is not None
        media = project.workspace_path() / track.media.path
        media.write_bytes(b"synthetic placeholder, not media")


def test_undo_and_redo_walk_cameras_and_program_in_and_out(minimal_project: Path) -> None:
    _drive(minimal_project)
    assert _state(minimal_project) == (
        2,
        len(LAYOUT.program.shots),
        PINNED + 1,
        len(LAYOUT.sources),
    )
    ProjectWorkspace.open(minimal_project).undo()
    assert _state(minimal_project) == (2, len(LAYOUT.program.shots), PINNED, len(LAYOUT.sources))
    ProjectWorkspace.open(minimal_project).undo()
    assert _state(minimal_project) == (2, 0, 0, len(LAYOUT.sources))
    ProjectWorkspace.open(minimal_project).undo()
    assert _state(minimal_project) == (0, 0, 0, 0)
    ProjectWorkspace.open(minimal_project).redo()
    assert _state(minimal_project) == (2, 0, 0, len(LAYOUT.sources))
    ProjectWorkspace.open(minimal_project).redo()
    ProjectWorkspace.open(minimal_project).redo()
    assert _state(minimal_project) == (
        2,
        len(LAYOUT.program.shots),
        PINNED + 1,
        len(LAYOUT.sources),
    )
    reloaded = load_project(minimal_project)
    assert reloaded.timeline.cameras == LAYOUT.cameras
    assert [s.video for s in reloaded.sources[2:]] == [s.video for s in LAYOUT.sources]


def test_goto_and_go_back_restore_cameras_and_program_exactly(minimal_project: Path) -> None:
    _drive(minimal_project)
    entries = load_project(minimal_project).history.entries
    cameras_done = next(i for i, e in enumerate(entries) if e.label == "after cameras")
    ProjectWorkspace.open(minimal_project).goto(cameras_done)
    assert _state(minimal_project) == (2, 0, 0, len(LAYOUT.sources))
    ProjectWorkspace.open(minimal_project).goto(len(entries) - 1)
    assert _state(minimal_project)[1] == len(LAYOUT.program.shots)
    program_done = next(e for e in entries if e.label == "after program")
    result = submit_host_history_command(
        minimal_project,
        "RestoreHistory",
        {
            "target": {"entry_id": program_done.id},
            "expected_head_id": load_project(minimal_project).history.head_id(),
        },
    )
    assert result["to_label"]
    assert _state(minimal_project) == (2, len(LAYOUT.program.shots), PINNED, len(LAYOUT.sources))


def test_a_saved_snapshot_brings_back_a_program_that_was_cleared(minimal_project: Path) -> None:
    _drive(minimal_project)
    service = HistoryService(ProjectWorkspace.open(minimal_project))
    saved = service.save_snapshot("With the shot list")
    ProjectWorkspace.open(minimal_project).mutate("before clear", "after clear", _clear_program)
    assert _state(minimal_project)[1] == 0
    submit_host_history_command(
        minimal_project,
        "RestoreHistory",
        {
            "target": {"snapshot_id": saved.id},
            "expected_head_id": load_project(minimal_project).history.head_id(),
        },
    )
    assert _state(minimal_project) == (
        2,
        len(LAYOUT.program.shots),
        PINNED + 1,
        len(LAYOUT.sources),
    )
    assert load_project(minimal_project).timeline.program.shots[1].source == "pinned"


def test_snapshots_differ_when_only_cameras_or_only_the_program_differ(
    minimal_project: Path,
) -> None:
    project = load_project(minimal_project)
    _add_audio(project)
    plain = snapshot_from_project(project)
    _add_cameras(project)
    with_cameras = snapshot_from_project(project)
    _add_program(project)
    with_program = snapshot_from_project(project)
    _pin_first(project)
    pinned = snapshot_from_project(project)
    assert not snapshots_equal(plain, with_cameras)
    assert not snapshots_equal(with_cameras, with_program)
    assert not snapshots_equal(with_program, pinned)
    assert snapshots_equal(pinned, snapshot_from_project(project))
    only_program = snapshot_from_project(project)
    only_program.timeline = {**only_program.timeline, "cameras": with_cameras.timeline["cameras"]}
    assert snapshots_equal(pinned, only_program)
    without_cameras = snapshot_from_project(project)
    timeline = dict(without_cameras.timeline)
    del timeline["cameras"]
    without_cameras.timeline = timeline
    assert not snapshots_equal(pinned, without_cameras)


def _index(path: Path, label: str) -> int:
    return next(i for i, e in enumerate(load_project(path).history.entries) if e.label == label)


def test_history_diff_reports_a_program_only_step(minimal_project: Path) -> None:
    _drive(minimal_project)
    service = HistoryService(ProjectWorkspace.open(minimal_project))
    pin = service.diff(
        from_index=_index(minimal_project, "after program"),
        to_index=_index(minimal_project, "after pin"),
    )
    assert pin.diff["video"] == {
        "cameras_changed": False,
        "shots_changed": True,
        "overlays_captions_changed": False,
        "sources_video_changed": False,
    }
    assert "shot list changed" in pin.summary
    cameras = service.diff(
        from_index=_index(minimal_project, "after audio"),
        to_index=_index(minimal_project, "after cameras"),
    )
    assert cameras.diff["video"] == {
        "cameras_changed": True,
        "shots_changed": False,
        "overlays_captions_changed": False,
        "sources_video_changed": True,
    }
    assert "cameras changed" in cameras.summary
    audio = service.diff(
        from_index=_index(minimal_project, "before audio"),
        to_index=_index(minimal_project, "after audio"),
    )
    assert "video" not in audio.diff


def test_the_history_snapshot_files_carry_cameras_and_program(minimal_project: Path) -> None:
    _drive(minimal_project)
    project = load_project(minimal_project)
    last = read_history_snapshot(project, project.history.entries[-1])
    assert isinstance(last, ProjectStateSnapshot)
    assert len(last.timeline["cameras"]) == 2
    assert last.timeline["program"]["shots"][1]["source"] == "pinned"
    first = read_history_snapshot(project, project.history.entries[0])
    assert "cameras" not in first.timeline
    assert "program" not in first.timeline


def test_the_compat_guard_replays_a_workspace_holding_cameras_and_a_program(
    minimal_project: Path,
) -> None:
    _drive(minimal_project)
    _placeholder_media(minimal_project)
    compat.assert_workspace(minimal_project)
    compat.assert_project_roundtrip(minimal_project)


def _toggle_captions(project: EpisodeProject) -> None:
    project.timeline.program.captions = project.timeline.program.captions.model_copy(
        update={"enabled": not project.timeline.program.captions.enabled}
    )


def _set_storage(project: EpisodeProject) -> None:
    source = project.sources[-1]
    project.sources[-1] = source.model_copy(
        update={"storage": source.storage.model_copy(update={"bookmark": "moved"})}
    )


def test_history_diff_names_a_caption_only_and_a_camera_file_only_step(
    minimal_project: Path,
) -> None:
    _drive(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate("before captions", "after captions", _toggle_captions)
    ws.mutate("before storage", "after storage", _set_storage)
    service = HistoryService(ProjectWorkspace.open(minimal_project))
    captions = service.diff(
        from_index=_index(minimal_project, "after pin"),
        to_index=_index(minimal_project, "after captions"),
    )
    assert captions.diff["video"] == {
        "cameras_changed": False,
        "shots_changed": False,
        "overlays_captions_changed": True,
        "sources_video_changed": False,
    }
    assert "overlays, captions or outputs changed" in captions.summary
    assert "shot list changed" not in captions.summary
    storage = service.diff(
        from_index=_index(minimal_project, "after captions"),
        to_index=_index(minimal_project, "after storage"),
    )
    assert storage.diff["video"]["sources_video_changed"] is True
    assert "camera files changed" in storage.summary


def test_new_audio_on_a_show_without_video_is_no_change_to_camera_files(
    minimal_project: Path, sample_wav: Path, tmp_path: Path
) -> None:
    EpisodeService(ProjectWorkspace.open(minimal_project)).add_track("host", str(sample_wav))
    ws = ProjectWorkspace.open(minimal_project)
    before = ws.project.history.head_id()
    again = tmp_path / "again.wav"
    again.write_bytes(sample_wav.read_bytes())
    EpisodeService(ws).set_track_media("host", str(again))
    preview = HistoryService(ProjectWorkspace.open(minimal_project)).preview(
        entry_id=before, snapshot_id=None
    )
    assert "camera files changed" not in preview.summary

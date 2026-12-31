"""An export reads a camera file that its import left outside the project folder (#6038)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.test_video_export_service import HW_PROBE, _disk, _make_workspace
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.models.video import CameraMedia, MediaStorage, Shot
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import check_video_export_readiness, export_video_handoff
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.services.media._video_render_sources import resolve_camera_sources
from podcast_mcp.services.media.video_render import VideoRenderService
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


@pytest.fixture
def kept_in_place(tmp_path: Path) -> tuple[ProjectWorkspace, Path]:
    """An episode whose first camera file stays on a card outside the project."""
    ws = _make_workspace(tmp_path / "episode")
    source = ws.project.source_by_id("src_cam1")
    assert source is not None
    original = tmp_path / "card" / "cam1.mp4"
    original.parent.mkdir()
    (ws.path.parent / source.path).rename(original)
    fp = compute_quick_fp(original)
    source.path = str(original)
    source.storage = MediaStorage(mode="reference", quick_fp=fp.digest, size_bytes=fp.size_bytes)
    return ws, original


def _missing(ws: ProjectWorkspace) -> int:
    return check_video_export_readiness(
        ws, probe=HW_PROBE, disk_usage=_disk(10**11)
    ).missing_media_count


def test_a_camera_kept_in_place_exports(kept_in_place: tuple[ProjectWorkspace, Path]) -> None:
    ws, original = kept_in_place
    assert _missing(ws) == 0
    assert resolve_camera_sources(ws, ws.path.parent)["src_cam1"] == original
    export_video_handoff(ws, fmt="fcpxml", output_path="show.fcpxml")
    assert original.as_uri() in (ws.path.parent / "export/show.fcpxml").read_text("utf-8")


def test_only_the_imported_file_counts(kept_in_place: tuple[ProjectWorkspace, Path]) -> None:
    ws, original = kept_in_place
    source = ws.project.source_by_id("src_cam1")
    assert source is not None and source.storage is not None

    def refusal() -> str:
        assert _missing(ws) == 1
        with pytest.raises(CodedValueError) as refused:
            camera_source_path(ws.path.parent, source, "cam1")
        assert refused.value.code in ("missing_media", "invalid_path")
        assert str(original.parent) not in str(refused.value)
        return str(refused.value)

    data = original.read_bytes()
    original.write_bytes(data + b"edited")
    assert "changed since it was imported" in refusal()
    original.unlink()
    assert "not where it was imported from" in refusal()

    real = original.with_name("real.mp4")
    real.write_bytes(data)
    original.symlink_to(real)
    assert "not where it was imported from" in refusal()

    # A copy has to be inside the project, whatever its path says.
    original.unlink()
    original.write_bytes(data)
    source.storage.mode = "copy"
    refusal()


def test_a_copy_in_the_project_that_a_tool_wrote_into_does_not_export(
    kept_in_place: tuple[ProjectWorkspace, Path],
) -> None:
    ws, original = kept_in_place
    source = ws.project.source_by_id("src_cam1")
    assert source is not None and source.storage is not None
    source.path, source.storage.mode = "raw/video/cam1.mp4", "copy"
    copy = ws.path.parent / source.path
    copy.write_bytes(original.read_bytes())
    assert camera_source_path(ws.path.parent, source, "cam1") == copy
    copy.write_bytes(original.read_bytes() + b"title=Take 3")
    assert _missing(ws) == 1
    with pytest.raises(CodedValueError, match="changed since it was imported"):
        camera_source_path(ws.path.parent, source, "cam1")


def test_an_original_that_cannot_be_reached_counts_as_missing(
    kept_in_place: tuple[ProjectWorkspace, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, original = kept_in_place
    is_file = Path.is_file

    def denied(path: Path) -> bool:
        if path == original:
            raise PermissionError(13, "denied", str(path))
        return is_file(path)

    monkeypatch.setattr(Path, "is_file", denied)
    assert _missing(ws) == 1


def test_only_files_that_the_show_shows_have_to_be_there(
    kept_in_place: tuple[ProjectWorkspace, Path],
) -> None:
    ws, original = kept_in_place
    root = ws.path.parent
    program = ws.project.timeline.program
    end = program.shots[-1].end
    original.rename(original.with_name("away.mp4"))
    with pytest.raises(CodedValueError, match=r"Files of .+ are missing"):
        resolve_camera_sources(ws, root)

    program.shots = [Shot(id="only", start=0.0, end=end, cam="cam2")]
    assert _missing(ws) == 0
    assert "src_cam1" not in resolve_camera_sources(ws, root)

    # A clip needs only what it shows itself.
    program.shots = [
        Shot(id="s1", start=0.0, end=end / 2, cam="cam2"),
        Shot(id="s2", start=end / 2, end=end, cam="cam1"),
    ]
    assert _missing(ws) == 1
    assert "src_cam1" not in resolve_camera_sources(ws, root, (0.0, end / 2))
    with pytest.raises(CodedValueError):
        resolve_camera_sources(ws, root, (0.0, end))


def test_a_clip_with_an_unsynced_camera_is_refused(
    kept_in_place: tuple[ProjectWorkspace, Path],
) -> None:
    ws, _original = kept_in_place
    guest = ws.project.timeline.cameras[1]
    guest.media[0].sync.clear()
    service = VideoRenderService(probe=HW_PROBE)
    first, second = ws.project.timeline.program.shots
    first.also, second.also = [], []
    service.check_project_social_clip(ws, "c", first.start, first.end)
    with pytest.raises(CodedValueError, match=f"First sync {guest.label} in Cameras"):
        service.check_project_social_clip(ws, "c", first.start, second.start + 5.0)
    service.check_project_social_clip(ws, "c", first.start, second.start + 0.02)
    first.also = [guest.id]
    with pytest.raises(CodedValueError, match="First sync"):
        service.check_project_social_clip(ws, "c", first.start, first.end)
    guest.media.clear()
    with pytest.raises(CodedValueError, match=f"{guest.label} has no video"):
        service.check_project_social_clip(ws, "c", first.start, first.end)

    # A second recording without a sync doesn't matter where the first one has the picture.
    first.also = []
    host = ws.project.timeline.cameras[0]
    host.media.append(CameraMedia(id="m_later", source_id="src_cam2"))
    service.check_project_social_clip(ws, "c", first.start, first.end)


def test_files_that_no_shot_can_use_are_still_named_when_all_are_away(
    kept_in_place: tuple[ProjectWorkspace, Path],
) -> None:
    ws, original = kept_in_place
    for camera in ws.project.timeline.cameras:
        camera.media[0].sync.clear()
    original.unlink()
    assert _missing(ws) == 0
    (ws.path.parent / "raw/video/cam2.mp4").unlink()
    assert _missing(ws) == 2
    with pytest.raises(CodedValueError, match="Find them again in Cameras"):
        resolve_camera_sources(ws, ws.path.parent)


def test_a_file_the_sound_cannot_place_stops_an_export_only_where_a_picture_lacks(
    kept_in_place: tuple[ProjectWorkspace, Path],
) -> None:
    ws, _original = kept_in_place
    project = ws.project
    guest = project.timeline.cameras[1]
    source = project.source_by_id(guest.media[0].source_id)
    assert source is not None and source.video is not None
    test_shot = source.model_copy(update={"id": "test_shot"})
    project.sources.append(test_shot)
    guest.media.append(CameraMedia(id="extra", source_id="test_shot", label="C0000.MP4"))

    def blockers() -> str:
        return " ".join(check_video_export_readiness(ws, probe=HW_PROBE).episode_blockers)

    assert "sync" not in blockers()
    # Before the first cut the first camera is the show, and the others' files don't matter.
    shots, project.timeline.program.shots = project.timeline.program.shots, []
    assert "sync" not in blockers()
    project.timeline.cameras.reverse()
    assert "sync" not in blockers()
    project.timeline.program.shots = shots
    # Now the file in sync ends before the show does.
    source.video.duration_sec = source.duration_sec = project.timeline.program.shots[-1].end - 5.0
    assert f"First sync {guest.label} (C0000.MP4) in Cameras." in blockers()
    project.timeline.program.shots = []
    assert f"First sync {guest.label} (C0000.MP4) in Cameras." in blockers()
    # A recorded take's segment is called by its place, since its label is data.
    guest.media[1].kind = "segment"
    assert "(Part 2) in Cameras." in blockers()

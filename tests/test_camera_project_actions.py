"""Cameras in a show whose tracks, versions, copies and folders change (#6034, #6033)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.test_camera_cli import _cli, _in, _tool
from tests.test_camera_sound_sync import _camera, ws
from tests.test_storage_video import (
    _dispatcher_grant,
    _edit,
    episode,
    freed,
    host,
    profiles,
    show,
    store,
)
from tests.test_video_sound_sync import heard, lead_part

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.video import Overlay
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.app.recent_projects import duplicate_project
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.services.media import camera_sound_sync, storage_record, sync_cameras_from_sound
from podcast_mcp.services.media._video_render_overlays import resolve_overlay_media
from podcast_mcp.services.media.storage_profiles import ByoProfileError, ByoProfileStore
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import SourceReleasedError

__all__ = ["_dispatcher_grant", "episode", "freed", "host", "profiles", "show", "store", "ws"]


def _videos(ws: ProjectWorkspace) -> list[str]:
    return sorted(p.name for p in (ws.path.parent / "raw" / "video").iterdir())


def test_a_track_that_a_camera_follows_says_what_to_do_first(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    done = _in(ws, _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0))), "--label", "Ann")
    with pytest.raises(CodedValueError, match="The camera Ann follows this track"):
        EpisodeService(ProjectWorkspace.open(ws.path)).remove_track("host")
    _cli(ws, "remove", "--camera", done["camera_id"])
    with write_grant(WriteGrantKind.DISPATCHER):
        EpisodeService(ProjectWorkspace.open(ws.path)).remove_track("host")
    assert not load_project(ws.path).tracks


def test_a_name_title_keeps_its_name_when_its_track_goes(ws: ProjectWorkspace) -> None:
    def titled(project: EpisodeProject) -> None:
        project.timeline.program.overlays = [
            Overlay(id="t1", kind="lower_third", start=1.0, end=4.0, ref="host"),
            Overlay(id="t2", kind="lower_third", start=5.0, end=8.0, ref="host", name="Dr. Host"),
        ]

    _edit(ws.path, titled)
    with write_grant(WriteGrantKind.DISPATCHER):
        EpisodeService(ProjectWorkspace.open(ws.path)).remove_track("host")
    titles = load_project(ws.path).timeline.program.overlays
    assert [title.name for title in titles] == ["Host", "Dr. Host"]


def test_a_camera_that_comes_in_again_makes_no_second_copy(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    clip = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    copy = ("--storage", "copy")
    first = _in(ws, clip, *copy)
    _cli(ws, "remove", "--camera", first["camera_id"])
    kept = ws.path.parent / "raw" / "video" / "ann.mov"
    for path in (clip, kept):
        again = _in(ws, path, *copy, "--label", path.parent.name)
        assert again["media"][0]["path"] == "raw/video/ann.mov"
        assert again["media"][0]["storage_mode"] == "copy"
        assert again["media"][0]["sha256"] == first["media"][0]["sha256"]
    other = _camera(tmp_path / "card" / "ann.mov", heard(lead_part(20.0, 70.0)))
    _in(ws, other, *copy, "--label", "Bob")
    assert len(_videos(ws)) == 2
    assert {row["files"][0]["state"] for row in _tool(ws)["cameras"]} == {"present"}


def test_an_older_version_finds_a_camera_that_was_collected_since(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    clip = _camera(tmp_path / "card" / "ann.mov", heard(lead_part(10.0, 60.0)))
    done = _in(ws, clip)
    kept = ws.path.parent / "raw" / "video" / "ann.mov"

    def collect(project: EpisodeProject) -> None:
        source = project.source_by_id(done["media"][0]["source_id"])
        assert source is not None and source.storage is not None
        source.path = "raw/video/ann.mov"
        source.storage = source.storage.model_copy(update={"mode": "copy"})

    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(clip.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace.open(ws.path).mutate("before collect", "after collect", collect)
        history = HistoryService(ProjectWorkspace.open(ws.path))
        history.undo()  # the original is still there, so the show goes back to it
        assert load_project(ws.path).source_by_id(done["media"][0]["source_id"]).path == str(clip)
        history = HistoryService(ProjectWorkspace.open(ws.path))
        history.redo()
        clip.unlink()
        HistoryService(ProjectWorkspace.open(ws.path)).undo()
        assert _tool(ws)["cameras"][0]["files"][0]["state"] == "present"
        HistoryService(ProjectWorkspace.open(ws.path)).redo()  # and nothing was lost by that
    assert _tool(ws)["cameras"][0]["files"][0]["state"] == "present"


def test_a_copy_of_a_show_keeps_the_bucket_that_has_its_originals(
    freed: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_record, "ByoProfileStore", lambda: profiles)
    (name,) = {remote.profile for remote in storage_record.freed_remotes(load_project(freed))}
    copy, _ = duplicate_project(freed)
    assert set(profiles.holds(name)) == {str(freed.resolve()), str(copy.resolve())}


def test_lining_up_fetches_the_recording_that_a_camera_follows(freed: Path) -> None:
    def has_camera(project: EpisodeProject) -> None:
        camera = project.source_by_id("cam")
        assert camera is not None and camera.storage is not None
        (freed.parent / camera.path).write_bytes(b"not a video")
        fp = compute_quick_fp(freed.parent / camera.path).digest
        camera.storage = camera.storage.model_copy(update={"remote": None, "quick_fp": fp})

    _edit(freed, has_camera)
    lead = freed.parent / load_project(freed).tracks[0].media.path
    assert not lead.exists()
    assert len(sync_cameras_from_sound(freed, remeasure=True).not_heard) == 1
    assert lead.is_file()


def test_a_freed_clip_over_the_picture_says_where_it_is(freed: Path) -> None:
    def broll(project: EpisodeProject) -> None:
        project.timeline.program.overlays = [
            Overlay(id="b", kind="broll", start=0.0, end=2.0, ref="cam")
        ]

    _edit(freed, broll)
    project = load_project(freed)
    (overlay,) = project.timeline.program.overlays
    with pytest.raises(CodedValueError, match="only in your bucket") as said:
        resolve_overlay_media(project, freed.parent, overlay, (1920, 1080, "16:9"), (0.0, 2.0))
    assert said.value.code == "source_released"


def test_a_recording_that_can_not_be_fetched_stops_no_other_camera(
    freed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline(*_args: object, **_more: object) -> None:
        raise SourceReleasedError("the bucket is offline")

    monkeypatch.setattr(camera_sound_sync, "restore_freed", offline)
    monkeypatch.setattr(camera_sound_sync, "camera_source_path", lambda *_: freed)
    done = sync_cameras_from_sound(freed, remeasure=True)
    assert len(done.missing) == 1 and not done.synced


def test_a_show_whose_bucket_list_is_broken_can_be_duplicated(
    freed: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        raise ByoProfileError("unreadable", code="storage_profiles_unreadable")

    monkeypatch.setattr(profiles, "get", broken)
    monkeypatch.setattr(storage_record, "ByoProfileStore", lambda: profiles)
    copy, _ = duplicate_project(freed)
    assert copy.is_file()

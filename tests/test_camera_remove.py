"""Taking a camera, or one of its files, out of the project (#6033)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.test_video_export_service import _make_workspace
from tests.test_video_ingest_routes import _make_client

from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.models.video import CameraMedia, FrameBox, Shot
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import remove_camera
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture
def ws(tmp_path: Path) -> ProjectWorkspace:
    return _make_workspace(tmp_path)


def _change(ws: ProjectWorkspace, change) -> None:
    submit_system_mutation(ws, "setup", change, mode="mutate", client_id="system:test")


def _sources(ws: ProjectWorkspace) -> set[str]:
    return {source.id for source in ws.project.sources}


def test_one_file_goes_and_an_undo_has_it_back(ws: ProjectWorkspace) -> None:
    def add_file(project: EpisodeProject) -> None:
        source = project.source_by_id("src_cam1")
        assert source is not None
        project.sources.append(source.model_copy(update={"id": "later"}))
        camera = project.timeline.cameras[0]
        camera.media.append(CameraMedia(id="later_m", source_id="later"))

    _change(ws, add_file)
    shots = ws.project.timeline.program.shots
    gone = remove_camera(ws, camera_id="cam1", media_id="later_m")
    assert (gone.media_ids, gone.camera_removed) == (("later_m",), False)
    assert [media.id for media in ws.project.timeline.cameras[0].media] == ["cam1_m1"]
    assert "later" not in _sources(ws)
    assert ws.project.timeline.program.shots == shots
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.timeline.cameras[0].media[-1].id == "later_m"
    assert "later" in _sources(ws)
    with pytest.raises(CodedValueError, match="has no media 'nope'"):
        remove_camera(ws, camera_id="cam1", media_id="nope")


def test_shots_of_a_camera_that_goes_get_another_one(ws: ProjectWorkspace) -> None:
    def cut_by_hand(project: EpisodeProject) -> None:
        box = FrameBox(aspect="9:16", cx=0.4, cy=0.5, zoom=1.2)
        program = project.timeline.program
        program.director.enabled = False
        program.shots = [
            Shot(id="a", start=0, end=10, cam="cam1"),
            Shot(id="b", start=10, end=20, cam="cam2", also=["cam1"]),
            Shot(id="c", start=20, end=30, cam="cam1", source="pinned", framing={"9:16": box}),
            Shot(id="d", start=30, end=40, cam="cam1", also=["cam2"], reviewed=True),
        ]

    _change(ws, cut_by_hand)
    media = ws.project.timeline.cameras[0].media[-1].id
    # Its last file takes the camera with it.
    gone = remove_camera(ws, camera_id="cam1", media_id=media)
    assert gone.camera_removed
    assert "cam1" not in {camera.id for camera in ws.project.timeline.cameras}
    shots = ws.project.timeline.program.shots
    assert [(shot.id, shot.cam, shot.also) for shot in shots] == [
        (name, "cam2", []) for name in "abcd"
    ]
    assert [(shot.source, shot.framing, shot.reviewed) for shot in shots] == [
        ("auto", None, False)
    ] * 4


def test_the_director_cuts_again_only_where_the_camera_was_seen(ws: ProjectWorkspace) -> None:
    def add_a_third_camera(project: EpisodeProject) -> None:
        camera = project.timeline.cameras[1].model_copy(deep=True, update={"id": "cam3"})
        camera.media[0].id = "third"
        project.timeline.cameras.append(camera)
        track = project.timeline.tracks[0].id
        project.timeline.clips = [
            Clip(id="talk", track_id=track, source_start=0, source_end=60, timeline_start=0)
        ]
        program = project.timeline.program
        program.director.enabled = True
        program.shots = [
            Shot(id="seen", start=0, end=20, cam="cam2", reason="active_speaker"),
            Shot(id="gone", start=20, end=40, cam="cam3", also=["cam2"]),
            Shot(id="kept", start=40, end=60, cam="cam2", reason="active_speaker"),
        ]

    _change(ws, add_a_third_camera)
    remove_camera(ws, camera_id="cam3")
    shots = ws.project.timeline.program.shots
    assert [(s.id, s.start, s.end, s.cam) for s in shots if s.id in ("seen", "kept")] == [
        ("seen", 0, 20, "cam2"),
        ("kept", 40, 60, "cam2"),
    ]
    # The track in between is that of cam1, so the director gives it that picture.
    between = [shot for shot in shots if 20 <= shot.start < 40]
    assert "cam1" in {shot.cam for shot in between}


def test_a_clip_keeps_its_sound_and_the_last_camera_ends_the_show(ws: ProjectWorkspace) -> None:
    def clip_the_sound(project: EpisodeProject) -> None:
        project.timeline.program.director.enabled = True
        track = project.timeline.tracks[0].id
        clip = Clip(
            id="room", track_id=track, source_id="src_cam1", source_start=0, source_end=5,
            timeline_start=0,
        )  # fmt: skip
        project.timeline.clips.append(clip)

    _change(ws, clip_the_sound)
    remove_camera(ws, camera_id="cam1")
    assert "src_cam1" in _sources(ws)
    for camera in list(ws.project.timeline.cameras):
        remove_camera(ws, camera_id=camera.id)
    program = ws.project.timeline.program
    assert (ws.project.timeline.cameras, program.shots, program.director.enabled) == ([], [], False)


def test_the_route_removes_and_refuses(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _app = _make_client(served_project=ws.path)
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    assert client.post("/api/video/cameras/cam1/remove", json={}).status_code == 403
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    assert client.post("/api/video/cameras/cam9/remove", json={}).status_code == 400
    answer = client.post("/api/video/cameras/cam1/remove", json={})
    assert answer.status_code == 200, answer.text
    assert answer.json()["camera_removed"] is True
    assert "cam1" not in client.get("/api/video/cameras").text

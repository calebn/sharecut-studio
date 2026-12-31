from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.video_fixtures import (
    TALK_SEC,
    TALK_TURN_SEC,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    sync_to,
    talk_project,
    talk_words,
)

from actors import HOST_AGENT, guest_actor
from hold_support import held_items, hold, host_reply
from podcast_mcp.edits.program_direct import locks, redirect_after_edit
from podcast_mcp.edits.speaker_split import SplitMediaIdentity, split_track_by_speaker
from podcast_mcp.engines.camera_frame import camera_syncs
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.gui.routes.video_ingest import _camera_view
from podcast_mcp.models import (
    EpisodeProject,
    Program,
    TimelineComment,
    TrackRole,
    Transcript,
    load_project,
    save_project,
)
from podcast_mcp.models.video import camera_name
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import program_view
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.host_submit import (
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.media import apply_camera_label
from podcast_mcp.services.media.camera_sync import SyncEvidence, sync_camera_to_track
from podcast_mcp.util.coded_error import CodedError
from ripple_helpers import ripple_cut

pytestmark = pytest.mark.agent_review_required

REPLY_KEYS = {
    "changed",
    "switch_count",
    "summary",
    "history_head_id",
    "edit_head_id",
    "shot_id",
    "shot_start_sec",
    "shot_end_sec",
}


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.meta.workspace_dir = str(tmp_path.resolve())
    return save_project(project)


def _manual(tmp_path: Path) -> Path:
    return _saved(tmp_path, talk_project(enabled=False))


def _send(path: Path, command: str, payload: dict[str, Any]) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _program(path: Path) -> Program:
    return load_project(path).timeline.program


def _entries(path: Path) -> int:
    return len(load_project(path).history.entries)


def _undo(path: Path) -> None:
    head = load_project(path).history.head_id()
    submit_host_document_command(path, "UndoHistory", {"expected_head_id": head})


def _types(path: Path) -> list[str]:
    return [row["type"] for row in DocumentSyncService.open(str(path)).store.commands_after(0)]


def _refused(path: Path, command: str, payload: dict[str, Any]) -> str:
    with pytest.raises(CodedError) as raised:
        _send(path, command, payload)
    return raised.value.code


def test_auto_directs_the_show_in_one_undo_step(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    before = _program(path)

    reply = _send(path, "SetProgramMode", {"mode": "auto"})

    assert set(reply) == REPLY_KEYS
    assert reply["changed"] is True
    assert reply["summary"] == f"Director made {reply['switch_count']} switches"
    after = _program(path)
    assert after.director.enabled is True
    assert after.shots != before.shots
    assert reply["history_head_id"] == load_project(path).history.head_id()
    assert _types(path) == ["SetProgramMode"]
    _undo(path)
    assert _program(path).model_dump_json() == before.model_dump_json()


def test_the_same_mode_twice_changes_nothing_the_second_time(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    entries, program = _entries(path), _program(path).model_dump_json()

    again = _send(path, "SetProgramMode", {"mode": "auto"})

    assert again["changed"] is False
    assert _entries(path) == entries
    assert _program(path).model_dump_json() == program


def test_manual_keeps_the_shots_as_they_are(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    directed = _program(path).shots

    reply = _send(path, "SetProgramMode", {"mode": "manual"})

    assert reply["changed"] is True
    assert _program(path).director.enabled is False
    assert _program(path).shots == directed


def test_auto_without_cameras_is_refused(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    project.timeline.cameras = []
    path = _saved(tmp_path, project)
    assert _refused(path, "SetProgramMode", {"mode": "auto"}) == "project_has_no_video"


def test_director_settings_on_an_audio_only_project_are_refused(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    project.timeline.cameras = []
    path = _saved(tmp_path, project)
    entries = _entries(path)
    assert _refused(path, "SetDirectorParams", {"min_shot_sec": 3.0}) == "project_has_no_video"
    assert _entries(path) == entries


def test_a_program_mode_with_an_unknown_field_is_refused(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    assert _refused(path, "SetProgramMode", {"mode": "auto", "x": 1}) == "invalid_payload"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({}, "director_params_empty"),
        ({"min_shot_sec": 4.0, "max_shot_sec": 6.0}, "invalid_director_params"),
        ({"max_shot_sec": 1.5}, "invalid_director_params"),
        ({"min_shot_sec": -1.0}, "invalid_payload"),
        ({"cut_lead": 0.1}, "invalid_payload"),
    ],
)
def test_bad_director_settings_are_refused(tmp_path: Path, payload: dict, code: str) -> None:
    path = _manual(tmp_path)
    before = _program(path).model_dump_json()
    assert _refused(path, "SetDirectorParams", payload) == code
    assert _program(path).model_dump_json() == before


def test_a_recut_window_change_alone_does_not_re_direct(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    shots = _program(path).shots

    reply = _send(path, "SetDirectorParams", {"recut_window_sec": 8.0})

    assert reply["changed"] is True
    assert _program(path).director.recut_window_sec == 8.0
    assert _program(path).shots == shots


def test_a_shot_length_change_in_auto_re_directs_around_locked_shots(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    project = load_project(path)
    shots = project.timeline.program.shots
    shots[3] = shots[3].model_copy(update={"source": "pinned"})
    shots[7] = shots[7].model_copy(update={"reviewed": True})
    save_project(project)
    kept = [shots[3], shots[7]]

    reply = _send(path, "SetDirectorParams", {"min_shot_sec": 3.0, "max_shot_sec": 8.0})

    after = _program(path).shots
    assert reply["changed"] is True
    assert after != shots
    assert all(s in after for s in kept)
    assert max(s.end - s.start for s in after if s.source == "auto") <= 8.0 + 1e-6


def _with_a_wide(tmp_path: Path) -> Path:
    """Two people with a camera each, and a third camera that films both of them."""
    project = talk_project(enabled=False)
    both = media_file("camC-m0", sync_to("camC-m0", "lead-0"))
    camera, sources = make_camera("camC", [both], track_id="track-0")
    project.timeline.cameras.append(camera)
    project.sources.extend(sources)
    return _saved(tmp_path, project)


def test_a_wide_camera_breaks_up_long_shots_and_is_nobodys_own_angle(tmp_path: Path) -> None:
    path = _with_a_wide(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    _send(path, "SetDirectorParams", {"min_shot_sec": 1.0, "max_shot_sec": 4.0})
    shots = _program(path).shots
    assert "camC" not in {shot.cam for shot in shots}

    reply = _send(path, "SetCameraWide", {"camera_id": "camC", "wide": True})

    assert set(reply) == REPLY_KEYS
    assert reply["changed"] is True
    project = load_project(path)
    assert [cam.wide for cam in project.timeline.cameras] == [False, False, True]
    covers = {shot.reason for shot in project.timeline.program.shots if shot.cam == "camC"}
    assert covers == {"monologue_cutaway"}
    entries = _entries(path)
    assert _send(path, "SetCameraWide", {"camera_id": "camC", "wide": True})["changed"] is False
    assert _entries(path) == entries
    _undo(path)
    assert not load_project(path).timeline.cameras[2].wide
    assert _program(path).shots == shots


def test_a_wide_camera_in_manual_keeps_the_shots(tmp_path: Path) -> None:
    path = _with_a_wide(tmp_path)
    shots = _program(path).shots
    assert _send(path, "SetCameraWide", {"camera_id": "camC", "wide": True})["changed"] is True
    assert _program(path).shots == shots
    assert _refused(path, "SetCameraWide", {"camera_id": "x", "wide": True}) == "camera_not_found"


def test_a_camera_gets_another_name_in_one_undo_step(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    before = _program(path)

    def labels() -> list[str]:
        return [cam.label for cam in load_project(path).timeline.cameras]

    reply = _send(path, "SetCameraLabel", {"camera_id": "camB", "label": "  Side cam "})

    assert set(reply) == REPLY_KEYS
    assert reply["changed"] is True
    assert labels() == ["camA", "Side cam"]
    assert _program(path) == before  # nothing is cut again
    assert [cam.label for cam in program_view(load_project(path)).cameras] == ["camA", "Side cam"]
    entries = _entries(path)
    assert _send(path, "SetCameraLabel", {"camera_id": "camB", "label": "Side cam"})["changed"] is (
        False
    )
    assert _entries(path) == entries
    _undo(path)
    assert labels() == ["camA", "camB"]


def test_two_cameras_can_share_a_name_and_messages_tell_them_apart(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    for camera in ("camA", "camB"):
        _send(path, "SetCameraLabel", {"camera_id": camera, "label": "Ann"})
    cameras = load_project(path).timeline.cameras
    assert [camera_name(cam, cameras) for cam in cameras] == ["Ann (camera 1)", "Ann (camera 2)"]


@pytest.mark.parametrize(
    ("camera", "label", "said"),
    [
        ("camB", " ", "Type a name for the camera."),
        ("camB", "\u200b\u200f \u3164\ufe0f\n", "Type a name for the camera."),
        ("camB", "n" * 101, "This name is too long. Use up to 100 characters."),
        ("nobody", "Ann", "No camera nobody."),
    ],
)
def test_a_name_that_can_not_be_used_is_refused_in_words(
    tmp_path: Path, camera: str, label: str, said: str
) -> None:
    path = _manual(tmp_path)
    with pytest.raises(CodedError) as refused:
        _send(path, "SetCameraLabel", {"camera_id": camera, "label": label})
    assert str(refused.value) == said
    with pytest.raises(CodedError, match="can't be saved"):
        apply_camera_label(load_project(path), "camB", "a\ud800")


@pytest.mark.parametrize(
    ("typed", "saved"),
    [
        ("Ann\r\n Side\u2028cam\x00", "Ann Side cam"),
        ("Ann\uffff", "Ann"),
        # Marks that a name from right to left or an emoji needs.
        ("\u200fדנה (Side)\u200e", "\u200fדנה (Side)\u200e"),
        ("👩\u200d💻", "👩\u200d💻"),
    ],
)
def test_a_name_stays_on_one_line_and_keeps_its_marks(
    tmp_path: Path, typed: str, saved: str
) -> None:
    path = _manual(tmp_path)
    _send(path, "SetCameraLabel", {"camera_id": "camB", "label": typed})
    assert load_project(path).timeline.cameras[1].label == saved


def test_a_held_name_goes_only_to_the_camera_it_was_meant_for(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    svc = DocumentSyncService.open(path)
    names = {"camera_id": "camB", "instead_of": "camB"}
    held = hold(svc, "SetCameraLabel", label="Bobby", **names)
    (item,) = held_items(svc)
    assert item.command_proposal.summary == "Rename camera camB to Bobby"
    # The free id is another camera's by now.
    _send(path, "SetCameraLabel", {"camera_id": "camB", "label": "Cleo"})

    svc = DocumentSyncService.open(path)
    result = host_reply(svc, "ApproveEdits", ids=[held], hold_blocked=True)["review_result"]
    assert result["approved_ids"] == []
    assert [row["reason"] for row in result["held"]] == [
        "This camera is called Cleo now, so it keeps that name. "
        "If it is the one you mean, rename it again."
    ]
    assert load_project(path).timeline.cameras[1].label == "Cleo"
    assert _refused(path, "SetCameraLabel", {**names, "label": "Bobby"}) == "camera_name_changed"
    names["instead_of"] = "Cleo"
    assert _send(path, "SetCameraLabel", {**names, "label": "Bobby"})["changed"] is True
    assert _send(path, "SetCameraLabel", {**names, "label": "Bobby"})["changed"] is False


def test_a_name_with_a_tab_or_a_line_break_is_known_again_at_the_next_rename(
    tmp_path: Path,
) -> None:
    path = _manual(tmp_path)
    pasted = "Ann\t Side\ncam"
    _send(path, "SetCameraLabel", {"camera_id": "camB", "label": pasted})
    names = {"camera_id": "camB", "label": "Bobby", "instead_of": pasted}
    assert _send(path, "SetCameraLabel", names)["changed"] is True
    assert load_project(path).timeline.cameras[1].label == "Bobby"

    # A file that another build wrote can hold such a name.
    project = load_project(path)
    project.timeline.cameras[1].label = pasted
    apply_camera_label(project, "camB", "Cleo", instead_of="Ann Side cam")
    assert project.timeline.cameras[1].label == "Cleo"


def test_a_request_to_rename_a_camera_says_both_names() -> None:
    describe = COMMANDS["SetCameraLabel"].describe
    payload = {"camera_id": "cam-1", "label": " Bobby\n"}
    assert describe({**payload, "instead_of": "Ann"}).text == "Rename camera Ann to Bobby"
    assert describe({**payload, "instead_of": ""}).text == "Rename camera cam-1 to Bobby"
    assert describe(payload).text == "Rename camera cam-1 to Bobby"


def _split_mic(tmp_path: Path) -> Path:
    """Two cameras on one microphone, whose two people were then split into a lane each."""
    cameras = [
        make_camera(cam, [media_file(f"{cam}-m0", sync_to(f"{cam}-m0"))])
        for cam in ("camA", "camB")
    ]
    project = lane_project([lane_clip("c0", 0.0, 0.0, TALK_SEC)], cameras=cameras)
    project.transcripts = [Transcript(track_id="track-0", words=talk_words(0, tracks=1))]
    turns = tuple(
        SpeakerTurn(i * TALK_TURN_SEC, (i + 1) * TALK_TURN_SEC, (i % 2,), 0.9) for i in range(30)
    )
    media = project.timeline.tracks[0].media
    assert media is not None
    split_track_by_speaker(
        project,
        "track-0",
        SpeakerAttribution(2, 600.0, turns, "test", "enroll"),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ann", "Ben"],
    )
    return _saved(tmp_path, project)


def test_after_a_speaker_split_a_camera_can_follow_the_new_lane(tmp_path: Path) -> None:
    path = _split_mic(tmp_path)
    ben = load_project(path).timeline.tracks[1].id
    _send(path, "SetProgramMode", {"mode": "auto"})
    before = _program(path).shots

    def on_screen(at: float) -> str:
        return next(shot.cam for shot in _program(path).shots if shot.start <= at < shot.end)

    assert on_screen(23.0) == "camA"  # Ben talks, and no camera is his

    reply = _send(path, "SetCameraFollows", {"camera_id": "camB", "track_id": ben})

    assert set(reply) == REPLY_KEYS
    assert reply["changed"] is True
    project = load_project(path)
    camera = project.timeline.cameras[1]
    assert (camera.follows_track_id, list(camera_syncs(project, camera))) == (ben, ["camB-m0"])
    assert [on_screen(at) for at in (3.0, 23.0, 43.0, 63.0)] == ["camA", "camB", "camA", "camB"]
    entries = _entries(path)
    again = _send(path, "SetCameraFollows", {"camera_id": "camB", "track_id": ben})
    assert (again["changed"], _entries(path)) == (False, entries)
    _undo(path)
    assert load_project(path).timeline.cameras[1].follows_track_id == "track-0"
    assert _program(path).shots == before


def test_a_camera_on_another_recording_waits_for_a_sync_and_keeps_its_old_one(
    tmp_path: Path,
) -> None:
    path = _saved(tmp_path, talk_project())
    rows = load_project(path).timeline.cameras[1].media[0].sync

    _send(path, "SetCameraFollows", {"camera_id": "camB", "track_id": "track-0"})

    project = load_project(path)
    camera = project.timeline.cameras[1]
    assert camera.media[0].sync == rows
    assert camera_syncs(project, camera) == {}
    assert [row.synced for row in program_view(project).cameras] == [True, False]
    (media,) = _camera_view(project, camera, tmp_path).media
    assert (media.synced, [row.synced for row in media.sync]) == (False, [False])
    assert {shot.cam for shot in project.timeline.program.shots} == {"camA"}
    pin = {"cam": "camB", "start": 2.0, "end": 4.0}
    assert _refused(path, "PinShot", pin) == "camera_unsynced"
    _send(path, "SetCameraFollows", {"camera_id": "camB", "track_id": "track-1"})
    assert _send(path, "PinShot", pin)["changed"] is True


def test_a_moved_camera_can_be_lined_up_with_its_new_recording(tmp_path: Path) -> None:
    project = talk_project()
    media = project.timeline.cameras[1].media[0]
    media.sync[0].id = "camB-m0_sync"
    path = _saved(tmp_path, project)
    _send(path, "SetCameraFollows", {"camera_id": "camB", "track_id": "track-0"})

    sync_camera_to_track(
        ProjectWorkspace.open(path),
        camera_id="camB",
        media_id="camB-m0",
        evidence=SyncEvidence(manual_offset_sec=1.0),
    )

    project = load_project(path)
    camera = project.timeline.cameras[1]
    assert [(row.id, row.lead_source_id) for row in camera.media[0].sync] == [
        ("camB-m0_sync", "lead-1"),
        ("camB-m0_sync_1", "lead-0"),
    ]
    (used,) = camera_syncs(project, camera)["camB-m0"]
    assert used.lead_source_id == "lead-0"


def test_a_recorded_part_stays_in_sync_while_its_take_is_cut_from_every_lane() -> None:
    project = talk_project()
    camera = project.timeline.cameras[1]
    camera.media[0].kind = "segment"
    project.timeline.clips[0].source_id = "lead-0"
    project.timeline.clips[1].source_id = "lead-0"
    assert list(camera_syncs(project, camera)) == ["camB-m0"]
    camera.media[0].kind = "file"
    assert camera_syncs(project, camera) == {}


def test_a_camera_moved_to_a_track_whose_recording_is_unknown_needs_a_sync() -> None:
    project = talk_project()
    project.sources = [source for source in project.sources if source.id != "lead-0"]
    camera = project.timeline.cameras[1]
    assert list(camera_syncs(project, camera)) == ["camB-m0"]
    camera.follows_track_id = "track-0"
    assert camera_syncs(project, camera) == {}


def test_an_unused_take_does_not_keep_a_moved_camera_in_sync() -> None:
    project = talk_project()
    camera = project.timeline.cameras[1]
    unused, _source = media_file("unused", sync_to("unused", "lead-9"))
    camera.media = [camera.media[0].model_copy(update={"kind": "segment"}), unused]
    unused.kind = "segment"
    assert list(camera_syncs(project, camera)) == ["camB-m0", "unused"]
    camera.follows_track_id = "track-0"
    assert camera_syncs(project, camera) == {}


def test_a_camera_follows_only_a_dialogue_track_and_manual_keeps_the_shots(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    music = project.timeline.tracks[1].model_copy(
        update={"id": "music", "label": "Music", "role": TrackRole.MUSIC}
    )
    project.timeline.tracks.append(music)
    path = _saved(tmp_path, project)
    shots, entries = _program(path).shots, _entries(path)
    for camera_id, track_id, code in (
        ("camB", "music", "invalid_arguments"),
        ("camB", "nobody", "invalid_arguments"),
        ("x", "track-0", "camera_not_found"),
    ):
        payload = {"camera_id": camera_id, "track_id": track_id}
        assert _refused(path, "SetCameraFollows", payload) == code
    assert _entries(path) == entries
    _send(path, "SetCameraFollows", {"camera_id": "camB", "track_id": "track-0"})
    assert _program(path).shots == shots


def test_a_host_agent_change_waits_for_the_host(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    before = _program(path).model_dump_json()
    known = {e.id for e in load_project(path).edit_decisions}

    DocumentSyncService.open(str(path)).submit(
        DocumentCommand(
            type="SetProgramMode",
            payload={"mode": "auto"},
            client_id="agent",
            client_seq=None,
            role="agent",
        ),
        actor=HOST_AGENT,
    )

    held = [e for e in load_project(path).edit_decisions if e.id not in known]
    assert _program(path).model_dump_json() == before
    assert len(held) == 1
    assert held[0].command_proposal is not None


@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_a_share_role_is_refused(tmp_path: Path, role: str) -> None:
    path = _manual(tmp_path)
    with pytest.raises(PermissionError) as raised:
        DocumentSyncService.open(str(path)).submit(
            DocumentCommand(
                type="SetDirectorParams",
                payload={"recut_window_sec": 8.0},
                client_id="guest",
                client_seq=1,
                role="guest",
            ),
            actor=guest_actor(capabilities_for_role(role)),
        )
    assert raised.value.code == "share_capability_required"


def _extra_camera(project: EpisodeProject, camera_id: str, *, rows: bool, duration: float) -> None:
    sync = [sync_to(f"{camera_id}-m0", "lead-0")] if rows else []
    camera, sources = make_camera(
        camera_id, [media_file(f"{camera_id}-m0", *sync, duration=duration)], track_id="track-0"
    )
    project.timeline.cameras.append(camera)
    project.sources.extend(sources)


def _rich(tmp_path: Path, *, enabled: bool = False) -> Path:
    project = talk_project(enabled=enabled)
    _extra_camera(project, "camShort", rows=True, duration=50.0)
    _extra_camera(project, "camLoose", rows=False, duration=700.0)
    return _saved(tmp_path, project)


def _shot(path: Path, shot_id: str):
    return next(s for s in _program(path).shots if s.id == shot_id)


def _edit(path: Path, change) -> None:
    project = load_project(path)
    change(project)
    save_project(project)


def _comment(shot_id_start: float) -> TimelineComment:
    return TimelineComment(
        id=f"c-{shot_id_start}",
        body="note",
        author="host",
        created_at="2026-12-01T00:00:00Z",
        timeline_start=shot_id_start,
        timeline_end=shot_id_start + 1.0,
    )


def _round_trip(path: Path, command: str, payload: dict[str, Any]) -> dict[str, Any]:
    before = _program(path).model_dump_json()
    sent = len(_types(path))
    reply = _send(path, command, payload)
    assert set(reply) >= REPLY_KEYS
    assert reply["changed"] is True
    assert _types(path)[sent:] == [command]
    _undo(path)
    assert _program(path).model_dump_json() == before
    return reply


def test_pin_splits_the_shot_and_is_one_undo_step(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    reply = _round_trip(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})
    assert reply["summary"] == f"Director made {reply['switch_count']} switches"

    _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})
    pinned = [s for s in _program(path).shots if s.source == "pinned"]
    assert [(s.start, s.end, s.cam, s.reason) for s in pinned] == [(2.0, 4.0, "camB", "manual_pin")]
    edges = [(s.start, s.end, s.cam) for s in _program(path).shots[:3]]
    assert edges == [(0.0, 2.0, "camA"), (2.0, 4.0, "camB"), (4.0, 6.0, "camA")]


def test_a_pin_overwrites_the_pin_a_reviewed_shot_and_a_commented_shot_under_it(
    tmp_path: Path,
) -> None:
    path = _manual(tmp_path)
    _send(path, "PinShot", {"cam": "camA", "start": 10.0, "end": 20.0})
    old = next(s.id for s in _program(path).shots if s.source == "pinned")
    _send(path, "PinShot", {"cam": "camB", "start": 5.0, "end": 30.0})
    shots = _program(path).shots
    assert old not in [s.id for s in shots]
    assert [(s.start, s.end, s.cam) for s in shots if s.source == "pinned"] == [(5.0, 30.0, "camB")]

    path = _manual(tmp_path / "reviewed")
    _send(path, "MarkShotsReviewed", {"shot_ids": ["shot-0010"]})
    _send(path, "PinShot", {"cam": "camB", "start": 57.0, "end": 63.0})
    kept = _shot(path, "shot-0010")
    assert (kept.start, kept.end, kept.reviewed) == (54.0, 57.0, True)

    path = _manual(tmp_path / "commented")
    _edit(path, lambda p: p.review.comments.append(_comment(91.0)))
    _send(path, "PinShot", {"cam": "camB", "start": 90.0, "end": 91.2})
    rest = next(s for s in _program(path).shots if abs(s.start - 91.2) < 1e-6)
    assert (rest.end, rest.id in locks(load_project(path))) == (96.0, True)


def _pinned_spans(path: Path) -> list[tuple[float, float, str]]:
    return [(s.start, s.end, s.id) for s in _program(path).shots if s.source == "pinned"]


@pytest.mark.parametrize(
    ("start", "span"),
    [(8.0, (8.0, 12.0)), (6.0, (6.0, 12.0)), (0.0, (0.0, 6.0))],
)
def test_a_pin_without_an_end_runs_to_the_end_of_the_shot_under_it(
    tmp_path: Path, start: float, span: tuple[float, float]
) -> None:
    path = _manual(tmp_path)
    reply = _send(path, "PinShot", {"cam": "camB", "start": start})
    ((lo, hi, pin_id),) = _pinned_spans(path)
    assert (lo, hi) == span
    assert reply["shot_id"] == pin_id


def test_a_pin_without_an_end_in_a_gap_runs_to_the_next_shot(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _edit(path, lambda p: p.timeline.program.shots.pop(1))
    reply = _send(path, "PinShot", {"cam": "camB", "start": 7.0})
    ((lo, hi, pin_id),) = _pinned_spans(path)
    assert (lo, hi, reply["shot_id"]) == (7.0, 12.0, pin_id)


def test_a_pin_without_an_end_in_an_empty_program_runs_to_the_episode_end(
    tmp_path: Path,
) -> None:
    path = _manual(tmp_path)
    _edit(path, lambda p: p.timeline.program.shots.clear())
    _send(path, "PinShot", {"cam": "camA", "start": 3.0})
    ((lo, hi, _),) = _pinned_spans(path)
    assert (lo, hi) == (3.0, 590.0)


def test_a_pin_without_an_end_at_or_after_the_episode_end_is_refused(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    entries = _entries(path)
    assert _refused(path, "PinShot", {"cam": "camA", "start": 590.0}) == "invalid_arguments"
    assert _refused(path, "PinShot", {"cam": "camA", "start": 700.0}) == "invalid_arguments"
    assert _entries(path) == entries


def test_a_pin_without_an_end_is_worked_out_after_the_pin_before_it(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "PinShot", {"cam": "camB", "start": 4.0, "end": 8.0})
    _send(path, "PinShot", {"cam": "camA", "start": 8.0})
    assert [(lo, hi) for lo, hi, _ in _pinned_spans(path)] == [(4.0, 8.0), (8.0, 12.0)]


def test_the_edit_replies_name_the_shot_they_made_or_changed(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    first = _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})
    ((_, _, pin_id),) = _pinned_spans(path)
    assert first["shot_id"] == pin_id
    again = _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})
    assert (again["changed"], again["shot_id"]) == (False, pin_id)
    angled = _send(path, "SetShotAngle", {"shot_id": "shot-0003", "cam": "camB"})
    assert angled["shot_id"] == "shot-0003"
    assert _send(path, "MarkShotsReviewed", {})["shot_id"] is None
    assert _send(path, "UnpinShots", {"shot_ids": [pin_id]})["shot_id"] is None
    assert _send(path, "SetProgramMode", {"mode": "manual"})["shot_id"] is None


def test_a_shot_on_another_camera_drops_the_crop_of_the_old_one(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    def crops() -> int:
        return len(next(s for s in _program(path).shots if s.id == "shot-0003").framing or {})

    old = next(s for s in _program(path).shots if s.id == "shot-0003").cam
    other = "camB" if old == "camA" else "camA"
    _send(
        path, "SetShotFraming", {"shot_id": "shot-0003", "framing": {"aspect": "9:16", "cx": 0.4}}
    )
    assert crops() == 1
    _send(path, "SetShotAngle", {"shot_id": "shot-0003", "cam": old, "also": [other]})
    assert crops() == 1
    _send(path, "SetShotAngle", {"shot_id": "shot-0003", "cam": other})
    assert crops() == 0


def test_pin_with_also_is_a_layout_override(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "PinShot", {"cam": "camA", "start": 6.0, "end": 12.0, "also": ["camB"]})
    shot = next(s for s in _program(path).shots if s.source == "pinned")
    assert (shot.cam, shot.also, shot.reason) == ("camA", ["camB"], "layout_override")


def test_pinning_the_same_thing_twice_changes_nothing_the_second_time(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})
    entries, program = _entries(path), _program(path).model_dump_json()

    again = _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})

    assert again["changed"] is False
    assert _entries(path) == entries
    assert _program(path).model_dump_json() == program


def test_a_pin_in_auto_heals_the_fragments_next_to_it_and_manual_leaves_them(
    tmp_path: Path,
) -> None:
    payload = {"cam": "camB", "start": 55.0, "end": 59.5}
    auto = _saved(tmp_path / "auto", talk_project(enabled=True))
    manual = _saved(tmp_path / "manual", talk_project(enabled=False))
    _send(auto, "PinShot", payload)
    _send(manual, "PinShot", payload)

    def short(path: Path) -> list[str]:
        return [
            s.id
            for s in _program(path).shots
            if s.source == "auto" and s.end - s.start < 2.0 - 1e-6
        ]

    assert short(manual) != []
    assert short(auto) == []
    assert next(s for s in _program(auto).shots if s.source == "pinned").cam == "camB"


def _auto_slivers(path: Path) -> list[tuple[float, float]]:
    floor = _program(path).director.min_shot_sec
    return [
        (s.start, s.end)
        for s in _program(path).shots
        if s.source == "auto" and s.end - s.start < floor - 1e-6
    ]


def test_a_pin_in_auto_leaves_no_sliver_at_the_show_start(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "PinShot", {"cam": "camB", "start": 0.5, "end": 4.0})
    assert _auto_slivers(path) == []
    first = _program(path).shots[0]
    assert (first.source, first.start, first.end) == ("pinned", 0.0, 4.0)


def test_pins_in_auto_leave_no_sliver_between_them(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "PinShot", {"cam": "camB", "start": 10.0, "end": 14.0})
    _send(path, "PinShot", {"cam": "camA", "start": 15.0, "end": 19.0})
    assert _auto_slivers(path) == []


def test_a_pin_in_manual_keeps_the_fragments_beside_it(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "PinShot", {"cam": "camB", "start": 0.5, "end": 4.0})
    assert _auto_slivers(path) == [(0.0, 0.5)]


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"cam": "nope", "start": 2.0, "end": 4.0}, "camera_not_found"),
        ({"cam": "camB", "start": 2.0, "end": 4.0, "also": ["nope"]}, "camera_not_found"),
        ({"cam": "camLoose", "start": 2.0, "end": 4.0}, "camera_unsynced"),
        ({"cam": "camB", "start": 2.0, "end": 4.0, "also": ["camLoose"]}, "camera_unsynced"),
        ({"cam": "camShort", "start": 200.0, "end": 204.0}, "camera_has_no_media_here"),
        ({"cam": "camB", "start": 4.0, "end": 2.0}, "invalid_payload"),
        ({"cam": "camB", "start": 2.0, "end": 2.0}, "invalid_payload"),
        ({"cam": "camB", "start": 2.0, "end": 4.0, "x": 1}, "invalid_payload"),
    ],
)
def test_a_bad_pin_is_refused_and_changes_nothing(
    tmp_path: Path, payload: dict[str, Any], code: str
) -> None:
    path = _rich(tmp_path)
    entries, program = _entries(path), _program(path).model_dump_json()
    assert _refused(path, "PinShot", payload) == code
    assert (_entries(path), _program(path).model_dump_json()) == (entries, program)


def test_a_pin_without_a_picture_is_refused_naming_the_camera_and_the_part(tmp_path: Path) -> None:
    path = _rich(tmp_path)
    with pytest.raises(CodedError) as raised:
        _send(path, "PinShot", {"cam": "camShort", "start": 100.0, "end": 120.0})
    assert "camShort has no media from 100s to 120s." in str(raised.value)


def test_a_pin_running_past_the_camera_media_is_saved_whole(tmp_path: Path) -> None:
    path = _rich(tmp_path)
    reply = _send(path, "PinShot", {"cam": "camShort", "start": 40.0, "end": 120.0})
    assert (reply["shot_start_sec"], reply["shot_end_sec"]) == (40.0, 120.0)


def test_a_pin_inside_the_camera_media_is_accepted(tmp_path: Path) -> None:
    path = _rich(tmp_path)
    assert _send(path, "PinShot", {"cam": "camShort", "start": 40.0, "end": 47.9})["changed"]


def test_a_shot_straddling_the_end_of_the_camera_media_can_take_that_angle(
    tmp_path: Path,
) -> None:
    path = _rich(tmp_path)

    def stretch(p: EpisodeProject) -> None:
        shots = p.timeline.program.shots
        i = next(i for i, s in enumerate(shots) if s.start == 42.0)
        shots[i].end = shots[i + 1].start = 50.0

    _edit(path, stretch)
    straddle = next(s.id for s in _program(path).shots if s.start < 48.0 < s.end)
    assert _send(path, "SetShotAngle", {"shot_id": straddle, "cam": "camShort"})["changed"]


def test_a_range_bridged_by_a_last_frame_hold_is_accepted(tmp_path: Path) -> None:
    def gap(p: EpisodeProject) -> None:
        clip = next(c for c in p.timeline.clips if c.track_id == "track-0")
        clip.source_end = 30.0
        p.timeline.clips.append(lane_clip("c0b", 30.3, 30.0, 590.0, track_id="track-0"))

    project = talk_project(enabled=False)
    gap(project)
    path = _saved(tmp_path, project)
    assert _send(path, "PinShot", {"cam": "camA", "start": 29.0, "end": 32.0})["changed"]


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("PinShot", {"cam": "camB", "start": 2.0, "end": 4.0, "also": [""]}),
        ("SetShotAngle", {"shot_id": "shot-0002", "cam": "camB", "also": [""]}),
        ("UnpinShots", {"shot_ids": [""]}),
        ("MarkShotsReviewed", {"shot_ids": [""]}),
    ],
)
def test_an_empty_id_or_camera_is_an_invalid_payload(
    tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    assert _refused(_manual(tmp_path), command, payload) == "invalid_payload"


def test_pin_on_an_audio_only_project_is_refused(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    project.timeline.cameras = []
    path = _saved(tmp_path, project)
    assert _refused(path, "PinShot", {"cam": "camA", "start": 1.0, "end": 2.0}) == (
        "project_has_no_video"
    )


def test_unpin_by_ids_returns_the_shots_to_the_director(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _edit(
        path,
        lambda p: [setattr(p.timeline.program.shots[i], "source", "pinned") for i in (1, 2, 3)],
    )
    reply = _round_trip(path, "UnpinShots", {"shot_ids": ["shot-0002", "shot-0003"]})
    assert reply["still_locked"] == []

    _send(path, "UnpinShots", {"shot_ids": ["shot-0002", "shot-0003"]})
    assert [s.id for s in _program(path).shots if s.source == "pinned"] == ["shot-0004"]


def test_unpin_by_range_takes_every_pin_the_range_touches(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _edit(
        path,
        lambda p: [setattr(p.timeline.program.shots[i], "source", "pinned") for i in (1, 2, 3)],
    )
    before = _send(path, "MarkShotsReviewed", {"shot_ids": ["shot-0001"]})
    after = _send(path, "UnpinShots", {"start": 7.0, "end": 13.0})
    assert after["switch_count"] == before["switch_count"] + 2  # a pinned shot is not a switch
    assert [s.id for s in _program(path).shots if s.source == "pinned"] == ["shot-0004"]


def test_unpin_reports_the_shots_a_review_or_comment_still_holds(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    def setup(p: EpisodeProject) -> None:
        shots = p.timeline.program.shots
        for i in (1, 2, 3):
            shots[i].source, shots[i].reason = "pinned", "manual_pin"
        shots[2].reviewed = True
        p.review.comments.append(_comment(shots[3].start + 1.0))

    _edit(path, setup)
    reply = _send(path, "UnpinShots", {"shot_ids": ["shot-0002", "shot-0003", "shot-0004"]})
    assert reply["still_locked"] == ["shot-0004"]
    assert reply["switch_count"] == len(_program(path).shots)
    assert _shot(path, "shot-0004").reason is None  # nobody pinned this angle any more
    assert [s.id for s in _program(path).shots if s.source == "pinned"] == []
    assert not any(s.reviewed for s in _program(path).shots)


def test_a_later_edit_can_re_cut_part_of_a_shot_a_comment_had_held(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "PinShot", {"cam": "camB", "start": 0.0, "end": 100.0})
    pin = next(s for s in _program(path).shots if s.source == "pinned")
    _edit(path, lambda p: p.review.comments.append(_comment(50.0)))
    assert _send(path, "UnpinShots", {"shot_ids": [pin.id]})["still_locked"] == [pin.id]
    _edit(path, lambda p: p.review.comments.clear())

    _edit(path, lambda p: redirect_after_edit(p, [(50.0, 50.5)]))

    shots = _program(path).shots
    assert all(s.source == "auto" for s in shots)
    assert "manual_pin" not in {s.reason for s in shots}


def test_unpin_frees_a_pinned_and_reviewed_shot_and_re_cuts_in_auto(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "PinShot", {"cam": "camB", "start": 20.0, "end": 26.0})
    pin = next(s for s in _program(path).shots if s.source == "pinned")
    _send(path, "MarkShotsReviewed", {"shot_ids": [pin.id]})

    reply = _send(path, "UnpinShots", {"shot_ids": [pin.id]})

    assert (reply["changed"], reply["still_locked"]) == (True, [])
    assert all(s.source == "auto" and not s.reviewed for s in _program(path).shots)
    assert all(s.end - s.start >= 2.0 - 1e-6 for s in _program(path).shots[:6])


def test_unpin_by_id_frees_a_reviewed_director_shot(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "MarkShotsReviewed", {"shot_ids": ["shot-0002"]})
    reply = _send(path, "UnpinShots", {"shot_ids": ["shot-0002"]})
    assert reply["changed"] is True
    assert not _shot(path, "shot-0002").reviewed


def test_unpin_over_the_whole_show_undoes_a_bulk_review(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "MarkShotsReviewed", {})
    assert all(s.reviewed for s in _program(path).shots)
    _send(path, "UnpinShots", {"start": 0.0, "end": 10000.0})
    assert not any(s.reviewed for s in _program(path).shots)


def test_a_reviewed_shot_under_an_open_comment_is_freed_but_listed(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    def setup(p: EpisodeProject) -> None:
        shot = p.timeline.program.shots[1]
        shot.reviewed = True
        p.review.comments.append(_comment(shot.start + 1.0))

    _edit(path, setup)
    reply = _send(path, "UnpinShots", {"shot_ids": ["shot-0002"]})
    assert reply["still_locked"] == ["shot-0002"]
    assert reply["summary"].endswith("Resolve the comment to free shot-0002")
    assert not _shot(path, "shot-0002").reviewed


def test_unpinning_what_is_not_pinned_changes_nothing(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})
    entries = _entries(path)
    reply = _send(path, "UnpinShots", {"shot_ids": ["shot-0002"]})
    assert reply["changed"] is False
    assert _entries(path) == entries


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({}, "invalid_payload"),
        ({"shot_ids": ["shot-0002"], "start": 1.0, "end": 2.0}, "invalid_payload"),
        ({"start": 1.0}, "invalid_payload"),
        ({"shot_ids": []}, "invalid_payload"),
        ({"start": 4.0, "end": 2.0}, "invalid_payload"),
        ({"shot_ids": ["shot-0002", "shot-9999"]}, "shot_not_found"),
    ],
)
def test_a_bad_unpin_is_refused_whole(tmp_path: Path, payload: dict[str, Any], code: str) -> None:
    path = _manual(tmp_path)
    _edit(path, lambda p: setattr(p.timeline.program.shots[1], "source", "pinned"))
    entries, program = _entries(path), _program(path).model_dump_json()
    assert _refused(path, "UnpinShots", payload) == code
    assert (_entries(path), _program(path).model_dump_json()) == (entries, program)


def test_unpin_in_auto_re_cuts_around_the_shot(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "PinShot", {"cam": "camB", "start": 1.0, "end": 5.5})
    pinned = next(s for s in _program(path).shots if s.source == "pinned")
    _send(path, "UnpinShots", {"shot_ids": [pinned.id]})
    assert all(s.source == "auto" for s in _program(path).shots)
    assert all(s.end - s.start >= 2.0 - 1e-6 for s in _program(path).shots[:6])


def test_set_shot_angle_pins_the_shot_on_the_camera(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _round_trip(path, "SetShotAngle", {"shot_id": "shot-0002", "cam": "camA"})
    _send(path, "SetShotAngle", {"shot_id": "shot-0002", "cam": "camA"})
    shot = _shot(path, "shot-0002")
    assert (shot.cam, shot.source, shot.reason, shot.also) == ("camA", "pinned", "manual_pin", [])
    assert (shot.start, shot.end) == (6.0, 12.0)


def test_set_shot_angle_with_also_is_a_layout_override(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetShotAngle", {"shot_id": "shot-0001", "cam": "camA", "also": ["camB"]})
    shot = _shot(path, "shot-0001")
    assert (shot.also, shot.reason, shot.source) == (["camB"], "layout_override", "pinned")


def test_setting_the_same_angle_twice_changes_nothing_the_second_time(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetShotAngle", {"shot_id": "shot-0002", "cam": "camA"})
    entries = _entries(path)
    again = _send(path, "SetShotAngle", {"shot_id": "shot-0002", "cam": "camA"})
    assert again["changed"] is False
    assert _entries(path) == entries


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"shot_id": "shot-9999", "cam": "camA"}, "shot_not_found"),
        ({"shot_id": "shot-0002", "cam": "nope"}, "camera_not_found"),
        ({"shot_id": "shot-0002", "cam": "camLoose"}, "camera_unsynced"),
        ({"shot_id": "shot-0020", "cam": "camShort"}, "camera_has_no_media_here"),
        ({"shot_id": "shot-0002", "cam": "camA", "also": ["camA"]}, "invalid_payload"),
        ({"cam": "camA"}, "invalid_payload"),
    ],
)
def test_a_bad_angle_is_refused_and_changes_nothing(
    tmp_path: Path, payload: dict[str, Any], code: str
) -> None:
    path = _rich(tmp_path)
    _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})
    entries, program = _entries(path), _program(path).model_dump_json()
    assert _refused(path, "SetShotAngle", payload) == code
    assert (_entries(path), _program(path).model_dump_json()) == (entries, program)


def test_mark_reviewed_by_ids_and_then_all(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _round_trip(path, "MarkShotsReviewed", {"shot_ids": ["shot-0002", "shot-0003"]})
    _send(path, "MarkShotsReviewed", {"shot_ids": ["shot-0002", "shot-0003"]})
    assert [s.id for s in _program(path).shots if s.reviewed] == ["shot-0002", "shot-0003"]

    _edit(path, lambda p: setattr(p.timeline.program.shots[4], "source", "pinned"))
    _round_trip(path, "MarkShotsReviewed", {})
    _send(path, "MarkShotsReviewed", {})
    shots = _program(path).shots
    assert all(s.reviewed for s in shots if s.source == "auto")
    assert not shots[4].reviewed


def test_reviewing_what_is_reviewed_changes_nothing(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "MarkShotsReviewed", {})
    entries = _entries(path)
    assert _send(path, "MarkShotsReviewed", {})["changed"] is False
    assert _send(path, "MarkShotsReviewed", {"shot_ids": ["shot-0002"]})["changed"] is False
    assert _entries(path) == entries


def test_marking_an_unknown_shot_reviewed_marks_none(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    entries = _entries(path)
    assert _refused(path, "MarkShotsReviewed", {"shot_ids": ["shot-0002", "nope"]}) == (
        "shot_not_found"
    )
    assert _refused(path, "MarkShotsReviewed", {"shot_ids": []}) == "invalid_payload"
    assert not any(s.reviewed for s in _program(path).shots)
    assert _entries(path) == entries


def test_pinned_angled_and_reviewed_shots_survive_a_re_direct(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "PinShot", {"cam": "camB", "start": 20.0, "end": 26.0})
    _send(path, "SetShotAngle", {"shot_id": "shot-0010", "cam": "camB"})
    _send(path, "MarkShotsReviewed", {"shot_ids": ["shot-0020"]})
    keep = [s for s in _program(path).shots if s.source == "pinned" or s.reviewed]
    assert len(keep) == 3

    _send(path, "SetDirectorParams", {"min_shot_sec": 3.0, "max_shot_sec": 8.0})
    _send(path, "SetProgramMode", {"mode": "manual"})
    _send(path, "SetProgramMode", {"mode": "auto"})

    assert all(s in _program(path).shots for s in keep)


def test_an_edit_next_to_a_pin_leaves_the_pin_alone(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "PinShot", {"cam": "camB", "start": 20.0, "end": 26.0})
    pin = next(s for s in _program(path).shots if s.source == "pinned")
    ws = ProjectWorkspace.open(path)

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before cut",
            "after cut",
            lambda p: ripple_cut(p, 27.0, 28.0, use_inaudible_opt=False),
        )

    after = [s for s in _program(path).shots if s.source == "pinned"]
    assert [(s.id, s.cam, s.start, s.end) for s in after] == [(pin.id, "camB", 20.0, 26.0)]


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("SetCameraWide", {"camera_id": "camB", "wide": True}),
        ("SetCameraFollows", {"camera_id": "camB", "track_id": "track-0"}),
        ("SetCameraLabel", {"camera_id": "camB", "label": "Wide"}),
        ("PinShot", {"cam": "camB", "start": 2.0, "end": 4.0}),
        ("UnpinShots", {"shot_ids": ["shot-0001"]}),
        ("SetShotAngle", {"shot_id": "shot-0001", "cam": "camB"}),
    ],
)
def test_a_host_agent_steering_the_picture_waits_for_the_host(
    tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    path = _manual(tmp_path)
    before = _program(path).model_dump_json()
    known = {e.id for e in load_project(path).edit_decisions}

    DocumentSyncService.open(str(path)).submit(
        DocumentCommand(
            type=command, payload=payload, client_id="agent", client_seq=None, role="agent"
        ),
        actor=HOST_AGENT,
    )

    held = [e for e in load_project(path).edit_decisions if e.id not in known]
    assert _program(path).model_dump_json() == before
    assert len(held) == 1
    assert held[0].command_proposal is not None


def test_a_host_agent_cannot_mark_shots_reviewed(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    known = {e.id for e in load_project(path).edit_decisions}

    with pytest.raises(PermissionError):
        DocumentSyncService.open(str(path)).submit(
            DocumentCommand(
                type="MarkShotsReviewed",
                payload={},
                client_id="agent",
                client_seq=None,
                role="agent",
            ),
            actor=HOST_AGENT,
        )

    assert not any(s.reviewed for s in _program(path).shots)
    assert {e.id for e in load_project(path).edit_decisions} == known


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("PinShot", {"cam": "camB", "start": 2.0, "end": 4.0}),
        ("UnpinShots", {"shot_ids": ["shot-0001"]}),
        ("SetShotAngle", {"shot_id": "shot-0001", "cam": "camB"}),
        ("MarkShotsReviewed", {}),
    ],
)
@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_a_share_role_cannot_steer_the_picture(
    tmp_path: Path, role: str, command: str, payload: dict[str, Any]
) -> None:
    path = _manual(tmp_path)
    with pytest.raises(PermissionError) as raised:
        DocumentSyncService.open(str(path)).submit(
            DocumentCommand(
                type=command, payload=payload, client_id="guest", client_seq=1, role="guest"
            ),
            actor=guest_actor(capabilities_for_role(role)),
        )
    assert raised.value.code == "share_capability_required"

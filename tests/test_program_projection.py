from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError
from tests.video_fixtures import (
    lead_source,
    make_camera,
    media_file,
    strip_video,
    sync_to,
    talk_project,
)

from actors import HOST_PERSON
from fixtures.command_samples import SAMPLES, build_fixture_project
from pause_policy_public_helpers import room, write_wav
from podcast_mcp.edits.transcript_replace import plan_transcript_replacement
from podcast_mcp.edits.transcript_timing import WordTimingTarget, word_timing_context
from podcast_mcp.gui.assembler import dump_project_projection
from podcast_mcp.gui.schemas import ProjectView
from podcast_mcp.models import (
    Clip,
    DebleedSpan,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackDebleed,
    load_project,
    save_project,
)
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.models.video import Program, Shot
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import frozen_document_snapshot
from podcast_mcp.services.collaboration.share_capabilities import GuestView
from podcast_mcp.services.collaboration.share_sanitize import (
    sanitize_guest_document_event,
    sanitize_guest_project_view,
)
from podcast_mcp.services.document.bleed_inspection import inspect_clip_bleed
from podcast_mcp.services.document.transcript_timing import word_timing_media
from podcast_mcp.services.document.video_probe import program_view
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.applied_snapshots import (
    _delta_snapshot,
    build_applied_snapshots,
    hold_predecessor,
)
from podcast_mcp.services.document_sync.commands import DocumentCommand, DocumentCommandType
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.projection_delta import ROOTS, diff_projection
from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.projections import projection_for_command
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.binaries import FFmpegVersionProblem, resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.hashing import sha256_file

PROGRAM_COMMANDS = (
    "SetProgramMode",
    "SetDirectorParams",
    "SetCameraWide",
    "SetCameraFollows",
    "SetCameraLabel",
    "PinShot",
    "UnpinShots",
    "SetShotAngle",
    "MarkShotsReviewed",
)


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.meta.workspace_dir = str(tmp_path.resolve())
    return save_project(project)


def _manual(tmp_path: Path) -> Path:
    return _saved(tmp_path, talk_project(enabled=False))


def _dump(path: Path, projection: str, audience: str = "host") -> dict[str, Any]:
    return dump_project_projection(
        ProjectWorkspace.open(path),
        projection=projection,
        audience=audience,  # type: ignore[arg-type]
    )


def _send(svc: DocumentSyncService, kind: str, payload: dict[str, Any], seq: int) -> dict[str, Any]:
    command = DocumentCommand(
        type=kind,  # type: ignore[arg-type]
        payload=payload,
        client_id="program-test",
        role="host",
        client_seq=seq,
    )
    return dict(svc.submit(command, actor=HOST_PERSON))


def _changed_roots(before: dict[str, Any], after: dict[str, Any]) -> set[str]:
    return {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}


def test_projection_roots_equal_project_view_fields() -> None:
    assert set(ProjectView.model_fields) == ROOTS


def test_audio_only_shell_has_no_video_and_comments_has_no_patch(tmp_path: Path) -> None:
    path = _saved(tmp_path, strip_video(talk_project()))

    assert _dump(path, "shell")["video"] is None
    assert "patch" not in DocumentSyncService.open(path).document_snapshot(projection="comments")


def test_host_shell_carries_the_program_with_cameras_and_locks(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    shots = project.timeline.program.shots
    shots[0] = shots[0].model_copy(update={"source": "pinned"})
    path = _saved(tmp_path, project)

    video = _dump(path, "shell")["video"]

    assert [(c["id"], c["synced"]) for c in video["cameras"]] == [("camA", True), ("camB", True)]
    assert video["shots"][0]["locked_by"] == "pin"
    assert video["shots"][1]["locked_by"] is None
    assert _dump(path, "full")["video"] == video


def test_program_projection_is_the_video_block_alone(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    patch = _dump(path, "program")

    assert set(patch) == {"video"}
    assert patch["video"] == _dump(path, "shell")["video"]


def test_program_projection_is_empty_without_cameras(tmp_path: Path) -> None:
    path = _saved(tmp_path, strip_video(talk_project()))

    assert _dump(path, "program") == {"video": None}


def test_program_commands_map_to_the_program_projection() -> None:
    assert {projection_for_command(c) for c in PROGRAM_COMMANDS} == {ViewProjection.PROGRAM}


def test_an_overlay_command_reaches_the_program_view(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    before = _dump(path, "shell")
    overlay = {"kind": "lower_third", "ref": "track-0", "start": 1.0, "end": 4.0}
    _send(DocumentSyncService.open(path), "AddOverlay", overlay, 1)
    assert projection_for_command("AddOverlay") is ViewProjection.PROGRAM
    after = _dump(path, "shell")
    assert _changed_roots(before, after) == {"history", "video"}
    assert {key for key, row in after["video"].items() if row != before["video"][key]} == {
        "overlays"
    }
    assert [(o["kind"], o["start"], o["end"]) for o in after["video"]["overlays"]] == [
        ("lower_third", 1.0, 4.0)
    ]


def test_framing_captions_and_outputs_reach_the_program_view(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    svc = DocumentSyncService.open(path)
    shot_id = load_project(path).timeline.program.shots[0].id
    box = {"aspect": "9:16", "cx": 0.4, "cy": 0.5, "zoom": 1.5, "whole": True}
    steps: list[tuple[str, dict[str, Any]]] = [
        ("SetShotFraming", {"shot_id": shot_id, "framing": box}),
        ("SetCameraFraming", {"camera_id": "camA", "framing": box}),
        ("SetCaptions", {"enabled": True}),
        ("SetVideoColors", {"text": "#FFEE00"}),
        ("SetVideoFont", {"font": "nunito"}),
        ("SetOutputs", {"outputs": [{"aspect": "9:16", "fps_num": 25}]}),
    ]
    for seq, (kind, payload) in enumerate(steps, start=1):
        before = _dump(path, "shell")
        _send(svc, kind, payload, seq)
        assert projection_for_command(kind) is ViewProjection.PROGRAM
        assert _changed_roots(before, _dump(path, "shell")) == {"video", "history"}, kind
    video = _dump(path, "program")["video"]
    assert video["shots"][0]["framing"] == [box]
    assert video["cameras"][0]["framing"] == [box]
    assert video["captions"]["enabled"] is True
    assert video["colors"]["text"] == "#FFEE00"
    assert video["outputs"] == [{"aspect": "9:16", "fps_num": 25, "fps_den": 1}]


def test_the_program_commands_change_only_video_and_history(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    svc = DocumentSyncService.open(path)
    steps: list[tuple[str, Any]] = [
        ("SetProgramMode", {"mode": "auto"}),
        ("SetDirectorParams", {"recut_window_sec": 10.0}),
        ("SetCameraWide", {"camera_id": "camB", "wide": True}),
        ("PinShot", {"cam": "camB", "start": 1.0, "end": 2.0}),
        ("SetShotAngle", lambda p: {"shot_id": p.timeline.program.shots[-1].id, "cam": "camA"}),
        ("MarkShotsReviewed", {}),
        ("SetCameraFollows", {"camera_id": "camB", "track_id": "track-0"}),
        ("SetCameraLabel", {"camera_id": "camB", "label": "Wide"}),
        ("UnpinShots", {"start": 0.0, "end": 100.0}),
    ]
    assert {kind for kind, _ in steps} == set(PROGRAM_COMMANDS)
    for seq, (kind, payload) in enumerate(steps, start=1):
        before = _dump(path, "shell")
        body = payload(load_project(path)) if callable(payload) else payload
        _send(svc, kind, body, seq)
        after = _dump(path, "shell")
        assert _changed_roots(before, after) == {"video", "history"}, kind
        assert _dump(path, "program")["video"] == after["video"], kind


PROGRAM_CARRYING_PROJECTIONS = {
    ViewProjection.SHELL,
    ViewProjection.FULL,
    ViewProjection.PROGRAM,
    ViewProjection.COMMENTS,
}


def _camera_matrix(root: Path) -> Path:
    path = build_fixture_project(root)
    project = load_project(path)
    cameras = [
        make_camera(
            f"cam{t}",
            [media_file(f"cam{t}-m0", sync_to(f"cam{t}-m0", f"lead-{i}"))],
            track_id=t,
        )
        for i, t in enumerate(("a", "b"))
    ]
    project.sources.extend(lead_source(i, 600.0) for i in range(2))
    for camera, sources in cameras:
        project.timeline.cameras.append(camera)
        project.sources.extend(sources)
    project.timeline.program = Program(
        shots=[
            Shot(id="s1", start=0.0, end=10.0, cam="cama"),
            Shot(id="s2", start=10.0, end=20.0, cam="camb", source="pinned"),
        ]
    )
    project.meta.workspace_dir = str(root)
    project.tracks.append(Track(id="bed", label="Bed", role=TrackRole.MUSIC))
    raw = project.raw_dir()
    write_wav(raw / "bed.wav", room(seconds=35, seed=1799))
    project.tracks[-1].media = MediaAsset(path="raw/bed.wav", duration_sec=35)
    project.clips.append(
        Clip(id="bed-clip", track_id="bed", source_start=0, source_end=20, timeline_start=0)
    )
    host = next(t for t in project.tracks if t.id == "a")
    debleed = project.artifacts_dir() / "debleed" / "a.wav"
    debleed.parent.mkdir(parents=True, exist_ok=True)
    debleed.write_bytes((raw / "a.wav").read_bytes())
    host.debleed = TrackDebleed(
        path="artifacts/debleed/a.wav",
        source_sha256=sha256_file(raw / "a.wav"),
        config_hash="0" * 16,
        regime="same_room",
        spans=[DebleedSpan(start_s=1.0, end_s=2.0, depth_db=14.0)],
        reduction_db=14.0,
    )
    return save_project(project)


def _fresh_payloads(path: Path) -> dict[str, dict[str, Any]]:
    project = load_project(path)
    target = {"track_id": "a", "source_id": None, "word_index": 0}
    bleed = inspect_clip_bleed(ProjectWorkspace.open(path), "first", track_id="a")
    assert bleed.regions[0].target is not None
    timing = word_timing_context(
        project,
        WordTimingTarget(track_id="a", source_id=None, word_index=0),
        word_timing_media(project, WordTimingTarget(track_id="a", source_id=None, word_index=0)),
    )
    replace = plan_transcript_replacement(project, "hello", "hi")
    return {
        "ReplaceTranscriptMatches": {
            "search": "hello",
            "replacement": "hi",
            "preview_token": replace.token,
        },
        "SetTranscriptWordTiming": {
            "target": target,
            "expected_token": timing.expected_token,
            "start": 0.0,
            "end": 0.3,
        },
        "RestoreClipBleed": {"target": bleed.regions[0].target.model_dump(mode="json")},
    }


REFUSED_ON_FIXTURE = {
    "ApplySpeakerPlan": "speaker_plan_missing",
    "LabelSpeakerWindow": "speaker_label_failed",
    "MoveLaneSpan": "speaker_move_lane_span_not_sibling",
}
NEEDS_PINNED_FFMPEG = {"PrecorrectTranscript"}


def _slice_commands() -> list[str]:
    return sorted(
        t
        for t in get_args(DocumentCommandType)
        if projection_for_command(t) not in PROGRAM_CARRYING_PROJECTIONS
    )


@pytest.fixture(scope="module")
def camera_template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("camera-matrix")
    return root, _camera_matrix(root).relative_to(root)


def test_the_refused_samples_are_slice_commands() -> None:
    assert set(REFUSED_ON_FIXTURE) <= set(_slice_commands())
    assert set(_slice_commands()) >= NEEDS_PINNED_FFMPEG


@pytest.mark.parametrize("director_enabled", [True, False])
@pytest.mark.parametrize("command_type", _slice_commands())
def test_slice_commands_never_move_the_program(
    command_type: str,
    director_enabled: bool,
    camera_template: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    if command_type in NEEDS_PINNED_FFMPEG:
        try:
            resolve_ffmpeg()
        except FFmpegVersionProblem as exc:
            pytest.skip(f"needs the pinned FFmpeg: {str(exc)[:60]}")
    template, relative = camera_template
    shutil.copytree(template, tmp_path / "ws")
    path = tmp_path / "ws" / relative
    project = load_project(path)
    project.timeline.program.director.enabled = director_enabled
    save_project(project)
    before = program_view(load_project(path)).model_dump()
    assert before["cameras"] and before["shots"]
    svc = DocumentSyncService.open(path)
    sample = _fresh_payloads(path).get(command_type) or SAMPLES[command_type](svc.ws.project)
    payload = dict(validate_payload(command_type, sample))
    command = DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=payload,
        client_id="slice",
        role="host",
        client_seq=1,
    )
    seq_before = svc.document_snapshot(projection="comments")["server_seq"]
    if command_type in REFUSED_ON_FIXTURE:
        with pytest.raises((CodedError, CodedValueError)) as refused:
            svc.submit(command, actor=HOST_PERSON)
        assert refused.value.code == REFUSED_ON_FIXTURE[command_type]
    else:
        reply = svc.submit(command, actor=HOST_PERSON)
        assert reply["ok"], command_type
        assert reply["server_seq"] > seq_before, command_type
    assert program_view(load_project(path)).model_dump() == before


def _comment_over(start: float, end: float) -> dict[str, Any]:
    return {"body": "note", "author": "host", "timeline_start": start, "timeline_end": end}


def _locks_in(reply: dict[str, Any]) -> set[str | None]:
    ops = reply["snapshot"]["delta"]["operations"]
    rows = [op for op in ops if op["section"] == "program_shots" and op["type"] == "rows"]
    return {u["set"]["locked_by"] for op in rows for u in op["updates"]}


def test_comments_snapshot_carries_the_program_and_lock_state(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    svc = DocumentSyncService.open(path)
    assert set(svc.document_snapshot(projection="comments")["patch"]) == {"video"}

    added = _send(svc, "AddComment", _comment_over(0.5, 1.0), 1)
    assert added["snapshot"]["delta"]["projection"] == "comments"
    assert "comment" in _locks_in(added)

    comment_id = load_project(path).review.comments[0].id
    resolved = _send(svc, "ResolveComment", {"comment_id": comment_id, "by": "host"}, 2)
    assert _locks_in(resolved) == {None}


def _big_manual(tmp_path: Path, shots: int) -> Path:
    project = talk_project(enabled=False)
    rows = [
        Shot(id=f"big-{i:05d}", start=i * 0.01, end=(i + 1) * 0.01, cam="camA" if i % 2 else "camB")
        for i in range(shots)
    ]
    project.timeline.program = Program(shots=rows)
    return _saved(tmp_path, project)


def test_a_pin_in_a_two_thousand_shot_program_is_a_small_rows_op(tmp_path: Path) -> None:
    path = _big_manual(tmp_path, 2000)
    svc = DocumentSyncService.open(path)
    svc.document_snapshot(projection="program")

    reply = _send(svc, "PinShot", {"cam": "camA", "start": 0.5, "end": 0.7}, 1)

    delta = reply["snapshot"]["delta"]
    ops = [op for op in delta["operations"] if op["section"] == "program_shots"]
    assert [op["type"] for op in ops] == ["rows"]
    assert len(json.dumps(delta["operations"])) < 64 * 1024
    assert "resync" not in reply["snapshot"]


def _shell_pair(before_video: Any, after_video: Any) -> list[dict[str, Any]]:
    return diff_projection({"video": before_video}, {"video": after_video})


def test_removing_the_last_camera_replaces_video_and_removes_shots(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    video = _dump(path, "program")["video"]

    ops = _shell_pair(video, None)

    assert [(op["type"], op["section"]) for op in ops] == [
        ("replace", "video"),
        ("remove", "program_shots"),
    ]
    assert ops[0]["value"] is None


def test_adding_the_first_camera_replaces_video_and_shots(tmp_path: Path) -> None:
    video = _dump(_manual(tmp_path), "program")["video"]

    ops = _shell_pair(None, video)

    assert {(op["type"], op["section"]) for op in ops} == {
        ("replace", "video"),
        ("replace", "program_shots"),
    }


def test_a_pin_diff_is_one_rows_op(tmp_path: Path) -> None:
    video = _dump(_manual(tmp_path), "program")["video"]
    pinned = copy.deepcopy(video)
    pinned["shots"][0]["source"] = "pinned"
    pinned["shots"][0]["locked_by"] = "pin"
    pinned["switch_count"] += 1

    ops = _shell_pair(video, pinned)

    assert {(op["type"], op["section"]) for op in ops} == {
        ("replace", "video"),
        ("rows", "program_shots"),
    }


def _guest_clean(event: Any) -> None:
    text = json.dumps(event)
    assert "program_shots" not in text
    assert '"video"' not in text
    snap = event.get("snapshot", event)
    assert "patch" not in snap or snap["patch"], snap


def test_the_guest_sanitizer_drops_video_and_an_emptied_patch(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    svc = DocumentSyncService.open(path)
    host_patch = svc.document_snapshot(projection="program")
    host_comments = svc.document_snapshot(projection="comments")
    host_shell = svc.document_snapshot(projection="shell")

    for snapshot in (host_patch, host_comments, host_shell):
        _guest_clean(sanitize_guest_document_event({"snapshot": snapshot}))
    assert "video" not in sanitize_guest_project_view(_dump(path, "shell"))
    assert dict(sanitize_guest_project_view(_dump(path, "program"))) == {}


def test_guest_build_has_no_video(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    assert "video" not in {k for k, v in _dump(path, "shell", "guest").items() if v is not None}
    assert _dump(path, "program", "guest") == {}


def test_the_guest_applied_delta_never_mentions_the_program(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    svc = DocumentSyncService.open(path)
    held = hold_predecessor(svc, "AddComment", True, "comments")
    _send(svc, "AddComment", _comment_over(0.5, 1.0), 1)

    built = build_applied_snapshots(
        held,
        lambda projection: svc.document_snapshot(projection=projection),
        snap_proj="comments",
        server_seq=2,
        need_guest_snapshot=True,
        delta_fn=_delta_snapshot,
        project=svc.project,
        path=str(path),
    )

    assert built.guest_deltas is not None
    assert built.frozen_snapshot is not None
    sent = [built.guest_deltas.for_view(view) for view in GuestView]
    assert all("delta" in snapshot for snapshot in sent)
    for snapshot in (*sent, built.frozen_snapshot):
        text = json.dumps(snapshot)
        assert "program_shots" not in text
        assert '"video"' not in text


def test_a_frozen_guest_gets_no_live_patch_beside_the_frozen_project(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    live = DocumentSyncService.open(path).document_snapshot(projection="comments")
    frozen = {"view": {"project_path": "", "meta": {"name": "x"}, "tracks": []}}

    for projection in ("shell", "comments"):
        out = frozen_document_snapshot(frozen, projection, live)
        assert "patch" not in out
        assert "video" not in out["project"]


_GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures" / "video_program_payloads.json").read_text()
)


def _cases(kind: str) -> list[tuple[str, dict[str, Any]]]:
    return [(c, p) for c, payloads in _GOLDEN[kind].items() for p in payloads]


@pytest.mark.parametrize(("command_type", "payload"), _cases("accepts"))
def test_golden_payloads_the_gui_may_send_are_accepted(
    command_type: str, payload: dict[str, Any]
) -> None:
    COMMANDS[command_type].payload.model_validate(payload)


@pytest.mark.parametrize(("command_type", "payload"), _cases("rejects"))
def test_golden_payloads_the_server_rejects_stay_rejected(
    command_type: str, payload: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        COMMANDS[command_type].payload.model_validate(payload)

"""Framing, captions and outputs as document commands: one undo step each, host only (#6037)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click
import pytest
from tests.video_fixtures import strip_video, talk_project
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON, guest_actor
from podcast_mcp.cli.main import app
from podcast_mcp.engines.video_export_presets import get_export_preset
from podcast_mcp.mcp.tools.video import video_picture_tool, video_program_tool
from podcast_mcp.models import EpisodeProject, FrameBox, Shot, load_project, save_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.video import ProgramOutput, VideoColors
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.held import HeldForHost
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.media import (
    FaceDetection,
    FaceLandmarks,
    Point2D,
    SampledFrameDetections,
    video_reframe,
)
from podcast_mcp.services.media._video_export_paths import resolve_frame_box
from podcast_mcp.services.media.video_export import _program_fps
from podcast_mcp.util.coded_error import CodedError, CodedValueError

pytestmark = pytest.mark.agent_review_required

BOX = {"aspect": "9:16", "cx": 0.4, "zoom": 1.5}
RATES = [{"aspect": "9:16", "fps_num": 30000, "fps_den": 1001}, {"aspect": "16:9", "fps_num": 25}]
EDITS: list[tuple[str, dict[str, Any], str]] = [
    ("SetShotFraming", {"shot_id": "s1", "framing": BOX}, "shot framing"),
    ("SetCameraFraming", {"camera_id": "camA", "framing": BOX}, "camera framing"),
    ("SetCaptions", {"enabled": True, "style_id": "bold", "max_lines": 3}, "captions"),
    ("SetOutputs", {"outputs": RATES}, "outputs"),
    ("SetVideoColors", {"text": "#FFEE00", "highlight": "#00FF88"}, "video colors"),
    ("SetVideoFont", {"font": "source_serif"}, "video font"),
]
COMMANDS = [(command, payload) for command, payload, _ in EDITS]


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.meta.workspace_dir = str(tmp_path.resolve())
    return save_project(project)


def _episode(tmp_path: Path) -> Path:
    project = talk_project(enabled=False)
    project.timeline.program.shots = [
        Shot(id="s1", start=0.0, end=10.0, cam="camA"),
        Shot(id="s2", start=10.0, end=20.0, cam="camB"),
    ]
    return _saved(tmp_path, project)


def _send(path: Path, command: Any, payload: dict[str, Any]) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _submit(path: Path, command: Any, payload: dict[str, Any], role: Any, actor: Any) -> None:
    DocumentSyncService.open(str(path)).submit(
        DocumentCommand(type=command, payload=payload, client_id=role, client_seq=None, role=role),
        actor=actor,
    )


def _state(path: Path) -> tuple[str, list[str]]:
    timeline = load_project(path).timeline
    return timeline.program.model_dump_json(), [c.model_dump_json() for c in timeline.cameras]


def _undo(path: Path) -> None:
    _send(path, "UndoHistory", {"expected_head_id": load_project(path).history.head_id()})


def _shot(path: Path, shot_id: str = "s1") -> Shot:
    return next(s for s in load_project(path).timeline.program.shots if s.id == shot_id)


@pytest.mark.parametrize(("command", "payload", "label"), EDITS)
def test_each_edit_is_one_labelled_undo_step_and_repeating_it_is_none(
    tmp_path: Path, command: str, payload: dict[str, Any], label: str
) -> None:
    path = _episode(tmp_path)
    before = _state(path)

    reply = _send(path, command, payload)

    history = load_project(path).history
    assert reply == {
        "changed": True,
        "history_head_id": history.head_id(),
        "edit_head_id": history.edit_head_id(),
    }
    assert history.entries[-1].label == f"after set {label}"
    assert _state(path) != before
    assert _send(path, command, payload)["changed"] is False
    assert len(load_project(path).history.entries) == len(history.entries)
    _undo(path)
    assert _state(path) == before


def test_a_shot_keeps_one_crop_per_aspect_and_clear_takes_one_out(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    square = {"aspect": "1:1", "cy": 0.3}
    _send(path, "SetShotFraming", {"shot_id": "s1", "framing": BOX})
    _send(path, "SetShotFraming", {"shot_id": "s1", "framing": square})
    assert _shot(path).framing == {
        "9:16": FrameBox(aspect="9:16", cx=0.4, zoom=1.5),
        "1:1": FrameBox(aspect="1:1", cy=0.3),
    }
    _send(path, "SetShotFraming", {"shot_id": "s1", "clear": "9:16"})
    assert list(_shot(path).framing or {}) == ["1:1"]
    _send(path, "SetShotFraming", {"shot_id": "s1", "clear": "1:1"})
    assert _shot(path).framing is None
    assert _shot(path, "s2").framing is None


@pytest.mark.parametrize(
    ("command", "target"),
    [("SetShotFraming", {"shot_id": "s1"}), ("SetCameraFraming", {"camera_id": "camA"})],
)
def test_all_of_the_picture_is_one_undo_step_and_the_crop_stays_beside_it(
    tmp_path: Path, command: str, target: dict[str, str]
) -> None:
    path = _episode(tmp_path)

    def held() -> dict[Any, FrameBox]:
        project = load_project(path)
        owner = project.timeline.program.shots if "shot_id" in target else project.timeline.cameras
        return owner[0].framing or {}

    _send(path, command, {**target, "framing": BOX})
    before = _state(path)
    _send(path, command, {**target, "framing": {**BOX, "whole": True}})
    assert held() == {"9:16": FrameBox(aspect="9:16", cx=0.4, zoom=1.5, whole=True)}
    _undo(path)
    assert _state(path) == before
    _send(path, command, {**target, "framing": {**BOX, "whole": True}})
    _send(path, command, {**target, "framing": {**BOX, "whole": False}})
    assert held() == {"9:16": FrameBox(aspect="9:16", cx=0.4, zoom=1.5)}
    assert _state(path) == before
    assert "whole" not in "".join([_state(path)[0], *_state(path)[1]])  # As every older file.
    _send(path, command, {**target, "framing": {**BOX, "whole": True}})
    _send(path, command, {**target, "clear": "9:16"})
    assert held() == {}


_UPRIGHT = {"aspect": "9:16", "cx": 0.3, "cy": 0.6, "zoom": 1.5}


@pytest.mark.parametrize("by", ["cli", "tool"])
@pytest.mark.parametrize("kind", ["shot", "camera"])
def test_fill_the_frame_brings_back_the_crop_there_was_before_show_all_of_it(
    tmp_path: Path, by: str, kind: str
) -> None:
    path = _episode(tmp_path)
    target = "s1" if kind == "shot" else "camA"

    def frame(**box: Any) -> None:
        if by == "tool":
            _tool(path, f"frame_{kind}", **{f"{kind}_id": target}, framing=box)
            return
        whole = {None: (), True: ("--whole",), False: ("--fill",)}[box.pop("whole", None)]
        given = [text for name, value in box.items() for text in (f"--{name}", str(value))]
        _cli(path, "framing", kind, target, *given, *whole)

    def held() -> FrameBox:
        project = load_project(path)
        owner = _shot(path) if kind == "shot" else project.timeline.cameras[0]
        return (owner.framing or {})["9:16"]

    crop = FrameBox.model_validate(_UPRIGHT)
    frame(**_UPRIGHT)
    frame(aspect="9:16", whole=True)
    assert held() == crop.model_copy(update={"whole": True})
    frame(aspect="9:16", whole=False)
    assert held() == crop
    # What is given counts, also where it is what a crop has by itself.
    frame(aspect="9:16", whole=True, cx=0.5, zoom=1.0)
    assert held() == FrameBox(aspect="9:16", cy=0.6, whole=True)
    # A crop that says nothing of it is a new one.
    frame(aspect="9:16", cx=0.7)
    assert held() == FrameBox(aspect="9:16", cx=0.7)


def test_a_shot_that_shows_whole_keeps_the_crop_its_camera_lent_it(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _send(path, "SetCameraFraming", {"camera_id": "camA", "framing": _UPRIGHT})
    for whole in (True, False):
        box = {"aspect": "9:16", "whole": whole}
        _send(path, "SetShotFraming", {"shot_id": "s1", "framing": box})
        kept = FrameBox.model_validate({**_UPRIGHT, "whole": whole})
        assert _shot(path).framing == {"9:16": kept}


@pytest.mark.parametrize("since", [False, True])
def test_a_held_show_all_of_it_keeps_the_crop_there_is(tmp_path: Path, since: bool) -> None:
    """On approval it takes over the rest of the crop. A crop chosen since it was asked stays."""
    path = _episode(tmp_path)
    whole = {"aspect": "9:16", "zoom": 1.0, "whole": True}
    crop = {"shot_id": "s1", "framing": _UPRIGHT}
    if not since:
        _send(path, "SetShotFraming", crop)
    _submit(path, "SetShotFraming", {"shot_id": "s1", "framing": whole}, "agent", HOST_AGENT)
    if since:
        _send(path, "SetShotFraming", crop)
    _submit(path, "ApproveEdits", {"ids": [_held(path)]}, "host", HOST_PERSON)
    kept = _UPRIGHT if since else {**_UPRIGHT, **whole}
    assert _shot(path).framing == {"9:16": FrameBox.model_validate(kept)}


def test_a_shot_can_crop_a_camera_that_shows_whole_and_the_other_way_round(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    whole = {"aspect": "9:16", "whole": True}
    _send(path, "SetCameraFraming", {"camera_id": "camA", "framing": whole})

    def shows_whole(aspect: Any) -> bool:
        box = resolve_frame_box(_shot(path).framing, aspect, load_project(path).timeline.cameras[0])
        return box is not None and box.whole

    # Each shape has its own choice, and 4:5 goes with 9:16.
    assert [shows_whole(a) for a in ("9:16", "4:5", "16:9", "1:1")] == [True, True, False, False]
    _send(path, "SetShotFraming", {"shot_id": "s1", "framing": BOX})
    assert not shows_whole("9:16")
    _send(path, "SetShotFraming", {"shot_id": "s1", "clear": "9:16"})
    assert shows_whole("9:16")
    _send(path, "SetCameraFraming", {"camera_id": "camA", "framing": BOX})
    _send(path, "SetShotFraming", {"shot_id": "s1", "framing": whole})
    assert shows_whole("9:16")


def test_a_crop_pins_the_shot_and_clearing_one_changes_no_pin(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    assert _send(path, "SetShotFraming", {"shot_id": "s1", "clear": "9:16"})["changed"] is False
    assert _shot(path).source == "auto"
    _send(path, "SetShotFraming", {"shot_id": "s1", "framing": BOX})
    assert (_shot(path).source, _shot(path).reason) == ("pinned", "manual_pin")
    _send(path, "SetShotFraming", {"shot_id": "s1", "clear": "9:16"})
    assert _shot(path).source == "pinned"
    assert _shot(path, "s2").source == "auto"


def test_the_director_keeps_a_framed_shot_when_it_cuts_the_show_again(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project(enabled=True))
    _send(path, "SetProgramMode", {"mode": "manual"})
    _send(path, "SetProgramMode", {"mode": "auto"})
    framed = next(s for s in load_project(path).timeline.program.shots if s.source == "auto")
    _send(path, "SetShotFraming", {"shot_id": framed.id, "framing": BOX})
    kept = _shot(path, framed.id)

    _send(path, "SetDirectorParams", {"min_shot_sec": 4.0, "max_shot_sec": 60.0})

    assert _shot(path, framed.id) == kept


def test_a_camera_keeps_one_crop_per_aspect_and_clear_removes_one(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    wide = {"aspect": "16:9", "cx": 0.6, "zoom": 1.2}
    _send(path, "SetCameraFraming", {"camera_id": "camA", "framing": BOX})
    _send(path, "SetCameraFraming", {"camera_id": "camA", "framing": wide})
    cameras = {c.id: c.framing for c in load_project(path).timeline.cameras}
    upright, show = FrameBox(aspect="9:16", cx=0.4, zoom=1.5), FrameBox.model_validate(wide)
    assert cameras == {"camA": {"9:16": upright, "16:9": show}, "camB": None}
    _send(path, "SetCameraFraming", {"camera_id": "camA", "clear": "16:9"})
    assert load_project(path).timeline.cameras[0].framing == {"9:16": upright}
    _send(path, "SetCameraFraming", {"camera_id": "camA", "clear": "9:16"})
    assert load_project(path).timeline.cameras[0].framing is None


def test_captions_change_only_what_is_named(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _send(path, "SetCaptions", {"enabled": True, "style_id": "bold", "max_lines": 1})
    _send(path, "SetCaptions", {"max_lines": 3})
    captions = load_project(path).timeline.program.captions
    assert (captions.enabled, captions.style_id, captions.max_lines) == (True, "bold", 3)


def test_colors_change_only_what_is_named_and_clear_brings_the_usual_ones_back(
    tmp_path: Path,
) -> None:
    path = _episode(tmp_path)
    usual = VideoColors()
    _send(path, "SetVideoColors", {"box": "#102030"})
    _send(path, "SetVideoColors", {"text": "#ffee00"})
    assert load_project(path).timeline.program.colors == VideoColors(text="#FFEE00", box="#102030")
    assert not _send(path, "SetVideoColors", {"text": "#FFEE00"})["changed"]
    _send(path, "SetVideoColors", {"clear": True})
    assert load_project(path).timeline.program.colors == usual
    assert "colors" not in json.loads(path.read_text(encoding="utf-8"))["timeline"].get(
        "program", {}
    )


def test_outputs_set_the_rates_they_name_and_clear_goes_back_to_the_presets(
    tmp_path: Path,
) -> None:
    path = _episode(tmp_path)
    vertical, wide = get_export_preset("social_vertical"), get_export_preset("youtube_1080p")

    def rates() -> tuple[float, float]:
        project = load_project(path)
        return _program_fps(project, vertical).fps, _program_fps(project, wide).fps

    own = rates()
    _send(path, "SetOutputs", {"outputs": RATES})
    assert rates() == (pytest.approx(29.97, abs=1e-3), 25.0)
    portrait = get_export_preset("social_portrait")
    assert _program_fps(load_project(path), portrait).fps == rates()[0]
    _send(path, "SetOutputs", {"outputs": [{**RATES[0], "fps_num": 60, "fps_den": 1}]})
    assert rates() == (60.0, 25.0)
    _send(path, "SetOutputs", {"clear": True})
    assert rates() == own


def test_output_rates_keep_the_rest_of_each_output(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    project.timeline.program.outputs = [
        ProgramOutput(id="reel", aspect="9:16", preset="shorts", social_candidate_id="c1"),
        ProgramOutput(id="wide", aspect="16:9", preset="youtube", fps_num=30000, fps_den=1001),
    ]
    path = _saved(tmp_path, project)
    rows = [{"aspect": "16:9", "fps_num": 25}, {"aspect": "9:16", "fps_num": 24}]

    assert _send(path, "SetOutputs", {"outputs": rows})["changed"]
    outputs = load_project(path).timeline.program.outputs
    assert [(o.id, o.preset, o.social_candidate_id, o.fps_num, o.fps_den) for o in outputs] == [
        ("reel", "shorts", "c1", 24, 1),
        ("wide", "youtube", None, 25, 1),
    ]
    head = load_project(path).history.head_id()

    assert not _send(path, "SetOutputs", {"outputs": rows[::-1]})["changed"]
    assert load_project(path).history.head_id() == head


def _box(**changes: Any) -> dict[str, Any]:
    return {"shot_id": "s1", "framing": {**BOX, **changes}}


@pytest.mark.parametrize(
    ("command", "payload", "code"),
    [
        ("SetShotFraming", {"shot_id": "nope", "framing": BOX}, "shot_not_found"),
        ("SetShotFraming", {"shot_id": "nope", "clear": "9:16"}, "shot_not_found"),
        ("SetCameraFraming", {"camera_id": "nope", "framing": BOX}, "camera_not_found"),
        ("SetShotFraming", _box(aspect="4:5"), "invalid_payload"),
        ("SetShotFraming", _box(cx=1.2), "invalid_payload"),
        ("SetShotFraming", _box(cy=-0.1), "invalid_payload"),
        ("SetShotFraming", _box(zoom=0.5), "invalid_payload"),
        ("SetShotFraming", _box(zoom=float("nan")), "invalid_payload"),
        ("SetShotFraming", _box(x=1), "invalid_payload"),
        ("SetShotFraming", {"shot_id": "s1"}, "invalid_payload"),
        ("SetShotFraming", {**_box(), "clear": "9:16"}, "invalid_payload"),
        ("SetShotFraming", {"shot_id": "s1", "clear": "4:5"}, "invalid_payload"),
        ("SetShotFraming", {**_box(), "camera_id": ""}, "invalid_payload"),
        ("SetShotFraming", {**_box(), "instead_of": {"aspect": "1:1"}}, "invalid_payload"),
        (
            "SetCameraFraming",
            {"camera_id": "camA", "clear": "9:16", "instead_of": BOX},
            "invalid_payload",
        ),
        ("SetCameraFraming", {"camera_id": "camA"}, "invalid_payload"),
        ("SetCameraFraming", {"camera_id": "camA", "clear": False}, "invalid_payload"),
        (
            "SetCameraFraming",
            {"camera_id": "camA", "framing": BOX, "clear": True},
            "invalid_payload",
        ),
        ("SetCaptions", {}, "invalid_payload"),
        ("SetCaptions", {"max_lines": 0}, "invalid_payload"),
        ("SetCaptions", {"style_id": "gold"}, "invalid_payload"),
        ("SetVideoColors", {}, "invalid_payload"),
        ("SetVideoColors", {"text": "red"}, "invalid_payload"),
        ("SetVideoColors", {"text": "#FFF"}, "invalid_payload"),
        ("SetVideoColors", {"text": "#FFFFFF", "clear": True}, "invalid_payload"),
        ("SetVideoFont", {}, "invalid_payload"),
        ("SetVideoFont", {"font": "papyrus"}, "invalid_payload"),
        ("SetOutputs", {}, "invalid_payload"),
        ("SetOutputs", {"outputs": []}, "invalid_payload"),
        ("SetOutputs", {"outputs": RATES, "clear": True}, "invalid_payload"),
        ("SetOutputs", {"outputs": [RATES[1], RATES[1]]}, "invalid_payload"),
        ("SetOutputs", {"outputs": [{"aspect": "16:9", "fps_num": 241}]}, "invalid_payload"),
        ("SetOutputs", {"outputs": [{"aspect": "16:9", "fps_num": 0}]}, "invalid_payload"),
        ("SetOutputs", {"outputs": [{**RATES[1], "preset": "x"}]}, "invalid_payload"),
    ],
)
def test_a_bad_edit_is_refused_and_changes_nothing(
    tmp_path: Path, command: str, payload: dict[str, Any], code: str
) -> None:
    path = _episode(tmp_path)
    before = _state(path)
    with pytest.raises(CodedError) as refused:
        _send(path, command, payload)
    assert refused.value.code == code
    assert _state(path) == before


@pytest.mark.parametrize(("command", "payload"), COMMANDS)
def test_an_audio_only_project_is_refused(
    tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    path = _saved(tmp_path, strip_video(talk_project()))
    before = path.read_bytes()
    with pytest.raises(CodedError) as refused:
        _send(path, command, payload)
    assert refused.value.code == "project_has_no_video"
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("command", "payload", "said"),
    [
        (*COMMANDS[0], "Frame shot s1 at 9:16: center 0.4, 0.5, zoom 1.5"),
        ("SetCameraFraming", COMMANDS[1][1], "Frame camera camA at 9:16"),
        (
            "SetCameraFraming",
            {"camera_id": "camA", "framing": {"aspect": "1:1", "whole": True}},
            "Show all of the picture of camera camA at 1:1",
        ),
        (
            "SetShotFraming",
            {"shot_id": "s1", "framing": {"aspect": "9:16", "cx": 0.2, "whole": False}},
            "Fill the frame with shot s1 at 9:16 again: cx 0.2",
        ),
        (*COMMANDS[2], "Set captions (enabled True, style_id bold, max_lines 3)"),
        (*COMMANDS[3], "Export 9:16 at 29.97 fps, 16:9 at 25 fps"),
        (*COMMANDS[4], "Set the video colors: text #FFEE00, highlight #00FF88"),
        (*COMMANDS[5], "Set the font of titles and captions: Source Serif 4"),
    ],
)
def test_an_agent_edit_says_what_it_does_and_waits_for_the_host(
    tmp_path: Path, command: str, payload: dict[str, Any], said: str
) -> None:
    path = _episode(tmp_path)
    before = _state(path)

    _submit(path, command, payload, "agent", HOST_AGENT)

    assert _state(path) == before
    (held,) = [e for e in load_project(path).edit_decisions if e.command_proposal is not None]
    assert said in held.reason
    _submit(path, "ApproveEdits", {"ids": [held.id]}, "host", HOST_PERSON)
    assert _state(path) != before


@pytest.mark.parametrize(
    ("command", "payload", "said"),
    [
        ("SetShotFraming", {"shot_id": "s1", "clear": "9:16"}, "Clear the 9:16 framing of shot s1"),
        (
            "SetCameraFraming",
            {"camera_id": "camA", "clear": "1:1"},
            "the 1:1 framing of camera camA",
        ),
        ("SetOutputs", {"clear": True}, "Export at the preset frame rates"),
    ],
)
def test_a_held_clear_says_what_it_clears(
    tmp_path: Path, command: str, payload: dict[str, Any], said: str
) -> None:
    path = _episode(tmp_path)
    _submit(path, command, payload, "agent", HOST_AGENT)
    (held,) = [e for e in load_project(path).edit_decisions if e.command_proposal is not None]
    assert said in held.reason


@pytest.mark.parametrize(("command", "payload"), COMMANDS)
@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_a_share_role_is_refused(
    tmp_path: Path, role: str, command: str, payload: dict[str, Any]
) -> None:
    path = _episode(tmp_path)
    with pytest.raises(PermissionError) as refused:
        _submit(path, command, payload, "guest", guest_actor(capabilities_for_role(role)))
    assert getattr(refused.value, "code", None) == "share_capability_required"


def _tool(path: Path, action: Any, **given: Any) -> dict[str, Any]:
    return json.loads(video_picture_tool(str(path), action, **given))


def test_the_mcp_tools_change_and_show_the_picture(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _tool(path, "frame_shot", shot_id="s1", framing=BOX)
    _tool(path, "frame_camera", camera_id="camB", framing={"aspect": "16:9", "zoom": 2})
    _tool(path, "captions", look={"enabled": True})
    _tool(path, "colors", look={"box": "#102030"})
    _tool(path, "font", look={"font": "nunito"})
    _tool(path, "outputs", outputs=RATES)

    shown = json.loads(video_program_tool(str(path), "show"))
    assert [s["framing"] for s in shown["shots"]] == [
        [{"aspect": "9:16", "cx": 0.4, "cy": 0.5, "zoom": 1.5, "whole": False}],
        [],
    ]
    assert [c["framing"] for c in shown["cameras"]] == [
        [],
        [{"aspect": "16:9", "cx": 0.5, "cy": 0.5, "zoom": 2.0, "whole": False}],
    ]
    assert shown["captions"] == {"enabled": True, "style_id": None, "max_lines": 2}
    assert shown["colors"] == {"text": "#FFFFFF", "box": "#102030", "highlight": "#FFD400"}
    assert shown["font"] == "nunito"
    assert shown["outputs"] == [RATES[0], {**RATES[1], "fps_den": 1}]

    _tool(path, "frame_shot", shot_id="s1", clear="9:16")
    _tool(path, "frame_camera", camera_id="camB", clear="16:9")
    assert _shot(path).framing is None
    assert load_project(path).timeline.cameras[1].framing is None


def test_the_mcp_tool_refuses_a_field_the_action_does_not_take(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    with pytest.raises(CodedValueError) as extra:
        _tool(path, "captions", look={"enabled": True}, shot_id="s1")
    assert extra.value.code == "invalid_payload"
    with pytest.raises(CodedValueError) as unknown:
        _tool(path, "crop")
    assert unknown.value.code == "invalid_arguments"


def _cli(path: Path, *args: str, exit_code: int = 0) -> str:
    result = CliRunner().invoke(app, ["video", *args, "--project", str(path)])
    assert result.exit_code == exit_code, result.output
    return click.unstyle(result.output)


def test_the_cli_changes_the_picture(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    crop = ("--aspect", "9:16", "--cx", "0.4", "--zoom", "1.5")
    assert _cli(path, "framing", "shot", "s1", *crop) == "framed s1 9:16\n"
    assert _cli(path, "framing", "shot", "s1", *crop) == "unchanged\n"
    assert _shot(path).framing == {"9:16": FrameBox(aspect="9:16", cx=0.4, zoom=1.5)}
    cleared = _cli(path, "framing", "shot", "s1", "--aspect", "9:16", "--clear")
    assert cleared == "cleared s1 9:16\n"
    assert _cli(path, "framing", "camera", "camA", *crop) == "framed camA 9:16\n"
    assert _cli(path, "framing", "camera", "camA", "--clear") == "unchanged\n"
    cleared = _cli(path, "framing", "camera", "camA", "--aspect", "9:16", "--clear")
    assert cleared == "cleared camA 9:16\n"
    whole = ("--aspect", "1:1", "--whole")
    for kind, name in (("shot", "s1"), ("camera", "camA")):
        assert _cli(path, "framing", kind, name, *whole) == f"framed {name} 1:1\n"
        both = _cli(path, "framing", kind, name, *whole, "--clear", exit_code=2)
        assert "not both" in both
        refill = _cli(
            path, "framing", kind, name, "--aspect", "1:1", "--fill", "--clear", exit_code=2
        )
        assert "not both" in refill
    square = {"1:1": FrameBox(aspect="1:1", whole=True)}
    assert _shot(path).framing == square == load_project(path).timeline.cameras[0].framing
    assert _cli(path, "captions", "--on", "--style", "bold") == "captions changed\n"
    assert load_project(path).timeline.program.captions.style_id == "bold"
    assert _cli(path, "colors", "--box", "102030", "--text", "#ffee00") == "colors changed\n"
    assert load_project(path).timeline.program.colors == VideoColors(text="#FFEE00", box="#102030")
    assert _cli(path, "colors", "--clear") == "colors changed\n"
    assert _cli(path, "colors", "--clear") == "unchanged\n"
    assert _cli(path, "font", "source_serif") == "font changed\n"
    assert load_project(path).timeline.program.font == "source_serif"
    assert _cli(path, "font", "source_serif") == "unchanged\n"
    reply = json.loads(_cli(path, "outputs", "16:9=25", "9:16=30000/1001", "--json"))
    assert reply["changed"] is True
    outputs = load_project(path).timeline.program.outputs
    assert [(o.aspect, o.fps_num, o.fps_den) for o in outputs] == [
        ("16:9", 25, 1),
        ("9:16", 30000, 1001),
    ]
    assert _cli(path, "outputs", "--clear") == "outputs changed\n"
    assert load_project(path).timeline.program.outputs == []


def test_the_cli_writes_a_caption_file_and_changes_nothing(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    before = path.read_bytes()
    reply = json.loads(_cli(path, "captions", "--file", "srt", "--aspect", "9:16", "--json"))
    made = path.parent / reply["output_relpath"]
    assert made.parent == path.parent / "export" and made.name.endswith(" captions 9x16.srt")
    assert made.read_text(encoding="utf-8").count("-->") == reply["cue_count"] > 0
    said = _cli(path, "captions", "--file", "vtt")
    assert said.startswith("Wrote export/") and " captions.vtt (" in said
    assert path.read_bytes() == before

    for args in (["--file", "srt", "--on"], ["--aspect", "9:16"], ["--on", "--mark-word"]):
        assert "--file" in _cli(path, "captions", *args, exit_code=2)
    for fmt in ("srt", "vtt"):
        said = _cli(path, "captions", "--file", fmt, "--mark-word", exit_code=2)
        assert "--mark-word goes with --file ass" in said
    assert path.read_bytes() == before


@pytest.mark.parametrize("args", [[], ["16:9"], ["16:9=fast"], ["16:9=30", "--clear"]])
def test_the_cli_says_how_to_write_a_rate(tmp_path: Path, args: list[str]) -> None:
    path = _episode(tmp_path)
    assert "ASPECT=FPS" in _cli(path, "outputs", *args, exit_code=2)


def _faces(monkeypatch: pytest.MonkeyPatch, at: tuple[float, float] | None) -> list[str | None]:
    """The face finder sees one face at *at* in every frame, or none; returns the shots asked for."""
    asked: list[str | None] = []

    def sample(_ws: Any, *, shot: Shot | None, **_: Any) -> list[SampledFrameDetections]:
        asked.append(shot and shot.id)
        faces = () if at is None else (_face(*at),)
        return [SampledFrameDetections(time_sec=float(t), detections=faces) for t in range(5)]

    monkeypatch.setattr(video_reframe, "sample_camera_face_detections", sample)
    return asked


def _face(x: float, y: float) -> FaceDetection:
    eye = Point2D(x, y)
    marks = FaceLandmarks(eye, eye, eye, eye, eye)
    return FaceDetection(x=x - 0.05, y=y - 0.1, width=0.1, height=0.2, score=0.95, landmarks=marks)


def test_auto_frame_crops_around_the_faces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _episode(tmp_path)
    asked = _faces(monkeypatch, (0.3, 0.4))
    done = _tool(path, "auto_frame", shot_id="s1")
    assert done["changed"] is True
    assert done["found"]["source"] == "yunet"
    framing = _shot(path).framing or {}
    assert list(framing) == ["9:16"]
    assert framing["9:16"].cx == pytest.approx(0.3, abs=0.02)

    said = _cli(path, "framing", "auto", "--camera", "camA", "--aspect", "1:1")
    assert said.startswith("framed camA 1:1 at 0.3")
    crop = load_project(path).timeline.cameras[0].framing
    assert crop is not None
    assert list(crop) == ["1:1"]
    assert asked == ["s1", None]
    again = json.loads(
        _cli(path, "framing", "auto", "--camera", "camA", "--aspect", "1:1", "--json")
    )
    assert (again["changed"], again["found"]["camera_id"]) == (False, "camA")


def _meanwhile(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Another window edits the show while the face finder looks, and it finds a face."""

    def sample(*_: Any, **__: Any) -> list[SampledFrameDetections]:
        change()
        return [
            SampledFrameDetections(time_sec=float(t), detections=(_face(0.3, 0.4),))
            for t in range(5)
        ]

    monkeypatch.setattr(video_reframe, "sample_camera_face_detections", sample)


@pytest.mark.parametrize("given", [{"shot_id": "s1"}, {"camera_id": "camA"}])
@pytest.mark.parametrize("before", [None, {**BOX, "cx": 0.61234, "zoom": 6.0}])
def test_a_crop_set_while_the_faces_are_looked_for_stays(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    given: dict[str, str],
    before: dict[str, Any] | None,
) -> None:
    path = _episode(tmp_path)
    command = "SetShotFraming" if "shot_id" in given else "SetCameraFraming"
    if before:
        _send(path, command, {**given, "framing": before})
    newer = {"aspect": "9:16", "cx": 0.2, "cy": 0.6, "zoom": 2.0}
    _meanwhile(monkeypatch, lambda: _send(path, command, {**given, "framing": newer}))

    with pytest.raises(CodedError) as refused:
        _tool(path, "auto_frame", **given)
    assert refused.value.code == "crop_changed"
    assert str(refused.value) == (
        "The crop was changed after this one was worked out, so the newer one stays."
    )
    held = _shot(path) if "shot_id" in given else load_project(path).timeline.cameras[0]
    assert (held.framing or {})["9:16"] == FrameBox.model_validate(newer)

    flag, target = ("--shot", "s1") if "shot_id" in given else ("--camera", "camA")
    square = {**newer, "aspect": "1:1"}
    _meanwhile(monkeypatch, lambda: _send(path, command, {**given, "framing": square}))
    assert _cli(path, "framing", "auto", flag, target).startswith("framed")
    _meanwhile(monkeypatch, lambda: _send(path, command, {**given, "framing": newer}))
    assert "the newer one stays" in _cli(path, "framing", "auto", flag, target, exit_code=1)


def test_an_auto_frame_of_a_shot_minds_the_crop_that_its_camera_lent_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _episode(tmp_path)
    _meanwhile(
        monkeypatch,
        lambda: _send(path, "SetCameraFraming", {"camera_id": "camA", "framing": BOX}),
    )
    with pytest.raises(CodedError) as refused:
        _tool(path, "auto_frame", shot_id="s1")
    assert refused.value.code == "crop_changed"
    assert _shot(path).framing is None


@pytest.mark.parametrize(("off", "saved"), [(0.0004, True), (0.01, False)])
def test_a_crop_over_one_that_the_app_rounded_is_saved(
    tmp_path: Path, off: float, saved: bool
) -> None:
    path = _episode(tmp_path)
    _send(path, "SetCameraFraming", {"camera_id": "camA", "framing": BOX})
    over = {**BOX, "cx": BOX["cx"] + off}
    payload = {"camera_id": "camA", "framing": {**BOX, "cx": 0.7}, "instead_of": over}
    if saved:
        assert _send(path, "SetCameraFraming", payload)["changed"]
        return
    with pytest.raises(CodedError) as refused:
        _send(path, "SetCameraFraming", payload)
    assert refused.value.code == "crop_changed"


def test_a_crop_never_lands_on_another_camera_of_the_shot(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _send(path, "SetShotAngle", {"shot_id": "s1", "cam": "camB"})
    for change in ({"framing": BOX}, {"clear": "9:16"}):
        with pytest.raises(CodedError) as refused:
            _send(path, "SetShotFraming", {"shot_id": "s1", "camera_id": "camA", **change})
        assert refused.value.code == "shot_not_found"
    assert _shot(path).framing is None
    said = _cli(path, "framing", "shot", "s1", "--camera", "camA", "--aspect", "9:16", exit_code=1)
    assert "shows another camera now" in said
    _cli(path, "framing", "shot", "s1", "--aspect", "9:16", "--zoom", "2")
    assert _shot(path).framing


def _held(path: Path) -> str:
    (held,) = [e for e in load_project(path).edit_decisions if e.command_proposal is not None]
    return held.id


@pytest.mark.parametrize("named", [True, False])
def test_a_held_crop_is_for_the_camera_it_was_asked_for(tmp_path: Path, named: bool) -> None:
    path = _episode(tmp_path)
    if named:
        with acting_as(HOST_AGENT), pytest.raises(HeldForHost):
            _tool(path, "frame_shot", shot_id="s1", framing=BOX)
    else:  # held by a version that did not name the camera
        _submit(path, "SetShotFraming", {"shot_id": "s1", "framing": BOX}, "agent", HOST_AGENT)
    _send(path, "SetShotAngle", {"shot_id": "s1", "cam": "camB"})
    _submit(path, "ApproveEdits", {"ids": [_held(path)]}, "host", HOST_PERSON)
    assert (_shot(path).framing is None) is named


def test_a_late_crop_does_not_reach_the_pin_made_after_an_undo(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    first = _send(path, "PinShot", {"cam": "camB", "start": 2.0, "end": 4.0})["shot_id"]
    _undo(path)
    second = _send(path, "PinShot", {"cam": "camB", "start": 6.0, "end": 8.0})["shot_id"]
    assert first != second
    with pytest.raises(CodedError) as refused:
        _send(path, "SetShotFraming", {"shot_id": first, "framing": BOX})
    assert refused.value.code == "shot_not_found"


def test_an_unreadable_camera_keeps_its_crop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _episode(tmp_path)
    monkeypatch.setattr(video_reframe, "sample_camera_face_detections", lambda *_a, **_k: [])
    kept = _tool(path, "auto_frame", camera_id="camA")
    assert kept["summary"] == "The camera's video can't be read, so the crop stays as it is"


def test_an_agents_auto_frame_waits_for_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _episode(tmp_path)
    _faces(monkeypatch, (0.3, 0.4))
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost, match=r"0\.3"):
        _tool(path, "auto_frame", shot_id="s1")
    assert _shot(path).framing is None


@pytest.mark.parametrize("on", ["camera", "shot"])
def test_auto_frame_leaves_a_picture_that_shows_whole_alone_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: str
) -> None:
    path = _episode(tmp_path)
    asked = _faces(monkeypatch, (0.3, 0.4))
    whole = {"aspect": "9:16", "whole": True}
    if on == "camera":
        _tool(path, "frame_camera", camera_id="camA", framing=whole)
        targets = [{"camera_id": "camA"}, {"shot_id": "s1"}]
    else:
        _tool(path, "frame_shot", shot_id="s1", framing=whole)
        targets = [{"shot_id": "s1"}]
    before = _state(path)

    said = "All of the picture shows, so there is no crop to move"
    for target in targets:
        kept = _tool(path, "auto_frame", **target)
        assert kept == {"changed": False, "summary": said, "found": None}
        flag = "--shot" if "shot_id" in target else "--camera"
        args = ("framing", "auto", flag, *target.values())
        assert _cli(path, *args) == said + "\n"
        assert json.loads(_cli(path, *args, "--json")) == kept
    assert _state(path) == before
    assert asked == []
    # Another shape has its own crop.
    assert _tool(path, "auto_frame", aspect="1:1", **targets[0])["changed"] is True


def test_an_auto_frame_minds_that_the_picture_was_shown_whole_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _episode(tmp_path)
    whole = {"aspect": "9:16", "whole": True}
    change = {"shot_id": "s1", "framing": whole}
    _meanwhile(monkeypatch, lambda: _send(path, "SetShotFraming", change))
    with pytest.raises(CodedError) as refused:
        _tool(path, "auto_frame", shot_id="s1")
    assert refused.value.code == "crop_changed"
    assert (_shot(path).framing or {})["9:16"].whole


def test_auto_frame_without_a_clear_face_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _episode(tmp_path)
    _tool(path, "frame_shot", shot_id="s1", framing=BOX)
    _faces(monkeypatch, None)
    kept = _tool(path, "auto_frame", shot_id="s1")
    assert (kept["changed"], kept["found"]["source"]) == (False, "fallback")
    assert kept["summary"] == "No clear face, so the crop stays as it is"
    assert _cli(path, "framing", "auto", "--shot", "s1") == kept["summary"] + "\n"
    assert _shot(path).framing == {"9:16": FrameBox(aspect="9:16", cx=0.4, zoom=1.5)}


@pytest.mark.parametrize(
    ("given", "code"),
    [
        ({}, "invalid_arguments"),
        ({"shot_id": "s1", "camera_id": "camA"}, "invalid_arguments"),
        ({"shot_id": "gone"}, "shot_not_found"),
        ({"camera_id": "gone"}, "camera_not_found"),
        ({"shot_id": "s1", "aspect": "4:5"}, "invalid_aspect_ratio"),
        ({"shot_id": "s1", "framing": BOX}, "invalid_payload"),
    ],
)
def test_auto_frame_refuses_a_bad_target(tmp_path: Path, given: dict[str, Any], code: str) -> None:
    with pytest.raises(CodedValueError) as refused:
        _tool(_episode(tmp_path), "auto_frame", **given)
    assert refused.value.code == code

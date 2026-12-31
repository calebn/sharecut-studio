"""The overlay document commands: one undo step each, host only, agents held (VID-18, #6045)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.video_fixtures import strip_video, talk_project
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON, guest_actor
from podcast_mcp.cli.main import app
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.mcp.tools.video import video_overlay_tool
from podcast_mcp.models import (
    EpisodeProject,
    Overlay,
    SourceRecording,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import Actor, acting_as
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.util.coded_error import CodedError, CodedValueError

pytestmark = pytest.mark.agent_review_required

BOX = {"16:9": {"aspect": "16:9", "cx": 0.4, "zoom": 1.5}}
EDITS: list[tuple[str, dict[str, Any]]] = [
    ("AddOverlay", {"kind": "lower_third", "ref": "track-0", "start": 40.0, "end": 44.0}),
    ("MoveOverlay", {"overlay_id": "clip", "start": 30.0}),
    ("TrimOverlay", {"overlay_id": "clip", "end": 28.0}),
    ("UpdateOverlay", {"overlay_id": "clip", "framing": BOX}),
    ("RemoveOverlay", {"overlay_id": "clip"}),
]


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.meta.workspace_dir = str(tmp_path.resolve())
    for name in ("desk.mp4", "wide.mp4", "card.png"):
        (tmp_path / "raw").mkdir(exist_ok=True)
        (tmp_path / "raw" / name).write_bytes(b"media")
    return save_project(project)


def _episode(tmp_path: Path) -> Path:
    """Row 0 holds b-roll "clip" at 20 to 26 s and still "card" at 50 to 55 s."""
    project = talk_project(enabled=False)
    project.sources += [
        SourceRecording(id="desk", path="raw/desk.mp4"),
        SourceRecording(id="card", path="raw/card.png"),
        SourceRecording(id="gone", path="raw/gone.mp4"),
    ]
    project.timeline.program.overlays = [
        Overlay(id="clip", kind="broll", start=20.0, end=26.0, ref="desk"),
        Overlay(id="card", kind="still", start=50.0, end=55.0, ref="card"),
    ]
    return _saved(tmp_path, project)


def _send(path: Path, command: Any, payload: dict[str, Any]) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _overlays(path: Path) -> dict[str, Overlay]:
    return {o.id: o for o in load_project(path).timeline.program.overlays}


def _span(path: Path, overlay_id: str = "clip") -> tuple[float, float, int]:
    overlay = _overlays(path)[overlay_id]
    return overlay.start, overlay.end, overlay.z


def _state(path: Path) -> tuple[str, list[str]]:
    project = load_project(path)
    return project.timeline.program.model_dump_json(), [s.id for s in project.sources]


def _undo(path: Path) -> None:
    head = load_project(path).history.head_id()
    _send(path, "UndoHistory", {"expected_head_id": head})


def _submit(path: Path, command: Any, payload: dict[str, Any], role: Any, actor: Any) -> None:
    DocumentSyncService.open(str(path)).submit(
        DocumentCommand(type=command, payload=payload, client_id=role, client_seq=None, role=role),
        actor=actor,
    )


@pytest.mark.parametrize(("command", "payload"), EDITS)
def test_each_edit_is_one_labelled_undo_step(
    tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    path = _episode(tmp_path)
    before = _state(path)

    reply = _send(path, command, payload)

    told = {"changed", "overlay_id", "source_id", "note", "history_head_id", "edit_head_id"}
    assert set(reply) == told
    assert reply["changed"] is True
    assert _state(path) != before
    history = load_project(path).history
    verb = {"UpdateOverlay": "change"}.get(command, command.removesuffix("Overlay").lower())
    assert [e.label for e in history.entries][-1] == f"after {verb} overlay"
    assert reply["history_head_id"] == history.head_id()
    _undo(path)
    assert _state(path) == before


def test_a_lower_third_has_its_own_name_line_and_side(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    base = {"kind": "lower_third", "ref": "track-0", "start": 40.0, "end": 44.0}
    texts = {"name": "  Dr. Alice Rivera ", "subtitle": "Host", "align": "right"}
    title = _send(path, "AddOverlay", {**base, **texts})["overlay_id"]

    def text() -> tuple[str | None, str | None, str]:
        overlay = _overlays(path)[title]
        return overlay.name, overlay.subtitle, overlay.align

    assert text() == ("Dr. Alice Rivera", "Host", "right")
    # An edit changes only what it names.
    _send(path, "UpdateOverlay", {"overlay_id": title, "subtitle": "Guest"})
    _send(path, "MoveOverlay", {"overlay_id": title, "start": 41.0})
    assert text() == ("Dr. Alice Rivera", "Guest", "right")
    _send(path, "UpdateOverlay", {"overlay_id": title, "name": "", "subtitle": "", "align": "left"})
    assert text() == (None, None, "left")
    plain = _overlays(path)[title].model_dump_json()
    assert not {"name", "subtitle", "align"} & set(json.loads(plain))
    _undo(path)
    assert text() == ("Dr. Alice Rivera", "Guest", "right")

    for command, payload in (
        ("UpdateOverlay", {"overlay_id": "clip", "name": "Desk"}),
        ("UpdateOverlay", {"overlay_id": title, "name": "two\nlines"}),
        ("UpdateOverlay", {"overlay_id": title, "subtitle": "x" * 61}),
        ("UpdateOverlay", {"overlay_id": title, "align": "top"}),
    ):
        with pytest.raises(CodedError):
            _send(path, command, payload)


def test_b_roll_starts_at_a_moment_of_its_clip_and_a_trim_takes_it_along(tmp_path: Path) -> None:
    path = _episode(tmp_path)

    def update(**changes: Any) -> tuple[float, float, float]:
        _send(path, "UpdateOverlay", {"overlay_id": "clip", **changes})
        clip = _overlays(path)["clip"]
        return clip.start, clip.end, clip.source_start

    assert update(source_start=4.0) == (20.0, 26.0, 4.0)
    assert update(start=22.0) == (22.0, 26.0, 6.0)
    assert update(start=17.0) == (17.0, 26.0, 1.0)
    with pytest.raises(CodedValueError, match="no earlier picture"):
        update(start=15.0)
    # New times that don't touch the old ones start the clip where it started.
    assert update(start=80.0, end=95.0) == (80.0, 95.0, 1.0)
    assert update(start=17.0, end=26.0) == (17.0, 26.0, 1.0)
    # A move keeps it, and naming both keeps what was named.
    assert update(start=10.0, end=19.0) == (10.0, 19.0, 1.0)
    assert update(start=5.0, source_start=2.0) == (5.0, 19.0, 2.0)
    assert update(ref="gone-soon", media_path="raw/wide.mp4") == (5.0, 19.0, 0.0)
    update(source_start=3.0)
    assert "source_start" not in _overlays(path)["card"].model_dump()

    project = load_project(path)
    source = project.source_by_id("desk")
    assert source is not None
    source.duration_sec = 8.0
    save_project(project, path)
    with pytest.raises(CodedValueError, match=r"only 8\.0 s long"):
        update(ref="desk", source_start=8.0)
    # A length learned later doesn't stop other edits.
    update(ref="desk", source_start=6.0)
    project = load_project(path)
    source = project.source_by_id("desk")
    assert source is not None
    source.duration_sec = 5.0
    save_project(project, path)
    assert update(z=2) == (5.0, 19.0, 6.0)
    assert update(start=6.0) == (6.0, 19.0, 7.0)
    with pytest.raises(CodedValueError, match="Only b-roll"):
        _send(path, "UpdateOverlay", {"overlay_id": "card", "source_start": 1.0})


def test_add_registers_a_new_source_in_the_same_undo_step(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    before = _state(path)

    reply = _send(
        path,
        "AddOverlay",
        {
            "kind": "broll",
            "ref": "wide shot",
            "start": 20.0,
            "end": 24.0,
            "z": 1,
            "media_path": str(tmp_path / "raw/wide.mp4"),
            "framing": BOX,
        },
    )

    assert (reply["overlay_id"], reply["source_id"]) == ("broll-wide-shot-20000", "wide shot")
    project = load_project(path)
    source = project.source_by_id("wide shot")
    assert source is not None and source.path == "raw/wide.mp4"
    # The project never names a place on the host's disk.
    assert str(tmp_path) not in project.history.model_dump_json()
    added = _overlays(path)[reply["overlay_id"]]
    assert (added.start, added.end, added.z, added.ref) == (20.0, 24.0, 1, "wide shot")
    assert added.framing is not None and added.framing["16:9"].zoom == 1.5
    _undo(path)
    assert _state(path) == before


def test_add_reuses_a_known_source_and_gives_each_overlay_its_own_id(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    again = {"kind": "broll", "ref": "desk", "start": 30.0, "end": 31.0}
    first = _send(path, "AddOverlay", {**again, "media_path": "raw/desk.mp4"})
    second = _send(path, "AddOverlay", {**again, "z": 1})

    assert (first["source_id"], second["source_id"]) == (None, None)
    assert [first["overlay_id"], second["overlay_id"]] == ["broll-desk-30000", "broll-desk-30000-2"]
    assert [s.id for s in load_project(path).sources].count("desk") == 1


_SHAPES = ("16:9", "9:16", "1:1")


def _whole_in(overlay: Overlay) -> list[str]:
    return [aspect for aspect, box in (overlay.framing or {}).items() if box.whole]


@pytest.mark.parametrize(
    ("kind", "given", "whole"),
    [
        ("still", {}, True),
        ("broll", {}, False),
        ("still", {"whole": False}, False),
        ("broll", {"whole": True}, True),
        # Who sends a crop, or says that there is none, means a crop.
        ("still", {"framing": BOX}, False),
        ("still", {"framing": {}}, False),
    ],
)
def test_a_new_still_shows_whole_and_new_b_roll_fills_the_frame(
    tmp_path: Path, kind: str, given: dict[str, Any], whole: bool
) -> None:
    path = _episode(tmp_path)
    before = _state(path)
    ref = "card" if kind == "still" else "desk"
    payload = {"kind": kind, "ref": ref, "start": 1.0, "end": 2.0, **given}
    made = _send(path, "AddOverlay", payload)["overlay_id"]
    added = _overlays(path)[made]
    assert _whole_in(added) == (list(_SHAPES) if whole else [])
    # What was there before looks as it did.
    assert _overlays(path)["card"].framing is None
    _undo(path)
    assert _state(path) == before


def test_showing_all_of_it_keeps_the_crops_and_is_one_undo_step(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _send(path, "UpdateOverlay", {"overlay_id": "clip", "framing": BOX})
    cropped = _state(path)
    assert _send(path, "UpdateOverlay", {"overlay_id": "clip", "whole": False})["changed"] is False

    _send(path, "UpdateOverlay", {"overlay_id": "clip", "whole": True})
    overlay = _overlays(path)["clip"]
    assert _whole_in(overlay) == list(_SHAPES)
    assert overlay.framing is not None and overlay.framing["16:9"].zoom == 1.5
    _undo(path)
    assert _state(path) == cropped
    _send(path, "UpdateOverlay", {"overlay_id": "clip", "whole": True})
    _send(path, "MoveOverlay", {"overlay_id": "clip", "start": 30.0})
    assert _whole_in(_overlays(path)["clip"]) == list(_SHAPES)
    _send(path, "MoveOverlay", {"overlay_id": "clip", "start": 20.0})
    _send(path, "UpdateOverlay", {"overlay_id": "clip", "whole": False})
    assert _state(path) == cropped


def test_a_name_title_has_no_picture_to_show_all_of(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    title = {"kind": "lower_third", "ref": "track-0", "start": 40.0, "end": 44.0}
    with pytest.raises(CodedValueError, match="no picture to show all of"):
        _send(path, "AddOverlay", {**title, "whole": True})
    made = _send(path, "AddOverlay", title)["overlay_id"]
    assert _overlays(path)[made].framing is None


def test_move_keeps_the_length_and_can_change_the_row(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _send(path, "MoveOverlay", {"overlay_id": "clip", "start": 1.5, "z": 2})
    assert _span(path) == (1.5, 7.5, 2)


def test_trim_changes_one_edge_or_both(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _send(path, "TrimOverlay", {"overlay_id": "clip", "start": 21.0})
    assert _span(path) == (21.0, 26.0, 0)
    _send(path, "TrimOverlay", {"overlay_id": "card", "start": 48.0, "end": 60.0})
    assert _span(path, "card") == (48.0, 60.0, 0)


def test_update_changes_everything_it_names_in_one_step(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    before = _state(path)

    reply = _send(
        path,
        "UpdateOverlay",
        {
            "overlay_id": "clip",
            "ref": "wide",
            "media_path": "raw/wide.mp4",
            "framing": BOX,
            "start": 48.0,
            "end": 60.0,
            "z": 1,
        },
    )

    assert reply["source_id"] == "wide"
    assert _span(path) == (48.0, 60.0, 1)
    assert _overlays(path)["clip"].ref == "wide"
    _undo(path)
    assert _state(path) == before


def test_update_replaces_and_clears_framing_and_keeps_the_rest(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _send(path, "UpdateOverlay", {"overlay_id": "clip", "framing": BOX})
    framing = _overlays(path)["clip"].framing
    assert framing is not None and framing["16:9"].cx == 0.4
    _send(path, "MoveOverlay", {"overlay_id": "clip", "start": 30.0})
    assert _overlays(path)["clip"].framing == framing
    _send(path, "UpdateOverlay", {"overlay_id": "clip", "framing": {}})
    assert _overlays(path)["clip"].framing is None
    assert _span(path) == (30.0, 36.0, 0)


def test_update_names_another_speaker(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    name = {"kind": "lower_third", "ref": "track-0", "start": 1.0, "end": 5.0}
    overlay_id = _send(path, "AddOverlay", name)["overlay_id"]
    _send(path, "UpdateOverlay", {"overlay_id": overlay_id, "ref": "track-1"})
    assert _overlays(path)[overlay_id].ref == "track-1"


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("MoveOverlay", {"overlay_id": "clip", "start": 20.0}),
        ("TrimOverlay", {"overlay_id": "clip", "end": 26.0}),
        ("UpdateOverlay", {"overlay_id": "clip", "ref": "desk", "z": 0, "framing": {}}),
    ],
)
def test_an_edit_that_changes_nothing_records_no_step(
    tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    path = _episode(tmp_path)
    _send(path, "RemoveOverlay", {"overlay_id": "card"})
    entries = len(load_project(path).history.entries)
    assert _send(path, command, payload)["changed"] is False
    assert len(load_project(path).history.entries) == entries


def _add(**changes: Any) -> dict[str, Any]:
    return {"kind": "broll", "ref": "desk", "start": 1.0, "end": 3.0, **changes}


@pytest.mark.parametrize(
    ("command", "payload", "code"),
    [
        ("MoveOverlay", {"overlay_id": "nope", "start": 1.0}, "overlay_not_found"),
        ("TrimOverlay", {"overlay_id": "nope", "end": 1.0}, "overlay_not_found"),
        ("UpdateOverlay", {"overlay_id": "nope", "z": 1}, "overlay_not_found"),
        ("RemoveOverlay", {"overlay_id": "nope"}, "overlay_not_found"),
        ("AddOverlay", _add(ref="unknown"), "missing_media"),
        ("AddOverlay", _add(ref="gone"), "missing_media"),
        ("AddOverlay", _add(ref="new", media_path="raw/absent.mp4"), "missing_media"),
        ("UpdateOverlay", {"overlay_id": "clip", "ref": "unknown"}, "missing_media"),
        ("AddOverlay", _add(ref="new", media_path="../outside.mp4"), "invalid_path"),
        ("AddOverlay", _add(media_path="raw/wide.mp4"), "invalid_arguments"),
        (
            "AddOverlay",
            _add(kind="lower_third", ref="track-0", media_path="raw/card.png"),
            "invalid_arguments",
        ),
        ("AddOverlay", _add(ref="bad\nref"), "invalid_arguments"),
        ("AddOverlay", _add(start=25.0, end=27.0), "invalid_arguments"),
        ("MoveOverlay", {"overlay_id": "clip", "start": 47.0}, "invalid_arguments"),
        ("TrimOverlay", {"overlay_id": "clip", "end": 51.0}, "invalid_arguments"),
        ("TrimOverlay", {"overlay_id": "clip", "end": 20.01}, "invalid_arguments"),
        ("TrimOverlay", {"overlay_id": "clip", "end": 10.0}, "invalid_arguments"),
        ("TrimOverlay", {"overlay_id": "clip", "start": 18.0}, "invalid_arguments"),
        ("AddOverlay", _add(end=1.0), "invalid_payload"),
        ("AddOverlay", _add(start=-1.0), "invalid_payload"),
        ("AddOverlay", _add(z=-1), "invalid_payload"),
        ("AddOverlay", _add(kind="sticker"), "invalid_payload"),
        ("AddOverlay", _add(overlay_id="mine"), "invalid_payload"),
        ("AddOverlay", _add(framing={"9:16": {"aspect": "16:9"}}), "invalid_payload"),
        ("AddOverlay", _add(framing={"16:9": {"aspect": "16:9", "x": 1}}), "invalid_payload"),
        ("TrimOverlay", {"overlay_id": "clip"}, "invalid_payload"),
        ("TrimOverlay", {"overlay_id": "clip", "start": 5.0, "end": 4.0}, "invalid_payload"),
        ("UpdateOverlay", {"overlay_id": "clip"}, "invalid_payload"),
        ("RemoveOverlay", {"overlay_id": ""}, "invalid_payload"),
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


@pytest.mark.parametrize(("command", "payload"), EDITS)
def test_an_audio_only_project_is_refused(
    tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    path = _saved(tmp_path, strip_video(talk_project()))
    before = path.read_bytes()
    with pytest.raises(CodedError) as refused:
        _send(path, command, payload)
    assert refused.value.code == "project_has_no_video"
    assert path.read_bytes() == before


@pytest.mark.parametrize(("command", "payload"), EDITS)
def test_an_agent_edit_waits_until_the_host_approves_it(
    tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    path = _episode(tmp_path)
    before = _state(path)

    _submit(path, command, payload, "agent", HOST_AGENT)

    assert _state(path) == before
    (held,) = [e for e in load_project(path).edit_decisions if e.command_proposal is not None]
    _submit(path, "ApproveEdits", {"ids": [held.id]}, "host", HOST_PERSON)
    assert _state(path) != before


@pytest.mark.parametrize("command", ["AddOverlay", "UpdateOverlay"])
def test_an_approved_agent_edit_does_not_keep_where_the_media_lies_on_the_host(
    tmp_path: Path, command: str
) -> None:
    path = _episode(tmp_path)
    media = {"ref": "wide", "media_path": str(tmp_path / "raw/wide.mp4")}
    target = _add() if command == "AddOverlay" else {"overlay_id": "clip"}
    _submit(path, command, {**target, **media}, "agent", HOST_AGENT)
    (held,) = [e for e in load_project(path).edit_decisions if e.command_proposal is not None]
    _submit(path, "ApproveEdits", {"ids": [held.id]}, "host", HOST_PERSON)

    log = load_project(path).editorial.edit_log
    assert "media_path wide.mp4" in log[-1].reason
    # Guests read these reasons.
    assert not [row.reason for row in log if str(tmp_path) in row.reason]


@pytest.mark.parametrize(("command", "payload"), EDITS)
@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_a_share_role_cannot_edit_overlays(
    tmp_path: Path, role: str, command: str, payload: dict[str, Any]
) -> None:
    path = _episode(tmp_path)
    with pytest.raises(PermissionError) as refused:
        _submit(path, command, payload, "guest", guest_actor(capabilities_for_role(role)))
    assert getattr(refused.value, "code", None) == "share_capability_required"


def test_overlays_move_with_a_cut_and_an_insert_and_undo_puts_them_back(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    added = {"kind": "lower_third", "ref": "track-0", "start": 30.0, "end": 34.0}
    overlay_id = _send(path, "AddOverlay", added)["overlay_id"]
    _send(
        path,
        "StampReviewGate",
        {
            "gate": "refine",
            "status": "done",
            "text": "checked",
            "expected_fingerprint": REFINE_GATE.fingerprint(load_project(path)),
        },
    )
    placed = _state(path)
    cut = {"mode": "ripple", "use_inaudible_opt": False, "override_audio_checks": True}

    _send(path, "CutRange", {"start": 5.0, "end": 8.0, **cut})
    assert _span(path, overlay_id) == pytest.approx((27.0, 31.0, 0))
    _send(path, "InsertGap", {"at_time": 5.0, "duration_sec": 2.0})
    assert _span(path, overlay_id) == pytest.approx((29.0, 33.0, 0))
    _undo(path)
    _undo(path)
    assert _state(path) == placed

    _send(path, "CutRange", {"start": 29.0, "end": 35.0, **cut})
    assert overlay_id not in _overlays(path)
    _undo(path)
    assert _state(path) == placed


def _tool(path: Path, action: Any, **given: Any) -> dict[str, Any]:
    return json.loads(video_overlay_tool(str(path), action, **given))


def test_the_mcp_tool_lists_and_edits(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    entries = len(load_project(path).history.entries)
    listed = _tool(path, "list")
    assert [o["id"] for o in listed["overlays"]] == ["clip", "card"]
    assert listed["overlays"][0]["media_path"] == "raw/desk.mp4"
    assert len(load_project(path).history.entries) == entries

    added = _tool(
        path, "add", kind="still", ref="new", media_path="raw/card.png", start=1.0, end=2.0, z=1
    )
    assert added["source_id"] == "new"
    _tool(path, "move", overlay_id="clip", start=30.0)
    _tool(path, "trim", overlay_id="clip", end=33.0)
    _tool(path, "update", overlay_id="clip", look={"framing": BOX}, z=1)
    assert _span(path) == (30.0, 33.0, 1)
    _tool(path, "remove", overlay_id="card")
    assert list(_overlays(path)) == [added["overlay_id"], "clip"]


def test_agent_tools_and_the_command_line_set_the_text(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    span = {"start": 40.0, "end": 44.0}
    look = {"name": "Alice", "align": "center"}
    added = _tool(path, "add", kind="lower_third", ref="track-0", look=look, **span)
    title = added["overlay_id"]
    assert (_overlays(path)[title].name, _overlays(path)[title].align) == ("Alice", "center")
    _cli(path, "text", title, "--name", "", "--subtitle", "Host")
    listed = {item["id"]: item for item in _tool(path, "list")["overlays"]}[title]
    assert (listed["name"], listed["subtitle"], listed["align"]) == (None, "Host", "center")


def test_the_mcp_tool_refuses_a_field_the_action_does_not_take(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    with pytest.raises(CodedValueError) as extra:
        _tool(path, "move", overlay_id="clip", start=1.0, end=2.0)
    assert extra.value.code == "invalid_payload"
    with pytest.raises(CodedValueError, match="look takes only align, framing, name"):
        _tool(path, "update", overlay_id="clip", look={"ref": "wide"})
    with pytest.raises(CodedValueError) as unknown:
        _tool(path, "ripple")
    assert unknown.value.code == "invalid_arguments"


def _cli(path: Path, *args: str) -> str:
    result = CliRunner().invoke(app, ["video", "overlay", *args, "--project", str(path)])
    assert result.exit_code == 0, result.output
    return result.stdout


def test_the_cli_lists_and_edits(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    assert "clip · broll desk · 20s to 26s · row 0" in _cli(path, "list")
    span = ("--start", "1", "--end", "2")
    media = ("--media", "raw/card.png", "--framing", json.dumps(BOX))
    added = json.loads(_cli(path, "add", "still", "new", *span, "--row", "1", *media, "--json"))
    assert added["overlay_id"] == "still-new-1000"
    assert _cli(path, "move", "clip", "--start", "30") == "moved clip\n"
    assert _cli(path, "trim", "clip", "--end", "33") == "trimmed clip\n"
    assert _cli(path, "update", "clip", "--ref", "desk", "--row", "1") == "changed clip\n"
    assert _cli(path, "update", "clip", "--row", "1") == "unchanged clip\n"
    assert _span(path) == (30.0, 33.0, 1)
    assert _cli(path, "update", "still-new-1000", "--framing", "{}") == "changed still-new-1000\n"
    assert _overlays(path)["still-new-1000"].framing is None
    for overlay_id in list(_overlays(path)):
        _cli(path, "remove", overlay_id)
    assert _cli(path, "list") == "no overlays\n"
    assert json.loads(_cli(path, "list", "--json"))["total_count"] == 0


def test_the_tool_and_the_command_line_show_all_of_it(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    _tool(path, "update", overlay_id="clip", look={"whole": True})
    listed = {item["id"]: item for item in _tool(path, "list")["overlays"]}
    assert [box["whole"] for box in listed["clip"]["framing"].values()] == [True] * 3
    assert _cli(path, "fit", "clip", "--fill") == "changed clip\n"
    assert _overlays(path)["clip"].framing is None
    assert _cli(path, "fit", "clip", "--whole") == "changed clip\n"
    assert _cli(path, "fit", "clip", "--whole") == "unchanged clip\n"
    assert _whole_in(_overlays(path)["clip"]) == list(_SHAPES)
    _cli(path, "add", "still", "card", "--start", "1", "--end", "2")
    assert _whole_in(_overlays(path)["still-card-1000"]) == list(_SHAPES)


def test_the_cli_says_when_framing_is_not_json(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    args = ["video", "overlay", "update", "clip", "--framing", "{", "--project", str(path)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2
    assert "not JSON" in result.output


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("MoveOverlay", {"overlay_id": "clip", "start": 9000.0}),
        ("AddOverlay", {"kind": "lower_third", "ref": "track-0", "start": 5000.0, "end": 5004.0}),
        ("UpdateOverlay", {"overlay_id": "clip", "start": 5000.0, "end": 5004.0}),
    ],
)
@pytest.mark.parametrize("asking", [HOST_PERSON, HOST_AGENT])
def test_a_start_after_the_show_is_refused(
    tmp_path: Path, command: str, payload: dict[str, Any], asking: Actor
) -> None:
    path = _episode(tmp_path)
    before = path.read_bytes()
    with acting_as(asking), pytest.raises(CodedError, match="not in the show") as refused:
        _send(path, command, payload)
    assert refused.value.code == "out_of_range"
    assert path.read_bytes() == before


def test_an_overlay_already_after_the_show_can_still_change(tmp_path: Path) -> None:
    path = _episode(tmp_path)
    project = load_project(path)
    project.timeline.program.overlays[0].start = 9000.0
    project.timeline.program.overlays[0].end = 9006.0
    save_project(project)
    with acting_as(HOST_PERSON):
        _send(path, "UpdateOverlay", {"overlay_id": "clip", "framing": BOX})
        _send(path, "MoveOverlay", {"overlay_id": "clip", "start": 30.0})
    assert load_project(path).timeline.program.overlays[0].start == 30.0

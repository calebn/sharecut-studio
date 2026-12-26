import ast
import dataclasses
import typing
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

from pydantic import TypeAdapter

from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import landing_tracks, track_match
from podcast_mcp.services.record import track_match_results as results
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_math import session_take_offsets_s
from podcast_mcp.services.record.service import (
    RecordSessionService,
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.state import EndTarget, ParticipantState, TakeState
from podcast_mcp.services.record.track_choice import RecordTrackService
from podcast_mcp.services.record.track_match import TrackMatch
from podcast_mcp.services.record.track_match_results import (
    MatchStatus,
    TrackCandidateWire,
    TrackMatchWire,
)

MATCH = TrackMatch(
    "p_a",
    "Display Ana",
    "guest",
    "ambiguous",
    "t_chosen",
    "Label Ana",
    "name",
    "Pick a track.",
    (("t1", "First"), ("t2", "Second")),
)
ROW = {"participant_id": "p_a"}


def test_module_has_no_future_import():
    tree = ast.parse(Path(results.__file__).read_text(encoding="utf-8"))
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert "__future__" not in {n.module for n in imports}


def test_typed_dicts_come_from_typing_extensions():
    source = Path(results.__file__).read_text(encoding="utf-8")
    assert "from typing_extensions import TypedDict" in source


def test_module_defines_only_the_closed_types():
    defined = {
        name
        for name, value in vars(results).items()
        if isinstance(value, type) and value.__module__ == results.__name__
    }
    assert defined == {"TrackCandidateWire", "TrackMatchWire"}


def test_match_status_has_one_home():
    assert track_match.MatchStatus is MatchStatus
    assert get_args(MatchStatus) == ("matched", "new", "ambiguous")
    assert typing.get_type_hints(TrackMatch)["status"] == MatchStatus


def test_wire_is_closed_in_dataclass_order():
    assert list(TrackMatchWire.__annotations__) == [f.name for f in dataclasses.fields(TrackMatch)]
    assert TrackMatchWire.__optional_keys__ == frozenset()
    assert list(TrackCandidateWire.__annotations__) == ["track_id", "label"]
    assert TrackCandidateWire.__optional_keys__ == frozenset()


def test_wire_hints_are_pinned():
    assert typing.get_type_hints(TrackMatchWire) == {
        "participant_id": str,
        "display_name": str,
        "role": str,
        "status": MatchStatus,
        "track_id": str,
        "track_label": str,
        "reason": str,
        "message": str,
        "candidates": list[TrackCandidateWire],
    }
    assert typing.get_type_hints(TrackCandidateWire) == {"track_id": str, "label": str}


def test_return_hints():
    assert typing.get_type_hints(TrackMatch.as_dict)["return"] is TrackMatchWire
    for fn in (track_match.held_tracks, track_match._other_staged_tracks, track_match.known_tracks):
        assert typing.get_type_hints(fn)["return"] == Mapping[str, str]
    hints = typing.get_type_hints(track_match.resolve_session_tracks)
    assert hints["return"] == Mapping[str, TrackMatch]


def test_as_dict_runtime_matches_the_closed_type():
    row = MATCH.as_dict()
    assert type(row) is dict
    assert list(row) == list(TrackMatchWire.__annotations__)
    assert type(row["candidates"]) is list
    assert [list(c) for c in row["candidates"]] == [["track_id", "label"], ["track_id", "label"]]
    assert row == {
        "participant_id": "p_a",
        "display_name": "Display Ana",
        "role": "guest",
        "status": "ambiguous",
        "track_id": "t_chosen",
        "track_label": "Label Ana",
        "reason": "name",
        "message": "Pick a track.",
        "candidates": [
            {"track_id": "t1", "label": "First"},
            {"track_id": "t2", "label": "Second"},
        ],
    }
    assert TypeAdapter(TrackMatchWire).validate_python(row, strict=True) == row


def test_room_track_rows_match_the_closed_type(minimal_project, sample_wav):
    reset_record_runtime_for_tests()
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    room = ShareService(ws).create_record_room()
    RecordSessionService(ws.project, session_id=room["session_id"]).submit(
        RecordCommand.parse(
            command_type="Join",
            payload={"display_name": "Host"},
            client_id="c-p_host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
    )
    rows = RecordControlService(ws).tracks()["participants"]
    assert rows
    for row in rows:
        assert type(row) is dict
        assert list(row) == list(TrackMatchWire.__annotations__)
        assert TypeAdapter(TrackMatchWire).validate_python(row, strict=True) == row


def test_matches_copies_each_row():
    fake = SimpleNamespace(
        workspace=SimpleNamespace(reload=lambda: None, project=object()),
        _matches=lambda _p: {"p_a": SimpleNamespace(as_dict=lambda: ROW)},
    )
    out = RecordTrackService.matches(fake)
    assert out == [ROW]
    assert type(out[0]) is dict
    assert out[0] is not ROW


def test_landing_track_matches_copies(monkeypatch):
    sent = {"p_a": MATCH}
    monkeypatch.setattr(landing_tracks, "resolve_session_tracks", lambda *_a: sent)
    fake = SimpleNamespace(session_id="s", _room=SimpleNamespace(track_choices=dict))
    out = RecordLandingService._track_matches(fake, object(), SimpleNamespace(participants=[]))
    assert type(out) is dict
    assert out == sent
    assert out is not sent


def _project(tmp_path):
    project = EpisodeProject.create("ep", str(tmp_path))
    project.tracks.append(Track(id="t1", label="Ana Track", role=TrackRole.DIALOGUE))
    project.clips.append(
        Clip(
            id="c1",
            track_id="t1",
            source_id="rec-s-1-p_a-0",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    )
    return project


def _person(pid, name):
    return ParticipantState(participant_id=pid, role="guest", display_name=name, joined_wall_ms=0)


def test_match_status_is_not_redefined_in_track_match():
    tree = ast.parse(Path(track_match.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        elif type(node).__name__ == "TypeAlias":
            names = [node.name.id]
        else:
            continue
        assert "MatchStatus" not in names


def test_id_maps_stay_plain_dicts(tmp_path):
    project = _project(tmp_path)
    held = track_match.held_tracks(project, "s")
    known = track_match.known_tracks(project, "s", [])
    staged = track_match._other_staged_tracks(project, "s")
    assert type(held) is dict
    assert held == {"p_a": "t1"}
    assert type(known) is dict
    assert known == {"t1": "Ana Track"}
    assert type(staged) is dict
    assert staged == {}
    out = track_match.resolve_session_tracks(project, "s", [_person("p_a", "Ana")], {})
    assert type(out) is dict
    assert list(out) == ["p_a"]


def test_session_take_offsets_stay_plain_dicts():
    take = TakeState(
        take_index=1,
        session_start_wall_ms=0,
        session_start_iso="x",
        stopped_wall_ms=1000,
        consented_participant_ids=[],
    )
    assert type(session_take_offsets_s([], [], "s", EndTarget())) is dict
    out = session_take_offsets_s([take], [], "s", EndTarget())
    assert type(out) is dict
    assert list(out) == [1]


def test_track_label_comes_from_the_project_track(tmp_path):
    project = _project(tmp_path)
    out = track_match.resolve_session_tracks(project, "s2", [_person("p_b", "ana  TRACK")], {})
    row = out["p_b"]
    assert row.status == "matched"
    assert row.track_id == "t1"
    assert row.track_label == "Ana Track"
    assert row.display_name == "ana  TRACK"
    other = track_match.resolve_session_tracks(project, "s2", [_person("p_b", "Bea")], {})["p_b"]
    assert other.status == "new"
    assert other.track_label == "Bea"

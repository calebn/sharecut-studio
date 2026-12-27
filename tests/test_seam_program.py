"""Restoring a cut brings back the pinned shots, titles and b-roll that it took or shortened."""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from podcast_mcp.edits.track_removal import forget_track
from podcast_mcp.models import Overlay, Shot, SourceRecording, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.camera_remove import remove_camera
from test_times_read_at import _saved, _send, talk_project

TRACKS = ["track-0", "track-1"]
Rows = list[tuple[str, float, float]]


def _show(folder: Path, *overlays: Overlay) -> Path:
    """Shots of 10 seconds, camA and camB in turn, that no director changes."""
    path = _saved(folder, talk_project(enabled=False))
    project = load_project(path)
    end = max(clip.timeline_end for clip in project.clips)
    program = project.timeline.program
    program.shots = [
        Shot(id=f"s{n}", start=at, end=min(at + 10.0, end), cam="camB" if n % 2 else "camA")
        for n, at in enumerate(range(0, int(end), 10))
    ]
    program.overlays = list(overlays)
    save_project(project)
    return path


def _title(start: float, end: float, z: int = 0, name: str = "title") -> Overlay:
    return Overlay(id=name, kind="lower_third", ref="track-0", start=start, end=end, z=z)


def _cut(path: Path, start: float, end: float) -> str:
    _send(
        path,
        "CutRange",
        start=start,
        end=end,
        mode="ripple",
        track_ids=TRACKS,
        use_inaudible_opt=False,
        override_audio_checks=True,
    )
    return load_project(path).editorial.edit_log[-1].id


def _restore(path: Path, *ids: str) -> None:
    _send(path, "RestoreAppliedEdit", ids=list(ids))


def _program(path: Path) -> Any:
    return load_project(path).timeline.program.model_dump()


def _shots(path: Path) -> Rows:
    shots = load_project(path).timeline.program.shots
    return [(s.cam, round(s.start, 3), round(s.end, 3)) for s in shots if s.start < 60]


def _overlays(path: Path) -> Rows:
    overlays = load_project(path).timeline.program.overlays
    return [(o.id, round(o.start, 3), round(o.end, 3)) for o in overlays]


@pytest.mark.parametrize("cut", [(18, 26), (21, 26), (18, 22), (21, 22), (5, 45), (20, 24)])
def test_the_picture_comes_back_as_it_was(tmp_path: Path, cut) -> None:
    path = _show(tmp_path, _title(20, 24))
    _send(path, "PinShot", cam="camB", start=20.0, end=24.0)
    before = _program(path)
    cut_id = _cut(path, *cut)
    assert _program(path) != before
    _restore(path, cut_id)
    assert _program(path) == before


def test_it_comes_back_where_its_audio_is_now(tmp_path: Path) -> None:
    path = _show(tmp_path, _title(33, 36))
    cut = _cut(path, 32, 38)
    _cut(path, 2, 7)
    _restore(path, cut)
    assert _overlays(path) == [("title", 28, 31)]
    assert _shots(path)[:5] == [
        ("camA", 0, 5),
        ("camB", 5, 15),
        ("camA", 15, 25),
        ("camB", 25, 35),
        ("camA", 35, 45),
    ]


@pytest.mark.parametrize("first", [0, 1], ids=["older-first", "newer-first"])
def test_two_cuts_into_one_shot_can_be_restored_in_either_order(tmp_path: Path, first) -> None:
    path = _show(tmp_path, _title(21, 29))
    before = _program(path)
    cuts = [_cut(path, 26, 32), _cut(path, 18, 23)]
    _restore(path, cuts[first])
    _restore(path, cuts[1 - first])
    assert _program(path) == before


def test_what_was_changed_since_keeps_the_change(tmp_path: Path) -> None:
    path = _show(tmp_path, _title(21, 29))
    cut = _cut(path, 24, 26)
    _send(path, "SetShotAngle", shot_id="s2", cam="camB")
    _send(path, "TrimOverlay", overlay_id="title", start=22.0, end=25.0)
    _restore(path, cut)
    assert _shots(path)[2] == ("camB", 20, 30)
    assert _overlays(path) == [("title", 22, 27)]


def test_a_shot_that_is_gone_since_does_not_come_back(tmp_path: Path) -> None:
    path = _show(tmp_path)
    cut = _cut(path, 24, 26)
    _send(path, "PinShot", cam="camB", start=20.0, end=28.0)
    _restore(path, cut)
    assert _shots(path)[1:4] == [("camB", 10, 20), ("camB", 20, 30), ("camB", 30, 40)]


def test_a_title_added_across_the_cut_since_stays_beside_the_one_that_comes_back(
    tmp_path: Path,
) -> None:
    path = _show(tmp_path, _title(21, 24))
    cut = _cut(path, 20, 25)
    _send(path, "AddOverlay", kind="lower_third", ref="track-1", start=18.0, end=22.0, z=0)
    _restore(path, cut)
    (new, _), (title, _) = [(o, o.id) for o in load_project(path).timeline.program.overlays]
    assert (new.start, new.end, new.z) == (18, 27, 0)
    assert (title.id, title.start, title.end, title.z) == ("title", 21, 24, 1)


def test_a_file_that_left_the_project_since_does_not_come_back(tmp_path: Path) -> None:
    still = Overlay(id="pic", kind="still", ref="pic-src", start=21, end=24)
    path = _show(tmp_path, still)
    project = load_project(path)
    project.sources.append(SourceRecording(id="pic-src", path="raw/pic.png"))
    save_project(project)
    cut = _cut(path, 20, 25)
    project = load_project(path)
    project.sources = [s for s in project.sources if s.id != "pic-src"]
    save_project(project)
    _restore(path, cut)
    assert _overlays(path) == []


def test_a_pin_comes_back_among_the_director_s_shots(tmp_path: Path) -> None:
    path = _show(tmp_path)
    _send(path, "SetProgramMode", mode="auto")
    _send(path, "PinShot", cam="camB", start=20.0, end=24.0)
    cut = _cut(path, 18, 26)
    assert not [s for s in load_project(path).timeline.program.shots if s.source == "pinned"]
    _restore(path, cut)
    shots = load_project(path).timeline.program.shots
    assert [(s.cam, s.start, s.end) for s in shots if s.source == "pinned"] == [("camB", 20, 24)]
    assert all(a.end == pytest.approx(b.start) for a, b in pairwise(shots))


@pytest.mark.parametrize(("start", "end"), [(15, 24), (15, 20)], ids=["into the cut", "up to it"])
def test_a_pin_beside_the_cut_gets_no_longer(tmp_path: Path, start, end) -> None:
    path = _show(tmp_path)
    _send(path, "SetProgramMode", mode="auto")
    _send(path, "PinShot", cam="camB", start=float(start), end=float(end))
    _restore(path, _cut(path, 20, 30))
    shots = load_project(path).timeline.program.shots
    pins = [(s.cam, s.start, s.end) for s in shots if s.source == "pinned"]
    assert pins == [("camB", start, end)]
    assert all(a.end == pytest.approx(b.start) for a, b in pairwise(shots))


@pytest.mark.parametrize(
    ("cut", "pin", "end"), [((24, 26), (22, 26), 28), ((18, 32), (15, 22), 36)], ids=["one", "many"]
)
def test_a_pin_put_across_the_cut_since_stays_whole(tmp_path: Path, cut, pin, end) -> None:
    path = _show(tmp_path)
    taken = _cut(path, *cut)
    _send(path, "PinShot", cam="camB", start=float(pin[0]), end=float(pin[1]))
    _restore(path, taken)
    shots = load_project(path).timeline.program.shots
    pins = [(s.cam, s.start, s.end) for s in shots if s.source == "pinned"]
    assert pins == [("camB", pin[0], end)]


def test_a_title_comes_back_beside_the_same_one_added_since(tmp_path: Path) -> None:
    title = {"kind": "lower_third", "ref": "track-0", "start": 21.0, "end": 24.0}
    path = _show(tmp_path)
    _send(path, "AddOverlay", **title)
    cut = _cut(path, 20, 25)
    _send(path, "AddOverlay", **title)
    _restore(path, cut)
    first, second = sorted(_overlays(path), key=lambda row: row[1])
    assert (first[1:], second[1:]) == ((21, 24), (26, 29))
    assert first[0] != second[0]


def test_a_shot_comes_back_without_the_camera_that_left_since(tmp_path: Path) -> None:
    path = _show(tmp_path)
    _send(path, "PinShot", cam="camB", also=["camA"], start=20.0, end=24.0)
    cut = _cut(path, 18, 26)
    remove_camera(ProjectWorkspace.open(path), camera_id="camB")
    _restore(path, cut)
    shots = load_project(path).timeline.program.shots
    assert {s.cam for s in shots} == {"camA"}
    assert [(s.start, s.end) for s in shots if s.start == 20] == [(20, 24)]


def test_a_title_that_was_cut_away_still_says_who_a_removed_track_was(tmp_path: Path) -> None:
    path = _show(tmp_path, _title(21, 24))
    project = load_project(path)
    project.tracks[0].label = "Maria"
    save_project(project)
    cut = _cut(path, 20, 25)
    project = load_project(path)
    forget_track(project, "track-0")
    save_project(project)
    _restore(path, cut)
    (title,) = load_project(path).timeline.program.overlays
    assert title.name == "Maria"


def test_a_project_with_a_cut_s_picture_fits_the_published_schema(tmp_path: Path) -> None:
    path = _show(tmp_path, _title(21, 24))
    _cut(path, 18, 32)
    data = json.loads(path.read_text())
    kinds = {a["kind"] for r in data["editorial"]["edit_log"] for a in r["inverse"]["anchors"]}
    assert kinds == {"overlay", "shot"}
    schema = Path(__file__).parents[1] / "schemas" / "episode.project.schema.json"
    Draft202012Validator(json.loads(schema.read_text())).validate(data)


def test_a_pin_up_to_the_cut_leaves_the_rest_of_the_shot_it_was_put_on(tmp_path: Path) -> None:
    path = _show(tmp_path)
    _send(path, "PinShot", cam="camA", start=10.0, end=25.0)
    cut = _cut(path, 20, 30)
    _send(path, "PinShot", cam="camB", start=17.0, end=20.0)
    _restore(path, cut)
    assert _shots(path)[1:5] == [
        ("camA", 10, 17),
        ("camB", 17, 20),
        ("camA", 20, 25),
        ("camA", 25, 30),
    ]

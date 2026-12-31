"""Times that were read before someone edited the show land where the edits put what was there."""

from __future__ import annotations

import json
import random
import wave
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from tests.ripple_helpers import ripple_cut
from tests.video_fixtures import TALK_SEC, talk_project

from actors import HOST_AGENT
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.program_remap import moved_program
from podcast_mcp.edits.timeline_moves import (
    CutOut,
    keep_for_history,
    take_moves,
    watching_moves,
)
from podcast_mcp.models import (
    EditMode,
    EpisodeProject,
    Overlay,
    Program,
    load_project,
    save_project,
)
from podcast_mcp.models.history import KEPT_PARAMS, MOVES_PARAM, UNDONE_PARAM
from podcast_mcp.pipeline import runner
from podcast_mcp.project.history.moves import moves_between
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import MERGED_HISTORY_LABEL, ProjectWorkspace
from podcast_mcp.services.document.boundary import TrimBoundaryTarget, boundary_context
from podcast_mcp.services.document.history import HistoryService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.host_submit import (
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.coded_error import CodedError

pytestmark = pytest.mark.agent_review_required

Span = tuple[float, float]
Edit = Callable[[Path], Any]
BOTH = ["track-0", "track-1"]
SPANS: tuple[Span, ...] = (
    (0.0, 2.0),
    (12.0, 16.0),
    (19.0, 21.0),
    (28.0, 32.0),
    (31.0, 33.0),
    (34.0, 41.0),
    (50.0, 54.0),
    (100.0, 105.0),
)


@pytest.fixture(autouse=True)
def _no_transcript_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("podcast_mcp.services.document.edit.EditService._require_refine_clear", _ok)


def _ok(_service: object) -> None:
    return None


def _send(path: Path, command: Any, **payload: Any) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _head(path: Path) -> str:
    return load_project(path).history.head_id()


def _history_move(command: Any) -> Edit:
    return lambda path: submit_host_document_command(
        path, command, {"expected_head_id": _head(path)}
    )


def cut(start: float, end: float, mode: str = "ripple") -> Edit:
    return lambda path: _send(
        path,
        "CutRange",
        start=start,
        end=end,
        mode=mode,
        track_ids=BOTH,
        override_audio_checks=True,
        **({"use_inaudible_opt": False} if mode == "ripple" else {}),
    )


def move_part(start: float, end: float, to: float) -> Edit:
    return lambda path: _send(path, "MoveSegment", source_start=start, source_end=end, insert_at=to)


def copy_part(start: float, end: float, to: float) -> Edit:
    return lambda path: _send(
        path, "DuplicateSegment", source_start=start, source_end=end, insert_at=to
    )


def gap(at: float, length: float) -> Edit:
    return lambda path: _send(path, "InsertGap", at_time=at, duration_sec=length)


def drag_last_clip(path: Path) -> None:
    _send(path, "SplitAtTime", at_time=40.0)
    clip = max(
        (c for c in load_project(path).clips if c.track_id == "track-0"),
        key=lambda c: c.timeline_start,
    )
    _send(
        path,
        "MoveClips",
        clips=[
            {
                "clip_id": clip.id,
                "timeline_start": clip.timeline_start + 3.0,
                "track_id": "track-0",
            }
        ],
    )


def delete_clips(mode: str) -> Edit:
    def edit(path: Path) -> None:
        for at in (30.0, 36.0):
            _send(path, "SplitAtTime", at_time=at)
        ids = [c.id for c in load_project(path).clips if abs(c.timeline_start - 30.0) < 0.01]
        _send(path, "DeleteClip", clip_ids=ids, mode=mode, override_audio_checks=True)

    return edit


def replace_recording(path: Path) -> None:
    raw = path.parent / "raw"
    raw.mkdir(exist_ok=True)
    with wave.open(str(raw / "again.wav"), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * int(8000 * TALK_SEC))
    _send(path, "SetTrackMedia", track_id="track-0", rel_path="raw/again.wav")


undo, redo = _history_move("UndoHistory"), _history_move("RedoHistory")

EDITS: dict[str, tuple[Edit, ...]] = {
    "a cut": (cut(30, 36),),
    "a cut that leaves silence": (cut(30, 36, "gap"),),
    "a clip deleted with silence": (delete_clips("gap"),),
    "a clip deleted": (delete_clips("ripple"),),
    "a part moved later": (move_part(30, 36, 80),),
    "a part moved earlier": (move_part(30, 36, 15),),
    "a part copied": (copy_part(30, 36, 15),),
    "a part copied later": (copy_part(30, 36, 80),),
    "time at the beginning": (gap(0, 5),),
    "time in the middle": (gap(30, 5),),
    "a clip dragged": (drag_last_clip,),
    "another recording": (replace_recording,),
    "an undo": (cut(30, 36), undo),
    "a redo": (cut(30, 36), undo, redo),
    "another edit after an undo": (cut(30, 36), undo, cut(13, 15)),
    "several": (
        cut(30, 36),
        gap(10, 5),
        move_part(20, 26, 60),
        cut(5, 9),
        undo,
        copy_part(3, 8, 40),
    ),
}


def _saved(folder: Path, project: EpisodeProject) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    project.meta.workspace_dir = str(folder.resolve())
    path = save_project(project)
    _send(path, "SetProgramMode", mode="auto")
    _send(path, "SetProgramMode", mode="manual")
    return path


def _show(folder: Path, spans: Sequence[Span] = ()) -> Path:
    project = talk_project(enabled=False)
    project.timeline.program.overlays = [
        Overlay(id=f"there-{i}", kind="lower_third", ref="track-0", start=a, end=b, z=i)
        for i, (a, b) in enumerate(spans)
    ]
    return _saved(folder, project)


def _refusal(run: Callable[[], object]) -> str | None:
    try:
        run()
    except CodedError as exc:
        return exc.code
    return None


def _placed_like_what_was_there(path: Path, head: str, spans: Sequence[Span]) -> None:
    for index, (start, end) in enumerate(spans):
        there = {o.id: o for o in load_project(path).timeline.program.overlays}
        same = there.get(f"there-{index}")
        code = _refusal(
            lambda start=start, end=end, index=index: _send(
                path,
                "AddOverlay",
                kind="lower_third",
                ref="track-0",
                start=start,
                end=end,
                z=100 + index,
                times_head_id=head,
            )
        )
        if same is None or same.end - same.start < 0.05:
            assert code == "times_cut", (start, end)
            continue
        assert code is None, (start, end)
        (added,) = (o for o in load_project(path).timeline.program.overlays if o.z == 100 + index)
        assert (added.start, added.end) == pytest.approx((same.start, same.end), abs=1e-6)


@pytest.mark.parametrize("edits", EDITS.values(), ids=EDITS)
def test_an_overlay_lands_where_one_that_was_there_is(
    tmp_path: Path, edits: tuple[Edit, ...]
) -> None:
    path = _show(tmp_path, SPANS)
    head = _head(path)
    for edit in edits:
        edit(path)
    _placed_like_what_was_there(path, head, SPANS)


def _pinned(path: Path) -> list[Span]:
    """The pins, and between two of them what is too short for a shot of the director's."""
    director = load_project(path).timeline.program.director
    between = director.min_shot_sec if director.enabled else 1e-5
    out: list[Span] = []
    for shot in sorted(load_project(path).timeline.program.shots, key=lambda s: s.start):
        if shot.source != "pinned":
            continue
        if out and shot.start - out[-1][1] < between:
            out[-1] = (out[-1][0], shot.end)
        else:
            out.append((shot.start, shot.end))
    return out


def _shows_nothing_after_60(path: Path, camera_id: str = "camB") -> Path:
    """The show with the file of a camera that ends at 60."""
    project = load_project(path)
    (camera,) = (c for c in project.timeline.cameras if c.id == camera_id)
    for media in camera.media:
        source = project.source_by_id(media.source_id)
        assert source is not None and source.video is not None
        source.video = source.video.model_copy(
            update={"duration_sec": 60.0, "frame_count": int(60 * 30000 / 1001)}
        )
    save_project(project)
    return path


def _propose(path: Path, command: Any, **payload: Any) -> list[str]:
    """Has an assistant propose it; the ids to approve."""
    DocumentSyncService.open(path).submit(
        DocumentCommand(
            type=command, payload=payload, client_id="agent", client_seq=None, role="agent"
        ),
        actor=HOST_AGENT,
    )
    return [e.id for e in load_project(path).edit_decisions if e.command_proposal]


def rename(path: Path) -> None:
    _send(path, "RenameProject", name="Other name")


NO_PICTURE = {"cam": "camB", "start": 70.0, "end": 80.0}


@pytest.mark.parametrize("edit", [rename, cut(5, 6), cut(10, 20)], ids=["a name", "a cut", "long"])
def test_a_late_pin_is_refused_where_its_camera_has_no_picture(tmp_path: Path, edit: Edit) -> None:
    path = _shows_nothing_after_60(_show(tmp_path))
    head = _head(path)
    edit(path)
    code = _refusal(lambda: _send(path, "PinShot", **NO_PICTURE, times_head_id=head))
    assert code == "camera_has_no_media_here"
    assert _pinned(path) == []


def test_a_proposed_pin_is_refused_where_its_camera_has_no_picture(tmp_path: Path) -> None:
    path = _shows_nothing_after_60(_show(tmp_path))
    held = _propose(path, "PinShot", **NO_PICTURE)
    (refused,) = _send(path, "ApproveEdits", ids=held)["held"]
    assert refused["code"] == "camera_has_no_media_here"
    assert _pinned(path) == []


@pytest.mark.parametrize(
    ("start", "end", "pins"),
    [(50.5, 70.0, [(50.0, 70.0)]), (70.0, 80.0, [(50.0, 51.0), (70.0, 80.0)]), (61.0, 80.0, None)],
    ids=["ends without a picture", "a part without a picture", "no picture at all"],
)
def test_a_live_switch_is_saved_when_its_camera_had_a_picture_at_some_moment(
    tmp_path: Path, start: float, end: float, pins: list[Span] | None
) -> None:
    path = _shows_nothing_after_60(_show(tmp_path))
    head = _head(path)
    rename(path)
    before = {"start": 50.0, "end": min(start, 51.0), "times_head_id": head}
    if pins is None:
        before = {"start": 60.5, "end": 61.0, "times_head_id": head}
    pin = {"cam": "camB", "start": start, "end": end, "times_head_id": _head(path)}
    code = _refusal(lambda: _send(path, "PinShot", **pin, watched=[before]))
    assert code == (None if pins else "camera_has_no_media_here")
    assert _pinned(path) == (pins or [])


def test_a_late_pin_reaches_across_time_that_was_put_in_and_moved(tmp_path: Path) -> None:
    path = _shows_nothing_after_60(_show(tmp_path))
    head = _head(path)
    gap(30, 5)(path)
    cut(5, 6)(path)
    _send(path, "PinShot", cam="camB", start=28.0, end=32.0, times_head_id=head)
    assert _pinned(path) == [(27.0, 36.0)]


def _pin_like_one_that_was_there(
    tmp_path: Path, edits: Sequence[Edit], span: Span, *, mode: str = "manual"
) -> None:
    pin = {"cam": "camA", "also": ["camB"], "start": span[0], "end": span[1]}
    there, late = _show(tmp_path / "there"), _show(tmp_path / "late")
    for path in (there, late):
        _send(path, "SetProgramMode", mode=mode)
    head = _head(late)
    _send(there, "PinShot", **pin)
    for edit in edits:
        edit(there)
        edit(late)
    code = _refusal(lambda: _send(late, "PinShot", **pin, times_head_id=head))
    wanted = [s for s in _pinned(there) if s[1] - s[0] >= 0.05]
    assert code == (None if wanted else "times_cut")
    got = _pinned(late)
    assert len(got) == len(wanted)
    assert [t for s in got for t in s] == pytest.approx([t for s in wanted for t in s], abs=1e-5)


@pytest.mark.parametrize("span", [(31.0, 40.0), (28.0, 32.0), (31.0, 33.0), (40.0, 80.0)])
@pytest.mark.parametrize(
    "name", [n for n in EDITS if n not in ("another recording", "a clip dragged")]
)
def test_a_pin_lands_where_one_that_was_there_is(tmp_path: Path, name: str, span: Span) -> None:
    _pin_like_one_that_was_there(tmp_path, EDITS[name], span)


def _random_edit(rng: random.Random) -> Edit:
    a = rng.uniform(0.0, 90.0)
    b, to = a + rng.uniform(0.5, 9.0), rng.uniform(0.0, 80.0)
    return rng.choice(
        [
            cut(a, b),
            cut(a, b, "gap"),
            move_part(a, b, to),
            copy_part(a, b, to),
            gap(rng.choice([0.0, a]), b - a),
            undo,
            redo,
        ]
    )


@pytest.mark.parametrize("seed", range(12))
def test_random_edits_take_both_along_the_same_way(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    spans = [(a, a + rng.uniform(0.3, 12.0)) for a in (rng.uniform(0.0, 95.0) for _ in range(8))]
    path = _show(tmp_path / "overlays", spans)
    head = _head(path)
    first = load_project(path).history.cursor
    edits: list[Edit] = []
    for _ in range(rng.randint(3, 7)):
        edit = _random_edit(rng)
        if edit is undo and load_project(path).history.cursor <= first:
            continue
        if _refusal(lambda edit=edit: edit(path)) is None:
            edits.append(edit)
    _placed_like_what_was_there(path, head, spans)
    _pin_like_one_that_was_there(
        tmp_path / "pins", edits, spans[0], mode=rng.choice(["auto", "manual"])
    )


def _live(
    path: Path, end: float, *watched: tuple[float, float, str], start: float
) -> dict[str, Any]:
    return _send(
        path,
        "PinShot",
        cam="camA",
        also=["camB"],
        start=start,
        end=end,
        times_head_id=_head(path),
        watched=[{"start": a, "end": b, "times_head_id": head} for a, b, head in watched],
    )


@pytest.mark.parametrize(
    ("edit", "pins"),
    [
        pytest.param(cut(5, 6), [(30.0, 50.0)], id="a short cut earlier"),
        pytest.param(cut(5, 15), [(21.0, 30.0), (40.0, 50.0)], id="a long cut earlier"),
        pytest.param(cut(30, 36), [(30.0, 34.0), (40.0, 50.0)], id="its beginning cut"),
        pytest.param(cut(28, 45), [(40.0, 50.0)], id="all of it cut"),
        pytest.param(gap(5, 4), [(35.0, 50.0)], id="time earlier"),
        pytest.param(move_part(30, 36, 80), [(30.0, 34.0), (40.0, 50.0), (75.0, 80.0)], id="moved"),
        pytest.param(cut(31, 40, "gap"), [(31.0, 50.0)], id="silence in its place"),
    ],
)
def test_a_live_switch_keeps_what_was_watched_when_someone_edits(
    tmp_path: Path, edit: Edit, pins: list[Span]
) -> None:
    path = _show(tmp_path)
    before = _head(path)
    edit(path)
    first = load_project(path).history.cursor
    _live(path, 50.0, (31.0, 40.0, before), start=40.0)
    assert [t for s in _pinned(path) for t in s] == pytest.approx([t for s in pins for t in s])
    assert load_project(path).history.cursor == first + 1


@pytest.mark.parametrize("span", [(31.0, 40.0), (40.0, 80.0), (40.6, 42.9)])
def test_a_pin_says_when_a_clip_was_dragged_out_from_under_it(tmp_path: Path, span: Span) -> None:
    path = _show(tmp_path)
    head = _head(path)
    drag_last_clip(path)
    pin = {"cam": "camA", "start": span[0], "end": span[1], "times_head_id": head}
    code = _refusal(lambda: _send(path, "PinShot", **pin))
    assert code == (None if span[0] <= 40.0 else "camera_has_no_media_here")


@pytest.mark.parametrize("since", [5.0, 1.0, 0.0])
def test_a_live_switch_keeps_what_is_left_when_someone_cuts_the_end_of_the_show(
    tmp_path: Path, since: float
) -> None:
    path = _show(tmp_path)
    head = _head(path)
    end = max(c.timeline_end for c in load_project(path).clips)
    cut(end - 10, end)(path)
    at = end - 10 + since
    reply = _live(path, at + 0.1, (end - 20, at, head), start=at)
    assert _pinned(path) == [pytest.approx((end - 20, end - 10))]
    assert reply["shot_end_sec"] == pytest.approx(end - 10)


def test_the_reply_names_where_a_live_switch_ended(tmp_path: Path) -> None:
    path = _show(tmp_path)
    head = _head(path)
    move_part(30, 36, 80)(path)
    reply = _live(path, 50.0, (31.0, 40.0, head), start=40.0)
    assert (reply["shot_start_sec"], reply["shot_end_sec"]) == pytest.approx((40.0, 50.0))


def test_a_live_switch_goes_on_over_several_edits(tmp_path: Path) -> None:
    path = _show(tmp_path)
    one = _head(path)
    cut(5, 6)(path)
    two = _head(path)
    gap(50, 3)(path)
    _live(path, 60.0, (31.0, 40.0, one), (40.0, 55.0, two), start=55.0)
    assert _pinned(path) == [(30.0, 60.0)]


def _overlay(path: Path, overlay_id: str = "there-0") -> Span:
    row = next(o for o in load_project(path).timeline.program.overlays if o.id == overlay_id)
    return row.start, row.end


@pytest.mark.parametrize(
    ("command", "change", "span"),
    [
        ("MoveOverlay", {"start": 50.0}, (44.0, 48.0)),
        ("TrimOverlay", {"end": 50.0}, (36.0, 44.0)),
        ("TrimOverlay", {"start": 43.0}, (37.0, 40.0)),
        ("UpdateOverlay", {"start": 28.0, "end": 45.0, "subtitle": "Host"}, (28.0, 39.0)),
        ("UpdateOverlay", {"subtitle": "Host"}, (36.0, 40.0)),
    ],
)
def test_a_change_of_times_goes_with_the_cuts_made_since(
    tmp_path: Path, command: str, change: dict[str, Any], span: Span
) -> None:
    path = _show(tmp_path, [(42.0, 46.0)])
    head = _head(path)
    cut(30, 36)(path)
    _send(path, command, overlay_id="there-0", times_head_id=head, **change)
    assert _overlay(path) == pytest.approx(span)
    assert "times_head_id" not in (load_project(path).history.entries[-1].params or {})


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"start": 47.0}, r"end_sec \(46.0\) must be > start_sec \(47.0\)"),
        ({"end": 41.0}, r"end_sec \(41.0\) must be > start_sec \(42.0\)"),
        ({"end": 42.02}, "trimmed overlay duration"),
    ],
)
def test_a_trim_with_wrong_times_says_so_after_a_cut_elsewhere(
    tmp_path: Path, change: dict[str, float], says: str
) -> None:
    path = _show(tmp_path, [(42.0, 46.0)])
    head = _head(path)
    cut(5, 6)(path)
    with pytest.raises(CodedError, match=says) as refused:
        _send(path, "TrimOverlay", overlay_id="there-0", times_head_id=head, **change)
    assert refused.value.code == "invalid_arguments"


def test_a_trim_of_an_overlay_that_was_moved_elsewhere_speaks_of_its_times(tmp_path: Path) -> None:
    path = _show(tmp_path, [(42.0, 46.0)])
    head = _head(path)
    _send(path, "MoveOverlay", overlay_id="there-0", start=60.0)
    cut(5, 6)(path)
    code = _refusal(
        lambda: _send(path, "TrimOverlay", overlay_id="there-0", end=50.0, times_head_id=head)
    )
    assert code == "invalid_arguments"
    assert _overlay(path) == pytest.approx((59.0, 63.0))


def test_times_go_back_with_an_undo_of_the_step_that_they_were_read_at(tmp_path: Path) -> None:
    path = _show(tmp_path)
    cut(30, 36)(path)
    head = _head(path)
    undo(path)
    late = {"kind": "lower_third", "ref": "track-0", "times_head_id": head}
    _send(path, "AddOverlay", start=40.0, end=44.0, z=1, **late)
    cut(10, 12)(path)
    # The step with that head is no longer in History.
    _send(path, "AddOverlay", start=40.0, end=44.0, z=2, **late)
    undo(path)
    undo(path)
    gap(0, 5)(path)
    _send(path, "AddOverlay", start=40.0, end=44.0, z=3, **late)
    spans = {o.z: (o.start, o.end) for o in load_project(path).timeline.program.overlays}
    assert sorted(spans) == [1, 3]
    assert spans[1] == pytest.approx((51.0, 55.0))
    assert spans[3] == pytest.approx((51.0, 55.0))


def test_times_go_back_with_the_show_to_an_earlier_point(tmp_path: Path) -> None:
    path = _show(tmp_path)
    start = _head(path)
    _send(path, "SaveSnapshot", name="Long version")
    cut(30, 36)(path)
    head = _head(path)
    for target in ({"entry_id": start}, None):
        if target is None:
            cut(10, 12)(path)
            saved = load_project(path).history.snapshots[-1].id
            target = {"snapshot_id": saved}
        _send(path, "RestoreHistory", target=target, expected_head_id=_head(path))
        _send(
            path,
            "AddOverlay",
            kind="lower_third",
            ref="track-0",
            start=40.0,
            end=44.0,
            times_head_id=head,
        )
        (added,) = load_project(path).timeline.program.overlays
        assert (added.start, added.end) == pytest.approx((46.0, 50.0))


@pytest.mark.parametrize("command", ["AddOverlay", "PinShot"])
def test_times_from_a_step_nobody_knows_are_refused_in_words(tmp_path: Path, command: str) -> None:
    path = _show(tmp_path)
    what = {"kind": "lower_third", "ref": "track-0"} if command == "AddOverlay" else {"cam": "camA"}
    with pytest.raises(CodedError, match="Pick it again") as refused:
        _send(path, command, start=1.0, end=5.0, times_head_id="0123456789ab", **what)
    assert refused.value.code == "times_unknown"


def _as_an_older_version_left_it(path: Path) -> None:
    """Without what each step moved, which older versions of the app did not keep."""
    for file in (path, path.parent / "history" / "index.json"):
        data = json.loads(file.read_text())
        for entry in data.get("history", data)["entries"]:
            entry["params"] = {
                k: v for k, v in (entry["params"] or {}).items() if k not in KEPT_PARAMS
            } or None
        file.write_text(json.dumps(data))


def _go_back(path: Path) -> None:
    entries = load_project(path).history.entries
    _send(
        path,
        "RestoreHistory",
        target={"entry_id": entries[-2].id},
        expected_head_id=_head(path),
    )


@pytest.mark.parametrize(
    ("before", "since"),
    [
        pytest.param((), (undo,), id="undone"),
        pytest.param((), (undo, cut(50, 52)), id="undone and another made"),
        pytest.param((), (_go_back,), id="gone back"),
        pytest.param((undo,), (redo,), id="brought back"),
    ],
)
def test_times_from_across_a_cut_of_an_older_version_are_refused(
    tmp_path: Path, before: tuple[Edit, ...], since: tuple[Edit, ...]
) -> None:
    path = _show(tmp_path)
    cut(30, 36)(path)
    cut(10, 12)(path)
    for edit in before:
        edit(path)
    _as_an_older_version_left_it(path)
    late = {"kind": "lower_third", "ref": "track-0", "start": 40.0, "end": 44.0}
    late["times_head_id"] = _head(path)
    for edit in since:
        edit(path)
    assert _refusal(lambda: _send(path, "AddOverlay", **late)) == "times_unknown"


def test_a_show_from_an_older_version_goes_on_with_new_edits(tmp_path: Path) -> None:
    path = _show(tmp_path, [(40.0, 44.0)])
    cut(10, 12)(path)
    _as_an_older_version_left_it(path)
    head = _head(path)
    for edit in (cut(20, 26), gap(5, 3), undo, cut(1, 2), undo, redo):
        edit(path)
    _send(path, "SetTrackFader", track_id="track-0", fader_db=-3.0)
    _placed_like_what_was_there(path, head, [(38.0, 42.0)])


def test_a_cut_of_a_pipeline_run_moves_times_read_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _show(tmp_path)
    head = _head(path)

    def step(project: EpisodeProject, _defaults: dict[str, Any]) -> str:
        ripple_cut(project, 30.0, 36.0, use_inaudible_opt=False)
        return "cut"

    monkeypatch.setitem(runner._STEP_MAP, "tighten_from_transcript", step)
    PipelineService(ProjectWorkspace.open(path)).run(only_step="tighten_from_transcript")
    _send(
        path,
        "AddOverlay",
        kind="lower_third",
        ref="track-0",
        start=40.0,
        end=44.0,
        times_head_id=head,
    )
    (added,) = load_project(path).timeline.program.overlays
    assert (added.start, added.end) == pytest.approx((34.0, 38.0))


def test_history_shows_nothing_of_the_moves_it_keeps(tmp_path: Path) -> None:
    path = _show(tmp_path)
    cut(30, 36)(path)
    undo(path)
    cut(20, 26)(path)
    assert MOVES_PARAM in (load_project(path).history.entries[-1].params or {})
    listed = HistoryService(ProjectWorkspace.open(path)).list_entries().model_dump_json()
    assert MOVES_PARAM not in listed
    assert UNDONE_PARAM not in listed


def _run_step(path: Path, monkeypatch: pytest.MonkeyPatch, meanwhile: Edit) -> None:
    """A run of a step that changes a volume, while someone edits."""

    def step(project: EpisodeProject, _defaults: dict[str, Any]) -> str:
        meanwhile(path)
        project.tracks[0].fader_db = -3.0
        return "louder"

    monkeypatch.setitem(runner._STEP_MAP, "tighten_from_transcript", step)
    PipelineService(ProjectWorkspace.open(path)).run(only_step="tighten_from_transcript")


@pytest.mark.parametrize("brought_back", range(4))
def test_undo_after_an_edit_made_during_a_step_takes_times_along(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, brought_back: int
) -> None:
    """History keeps the step as it was made, without the edit, and then the two together."""
    path = _show(tmp_path, SPANS)
    start = _head(path)

    def meanwhile(during: Path) -> None:
        cut(30, 36)(during)
        gap(5, 3)(during)

    _run_step(path, monkeypatch, meanwhile)
    labels = [entry.label for entry in load_project(path).history.entries]
    assert labels[-2:] == ["after tighten_from_transcript", MERGED_HISTORY_LABEL]
    there = {_head(path): _overlay(path, "there-7")}
    while _head(path) != start:
        undo(path)
        there[_head(path)] = _overlay(path, "there-7")
    for _ in range(brought_back):
        redo(path)
    history = load_project(path).history
    for head, span in there.items():
        moves = moves_between(history, head, history.head_id())
        assert moves is not None
        row = Overlay(id="it", kind="still", ref="it", start=span[0], end=span[1])
        program = Program(overlays=[row])
        for move in moves:
            program = moved_program(program, move)
        (row,) = program.overlays
        assert (row.start, row.end) == pytest.approx(_overlay(path, "there-7"))


def test_what_a_job_moved_before_its_step_is_recorded_counts_once(tmp_path: Path) -> None:
    path = _show(tmp_path)
    start = _head(path)
    job = ProjectWorkspace.open(path)
    job.checkpoint()
    with watching_moves(job.project):
        ripple_cut(job.project, 30.0, 36.0, use_inaudible_opt=False)
        keep_for_history(job.project, take_moves(job.project))
    _send(path, "SetTrackFader", track_id="track-0", fader_db=-3.0)
    with write_grant(WriteGrantKind.DISPATCHER):
        job.save_merged()
        merged = _head(path)
        job.project.tracks[1].fader_db = -2.0
        job.save_merged("after a step")
    history = load_project(path).history
    assert moves_between(history, start, merged) == (CutOut(((30.0, 36.0),)),)
    assert moves_between(history, merged, history.head_id()) == ()


def test_what_an_assistant_proposed_lands_on_its_words_after_later_cuts(tmp_path: Path) -> None:
    path = _show(tmp_path)
    _propose(path, "AddOverlay", kind="lower_third", ref="track-0", start=40.0, end=44.0)
    held = _propose(path, "PinShot", cam="camA", also=["camB"], start=50.0, end=55.0)
    cut(30, 36)(path)
    assert len(held) == 2
    _send(path, "ApproveEdits", ids=held)
    (added,) = load_project(path).timeline.program.overlays
    assert (added.start, added.end) == pytest.approx((34.0, 38.0))
    assert _pinned(path) == [(44.0, 49.0)]


def test_rebased_overlays_after_queued_trim_align_across_concurrent_cut(tmp_path: Path) -> None:
    path = _show(tmp_path, [(35.0, 39.0)])
    _send(path, "SplitAtTime", at_time=10.0)
    _send(path, "SplitAtTime", at_time=20.0)
    head_h0 = _head(path)
    clip1 = next(
        c
        for c in load_project(path).clips
        if c.track_id == "track-0" and abs(c.timeline_start - 10.0) < 0.01
    )
    trim_payload = {
        "clip_id": clip1.id,
        "edge": "out",
        "source_sec": clip1.source_end - 4.0,
        "mode": EditMode.RIPPLE.value,
        "expected_token": boundary_context(
            load_project(path),
            TrimBoundaryTarget(clip_id=clip1.id, edge="out", mode=EditMode.RIPPLE),
            defaults=load_defaults(),
        ).token,
        "override_audio_checks": True,
    }

    # Another collaborator cuts [2.0, 5.0) earlier on the server before the offline queue drains.
    cut(2.0, 5.0)(path)

    # Reconnect drains the queued ripple trim first (refreshing its boundary token).
    trim_payload["expected_token"] = boundary_context(
        load_project(path),
        TrimBoundaryTarget(clip_id=clip1.id, edge="out", mode=EditMode.RIPPLE),
        defaults=load_defaults(),
    ).token
    _send(path, "TrimClipEdge", **trim_payload)

    # Offline overlays rebased from post-trim(H0) back to H0 now remap across H0 -> H1 -> H2 (-7s).
    _send(
        path,
        "AddOverlay",
        kind="lower_third",
        ref="track-0",
        start=25.0,
        end=29.0,
        z=1,
        times_head_id=head_h0,
    )
    _send(path, "MoveOverlay", overlay_id="there-0", start=44.0, times_head_id=head_h0)
    _send(path, "TrimOverlay", overlay_id="there-0", end=50.0, times_head_id=head_h0)

    overlays = {o.id: (o.start, o.end) for o in load_project(path).timeline.program.overlays}
    assert overlays["there-0"] == pytest.approx((37.0, 43.0))
    added = next(span for oid, span in overlays.items() if oid != "there-0")
    assert added == pytest.approx((18.0, 22.0))

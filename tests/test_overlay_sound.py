"""B-roll plays its own sound, and the sound stays with the picture through every edit (#6045)."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.actors import HOST_AGENT
from tests.test_video_grid_gaps import _episode
from tests.test_video_sound import beep, samples, video_with
from tests.test_video_whole_picture import engine
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.edits.overlay_sound import OverlaySounds, follow_overlay_sounds
from podcast_mcp.edits.overlay_sound_track import is_sound_track
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.mcp.tools.video import video_overlay_tool
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EpisodeProject,
    Overlay,
    ReinsertClips,
    Shot,
    TrackRole,
    load_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.pipeline.step_publish import publish_step
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.merge import project_merge_data
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.held import HeldForHost
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.media import list_project_overlays, video_overlay_sound
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import project_or_render_lock_held
from podcast_mcp.util.tracks import dialogue_track_ids

pytestmark = pytest.mark.agent_review_required

__all__ = ["engine"]

TRACK = "b-roll_sound_"
SHOT = Shot(id="s1", start=0.0, end=6.0, cam="a")


def _show(root: Path, ffmpeg: str | None = None) -> Path:
    ws = _episode(root, {"a": [(0.0, 6.0, "red")]}, [SHOT], ffmpeg)
    return ws.path


@pytest.fixture
def show(tmp_path: Path) -> Path:
    """A show of six seconds, with a four second video whose beep is at its second 1."""
    path = _show(tmp_path / "ep")
    video_with(path.parent / "raw" / "clip.mov", beep(4.0), codec="pcm_s16le")
    return path


def _send(path: Path, command: Any, **payload: Any) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _add(path: Path, start: float = 2.0, end: float = 5.0, **given: Any) -> dict[str, Any]:
    payload = {"kind": "broll", "ref": "clip", "media_path": "raw/clip.mov", "sound": True}
    return _send(path, "AddOverlay", **{**payload, "start": start, "end": end, **given})


def _undo(path: Path) -> None:
    _send(path, "UndoHistory", expected_head_id=load_project(path).history.head_id())


def _cut(path: Path, start: float, end: float, **given: Any) -> None:
    given = {"mode": "ripple", "use_inaudible_opt": False, "override_audio_checks": True, **given}
    _send(path, "CutRange", start=start, end=end, **given)


def _sounds(project: EpisodeProject) -> list[tuple[float, float, float]]:
    """Of each clip of b-roll sound its start and end in the show, and where in the file it starts."""
    assert project_invariant_violations(project) == []
    clips = sorted(project.clips, key=lambda clip: clip.timeline_start)
    return [
        (round(c.timeline_start, 3), round(c.timeline_end, 3), round(c.source_start, 3))
        for c in clips
        if c.track_id.startswith(TRACK)
    ]


def _heard(path: Path) -> list[tuple[float, float, float]]:
    return _sounds(load_project(path))


def _editable(path: Path) -> tuple[str, str]:
    timeline = load_project(path).timeline
    return timeline.program.model_dump_json(), str([c.model_dump() for c in timeline.clips])


def test_the_sound_goes_on_a_track_of_its_own_and_undo_takes_all_of_it_back(show: Path) -> None:
    before = _editable(show)
    reply = _add(show, source_start=0.5)

    assert (reply["source_id"], reply["note"]) == ("clip", None)
    project = load_project(show)
    assert _sounds(project) == [(2.0, 5.0, 0.5)]
    track = project.track_by_id(TRACK)
    assert track is not None
    assert (track.label, track.role, track.speaker) == ("B-roll sound", TrackRole.SFX, None)
    # Nobody new: no words to write down, no camera to cut to, no speaker to count.
    assert dialogue_track_ids(project) == ["host"]
    assert project.timeline.program.shots == [SHOT]
    (row,) = list_project_overlays(ProjectWorkspace.open(show)).overlays
    assert row.sound is True

    _undo(show)
    assert _editable(show) == before
    assert load_project(show).track_by_id(TRACK) is None


def test_without_the_choice_b_roll_is_silent(show: Path) -> None:
    _add(show, sound=None)
    project = load_project(show)
    assert [t.id for t in project.tracks] == ["host"] and len(project.clips) == 1
    assert [s.id for s in project.sources] == ["lead", "a0", "clip"]
    assert not (show.parent / "raw" / "overlays").exists()
    assert "sound" not in project.timeline.program.overlays[0].model_dump()


@pytest.mark.parametrize(
    ("command", "payload", "heard"),
    [
        ("MoveOverlay", {"start": 0.5}, (0.5, 3.5, 0.5)),
        ("TrimOverlay", {"start": 3.0}, (3.0, 5.0, 1.5)),
        ("TrimOverlay", {"end": 4.0}, (2.0, 4.0, 0.5)),
        ("TrimOverlay", {"start": 1.6}, (1.6, 5.0, 0.1)),
        ("UpdateOverlay", {"source_start": 1.5}, (2.0, 4.5, 1.5)),
        ("UpdateOverlay", {"z": 3}, (2.0, 5.0, 0.5)),
        ("CutRange", {"start": 0.5, "end": 1.0}, (1.5, 4.5, 0.5)),
        # The picture goes on without a jump under a cut, and so does the sound.
        ("CutRange", {"start": 3.0, "end": 4.0}, (2.0, 4.0, 0.5)),
        ("CutRange", {"start": 1.0, "end": 3.0}, (1.0, 3.0, 0.5)),
        ("InsertGap", {"at_time": 1.0, "duration_sec": 1.0}, (3.0, 6.0, 0.5)),
        ("InsertGap", {"at_time": 3.0, "duration_sec": 0.2}, (2.0, 5.2, 0.5)),
        # A passage with the b-roll over it, taken to the beginning.
        (
            "MoveSegment",
            {"source_start": 1.9, "source_end": 5.1, "insert_at": 0.0},
            (0.1, 3.1, 0.5),
        ),
    ],
)
def test_the_sound_goes_with_the_picture_in_one_step(
    show: Path, command: str, payload: dict[str, Any], heard: tuple[float, float, float]
) -> None:
    overlay = _add(show, source_start=0.5)["overlay_id"]
    before = _editable(show)
    if command == "CutRange":
        _cut(show, **payload)
    else:
        _send(show, command, **({"overlay_id": overlay} if "Overlay" in command else {}), **payload)

    assert _heard(show) == [heard]
    _undo(show)
    assert _editable(show) == before


def test_a_cut_that_names_the_sound_track_too_leaves_no_jump_in_it(show: Path) -> None:
    _add(show, source_start=0.5)
    _cut(show, 3.0, 4.0, track_ids=[TRACK])
    assert _heard(show) == [(2.0, 4.0, 0.5)]


def test_removing_b_roll_or_turning_the_sound_off_takes_the_track_away(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=False)
    assert load_project(show).track_by_id(TRACK) is None
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    assert _heard(show) == [(2.0, 5.0, 0.0)]
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert load_project(show).track_by_id(TRACK) is None
    _undo(show)
    assert _heard(show) == [(2.0, 5.0, 0.0)]


def _restore_last_cut(path: Path) -> None:
    cuts = [
        record.id
        for record in load_project(path).editorial.edit_log
        if isinstance(record.inverse, ReinsertClips)
    ]
    _send(path, "RestoreAppliedEdit", ids=cuts[-1:])


@pytest.mark.parametrize("tracks", [None, ["host", TRACK]])
def test_restoring_a_cut_brings_b_roll_back_with_its_sound(
    show: Path, tracks: list[str] | None
) -> None:
    overlay = _add(show)["overlay_id"]
    _on_the_track(show, label="Trailers", muted=True, fader_db=-6.0)
    set_by_hand = {"gain_db": -7.0, "fade_in_ms": 400, "fade_out_ms": 250}
    _change_clip(show, **set_by_hand)
    _cut(show, 1.0, 5.5, **({} if tracks is None else {"track_ids": tracks}))
    project = load_project(show)
    assert project.timeline.program.overlays == [] and _sounds(project) == []
    _restore_last_cut(show)

    assert _heard(show) == [(2.0, 5.0, 0.0)]
    _keeps(show, set_by_hand)
    # With the b-roll itself the track goes too.
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert load_project(show).track_by_id(TRACK) is None


def test_b_roll_that_was_past_the_end_comes_back_with_the_sound_it_had(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _on_the_track(show, label="Trailers", muted=True, fader_db=-6.0)
    set_by_hand = {"gain_db": -7.0, "fade_in_ms": 400, "fade_out_ms": 250}
    _change_clip(show, **set_by_hand)
    _ends_at(show, 1.5)
    assert _heard(show) == []
    _ends_at(show, 6.0)
    assert _heard(show) == [(2.0, 5.0, 0.0)]
    _keeps(show, set_by_hand)
    _ends_at(show, 1.5)
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert load_project(show).track_by_id(TRACK) is None


def _ends_at(path: Path, end: float) -> None:
    """The talk is only as long as *end* now."""

    def change(project: EpisodeProject) -> None:
        project.timeline.duration_sec = end
        project.clips = [
            clip.model_copy(update={"timeline_end": end, "source_end": end})
            if clip.track_id == "host"
            else clip
            for clip in project.clips
        ]

    _by_hand(path, change)


def _keeps(path: Path, set_by_hand: dict[str, Any]) -> None:
    track, clip = load_project(path).track_by_id(TRACK), _clip(path)
    assert track is not None
    assert (track.label, track.muted, track.fader_db) == ("Trailers", True, -6.0)
    assert {key: getattr(clip, key) for key in set_by_hand} == set_by_hand
    assert [t.id for t in load_project(path).tracks] == ["host", TRACK]


def test_the_track_stays_while_something_else_is_on_it(show: Path) -> None:
    overlay = _add(show, end=3.0)["overlay_id"]

    def add(project: EpisodeProject) -> None:
        place = {"source_start": 0.0, "source_end": 1.0, "timeline_start": 4.0}
        own = Clip.model_validate({"id": "own", "track_id": TRACK, "source_id": "lead", **place})
        project.clips = [*project.clips, own]

    _by_hand(show, add)
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert [c.id for c in load_project(show).clips if c.track_id == TRACK] == ["own"]


def test_b_roll_never_makes_the_show_longer(show: Path) -> None:
    overlay = _add(show, start=4.0, end=8.0)["overlay_id"]
    assert _heard(show) == [(4.0, 6.0, 0.0)]
    assert load_project(show).timeline.duration_sec == 6.0
    _send(show, "MoveOverlay", overlay_id=overlay, start=3.0)
    assert _heard(show) == [(3.0, 6.0, 0.0)]


def test_the_sound_ends_with_a_show_that_gets_shorter(show: Path) -> None:
    _add(show, start=4.0, end=8.0)
    _cut(show, 5.0, 6.0, mode="gap", track_ids=["host"])
    assert _heard(show) == [(4.0, 5.0, 0.0)]
    assert load_project(show).timeline.duration_sec == 5.0

    def longer(project: EpisodeProject) -> None:
        project.clips = [
            c.model_copy(update={"source_end": 6.0}) if c.track_id == "host" else c
            for c in project.clips
        ]

    _by_hand(show, longer)
    assert _heard(show) == [(4.0, 6.0, 0.0)]


def test_a_show_whose_speakers_play_whole_recordings_keeps_its_length(show: Path) -> None:
    def whole(project: EpisodeProject) -> None:
        project.clips = []

    _by_hand(show, whole)
    before = timeline_duration_sec(load_project(show))
    overlay = _add(show, start=2.0, end=4.0)["overlay_id"]
    assert timeline_duration_sec(load_project(show)) == before == 6.0
    _send(show, "MoveOverlay", overlay_id=overlay, start=5.0)
    assert _heard(show) == [(5.0, 6.0, 0.0)]
    _send(show, "UpdateOverlay", overlay_id=overlay, z=1)
    assert _heard(show) == [(5.0, 6.0, 0.0)]
    assert timeline_duration_sec(load_project(show)) == 6.0


def _by_hand(path: Path, change: Callable[[EpisodeProject], None]) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace.open(path).mutate("before", "after", change)


def _change_clip(path: Path, **changes: Any) -> None:
    """What someone does to the clip on the sound track."""

    def change(project: EpisodeProject) -> None:
        project.clips = [
            c.model_copy(update=changes) if c.track_id == TRACK else c for c in project.clips
        ]

    _by_hand(path, change)


def _clip(path: Path) -> Clip:
    (clip,) = [c for c in load_project(path).clips if c.track_id == TRACK]
    return clip


def _on_the_track(path: Path, **changes: Any) -> None:
    def change(project: EpisodeProject) -> None:
        project.tracks = [
            t.model_copy(update=changes) if t.id == TRACK else t for t in project.tracks
        ]

    _by_hand(path, change)


def _in_pieces(path: Path, *pieces: tuple[float, float, float]) -> None:
    """Put the sound on its track in *pieces*: from, to, and where in the file."""

    def change(project: EpisodeProject) -> None:
        (whole,) = [c for c in project.clips if c.track_id == TRACK]
        project.clips = [c for c in project.clips if c.track_id != TRACK]
        for n, (start, end, at) in enumerate(pieces):
            place = {"timeline_start": start, "source_start": at, "source_end": at + end - start}
            project.clips.append(whole.model_copy(update={"id": f"piece{n}", **place}))

    _by_hand(path, change)


def _row(path: Path) -> tuple[bool, bool]:
    """What the form is told: whether the b-roll plays its sound, and whether someone moved that."""
    (row,) = list_project_overlays(ProjectWorkspace.open(path)).overlays
    return row.sound, row.sound_moved


def test_a_piece_beside_the_picture_goes_with_it_too(show: Path) -> None:
    """The sound begins before the picture and goes on after it, and is split in both places."""
    overlay = _add(show, start=2.0, end=3.0, source_start=1.0)["overlay_id"]
    _in_pieces(show, (1.0, 1.5, 0.0), (1.5, 3.5, 0.5), (3.5, 4.0, 2.5))
    assert _row(show) == (True, False)
    _cut(show, 0.0, 0.5)
    assert _heard(show) == [(0.5, 1.0, 0.0), (1.0, 3.0, 0.5), (3.0, 3.5, 2.5)]
    _send(show, "MoveOverlay", overlay_id=overlay, start=2.0)
    assert _heard(show) == [(1.0, 1.5, 0.0), (1.5, 3.5, 0.5), (3.5, 4.0, 2.5)]
    # The ends stay as far out as they were drawn, and a cut inside keeps its moment of the sound.
    _send(show, "TrimOverlay", overlay_id=overlay, end=2.7)
    assert _heard(show) == [(1.0, 1.5, 0.0), (1.5, 3.5, 0.5), (3.5, 3.7, 2.5)]
    _send(show, "TrimOverlay", overlay_id=overlay, end=2.4)
    assert _heard(show) == [(1.0, 1.5, 0.0), (1.5, 3.4, 0.5)]
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert _heard(show) == []


def test_a_piece_that_the_picture_no_longer_reaches_goes(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _in_pieces(show, (2.0, 3.0, 0.0), (4.0, 5.5, 2.0))
    _send(show, "TrimOverlay", overlay_id=overlay, end=3.8)
    assert _heard(show) == [(2.0, 3.0, 0.0)]


def test_what_someone_set_on_the_sound_stays(show: Path) -> None:
    overlay = _add(show, source_start=0.5)["overlay_id"]
    # It is heard half a second before the picture shows, and stops a second before that.
    set_by_hand = {"gain_db": -7.0, "fade_in_ms": 400, "fade_out_ms": 250}
    _change_clip(show, timeline_start=1.5, source_start=0.0, source_end=2.5, **set_by_hand)
    _send(show, "MoveOverlay", overlay_id=overlay, start=1.0)
    assert _heard(show) == [(0.5, 3.0, 0.0)]
    clip = _clip(show)
    assert {key: getattr(clip, key) for key in set_by_hand} == set_by_hand
    _send(show, "TrimOverlay", overlay_id=overlay, end=2.0)
    assert _heard(show) == [(0.5, 2.0, 0.0)]


def test_a_part_that_someone_cut_out_of_the_sound_stays_out(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _cut(show, 3.0, 3.5, mode="gap", track_ids=[TRACK])
    assert _heard(show) == [(2.0, 3.0, 0.0), (3.5, 5.0, 1.5)]
    _send(show, "MoveOverlay", overlay_id=overlay, start=1.0)
    assert _heard(show) == [(1.0, 2.0, 0.0), (2.5, 4.0, 1.5)]
    _send(show, "TrimOverlay", overlay_id=overlay, start=1.5)
    assert _heard(show) == [(1.5, 2.0, 0.5), (2.5, 4.0, 1.5)]
    _send(show, "TrimOverlay", overlay_id=overlay, start=2.2)
    assert _heard(show) == [(2.5, 4.0, 1.5)]


def test_a_sound_that_someone_moved_stays_where_they_put_it(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _change_clip(show, timeline_start=0.5)
    assert _row(show) == (False, True)
    listed = CliRunner().invoke(app, ["video", "overlay", "list", "--project", str(show)])
    assert listed.output == (
        f"{overlay} · broll clip · 2s to 5s · row 0 · its sound was moved by hand\n"
    )
    _send(show, "MoveOverlay", overlay_id=overlay, start=1.0)
    _send(show, "TrimOverlay", overlay_id=overlay, end=3.0)
    assert _heard(show) == [(0.5, 3.5, 0.0)] and _row(show) == (False, True)
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert _heard(show) == [(0.5, 3.5, 0.0)]


def test_asking_for_a_moved_sound_again_puts_it_back_in_step(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _change_clip(show, timeline_start=2.3, gain_db=-7.0, fade_in_ms=400)
    nudged = _clip(show)
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    assert _heard(show) == [(2.0, 5.0, 0.0)] and _row(show) == (True, False)
    clip = _clip(show)
    assert (clip.id, clip.gain_db, clip.fade_in_ms) == (nudged.id, -7.0, 400)
    # And also when the b-roll went on without it, and when it is in pieces.
    _in_pieces(show, (2.3, 3.3, 0.0), (3.8, 5.3, 1.5))
    _send(show, "MoveOverlay", overlay_id=overlay, start=1.0)
    _send(show, "TrimOverlay", overlay_id=overlay, end=3.5)
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    assert _heard(show) == [(1.0, 2.0, 0.0), (2.5, 3.5, 1.5)]
    _send(show, "MoveOverlay", overlay_id=overlay, start=2.0)
    assert _heard(show) == [(2.0, 3.0, 0.0), (3.5, 4.5, 1.5)]


def _nudge(path: Path, by: float, *starts: float) -> None:
    """Move the clips on the sound track that begin at *starts*, or all of them, as a drag does."""
    clips = [c for c in load_project(path).clips if c.track_id.startswith(TRACK)]
    moved = [
        {"clip_id": c.id, "timeline_start": c.timeline_start + by, "track_id": c.track_id}
        for c in clips
        if not starts or round(c.timeline_start, 3) in starts
    ]
    _send(path, "MoveClips", clips=moved)


def _delete(path: Path, start: float, **given: Any) -> None:
    (clip,) = [
        c
        for c in load_project(path).clips
        if c.track_id == TRACK and round(c.timeline_start, 3) == start
    ]
    given = {"mode": "gap", "override_audio_checks": True, **given}
    _send(path, "DeleteClip", clip_id=clip.id, **given)


def _rows(path: Path) -> dict[str, tuple[bool, bool]]:
    rows = list_project_overlays(ProjectWorkspace.open(path)).overlays
    return {row.id: (row.sound, row.sound_moved) for row in rows}


def _own_clip(path: Path, start: float, source_id: str) -> None:
    """Someone's own second of sound on the track for b-roll sound."""

    def add(project: EpisodeProject) -> None:
        place = {"source_start": 0.0, "source_end": 1.0, "timeline_start": start}
        own = Clip.model_validate({"id": "own", "track_id": TRACK, "source_id": source_id, **place})
        project.clips = [*project.clips, own]

    _by_hand(path, add)


@pytest.mark.parametrize("wanted", [True, False])
def test_two_moved_sounds_of_one_file_are_told_apart(show: Path, wanted: bool) -> None:
    """They stand back to back in the file, so nothing but the clips themselves tells them apart."""
    first = _add(show, start=0.0, end=1.0)["overlay_id"]
    second = _add(show, start=1.0, end=2.0, source_start=1.0)["overlay_id"]
    _nudge(show, 0.3)
    assert _rows(show) == {first: (False, True), second: (False, True)}
    _send(show, "UpdateOverlay", overlay_id=first, sound=wanted)
    lined_up = [(0.0, 1.0, 0.0)] if wanted else []
    assert _heard(show) == [*lined_up, (1.3, 2.3, 1.0)]
    assert _rows(show) == {first: (wanted, False), second: (False, True)}


def test_someones_own_copy_of_the_sound_is_never_taken(show: Path) -> None:
    overlay = _add(show, start=0.0, end=1.0)["overlay_id"]
    _own_clip(show, 4.0, "clip-sound")
    _nudge(show, 0.3, 0.0)
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=False)
    assert _heard(show) == [(4.0, 5.0, 0.0)]
    _undo(show)
    # Without its own clip the b-roll is silent, and says so.
    _delete(show, 0.3)
    assert _rows(show) == {overlay: (False, False)}
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    assert _heard(show) == [(0.0, 1.0, 0.0), (4.0, 5.0, 0.0)]


def test_the_pieces_of_a_moved_sound_stay_with_their_b_roll(show: Path) -> None:
    first = _add(show, start=0.0, end=2.0)["overlay_id"]
    second = _add(show, start=3.0, end=5.0)["overlay_id"]
    _nudge(show, 0.5)
    _send(show, "SplitAtTime", at_time=1.0, track_ids=[TRACK])
    _cut(show, 4.0, 4.5, mode="gap", track_ids=[TRACK])
    pieces = [(0.5, 1.0, 0.0), (1.0, 2.5, 0.5), (3.5, 4.0, 0.0), (4.5, 5.5, 1.0)]
    assert _heard(show) == pieces
    _send(show, "UpdateOverlay", overlay_id=first, sound=False)
    assert _heard(show) == pieces[2:]
    _undo(show)
    _send(show, "UpdateOverlay", overlay_id=second, sound=True)
    assert _heard(show) == [*pieces[:2], (3.0, 3.5, 0.0), (4.0, 5.0, 1.0)]
    assert _rows(show) == {first: (False, True), second: (True, False)}


def test_pieces_that_were_moved_apart_make_one_whole_sound_again(show: Path) -> None:
    overlay = _add(show, start=1.0, end=3.0)["overlay_id"]
    _change_clip(show, gain_db=-7.0)
    _in_pieces(show, (1.0, 2.0, 0.0), (2.0, 3.0, 1.0))

    def apart(project: EpisodeProject) -> None:
        by = {"piece0": 2.5, "piece1": -1.5}
        project.clips = [
            c.model_copy(update={"timeline_start": c.timeline_start + by.get(c.id, 0.0)})
            for c in project.clips
        ]

    _by_hand(show, apart)
    assert _heard(show) == [(0.5, 1.5, 1.0), (3.5, 4.5, 0.0)] and _row(show) == (False, True)
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    assert _heard(show) == [(1.0, 3.0, 0.0)] and _clip(show).gain_db == -7.0


@pytest.mark.parametrize("tracks", [None, ["host", TRACK]])
def test_a_cut_that_is_restored_leaves_a_moved_sound_with_its_b_roll(
    show: Path, tracks: list[str] | None
) -> None:
    overlay = _add(show, start=2.0, end=3.0)["overlay_id"]
    _nudge(show, 0.3)
    _cut(show, 1.0, 3.1, **({} if tracks is None else {"track_ids": tracks}))
    assert _rows(show) == {}
    _send(show, "SplitAtTime", at_time=1.15 if tracks else 2.8, track_ids=[TRACK])
    _restore_last_cut(show)
    assert _rows(show) == {overlay: (False, True)}
    assert (_heard(show)[0][0], _heard(show)[-1][1]) == (2.3, 3.3)
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=False)
    assert _heard(show) == []


def _other_file(path: Path, overlay: str, name: str, **given: Any) -> str | None:
    """Give the b-roll the file *name* instead, and return what that tells."""
    given = {"overlay_id": overlay, "ref": name, "media_path": f"raw/{name}.mov", **given}
    note = _send(path, "UpdateOverlay", **given)["note"]
    assert note is None or isinstance(note, str)
    return note


def test_another_file_plays_its_sound_where_the_old_one_was_moved(show: Path) -> None:
    video_with(show.parent / "raw" / "other.mov", beep(3.0), codec="pcm_s16le")
    overlay = _add(show, start=0.0, end=2.0)["overlay_id"]
    _nudge(show, 0.3)
    _change_clip(show, fade_in_ms=400)
    old = _clip(show)
    told = "The sound of other.mov plays where the old one was moved by hand."
    assert _other_file(show, overlay, "other", source_start=0.5) == told
    new = _clip(show)
    assert _heard(show) == [(0.3, 2.3, 0.5)] and _row(show) == (False, True)
    assert (new.source_id, new.track_id, new.fade_in_ms) == ("other-sound", old.track_id, 400)
    # It is still the sound of the b-roll, which can take it back or turn it off.
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    assert _heard(show) == [(0.0, 2.0, 0.5)] and _row(show) == (True, False)
    _undo(show)
    _undo(show)
    assert _clip(show) == old
    # Asked for in the same step, it plays along with the video.
    assert _other_file(show, overlay, "other", sound=True) is None
    assert _heard(show) == [(0.0, 2.0, 0.0)] and _row(show) == (True, False)


def test_a_shorter_file_keeps_what_fits_where_the_old_sound_was_moved(show: Path) -> None:
    raw = show.parent / "raw"
    video_with(raw / "short.mov", beep(1.5), codec="pcm_s16le")
    video_with(raw / "mute.mov")
    overlay = _add(show, start=0.0, end=3.0)["overlay_id"]
    _in_pieces(show, (1.0, 2.0, 0.0), (3.0, 4.0, 1.0), (4.5, 5.5, 2.0))
    assert _other_file(show, overlay, "short") == (
        "The sound of short.mov plays where the old one was moved by hand, but ends earlier, "
        "because it is shorter."
    )
    assert _heard(show) == [(1.0, 2.0, 0.0), (3.0, 3.5, 1.0)] and _row(show) == (False, True)
    assert _other_file(show, overlay, "mute") == (
        "mute.mov has no sound, so the one that was moved by hand is gone."
    )
    assert _heard(show) == [] and _row(show) == (False, False)
    assert load_project(show).track_by_id(TRACK) is None


def test_a_file_too_short_for_the_moved_sound_follows_the_video_again(show: Path) -> None:
    video_with(show.parent / "raw" / "short.mov", beep(1.2), codec="pcm_s16le")
    overlay = _add(show, start=0.0, end=3.0)["overlay_id"]
    # Of its sound someone kept the end, and put that somewhere else.
    _in_pieces(show, (4.0, 5.0, 2.0))
    assert _other_file(show, overlay, "short") == (
        "The sound of short.mov is too short to play where the old one was moved by hand, "
        "so it follows the video again."
    )
    assert _heard(show) == [(0.0, 1.2, 0.0)] and _row(show) == (True, False)


def test_a_moved_sound_goes_when_it_is_turned_off_or_deleted(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _change_clip(show, timeline_start=2.3)
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=False)
    assert load_project(show).track_by_id(TRACK) is None and _row(show) == (False, False)
    _undo(show)
    assert _row(show) == (False, True)
    # Put back in its place by hand it follows again.
    _change_clip(show, timeline_start=2.0)
    assert _row(show) == (True, False)
    _change_clip(show, timeline_start=2.3)
    _send(show, "DeleteClip", clip_id=_clip(show).id, mode="gap", override_audio_checks=True)
    assert _row(show) == (False, False)
    _send(show, "MoveOverlay", overlay_id=overlay, start=1.0)
    assert _heard(show) == []


def test_the_empty_track_goes_with_what_can_not_come_back(show: Path) -> None:
    """A deleted clip can't be restored as a cut can, so nothing waits for the track."""
    _add(show, start=2.0, end=3.0)
    for at in (1.0, 4.0):
        _send(show, "SplitAtTime", at_time=at)
    talk = next(c for c in load_project(show).clips if c.timeline_start == 1.0)
    given = {"mode": "ripple", "override_audio_checks": True}
    _send(show, "DeleteClip", clip_id=talk.id, **given)
    assert load_project(show).timeline.program.overlays == []
    assert load_project(show).track_by_id(TRACK) is None


def test_the_empty_track_goes_with_the_last_sound_that_someone_moved(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _nudge(show, 0.3)
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert _heard(show) == [(2.3, 5.3, 0.0)]
    _delete(show, 2.3)
    assert load_project(show).track_by_id(TRACK) is None


def test_the_track_waits_for_someones_own_clip_that_a_cut_took(show: Path) -> None:
    overlay = _add(show, start=0.0, end=1.0)["overlay_id"]
    _own_clip(show, 3.0, "lead")
    _cut(show, 2.5, 4.5, track_ids=["host", TRACK])
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert load_project(show).track_by_id(TRACK) is not None
    _restore_last_cut(show)
    assert [c.id for c in load_project(show).clips if c.track_id == TRACK] == ["own"]


def test_a_cut_that_took_a_moved_sound_can_bring_it_back(show: Path) -> None:
    """Also after the b-roll is gone: the clip is on its own then."""
    overlay = _add(show)["overlay_id"]
    _nudge(show, 0.3)
    was = _heard(show)
    everything = ["host", TRACK]
    _cut(show, 1.0, 6.0, track_ids=everything)
    _restore_last_cut(show)
    assert _heard(show) == was
    _send(show, "RemoveOverlay", overlay_id=overlay)
    _cut(show, 1.0, 6.0, track_ids=everything)
    assert _heard(show) == []
    _restore_last_cut(show)
    assert _heard(show) == was


def test_someones_own_track_of_that_name_is_theirs(show: Path) -> None:
    _send(show, "AddTrack", label="B-roll sound", role="sfx")
    overlay = _add(show)["overlay_id"]
    project = load_project(show)
    assert [t.label for t in project.tracks] == ["Host", "B-roll sound", "B-roll sound 2"]
    (sound,) = [c for c in project.clips if c.source_id == "clip-sound"]
    assert sound.track_id == project.tracks[2].id
    _send(show, "RemoveOverlay", overlay_id=overlay)
    assert [t.label for t in load_project(show).tracks] == ["Host", "B-roll sound"]


def test_nobody_can_add_a_track_that_passes_for_one_of_the_app(show: Path) -> None:
    for name in (TRACK, f"{TRACK}2_"):
        _send(show, "AddTrack", track_id=name, role="sfx")
    assert not any(is_sound_track(track) for track in load_project(show).tracks)


def test_deleting_the_track_leaves_silent_b_roll(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _send(show, "RemoveTrack", track_id=TRACK)
    (row,) = list_project_overlays(ProjectWorkspace.open(show)).overlays
    assert row.sound is False
    _send(show, "MoveOverlay", overlay_id=overlay, start=1.0)
    assert load_project(show).track_by_id(TRACK) is None


def test_b_roll_shares_one_sound_track_until_two_play_at_once(show: Path) -> None:
    _add(show, start=0.0, end=2.0)
    second = _add(show, start=3.0, end=5.0, source_start=0.5)["overlay_id"]
    assert [t.id for t in load_project(show).tracks] == ["host", TRACK]
    sources = [s.id for s in load_project(show).sources]
    assert sources == ["lead", "a0", "clip", "clip-sound"]
    _send(show, "MoveOverlay", overlay_id=second, start=1.0, z=1)
    project = load_project(show)
    assert [t.label for t in project.tracks] == ["Host", "B-roll sound", "B-roll sound 2"]
    assert _sounds(project) == [(0.0, 2.0, 0.0), (1.0, 3.0, 0.5)]
    # A cut moves both, and neither is in the other's way.
    _cut(show, 0.0, 0.5)
    assert _heard(show) == [(0.0, 1.5, 0.0), (0.5, 2.5, 0.5)]


_DRAWN = {"p1": (2.5, 0.2), "p2": (3.2, 0.9), "p3": (3.8, 0.4), "p4": (4.5, 1.0)}


def _draw(project: EpisodeProject) -> None:
    """A volume curve on the sound track."""
    points = [AutomationPoint(id=key, time=at, value=v) for key, (at, v) in _DRAWN.items()]
    curve = AutomationEnvelope(track_id=TRACK, parameter="volume", points=points)
    project.automation_envelopes.append(curve)


def _curve(project: EpisodeProject) -> dict[str, tuple[float, float]]:
    (curve,) = project.automation_envelopes
    return {p.id: (round(p.time, 3), round(p.value, 3)) for p in curve.points}


def test_a_volume_curve_on_the_sound_goes_with_a_cut(show: Path) -> None:
    _add(show)
    _by_hand(show, _draw)
    _cut(show, 0.5, 1.5)
    assert _curve(load_project(show)) == {
        key: (round(at - 1.0, 3), value) for key, (at, value) in _DRAWN.items()
    }


@pytest.mark.parametrize(
    ("cuts", "tracks"),
    [
        pytest.param([(3.0, 4.0)], None, id="a part of the b-roll"),
        pytest.param([(1.0, 5.5)], None, id="all of it"),
        pytest.param([(1.0, 5.5)], ["host", TRACK], id="all of it, by its track too"),
        pytest.param([(3.5, 4.0), (1.0, 5.0)], None, id="one cut over another"),
    ],
)
def test_restoring_a_cut_brings_the_drawn_volume_back(
    show: Path, cuts: list[tuple[float, float]], tracks: list[str] | None
) -> None:
    """As it does on the track of a speaker."""
    _add(show)
    _by_hand(show, _draw)
    for start, end in cuts:
        _cut(show, start, end, **({} if tracks is None else {"track_ids": tracks}))
    assert _curve(load_project(show)).keys() != _DRAWN.keys()
    for _cut_again in cuts:
        _restore_last_cut(show)
    assert _heard(show) == [(2.0, 5.0, 0.0)]
    assert _curve(load_project(show)) == _DRAWN


def test_a_curve_that_was_cleared_after_a_cut_stays_cleared(show: Path) -> None:
    _add(show)
    _by_hand(show, _draw)
    _cut(show, 3.0, 4.0)

    def clear(project: EpisodeProject) -> None:
        project.automation_envelopes = []

    _by_hand(show, clear)
    _restore_last_cut(show)
    assert load_project(show).automation_envelopes == []


def test_the_curve_under_someones_own_sound_stays_once_the_b_roll_is_gone(show: Path) -> None:
    overlay = _add(show)["overlay_id"]
    _own_clip(show, 5.0, "lead")
    _by_hand(show, _draw)
    _send(show, "RemoveOverlay", overlay_id=overlay)
    _cut(show, 0.5, 1.5)
    assert _curve(load_project(show)) == _DRAWN


@pytest.mark.parametrize("drawn_meanwhile", [False, True])
def test_a_cut_of_a_pipeline_step_takes_the_sound_along(show: Path, drawn_meanwhile: bool) -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.timeline_moves import take_moves, watching_moves
    from podcast_mcp.edits.timeline_ops import plan_ripple_delete, ripple_delete_range

    _add(show)
    project = load_project(show)
    if not drawn_meanwhile:
        _draw(project)
    base, work = project_merge_data(project), project.model_copy(deep=True)
    defaults = load_defaults()
    with watching_moves(work):
        removal = plan_ripple_delete(work, 0.5, 1.5, use_inaudible_opt=False, defaults=defaults)
        ripple_delete_range(work, removal, defaults=defaults, remap_anchors=True)
        moves = take_moves(work)
    if drawn_meanwhile:
        _draw(project)
    publish_step(project, base, work, moves)
    assert _sounds(project) == [(1.0, 4.0, 0.0)]
    assert _curve(project) == {key: (round(at - 1.0, 3), v) for key, (at, v) in _DRAWN.items()}


def test_the_sound_is_no_louder_than_the_talk(show: Path) -> None:
    """A trailer comes in at the level of a trailer, and quiet sound is left as quiet as it is."""
    root = show.parent / "raw"
    clock = np.arange(4 * 48_000) / 48_000
    for name, peak in (("loud", 0.5), ("quiet", 0.01)):
        tone = peak * np.sin(2 * np.pi * 1000.0 * clock)[:, None]
        video_with(root / f"{name}.mov", tone, codec="pcm_s16le")
    _add(show, 0.0, 2.0, ref="loud", media_path="raw/loud.mov")
    _add(show, 3.0, 5.0, ref="quiet", media_path="raw/quiet.mov")
    project = load_project(show)
    loud, quiet = sorted(
        (c for c in project.clips if c.track_id == TRACK), key=lambda c: c.timeline_start
    )
    heard = FFmpegEngine().measure_loudness_screen(root / "loud.mov")
    assert heard is not None
    assert loud.gain_db == pytest.approx(-20.0 - heard["integrated_lufs"], abs=0.15)
    assert loud.gain_db < -5.0 and quiet.gain_db == 0.0


def _tones(path: Path, *levels: tuple[float, float]) -> None:
    """A video with a tone in steps: how many seconds, and how loud."""
    parts = [np.full(round(seconds * 48_000), peak) for seconds, peak in levels]
    steps = np.concatenate(parts)
    tone = steps * np.sin(2 * np.pi * 1000.0 * np.arange(steps.size) / 48_000)
    video_with(path, tone[:, None], codec="pcm_s16le")


def test_a_moment_of_loud_sound_is_turned_down_too(show: Path) -> None:
    _tones(show.parent / "raw" / "bang.mov", (4.0, 0.9))
    for start, source_start in ((1.0, 0.0), (2.0, 3.8)):
        _add(
            show,
            start,
            start + 0.2,
            ref="bang",
            media_path="raw/bang.mov",
            source_start=source_start,
        )
    gains = [c.gain_db for c in load_project(show).clips if c.track_id == TRACK]
    assert len(gains) == 2 and max(gains) < -10.0


def test_another_part_of_the_file_is_listened_to_again(show: Path) -> None:
    """The end of the file is loud, and the b-roll begins in the quiet part before it."""
    _tones(show.parent / "raw" / "half.mov", (3.2, 0.01), (4.8, 0.5))
    overlay = _add(show, 0.0, 1.0, ref="half", media_path="raw/half.mov")["overlay_id"]
    assert _clip(show).gain_db == 0.0
    _send(show, "UpdateOverlay", overlay_id=overlay, source_start=3.5)
    assert _heard(show) == [(0.0, 1.0, 3.5)]
    loud = _clip(show).gain_db
    assert loud < -5.0
    _send(show, "UpdateOverlay", overlay_id=overlay, source_start=0.0)
    assert _clip(show).gain_db == 0.0
    _send(show, "TrimOverlay", overlay_id=overlay, end=5.0)
    assert _clip(show).gain_db < -3.0
    # Also where the b-roll was changed while its sound was out of step.
    _change_clip(show, timeline_start=0.5)
    _send(show, "TrimOverlay", overlay_id=overlay, end=1.0)
    assert _clip(show).gain_db < -3.0
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    assert _heard(show) == [(0.0, 1.0, 0.0)] and _clip(show).gain_db == 0.0
    # What someone chose stays, whatever plays.
    _change_clip(show, gain_db=-2.0)
    _send(show, "UpdateOverlay", overlay_id=overlay, source_start=3.5)
    assert _clip(show).gain_db == -2.0


def test_a_file_without_sound_is_refused_and_leaves_the_show_as_it_was(show: Path) -> None:
    video_with(show.parent / "raw" / "mute.mov")
    before = _editable(show)
    with pytest.raises(
        CodedValueError, match=r"^mute\.mov has no sound, so there is none to play\.$"
    ):
        _add(show, ref="mute", media_path="raw/mute.mov")
    assert _editable(show) == before
    with pytest.raises(CodedValueError, match=r"^Only b-roll has a sound of its own\.$"):
        _send(show, "AddOverlay", kind="lower_third", ref="host", start=1.0, end=2.0, sound=True)


def test_another_file_brings_its_own_sound_or_says_that_it_has_none(show: Path) -> None:
    raw = show.parent / "raw"
    video_with(raw / "mute.mov")
    video_with(raw / "other.mov", beep(2.0), beep(2.0), codec="pcm_s16le")
    overlay = _add(show)["overlay_id"]
    reply = _send(
        show, "UpdateOverlay", overlay_id=overlay, ref="other", media_path="raw/other.mov"
    )
    assert reply["note"] == "other.mov has 2 sound tracks, and ShareCut uses number 1."
    assert _heard(show) == [(2.0, 4.0, 0.0)]
    reply = _send(show, "UpdateOverlay", overlay_id=overlay, ref="mute", media_path="raw/mute.mov")
    assert reply["note"] == "mute.mov has no sound, so there is none to play."
    assert load_project(show).track_by_id(TRACK) is None


def test_the_sound_of_a_file_is_taken_out_once(show: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _add(show, start=0.0, end=1.0)

    def again(*_args: Any, **_given: Any) -> Any:
        raise AssertionError("it is there")

    monkeypatch.setattr(video_overlay_sound, "made_sounds", again)
    _add(show, start=3.0, end=4.0)
    assert len(list((show.parent / "raw" / "overlays").glob("*.wav"))) == 1


def test_the_command_line_and_the_tool_take_the_choice_too(show: Path) -> None:
    video_with(show.parent / "raw" / "two.mov", beep(2.0), beep(2.0), codec="pcm_s16le")
    overlay = _add(show, ref="two", media_path="raw/two.mov", sound=None)["overlay_id"]

    def run(*args: str) -> str:
        result = CliRunner().invoke(app, ["video", "overlay", *args, "--project", str(show)])
        assert result.exit_code == 0, result.output
        return result.output

    assert run("sound", overlay, "--on") == (
        f"changed {overlay}\ntwo.mov has 2 sound tracks, and ShareCut uses number 1.\n"
    )
    assert _heard(show) == [(2.0, 4.0, 0.0)]
    assert run("list") == f"{overlay} · broll two · 2s to 5s · row 0 · plays its sound\n"
    assert run("sound", overlay, "--off") == f"changed {overlay}\n"
    assert _heard(show) == []

    given = {"kind": "broll", "ref": "two", "start": 0.0, "end": 2.0}
    reply = video_overlay_tool(str(show), "add", **given, look={"sound": True})
    assert json.loads(reply)["changed"] is True
    assert _heard(show) == [(0.0, 2.0, 0.0)]


def test_the_sound_is_ready_before_the_edit_holds_the_show(
    show: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long video takes a while, and nobody else could edit meanwhile."""
    raw = show.parent / "raw"
    for n, name in enumerate(("line", "tool", "held", "later")):
        video_with(raw / f"{name}.mov", beep(2.0 + n / 10), beep(2.0), codec="pcm_s16le")
    held: list[tuple[str, bool]] = []
    real = video_overlay_sound.made_sounds

    def making(items: Any, *args: Any, **given: Any) -> Any:
        project = load_project(show)
        held.append((items[0].name, project_or_render_lock_held(project)))
        return real(items, *args, **given)

    monkeypatch.setattr(video_overlay_sound, "made_sounds", making)
    note = "{}.mov has 2 sound tracks, and ShareCut uses number 1."
    reply = _add(show, 0.0, 1.0, ref="later", media_path="raw/later.mov", sound=None)
    argv = ["video", "overlay", "sound", reply["overlay_id"], "--on", "--project", str(show)]
    assert note.format("later") in CliRunner().invoke(app, argv).output
    assert _add(show, 1.0, 2.0, ref="line", media_path="raw/line.mov")["note"] == note.format(
        "line"
    )
    given = {"kind": "broll", "ref": "tool", "start": 2.0, "end": 3.0}
    look = {"look": {"sound": True}, "media_path": "raw/tool.mov"}
    assert note.format("tool") in video_overlay_tool(str(show), "add", **given, **look)
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost):
        _add(show, 3.0, 4.0, ref="held", media_path="raw/held.mov")
    assert [name for name, _ in held] == ["later.mov", "line.mov", "tool.mov"]
    (waiting,) = [e.id for e in load_project(show).edit_decisions]
    assert _send(show, "ApproveEdits", ids=[waiting])["approved_ids"] == [waiting]
    assert held == [(f"{name}.mov", False) for name in ("later", "line", "tool", "held")]
    assert len(_heard(show)) == 4


def test_nothing_is_taken_out_for_an_edit_that_is_refused(
    show: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def making(*_args: Any, **_given: Any) -> Any:
        raise AssertionError("the edit can't be done")

    silent = _add(show, 0.0, 2.0, sound=None)["overlay_id"]
    monkeypatch.setattr(video_overlay_sound, "made_sounds", making)
    with pytest.raises(CodedValueError, match="overlaps"):
        _add(show, 1.0, 3.0)
    late = r"^The clip is only 4\.0 s long, so it can't start at 9\.0 s\.$"
    with pytest.raises(CodedValueError, match=late):
        _add(show, 3.0, 4.0, source_start=9.0)
    with pytest.raises(CodedValueError, match=late):
        _send(show, "UpdateOverlay", overlay_id=silent, sound=True, source_start=9.0)


def test_the_sound_that_several_wait_for_is_taken_out_once(
    show: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, video = show.parent, show.parent / "raw" / "clip.mov"
    begun, go_on = threading.Event(), threading.Event()
    real, made = video_overlay_sound.made_sounds, []

    def making(items: Any, *args: Any, **given: Any) -> Any:
        made.append(items[0].name)
        begun.set()
        assert go_on.wait(30)
        return real(items, *args, **given)

    def cancel(_written: int, _of: int) -> None:
        raise InterruptedError("cancelled")

    monkeypatch.setattr(video_overlay_sound, "made_sounds", making)
    keep = video_overlay_sound.keep_overlay_sound
    with ThreadPoolExecutor(4) as pool:
        first = pool.submit(keep, root, video, "clip")
        assert begun.wait(30)
        waiting = [pool.submit(keep, root, video, f"copy{n}") for n in range(2)]
        # Someone who waits can still stop.
        with pytest.raises(InterruptedError):
            pool.submit(keep, root, video, "stopped", cancel).result(30)
        go_on.set()
        kept = [job.result(30) for job in (first, *waiting)]
    assert made == ["clip.mov"]
    assert {sound.path for sound in kept} == {first.result().path}
    assert [sound.made for sound in kept] == [True, False, False]


def test_a_trim_listens_to_a_minute_at_most(show: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    overlay = _add(show, 0.0, 1200.0)["overlay_id"]

    def longer(project: EpisodeProject) -> None:
        for source in project.sources:
            if source.id.startswith("clip"):
                source.duration_sec = 5000.0

    _by_hand(show, longer)
    heard: list[tuple[float, float]] = []

    def listen(_engine: FFmpegEngine, _wav: Path, part: tuple[float, float]) -> dict[str, float]:
        heard.append(part)
        return {"integrated_lufs": -12.0}

    monkeypatch.setattr(FFmpegEngine, "measure_loudness_screen", listen)
    # The ten minutes that were heard when it was added still play, so there is nothing new.
    before = _clip(show).gain_db
    _send(show, "TrimOverlay", overlay_id=overlay, end=1100.0)
    assert heard == [] and _clip(show).gain_db == before
    # Most of what is left was heard too, and its first minute alone could be a quiet one.
    _send(show, "TrimOverlay", overlay_id=overlay, end=300.0)
    assert heard == [] and _clip(show).gain_db == before
    _send(show, "UpdateOverlay", overlay_id=overlay, source_start=400.0)
    assert heard == [(400.0, 60.0)]
    _send(show, "TrimOverlay", overlay_id=overlay, end=40.0)
    assert heard[1:] == [(400.0, 40.0)]


def test_a_project_without_b_roll_sound_is_not_touched(show: Path) -> None:
    project = load_project(show)
    project.timeline.program.overlays = [
        Overlay(id="o", kind="broll", ref="clip", start=1.0, end=2.0)
    ]
    before = project.model_dump_json()
    follow_overlay_sounds(project, OverlaySounds.of(project))
    assert project.model_dump_json() == before


FPS = 30


def _flash_and_beep(engine: FFmpegEngine, path: Path, name: str) -> tuple[float, float]:
    """When the flash of the b-roll shows in the exported video, and when its beep is heard."""
    out = path.parent / "export" / f"{name}.mp4"
    options = svc.VideoRenderOptions(output_path=out)
    svc.render_project_video(ProjectWorkspace.open(path), options=options, ffmpeg_bin=engine.ffmpeg)
    argv = [engine.ffmpeg, "-v", "error", "-i", str(out), "-vf", "scale=8:8,format=rgb24"]
    raw = subprocess.check_output([*argv, "-f", "rawvideo", "-"], timeout=120)
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 8 * 8 * 3)
    white = np.flatnonzero(frames.min(axis=1) > 180)
    sound = samples(out).mean(axis=1)
    # The talk in this show is a hum far above the beep.
    size = 240
    parts = sound[: sound.size // size * size].reshape(-1, size)
    tone = np.exp(-2j * np.pi * 1000.0 * np.arange(size) / 48_000)
    level = np.abs(parts @ tone)
    return float(white[0]) / FPS, float(np.argmax(level > level.max() / 2)) * size / 48_000


def test_the_flash_and_the_beep_of_b_roll_come_out_together(
    engine: FFmpegEngine, tmp_path: Path
) -> None:
    path = _show(tmp_path / "ep", ffmpeg=engine.ffmpeg)
    # Its picture begins a little after its sound, as a phone's does.
    video_with(path.parent / "raw" / "clip.mov", beep(4.0), codec="pcm_s16le", picture_late=0.2)
    overlay = _add(path)["overlay_id"]

    def together(name: str, at: float) -> None:
        flash, heard = _flash_and_beep(engine, path, name)
        assert (flash, heard) == (pytest.approx(at, abs=0.05), pytest.approx(at, abs=0.02)), name

    together("added", 3.0)
    _send(path, "MoveOverlay", overlay_id=overlay, start=1.0)
    together("moved", 2.0)
    _send(path, "TrimOverlay", overlay_id=overlay, start=1.5)
    together("trimmed", 2.0)
    _cut(path, 0.2, 0.7)
    together("cut before it", 1.5)
    _cut(path, 1.1, 1.3)
    together("cut inside it", 1.5)
    _send(path, "UpdateOverlay", overlay_id=overlay, source_start=0.8)
    together("from a moment of its clip", 1.2)

"""What someone set on the sound of b-roll, and the cuts under it, outlive a change of its file (#6045)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.test_overlay_sound import (
    TRACK,
    _add,
    _by_hand,
    _change_clip,
    _clip,
    _cut,
    _editable,
    _heard,
    _in_pieces,
    _nudge,
    _other_file,
    _own_clip,
    _restore_last_cut,
    _row,
    _send,
    _show,
    _undo,
)
from tests.test_video_sound import beep, video_with

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.timeline_moves import take_moves, watching_moves
from podcast_mcp.edits.timeline_ops import plan_ripple_delete, ripple_delete_range
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    ReinsertClips,
    Track,
    TrackRole,
    load_project,
)
from podcast_mcp.models.timeline import RoomToneFill
from podcast_mcp.pipeline.step_publish import publish_step
from podcast_mcp.project.merge import project_merge_data

BOTH = ["host", TRACK]


@pytest.fixture
def show(tmp_path: Path) -> Path:
    """A show of six seconds, and videos of 4, 3 and 1.2 seconds. One is a copy of the first."""
    path = _show(tmp_path / "ep")
    raw = path.parent / "raw"
    for name, seconds in (("clip", 4.0), ("other", 3.0), ("short", 1.2)):
        video_with(raw / f"{name}.mov", beep(seconds), codec="pcm_s16le")
    (raw / "same.mov").write_bytes((raw / "clip.mov").read_bytes())
    return path


def _muted(path: Path) -> list[tuple[float, float]]:
    """From when to when the sound is muted, in the show."""
    return [
        (
            round(clip.timeline_start + r.start_s - clip.source_start, 3),
            round(r.end_s - r.start_s, 3),
        )
        for clip in load_project(path).clips
        if clip.track_id == TRACK
        for r in clip.mute_regions
    ]


def _tracks(path: Path) -> list[tuple[float, float]]:
    """The clips of the talk."""
    clips = [clip for clip in load_project(path).clips if clip.track_id == "host"]
    return sorted((round(c.timeline_start, 3), round(c.timeline_end, 3)) for c in clips)


def _points(project: EpisodeProject, track_id: str = TRACK) -> list[tuple[float, float]]:
    return [
        (round(point.time, 3), point.value)
        for curve in project.automation_envelopes
        if curve.track_id == track_id
        for point in curve.points
    ]


def _draw(path: Path, *points: tuple[float, float], track_id: str = TRACK) -> None:
    drawn = [AutomationPoint(id=f"p{n}", time=at, value=v) for n, (at, v) in enumerate(points)]

    def change(project: EpisodeProject) -> None:
        curve = AutomationEnvelope(track_id=track_id, parameter="volume", points=drawn)
        project.automation_envelopes.append(curve)

    _by_hand(path, change)


@pytest.mark.parametrize("nudged", [0.3, 0.0], ids=["moved by hand", "in step"])
@pytest.mark.parametrize("name", ["other", "same"])
def test_another_file_keeps_the_volume_and_the_mutes_of_the_place(
    show: Path, name: str, nudged: float
) -> None:
    overlay = _add(show, start=0.0, end=2.0, source_start=0.5)["overlay_id"]
    if nudged:
        _nudge(show, nudged)
    middle = ClipMuteRegion(start_s=1.0, end_s=1.4)
    _change_clip(show, gain_db=-9.0, fade_out_ms=300, mute_regions=[middle])
    _draw(show, (0.5, 0.2), (1.5, 1.0))
    before = _editable(show)

    _other_file(show, overlay, name, source_start=0.75)
    clip = _clip(show)
    assert (clip.gain_db, clip.fade_out_ms) == (-9.0, 300)
    assert _heard(show) == [(nudged, 2.0 + nudged, 0.75)]
    assert _muted(show) == [(round(0.5 + nudged, 3), 0.4)]
    assert _points(load_project(show)) == [(0.5, 0.2), (1.5, 1.0)]
    # Lined up with the video, and with another part of the file, it is what they chose too.
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=True)
    _send(show, "UpdateOverlay", overlay_id=overlay, source_start=0.25)
    assert (_clip(show).gain_db, _clip(show).fade_out_ms) == (-9.0, 300)
    for _step in range(3):
        _undo(show)
    assert _editable(show) == before


@pytest.mark.parametrize("nudged", [0.3, 0.0], ids=["moved by hand", "in step"])
def test_a_volume_that_nobody_chose_is_measured_anew(show: Path, nudged: float) -> None:
    video_with(show.parent / "raw" / "quiet.mov", beep(3.0) * 0.01, codec="pcm_s16le")
    overlay = _add(show, start=0.0, end=2.0)["overlay_id"]
    if nudged:
        _nudge(show, nudged)
    assert _clip(show).gain_db < 0
    _other_file(show, overlay, "quiet")
    assert _clip(show).gain_db == 0.0


def test_a_mute_past_the_end_of_the_new_file_goes_and_room_tone_of_the_old_one_too(
    show: Path,
) -> None:
    overlay = _add(show, start=0.0, end=3.0)["overlay_id"]
    _nudge(show, 0.3)
    tone = RoomToneFill(start_s=3.0, end_s=3.4)
    regions = [
        ClipMuteRegion(start_s=0.5, end_s=0.9, fill=tone),
        ClipMuteRegion(start_s=2.0, end_s=2.4),
    ]
    _change_clip(show, mute_regions=regions)
    _other_file(show, overlay, "short")
    assert _heard(show) == [(0.3, 1.5, 0.0)] and _muted(show) == [(0.8, 0.4)]
    assert _clip(show).mute_regions[0].fill is None


def test_a_copy_of_the_file_changes_nothing_of_the_sound(show: Path) -> None:
    overlay = _add(show, start=0.0, end=2.0)["overlay_id"]
    _change_clip(show, gain_db=-9.0, mute_regions=[ClipMuteRegion(start_s=0.5, end_s=0.9)])
    was = _clip(show)
    _other_file(show, overlay, "same")
    assert _clip(show) == was and _row(show) == (True, False)


def test_a_moved_sound_that_another_file_puts_in_step_plays_on(show: Path) -> None:
    overlay = _add(show, start=0.0, end=2.0, source_start=0.5)["overlay_id"]
    _in_pieces(show, (0.0, 2.0, 0.0))
    assert _row(show) == (False, True)
    _other_file(show, overlay, "other", source_start=0.0)
    assert _heard(show) == [(0.0, 2.0, 0.0)]


def test_what_was_cut_out_of_the_sound_stays_out_with_another_file(show: Path) -> None:
    overlay = _add(show, start=1.0, end=4.0)["overlay_id"]
    _in_pieces(show, (1.0, 2.0, 0.0), (3.0, 4.0, 2.0))
    _other_file(show, overlay, "other")
    assert _heard(show) == [(1.0, 2.0, 0.0), (3.0, 4.0, 2.0)] and _row(show) == (True, False)


_WHOLE = [(0.0, 1.0), (1.0, 2.0), (2.0, 6.0)]


@pytest.mark.parametrize(
    ("name", "heard"),
    [
        ("other", [(0.5, 1.0, 0.0), (1.0, 2.0, 0.5), (2.0, 3.5, 1.5)]),
        ("same", [(0.5, 1.0, 0.0), (1.0, 2.0, 0.5), (2.0, 3.5, 1.5)]),
        # It ends inside the part that comes back.
        ("short", [(0.5, 1.0, 0.0), (1.0, 1.7, 0.5)]),
    ],
)
def test_a_cut_of_a_moved_sound_comes_back_in_the_new_file(
    show: Path, name: str, heard: list[tuple[float, float, float]]
) -> None:
    overlay = _add(show, start=0.0, end=3.0)["overlay_id"]
    _nudge(show, 0.5)
    _change_clip(show, gain_db=-9.0)
    _cut(show, 1.0, 2.0, track_ids=BOTH)
    _other_file(show, overlay, name)
    before = _editable(show)
    _restore_last_cut(show)
    assert _tracks(show) == _WHOLE and _heard(show) == heard
    clips = [clip for clip in load_project(show).clips if clip.track_id == TRACK]
    assert {(clip.source_id, clip.gain_db) for clip in clips} == {
        ("clip-sound" if name == "same" else f"{name}-sound", -9.0)
    }
    # All of it is still the sound of that b-roll.
    _undo(show)
    assert _editable(show) == before
    _restore_last_cut(show)
    _send(show, "UpdateOverlay", overlay_id=overlay, sound=False)
    assert _heard(show) == []


def _changed(path: Path, overlay: str, how: str) -> None:
    if how in ("other", "short"):
        _other_file(path, overlay, how)
    elif how == "off":
        _send(path, "UpdateOverlay", overlay_id=overlay, sound=False)
    elif how == "removed":
        _send(path, "RemoveOverlay", overlay_id=overlay)
    elif how == "track":
        _send(path, "RemoveTrack", track_id=TRACK)
    elif how == "nudged":
        _nudge(path, 0.2)
    elif how == "lined up":
        _send(path, "UpdateOverlay", overlay_id=overlay, sound=True)


@pytest.mark.parametrize(
    ("nudged", "how", "heard"),
    [
        (0.0, "nothing", [(0.0, 3.0, 0.0)]),
        (0.0, "other", [(0.0, 3.0, 0.0)]),
        (0.0, "short", [(0.0, 1.2, 0.0)]),
        (0.0, "off", []),
        (0.0, "removed", []),
        (0.0, "track", []),
        (0.0, "nudged", [(0.2, 2.2, 0.0)]),
        (0.5, "off", []),
        (0.5, "track", []),
        # Someone put its first piece across the cut, so that stays whole there.
        (0.5, "nudged", [(0.7, 1.2, 0.0), (2.2, 3.7, 1.5)]),
        (0.5, "lined up", [(0.0, 3.0, 0.0)]),
    ],
)
def test_the_talk_of_a_cut_comes_back_whatever_became_of_the_sound(
    show: Path, nudged: float, how: str, heard: list[tuple[float, float, float]]
) -> None:
    overlay = _add(show, start=0.0, end=3.0)["overlay_id"]
    if nudged:
        _nudge(show, nudged)
    _cut(show, 1.0, 2.0, track_ids=BOTH)
    _changed(show, overlay, how)
    before = _editable(show)
    _restore_last_cut(show)
    assert _tracks(show) == _WHOLE and _heard(show) == heard
    _undo(show)
    assert _editable(show) == before


def _add_music(project: EpisodeProject) -> None:
    music = Track(id="music", label="Music", role=TrackRole.MUSIC)
    project.tracks = [*project.tracks, music]


def _to_music(path: Path, by: float = 0.0) -> None:
    """Drag all of b-roll's sound to the music track."""
    moves = [
        {"clip_id": c.id, "track_id": "music", "timeline_start": c.timeline_start + by}
        for c in load_project(path).clips
        if (c.source_id or "").endswith("-sound")
    ]
    _send(path, "MoveClips", clips=moves)


def test_the_curve_of_a_track_that_the_sound_went_to_goes_back_with_its_clips(show: Path) -> None:
    drawn = [(4.0, 0.2), (4.5, 1.0)]
    _add(show, start=0.0, end=3.0)

    def play(project: EpisodeProject) -> None:
        _add_music(project)
        place = {"source_start": 0.0, "source_end": 1.0, "timeline_start": 4.0}
        own = Clip.model_validate({"id": "own", "track_id": "music", "source_id": "lead", **place})
        project.clips = [*project.clips, own]

    _by_hand(show, play)
    _to_music(show)
    _draw(show, *drawn, track_id="music")
    _cut(show, 1.0, 2.0, track_ids=["host", "music"])
    _to_music(show, 0.2)
    _restore_last_cut(show)
    project = load_project(show)
    (own,) = [clip for clip in project.clips if clip.id == "own"]
    assert _tracks(show) == _WHOLE and own.timeline_start == 4.0
    assert _points(project, "music") == drawn


@pytest.mark.parametrize("nudged", [0.0, 0.5])
def test_the_talk_of_a_cut_comes_back_after_the_sound_went_to_a_track_that_stays(
    show: Path, nudged: float
) -> None:
    """Removing a track hands its part of a cut to where its clips were dragged."""
    _add(show, start=0.0, end=3.0)
    if nudged:
        _nudge(show, nudged)
    was = _heard(show)
    music = Track(id="music", label="Music", role=TrackRole.MUSIC)
    _by_hand(show, lambda project: setattr(project, "tracks", [*project.tracks, music]))
    _cut(show, 1.0, 2.0, track_ids=BOTH)
    clips = [clip for clip in load_project(show).clips if clip.track_id == TRACK]
    moves = [
        {"clip_id": c.id, "track_id": "music", "timeline_start": c.timeline_start} for c in clips
    ]
    _send(show, "MoveClips", clips=moves)
    _send(show, "RemoveTrack", track_id=TRACK)
    _restore_last_cut(show)
    assert _tracks(show) == _WHOLE
    heard = sorted(
        (clip.timeline_start, clip.timeline_start + clip.source_end - clip.source_start)
        for clip in load_project(show).clips
        if clip.track_id == "music"
    )
    assert (heard[0][0], heard[-1][1]) == (was[0][0], was[-1][1])


@pytest.mark.parametrize("own_at", [1.5, 4.0], ids=["in the cut", "after it"])
def test_someones_own_sound_on_the_track_goes_back_with_the_talk(show: Path, own_at: float) -> None:
    overlay = _add(show, start=0.0, end=1.5)["overlay_id"]
    _own_clip(show, own_at, "lead")
    was = _heard(show)
    _cut(show, 1.0, 3.0, track_ids=BOTH)
    _other_file(show, overlay, "other")
    _restore_last_cut(show)
    assert _heard(show) == was


def test_someones_own_sound_goes_back_also_beside_a_sound_that_lies_across_the_cut(
    show: Path,
) -> None:
    _add(show, start=0.0, end=3.0)
    _own_clip(show, 4.0, "lead")
    _cut(show, 1.0, 2.0, track_ids=BOTH)
    _nudge(show, 0.2, 0.0)
    assert _heard(show) == [(0.2, 2.2, 0.0), (3.0, 4.0, 0.0)]
    _restore_last_cut(show)
    assert _tracks(show) == _WHOLE and _heard(show) == [(0.2, 2.2, 0.0), (4.0, 5.0, 0.0)]


def test_someones_own_sound_that_does_not_fit_any_more_keeps_the_cut(show: Path) -> None:
    """Restore would lose it, so it says what is in the way, as on any other track."""
    _own_clip_on_its_track(show)
    _cut(show, 3.2, 3.6, track_ids=BOTH)
    _nudge(show, 0.2)
    before = _editable(show)
    _restore_last_cut(show)
    assert _editable(show) == before


def _own_clip_on_its_track(show: Path) -> None:
    _add(show, start=0.0, end=1.0)
    _own_clip(show, 3.0, "lead")


@pytest.mark.parametrize("since", ["removed", "added"])
def test_the_curve_comes_back_where_the_cut_took_it_from(show: Path, since: str) -> None:
    """What the cut moved counts, and not whether b-roll is there by now."""
    drawn = [(3.0, 0.2), (3.5, 1.0)]
    overlay = _add(show, start=0.0, end=2.0)["overlay_id"]
    _own_clip(show, 3.0, "lead")
    _draw(show, *drawn)
    if since == "added":
        _send(show, "RemoveOverlay", overlay_id=overlay)
    _cut(show, 0.5, 1.5)
    moved: dict[str, Any] = {"removed": [(2.0, 0.2), (2.5, 1.0)], "added": drawn}
    assert _points(load_project(show)) == moved[since]
    if since == "added":
        _add(show, start=0.0, end=2.0)
    else:
        _send(show, "RemoveOverlay", overlay_id=overlay)
    _restore_last_cut(show)
    assert (3.0, 4.0, 0.0) in _heard(show)
    assert _points(load_project(show)) == drawn


def test_the_cut_of_a_pipeline_step_puts_a_curve_drawn_meanwhile_back(show: Path) -> None:
    """While the step was at work the b-roll went, and the volume was drawn for someone's own sound."""
    drawn = [(3.0, 0.2), (3.5, 1.0)]
    overlay = _add(show, start=0.0, end=2.0)["overlay_id"]
    _own_clip(show, 3.0, "lead")
    project = load_project(show)
    base, work = project_merge_data(project), project.model_copy(deep=True)
    defaults = load_defaults()
    with watching_moves(work):
        removal = plan_ripple_delete(work, 0.5, 1.5, use_inaudible_opt=False, defaults=defaults)
        ripple_delete_range(work, removal, defaults=defaults, remap_anchors=True)
        moves = take_moves(work)
    _send(show, "RemoveOverlay", overlay_id=overlay)
    _draw(show, *drawn)
    project = load_project(show)
    publish_step(project, base, work, moves)
    (record,) = [r for r in project.editorial.edit_log if isinstance(r.inverse, ReinsertClips)]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(project, record, record.inverse, defaults=defaults)
    assert _points(project) == drawn


def test_a_curve_drawn_for_b_roll_since_the_cut_goes_with_it(show: Path) -> None:
    _cut(show, 0.5, 1.5)
    _add(show, start=2.0, end=4.0)
    _draw(show, (2.5, 0.2), (3.0, 1.0))
    _restore_last_cut(show)
    assert _heard(show) == [(3.0, 5.0, 0.0)]
    assert _points(load_project(show)) == [(3.5, 0.2), (4.0, 1.0)]

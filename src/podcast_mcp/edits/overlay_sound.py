"""The sound of b-roll stays with its picture, whatever an edit does to the b-roll (#6045).

A cut ripples the speakers' tracks and takes the overlays along (``edits/program_remap.py``), but
leaves music and effects where they are. The sound of b-roll is a clip on such a track. So after
each edit, what happened to a b-roll is done to its sound, in the same step of History.

A clip is the sound of a b-roll while it plays the same moment of the file as the picture. One that
someone moved by hand no longer does, so it stays where they put it, and the b-roll lets go of it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from podcast_mcp.edits.envelope_ripple import cut_levels, move_levels, open_levels
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, TimelineMove
from podcast_mcp.edits.track_removal import drop_track
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    new_clip_id,
    set_track_clips,
    update_timeline_duration,
)
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import Clip, EpisodeProject, Overlay, Track, TrackRole
from podcast_mcp.util.tracks import dialogue_track_ids

SOUND_TRACK_LABEL = "B-roll sound"
_TRACK_ID = slug_track_id(SOUND_TRACK_LABEL)
_TRACK_ID_RE = re.compile(rf"{_TRACK_ID}(_\d+)?")
_EPS = 1e-6
#: A clip whose place differs by less plays the same moment as the picture.
_IN_STEP_SEC = 1e-3
#: Shorter than this nothing is heard of a sound.
_MIN_SEC = 0.02
#: Keeps the sound from clicking where it is cut out of a longer one.
_EDGE_FADE_MS = 10

_Held = Mapping[str, list[Clip]]


@dataclass(frozen=True)
class OverlaySounds:
    """The b-roll with sound and its clips, as they were before an edit."""

    overlays: Mapping[str, Overlay]
    held: _Held
    clip_ids: frozenset[str]
    show_end: float

    @classmethod
    def of(cls, project: EpisodeProject) -> OverlaySounds:
        overlays = _with_sound(project)
        return cls(
            {key: overlay.model_copy() for key, overlay in overlays.items()},
            {
                key: [clip.model_copy(deep=True) for clip in clips]
                for key, clips in _sounds_of(project, overlays).items()
            },
            frozenset(clip.id for clip in project.clips) if overlays else frozenset(),
            _show_end(project, overlays.values()),
        )


def _with_sound(project: EpisodeProject) -> dict[str, Overlay]:
    return {o.id: o for o in project.timeline.program.overlays if o.sound is not None}


def _offset(overlay: Overlay) -> float:
    """Where on the timeline the file of a b-roll would begin."""
    return overlay.start - overlay.source_start


def _sounds_of(project: EpisodeProject, overlays: Mapping[str, Overlay]) -> _Held:
    """The clips that are the sound of each of *overlays*, in time order."""
    held: dict[str, list[Clip]] = {key: [] for key in overlays}
    if not overlays:
        return held
    speakers = set(dialogue_track_ids(project))
    for clip in sorted(project.clips, key=lambda c: c.timeline_start):
        if clip.source_id is None or clip.timing is not None or clip.track_id in speakers:
            continue
        shared = {
            key: min(clip.timeline_end, o.end) - max(clip.timeline_start, o.start)
            for key, o in overlays.items()
            if o.sound is not None
            and o.sound.ref == clip.source_id
            and abs(clip.timeline_start - clip.source_start - _offset(o)) <= _IN_STEP_SEC
        }
        if shared and max(shared.values()) > _EPS:
            # The same file can show twice at one time, on two rows.
            held[max(shared, key=lambda key: (shared[key], -len(held[key])))].append(clip)
    return held


def _show_end(project: EpisodeProject, overlays: Iterable[Overlay]) -> float:
    """Where the show ends without the sound of b-roll, which never makes it longer."""
    sounds = {o.sound.ref for o in overlays if o.sound is not None}
    ends = (clip.timeline_end for clip in project.clips if clip.source_id not in sounds)
    return max(ends, default=math.inf)


def _file_end(project: EpisodeProject, overlay: Overlay) -> float:
    """Where on the timeline the sound in the file of a b-roll ends."""
    source = project.source_by_id(overlay.sound.ref) if overlay.sound is not None else None
    length = source.duration_sec if source is not None else None
    return math.inf if length is None else _offset(overlay) + length


def _fitted(clip: Clip) -> Clip:
    """*clip* with fades that are no longer than it is."""
    length = math.floor((clip.source_end - clip.source_start) * 1000 + _EPS)
    return clip.model_copy(
        update={
            "fade_in_ms": min(clip.fade_in_ms, length),
            "fade_out_ms": min(clip.fade_out_ms, length),
        }
    )


def _followed(
    clip: Clip, was: Overlay, now: Overlay, sound_end: tuple[float, float], file_end: float
) -> Clip | None:
    """*clip*, the sound of *was*, for *now*; None when nothing of it is left.

    An edge at the edge of the picture goes with that, and so does one that someone drew out past
    it. An edge inside keeps its moment of the sound. *sound_end* is where the sound of a whole
    b-roll ends, before and now.
    """
    shift, (ended, ends) = _offset(now) - _offset(was), sound_end
    if clip.timeline_start <= was.start + _EPS:
        start = now.start + clip.timeline_start - was.start
    else:
        start = max(clip.timeline_start + shift, now.start)
    if clip.timeline_end >= ended - _EPS:
        end = ends + clip.timeline_end - ended
    else:
        end = min(clip.timeline_end + shift, ends)
    start, end = max(start, _offset(now), 0.0), min(end, file_end)
    if end - start < _MIN_SEC:
        return None
    return _fitted(
        clip.model_copy(
            update={
                "timeline_start": start,
                "source_start": max(0.0, start - _offset(now)),
                "source_end": end - _offset(now),
            }
        )
    )


def _new_sound(project: EpisodeProject, overlay: Overlay, show_end: float) -> Clip | None:
    if overlay.sound is None or project.source_by_id(overlay.sound.ref) is None:
        return None
    end = min(overlay.end, _file_end(project, overlay), show_end)
    if end - overlay.start < _MIN_SEC:
        return None
    return _fitted(
        Clip(
            id=new_clip_id(),
            track_id="",
            source_id=overlay.sound.ref,
            source_start=overlay.source_start,
            source_end=end - _offset(overlay),
            timeline_start=overlay.start,
            fade_in_ms=_EDGE_FADE_MS,
            fade_out_ms=_EDGE_FADE_MS,
            gain_db=overlay.sound.gain_db,
        )
    )


def _free(project: EpisodeProject, track_id: str, clip: Clip) -> bool:
    return all(
        other.timeline_end <= clip.timeline_start + _EPS
        or other.timeline_start >= clip.timeline_end - _EPS
        for other in clips_for_track(project, track_id)
    )


def _is_sound_track(track: Track) -> bool:
    return (
        track.role is TrackRole.SFX
        and track.media is None
        and _TRACK_ID_RE.fullmatch(track.id) is not None
    )


def _track_for(project: EpisodeProject, clip: Clip) -> str:
    """The track to put *clip* on: its own, else the first for b-roll sound with room, else a new one."""
    named = [clip.track_id] if project.track_by_id(clip.track_id) is not None else []
    named += [track.id for track in project.tracks if _is_sound_track(track)]
    for track_id in named:
        if _free(project, track_id, clip):
            return track_id
    taken = {track.id for track in project.tracks}
    count = 1
    while (track_id := _TRACK_ID if count == 1 else f"{_TRACK_ID}_{count}") in taken:
        count += 1
    label = SOUND_TRACK_LABEL if count == 1 else f"{SOUND_TRACK_LABEL} {count}"
    project.tracks.append(Track(id=track_id, label=label, role=TrackRole.SFX, timeline_empty=True))
    return track_id


def _put(project: EpisodeProject, clips: Iterable[Clip]) -> set[str]:
    """Put *clips* on tracks with room, and return which."""
    changed: set[str] = set()
    for clip in sorted(clips, key=lambda c: c.timeline_start):
        track_id = _track_for(project, clip)
        lane = [*clips_for_track(project, track_id), clip.model_copy(update={"track_id": track_id})]
        set_track_clips(project, track_id, sorted(lane, key=lambda c: c.timeline_start))
        changed.add(track_id)
    return changed


def _take_out(project: EpisodeProject, gone: Collection[str]) -> set[str]:
    """Take the clips with the ids *gone* off their tracks, and return which had one."""
    changed = {clip.track_id for clip in project.clips if clip.id in gone}
    for track_id in changed:
        left = [clip for clip in clips_for_track(project, track_id) if clip.id not in gone]
        set_track_clips(project, track_id, left)
    return changed


def _levels_follow(project: EpisodeProject, moves: Sequence[TimelineMove]) -> None:
    """Take the volume curves of the tracks for b-roll sound along with what moves on them."""
    lanes = [track.id for track in project.tracks if _is_sound_track(track)]
    if not lanes:
        return
    for move in moves:
        if isinstance(move, CutOut | Opened):
            # An edit that names the track has moved its curve already.
            still = [lane for lane in lanes if lane not in (move.track_ids or ())]
            if isinstance(move, CutOut):
                cut_levels(project, move.spans, still)
            elif move.duration > 0:
                open_levels(project, move.at, move.duration, still)
            else:
                cut_levels(project, [(move.at + move.duration, move.at)], still)
        elif isinstance(move, Moved):
            move_levels(project, move.start, move.end, move.insert_at, lanes)
        else:
            grown = move.new_length - (move.end - move.start)
            if grown > _EPS:
                open_levels(project, move.end, grown, lanes)
            elif grown < -_EPS:
                cut_levels(project, [(move.end + grown, move.end)], lanes)


def _let_go(project: EpisodeProject, keys: Collection[str]) -> None:
    if keys:
        program = project.timeline.program
        program.overlays = [
            o.model_copy(update={"sound": None}) if o.id in keys else o for o in program.overlays
        ]


def follow_overlay_sounds(
    project: EpisodeProject, before: OverlaySounds, moves: Sequence[TimelineMove] = ()
) -> None:
    """Do to the sound of each b-roll what an edit did to it since *before* (mutates *project*).

    New b-roll with sound, also one that Restore brought back, gets its clip here.
    """
    overlays = _with_sound(project)
    if not overlays and not before.overlays:
        return
    held = _sounds_of(project, overlays)
    show_end = _show_end(project, [*overlays.values(), *before.overlays.values()])
    let_go: set[str] = set()
    gone: set[str] = set()
    placed: list[Clip] = []
    for key in dict.fromkeys([*before.overlays, *overlays]):
        was, now = before.overlays.get(key), overlays.get(key)
        same = was is not None and now is not None and was.sound == now.sound
        had = before.held.get(key, [])
        if same and _place(was) == _place(now):
            if had and not held[key]:
                let_go.add(key)
            continue
        left = _pieces_of(project, had, before.clip_ids)
        if same and had and not left:
            let_go.add(key)
            continue
        if same and had:
            assert was is not None and now is not None
            file_ends = _file_end(project, was), _file_end(project, now)
            sound_end = (
                min(was.end, file_ends[0], before.show_end),
                min(now.end, file_ends[1], show_end),
            )
            clips = [_followed(clip, was, now, sound_end, file_ends[1]) for clip in had]
        elif now is not None and not held[key]:
            clips = [_new_sound(project, now, show_end)]
        else:
            clips = []
        gone |= left
        placed += [clip for clip in clips if clip is not None]
    emptied = _take_out(project, gone)
    changed = emptied | _put(project, placed)
    _let_go(project, let_go)
    _levels_follow(project, moves)
    for track in [t for t in project.tracks if t.id in emptied and _is_sound_track(t)]:
        if not clips_for_track(project, track.id):
            drop_track(project, track.id)
    if changed:
        update_timeline_duration(project)
    if left_tracks := sorted(changed & {track.id for track in project.tracks}):
        record_invalidation(project, track_ids=left_tracks, reason="other")


def _place(overlay: Overlay | None) -> tuple[float, float, float] | None:
    return None if overlay is None else (overlay.start, overlay.end, overlay.source_start)


def _pieces_of(project: EpisodeProject, had: Sequence[Clip], known: Collection[str]) -> set[str]:
    """The clips that *had* are now: themselves, or what an edit of their track made of them."""
    ids = {clip.id for clip in had}
    lanes = {(clip.track_id, clip.source_id) for clip in had}
    return {
        clip.id
        for clip in project.clips
        if clip.id in ids or (clip.id not in known and (clip.track_id, clip.source_id) in lanes)
    }


__all__ = ["SOUND_TRACK_LABEL", "OverlaySounds", "follow_overlay_sounds"]

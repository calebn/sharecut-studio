"""The sound of b-roll stays with its picture, whatever an edit does to the b-roll (#6045).

A cut ripples the speakers' tracks and takes the overlays along (``edits/program_remap.py``), but
leaves music and effects where they are. The sound of b-roll is a clip on such a track. So after
each edit, what happened to a b-roll is done to its sound, in the same step of History.

A clip is the sound of a b-roll while it plays the same moment of the file as the picture and
reaches it, by itself or through the pieces next to it. One that someone moved by hand no longer
does, so it stays where they put it until ``sound.moved`` is taken back.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from podcast_mcp.edits.envelope_ripple import cut_levels, move_levels, open_levels
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, TimelineMove
from podcast_mcp.edits.track_removal import drop_track
from podcast_mcp.engines.clips_ops import clips_for_track, new_clip_id, set_track_clips
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    Overlay,
    OverlaySound,
    ReinsertClips,
    Track,
    TrackRole,
)
from podcast_mcp.util.tracks import dialogue_track_ids

SOUND_TRACK_LABEL = "B-roll sound"
_TRACK_ID = slug_track_id(SOUND_TRACK_LABEL)
_TRACK_ID_RE = re.compile(rf"{_TRACK_ID}(_\d+)?")
_EPS = 1e-6
#: A clip whose place differs by less plays the same moment as the picture.
_IN_STEP_SEC = 1e-3
#: Shorter than this nothing is heard of a sound.
_MIN_SEC = 0.02

_Clips = list[Clip]
_Held = Mapping[str, _Clips]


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


def _clip_offset(clip: Clip) -> float:
    return clip.timeline_start - clip.source_start


def _shared(clip: Clip, overlay: Overlay) -> float:
    return min(clip.timeline_end, overlay.end) - max(clip.timeline_start, overlay.start)


def _touch(one: Clip, other: Clip) -> bool:
    return (
        one.timeline_start <= other.timeline_end + _IN_STEP_SEC
        and other.timeline_start <= one.timeline_end + _IN_STEP_SEC
    )


def _clips_of(project: EpisodeProject, refs: Collection[str]) -> list[Clip]:
    """The clips off the speakers' tracks that play one of the sources *refs*, in time order."""
    speakers = set(dialogue_track_ids(project))
    clips = [
        clip
        for clip in project.clips
        if clip.source_id in refs and clip.timing is None and clip.track_id not in speakers
    ]
    return sorted(clips, key=lambda c: c.timeline_start)


def _refs(overlays: Iterable[Overlay]) -> set[str]:
    return {o.sound.ref for o in overlays if o.sound is not None}


def _sounds_of(project: EpisodeProject, overlays: Mapping[str, Overlay]) -> _Held:
    """The clips that are the sound of each of *overlays*, in time order."""
    held: dict[str, list[Clip]] = {key: [] for key in overlays}
    beside: list[tuple[Clip, list[str]]] = []
    for clip in _clips_of(project, _refs(overlays.values())) if overlays else ():
        in_step = {
            key: _shared(clip, o)
            for key, o in overlays.items()
            if o.sound is not None
            and o.sound.ref == clip.source_id
            and abs(_clip_offset(clip) - _offset(o)) <= _IN_STEP_SEC
        }
        if in_step and max(in_step.values()) > _EPS:
            # The same file can show twice at one time, on two rows.
            held[max(in_step, key=lambda key: (in_step[key], -len(held[key])))].append(clip)
        elif in_step:
            beside.append((clip, list(in_step)))
    # Sound that begins before the picture or goes on after it can be in pieces too.
    found = True
    while found and beside:
        found = False
        for clip, keys in list(beside):
            next_to = {
                key: max(c.track_id == clip.track_id for c in near)
                for key in keys
                if (near := [c for c in held[key] if _touch(c, clip)])
            }
            if next_to:
                held[max(next_to, key=lambda key: next_to[key])].append(clip)
                beside.remove((clip, keys))
                found = True
    return {key: sorted(clips, key=lambda c: c.timeline_start) for key, clips in held.items()}


def _moved_by_hand(project: EpisodeProject, overlay: Overlay, held: _Held) -> list[Clip]:
    """The sound of *overlay* that someone moved: what is nearest to it of what no b-roll has."""
    if overlay.sound is None:
        return []
    taken = {clip.id for clips in held.values() for clip in clips}
    loose = [c for c in _clips_of(project, {overlay.sound.ref}) if c.id not in taken]
    if not loose:
        return []
    near = _clip_offset(min(loose, key=lambda c: abs(_clip_offset(c) - _offset(overlay))))
    return [c for c in loose if abs(_clip_offset(c) - near) <= _IN_STEP_SEC]


def _show_end(project: EpisodeProject, overlays: Iterable[Overlay]) -> float:
    """Where the show ends without the sound of b-roll, which never makes it longer."""
    end = timeline_duration_sec(project) or math.inf
    refs = _refs(overlays)
    if max((c.timeline_end for c in project.clips if c.source_id in refs), default=0) < end - _EPS:
        return end
    others = [clip for clip in project.clips if clip.source_id not in refs]
    ends = [clip.timeline_end for clip in others]
    # A speaker without clips plays the whole recording.
    speakers = set(dialogue_track_ids(project)) - {clip.track_id for clip in others}
    ends += [
        track.media.duration_sec
        for track in project.tracks
        if track.id in speakers and not track.timeline_empty
        if track.media is not None and track.media.duration_sec
    ]
    return min(end, max(ends, default=end))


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


def _laid(clips: Sequence[Clip], shift: float, start: float, end: float, file_at: float) -> _Clips:
    """*clips* moved by *shift*, from *start* to *end* with the outer edges.

    A cut between two of them keeps its moment of the sound. *file_at* is where on the timeline
    the file begins.
    """
    first = min(clip.timeline_start for clip in clips)
    last = max(clip.timeline_end for clip in clips)
    laid: _Clips = []
    for clip in clips:
        at, to = max(clip.timeline_start + shift, start), min(clip.timeline_end + shift, end)
        at = start if clip.timeline_start <= first + _EPS else at
        to = end if clip.timeline_end >= last - _EPS else to
        if to - at >= _MIN_SEC:
            place = {
                "timeline_start": at,
                "source_start": max(0.0, at - file_at),
                "source_end": to - file_at,
            }
            laid.append(_fitted(clip.model_copy(update=place)))
    return laid


def _followed(
    had: Sequence[Clip], was: Overlay, now: Overlay, sound_end: tuple[float, float], file_end: float
) -> _Clips:
    """The sound *had* of *was*, for *now*.

    An edge at the edge of the picture goes with that, and so does one that someone drew out past
    it. An edge inside keeps its moment of the sound. *sound_end* is where the sound of a whole
    b-roll ends, before and now.
    """
    shift, (ended, ends) = _offset(now) - _offset(was), sound_end
    first = min(clip.timeline_start for clip in had)
    last = max(clip.timeline_end for clip in had)
    begins = first <= was.start + _EPS
    start = now.start + first - was.start if begins else max(first + shift, now.start)
    end = ends + last - ended if last >= ended - _EPS else min(last + shift, ends)
    start, end = max(start, _offset(now), 0.0), min(end, file_end)
    laid = _laid(had, shift, start, end, _offset(now))
    heard = [clip for clip in laid if _shared(clip, now) > _EPS]
    rest = [clip for clip in laid if clip not in heard]
    while near := [clip for clip in rest if any(_touch(clip, other) for other in heard)]:
        heard += near
        rest = [clip for clip in rest if clip not in near]
    return heard


def _new_sound(
    project: EpisodeProject, overlay: Overlay, sound: OverlaySound, end: float
) -> _Clips:
    if project.source_by_id(sound.ref) is None or end - overlay.start < _MIN_SEC:
        return []
    return [
        _fitted(
            Clip(
                id=new_clip_id(),
                track_id="",
                source_id=sound.ref,
                source_start=overlay.source_start,
                source_end=end - _offset(overlay),
                timeline_start=overlay.start,
                fade_in_ms=sound.fade_in_ms,
                fade_out_ms=sound.fade_out_ms,
                gain_db=sound.gain_db,
            )
        )
    ]


def _at_volume(clips: Iterable[Clip], gain_db: float) -> _Clips:
    return [clip.model_copy(update={"gain_db": gain_db}) for clip in clips]


def _as_set(sound: OverlaySound, clips: Sequence[Clip]) -> OverlaySound:
    """*sound* with the volume and the fades that someone gave its *clips*.

    What takes the clips away and brings them back goes by these. Of pieces that differ, the
    longest tells the volume.
    """
    gain = max(clips, key=lambda c: c.timeline_end - c.timeline_start).gain_db
    changed = any(clip.gain_db != sound.gain_db for clip in clips)
    now = {
        "gain_db": gain,
        "volume_set": sound.volume_set or changed,
        "fade_in_ms": clips[0].fade_in_ms,
        "fade_out_ms": clips[-1].fade_out_ms,
        "moved": False,
    }
    return sound.model_copy(update=now)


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


def _set_sounds(project: EpisodeProject, sounds: Mapping[str, OverlaySound | None]) -> None:
    program = project.timeline.program
    if any(o.id in sounds and sounds[o.id] != o.sound for o in program.overlays):
        program.overlays = [
            o.model_copy(update={"sound": sounds[o.id]}) if o.id in sounds else o
            for o in program.overlays
        ]


def _drop_empty_tracks(project: EpisodeProject) -> None:
    """Take the empty tracks for b-roll sound away, unless some sound can still come back to one.

    It would be on a new track then, without the name, the volume and the mute of the old one.
    """
    overlays = _with_sound(project)
    held = _sounds_of(project, overlays)
    waits = any(
        not held[key] for key, o in overlays.items() if o.sound is not None and not o.sound.moved
    )
    cut_away = any(
        anchor.overlay is not None
        and anchor.overlay.sound is not None
        and not anchor.overlay.sound.moved
        for record in project.editorial.edit_log
        if isinstance(record.inverse, ReinsertClips)
        for anchor in record.inverse.anchors
    )
    if waits or cut_away:
        return
    for track in [t for t in project.tracks if _is_sound_track(t)]:
        if not clips_for_track(project, track.id):
            drop_track(project, track.id)


@dataclass(frozen=True)
class _Change:
    """What becomes of the sound of one b-roll."""

    #: The ids of the clips to take out, and the clips to put on a track.
    gone: Collection[str] = ()
    placed: Sequence[Clip] = ()
    #: What the b-roll holds of its sound from now on.
    sound: OverlaySound | None = None


def _change(
    project: EpisodeProject,
    before: OverlaySounds,
    held: _Held,
    show_end: float,
    was: Overlay | None,
    now: Overlay | None,
) -> _Change:
    had = before.held[was.id] if was is not None else []
    left = _pieces_of(project, had, before.clip_ids)
    if was is not None and was.sound is not None and was.sound.moved:
        if all(o.id != was.id for o in project.timeline.program.overlays):
            return _Change()  # someone placed the sound, so it doesn't go with the b-roll
        had = _moved_by_hand(project, was, held)
        left = {clip.id for clip in had}
    if now is None or now.sound is None:
        return _Change(left)
    here, sound = held[now.id], now.sound
    if sound.moved:
        if here:
            return _Change(sound=_as_set(sound, here))
        return _Change(sound=sound if _moved_by_hand(project, now, held) else None)
    file_end = _file_end(project, now)
    ends = min(now.end, file_end, show_end)
    if was is None or was.sound is None or was.sound.ref != sound.ref:
        return _Change(left, [] if here else _new_sound(project, now, sound, ends), sound)
    if was.sound.moved and had:
        heard = _as_set(was.sound, had)
        if not heard.volume_set:
            had = _at_volume(had, sound.gain_db)
            heard = heard.model_copy(update={"gain_db": sound.gain_db})
        sound = heard
        shift = _offset(now) - _clip_offset(had[0])
        back = _laid(had, shift, now.start, ends, _offset(now))
        return _Change(left, back or _new_sound(project, now, sound, ends), sound)
    if had and not left:
        return _Change()  # the edit took the sound itself out
    ended = min(was.end, _file_end(project, was), before.show_end)
    if _place(was) == _place(now):
        if had and not here:
            return _Change(sound=sound.model_copy(update={"moved": True}))
        if here:
            had, sound = here, _as_set(sound, here)
        if abs(ends - ended) <= _EPS:
            return _Change(sound=sound)
    if not had:
        return _Change((), [] if here else _new_sound(project, now, sound, ends), sound)
    if sound.gain_db != was.sound.gain_db and not sound.volume_set:  # it was listened to again
        had = _at_volume(had, sound.gain_db)
    return _Change(left, _followed(had, was, now, (ended, ends), file_end), sound)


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
    changes = {
        key: _change(project, before, held, show_end, before.overlays.get(key), overlays.get(key))
        for key in dict.fromkeys([*before.overlays, *overlays])
    }
    changed = _take_out(project, {clip_id for c in changes.values() for clip_id in c.gone})
    changed |= _put(project, [clip for c in changes.values() for clip in c.placed])
    _set_sounds(project, {key: changes[key].sound for key in overlays})
    _levels_follow(project, moves)
    # A cut keeps the track, for when it is restored.
    if not moves and not before.overlays.keys() <= _with_sound(project).keys():
        _drop_empty_tracks(project)
    if changed:
        ends = [clip.timeline_end for clip in project.clips]
        project.timeline.duration_sec = max(
            [end for end in (show_end, *ends) if end < math.inf], default=None
        )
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

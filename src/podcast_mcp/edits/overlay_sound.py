"""The sound of b-roll stays with its picture, whatever an edit does to the b-roll (#6045).

A cut ripples the speakers' tracks and takes the overlays along (``edits/program_remap.py``), but
leaves music and effects where they are. The sound of b-roll is a clip on such a track. So after
each edit, what happened to a b-roll is done to its sound, in the same step of History.

Which clips those are tells ``edits/overlay_sound_clips.py``, what track they are on
``edits/overlay_sound_track.py``, and ``edits/overlay_sound_levels.py`` moves that track's curve.
What someone moved by hand stays where they put it, until ``sound.moved_clips`` is taken back.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from podcast_mcp.edits.overlay_sound_clips import (
    EPS,
    ClipIds,
    ClipsNow,
    Held,
    SoundClips,
    clip_offset,
    file_offset,
    in_step,
    one_offset,
    shared_sec,
    sound_refs,
    sounds_in_step,
    touch,
    with_sound,
)
from podcast_mcp.edits.overlay_sound_track import (
    SOUND_TRACK_LABEL,
    drop_empty_tracks,
    put_clips,
    take_out,
)
from podcast_mcp.engines.clips_ops import new_clip_id
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import Clip, EpisodeProject, Overlay, OverlaySound
from podcast_mcp.util.tracks import dialogue_track_ids

#: Shorter than this nothing is heard of a sound.
_MIN_SEC = 0.02

_Clips = list[Clip]


@dataclass(frozen=True)
class OverlaySounds:
    """The b-roll with sound and its clips, as they were before an edit."""

    overlays: Mapping[str, Overlay]
    clips: SoundClips
    show_end: float

    @classmethod
    def of(cls, project: EpisodeProject) -> OverlaySounds:
        overlays = with_sound(project)
        return cls(
            {key: overlay.model_copy() for key, overlay in overlays.items()},
            SoundClips.of(project, overlays),
            _show_end(project, overlays.values()),
        )


def _show_end(project: EpisodeProject, overlays: Iterable[Overlay]) -> float:
    """Where the show ends without the sound of b-roll, which never makes it longer."""
    end = timeline_duration_sec(project) or math.inf
    refs = sound_refs(overlays)
    if max((c.timeline_end for c in project.clips if c.source_id in refs), default=0) < end - EPS:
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
    return math.inf if length is None else file_offset(overlay) + length


def _fitted(clip: Clip) -> Clip:
    """*clip* with fades that are no longer than it is."""
    length = math.floor((clip.source_end - clip.source_start) * 1000 + EPS)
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
        at = start if clip.timeline_start <= first + EPS else at
        to = end if clip.timeline_end >= last - EPS else to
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
    shift, (ended, ends) = file_offset(now) - file_offset(was), sound_end
    first = min(clip.timeline_start for clip in had)
    last = max(clip.timeline_end for clip in had)
    begins = first <= was.start + EPS
    start = now.start + first - was.start if begins else max(first + shift, now.start)
    end = ends + last - ended if last >= ended - EPS else min(last + shift, ends)
    start, end = max(start, file_offset(now), 0.0), min(end, file_end)
    laid = _laid(had, shift, start, end, file_offset(now))
    heard = [clip for clip in laid if shared_sec(clip, now) > EPS]
    rest = [clip for clip in laid if clip not in heard]
    while near := [clip for clip in rest if any(touch(clip, other) for other in heard)]:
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
                source_end=end - file_offset(overlay),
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
        "moved_clips": (),
    }
    return sound.model_copy(update=now)


def _set_sounds(project: EpisodeProject, sounds: Mapping[str, OverlaySound | None]) -> None:
    program = project.timeline.program
    if any(o.id in sounds and sounds[o.id] != o.sound for o in program.overlays):
        program.overlays = [
            o.model_copy(update={"sound": sounds[o.id]}) if o.id in sounds else o
            for o in program.overlays
        ]


@dataclass(frozen=True)
class _Change:
    """What becomes of the sound of one b-roll."""

    #: The ids of the clips to take out, and the clips to put on a track.
    gone: Collection[str] = ()
    placed: Sequence[Clip] = ()
    #: What the b-roll holds of its sound from now on.
    sound: OverlaySound | None = None


def _with_ids(project: EpisodeProject, ids: Collection[str]) -> _Clips:
    clips = [clip for clip in project.clips if clip.id in ids]
    return sorted(clips, key=lambda c: c.timeline_start)


def moved_sound_in_file(
    clips: Sequence[Clip], was: Overlay, now: Overlay, sound: OverlaySound, file_sec: float | None
) -> _Clips:
    """The *clips* of *was* that someone moved, playing *sound*, which is that of another file.

    They stay where they are and keep their edges and fades, as far as the file goes. The first
    keeps its distance to where the b-roll starts in its file, if there is so much before that.
    """
    first = min((clip.source_start for clip in clips), default=0.0)
    later = max(now.source_start - was.source_start, -first)
    placed: _Clips = []
    for clip in clips:
        start = clip.source_start + later
        end = start + clip.timeline_end - clip.timeline_start
        end = end if file_sec is None else min(end, file_sec)
        if end - start < _MIN_SEC:
            continue
        # What was muted or lined up by the seconds of the old file means nothing in this one.
        changes: dict[str, object] = {"mute_regions": [], "timing": None, "bleed_restore": None}
        changes |= {"source_id": sound.ref, "source_start": start, "source_end": end}
        placed.append(_fitted(clip.model_copy(update={**changes, "gain_db": sound.gain_db})))
    return placed


def _change(
    project: EpisodeProject,
    before: OverlaySounds,
    clips: ClipsNow,
    held: Held,
    show_end: float,
    was: Overlay | None,
    now: Overlay | None,
) -> _Change:
    had = before.clips.held[was.id] if was is not None else []
    ids: ClipIds = clips.by_overlay[was.id] if was is not None else ()
    left = _with_ids(project, ids)
    gone = {clip.id for clip in left}
    was_moved = was is not None and was.sound is not None and was.sound.moved
    if was_moved and now is None:
        gone = set()  # someone placed the sound, so it doesn't go with the b-roll
    if now is None or now.sound is None:
        return _Change(gone)
    here, sound = held[now.id], now.sound
    if sound.moved and was is not None and was.ref != now.ref:
        source = project.source_by_id(sound.ref)
        file_sec = source.duration_sec if source is not None else None
        placed = moved_sound_in_file(left, was, now, sound, file_sec)
        ids = tuple(clip.id for clip in placed)
        return _Change(gone, placed, sound.model_copy(update={"moved_clips": ids}))
    if sound.moved:
        mine = _with_ids(project, sound.moved_clips)
        back = bool(here) and all(in_step(clip, now) for clip in mine)
        return _Change(sound=_as_set(sound, here) if back else sound)
    file_end = _file_end(project, now)
    ends = min(now.end, file_end, show_end)
    if was is None or was.sound is None or was.sound.ref != sound.ref:
        return _Change(gone, [] if here else _new_sound(project, now, sound, ends), sound)
    if was_moved:
        sound, laid = _lined_up(left, was.sound, now, sound, ends)
        return _Change(gone, laid or _new_sound(project, now, sound, ends), sound)
    if had and not left:
        return _Change()  # the edit took the sound itself out
    ended = min(was.end, _file_end(project, was), before.show_end)
    if _place(was) == _place(now):
        if had and not here:
            return _Change(sound=sound.model_copy(update={"moved_clips": ids}))
        if here:
            had, sound = here, _as_set(sound, here)
        if abs(ends - ended) <= EPS:
            return _Change(sound=sound)
    if not had:
        return _Change((), [] if here else _new_sound(project, now, sound, ends), sound)
    if sound.gain_db != was.sound.gain_db and not sound.volume_set:  # it was listened to again
        had = _at_volume(had, sound.gain_db)
    return _Change(gone, _followed(had, was, now, (ended, ends), file_end), sound)


def _lined_up(
    clips: _Clips, was: OverlaySound, now: Overlay, sound: OverlaySound, end: float
) -> tuple[OverlaySound, _Clips]:
    """The *clips* that someone moved in step with *now* again, and what is set on them.

    None for pieces that were moved apart, or that a cut left apart: the sound is whole again then.
    """
    if not clips:
        return sound, []
    heard = _as_set(was, clips)
    if not heard.volume_set:
        clips = _at_volume(clips, sound.gain_db)
        heard = heard.model_copy(update={"gain_db": sound.gain_db})
    if not one_offset(clips):
        return heard, []
    shift = file_offset(now) - clip_offset(clips[0])
    return heard, _laid(clips, shift, now.start, end, file_offset(now))


def _up_to_date(project: EpisodeProject, clips: ClipsNow, overlay: Overlay) -> Overlay:
    """*overlay* with the clips to remember of a sound that was moved, or silent without any."""
    if overlay.sound is None or not overlay.sound.moved:
        return overlay
    ids = clips.remembered(overlay.sound.moved_clips)
    sound = overlay.sound.model_copy(update={"moved_clips": ids})
    return overlay.model_copy(update={"sound": sound if _with_ids(project, ids) else None})


def follow_overlay_sounds(project: EpisodeProject, before: OverlaySounds) -> None:
    """Do to the sound of each b-roll what an edit did to it since *before* (mutates *project*).

    New b-roll with sound, also one that Restore brought back, gets its clip here.
    """
    clips = before.clips.after(project)
    overlays = {key: _up_to_date(project, clips, o) for key, o in with_sound(project).items()}
    clips.remember_cut_away(project)
    changed: set[str] = set()
    if overlays or before.overlays:
        changed = _follow(project, before, clips, overlays)
    # A track waits for b-roll that is in step, so that its name, volume and mute are there again.
    there = with_sound(project)
    if not before.overlays.keys() <= there.keys() or all(
        o.sound is not None and o.sound.moved for o in there.values()
    ):
        drop_empty_tracks(project)
    if left_tracks := sorted(changed & {track.id for track in project.tracks}):
        record_invalidation(project, track_ids=left_tracks, reason="other")


def _follow(
    project: EpisodeProject,
    before: OverlaySounds,
    clips: ClipsNow,
    overlays: Mapping[str, Overlay],
) -> set[str]:
    """Returns the tracks whose clips it changed."""
    held = sounds_in_step(project, overlays)
    show_end = _show_end(project, [*overlays.values(), *before.overlays.values()])
    # Turned off, b-roll is still there.
    there = {**{o.id: o for o in project.timeline.program.overlays}, **overlays}
    changes = {
        key: _change(
            project, before, clips, held, show_end, before.overlays.get(key), there.get(key)
        )
        for key in dict.fromkeys([*before.overlays, *overlays])
    }
    changed = take_out(project, {clip_id for c in changes.values() for clip_id in c.gone})
    changed |= put_clips(project, [clip for c in changes.values() for clip in c.placed])
    _set_sounds(project, {key: changes[key].sound for key in overlays})
    if changed:
        ends = [clip.timeline_end for clip in project.clips]
        project.timeline.duration_sec = max(
            [end for end in (show_end, *ends) if end < math.inf], default=None
        )
    return changed


def _place(overlay: Overlay | None) -> tuple[float, float, float] | None:
    return None if overlay is None else (overlay.start, overlay.end, overlay.source_start)


__all__ = ["SOUND_TRACK_LABEL", "OverlaySounds", "follow_overlay_sounds", "moved_sound_in_file"]

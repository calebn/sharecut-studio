"""Which clips are the sound of which b-roll (#6045).

A clip is the sound of a b-roll while it plays the same moment of the file as the picture and
reaches it, by itself or through the pieces next to it. One that someone moved by hand no longer
does, so then the b-roll remembers its clips (``OverlaySound.moved_clips``), also while a cut that
can be restored holds the b-roll or a piece of its sound.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from podcast_mcp.models import (
    AnchorBefore,
    AppliedEditRecord,
    Clip,
    EpisodeProject,
    Overlay,
    ReinsertClips,
)
from podcast_mcp.util.tracks import dialogue_track_ids

EPS = 1e-6
#: Shorter than this nothing is heard of a sound.
MIN_SEC = 0.02
#: A clip whose place differs by less plays the same moment as the picture.
_IN_STEP_SEC = 1e-3
#: A piece reaches no further into the file than the clip it was split off, but for rounding.
_WITHIN_SEC = 1e-6

Held = Mapping[str, list[Clip]]
ClipIds = tuple[str, ...]
#: A b-roll, or the clips that one remembers, or the number of a clip that is nobody's.
_Owner = str | ClipIds | tuple[int]


def with_sound(project: EpisodeProject) -> dict[str, Overlay]:
    return {o.id: o for o in project.timeline.program.overlays if o.sound is not None}


def file_offset(overlay: Overlay) -> float:
    """Where on the timeline the file of a b-roll would begin."""
    return overlay.start - overlay.source_start


def clip_offset(clip: Clip) -> float:
    return clip.timeline_start - clip.source_start


def in_step(clip: Clip, overlay: Overlay) -> bool:
    return abs(clip_offset(clip) - file_offset(overlay)) <= _IN_STEP_SEC


def fitted(clip: Clip) -> Clip:
    """*clip* with fades that are no longer than it is."""
    length = math.floor((clip.source_end - clip.source_start) * 1000 + EPS)
    return clip.model_copy(
        update={
            "fade_in_ms": min(clip.fade_in_ms, length),
            "fade_out_ms": min(clip.fade_out_ms, length),
        }
    )


def one_offset(clips: Sequence[Clip]) -> bool:
    """Whether *clips* are still as far apart as in the file."""
    offsets = [clip_offset(clip) for clip in clips]
    return max(offsets) - min(offsets) <= _IN_STEP_SEC


def shared_sec(clip: Clip, overlay: Overlay) -> float:
    return min(clip.timeline_end, overlay.end) - max(clip.timeline_start, overlay.start)


def touch(one: Clip, other: Clip) -> bool:
    return (
        one.timeline_start <= other.timeline_end + _IN_STEP_SEC
        and other.timeline_start <= one.timeline_end + _IN_STEP_SEC
    )


def sound_refs(overlays: Iterable[Overlay]) -> set[str]:
    return {o.sound.ref for o in overlays if o.sound is not None}


def _clips_of(project: EpisodeProject, refs: Collection[str]) -> list[Clip]:
    """The clips off the speakers' tracks that play one of the sources *refs*, in time order."""
    speakers = set(dialogue_track_ids(project))
    clips = [
        clip
        for clip in project.clips
        if clip.source_id in refs and clip.timing is None and clip.track_id not in speakers
    ]
    return sorted(clips, key=lambda c: c.timeline_start)


def sounds_in_step(project: EpisodeProject, overlays: Mapping[str, Overlay]) -> Held:
    """The clips that are the sound of each of *overlays* by where they are, in time order.

    What someone moved belongs to its own b-roll, so it is no other's, wherever it lands.
    """
    held: dict[str, list[Clip]] = {key: [] for key in overlays}
    beside: list[tuple[Clip, list[str]]] = []
    owner = {
        clip_id: key
        for key, o in overlays.items()
        if o.sound is not None
        for clip_id in o.sound.moved_clips
    }
    for clip in _clips_of(project, sound_refs(overlays.values())) if overlays else ():
        shared = {
            key: shared_sec(clip, o)
            for key, o in overlays.items()
            if o.sound is not None
            and o.sound.ref == clip.source_id
            and (owner.get(clip.id) == key if clip.id in owner else not o.sound.moved)
            and in_step(clip, o)
        }
        if shared and max(shared.values()) > EPS:
            # The same file can show twice at one time, on two rows.
            held[max(shared, key=lambda key: (shared[key], -len(held[key])))].append(clip)
        elif shared:
            beside.append((clip, list(shared)))
    # Sound that begins before the picture or goes on after it can be in pieces too.
    found = True
    while found and beside:
        found = False
        for clip, keys in list(beside):
            next_to = {
                key: max(c.track_id == clip.track_id for c in near)
                for key in keys
                if (near := [c for c in held[key] if touch(c, clip)])
            }
            if next_to:
                held[max(next_to, key=lambda key: next_to[key])].append(clip)
                beside.remove((clip, keys))
                found = True
    return {key: sorted(clips, key=lambda c: c.timeline_start) for key, clips in held.items()}


def restorable(project: EpisodeProject) -> Iterator[tuple[AppliedEditRecord, ReinsertClips]]:
    """The cuts that can be restored."""
    for record in project.editorial.edit_log:
        if isinstance(record.inverse, ReinsertClips):
            yield record, record.inverse


def cut_away(project: EpisodeProject) -> list[Overlay]:
    """The b-roll with sound that comes back when a cut is restored."""
    return [
        anchor.overlay
        for _record, inverse in restorable(project)
        for anchor in inverse.anchors
        if anchor.overlay is not None and anchor.overlay.sound is not None
    ]


def all_clips(project: EpisodeProject, refs: Collection[str]) -> list[Clip]:
    """What plays one of the sources *refs*, in the show or in a cut that can be restored."""
    taken_out = (
        clip
        for _record, inverse in restorable(project)
        for seam in inverse.tracks
        for clip in seam.removed
    )
    return [clip for clip in (*project.clips, *taken_out) if clip.source_id in refs]


@dataclass(frozen=True)
class SoundClips:
    """The clips of the sound of b-roll before an edit, to find what the edit made of them."""

    #: By b-roll: what is in step with it, or what someone moved.
    held: Held = field(default_factory=dict)
    #: What each b-roll remembers whose sound someone moved.
    _moved: Mapping[str, ClipIds] = field(default_factory=dict)
    #: The clips of b-roll that a cut took away after its sound was moved, by what it remembers.
    _away: Mapping[ClipIds, list[Clip]] = field(default_factory=dict)
    #: Every clip of the same files, in the show or in a cut that can be restored.
    _there: Mapping[str, Clip] = field(default_factory=dict)
    _in_show: frozenset[str] = frozenset()

    @classmethod
    def of(cls, project: EpisodeProject, overlays: Mapping[str, Overlay]) -> SoundClips:
        away = cut_away(project)
        if not overlays and not away:
            return cls()
        clips = all_clips(project, sound_refs([*overlays.values(), *away]))
        there = {clip.id: clip.model_copy(deep=True) for clip in clips}
        moved = {
            key: o.sound.moved_clips for key, o in overlays.items() if o.sound and o.sound.moved
        }
        in_step = {
            key: [clip.id for clip in clips]
            for key, clips in sounds_in_step(project, overlays).items()
        }

        def clips_with(ids: Iterable[str]) -> list[Clip]:
            return [there[clip_id] for clip_id in ids if clip_id in there]

        return cls(
            {key: clips_with(ids) for key, ids in {**in_step, **moved}.items()},
            moved,
            {
                ids: clips_with(ids)
                for ids in (o.sound.moved_clips for o in away if o.sound and o.sound.moved)
            },
            there,
            frozenset(clip.id for clip in project.clips),
        )

    def after(self, project: EpisodeProject) -> ClipsNow:
        """What an edit made of them."""
        if not self._there:
            return ClipsNow({key: () for key in self.held}, {ids: () for ids in self._away})
        owners: list[tuple[_Owner, list[Clip]]] = [*self.held.items(), *self._away.items()]
        owned = {clip.id for _key, clips in owners for clip in clips}
        # What belongs to no b-roll keeps its pieces too.
        loose = [clip for clip_id, clip in self._there.items() if clip_id not in owned]
        owners += [((n,), [clip]) for n, clip in enumerate(loose)]
        refs = {clip.source_id for clip in self._there.values() if clip.source_id is not None}
        there = all_clips(project, refs)
        new = [clip for clip in there if clip.id not in self._there]
        found = _pieces(there, new, dict(owners))
        # Restore puts a piece of the sound in the middle again, which was in no clip any more.
        claimed = {clip_id for ids in found.values() for clip_id in ids}
        back = [c for c in project.clips if c.id not in self._in_show and c.id not in claimed]
        by_overlay = {
            key: found[key] if key in self._moved else (*found[key], *_on_the_tracks(back, clips))
            for key, clips in self.held.items()
        }
        return ClipsNow(
            by_overlay,
            {
                **{ids: found[key] for key, ids in self._moved.items()},
                **{ids: found[ids] for ids in self._away},
            },
        )


def _on_the_tracks(clips: Iterable[Clip], of: Iterable[Clip]) -> list[str]:
    lanes = {(clip.track_id, clip.source_id) for clip in of}
    return [clip.id for clip in clips if (clip.track_id, clip.source_id) in lanes]


@dataclass(frozen=True)
class ClipsNow:
    """What an edit made of the clips of :class:`SoundClips`, by their ids."""

    by_overlay: Mapping[str, ClipIds]
    _moved: Mapping[ClipIds, ClipIds]

    def remembered(self, moved_clips: ClipIds) -> ClipIds:
        """What a b-roll that remembered *moved_clips* has to remember from now on."""
        return self._moved.get(moved_clips, moved_clips)

    def remember_cut_away(self, project: EpisodeProject) -> None:
        """Let the b-roll that a cut took away know its sound when it comes back."""
        if not self._moved:
            return
        project.editorial.edit_log = [
            self._remembering(record) if isinstance(record.inverse, ReinsertClips) else record
            for record in project.editorial.edit_log
        ]

    def _remembering(self, record: AppliedEditRecord) -> AppliedEditRecord:
        inverse = record.inverse
        if not isinstance(inverse, ReinsertClips):
            return record
        anchors = [self._anchor(anchor) for anchor in inverse.anchors]
        if all(new is old for new, old in zip(anchors, inverse.anchors, strict=True)):
            return record
        return record.model_copy(
            update={"inverse": inverse.model_copy(update={"anchors": anchors})}
        )

    def _anchor(self, anchor: AnchorBefore) -> AnchorBefore:
        overlay = anchor.overlay
        if overlay is None or overlay.sound is None:
            return anchor
        ids = self.remembered(overlay.sound.moved_clips)
        if ids == overlay.sound.moved_clips:
            return anchor
        sound = overlay.sound.model_copy(update={"moved_clips": ids}) if ids else None
        return anchor.model_copy(update={"overlay": overlay.model_copy(update={"sound": sound})})


def _pieces(
    there: Sequence[Clip], new: Sequence[Clip], owners: Mapping[_Owner, Sequence[Clip]]
) -> dict[_Owner, ClipIds]:
    """The clips that those of each of *owners* are now: themselves, or what a split made of them.

    Every piece of a clip gets a new id. It plays a part of the file that the clip played, on the
    same track, that no other piece plays: what plays it a second time is someone's copy.
    """
    ids = {key: {clip.id for clip in clips} for key, clips in owners.items()}
    mine = {key: [clip for clip in there if clip.id in ids[key]] for key in owners}
    fits = [
        (abs(clip_offset(piece) - clip_offset(whole)), n, key)
        for key, clips in owners.items()
        for whole in clips
        for n, piece in enumerate(new)
        if _part_of(piece, whole)
    ]
    taken: set[int] = set()
    for _distance, n, key in sorted(fits, key=lambda fit: fit[:2]):
        piece = new[n]
        if n not in taken and not any(_same_sound(piece, clip) for clip in mine[key]):
            taken.add(n)
            mine[key].append(piece)
    return {key: tuple(clip.id for clip in clips) for key, clips in mine.items()}


def _part_of(piece: Clip, whole: Clip) -> bool:
    return (
        (piece.track_id, piece.source_id) == (whole.track_id, whole.source_id)
        and piece.source_start >= whole.source_start - _WITHIN_SEC
        and piece.source_end <= whole.source_end + _WITHIN_SEC
    )


def _same_sound(one: Clip, other: Clip) -> bool:
    return (
        min(one.source_end, other.source_end) - max(one.source_start, other.source_start)
        > _WITHIN_SEC
    )
